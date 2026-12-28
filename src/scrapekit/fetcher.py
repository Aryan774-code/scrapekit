"""Polite HTTP fetching.

Every page request goes through the same pipeline::

    robots.txt check -> disk cache -> per-host rate limit -> GET with retries

Redirects are followed manually so that each hop is checked against the
robots.txt of the host it points to. Requests that are answered from the cache
do not touch the network and are not rate limited. Every URL looked at, with
its outcome, is kept in :attr:`Fetcher.log` for the run report.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx

from scrapekit.cache import DiskCache
from scrapekit.charset import decode_body
from scrapekit.errors import FetchError, RobotsDisallowed
from scrapekit.ratelimit import HostRateLimiter
from scrapekit.recipe import RequestSpec
from scrapekit.robots import RobotsPolicy
from scrapekit.urls import host_of, normalize_url, resolve_link

logger = logging.getLogger(__name__)

RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
MAX_REDIRECTS = 5
MAX_RETRY_AFTER = 60.0
MAX_ROBOTS_BYTES = 512 * 1024  # RFC 9309 asks for at least 500 KiB; the rest is ignored


@dataclass(frozen=True)
class Page:
    """A fetched (or cached) HTML document."""

    url: str  # final URL after redirects; relative links resolve against it
    requested_url: str
    status: int
    text: str
    from_cache: bool = False
    record: UrlRecord | None = field(default=None, repr=False, compare=False)


@dataclass
class UrlRecord:
    """What happened to one URL. A redirect gives one record per hop."""

    url: str
    kind: str = "page"  # "page", "detail" or "robots"
    outcome: str = "ok"  # "ok", "redirect", "blocked", "error", "skipped" or "end"
    status: int | None = None  # last HTTP status, None when there was no response
    source: str | None = None  # "network" or "cache", None when nothing was requested
    attempts: int = 0  # requests sent, including retries
    seconds: float = 0.0  # time spent on those requests, without rate-limit and backoff waits
    items: int | None = None  # items matched on a listing page
    detail: str = ""


@dataclass(frozen=True)
class _Reply:
    """A response whose connection is already released. ``body`` is only read for usable pages."""

    status: int
    headers: httpx.Headers
    body: bytes = b""
    charset: str | None = None


@dataclass
class FetchStats:
    """Counters for one crawl."""

    requests: int = 0  # page requests actually sent, including retries
    robots_requests: int = 0
    cache_hits: int = 0
    retries: int = 0
    robots_blocked: int = 0


def _retry_after_seconds(value: str) -> float:
    """Parse a ``Retry-After`` header (seconds or an HTTP date); 0 when it is unusable."""
    try:
        return float(value)
    except ValueError:
        pass
    try:
        moment = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return 0.0
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return (moment - datetime.now(UTC)).total_seconds()


def retry_delay(backoff: float, attempt: int, retry_after: str | None = None) -> float:
    """Delay before retry number ``attempt`` (1-based): exponential backoff.

    A ``Retry-After`` header wins when it asks for a longer pause, up to
    :data:`MAX_RETRY_AFTER` seconds.
    """
    delay = backoff * (2 ** (attempt - 1))
    if retry_after:
        delay = max(delay, min(_retry_after_seconds(retry_after), MAX_RETRY_AFTER))
    return delay


class Fetcher:
    """Fetches pages for one crawl. Use as an async context manager."""

    def __init__(
        self,
        *,
        user_agent: str,
        request: RequestSpec,
        cache: DiskCache | None = None,
        refresh: bool = False,
        allowed_hosts: frozenset[str] | None = None,
        client: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.user_agent = user_agent
        self.request = request
        self.cache = cache
        self.refresh = refresh  # ignore cached entries but still store fresh ones
        self.allowed_hosts = allowed_hosts  # redirects may not leave these hosts; None = no restriction
        self.stats = FetchStats()
        self.log: list[UrlRecord] = []
        self._client = client
        self._owns_client = client is None
        self._sleep = sleep
        self._semaphore = asyncio.Semaphore(request.concurrency)
        self.limiter = HostRateLimiter(request.rate_limit, clock=clock, sleep=sleep)
        self.robots = RobotsPolicy(self._fetch_robots, user_agent)

    async def __aenter__(self) -> "Fetcher":
        if self._client is None:
            self._client = httpx.AsyncClient(
                headers={"User-Agent": self.user_agent, "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5"},
                timeout=self.request.timeout,
                follow_redirects=False,
            )
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
        self._client = None

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            raise RuntimeError("Fetcher must be used as 'async with Fetcher(...)'")
        return self._client

    # -- robots.txt --------------------------------------------------------

    async def _fetch_robots(self, robots_url: str) -> tuple[int, str]:
        """Download a robots.txt file. Every redirect hop is rate limited like any other request."""
        current = robots_url
        for _ in range(MAX_REDIRECTS + 1):
            record = UrlRecord(current, kind="robots")
            self.log.append(record)
            self.stats.robots_requests += 1
            try:
                async with self.limiter.turn(host_of(current), self._semaphore):
                    reply = await self._send(current, record, robots=True)
                if reply.status not in REDIRECT_STATUSES or "location" not in reply.headers:
                    if reply.status >= 500:
                        record.outcome = "error"
                    return reply.status, decode_body(reply.body, "utf-8")
                record.outcome = "redirect"
                current = resolve_link(current, reply.headers["location"])
                record.detail = f"to {current}"
            except Exception as exc:
                record.outcome, record.detail = "error", _describe(exc)
                raise
        raise FetchError(robots_url, f"more than {MAX_REDIRECTS} redirects")

    async def _check_robots(self, url: str) -> None:
        """Raise :class:`RobotsDisallowed` unless ``url`` may be fetched."""
        rules = await self.robots.rules_for(url)
        delay = rules.crawl_delay(self.user_agent)
        if delay:
            self.limiter.slow_down(host_of(url), delay)
        if not rules.can_fetch(self.user_agent, url):
            self.stats.robots_blocked += 1
            if rules.disallow_all:
                raise RobotsDisallowed(url, f"host disallowed, robots.txt {rules.note}")
            raise RobotsDisallowed(url)

    # -- pages -------------------------------------------------------------

    async def fetch(self, url: str, *, kind: str = "page") -> Page:
        """Return the page at ``url``. ``kind`` only labels the entry in :attr:`log`.

        Raises :class:`RobotsDisallowed` when robots.txt forbids the URL (or a
        redirect target) and :class:`FetchError` when the request fails for
        good.
        """
        try:
            requested = normalize_url(url)
        except ValueError as exc:
            self.log.append(UrlRecord(url, kind, "error", detail=f"invalid URL: {exc}"))
            raise FetchError(url, f"invalid URL: {exc}") from exc
        current = requested
        for _ in range(MAX_REDIRECTS + 1):
            record = UrlRecord(current, kind)
            try:
                page = await self._visit(current, requested, record)
            except (RobotsDisallowed, FetchError) as exc:
                record.outcome = "blocked" if isinstance(exc, RobotsDisallowed) else "error"
                record.detail = exc.reason
                raise
            finally:
                self.log.append(record)
            if isinstance(page, Page):
                return page
            current = page
        record.outcome, record.detail = "error", f"more than {MAX_REDIRECTS} redirects"
        raise FetchError(requested, record.detail)

    def note(self, url: str, kind: str, outcome: str, detail: str) -> None:
        """Log a URL that is not requested, or correct the entry of one that was."""
        for record in reversed(self.log):
            if record.url == url and record.kind == kind:
                record.outcome, record.detail = outcome, detail
                return
        self.log.append(UrlRecord(url, kind, outcome, detail=detail))

    async def _visit(self, url: str, requested: str, record: UrlRecord) -> Page | str:
        """Handle one hop: return the page, or the URL it redirects to."""
        await self._check_robots(url)

        if self.cache is not None and not self.refresh:
            cached = self.cache.get(url)
            if cached is not None:
                self.stats.cache_hits += 1
                record.status, record.source = cached.status, "cache"
                return Page(url=url, requested_url=requested, status=cached.status, text=cached.text,
                            from_cache=True, record=record)

        reply = await self._get_with_retries(url, record)
        if reply.status in REDIRECT_STATUSES and "location" in reply.headers:
            location = reply.headers["location"]
            try:
                target = resolve_link(url, location)
            except ValueError as exc:
                raise FetchError(requested, f"redirect to unsupported URL {location[:200]!r}") from exc
            if self.allowed_hosts is not None and host_of(target) not in self.allowed_hosts:
                raise FetchError(requested, f"redirect to {target} leaves the allowed hosts")
            record.outcome, record.detail = "redirect", f"to {target}"
            return target
        if reply.status != 200:
            raise FetchError(url, f"HTTP {reply.status}", status=reply.status)

        text = decode_body(reply.body, reply.charset)
        if self.cache is not None:
            try:
                self.cache.put(url, reply.status, text, reply.headers.get("content-type", ""))
            except (OSError, ValueError) as exc:  # an unusable cache is no reason to lose the crawl
                logger.warning("could not cache %s: %s", url, exc)
        return Page(url=url, requested_url=requested, status=reply.status, text=text, record=record)

    async def _get_with_retries(self, url: str, record: UrlRecord) -> _Reply:
        """GET ``url``, retrying transient failures with exponential backoff."""
        host = host_of(url)
        attempts = self.request.retries + 1
        reason = "no attempt made"
        for attempt in range(1, attempts + 1):
            retry_after: str | None = None
            async with self.limiter.turn(host, self._semaphore):
                self.stats.requests += 1
                try:
                    reply = await self._send(url, record)
                except httpx.TransportError as exc:
                    reason = _describe(exc)
                except (httpx.HTTPError, httpx.InvalidURL) as exc:  # e.g. a corrupt gzip body
                    raise FetchError(url, _describe(exc), status=record.status) from exc
                else:
                    if reply.status not in RETRY_STATUSES:
                        return reply
                    reason = f"HTTP {reply.status}"
                    retry_after = reply.headers.get("retry-after")
                    if retry_after:  # the server is asking all of us to wait, not just this request
                        self.limiter.pause(host, retry_delay(0, attempt, retry_after))
            if attempt < attempts:
                delay = retry_delay(self.request.backoff, attempt, retry_after)
                self.stats.retries += 1
                logger.info("retrying %s in %.2fs (%s, attempt %d of %d)", url, delay, reason, attempt, attempts)
                await self._sleep(delay)
        raise FetchError(url, f"{reason} after {attempts} attempt(s)", status=record.status)

    async def _send(self, url: str, record: UrlRecord, *, robots: bool = False) -> _Reply:
        """Send one GET request and read the body while enforcing the size limit."""
        record.source, record.status = "network", None
        record.attempts += 1
        started = time.perf_counter()
        try:
            async with self.client.stream("GET", url, follow_redirects=False) as response:
                record.status = response.status_code
                body = b""
                if robots and response.is_success:
                    body = await self._read_robots(response)
                elif not robots and response.status_code == 200:
                    body = await self._read_page(url, response)
                return _Reply(response.status_code, response.headers, body, response.charset_encoding)
        finally:
            record.seconds += time.perf_counter() - started

    async def _read_page(self, url: str, response: httpx.Response) -> bytes:
        content_type = response.headers.get("content-type", "")
        if content_type and not any(kind in content_type.lower() for kind in ("html", "xml", "text/plain")):
            raise FetchError(url, f"unsupported content type '{content_type}'", status=200)
        limit = self.request.max_bytes
        too_large = FetchError(url, f"response is larger than request.max_bytes ({limit})", status=200)
        declared = response.headers.get("content-length", "")
        if limit is not None and declared.isdecimal() and int(declared) > limit:
            raise too_large
        body = bytearray()
        async for chunk in response.aiter_bytes():  # decompressed, so the limit also stops "zip bombs"
            body += chunk
            if limit is not None and len(body) > limit:
                raise too_large
        return bytes(body)

    async def _read_robots(self, response: httpx.Response) -> bytes:
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body += chunk
            if len(body) > MAX_ROBOTS_BYTES:  # keep whole lines only: half a rule could mean anything
                return bytes(body[:MAX_ROBOTS_BYTES].rpartition(b"\n")[0])
        return bytes(body)


def _describe(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}".rstrip(": ")
