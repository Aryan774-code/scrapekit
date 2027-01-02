"""Start URLs from the sitemaps that robots.txt names."""

from __future__ import annotations

import asyncio
import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from conftest import EXAMPLES, SITE_DIR, Site
from scrapekit.cli import main
from scrapekit.engine import CrawlResult, crawl, run_recipe
from scrapekit.errors import RecipeError
from scrapekit.recipe import Recipe, SitemapSpec
from scrapekit.sitemap import MAX_SITEMAP_FILES, locations

MakeRecipe = Callable[..., Recipe]
DETAIL_ITEMS = {"selector": "article.book-detail", "fields": {"sku": {"attr": "data-sku"}, "title": "h2"}}


def run(recipe: Recipe, **kwargs: Any) -> CrawlResult:
    return asyncio.run(crawl(recipe, **kwargs))


def urlset(*urls: str) -> str:
    entries = "".join(f"<url><loc>{url}</loc><lastmod>2026-01-01</lastmod></url>" for url in urls)
    return f'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{entries}</urlset>'


def with_sitemaps(site: Site, *sitemaps: str) -> None:
    lines = "".join(f"Sitemap: {url}\n" for url in sitemaps)
    site.robots_override = (200, f"User-agent: *\nDisallow: /private/\n{lines}")


def sitemap_recipe(make_recipe: MakeRecipe, site: Site, **entry: Any) -> Recipe:
    return make_recipe([{"sitemap": site.url("/"), **entry}], items=DETAIL_ITEMS, pagination={"next": None})


def test_locations() -> None:
    text = """<urlset>
      <!-- <url><loc>http://a.test/commented-out</loc></url> -->
      <url><loc> http://a.test/a?x=1&amp;y=2 </loc></url>
      <url><LOC><![CDATA[http://a.test/b?x=1&y=2]]></LOC></url>
      <url><loc></loc></url>
      <url><image:loc>http://a.test/picture.png</image:loc></url>
    </urlset>"""
    assert locations(text) == ["http://a.test/a?x=1&y=2", "http://a.test/b?x=1&y=2"]
    assert locations("<!DOCTYPE x [<!ENTITY a 'aaaa'>]><urlset><url><loc>&a;</loc></url></urlset>") == ["&a;"]


def test_start_urls_come_from_the_sitemap(site: Site, make_recipe: MakeRecipe, tmp_path: Path) -> None:
    port = site.base_url.rsplit(":", 1)[1]
    with_sitemaps(site, site.url("/sitemap.xml"))
    site.page("/sitemap.xml", urlset(
        site.url("/books/pl-002.html"),
        site.url("/books/pl-001.html"),
        f"http://localhost:{port}/books/pl-003.html",  # another host: left out
        site.url("/private/staff-picks.html"),  # listed, but robots.txt still decides
        site.url("/books/pl-002.html"),  # listed twice
        "mailto:nobody@a.test",
    ), "application/xml")
    recipe = sitemap_recipe(make_recipe, site)
    assert recipe.start_urls == () and recipe.sitemaps == (SitemapSpec(site=site.url("/")),)
    result = run_recipe(recipe, report_path=tmp_path / "run.json")

    assert [item["sku"] for item in result.items] == ["PL-002", "PL-001"]  # the order of the sitemap
    # robots.txt, then the sitemap, then the pages. The two pages are requested concurrently, 2 ms apart, so
    # the server may see them in either order; the order of the items above is what is promised.
    assert site.paths(include_robots=True)[:2] == ["/robots.txt", "/sitemap.xml"]
    assert sorted(site.paths()[1:]) == ["/books/pl-001.html", "/books/pl-002.html"]
    assert [(page.kind, page.outcome) for page in result.pages] == [
        ("sitemap", "ok"), ("page", "ok"), ("page", "ok"), ("page", "blocked")]
    assert result.pages[0].detail == "3 of 6 URL(s) kept"
    assert len(result.fetched) == 2 and result.ok
    report = json.loads((tmp_path / "run.json").read_text(encoding="utf-8"))
    sitemap = next(entry for entry in report["urls"] if entry["kind"] == "sitemap")
    assert (sitemap["outcome"], sitemap["status"], sitemap["detail"]) == ("ok", 200, "3 of 6 URL(s) kept")


