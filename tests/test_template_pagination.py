"""Pagination by counting up a URL template."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from conftest import EXAMPLES, Site, book
from scrapekit.cli import main
from scrapekit.engine import CrawlResult, crawl
from scrapekit.errors import RecipeError
from scrapekit.recipe import PaginationSpec, Recipe

MakeRecipe = Callable[..., Recipe]


def run(recipe: Recipe) -> CrawlResult:
    return asyncio.run(crawl(recipe))


def catalogue(site: Site, *numbers: int) -> str:
    """``/list?page=N`` has one book for each of ``numbers`` and no items otherwise."""
    site.page("/list", "<p>nothing here</p>")
    for number in numbers:
        site.page(f"/list?page={number}", book(f"Book {number}"))
    return site.url("/list")


def template(**options: Any) -> dict[str, Any]:
    return {"next": None, "template": "?page={n}", **options}


def targets(site: Site) -> list[str]:
    return [hit.target for hit in site.hits if hit.path != "/robots.txt"]


def test_counts_up_until_a_page_has_no_items(site: Site, make_recipe: MakeRecipe) -> None:
    result = run(make_recipe([catalogue(site, 1, 2, 3)], pagination=template()))
    assert [item["title"] for item in result.items] == ["Book 1", "Book 2", "Book 3"]
    # The start URL is only the base of the template; it is not requested itself.
    assert targets(site) == ["/list?page=1", "/list?page=2", "/list?page=3", "/list?page=4"]
    assert result.ok


def test_start_step_and_inclusive_stop(site: Site, make_recipe: MakeRecipe) -> None:
    result = run(make_recipe([catalogue(site, *range(0, 100, 10))], pagination=template(start=0, step=20, stop=40)))
    assert targets(site) == ["/list?page=0", "/list?page=20", "/list?page=40"]
    assert len(result.items) == 3


def test_max_pages_is_a_hard_limit(site: Site, make_recipe: MakeRecipe) -> None:
    run(make_recipe([catalogue(site, *range(1, 50))], pagination=template(max_pages=2, stop=40)))
    assert targets(site) == ["/list?page=1", "/list?page=2"]


@pytest.mark.parametrize("options", [
    {"template": "?page={n}"}, {"template": "?offset={n}", "start": 0, "step": 25}, {"template": "/p1{n}/list", "start": 9},
    {"template": "{n}/{n}.html", "start": 95}, {"template": "?a=2&p={n}&b=3", "start": 3, "step": 7},
    {"template": "http://x.test/{n}/../p-{n}?q=\u00e9", "start": 998}])
def test_the_place_of_a_page_is_read_from_its_address(options: dict[str, Any]) -> None:
    start_url = "http://x.test/shop1/index2.html"
    pagination = PaginationSpec(max_pages=100_000, **options)
    for index in (0, 1, 2, 9, 10, 99, 12_345, 99_999):
        url = pagination.template_url(start_url, index)
        assert url is not None and pagination.template_index(start_url, url) == index
    beyond = pagination.template_url(start_url, 100_000)
    assert beyond is not None and pagination.template_index(start_url, beyond) is None
    assert replace(pagination, max_pages=100_001).template_index(start_url, beyond) == 100_000


@pytest.mark.parametrize("query", ["?page=", "?page=x", "?page=04", "?page=3", "?page=-1", "?page=14", "?page=4&b=1", "?p=4",
                                   "?page=\u0664", "?page=" + "9" * 5000, "", "#4"])
def test_an_address_that_is_no_page_of_the_template_has_no_place(query: str) -> None:
    pagination = PaginationSpec(template="?page={n}", start=2, step=2, stop=12)
    assert pagination.template_index("http://x.test/list", f"http://x.test/list{query}") is None
    assert pagination.template_index("http://x.test/list", "http://x.test/list?page=4") == 1  # the control


def test_a_page_whose_items_were_all_dropped_is_not_empty(site: Site, make_recipe: MakeRecipe) -> None:
    start = catalogue(site, 1, 2, 3)
    site.page("/list?page=2", book("No price").replace("$ 1.00", "ask"))
    result = run(make_recipe([start], pagination=template()))
    assert [item["title"] for item in result.items] == ["Book 1", "Book 3"]


def test_a_site_that_repeats_its_last_page_does_not_loop(site: Site, make_recipe: MakeRecipe) -> None:
    site.page("/list", book("Always the same"))
    result = run(make_recipe([site.url("/list")], pagination=template()))
    assert len(result.items) == 1
    assert [page.outcome for page in result.pages] == ["ok", "end"]


def test_not_found_ends_the_list_unless_the_page_was_promised(site: Site, make_recipe: MakeRecipe) -> None:
    pages = {"next": None, "template": "page-{n}.html", "start": 2}  # the bundled site: page-2 and page-3
    result = run(make_recipe([site.url("/index.html")], pagination=pages))
    assert result.ok and len(result.items) == 7
    assert [page.outcome for page in result.pages] == ["ok", "ok", "end"]
    assert result.urls[-1].outcome == "end"

    promised = run(make_recipe([site.url("/index.html")], pagination={**pages, "stop": 4}))
    assert [page.detail for page in promised.errors] == ["HTTP 404"]
    first = run(make_recipe([site.url("/index.html")], pagination={**pages, "start": 8}))
    assert not first.ok  # not even the first page exists: that is a mistake, not an end


def test_disallowed_and_offsite_template_pages_are_not_requested(site: Site, make_recipe: MakeRecipe) -> None:
    result = run(make_recipe([site.url("/")], pagination=template(template="/private/{n}.html")))
    assert [page.outcome for page in result.pages] == ["blocked"]
    assert site.paths() == []


def test_a_template_that_leaves_the_allowed_hosts_is_rejected_by_validation(site: Site, make_recipe: MakeRecipe) -> None:
    with pytest.raises(RecipeError, match="pagination.template leads to localhost:1"):
        make_recipe([site.url("/")], pagination=template(template="http://localhost:1/{n}"))
    recipe = make_recipe([site.url("/")], pagination=template(template="http://localhost:1/{n}"),
                         allowed_hosts=["localhost:1"])
    assert recipe.pagination.template_url(site.url("/"), 0) == "http://localhost:1/1"


def test_check_shows_and_probes_the_first_template_page(site: Site, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                       capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(tmp_path)
    text = (EXAMPLES / "books.yml").read_text(encoding="utf-8")
    recipe = tmp_path / "numbered.yml"
    recipe.write_text(text.replace("  next: a.next\n", '  template: "page-{n}.html"\n  start: 2\n'), encoding="utf-8")
    assert main(["check", str(recipe), "--probe", "--var", f"base_url={site.base_url}"]) == 0
    out = capsys.readouterr().out
    assert "pagination:  'page-{n}.html' from 2 until a page has no items, at most 10 page(s)" in out
    assert f"first page: {site.base_url}/page-2.html" in out
    assert f"next page:  {site.base_url}/page-3.html" in out
    assert site.paths() == ["/page-2.html"]


@pytest.mark.parametrize(
    ("pagination", "message"),
    [
        ({"next": "a", "template": "?p={n}"}, "are alternatives"),
        ({"next": None, "template": "?p=1"}, "must be a URL containing '{n}'"),
        ({"next": None, "template": 5}, "must be a URL containing '{n}'"),
        ({"next": None, "template": "ftp://x.test/{n}"}, "does not give an http(s) URL"),
        ({"next": None, "template": "?p={n}", "step": 0}, "pagination.step must be an integer >= 1"),
        ({"next": None, "template": "?p={n}", "start": 5, "stop": 4}, "pagination.stop must be an integer >= 5"),
        ({"next": "a", "start": 2}, "pagination.start only applies together with pagination.template"),
    ],
)
def test_invalid_templates_are_rejected(make_recipe: MakeRecipe, pagination: dict[str, Any], message: str) -> None:
    with pytest.raises(RecipeError) as excinfo:
        make_recipe(["http://127.0.0.1/list"], pagination=pagination)
    assert message in str(excinfo.value)
