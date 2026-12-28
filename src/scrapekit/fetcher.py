"""Polite HTTP fetching.

Every page request goes through the same pipeline::

    robots.txt check -> disk cache -> per-host rate limit -> GET with retries

Redirects are followed manually so that each hop is checked against the
robots.txt of the host it points to. Requests that are answered from the cache
do not touch the network and are not rate limited.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urldefrag, urljoin, urlsplit

import httpx

from scrapekit.cache import DiskCache
from scrapekit.errors import FetchError, RobotsDisallowed
from scrapekit.ratelimit import HostRateLimiter
from scrapekit.recipe import RequestSpec
from scrapekit.robots import RobotsPolicy

logger = logging.getLogger(__name__)

RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
MAX_REDIRECTS = 5
MAX_RETRY_AFTER = 60.0


@dataclass(frozen=True)
class Page:
    """A fetched (or cached) HTML document."""

    url: str  # final URL after redirects; relative links resolve against it
    requested_url: str
    status: int
    text: str
    from_cache: bool = False


@dataclass
class FetchStats:
    """Counters for one crawl."""

    requests: int = 0  # page requests actually sent, including retries
    robots_requests: int = 0
    cache_hits: int = 0
    retries: int = 0
    robots_blocked: int = 0


def host_of(url: str) -> str:
    """Return the ``host[:port]`` part of a URL, lower-cased."""
    return urlsplit(url).netloc.lower()


def retry_delay(backoff: float, attempt: int, retry_after: str | None = None) -> float:
    """Delay before retry number ``attempt`` (1-based): exponential backoff.

    A numeric ``Retry-After`` header wins when it asks for a longer pause, up
    to :data:`MAX_RETRY_AFTER` seconds.
    """
    delay = backoff * (2 ** (attempt - 1))
    if retry_after:
        try:
            delay = max(delay, min(float(retry_after), MAX_RETRY_AFTER))
        except ValueError:
            pass  # HTTP-date form is not supported; fall back to the backoff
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
        """Download a robots.txt file (rate limited like any other request)."""
        await self.limiter.acquire(host_of(robots_url))
        async with self._semaphore:
            self.stats.robots_requests += 1
            response = await self.client.get(robots_url, follow_redirects=True)
        return response.status_code, response.text

    async def _check_robots(self, url: str) -> None:
        """Raise :class:`RobotsDisallowed` unless ``url`` may be fetched."""
        rules = await self.robots.rules_for(url)
        delay = rules.crawl_delay(self.user_agent)
        if delay:
            self.limiter.slow_down(host_of(url), delay)
        if not rules.can_fetch(self.user_agent, url):
            self.stats.robots_blocked += 1
            raise RobotsDisallowed(url)

    # -- pages -------------------------------------------------------------

    async def fetch(self, url: str) -> Page:
        """Return the page at ``url``.

        Raises :class:`RobotsDisallowed` when robots.txt forbids the URL (or a
        redirect target) and :class:`FetchError` when the request fails for
        good.
        """
        requested = urldefrag(url).url
        current = requested
        for _ in range(MAX_REDIRECTS + 1):
            await self._check_robots(current)

            if self.cache is not None and not self.refresh:
                cached = self.cache.get(current)
                if cached is not None:
                    self.stats.cache_hits += 1
                    return Page(url=current, requested_url=requested, status=cached.status, text=cached.text,
                                from_cache=True)

            response = await self._get_with_retries(current)
            if response.status_code in REDIRECT_STATUSES and "location" in response.headers:
                current = urldefrag(urljoin(current, response.headers["location"])).url
                if urlsplit(current).scheme not in ("http", "https"):
                    raise FetchError(requested, f"redirect to unsupported URL {current}")
                if self.allowed_hosts is not None and host_of(current) not in self.allowed_hosts:
                    raise FetchError(requested, f"redirect to {current} leaves the allowed hosts")
                continue
            if response.status_code != 200:
                raise FetchError(current, f"HTTP {response.status_code}", status=response.status_code)

            content_type = response.headers.get("content-type", "")
            if content_type and not any(kind in content_type.lower() for kind in ("html", "xml", "text/plain")):
                raise FetchError(current, f"unsupported content type '{content_type}'", status=200)
            text = response.text
            if self.cache is not None:
                self.cache.put(current, response.status_code, text, content_type)
            return Page(url=current, requested_url=requested, status=response.status_code, text=text)
        raise FetchError(requested, f"more than {MAX_REDIRECTS} redirects")

    async def _get_with_retries(self, url: str) -> httpx.Response:
        """GET ``url``, retrying transient failures with exponential backoff."""
        host = host_of(url)
        attempts = self.request.retries + 1
        reason = "no attempt made"
        status: int | None = None
        for attempt in range(1, attempts + 1):
            await self.limiter.acquire(host)
            retry_after: str | None = None
            async with self._semaphore:
                self.stats.requests += 1
                try:
                    response = await self.client.get(url)
                except httpx.TransportError as exc:
                    reason, status = f"{type(exc).__name__}: {exc}".rstrip(": "), None
                else:
                    if response.status_code not in RETRY_STATUSES:
                        return response
                    reason, status = f"HTTP {response.status_code}", response.status_code
                    retry_after = response.headers.get("retry-after")
            if attempt < attempts:
                delay = retry_delay(self.request.backoff, attempt, retry_after)
                self.stats.retries += 1
                logger.info("retrying %s in %.2fs (%s, attempt %d of %d)", url, delay, reason, attempt, attempts)
                await self._sleep(delay)
        raise FetchError(url, f"{reason} after {attempts} attempt(s)", status=status)
