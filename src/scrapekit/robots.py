"""robots.txt handling.

Rules are fetched once per origin (scheme + host + port) and kept in memory
for the duration of a crawl. Parsing is delegated to the standard library's
:mod:`urllib.robotparser`.

When robots.txt cannot be read, the outcome depends on why:

=====================  =========================================================
Response               Interpretation
=====================  =========================================================
2xx                    parse the rules
401 / 403              the site does not want to be crawled: disallow everything
other 4xx (e.g. 404)   no robots.txt: everything is allowed
5xx / network error    unknown, so be conservative: disallow everything
=====================  =========================================================
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

logger = logging.getLogger(__name__)

#: Fetches a robots.txt URL and returns ``(status, body)``; may raise on network errors.
RobotsFetcher = Callable[[str], Awaitable[tuple[int, str]]]


def origin_of(url: str) -> str:
    """Return ``scheme://host[:port]`` for a URL."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}".lower()


@dataclass
class RobotsRules:
    """The decision basis for one origin."""

    parser: RobotFileParser | None = None
    allow_all: bool = False
    disallow_all: bool = False
    note: str = ""

    def can_fetch(self, user_agent: str, url: str) -> bool:
        """Return True when ``user_agent`` may fetch ``url``."""
        if self.disallow_all:
            return False
        if self.allow_all or self.parser is None:
            return True
        return self.parser.can_fetch(user_agent, url)

    def crawl_delay(self, user_agent: str) -> float | None:
        """Return the Crawl-delay for ``user_agent`` in seconds, if one is set."""
        if self.parser is None:
            return None
        delay = self.parser.crawl_delay(user_agent)
        return float(delay) if delay is not None else None


def parse_rules(text: str) -> RobotsRules:
    """Build rules from the body of a robots.txt file."""
    parser = RobotFileParser()
    parser.parse(text.splitlines())
    parser.modified()  # mark as loaded; an unloaded parser denies everything
    return RobotsRules(parser=parser, note="parsed")


class RobotsPolicy:
    """Answers "may I fetch this URL?" for a fixed user agent."""

    def __init__(self, fetch: RobotsFetcher, user_agent: str) -> None:
        self._fetch = fetch
        self.user_agent = user_agent
        self._rules: dict[str, RobotsRules] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def rules_for(self, url: str) -> RobotsRules:
        """Return (fetching on first use) the rules for the origin of ``url``."""
        origin = origin_of(url)
        if origin in self._rules:
            return self._rules[origin]
        lock = self._locks.setdefault(origin, asyncio.Lock())
        async with lock:  # make sure concurrent callers trigger a single fetch
            if origin not in self._rules:
                self._rules[origin] = await self._load(origin)
        return self._rules[origin]

    async def _load(self, origin: str) -> RobotsRules:
        robots_url = f"{origin}/robots.txt"
        try:
            status, text = await self._fetch(robots_url)
        except Exception as exc:  # network trouble: we cannot know the rules
            logger.warning("could not fetch %s (%s); treating the host as disallowed", robots_url, exc)
            return RobotsRules(disallow_all=True, note=f"unreachable: {exc}")
        if 200 <= status < 300:
            return parse_rules(text)
        if status in (401, 403):
            return RobotsRules(disallow_all=True, note=f"HTTP {status}")
        if 400 <= status < 500:
            return RobotsRules(allow_all=True, note=f"HTTP {status} (no robots.txt)")
        logger.warning("%s returned HTTP %s; treating the host as disallowed", robots_url, status)
        return RobotsRules(disallow_all=True, note=f"HTTP {status}")

    async def allowed(self, url: str) -> bool:
        """Return True when the configured user agent may fetch ``url``."""
        return (await self.rules_for(url)).can_fetch(self.user_agent, url)

    async def crawl_delay(self, url: str) -> float | None:
        """Return the Crawl-delay that applies to ``url``'s origin, if any."""
        return (await self.rules_for(url)).crawl_delay(self.user_agent)
