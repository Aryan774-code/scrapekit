"""Polite HTTP fetching.

Every page request goes through the same pipeline::

    robots.txt check -> disk cache -> per-host rate limit -> GET with retries

Redirects are followed manually so that each hop is checked against the
robots.txt of the host it points to. Requests that are answered from the cache
do not touch the network and are not rate limited. A cache entry that is past
its TTL is revalidated with a conditional request when the server gave an
``ETag`` or ``Last-Modified``; ``304 Not Modified`` counts as a cache hit.
Every URL looked at, with its outcome, is kept in :attr:`Fetcher.log` for the
run report.

robots.txt itself is fetched with the same retries and rate limit, and its
redirects may not leave the allowed hosts.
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

from scrapekit.cache import CachedResponse, DiskCache, storable_header
from scrapekit.charset import decode_body
from scrapekit.errors import FetchError, PageLimitReached, RobotsDisallowed
from scrapekit.ratelimit import HostRateLimiter
from scrapekit.recipe import RequestSpec
from scrapekit.robots import RobotsPolicy
from scrapekit.urls import host_of, normalize_url, redact_url, resolve_link, shown

logger = logging.getLogger(__name__)

RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
ROBOTS_RETRY_STATUSES = RETRY_STATUSES | {408}
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
MAX_REDIRECTS = 5
MAX_RETRY_AFTER = 60.0
MAX_RETRY_DELAY = 300.0  # no single backoff pause is longer than this
MAX_ROBOTS_BYTES = 512 * 1024  # RFC 9309 asks for at least 500 KiB; the rest is ignored
#: Why a "skipped" URL was not fetched when the run was interrupted while it was waiting for it.
NOT_REACHED = "the run was stopped before it was fetched"
#: ... and when it had the page, but had not written its items yet.
NOT_WRITTEN = "the run was stopped before its items were written"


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
    kind: str = "page"  # "page", "detail", "sitemap" or "robots"
    outcome: str = "ok"  # "ok", "redirect", "blocked", "error", "skipped" or "end"
    status: int | None = None  # last HTTP status, None when there was no response
    source: str | None = None  # "network" or "cache", None when nothing was requested
    attempts: int = 0  # requests sent, including retries
    seconds: float = 0.0  # time spent on those requests, without rate-limit and backoff waits
    items: int | None = None  # items matched on a listing page
    detail: str = ""
    requested: str | None = None  # the address first asked for, when a redirect led from there to ``url``
    start_url: str | None = None  # listing pages of a URL template: the start URL they are counted from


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
    robots_requests: int = 0  # robots.txt requests sent, including redirects and retries
    cache_hits: int = 0  # pages answered from the cache, including the revalidated ones
    retries: int = 0
    robots_blocked: int = 0
    revalidated: int = 0  # stale cache entries the server confirmed with 304 Not Modified


def _retry_after_seconds(value: str) -> float:
    """Parse a ``Retry-After`` header (seconds or an HTTP date); 0 when it is unusable."""
    try:
        return float(value)
    except ValueError:
        pass
    try:
        moment = parsedate_to_datetime(value)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        return (moment - datetime.now(UTC)).total_seconds()
    except (TypeError, ValueError, OverflowError):  # OverflowError: a year or a time zone with a great many digits
        return 0.0


def retry_delay(backoff: float, attempt: int, retry_after: str | None = None) -> float:
    """Delay before retry number ``attempt`` (1-based): exponential backoff.

    A ``Retry-After`` header wins when it asks for a longer pause, up to
    :data:`MAX_RETRY_AFTER` seconds. The backoff itself stops growing at
    :data:`MAX_RETRY_DELAY`.
    """
    delay = min(backoff * (2 ** (attempt - 1)), MAX_RETRY_DELAY)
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
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.user_agent = user_agent
        self.request = request
        self.cache = cache
        self.refresh = refresh  # ignore cached entries but still store fresh ones
        self.allowed_hosts = allowed_hosts  # redirects may not leave these hosts; None = no restriction
        self.stats = FetchStats()
        self.log: list[UrlRecord] = []
        self.max_pages: int | None = request.max_total_pages
        self.pages = 0  # calls of fetch() that were let through; a redirect chain is one page
        self.left_out = 0  # calls of fetch() that were refused because the limit was used up
        self._client = client
        self._owns_client = client is None
        self._sleep = sleep
        self._semaphore = asyncio.Semaphore(request.concurrency)
        # The clock of the event loop is the one asyncio.sleep() goes by, so the two can never disagree.
        self.limiter = HostRateLimiter(request.rate_limit, clock=clock or _loop_time, sleep=sleep)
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
        """Download a robots.txt file.

        Every hop is rate limited and retried like any other request. A
        redirect to a host outside ``allowed_hosts`` is refused: the rules of
        one site are not taken from another one.
        """
        current = robots_url
        for _ in range(MAX_REDIRECTS + 1):
            record = UrlRecord(current, kind="robots")
            self.log.append(record)
            try:
                reply = await self._get_robots(current, record)
                if reply.status not in REDIRECT_STATUSES or "location" not in reply.headers:
                    if reply.status >= 500 or reply.status in ROBOTS_RETRY_STATUSES:
                        record.outcome = "error"
                    return reply.status, decode_body(reply.body, "utf-8")
                record.outcome = "redirect"
                target = resolve_link(current, reply.headers["location"])
                if (self.allowed_hosts is not None and host_of(target) != host_of(robots_url)
                        and host_of(target) not in self.allowed_hosts):
                    raise FetchError(current, f"redirect to {target} leaves the allowed hosts")
                current = target
                record.detail = f"to {current}"
            except Exception as exc:
                record.outcome = "error"
                record.detail = exc.reason if isinstance(exc, FetchError) else _describe(exc)
                raise
            except BaseException:  # cancelled
                record.outcome, record.detail = "skipped", NOT_REACHED
                raise
        raise FetchError(robots_url, f"more than {MAX_REDIRECTS} redirects")

    async def _get_robots(self, url: str, record: UrlRecord) -> _Reply:
        """GET one robots.txt URL, retrying network errors, 408, 429 and 5xx with backoff.

        Returns the last reply when the retries are used up; the caller decides
        what its status means.
        """
        host = host_of(url)
        attempts = self.request.retries + 1
        for attempt in range(1, attempts + 1):
            retry_after: str | None = None
            async with self.limiter.turn(host, self._semaphore):
                self.stats.robots_requests += 1
                try:
                    reply = await self._send(url, record, robots=True)
                except httpx.TransportError as exc:
                    if attempt == attempts:
                        raise
                    reason = _describe(exc)
                else:
                    if reply.status not in ROBOTS_RETRY_STATUSES or attempt == attempts:
                        return reply
                    reason = f"HTTP {reply.status}"
                    retry_after = reply.headers.get("retry-after")
                    if retry_after:
                        self.limiter.pause(host, retry_delay(0, attempt, retry_after))
            delay = retry_delay(self.request.backoff, attempt, retry_after)
            self.stats.retries += 1
            logger.info("retrying %s in %.2fs (%s, attempt %d of %d)", url, delay, reason, attempt, attempts)
            await self._sleep(delay)
        raise AssertionError("unreachable")  # pragma: no cover

    async def _check_robots(self, url: str) -> None:
        """Raise :class:`RobotsDisallowed` unless ``url`` may be fetched."""
        rules = await self.robots.rules_for(url)
        if not rules.can_fetch(self.user_agent, url):
            self.stats.robots_blocked += 1
            if rules.disallow_all:
                raise RobotsDisallowed(url, f"host disallowed, robots.txt {rules.note}")
            raise RobotsDisallowed(url)
        delay = rules.crawl_delay(self.user_agent)
        if delay and delay > self.request.max_crawl_delay:
            # Waiting that long between requests would look like a hang. The
            # site asked for it, so going faster is not an option either.
            self.stats.robots_blocked += 1
            raise RobotsDisallowed(url, f"host skipped: robots.txt asks for a Crawl-delay of {delay:g}s, more than "
                                        f"request.max_crawl_delay ({self.request.max_crawl_delay:g}s)")
        if delay:
            self.limiter.slow_down(host_of(url), delay)

    # -- pages -------------------------------------------------------------

    async def fetch(self, url: str, *, kind: str = "page", asked_as: str | None = None,
                    start_url: str | None = None) -> Page:
        """Return the page at ``url``. ``kind`` and ``start_url`` only label the entry in :attr:`log`, and so does
        ``asked_as``: the address that led to ``url`` in an earlier run.

        Raises :class:`RobotsDisallowed` when robots.txt forbids the URL (or a
        redirect target), :class:`FetchError` when the request fails for good,
        and :class:`PageLimitReached` (without a request and without an entry
        in :attr:`log`) when ``request.max_total_pages`` pages were already
        asked for. Every page counts, whatever its kind and whether the cache
        answers it: the limit is what keeps the log and the caller's
        bookkeeping from growing without bound.
        """
        try:
            requested = normalize_url(url)
        except ValueError as exc:  # the message and the logged URL never contain credentials
            safe = redact_url(url)
            record = UrlRecord(safe, kind, "error", detail=f"invalid URL: {exc}", start_url=start_url)
            self.log.append(record)
            failure = FetchError(safe, record.detail)
            failure.record = record
            raise failure from exc
        if self.max_pages is not None and self.pages >= self.max_pages:
            self.left_out += 1
            raise PageLimitReached(requested, self.max_pages)
        self.pages += 1
        current = requested
        first = asked_as or requested
        for _ in range(MAX_REDIRECTS + 1):
            record = UrlRecord(current, kind, requested=first if first != current else None, start_url=start_url)
            try:
                page = await self._visit(current, requested, record)
            except (RobotsDisallowed, FetchError) as exc:
                record.outcome = "blocked" if isinstance(exc, RobotsDisallowed) else "error"
                record.detail = exc.reason
                if isinstance(exc, FetchError):
                    exc.record = record
                raise
            except BaseException:  # the run is being stopped: this page was waited for, and nothing came of it
                record.outcome, record.detail = "skipped", NOT_REACHED
                raise
            finally:
                self.log.append(record)
            if isinstance(page, Page):
                return page
            current = page
        record.outcome, record.detail = "error", f"more than {MAX_REDIRECTS} redirects"
        failure = FetchError(requested, record.detail)
        failure.record = record
        raise failure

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

        stale: CachedResponse | None = None
        if self.cache is not None and not self.refresh:
            cached = self.cache.lookup(url)
            if cached is not None and self.cache.is_fresh(cached):
                self.stats.cache_hits += 1
                record.status, record.source = cached.status, "cache"
                return Page(url=url, requested_url=requested, status=cached.status, text=cached.text,
                            from_cache=True, record=record)
            if cached is not None and cached.validators:
                stale = cached  # too old to trust, but the server can tell us whether it changed

        reply = await self._get_with_retries(url, record, headers=stale.validators if stale else None)
        if reply.status == 304 and stale is not None and self.cache is not None:
            try:
                self.cache.touch(stale)
            except (OSError, ValueError) as exc:
                logger.warning("could not refresh the cache entry of %s: %s", url, exc)
            self.stats.cache_hits += 1
            self.stats.revalidated += 1
            record.source, record.detail = "cache", "not modified (HTTP 304)"
            return Page(url=url, requested_url=requested, status=stale.status, text=stale.text,
                        from_cache=True, record=record)
        if reply.status in REDIRECT_STATUSES and "location" in reply.headers:
            location = reply.headers["location"]
            try:
                target = resolve_link(url, location)
            except ValueError as exc:
                raise FetchError(requested, f"redirect to unsupported URL {shown(location)!r}") from exc
            if self.allowed_hosts is not None and host_of(target) not in self.allowed_hosts:
                raise FetchError(requested, f"redirect to {target} leaves the allowed hosts")
            record.outcome, record.detail = "redirect", f"to {target}"
            return target
        if reply.status != 200:
            raise FetchError(url, f"HTTP {reply.status}", status=reply.status)

        text = decode_body(reply.body, reply.charset, is_xml="xml" in reply.headers.get("content-type", "").lower())
        if self.cache is not None:
            try:
                self.cache.put(url, reply.status, text, reply.headers.get("content-type", ""),
                               etag=storable_header(reply.headers.get("etag")),
                               last_modified=storable_header(reply.headers.get("last-modified")))
            except (OSError, ValueError) as exc:  # an unusable cache is no reason to lose the crawl
                logger.warning("could not cache %s: %s", url, exc)
        return Page(url=url, requested_url=requested, status=reply.status, text=text, record=record)

    async def _get_with_retries(self, url: str, record: UrlRecord, *,
                                headers: dict[str, str] | None = None) -> _Reply:
        """GET ``url``, retrying transient failures with exponential backoff."""
        host = host_of(url)
        attempts = self.request.retries + 1
        reason = "no attempt made"
        for attempt in range(1, attempts + 1):
            retry_after: str | None = None
            async with self.limiter.turn(host, self._semaphore):
                self.stats.requests += 1
                try:
                    reply = await self._send(url, record, headers=headers)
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

    async def _send(self, url: str, record: UrlRecord, *, robots: bool = False,
                    headers: dict[str, str] | None = None) -> _Reply:
        """Send one GET request and read the body while enforcing the size limit."""
        record.source, record.status = "network", None
        record.attempts += 1
        started = time.perf_counter()
        try:
            async with self.client.stream("GET", url, follow_redirects=False, headers=headers) as response:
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


def _loop_time() -> float:
    return asyncio.get_running_loop().time()


def _describe(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}".rstrip(": ")
