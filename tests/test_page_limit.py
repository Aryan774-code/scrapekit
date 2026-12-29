"""``request.max_total_pages``: one limit for every page a run asks for."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from conftest import EXAMPLES, Site, book
from scrapekit.cli import main
from scrapekit.engine import run_recipe
from scrapekit.errors import RecipeError
from scrapekit.recipe import Recipe

MakeRecipe = Callable[..., Recipe]
DETAIL = {"link": "h2 a", "fields": {"blurb": ".blurb"}}


def test_the_default_is_ten_thousand_pages_and_the_bounds_are_checked(make_recipe: MakeRecipe) -> None:
    assert make_recipe(["http://127.0.0.1/"]).request.max_total_pages == 10_000
    for bad in (0, -1, True, 2.5, 1_000_001, "7"):
        with pytest.raises(RecipeError, match="request.max_total_pages must be an integer >= 1 and <= 1e"):
            make_recipe(["http://127.0.0.1/"], request={"max_total_pages": bad})


def test_listing_pages_of_all_start_urls_share_one_limit(site: Site, make_recipe: MakeRecipe) -> None:
    starts = [site.url("/index.html"), site.url("/page-2.html"), site.url("/page-3.html")]
    result = run_recipe(make_recipe(starts, request={"max_total_pages": 2}, pagination={"next": None}))
    assert len(site.paths()) == 2
    assert (result.page_limit, result.pages_left_out, result.item_count) == (2, 1, 8)
    assert result.ok  # a limit that was reached is not a failure


def test_detail_pages_count_and_items_beyond_the_limit_keep_their_listing_fields(
        site: Site, make_recipe: MakeRecipe, tmp_path: Path) -> None:
    recipe = make_recipe([site.url("/index.html")], detail=DETAIL, request={"max_total_pages": 3, "concurrency": 1})
    lines: list[str] = []
    result = run_recipe(recipe, report=lines.append, report_path=tmp_path / "run.json")
    assert sorted(site.paths()) == ["/books/pl-001.html", "/books/pl-002.html", "/index.html"]
    assert [item["blurb"] is not None for item in result.items] == [True, True, False, False]
    assert [problem.reason for problem in result.detail_problems] == [
        "not fetched: the run reached request.max_total_pages (3)"] * 2
    assert result.pages_left_out == 3  # two detail pages and the second listing page
    assert lines[-1] == "  limit    request.max_total_pages (3) reached; 3 URL(s) were not fetched"
    totals = json.loads((tmp_path / "run.json").read_text(encoding="utf-8"))["totals"]
    assert (totals["max_total_pages"], totals["urls_not_fetched"]) == (3, 3)
    assert len([record for record in result.urls if record.kind != "robots"]) == 3  # no record for a URL left out


def test_pages_answered_by_the_cache_count_too(site: Site, make_recipe: MakeRecipe) -> None:
    run_recipe(make_recipe([site.url("/index.html")]))
    site.hits.clear()
    result = run_recipe(make_recipe([site.url("/index.html")], request={"max_total_pages": 2}))
    assert (site.paths(), result.stats.cache_hits, result.pages_left_out, result.item_count) == ([], 2, 1, 8)


def test_sitemap_files_count(site: Site, make_recipe: MakeRecipe) -> None:
    site.robots_override = (200, f"Sitemap: {site.url('/map.xml')}\n")
    site.page("/map.xml", "<urlset>" + "".join(f"<url><loc>{site.url(f'/page-{n}.html')}</loc></url>" for n in (2, 3))
              + "</urlset>", content_type="application/xml")
    recipe = make_recipe([{"sitemap": site.url("/")}], request={"max_total_pages": 2}, pagination={"next": None})
    result = run_recipe(recipe)
    assert site.paths() == ["/map.xml", "/page-2.html"] and result.pages_left_out == 1

    site.hits.clear()
    result = run_recipe(make_recipe([site.url("/index.html"), {"sitemap": site.url("/")}],
                                    request={"max_total_pages": 1}, cache={"enabled": False}))
    assert site.paths() == ["/map.xml"]  # sitemaps are read first, and this one used the limit up
    assert [(page.kind, page.outcome) for page in result.pages] == [("sitemap", "ok")] and not result.ok


def test_a_resumed_run_counts_the_pages_of_the_interrupted_one(site: Site, make_recipe: MakeRecipe) -> None:
    for number in range(1, 6):
        following = f'<a class="next" href="/chain-{number + 1}.html">next</a>' if number < 5 else ""
        site.page(f"/chain-{number}.html", book(f"Book {number}") + following)

    def interrupt(line: str) -> None:
        if "/chain-3.html" in line:
            raise KeyboardInterrupt

    recipe = make_recipe([site.url("/chain-1.html")], request={"max_total_pages": 4})
    with pytest.raises(KeyboardInterrupt):
        run_recipe(recipe, report=interrupt)
    site.hits.clear()
    result = run_recipe(recipe, resume=True, use_cache=False)
    assert site.paths() == ["/chain-3.html", "/chain-4.html"]  # pages 1 and 2 are in the part file: 2 + 2 = 4
    assert (result.item_count, result.resumed_items, result.pages_left_out) == (4, 2, 1)


def test_the_command_line_overrides_and_reports_the_limit(site: Site, tmp_path: Path,
                                                         monkeypatch: pytest.MonkeyPatch,
                                                         capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(tmp_path)
    arguments = ["run", str(EXAMPLES / "books_detail.yml"), "--var", f"base_url={site.base_url}", "-q"]
    assert main([*arguments, "--max-total-pages", "0"]) == 2
    assert "--max-total-pages must be between 1 and 1000000" in capsys.readouterr().err
    assert main([*arguments, "--max-total-pages", "4"]) == 0
    out = capsys.readouterr().out
    assert "stopped at request.max_total_pages (4): 2 URL(s) were not fetched" in out
    assert len(site.paths()) == 4

    assert main(["check", str(EXAMPLES / "books.yml")]) == 0
    assert "  page limit:  10000 page(s) per run, of every kind" in capsys.readouterr().out
