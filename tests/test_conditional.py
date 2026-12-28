"""Conditional requests: a stale cache entry is revalidated with ETag / Last-Modified."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from conftest import Reply, Site, book
from scrapekit.cache import DiskCache
from scrapekit.engine import CrawlResult, crawl, run_recipe
from scrapekit.recipe import Recipe

MakeRecipe = Callable[..., Recipe]


def run(recipe: Recipe, **kwargs: Any) -> CrawlResult:
    return asyncio.run(crawl(recipe, **kwargs))


def age_cache(recipe: Recipe, seconds: float = 10_000) -> None:
    """Make every cache entry look ``seconds`` older, which is past the TTL of the test recipes."""
    for path in Path(recipe.cache.dir).glob("*/*.json"):
        record = json.loads(path.read_text(encoding="utf-8"))
        record["fetched_at"] -= seconds
        path.write_text(json.dumps(record), encoding="utf-8")


def versioned(site: Site, path: str, state: dict[str, str]) -> str:
    """A page with an ETag that answers 304 while ``state['etag']`` is what the client already has."""

    def route() -> Reply:
        if site.hits[-1].headers.get("if-none-match") == state["etag"]:
            return 304, {"ETag": state["etag"]}, ""
        return 200, {"Content-Type": "text/html; charset=utf-8", "ETag": state["etag"]}, book(state["title"])

    site.routes[path] = route
    return site.url(path)


def test_cache_keeps_validators_and_stale_entries(tmp_path: Path) -> None:
    now = [1000.0]
    cache = DiskCache(tmp_path, ttl=60, clock=lambda: now[0])
    cache.put("http://a.test/", 200, "body", "text/html", etag='"v1"', last_modified="Wed, 21 Oct 2015 07:28:00 GMT")
    now[0] += 61
    assert cache.get("http://a.test/") is None  # expired ...
    stale = cache.lookup("http://a.test/")  # ... but still there to be revalidated
    assert stale is not None and not cache.is_fresh(stale)
    assert stale.validators == {"If-None-Match": '"v1"', "If-Modified-Since": "Wed, 21 Oct 2015 07:28:00 GMT"}

    cache.touch(stale)
    fresh = cache.get("http://a.test/")
    assert fresh is not None and (fresh.text, fresh.etag, fresh.fetched_at) == ("body", '"v1"', 1061.0)

    cache.put("http://b.test/", 200, "body")
    plain = cache.lookup("http://b.test/")
    assert plain is not None and plain.validators == {}


def test_a_validator_that_cannot_be_a_header_is_dropped(tmp_path: Path) -> None:
    cache = DiskCache(tmp_path)
    path = cache.put("http://a.test/", 200, "body", etag='"v1"')
    record = json.loads(path.read_text(encoding="utf-8"))
    record["etag"] = "x\r\nX-Injected: 1"
    record["last_modified"] = 5
    path.write_text(json.dumps(record), encoding="utf-8")
    cached = cache.lookup("http://a.test/")
    assert cached is not None and cached.validators == {}


def test_an_expired_entry_is_revalidated_with_its_etag(site: Site, make_recipe: MakeRecipe) -> None:
    state = {"etag": '"v1"', "title": "First edition"}
    recipe = make_recipe([versioned(site, "/v", state)], cache={"ttl": 3600}, items={"fields": {"title": "h2 a"}})

    first = run(recipe)
    assert (first.stats.requests, first.stats.cache_hits, first.stats.revalidated) == (1, 0, 0)
    assert "if-none-match" not in site.hits[-1].headers

    age_cache(recipe)
    second = run(recipe)
    assert site.hits[-1].headers["if-none-match"] == '"v1"'
    assert (second.stats.requests, second.stats.cache_hits, second.stats.revalidated) == (1, 1, 1)
    assert second.items == first.items == [{"title": "First edition"}]
    assert second.pages[0].from_cache
    record = second.urls[-1]
    assert (record.status, record.source, record.detail) == (304, "cache", "not modified (HTTP 304)")

    third = run(recipe)  # the 304 made the entry fresh again: no request at all
    assert (third.stats.requests, third.stats.cache_hits, third.stats.revalidated) == (0, 1, 0)
    assert site.count("/v") == 2


def test_a_changed_page_replaces_the_stale_entry(site: Site, make_recipe: MakeRecipe) -> None:
    state = {"etag": '"v1"', "title": "First edition"}
    recipe = make_recipe([versioned(site, "/v", state)], cache={"ttl": 3600}, items={"fields": {"title": "h2 a"}})
    run(recipe)
    age_cache(recipe)
    state.update(etag='"v2"', title="Second edition")

    result = run(recipe)
    assert site.hits[-1].headers["if-none-match"] == '"v1"'
    assert result.items == [{"title": "Second edition"}]
    assert (result.stats.cache_hits, result.stats.revalidated, result.pages[0].from_cache) == (0, 0, False)
    cached = DiskCache(recipe.cache.dir).get(site.url("/v"))
    assert cached is not None and cached.etag == '"v2"' and "Second edition" in cached.text


def test_the_bundled_site_revalidates_with_last_modified(site: Site, make_recipe: MakeRecipe, tmp_path: Path) -> None:
    recipe = make_recipe([site.url("/index.html")], cache={"ttl": 3600})
    first = run(recipe)
    age_cache(recipe)
    site.hits.clear()

    report_path = tmp_path / "run.json"
    second = run_recipe(recipe, report_path=report_path)
    assert second.items == first.items and len(second.items) == 11
    assert all("if-modified-since" in hit.headers for hit in site.hits if hit.path != "/robots.txt")
    assert (second.stats.requests, second.stats.cache_hits, second.stats.revalidated) == (3, 3, 3)
    totals = json.loads(report_path.read_text(encoding="utf-8"))["totals"]
    assert (totals["page_requests"], totals["cache_hits"], totals["revalidated"]) == (3, 3, 3)


def test_refresh_and_entries_without_validators_download_again(site: Site, make_recipe: MakeRecipe) -> None:
    plain = site.page("/plain", book("No validators"))
    recipe = make_recipe([plain, site.url("/page-3.html")], cache={"ttl": 3600}, pagination={"next": None})
    run(recipe)
    age_cache(recipe)
    site.hits.clear()

    result = run(recipe)  # /plain has neither ETag nor Last-Modified: an ordinary GET
    by_path = {hit.path: hit.headers for hit in site.hits}
    assert "if-modified-since" not in by_path["/plain"] and "if-none-match" not in by_path["/plain"]
    assert "if-modified-since" in by_path["/page-3.html"]
    assert result.stats.revalidated == 1

    age_cache(recipe)
    site.hits.clear()
    result = run(recipe, refresh=True)  # --refresh means "download again", not "ask whether it changed"
    assert all("if-modified-since" not in hit.headers for hit in site.hits)
    assert (result.stats.cache_hits, result.stats.revalidated) == (0, 0)
