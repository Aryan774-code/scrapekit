"""The JSON run report, the response-size limit and formula escaping."""

from __future__ import annotations

import asyncio
import csv
import gzip
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from conftest import EXAMPLES, Site, book
from scrapekit.cli import main
from scrapekit.engine import crawl, run_recipe
from scrapekit.errors import RecipeError, ScrapekitError
from scrapekit.fetcher import MAX_ROBOTS_BYTES
from scrapekit.recipe import Recipe

MakeRecipe = Callable[..., Recipe]


def report_for(recipe: Recipe, path: Path, **kwargs: Any) -> dict[str, Any]:
    run_recipe(recipe, report_path=path, **kwargs)
    return json.loads(path.read_text(encoding="utf-8"))


def test_report_lists_every_url_with_its_outcome(site: Site, make_recipe: MakeRecipe, tmp_path: Path) -> None:
    listing = site.page("/list", book("One", "/moved.html") + book("Two", "/private/staff-picks.html") + book("Three"))
    recipe = make_recipe([site.url("/flaky.html"), site.url("/broken.html"), listing], pagination={"next": None},
                         items={"fields": {"title": "h2 a"}}, detail={"link": "h2 a", "fields": {"heading": "h1"}})
    report = report_for(recipe, tmp_path / "reports" / "run.json")

    urls = {(entry["kind"], entry["url"].removeprefix(site.base_url)): entry for entry in report["urls"]}
    robots = urls["robots", "/robots.txt"]
    assert (robots["outcome"], robots["status"], robots["source"]) == ("ok", 200, "network")
    flaky = urls["page", "/flaky.html"]
    assert (flaky["outcome"], flaky["status"], flaky["attempts"], flaky["items"]) == ("ok", 200, 3, 4)
    assert flaky["seconds"] > 0
    broken = urls["page", "/broken.html"]
    assert (broken["outcome"], broken["status"], broken["attempts"]) == ("error", 500, 3)
    assert broken["detail"] == "HTTP 500 after 3 attempt(s)"
    moved = urls["detail", "/moved.html"]
    assert (moved["outcome"], moved["status"]) == ("redirect", 302)
    assert urls["detail", "/page-3.html"]["outcome"] == "ok"
    blocked = urls["detail", "/private/staff-picks.html"]
    assert (blocked["outcome"], blocked["status"], blocked["source"], blocked["attempts"]) == ("blocked", None, None, 0)

    totals = report["totals"]
    assert totals["urls"] == len(report["urls"]) - 1  # robots.txt is counted separately
    assert totals["urls"] == sum(totals[name] for name in ("ok", "redirect", "blocked", "error", "skipped", "end"))
    assert totals["page_requests"] == len(site.paths())
    assert (totals["robots_requests"], totals["retries"], totals["blocked"], totals["error"]) == (1, 4, 1, 1)
    assert totals["items"] == 7
    assert totals["items_without_detail"] == len(report["detail_problems"]) == 2
    assert report["detail_problems"][0]["reason"] == "disallowed by robots.txt"
    assert report["recipe"] == "test" and report["started_at"].endswith("+00:00")
    assert report["output"] == {"path": str(tmp_path / "out" / "items.csv"), "format": "csv", "partial_path": None}


def test_report_shows_cache_hits(site: Site, make_recipe: MakeRecipe, tmp_path: Path) -> None:
    recipe = make_recipe([site.url("/page-3.html")])
    run_recipe(recipe)
    report = report_for(recipe, tmp_path / "run.json")
    page = report["urls"][1]
    assert (page["source"], page["status"], page["attempts"]) == ("cache", 200, 0)
    assert report["totals"]["cache_hits"] == 1 and report["totals"]["page_requests"] == 0


def test_report_records_an_unreachable_host(make_recipe: MakeRecipe, tmp_path: Path) -> None:
    recipe = make_recipe(["http://127.0.0.1:9/"], request={"retries": 0, "timeout": 2})
    report = report_for(recipe, tmp_path / "run.json")
    robots, page = report["urls"]
    assert (robots["kind"], robots["outcome"], robots["status"]) == ("robots", "error", None)
    assert page["outcome"] == "blocked" and "robots.txt unreachable" in page["detail"]