def test_match_and_limit_narrow_the_urls_down(site: Site, make_recipe: MakeRecipe) -> None:
    with_sitemaps(site, site.url("/sitemap.xml"))
    site.page("/sitemap.xml", urlset(*(site.url(path) for path in (
        "/index.html", "/books/pl-001.html", "/books/pl-002.html", "/books/pl-003.html", "/page-2.html"))),
        "text/xml")
    result = run(sitemap_recipe(make_recipe, site, match="/books/*", limit=2))
    # The two book pages are requested concurrently, 2 ms apart; the server may see them in either order.
    assert site.paths()[0] == "/sitemap.xml"
    assert sorted(site.paths()[1:]) == ["/books/pl-001.html", "/books/pl-002.html"]
    assert [item["sku"] for item in result.items] == ["PL-001", "PL-002"]


def test_a_sitemap_index_is_followed_but_not_to_other_hosts(site: Site, make_recipe: MakeRecipe) -> None:
    port = site.base_url.rsplit(":", 1)[1]
    with_sitemaps(site, site.url("/index.xml"), f"http://localhost:{port}/elsewhere.xml")
    site.page("/index.xml", "<sitemapindex>"
              f"<sitemap><loc>{site.url('/part-1.xml')}</loc></sitemap>"
              f"<sitemap><loc>{site.url('/missing.xml')}</loc></sitemap>"
              f"<sitemap><loc>{site.url('/index.xml')}</loc></sitemap>"  # points back at itself
              "</sitemapindex>", "application/xml")
    site.page("/part-1.xml", urlset(site.url("/books/pl-004.html")), "application/xml")
    result = run(sitemap_recipe(make_recipe, site))

    assert site.paths() == ["/index.xml", "/part-1.xml", "/missing.xml", "/books/pl-004.html"]
    outcomes = {page.url.removeprefix(site.base_url): page.outcome for page in result.pages if page.kind == "sitemap"}
    assert outcomes == {"/index.xml": "ok", f"http://localhost:{port}/elsewhere.xml": "skipped",
                        "/part-1.xml": "ok", "/missing.xml": "error"}
    assert [item["sku"] for item in result.items] == ["PL-004"]
    assert not result.ok  # a sitemap that could not be read is a failure of the run


@pytest.mark.parametrize("files", [MAX_SITEMAP_FILES - 1, MAX_SITEMAP_FILES + 3])  # the index is a file as well
def test_sitemap_files_beyond_the_limit_are_in_the_report(site: Site, make_recipe: MakeRecipe, tmp_path: Path,
                                                          files: int) -> None:
    with_sitemaps(site, site.url("/index.xml"))
    names = [f"/part-{number}.xml" for number in range(files)]
    site.page("/index.xml", "<sitemapindex>" + "".join(f"<sitemap><loc>{site.url(name)}</loc></sitemap>"
                                                       for name in [*names, names[0]]) + "</sitemapindex>")
    for name in names:
        site.page(name, urlset(site.url("/books/pl-004.html")))
    result = run_recipe(sitemap_recipe(make_recipe, site), report_path=tmp_path / "run.json")
    left = files - (MAX_SITEMAP_FILES - 1)
    report = json.loads((tmp_path / "run.json").read_text(encoding="utf-8"))
    skipped = [(entry["url"], entry["kind"]) for entry in report["urls"] if entry["outcome"] == "skipped"]
    assert skipped == ([(site.url(names[-left]), "sitemap")] if left else [])
    assert report["totals"]["skipped"] == len(skipped) and len(site.paths()) == MAX_SITEMAP_FILES + 1
    reasons = [page.detail for page in result.pages if page.outcome == "skipped"]
    assert reasons == ([f"{left} sitemap file(s) were not read, this one first: at most 20 are read per entry"]
                       if left else [])
    assert result.ok  # like the other limits, it is no failure


