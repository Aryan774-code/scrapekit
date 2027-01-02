"""robots.txt handling.

Rules are fetched once per origin (scheme + host + port) and kept in memory
for the duration of a crawl. They are interpreted as RFC 9309 describes: the
longest matching rule wins, ``*`` and a final ``$`` are wildcards, and blank
lines mean nothing. :mod:`urllib.robotparser` is not used because its answers
depend on the Python version: in older releases the first matching rule wins,
so ``Allow: /`` followed by ``Disallow: /private/`` allowed everything.

When robots.txt cannot be read, the outcome depends on why:

=====================  =========================================================
Response               Interpretation
=====================  =========================================================
2xx                    parse the rules
401 / 403              the site does not want to be crawled: disallow everything
408 / 429              the server is busy or throttling us: disallow everything
other 4xx (e.g. 404)   no robots.txt: everything is allowed
5xx / network error    unknown, so be conservative: disallow everything
=====================  =========================================================

``User-agent`` lines are matched on the exact product token (RFC 9309, section
2.2.1): the leading run of letters, ``-`` and ``_`` of the name, compared
without regard to case. ``User-agent: kit`` therefore does not apply to
``scrapekit``.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import string
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from urllib.parse import quote, urlsplit

logger = logging.getLogger(__name__)

#: Fetches a robots.txt URL and returns ``(status, body)``; may raise on network errors.
RobotsFetcher = Callable[[str], Awaitable[tuple[int, str]]]

_ESCAPE = re.compile("%([0-9A-Fa-f]{2})")
_UNRESERVED = frozenset(string.ascii_letters + string.digits + "-._~")
_KEPT_AS_IS = "%/?#[]@!$&'()*+,;=:~"
_PRODUCT_TOKEN = re.compile(r"[A-Za-z_-]+")

#: Statuses of a robots.txt response that mean "stay away", not "there is no robots.txt".
REFUSAL_STATUSES = frozenset({401, 403, 408, 429})


def product_token(user_agent: str) -> str:
    """Return the lower-cased product token of a user agent, or ``""`` if it has none.

    The token is the leading run of letters, ``-`` and ``_``: ``"my-bot/1.0
    (contact)"`` gives ``"my-bot"`` and ``"bot2/1.0"`` gives ``"bot"``. It is
    what ``User-agent`` lines in robots.txt are compared with.
    """
    match = _PRODUCT_TOKEN.match(user_agent.strip())
    return match.group(0).lower() if match else ""


def origin_of(url: str) -> str:
    """Return ``scheme://host[:port]`` for a URL."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}".lower()


def _canonical(path: str) -> str:
    """Make differently escaped spellings of the same path comparable."""
    def unescape(match: re.Match[str]) -> str:
        character = chr(int(match.group(1), 16))
        return character if character in _UNRESERVED else match.group(0).upper()

    return quote(_ESCAPE.sub(unescape, path), safe=_KEPT_AS_IS)


def _matches(pattern: str, path: str) -> bool:
    """Match a rule against a path. ``*`` is any text, a final ``$`` is the end of the path."""
    anchored = pattern.endswith("$")
    first, *rest = pattern.removesuffix("$").split("*")
    if not path.startswith(first):
        return False
    position = len(first)
    if not rest:
        return not anchored or position == len(path)
    for part in rest[:-1]:
        found = path.find(part, position)
        if found < 0:
            return False
        position = found + len(part)
    if anchored:
        return path.endswith(rest[-1]) and len(path) - len(rest[-1]) >= position
    return path.find(rest[-1], position) >= 0


@dataclass
class RuleGroup:
    """The rules that robots.txt gives for one user agent."""

    rules: list[tuple[str, bool]] = field(default_factory=list)  # (path pattern, allowed)
    delay: float | None = None

    def allows(self, path: str) -> bool:
        """The longest matching rule decides; ``Allow`` wins a tie; no match means allowed."""
        matching = [(len(pattern), allowed) for pattern, allowed in self.rules if _matches(pattern, path)]
        return max(matching)[1] if matching else True


@dataclass
class RobotsRules:
    """The decision basis for one origin."""

    groups: dict[str, RuleGroup] = field(default_factory=dict)  # by lower-cased user-agent token
    allow_all: bool = False
    disallow_all: bool = False
    note: str = ""
    sitemaps: list[str] = field(default_factory=list)  # values of the Sitemap lines, as written

    def _group(self, user_agent: str) -> RuleGroup:
        """The group named exactly like our product token, else the ``*`` group."""
        token = product_token(user_agent)
        group = self.groups.get(token) if token else None
        return group or self.groups.get("*") or RuleGroup()

    def can_fetch(self, user_agent: str, url: str) -> bool:
        """Return True when ``user_agent`` may fetch ``url``."""
        if self.disallow_all:
            return False
        if self.allow_all:
            return True
        parts = urlsplit(url)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        return self._group(user_agent).allows(_canonical(path))

    def crawl_delay(self, user_agent: str) -> float | None:
        """Return the Crawl-delay for ``user_agent`` in seconds, if one is set."""
        return self._group(user_agent).delay


def parse_rules(text: str) -> RobotsRules:
    """Build rules from the body of a robots.txt file."""
    rules = RobotsRules(note="parsed")
    current: list[RuleGroup] = []
    naming_agents = False  # consecutive User-agent lines share the rules that follow
    for line in text.removeprefix("\ufeff").splitlines():
        key, separator, value = line.split("#", 1)[0].partition(":")
        key, value = key.strip().lower(), value.strip()
        if not separator:
            continue
        if key == "sitemap":  # not part of any group
            if value:
                rules.sitemaps.append(value)
        elif key == "user-agent":
            if not naming_agents:
                current = []
            naming_agents = True
            agent = "*" if value.startswith("*") else product_token(value)
            if agent:
                current.append(rules.groups.setdefault(agent, RuleGroup()))
        elif key in ("allow", "disallow"):
            naming_agents = False
            if value:  # an empty Disallow forbids nothing
                for group in current:
                    group.rules.append((_canonical(value), key == "allow"))
        elif key == "crawl-delay":
            # Not one of the records RFC 9309 defines, and those "MUST NOT interfere" with the ones it does (section
            # 2.2.4). So a delay between two User-agent lines does not end the group: only a rule does.
            try:
                delay = float(value)
            except ValueError:
                continue
            if math.isfinite(delay) and delay >= 0:
                for group in current:
                    group.delay = max(delay, group.delay or 0.0)
    return rules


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
            return RobotsRules(disallow_all=True, note=f"unreachable: {str(exc) or type(exc).__name__}")
        if 200 <= status < 300:
            return parse_rules(text)
        if status in REFUSAL_STATUSES:
            # 408 and 429 say "not now"; reading them as "no rules" would turn a
            # throttled site into one that allows everything.
            if status not in (401, 403):
                logger.warning("%s returned HTTP %s; treating the host as disallowed", robots_url, status)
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