def test_report_from_the_command_line(site: Site, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                      capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(tmp_path)
    recipe, variable = str(EXAMPLES / "books_detail.yml"), f"base_url={site.base_url}"
    assert main(["check", recipe, "--probe", "--var", variable]) == 0
    out = capsys.readouterr().out
    assert "detail:      follow h2 a @href, read article.book-detail" in out
    assert f"detail:     {site.base_url}/books/pl-001.html [ok]" in out
    assert site.paths() == ["/index.html", "/books/pl-001.html"]

    assert main(["run", recipe, "--var", variable, "--max-pages", "1", "--report", "run.json"]) == 0
    out = capsys.readouterr().out
    assert "Done: 4 item(s) from 1 page(s)" in out
    assert "detail pages: 4, items kept without detail fields: 0" in out
    assert "Wrote run.json (run report)" in out
    assert json.loads(Path("run.json").read_text(encoding="utf-8"))["totals"]["ok"] == 5


def test_report_and_output_must_be_different_files(site: Site, make_recipe: MakeRecipe, tmp_path: Path) -> None:
    recipe = make_recipe([site.url("/index.html")])
    with pytest.raises(ScrapekitError, match="cannot both be written"):
        run_recipe(recipe, report_path=tmp_path / "out" / ".." / "out" / "items.csv")
    assert site.hits == []


# -- response size -----------------------------------------------------------


def test_oversized_pages_are_errors_and_are_not_retried(site: Site, make_recipe: MakeRecipe) -> None:
    padding = "<p>" + "x" * 5000
    declared = site.page("/declared", book("One") + padding)
    bomb = site.page("/bomb", gzip.compress((book("Two") + padding).encode()), **{"Content-Encoding": "gzip"})
    small = site.page("/small", book("Three"))
    recipe = make_recipe([declared, bomb, small], request={"max_bytes": 2000}, pagination={"next": None})
    result = asyncio.run(crawl(recipe))
    assert [page.outcome for page in result.pages] == ["error", "error", "ok"]
    assert {page.detail for page in result.errors} == {"response is larger than request.max_bytes (2000)"}
    assert (site.count("/declared"), site.count("/bomb")) == (1, 1)

    unlimited = make_recipe([declared, bomb], request={"max_bytes": None}, pagination={"next": None})
    assert len(asyncio.run(crawl(unlimited)).items) == 2
    with pytest.raises(RecipeError, match="request.max_bytes must be an integer >= 1"):
        make_recipe([small], request={"max_bytes": 0})


def test_huge_robots_file_still_applies_its_first_rules(site: Site, make_recipe: MakeRecipe) -> None:
    rules = "User-agent: *\nDisallow: /private/\n" + "# filler\n" * (MAX_ROBOTS_BYTES // 9 + 10) + "Disallow: /\n"
    site.robots_override = (200, rules)
    result = asyncio.run(crawl(make_recipe([site.url("/private/staff-picks.html"), site.url("/page-3.html")])))
    assert [page.outcome for page in result.pages] == ["blocked", "ok"]


# -- spreadsheet formulas ----------------------------------------------------


def test_formulas_are_escaped_only_on_request(site: Site, make_recipe: MakeRecipe) -> None:
    page = site.page("/f", book('=HYPERLINK("http://a.test")') + book("-5") + book("Plain = text"))
    titles = []
    for escape in (False, True):
        result = run_recipe(make_recipe([page], output={"escape_formulas": escape}))
        assert result.output_path is not None
        with result.output_path.open(newline="", encoding="utf-8") as handle:
            titles.append([row["title"] for row in csv.DictReader(handle)])
    assert titles == [['=HYPERLINK("http://a.test")', "-5", "Plain = text"],
                      ['\'=HYPERLINK("http://a.test")', "'-5", "Plain = text"]]


@pytest.mark.parametrize("path", ["/broken.html", "/private/staff-picks.html"])
def test_a_run_that_fetched_nothing_keeps_the_previous_output(
    site: Site, make_recipe: MakeRecipe, tmp_path: Path, path: str
) -> None:
    output = tmp_path / "out" / "items.csv"
    output.parent.mkdir()
    output.write_text("title\nfrom an earlier run\n", encoding="utf-8")
    report_path = tmp_path / "run.json"
    result = run_recipe(make_recipe([site.url(path)]), report_path=report_path)
    assert not result.ok
    assert result.output_path is None
    assert output.read_text(encoding="utf-8") == "title\nfrom an earlier run\n"
    assert json.loads(report_path.read_text(encoding="utf-8"))["output"]["path"] is None


def test_an_unreachable_site_makes_the_command_fail(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    output = tmp_path / "books.csv"
    output.write_text("keep me", encoding="utf-8")
    recipe = str(EXAMPLES / "books.yml")
    # Port 9 on the loopback interface: nothing listens there, so the connection is refused.
    assert main(["run", recipe, "--var", "base_url=http://127.0.0.1:9", "--no-cache", "-o", str(output)]) == 1
    assert "No page was fetched" in capsys.readouterr().out
    assert output.read_text(encoding="utf-8") == "keep me"