def test_a_site_without_a_sitemap_line_gives_nothing(site: Site, make_recipe: MakeRecipe) -> None:
    result = run_recipe(sitemap_recipe(make_recipe, site))  # the override-free fixture names port 8765 only
    assert site.paths() == []
    assert result.output_path is None and not result.ok
    site.robots_override = (200, "User-agent: *\nDisallow:\n")
    result = run(sitemap_recipe(make_recipe, site))
    assert [(page.kind, page.outcome, page.detail) for page in result.pages] == [
        ("sitemap", "skipped", "robots.txt names no sitemap")]


def test_literal_urls_and_sitemaps_can_be_mixed(site: Site, make_recipe: MakeRecipe) -> None:
    with_sitemaps(site, site.url("/sitemap.xml"))
    site.page("/sitemap.xml", urlset(site.url("/books/pl-005.html"), site.url("/books/pl-006.html")), "text/xml")
    recipe = make_recipe([site.url("/books/pl-006.html"), {"sitemap": site.url("/index.html")}], items=DETAIL_ITEMS,
                         pagination={"next": None})
    assert [item["sku"] for item in run(recipe).items] == ["PL-006", "PL-005"]


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ({"sitemap": "example.test"}, "must be an absolute http(s) URL"),
        ({"sitemap": "http://a.test/", "limit": 0}, "start_urls sitemap.limit must be an integer >= 1"),
        ({"sitemap": "http://a.test/", "match": 5}, "'match' must be a pattern"),
        ({"sitemap": "http://a.test/", "depth": 2}, "unknown key 'depth'"),
        ({"site": "http://a.test/"}, "unknown key 'site'"),
    ],
)
def test_invalid_sitemap_entries_are_rejected(make_recipe: MakeRecipe, entry: dict[str, Any], message: str) -> None:
    with pytest.raises(RecipeError) as excinfo:
        make_recipe([entry])
    assert message in str(excinfo.value)


def test_the_bundled_sitemap_example(serve: Callable[[Path], Site], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                     capsys: pytest.CaptureFixture[str]) -> None:
    """examples/books_sitemap.yml against a copy of the fixture site whose sitemap names the test port."""
    copy = tmp_path / "site"
    shutil.copytree(SITE_DIR, copy)
    site = serve(copy)
    for name in ("robots.txt", "sitemap.xml"):
        text = (copy / name).read_text(encoding="utf-8")
        assert "http://127.0.0.1:8765" in text
        (copy / name).write_text(text.replace("http://127.0.0.1:8765", site.base_url), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    recipe = str(EXAMPLES / "books_sitemap.yml")
    variable = f"base_url={site.base_url}"

    assert main(["check", recipe, "--var", variable]) == 0
    out = capsys.readouterr().out
    assert f"sitemap:     the sitemaps named in the robots.txt of {site.base_url}/ " in out
    assert "(only URLs matching '/books/*', at most 50 URL(s))" in out
    assert site.hits == []

    assert main(["check", recipe, "--var", variable, "--probe"]) == 0
    out = capsys.readouterr().out
    assert f"{site.base_url}/books/pl-001.html [HTTP 200]: 1 item(s) matched" in out

    assert main(["run", recipe, "--var", variable]) == 0
    out = capsys.readouterr().out
    assert "Recipe: books_sitemap (0 start URLs + 1 sitemap source, 4 request(s)/s per host)" in out
    assert "12 of 15 URL(s) kept]" in out
    assert "Done: 12 item(s) from 12 page(s)" in out
    rows = [json.loads(line) for line in Path("out/books_sitemap.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rows[0] == {"sku": "PL-001", "title": "The Quiet Orchard", "author": "Mira Halden",
                       "blurb": "A widow inherits an apple orchard in the hill country and spends one harvest season "
                                        "deciding whether to sell it.",
                       "source_url": f"{site.base_url}/books/pl-001.html"}
    assert len(rows) == 12
