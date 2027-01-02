"""Unit tests for the politeness building blocks: cache, rate limiter, robots, backoff.

Nothing here opens a socket; clocks, sleeps and robots.txt fetches are faked.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path

import pytest

from scrapekit.cache import DiskCache
from scrapekit.fetcher import MAX_RETRY_AFTER, retry_delay
from scrapekit.ratelimit import HostRateLimiter
from scrapekit.robots import RobotsPolicy, origin_of, parse_rules


class FakeTime:
    """A clock that only moves when something sleeps on it."""

    def __init__(self, now: float = 1000.0) -> None:
        self.now = now
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


# -- cache -------------------------------------------------------------------


def test_cache_round_trip(tmp_path: Path) -> None:
    cache = DiskCache(tmp_path / "cache")
    url = "http://127.0.0.1:8000/page.html?q=caf\u00e9"
    assert cache.get(url) is None

    path = cache.put(url, 200, "<p>caf\u00e9</p>", "text/html")
    cached = cache.get(url)

    assert path.is_file() and path.parent.parent == tmp_path / "cache"
    assert cached is not None
    assert (cached.url, cached.status, cached.text, cached.content_type) == (url, 200, "<p>caf\u00e9</p>", "text/html")
    assert cache.get(url + "&x=1") is None


def test_cache_entries_expire_after_the_ttl(tmp_path: Path) -> None:
    fake = FakeTime()
    cache = DiskCache(tmp_path, ttl=60, clock=fake.clock)
    cache.put("http://a.test/", 200, "body")
    fake.now += 59
    assert cache.get("http://a.test/") is not None
    fake.now += 2
    assert cache.get("http://a.test/") is None

    forever = DiskCache(tmp_path, ttl=None, clock=fake.clock)
    fake.now += 10**9
    assert forever.get("http://a.test/") is not None


def test_cache_ignores_corrupt_or_mismatched_files(tmp_path: Path) -> None:
    cache = DiskCache(tmp_path)
    path = cache.put("http://a.test/", 200, "body")
    path.write_text("{not json", encoding="utf-8")
    assert cache.get("http://a.test/") is None

    other = cache.put("http://b.test/", 200, "body")
    path.write_text(other.read_text(encoding="utf-8"), encoding="utf-8")  # entry for b stored under a's name
    assert cache.get("http://a.test/") is None


def test_cache_clear(tmp_path: Path) -> None:
    cache = DiskCache(tmp_path / "cache")
    assert cache.clear() == 0
    for index in range(3):
        cache.put(f"http://a.test/{index}", 200, "body")
    assert cache.clear() == 3
    assert cache.get("http://a.test/0") is None


# -- rate limiter ------------------------------------------------------------


def test_rate_limiter_spaces_requests_to_one_host() -> None:
    fake = FakeTime()
    limiter = HostRateLimiter(2, clock=fake.clock, sleep=fake.sleep)  # 2 per second -> 0.5s apart

    async def scenario() -> list[float]:
        return [await limiter.acquire("a.test") for _ in range(4)]

    assert asyncio.run(scenario()) == [0, 0.5, 0.5, 0.5]
    assert fake.now == 1001.5


def test_rate_limiter_gives_concurrent_callers_distinct_slots() -> None:
    fake = FakeTime()
    limiter = HostRateLimiter(4, clock=fake.clock, sleep=fake.sleep)
    assert [limiter.reserve("a.test") for _ in range(4)] == [0, 0.25, 0.5, 0.75]


def test_rate_limiter_tracks_hosts_independently_and_recovers_after_idle_time() -> None:
    fake = FakeTime()
    limiter = HostRateLimiter(1, clock=fake.clock, sleep=fake.sleep)
    assert limiter.reserve("a.test") == 0
    assert limiter.reserve("b.test") == 0  # a different host is not delayed
    assert limiter.reserve("a.test") == 1
    fake.now += 30  # long pause: no "credit" builds up, the next request is simply immediate
    assert limiter.reserve("a.test") == 0
    assert limiter.reserve("a.test") == 1


def test_slow_down_can_only_widen_the_interval() -> None:
    limiter = HostRateLimiter(2)
    limiter.slow_down("a.test", 3.0)
    assert limiter.interval("a.test") == 3.0
    limiter.slow_down("a.test", 0.1)  # a smaller Crawl-delay must not speed things up
    assert limiter.interval("a.test") == 3.0
    assert limiter.interval("b.test") == 0.5
    with pytest.raises(ValueError):
        HostRateLimiter(0)


def test_turn_spaces_the_actual_starts_and_honours_a_pause() -> None:
    fake = FakeTime(0.0)
    limiter = HostRateLimiter(1, clock=fake.clock, sleep=fake.sleep)
    starts: list[tuple[str, float]] = []

    async def request(name: str, seconds: float = 0.0, pause: float = 0.0) -> None:
        async with limiter.turn("a.test", gate):
            starts.append((name, fake.now))
            fake.now += seconds
            if pause:
                limiter.pause("a.test", pause)

    async def scenario() -> None:
        await asyncio.gather(request("slow", seconds=10), request("b"), request("c", pause=30), request("d"))

    gate = asyncio.Semaphore(1)
    asyncio.run(scenario())
    assert starts == [("slow", 0.0), ("b", 10.0), ("c", 11.0), ("d", 41.0)]
    assert not gate.locked()


# -- robots.txt --------------------------------------------------------------

ROBOTS = """
User-agent: *
Disallow: /private/
Crawl-delay: 4

