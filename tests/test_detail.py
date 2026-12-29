"""Following item links into detail pages."""

from __future__ import annotations

import asyncio
import csv
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from conftest import Site, book
from scrapekit.engine import CrawlResult, crawl, run_recipe
from scrapekit.errors import RecipeError
from scrapekit.recipe import Recipe

MakeRecipe = Callable[..., Recipe]
DETAIL = {"link": "h2 a", "selector": "article.book-detail",
          "fields": {"blurb": ".blurb", "heading": {"selector": "h2", "default": "untitled"}}}


def run(recipe: Recipe, **kwargs: Any) -> CrawlResult:
    return asyncio.run(crawl(recipe, **kwargs))


def detail_page(blurb: str = "About it.", heading: str = "<h2>Heading</h2>") -> str:
    return f'<article class="book-detail">{heading}<p class="blurb">{blurb}</p></article>'


def test_detail_fields_are_merged_into_every_item(site: Site, make_recipe: MakeRecipe) -> None:
    result = run(make_recipe([site.url("/index.html")], detail=DETAIL))
    assert result.ok and result.detail_problems == []
    assert len(result.items) == 11
    assert result.items[0] == {"sku": "PL-001", "title": "The Quiet Orchard", "price": 12.5,
                               "blurb": "A widow inherits an apple orchard in the hill country and spends one harvest season "
                                        "deciding whether to sell it.",
                               "heading": "The Quiet Orchard"}
    assert all(item["heading"] == item["title"] for item in result.items)
    assert site.count("/books/pl-001.html") == 1
    assert site.count("/books/pl-010.html") == 0  # dropped for its missing price: no reason to fetch its page
    assert site.count("/robots.txt") == 1
    assert [page.kind for page in result.pages[:6]] == ["page", *["detail"] * 4, "page"]


def test_detail_pages_are_cached_retried_and_rate_limited(site: Site, make_recipe: MakeRecipe) -> None:
    listing = site.page("/list", book("Flaky", "/d1") + book("Two", "/d2"))
    site.page("/d2", detail_page())

    def flaky() -> tuple[int, dict[str, str], str]:
        return (503, {}, "") if site.count("/d1") == 1 else (200, {"Content-Type": "text/html"}, detail_page("Back"))

    site.routes["/d1"] = flaky
    recipe = make_recipe([listing], detail=DETAIL, request={"rate_limit": 5})
    first = run(recipe)
    assert [item["blurb"] for item in first.items] == ["Back", "About it."]
    assert first.stats.retries == 1
    times = sorted(hit.time for hit in site.hits)  # detail pages are requested concurrently
    assert len(times) == 5 and min(later - earlier for earlier, later in zip(times, times[1:])) >= 0.1

    second = run(recipe)
    assert second.items == first.items
    assert (second.stats.requests, second.stats.cache_hits) == (0, 3)


def test_a_link_shared_by_several_items_is_fetched_once(site: Site, make_recipe: MakeRecipe) -> None:
    listing = site.page("/list", book("One", "/d") + book("Two", "/d#reviews") + '<a class="next" href="/list2">n</a>')
    site.page("/list2", book("Three", "/x/../d"))
    site.page("/d", detail_page("Shared"))
    result = run(make_recipe([listing], detail=DETAIL), use_cache=False)
    assert [item["blurb"] for item in result.items] == ["Shared"] * 3
    assert site.count("/d") == 1
    assert [page.url for page in result.pages if page.kind == "detail"] == [site.url("/d")]


