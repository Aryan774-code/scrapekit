"""Integration tests: real HTTP requests against the fixture site on 127.0.0.1."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from conftest import Site
from scrapekit.cache import DiskCache
from scrapekit.engine import CrawlResult, crawl
from scrapekit.errors import FetchError, RobotsDisallowed
from scrapekit.fetcher import Fetcher
from scrapekit.recipe import Recipe

MakeRecipe = Callable[..., Recipe]
CATALOGUE = ["/index.html", "/page-2.html", "/page-3.html"]


def run(recipe: Recipe, **kwargs: Any) -> CrawlResult:
    return asyncio.run(crawl(recipe, **kwargs))


# -- the happy path ----------------------------------------------------------


def test_crawls_all_pages_and_extracts_typed_items(site: Site, make_recipe: MakeRecipe) -> None:
    result = run(make_recipe([site.url("/index.html")]))

    assert result.ok
    assert result.fetched == [site.url(path) for path in CATALOGUE]
    assert [page.items for page in result.pages] == [4, 4, 3]
    assert result.dropped == 1  # "Unpriced Proof Copy" has no price, which is a required field
    assert len(result.items) == 11
    assert result.items[0] == {"sku": "PL-001", "title": "The Quiet Orchard", "price": 12.5}
    assert [item["sku"] for item in result.items] == [f"PL-{n:03d}" for n in (1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12)]

    # Exactly one robots.txt request, made before any page request, and nothing else.
    assert site.paths(include_robots=True) == ["/robots.txt", *CATALOGUE]
    assert {hit.user_agent for hit in site.hits} == {"scrapekit-tests/0.1"}
    assert (result.stats.requests, result.stats.robots_requests, result.stats.cache_hits) == (3, 1, 0)


def test_max_pages_limits_the_chain(site: Site, make_recipe: MakeRecipe) -> None:
    result = run(make_recipe([site.url("/index.html")], pagination={"max_pages": 2}))
    assert site.paths() == CATALOGUE[:2]
    assert len(result.items) == 8


def test_without_pagination_only_the_start_url_is_fetched(site: Site, make_recipe: MakeRecipe) -> None:
    result = run(make_recipe([site.url("/index.html")], pagination={"next": None}))
    assert site.paths() == ["/index.html"]
    assert len(result.items) == 4


def test_multiple_start_urls_keep_recipe_order_and_are_not_fetched_twice(site: Site, make_recipe: MakeRecipe) -> None:
    result = run(make_recipe([site.url("/page-3.html"), site.url("/index.html")]))

    # The chain from index.html stops when it reaches page-3, which the first chain already took.
    assert sorted(site.paths()) == sorted(CATALOGUE)
    assert site.count("/robots.txt") == 1
    assert [item["sku"] for item in result.items][:3] == ["PL-009", "PL-011", "PL-012"]
    assert len(result.items) == 11


# -- caching -----------------------------------------------------------------


def test_second_run_is_served_from_the_cache(site: Site, make_recipe: MakeRecipe) -> None:
    recipe = make_recipe([site.url("/index.html")])
    first = run(recipe)
    second = run(recipe)

    assert second.items == first.items
    assert all(page.from_cache for page in second.pages)
    assert (second.stats.requests, second.stats.cache_hits) == (0, 3)
    assert site.paths() == CATALOGUE  # no page was requested a second time
    assert site.count("/robots.txt") == 2  # robots.txt is re-checked on every run, never cached on disk


def test_refresh_and_no_cache(site: Site, make_recipe: MakeRecipe, tmp_path: Path) -> None:
    recipe = make_recipe([site.url("/index.html")], pagination={"max_pages": 1})
    run(recipe)
    assert site.count("/index.html") == 1

    refreshed = run(recipe, refresh=True)  # ignores the cached copy, stores a fresh one
    assert site.count("/index.html") == 2
    assert not refreshed.pages[0].from_cache

    uncached = run(make_recipe([site.url("/page-2.html")], pagination={"max_pages": 1}), use_cache=False)
    assert uncached.ok
    assert DiskCache(tmp_path / "cache").get(site.url("/page-2.html")) is None  # nothing was written
    assert DiskCache(tmp_path / "cache").get(site.url("/index.html")) is not None


def test_cache_can_be_disabled_in_the_recipe(site: Site, make_recipe: MakeRecipe, tmp_path: Path) -> None:
    recipe = make_recipe([site.url("/index.html")], cache={"enabled": False}, pagination={"max_pages": 1})
    run(recipe)
    run(recipe)
    assert site.count("/index.html") == 2
    assert not (tmp_path / "cache").exists()


# -- robots.txt --------------------------------------------------------------


def test_disallowed_urls_are_never_requested(site: Site, make_recipe: MakeRecipe) -> None:
    result = run(make_recipe([site.url("/private/staff-picks.html"), site.url("/page-3.html")]))

    assert result.blocked == [site.url("/private/staff-picks.html")]
    assert result.ok  # being told "no" by robots.txt is not an error
    assert result.stats.robots_blocked == 1
    assert site.count("/private/staff-picks.html") == 0
    assert [item["sku"] for item in result.items] == ["PL-009", "PL-011", "PL-012"]


def test_redirect_into_a_disallowed_area_is_not_followed(site: Site, make_recipe: MakeRecipe) -> None:
    result = run(make_recipe([site.url("/to-private.html")]))
    assert [page.outcome for page in result.pages] == ["blocked"]
    assert site.paths() == ["/to-private.html"]
    assert result.items == []


@pytest.mark.parametrize(
    ("override", "expect_fetch"),
    [
        ((404, "not found"), True),  # no robots.txt: allowed
        ((403, "forbidden"), False),
        ((500, "oops"), False),  # cannot know the rules: stay away
        ((200, "User-agent: *\nDisallow: /\n"), False),
        ((200, "User-agent: scrapekit-tests\nDisallow: /\n\nUser-agent: *\nDisallow:\n"), False),
        ((200, "User-agent: someone-else\nDisallow: /\n"), True),
    ],
)
def test_robots_responses(site: Site, make_recipe: MakeRecipe, override: tuple[int, str], expect_fetch: bool) -> None:
    site.robots_override = override
    result = run(make_recipe([site.url("/index.html")], pagination={"max_pages": 1}))
    assert (site.count("/index.html") == 1) is expect_fetch
    assert bool(result.blocked) is not expect_fetch


def test_crawl_delay_slows_the_host_down(site: Site, make_recipe: MakeRecipe) -> None:
    site.robots_override = (200, "User-agent: *\nCrawl-delay: 7\nDisallow: /private/\n")
    recipe = make_recipe([site.url("/index.html")])
    delays: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        delays.append(seconds)

    async def scenario() -> float:
        async with Fetcher(user_agent=recipe.user_agent, request=recipe.request, sleep=fake_sleep) as fetcher:
            await fetcher.fetch(site.url("/index.html"))
            await fetcher.fetch(site.url("/page-2.html"))
            return fetcher.limiter.interval(site.base_url.removeprefix("http://"))

    assert asyncio.run(scenario()) == 7.0
    assert max(delays) > 6  # the second page request had to wait for the Crawl-delay


# -- redirects ---------------------------------------------------------------


def test_redirects_are_followed_within_the_site(site: Site, make_recipe: MakeRecipe) -> None:
    result = run(make_recipe([site.url("/moved.html")]))
    assert result.fetched == [site.url("/page-3.html")]  # reported under the final URL
    assert site.paths() == ["/moved.html", "/page-3.html"]
    assert len(result.items) == 3


def test_redirects_to_other_hosts_and_redirect_loops_are_errors(site: Site, make_recipe: MakeRecipe) -> None:
    result = run(make_recipe([site.url("/offsite.html"), site.url("/loop.html")]))
    details = {page.url: page.detail for page in result.errors}
    assert not result.ok
    assert "leaves the allowed hosts" in details[site.url("/offsite.html")]
    assert details[site.url("/loop.html")] == "more than 5 redirects"
    assert site.count("/offsite.html") == 1 and site.count("/index.html") == 0
    assert site.count("/loop.html") == 6


# -- failures and retries ----------------------------------------------------


def test_transient_errors_are_retried(site: Site, make_recipe: MakeRecipe) -> None:
    result = run(make_recipe([site.url("/flaky.html")], pagination={"max_pages": 1}))
    assert result.ok and len(result.items) == 4
    assert site.count("/flaky.html") == 3  # 503, 503, 200
    assert (result.stats.requests, result.stats.retries) == (3, 2)


def test_retries_are_bounded(site: Site, make_recipe: MakeRecipe) -> None:
    result = run(make_recipe([site.url("/flaky.html")], request={"retries": 1}))
    assert not result.ok
    assert result.errors[0].detail == "HTTP 503 after 2 attempt(s)"
    assert site.count("/flaky.html") == 2


def test_client_errors_are_not_retried_and_do_not_stop_other_chains(site: Site, make_recipe: MakeRecipe) -> None:
    result = run(make_recipe([site.url("/missing.html"), site.url("/broken.html"), site.url("/data.bin"),
                              site.url("/page-3.html")]))
    details = {page.url: page.detail for page in result.errors}
    assert details[site.url("/missing.html")] == "HTTP 404"
    assert details[site.url("/broken.html")] == "HTTP 500 after 3 attempt(s)"
    assert "unsupported content type" in details[site.url("/data.bin")]
    assert site.count("/missing.html") == 1
    assert site.count("/broken.html") == 3
    assert len(result.items) == 3  # the healthy start URL still produced its items


def test_retry_after_header_is_honoured(site: Site, make_recipe: MakeRecipe) -> None:
    recipe = make_recipe([site.url("/throttled.html")])
    delays: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        delays.append(seconds)

    async def scenario() -> int:
        async with Fetcher(user_agent=recipe.user_agent, request=recipe.request, sleep=fake_sleep) as fetcher:
            return (await fetcher.fetch(site.url("/throttled.html"))).status

    assert asyncio.run(scenario()) == 200
    assert 2.0 in delays  # Retry-After: 2 beats the 0.01s backoff


def test_unreachable_host_is_reported_not_raised(make_recipe: MakeRecipe) -> None:
    # Port 9 (discard) on loopback: nothing listens there, so the connection is refused.
    result = run(make_recipe(["http://127.0.0.1:9/index.html"], request={"retries": 0, "timeout": 2}))
    assert [page.outcome for page in result.pages] == ["blocked"]  # robots.txt unreachable -> stay away
    assert result.items == []


def test_fetcher_raises_typed_errors(site: Site, make_recipe: MakeRecipe) -> None:
    recipe = make_recipe([site.url("/index.html")])

    async def scenario() -> None:
        async with Fetcher(user_agent=recipe.user_agent, request=recipe.request) as fetcher:
            with pytest.raises(RobotsDisallowed):
                await fetcher.fetch(site.url("/private/staff-picks.html"))
            with pytest.raises(FetchError) as excinfo:
                await fetcher.fetch(site.url("/missing.html"))
            assert excinfo.value.status == 404
            page = await fetcher.fetch(site.url("/index.html#top"))
            assert page.url == site.url("/index.html")  # fragments are dropped

    asyncio.run(scenario())


# -- rate limiting -----------------------------------------------------------


def test_requests_to_one_host_are_spaced_out(site: Site, make_recipe: MakeRecipe) -> None:
    # 10 requests per second -> at least 0.1s between requests, including robots.txt.
    result = run(make_recipe([site.url("/index.html")], request={"rate_limit": 10, "concurrency": 4}),
                 use_cache=False)
    assert len(result.fetched) == 3
    times = [hit.time for hit in site.hits]
    gaps = [later - earlier for earlier, later in zip(times, times[1:])]
    assert len(gaps) == 3
    # Allow for coarse timers: sleeps may end a few milliseconds early on some platforms.
    assert min(gaps) >= 0.07, gaps


# -- allowed hosts and odd pages ---------------------------------------------


def test_pagination_does_not_leave_the_allowed_hosts(serve: Callable[[Path], Site], make_recipe: MakeRecipe,
                                                    tmp_path: Path) -> None:
    root = tmp_path / "site"
    root.mkdir()
    article = '<article class="book" data-sku="X-1"><h2><a href="#">Only Book</a></h2><p class="price">$ 1.00</p></article>'
    (root / "index.html").write_text(f'{article}<a class="next" href="http://localhost:1/next.html">next</a>',
                                     encoding="utf-8")
    (root / "self.html").write_text(f'{article}<a class="next" href="self.html">next</a>', encoding="utf-8")
    local = serve(root)

    result = run(make_recipe([local.url("/index.html"), local.url("/self.html")]))

    assert [(page.outcome, page.detail) for page in result.pages if page.outcome == "skipped"] == [
        ("skipped", "host not in allowed_hosts")
    ]
    assert local.count("/self.html") == 1  # a page that links to itself is visited once
    assert len(result.items) == 2
    assert result.ok
