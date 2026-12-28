"""Pagination by counting up a URL template."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from conftest import EXAMPLES, Site, book
from scrapekit.cli import main
from scrapekit.engine import CrawlResult, crawl
from scrapekit.errors import RecipeError
from scrapekit.recipe import Recipe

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