def test_items_are_kept_when_the_detail_page_cannot_be_used(site: Site, make_recipe: MakeRecipe) -> None:
    listing = site.page("/list", "".join([
        book("good", "/d"), book("missing page", "/nope"), book("disallowed", "/private/staff-picks.html"),
        book("offsite", "http://localhost:1/d"), book("script", "javascript:void(0)"), book("mail", "mailto:a@b.test"),
        book("file", "file:///etc/passwd"), book("broken", "http://[x"), book("self", "#"),
        book("no href").replace(' href="#"', ""), book("wrong page", "/other"),
        book("redirected", "/to-private.html"),
    ]))
    site.page("/d", detail_page("Good"))
    site.page("/other", "<p>something else</p>")
    result = run(make_recipe([listing], detail=DETAIL))

    assert [item["title"] for item in result.items if item["blurb"] == "Good"] == ["good"]
    assert len(result.items) == 12
    assert result.items[1] == {"sku": None, "title": "missing page", "price": 1.0, "blurb": None, "heading": None}
    reasons = {result.items[problem.item_index]["title"]: problem.reason for problem in result.detail_problems}
    assert reasons.pop("broken").startswith("unusable detail link")
    for title in ("script", "mail", "file"):
        assert "not an http(s) URL" in reasons.pop(title)
    assert reasons == {
        "missing page": "HTTP 404",
        "disallowed": "disallowed by robots.txt",
        "redirected": "disallowed by robots.txt",
        "offsite": "host not in allowed_hosts",
        "self": "the detail link points back to the listing page",
        "no href": "no detail link",
        "wrong page": "detail.selector 'article.book-detail' matched nothing",
    }
    assert site.count("/private/staff-picks.html") == 0
    assert sorted(set(site.paths())) == ["/d", "/list", "/nope", "/other", "/to-private.html"]
    assert [page.url for page in result.errors] == [site.url("/nope")]
    assert not result.ok


def test_problem_indexes_point_into_the_combined_output(site: Site, make_recipe: MakeRecipe) -> None:
    starts = [site.page(f"/l{n}", book(f"ok {n}", "/d") + book(f"bad {n}", "/nope")) for n in range(3)]
    site.page("/d", detail_page())
    result = run(make_recipe(starts, detail=DETAIL))
    assert [result.items[problem.item_index]["title"] for problem in result.detail_problems] == [
        "bad 0", "bad 1", "bad 2"]
    assert site.count("/nope") == 1


def test_defaults_and_required_apply_to_pages_that_were_read(site: Site, make_recipe: MakeRecipe) -> None:
    listing = site.page("/list", book("plain", "/d1") + book("empty", "/d2") + book("gone", "/nope"))
    site.page("/d1", detail_page(heading=""))
    site.page("/d2", '<article class="book-detail"></article>')
    detail = {**DETAIL, "fields": {**DETAIL["fields"], "blurb": {"selector": ".blurb", "required": True}}}
    result = run(make_recipe([listing], detail=detail))
    assert [(item["title"], item["blurb"], item["heading"]) for item in result.items] == [
        ("plain", "About it.", "untitled"), ("gone", None, None)]  # a page we never saw proves nothing
    assert result.dropped == 1


def test_item_element_can_be_the_link_and_the_whole_page_can_be_read(site: Site, make_recipe: MakeRecipe) -> None:
    listing = site.page("/list", '<a class="card" href="d">One</a>')
    site.page("/d", "<title>Page title</title>")
    result = run(make_recipe([listing], items={"selector": "a.card", "fields": {"name": {"selector": None}}},
                             detail={"fields": {"page_title": "title"}}))
    assert result.items == [{"name": "One", "page_title": "Page title"}]


def test_columns_keep_recipe_order(site: Site, make_recipe: MakeRecipe, tmp_path: Path) -> None:
    result = run_recipe(make_recipe([site.url("/page-3.html")], detail=DETAIL, output={"include_source": True}))
    assert result.output_path is not None
    with result.output_path.open(newline="", encoding="utf-8") as handle:
        assert next(csv.reader(handle)) == ["sku", "title", "price", "blurb", "heading", "source_url"]


@pytest.mark.parametrize(
    ("detail", "message"),
    [
        ({"fields": {"title": "h1"}}, "detail.fields.title: the name is already used in items.fields"),
        ({"fields": {"source_url": "h1"}}, "detail.fields.source_url: the name is taken"),
        ({"link": "a["}, "detail.fields must be a non-empty mapping"),
        ({"link": "a[", "fields": {"x": "h1"}}, "detail.link is not a valid CSS selector"),
        ({"fields": {"x": {"typ": "int"}}}, "detail.fields.x: unknown key 'typ'"),
        ({"follow": "a", "fields": {"x": "h1"}}, "detail: unknown key 'follow'"),
        ({"attr": 3, "fields": {"x": "h1"}}, "detail.attr must be an attribute name"),
        (["a"], "'detail' must be a mapping"),
    ],
)
def test_invalid_detail_sections_are_rejected(make_recipe: MakeRecipe, detail: Any, message: str) -> None:
    with pytest.raises(RecipeError) as excinfo:
        make_recipe(["http://127.0.0.1/"], detail=detail, output={"include_source": True})
    assert message in str(excinfo.value)