User-agent: friendly-bot
Disallow:
"""


def policy_for(status: int, body: str = "", agent: str = "scrapekit-tests/0.1") -> tuple[RobotsPolicy, list[str]]:
    requested: list[str] = []

    async def fetch(url: str) -> tuple[int, str]:
        requested.append(url)
        await asyncio.sleep(0)
        return status, body

    return RobotsPolicy(fetch, agent), requested


def test_origin_of() -> None:
    assert origin_of("HTTP://Example.test:8080/a/b?c=1") == "http://example.test:8080"


def test_rules_are_parsed_and_applied_per_user_agent() -> None:
    rules = parse_rules(ROBOTS)
    assert rules.can_fetch("scrapekit-tests/0.1", "http://a.test/public/page.html")
    assert not rules.can_fetch("scrapekit-tests/0.1", "http://a.test/private/page.html")
    assert rules.can_fetch("friendly-bot/2.0", "http://a.test/private/page.html")
    assert rules.crawl_delay("scrapekit-tests/0.1") == 4.0
    assert rules.crawl_delay("friendly-bot/2.0") is None


def test_robots_is_fetched_once_per_origin_even_under_concurrency() -> None:
    policy, requested = policy_for(200, ROBOTS)

    async def scenario() -> list[bool]:
        urls = ["http://a.test/x", "http://a.test/private/y", "http://a.test/z", "http://b.test:81/private/"]
        return list(await asyncio.gather(*(policy.allowed(url) for url in urls)))

    assert asyncio.run(scenario()) == [True, False, True, False]
    assert sorted(requested) == ["http://a.test/robots.txt", "http://b.test:81/robots.txt"]


@pytest.mark.parametrize(
    ("status", "allowed"),
    [(404, True), (410, True), (401, False), (403, False), (408, False), (429, False), (500, False), (503, False)],
)
def test_robots_status_codes(status: int, allowed: bool) -> None:
    policy, _ = policy_for(status, "User-agent: *\nDisallow:\n")
    assert asyncio.run(policy.allowed("http://a.test/page.html")) is allowed


def test_unreachable_robots_means_disallowed() -> None:
    async def fetch(url: str) -> tuple[int, str]:
        raise ConnectionError("connection refused")

    policy = RobotsPolicy(fetch, "scrapekit-tests/0.1")
    assert asyncio.run(policy.allowed("http://a.test/page.html")) is False


def test_empty_robots_allows_everything() -> None:
    policy, _ = policy_for(200, "")
    assert asyncio.run(policy.allowed("http://a.test/anything")) is True
    assert asyncio.run(policy.crawl_delay("http://a.test/anything")) is None


def test_the_longest_matching_rule_wins() -> None:
    rules = parse_rules("User-agent: *\nDisallow: /shop\nAllow: /shop/open\nDisallow: /same\nAllow: /same\n")
    allowed = {path: rules.can_fetch("bot", f"http://a.test{path}") for path in ("/shop/x", "/shop/open/x", "/same", "/")}
    assert allowed == {"/shop/x": False, "/shop/open/x": True, "/same": True, "/": True}


@pytest.mark.parametrize(
    ("rule", "blocked", "allowed"),
    [
        ("/*.pdf$", "/a/b.pdf", "/a/b.pdf?x=1"),
        ("/*?sort=", "/list?a=1?sort=x", "/list?a=1"),
        ("/a*b*c", "/a-b-c-d", "/a-c-b"),
        ("/exact$", "/exact", "/exact/more"),
        ("*", "/anything", None),
        ("/a%7eb", "/a~b/c", "/a"),
        ("/caf\u00e9", "/caf%C3%A9", "/cafe"),
        ("/a%2Fb", "/a%2fb", "/a/b"),
    ],
)
def test_robots_patterns(rule: str, blocked: str, allowed: str | None) -> None:
    rules = parse_rules(f"User-agent: *\nDisallow: {rule}  # comment\n")
    assert not rules.can_fetch("bot/1.0", f"http://a.test{blocked}")
    assert allowed is None or rules.can_fetch("bot/1.0", f"http://a.test{allowed}")


def test_robots_groups() -> None:
    rules = parse_rules("Disallow: /ignored\nUser-agent: news\nUser-agent: NewsBot/2\n\nDisallow: /a\nCrawl-delay: 0.5\n"
                        "User-agent: *\nDisallow: /b\nCrawl-delay: soon\nUser-agent: newsbot\nDisallow: /c\n")
    assert [rules.can_fetch("newsbot/1.0", f"http://a.test/{name}") for name in "abc"] == [False, True, False]
    assert [rules.can_fetch("other/1.0", f"http://a.test/{name}") for name in "abc"] == [True, False, True]
    assert rules.can_fetch("other/1.0", "http://a.test/ignored")
    assert rules.crawl_delay("newsbot/1.0") == 0.5
    assert rules.crawl_delay("other/1.0") is None


@pytest.mark.parametrize("between", ["", "Crawl-delay: 5\n", "crawl-delay: soon\n", "Sitemap: http://a.test/s.xml\n",
                                     "Host: a.test\n", "\n# comment\n"])
def test_only_a_rule_ends_a_list_of_user_agents(between: str) -> None:
    """RFC 9309, section 2.2.4: other records do not interfere with the ones it defines."""
    rules = parse_rules(f"User-agent: first\n{between}User-agent: second\nDisallow: /private/\n"
                        "User-agent: third\nDisallow: /else/\n")
    url = "http://a.test/private/x"
    assert [rules.can_fetch(name, url) for name in ("first", "second", "third")] == [False, False, True]
    assert rules.crawl_delay("first") == (5 if "5" in between else None)
    assert rules.crawl_delay("second") is None  # the delay stands above this name


# -- backoff -----------------------------------------------------------------


def test_retry_delay_doubles_and_honours_retry_after() -> None:
    assert [retry_delay(0.5, attempt) for attempt in (1, 2, 3, 4)] == [0.5, 1.0, 2.0, 4.0]
    assert retry_delay(0.5, 1, "3") == 3.0  # the server asked for a longer pause
    assert retry_delay(8, 1, "3") == 8  # ... but never shorter than our own backoff
    assert retry_delay(0.5, 1, "86400") == MAX_RETRY_AFTER  # capped
    assert retry_delay(0.5, 2, "not a date") == 1.0
    assert retry_delay(0, 3) == 0


def test_retry_after_as_an_http_date() -> None:
    soon = format_datetime(datetime.now(UTC) + timedelta(seconds=30), usegmt=True)
    assert 25 < retry_delay(0.5, 1, soon) <= 30
    assert retry_delay(0.5, 2, "Wed, 21 Oct 2015 07:28:00 GMT") == 1.0  # already over
    assert retry_delay(0.5, 1, "Fri, 31 Dec 9999 23:59:59 GMT") == MAX_RETRY_AFTER


@pytest.mark.parametrize("value", ["Wed, 21 Oct 99999999999999999999 07:28:00 GMT",
                                   "Wed, 21 Oct 2015 07:28:00 +99999999999999999999",
                                   "Wed, 99999999999999999999 Oct 2015 07:28:00 GMT"])
def test_an_impossible_date_in_retry_after_is_ignored(value: str) -> None:
    assert retry_delay(0.5, 2, value) == 1.0
