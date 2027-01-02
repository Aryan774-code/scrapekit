"""``run --retry-failed REPORT``: only the failed pages, and a report is never trusted further than the recipe."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from conftest import Site, book
from scrapekit import load_retry_plan, scrape
from scrapekit.cli import main
from scrapekit.engine import run_recipe
from scrapekit.errors import ScrapekitError
from scrapekit.recipe import Recipe
from scrapekit.retry import RetryChain, RetryPlan, plan_retry
from scrapekit.writers import part_path_for

MakeRecipe = Callable[..., Recipe]
DETAIL = {"link": "h2 a", "selector": "article.book-detail", "fields": {"blurb": ".blurb"}}
SERVER_ERROR = (500, {"Content-Type": "text/plain"}, "server error")


def jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def first_run(recipe: Recipe, tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    """Run ``recipe`` with a report and return the report's path and content."""
    path = tmp_path / "first.report.json"
    run_recipe(recipe, report_path=path)
    return path, json.loads(path.read_text(encoding="utf-8"))


def retry_run(recipe: Recipe, source: Path, tmp_path: Path, **kwargs: Any) -> tuple[Any, dict[str, Any]]:
    path = tmp_path / "retry.report.json"
    result = run_recipe(recipe, retry=load_retry_plan(source, recipe), report_path=path, **kwargs)
    return result, json.loads(path.read_text(encoding="utf-8"))


def jsonl_recipe(make_recipe: MakeRecipe, tmp_path: Path, start_urls: list[str], **overrides: Any) -> Recipe:
    settings: dict[str, Any] = {"output": {"path": str(tmp_path / "out" / "items.jsonl"), "format": "jsonl"},
                                "request": {"retries": 0}}
    for key, value in overrides.items():
        settings[key] = {**settings[key], **value} if key in settings else value
    return make_recipe(start_urls, **settings)


# -- what is fetched ---------------------------------------------------------------------------


def test_a_failed_listing_page_is_fetched_again_and_its_chain_goes_on(site: Site, make_recipe: MakeRecipe,
                                                                      tmp_path: Path) -> None:
    recipe = jsonl_recipe(make_recipe, tmp_path, [site.url("/index.html")], cache={"enabled": False})
    site.routes["/page-2.html"] = SERVER_ERROR
    report_path, report = first_run(recipe, tmp_path)
    assert (report["totals"]["error"], report["totals"]["items"], report["exit_code"]) == (1, 4, 1)

    del site.routes["/page-2.html"]  # the site has recovered
    site.hits.clear()
    retry_recipe = jsonl_recipe(make_recipe, tmp_path, [site.url("/index.html")], cache={"enabled": False},
                                output={"path": str(tmp_path / "out" / "retry.jsonl"), "format": "jsonl"})
    result, retried = retry_run(retry_recipe, report_path, tmp_path)

    # robots.txt is asked again; the page that worked the first time is not.
    assert site.paths(include_robots=True) == ["/robots.txt", "/page-2.html", "/page-3.html"]
    assert result.ok and retried["exit_code"] == 0
    assert [item["sku"] for item in jsonl(tmp_path / "out" / "retry.jsonl")] == [
        "PL-005", "PL-006", "PL-007", "PL-008", "PL-009", "PL-011", "PL-012"]
    assert len(jsonl(tmp_path / "out" / "items.jsonl")) == 4  # the output of the first run is as it was
    assert retried["retry"] == {"report": str(report_path), "pages": 1, "detail_pages": 0,
                                "sitemaps_not_retried": 0, "unusable": 0, "unplaced": 0, "unfinished": [],
                                "unfinished_pages": [], "listing_errors": [], "already_fetched": []}
    assert report["retry"] is None


def test_a_failed_detail_page_is_fetched_again_for_the_items_that_link_to_it(site: Site, make_recipe: MakeRecipe,
                                                                            tmp_path: Path) -> None:
    recipe = jsonl_recipe(make_recipe, tmp_path, [site.url("/index.html")], detail=DETAIL,
                          pagination={"next": None})
    site.routes["/books/pl-002.html"] = SERVER_ERROR
    report_path, report = first_run(recipe, tmp_path)
    problems = report["detail_problems"]
    assert [(problem["outcome"], problem["url"]) for problem in problems] == [
        ("error", site.url("/books/pl-002.html"))]
    assert jsonl(tmp_path / "out" / "items.jsonl")[1]["blurb"] is None

    del site.routes["/books/pl-002.html"]
    site.hits.clear()
    retry_recipe = jsonl_recipe(make_recipe, tmp_path, [site.url("/index.html")], detail=DETAIL,
                                pagination={"next": None},
                                output={"path": str(tmp_path / "out" / "retry.jsonl"), "format": "jsonl"})
    result, retried = retry_run(retry_recipe, report_path, tmp_path)

    # The listing page comes from the cache; the only page request is the detail page that had failed.
    assert site.paths() == ["/books/pl-002.html"]
    items = jsonl(tmp_path / "out" / "retry.jsonl")
    assert [(item["sku"], item["blurb"][:16]) for item in items] == [("PL-002", "A popular accoun")]
    assert result.ok and retried["retry"]["detail_pages"] == 1 and retried["detail_problems"] == []


def test_only_request_failures_are_retried_not_blocked_or_missing_pages(site: Site, make_recipe: MakeRecipe,
                                                                       tmp_path: Path) -> None:
    listing = site.page("/list", book("Blocked", "/private/staff-picks.html") + book("No link", "mailto:a@b.example")
                        + book("No article", "/index.html"))
    recipe = jsonl_recipe(make_recipe, tmp_path, [listing, site.url("/private/staff-picks.html")], detail=DETAIL,
                          pagination={"next": None}, items={"fields": {"title": "h2 a"}})
    report_path, report = first_run(recipe, tmp_path)
    assert sorted(problem["outcome"] for problem in report["detail_problems"]) == ["blocked", "no_link", "no_match"]
    plan = load_retry_plan(report_path, recipe)
    assert (plan.chains, plan.pages, plan.detail_pages) == ([], 0, 0)


def test_a_report_without_failures_fetches_nothing_and_is_a_success(site: Site, make_recipe: MakeRecipe,
                                                                    tmp_path: Path) -> None:
    recipe = jsonl_recipe(make_recipe, tmp_path, [site.url("/index.html")], cache={"enabled": False})
    report_path, _ = first_run(recipe, tmp_path)
    site.hits.clear()
    output = tmp_path / "out" / "again.jsonl"
    report = scrape(recipe, output=output, retry_failed=report_path)
    assert site.hits == [] and not output.exists()
    assert (report["exit_code"], report["totals"]["items"], report["output"]["path"]) == (0, 0, None)


def test_a_page_of_a_url_template_is_continued_at_its_number(site: Site, make_recipe: MakeRecipe,
                                                             tmp_path: Path) -> None:
    for number in (1, 2, 3):
        site.page(f"/list?page={number}", book(f"Book {number}"))
    site.page("/list?page=4", "<p>no more</p>")
    recipe = jsonl_recipe(make_recipe, tmp_path, [site.url("/list")], cache={"enabled": False},
                          pagination={"next": None, "template": "?page={n}", "stop": 3},
                          items={"fields": {"title": "h2 a"}})
    working = site.routes["/list?page=2"]
    site.routes["/list?page=2"] = SERVER_ERROR
    report_path, report = first_run(recipe, tmp_path)
    assert report["totals"]["items"] == 1

    site.routes["/list?page=2"] = working
    site.hits.clear()
    result, _ = retry_run(recipe, report_path, tmp_path)
    assert [hit.target for hit in site.hits if hit.path != "/robots.txt"] == ["/list?page=2", "/list?page=3"]
    assert [item["title"] for item in result.items] == ["Book 2", "Book 3"]  # and "stop: 3" still holds


# -- what is written ---------------------------------------------------------------------------


@pytest.mark.parametrize("call", ["scrape", "run_recipe"])
def test_a_retry_from_python_never_replaces_a_file_it_was_not_told_to(site: Site, make_recipe: MakeRecipe,
                                                                      tmp_path: Path, call: str) -> None:
    recipe = jsonl_recipe(make_recipe, tmp_path, [site.url("/index.html")], cache={"enabled": False},
                          items={"fields": {"sku": {"attr": "data-sku"}}})
    site.routes["/page-3.html"] = SERVER_ERROR
    report_path, _ = first_run(recipe, tmp_path)
    del site.routes["/page-3.html"]
    out = tmp_path / "out"

    def retry(**named: Any) -> str:
        if call == "scrape":
            return str(scrape(recipe, retry_failed=report_path, **named)["output"]["path"])
        _, retried = retry_run(recipe, report_path, tmp_path, **named)
        return str(retried["output"]["path"])

    written = [retry(), retry(), retry()]
    assert written == [str(out / name) for name in ("items.retry.jsonl", "items.retry2.jsonl", "items.retry3.jsonl")]
    assert len(jsonl(out / "items.jsonl")) == 8  # the first run
    assert all([item["sku"] for item in jsonl(Path(path))] == ["PL-009", "PL-010", "PL-011", "PL-012"]
               for path in written)

    assert retry(output=out / "items.jsonl") == str(out / "items.jsonl")  # named by the caller: used as given
    assert len(jsonl(out / "items.jsonl")) == 4
    assert sorted(path.name for path in out.iterdir()) == [
        "items.jsonl", "items.retry.jsonl", "items.retry2.jsonl", "items.retry3.jsonl"]


# -- a retry is as polite as any other run ----------------------------------------------------


def two_failed_pages(site: Site, make_recipe: MakeRecipe, tmp_path: Path, **overrides: Any) -> tuple[Recipe, Path]:
    """A report in which /a.html and /b.html failed; both work afterwards."""
    for path in ("/a.html", "/b.html"):
        site.routes[path] = SERVER_ERROR
    recipe = jsonl_recipe(make_recipe, tmp_path, [site.url("/a.html"), site.url("/b.html")],
                          cache={"enabled": False}, pagination={"next": None}, **overrides)
    report_path, report = first_run(recipe, tmp_path)
    assert report["totals"]["error"] == 2
    for path in ("/a.html", "/b.html"):
        site.page(path, book(path))
    site.hits.clear()
    return recipe, report_path


def test_a_retry_obeys_a_robots_txt_that_now_disallows_the_page(site: Site, make_recipe: MakeRecipe,
                                                                tmp_path: Path) -> None:
    recipe, report_path = two_failed_pages(site, make_recipe, tmp_path)
    site.robots_override = (200, "User-agent: *\nDisallow: /a.html\n")
    result, retried = retry_run(recipe, report_path, tmp_path)
    assert site.paths(include_robots=True) == ["/robots.txt", "/b.html"]
    assert result.blocked == [site.url("/a.html")] and retried["totals"]["blocked"] == 1


def test_a_retry_fetches_nothing_when_robots_txt_cannot_be_read(site: Site, make_recipe: MakeRecipe,
                                                               tmp_path: Path) -> None:
    recipe, report_path = two_failed_pages(site, make_recipe, tmp_path)
    site.robots_override = (503, "down")
    result, _ = retry_run(recipe, report_path, tmp_path)
    assert site.paths() == [] and len(result.blocked) == 2 and not result.ok


def test_a_retry_keeps_the_crawl_delay_and_the_rate_limit(site: Site, make_recipe: MakeRecipe,
                                                          tmp_path: Path) -> None:
    recipe, report_path = two_failed_pages(site, make_recipe, tmp_path)
    site.robots_override = (200, "User-agent: *\nCrawl-delay: 0.3\n")
    retry_run(recipe, report_path, tmp_path)
    times = sorted(hit.time for hit in site.hits)  # two chains: either page may arrive first
    assert min(site.hits, key=lambda hit: hit.time).path == "/robots.txt" and len(times) == 3
    # Lower bounds with room for a coarse clock; the recipe's own interval is 2 ms, so 0.25 s is the Crawl-delay.
    assert all(later - earlier >= 0.25 for earlier, later in zip(times, times[1:]))

    recipe, report_path = two_failed_pages(site, make_recipe, tmp_path, request={"rate_limit": 4})
    site.robots_override = None
    retry_run(recipe, report_path, tmp_path)
    times = sorted(hit.time for hit in site.hits)  # two chains: either page may arrive first
    assert len(times) == 3 and all(later - earlier >= 0.2 for earlier, later in zip(times, times[1:]))


def test_a_retry_stops_at_the_page_limit(site: Site, make_recipe: MakeRecipe, tmp_path: Path) -> None:
    recipe, report_path = two_failed_pages(site, make_recipe, tmp_path)
    limited = jsonl_recipe(make_recipe, tmp_path, list(recipe.start_urls), cache={"enabled": False},
                           pagination={"next": None}, request={"max_total_pages": 1})
    result, retried = retry_run(limited, report_path, tmp_path)
    assert len(site.paths()) == 1 and result.pages_left_out == 1
    assert retried["totals"]["urls_not_fetched"] == 1


def test_a_retry_stops_at_max_pages_per_chain(site: Site, make_recipe: MakeRecipe, tmp_path: Path) -> None:
    recipe = jsonl_recipe(make_recipe, tmp_path, [site.url("/index.html")], cache={"enabled": False})
    site.routes["/index.html"] = SERVER_ERROR
    report_path, _ = first_run(recipe, tmp_path)
    del site.routes["/index.html"]
    site.hits.clear()
    short = jsonl_recipe(make_recipe, tmp_path, [site.url("/index.html")], cache={"enabled": False},
                         pagination={"max_pages": 2})
    retry_run(short, report_path, tmp_path)
    assert site.paths() == ["/index.html", "/page-2.html"]


# -- detail pages a retry does not get to --------------------------------------------------------


@pytest.fixture
def one_lost_detail(site: Site, make_recipe: MakeRecipe, tmp_path: Path) -> tuple[Recipe, Path]:
    """A list of three pages with two items each. The detail page of the second item failed; the site is well again."""
    for page in (1, 2, 3):
        link = f'<a class="next" href="/list{page + 1}">next</a>' if page < 3 else ""
        site.page(f"/list{page}", book(f"{page}a", f"/d{page}a") + book(f"{page}b", f"/d{page}b") + link)
        for letter in "ab":
            site.page(f"/d{page}{letter}", f"<article class='book-detail'><p class='blurb'>{page}{letter}</p></article>")
    recipe = jsonl_recipe(make_recipe, tmp_path, [site.url("/list1")], cache={"enabled": False}, detail=DETAIL,
                          items={"fields": {"title": "h2 a"}})
    working = site.routes["/d1b"]
    site.routes["/d1b"] = SERVER_ERROR
    report_path, report = first_run(recipe, tmp_path)
    assert (report["totals"]["items"], report["totals"]["error"]) == (6, 1)
    site.routes["/d1b"] = working
    site.hits.clear()
    return recipe, report_path


def retried_again(site: Site, recipe: Recipe, tmp_path: Path) -> tuple[Any, dict[str, Any], list[dict[str, Any]]]:
    """Retry from the report of the retry before this one: the result, the report and the items."""
    earlier = tmp_path / "earlier.report.json"
    (tmp_path / "retry.report.json").replace(earlier)
    site.hits.clear()
    result, report = retry_run(recipe, earlier, tmp_path)
    return result, report, jsonl(result.output_path)


def test_a_retry_of_a_retry_still_only_fetches_the_failed_detail_page(
        site: Site, one_lost_detail: tuple[Recipe, Path], tmp_path: Path) -> None:
    recipe, report_path = one_lost_detail
    working = site.routes["/list1"]
    site.routes["/list1"] = SERVER_ERROR
    result, report = retry_run(recipe, report_path, tmp_path)
    assert not result.ok and report["exit_code"] == 1
    assert [(entry["page_url"], entry["url"]) for entry in report["retry"]["unfinished"]] == [
        (site.url("/list1"), site.url("/d1b"))]
    assert report["retry"]["listing_errors"] == [site.url("/list1")]

    _, again = retry_run(recipe, tmp_path / "retry.report.json", tmp_path)  # it fails once more: nothing is lost
    assert again["retry"]["unfinished"] == report["retry"]["unfinished"]

    site.routes["/list1"] = working
    result, report, items = retried_again(site, recipe, tmp_path)
    assert site.paths() == ["/list1", "/d1b"]
    assert items == [{**items[0], "title": "1b", "blurb": "1b"}]
    assert result.ok and report["exit_code"] == 0 and report["retry"]["unfinished"] == []


def test_a_listing_page_that_failed_on_its_own_account_is_still_followed(
        site: Site, one_lost_detail: tuple[Recipe, Path]) -> None:
    recipe, _ = one_lost_detail
    page, link = site.url("/list1"), site.url("/d1b")
    left = {"unfinished": [{"page_url": page, "url": link, "reason": ""}], "listing_errors": [page]}
    both = plan_retry(report_naming(recipe, page, page, retry=left), recipe)
    assert both.chains == [RetryChain(page, page),
                           RetryChain(page, page, follow=False, detail_links=frozenset({link}))]
    assert plan_retry(report_naming(recipe, page, retry=left), recipe).chains == both.chains[1:]


def test_a_detail_page_whose_item_has_left_the_listing_is_not_forgotten(
        site: Site, one_lost_detail: tuple[Recipe, Path], tmp_path: Path) -> None:
    recipe, report_path = one_lost_detail
    before = site.routes["/list1"]
    site.page("/list1", book("new", "/d1a"))
    result, report = retry_run(recipe, report_path, tmp_path)
    assert site.paths() == ["/list1"] and jsonl(result.output_path) == []
    assert not result.ok and report["exit_code"] == 1
    assert report["retry"]["unfinished"] == [{"page_url": site.url("/list1"), "url": site.url("/d1b"),
                                              "reason": "no item on the listing page links to it"}]
    site.routes["/list1"] = before  # the item is back
    result, report, items = retried_again(site, recipe, tmp_path)
    assert result.ok and [item["title"] for item in items] == ["1b"]


@pytest.mark.parametrize("limit", [1, 2])
def test_a_detail_page_behind_the_page_limit_is_not_forgotten(
        site: Site, one_lost_detail: tuple[Recipe, Path], tmp_path: Path, limit: int) -> None:
    recipe, report_path = one_lost_detail
    other = site.url("/list3")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report["detail_problems"].append({"page_url": other, "url": site.url("/d3a"), "outcome": "error"})
    report_path.write_text(json.dumps(report), encoding="utf-8")
    limited = replace(recipe, request=replace(recipe.request, max_total_pages=limit, concurrency=1))
    result, report = retry_run(limited, report_path, tmp_path)
    left = {entry["url"] for entry in report["retry"]["unfinished"]}
    assert len(site.paths()) == limit and not result.ok and left
    assert all("request.max_total_pages" in entry["reason"] for entry in report["retry"]["unfinished"])
    done = {problem for problem in (site.url("/d1b"), site.url("/d3a")) if problem not in left}
    result, _, items = retried_again(site, recipe, tmp_path)
    assert result.ok and len(items) == 2 - len(done)


def test_the_command_says_which_detail_pages_it_did_not_get(site: Site, tmp_path: Path,
                                                            monkeypatch: pytest.MonkeyPatch,
                                                            capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(tmp_path)
    Path("shop.yml").write_text(RECIPE.format(base=site.base_url)
                                + "detail: {link: h2 a, fields: {blurb: .blurb}}\n", encoding="utf-8")
    Path("first.json").write_text(json.dumps({"schema_version": 1, "recipe": "shop", "urls": [], "detail_problems": [
        {"page_url": site.url("/index.html"), "url": site.url("/books/gone.html"), "outcome": "error"}]}),
        encoding="utf-8")
    assert main(["run", "shop.yml", "--retry-failed", "first.json", "-q"]) == 1
    out = capsys.readouterr().out
    assert "1 failed detail page(s) could not be fetched again" in out
    assert "1: no item on the listing page links to it" in out


@pytest.mark.parametrize("retry", [
    None, {}, {"report": "first.json", "pages": 0, "detail_pages": 1, "sitemaps_not_retried": 0, "unusable": 0}])
def test_reports_of_earlier_versions_can_be_used(site: Site, make_recipe: MakeRecipe, retry: Any) -> None:
    recipe = make_recipe([site.url("/index.html")], detail=DETAIL)
    page, link = site.url("/page-2.html"), site.url("/books/pl-001.html")
    problem = {"item_index": 0, "page_url": site.url("/index.html"), "url": link, "reason": "", "outcome": "error"}
    plan = plan_retry(report_naming(recipe, page, detail_problems=[problem], retry=retry), recipe)
    assert [chain.url for chain in plan.chains] == [page, site.url("/index.html")]


@pytest.mark.parametrize("retry", [
    "x", [1], {"unfinished": 5}, {"unfinished": ["x"]}, {"listing_errors": "x"}, {"listing_errors": [{}]},
    {"unfinished_pages": {}}, {"unfinished_pages": ["x"]}, {"already_fetched": 1}, {"already_fetched": [1]}])
def test_a_damaged_retry_object_is_not_a_report(site: Site, make_recipe: MakeRecipe, retry: Any) -> None:
    recipe = make_recipe([site.url("/index.html")], detail=DETAIL)
    with pytest.raises(ScrapekitError, match="not a scrapekit run report"):
        plan_retry(report_naming(recipe, retry=retry), recipe)


def test_an_unfinished_detail_page_on_another_host_is_refused(site: Site, make_recipe: MakeRecipe) -> None:
    recipe = make_recipe([site.url("/index.html")], detail=DETAIL)
    left = {"unfinished": [{"page_url": site.url("/index.html"), "url": "http://example.com/x"}]}
    with pytest.raises(ScrapekitError, match="outside the recipe's allowed_hosts"):
        plan_retry(report_naming(recipe, retry=left), recipe)


# -- the place of a page, and where its chain ends ------------------------------------------------


def counted(site: Site, make_recipe: MakeRecipe, tmp_path: Path, **pagination: Any) -> Recipe:
    """A list of five pages with one book each, counted by a URL template."""
    for number in range(1, 6):
        site.page(f"/list?page={number}", book(f"Book {number}"))
    return jsonl_recipe(make_recipe, tmp_path, [site.url("/list")], cache={"enabled": False},
                        pagination={"next": None, "template": "?page={n}", "stop": 5, **pagination},
                        items={"fields": {"title": "h2 a"}})


def asked_for(site: Site) -> list[str]:
    return [hit.target for hit in site.hits if hit.path != "/robots.txt"]


def in_version_0_4_3(report: dict[str, Any]) -> dict[str, Any]:
    """The report as scrapekit 0.4.3 would have written it: without the keys that came later."""
    old = json.loads(json.dumps(report))
    for entry in old["urls"]:
        del entry["requested"], entry["start_url"]
    for key in ("unplaced", "unfinished_pages", "already_fetched") if old["retry"] is not None else ():
        del old["retry"][key]
    return old


@pytest.mark.parametrize("version", ["this one", "0.4.3"])
@pytest.mark.parametrize("redirected", [True, False])
def test_a_page_that_failed_after_a_redirect_keeps_its_place_in_the_template(
        site: Site, make_recipe: MakeRecipe, tmp_path: Path, redirected: bool, version: str) -> None:
    recipe = counted(site, make_recipe, tmp_path)
    failing = "/two" if redirected else "/list?page=2"
    if redirected:
        site.redirect("/list?page=2", "/hop")
        site.redirect("/hop", "/two")
    site.routes[failing] = SERVER_ERROR
    report_path, report = first_run(recipe, tmp_path)
    if version != "this one":
        report_path.write_text(json.dumps(in_version_0_4_3(report)), encoding="utf-8")

    for path in (tmp_path / "first.report.json", tmp_path / "retry.report.json"):  # it fails again: the place is kept
        site.hits.clear()
        result, _ = retry_run(recipe, path, tmp_path)
        assert asked_for(site) == [failing] and not result.ok
    site.page(failing, book("Book 2"))
    site.hits.clear()
    result, _, items = retried_again(site, recipe, tmp_path)
    assert asked_for(site) == [failing, "/list?page=3", "/list?page=4", "/list?page=5"]
    assert [item["title"] for item in items] == ["Book 2", "Book 3", "Book 4", "Book 5"] and result.ok


def test_the_place_of_a_page_is_found_however_far_back_it_is(site: Site, make_recipe: MakeRecipe) -> None:
    starts = [site.url(f"/shop{number}") for number in range(300)]
    recipe = make_recipe(starts, pagination={"next": None, "template": "?page={n}", "max_pages": 100_000})
    wanted = [(starts[299], 99_999), (starts[7], 20_001), (starts[7], 0)]
    plan = plan_retry(report_naming(recipe, *(f"{start}?page={index + 1}" for start, index in wanted)), recipe)
    assert [(chain.start_url, chain.index) for chain in plan.chains] == wanted and plan.unplaced == 0
    beyond = plan_retry(report_naming(recipe, f"{starts[7]}?page=100001", f"{starts[7]}?page=01"), recipe)
    assert beyond.unplaced == 2 and not any(chain.follow for chain in beyond.chains)


def test_a_start_url_from_a_sitemap_is_remembered(site: Site, make_recipe: MakeRecipe, tmp_path: Path) -> None:
    site.robots_override = (200, f"User-agent: *\nSitemap: {site.url('/sitemap.xml')}\n")
    site.page("/sitemap.xml", f"<urlset><url><loc>{site.url('/list')}</loc></url></urlset>", "application/xml")
    recipe = counted(site, make_recipe, tmp_path)
    recipe = replace(recipe, start_urls=(), sitemaps=make_recipe([{"sitemap": site.base_url}]).sitemaps)
    working = site.routes["/list?page=3"]
    site.routes["/list?page=3"] = SERVER_ERROR
    report_path, report = first_run(recipe, tmp_path)
    assert [entry["start_url"] for entry in report["urls"]] == [None, None, *[site.url("/list")] * 3]
    site.routes["/list?page=3"] = working
    result, _ = retry_run(recipe, report_path, tmp_path)
    assert [item["title"] for item in result.items] == ["Book 3", "Book 4", "Book 5"]

    # A start URL that the recipe cannot have given is not believed.
    without = replace(recipe, start_urls=(site.url("/other"),), sitemaps=())
    assert plan_retry(report, without).unplaced == 1


@pytest.mark.parametrize("key", ["requested", "start_url"])
def test_the_new_addresses_of_a_report_are_checked_like_the_others(site: Site, make_recipe: MakeRecipe,
                                                                   key: str) -> None:
    recipe = make_recipe([site.url("/index.html")])
    for where in ("urls", "unfinished_pages"):
        entry = {"url": site.url("/a"), "kind": "page", "outcome": "error", key: "http://example.com/a"}
        data = report_naming(recipe, retry={"unfinished_pages": [entry]} if where == "unfinished_pages" else None)
        data["urls"] = [entry] if where == "urls" else []
        with pytest.raises(ScrapekitError, match="outside the recipe's allowed_hosts"):
            plan_retry(data, recipe)


@pytest.mark.parametrize("version", ["this one", "0.4.3"])
def test_a_retry_does_not_write_pages_again_that_an_earlier_run_wrote(
        site: Site, make_recipe: MakeRecipe, tmp_path: Path, version: str) -> None:
    for number in (1, 2, 3, 4):
        site.page(f"/p{number}", book(f"Book {number}") + f'<a class="next" href="/p{number + 1}">next</a>')
    site.page("/p5", book("Book 5"))
    recipe = jsonl_recipe(make_recipe, tmp_path, [site.url("/p1"), site.url("/p4")], cache={"enabled": False},
                          items={"fields": {"title": "h2 a"}})
    working = {path: site.routes[path] for path in ("/p2", "/p3")}
    site.routes["/p2"] = SERVER_ERROR
    report_path, report = first_run(recipe, tmp_path)
    assert sorted(row["title"] for row in jsonl(tmp_path / "out" / "items.jsonl")) == ["Book 1", "Book 4", "Book 5"]
    if version != "this one":
        report_path.write_text(json.dumps(in_version_0_4_3(report)), encoding="utf-8")

    site.routes.update({"/p2": working["/p2"], "/p3": SERVER_ERROR})
    _, retried = retry_run(recipe, report_path, tmp_path)
    assert retried["retry"]["already_fetched"] == [site.url(path) for path in ("/p1", "/p4", "/p5")]
    site.routes.update(working)
    result, retried, items = retried_again(site, recipe, tmp_path)  # a retry of a retry still knows it
    assert asked_for(site) == ["/p3"] and [item["title"] for item in items] == ["Book 3"]
    assert result.ok and retried["retry"]["already_fetched"] == []  # nothing is left that would need the list


def test_a_failed_page_that_now_leads_to_a_written_one_leaves_nothing_to_do(site: Site, make_recipe: MakeRecipe,
                                                                            tmp_path: Path) -> None:
    site.page("/a", book("A"))
    site.routes["/b"] = SERVER_ERROR
    recipe = jsonl_recipe(make_recipe, tmp_path, [site.url("/a"), site.url("/b")], cache={"enabled": False},
                          pagination={"next": None})
    report_path, _ = first_run(recipe, tmp_path)
    site.redirect("/b", "/a")
    result, retried = retry_run(recipe, report_path, tmp_path)
    assert (result.item_count, retried["totals"]["skipped"], retried["exit_code"]) == (0, 1, 0)


# -- pages a retry does not get to ---------------------------------------------------------------


def test_a_page_behind_the_page_limit_is_not_forgotten(site: Site, make_recipe: MakeRecipe, tmp_path: Path,
                                                       monkeypatch: pytest.MonkeyPatch,
                                                       capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(tmp_path)
    names = ["/s1", "/s2", "/s3"]
    for name in names:
        site.routes[name] = SERVER_ERROR
    recipe = RECIPE.replace('"{base}/index.html"', ", ".join(f'"{{base}}{name}"' for name in names))
    Path("shop.yml").write_text(recipe.format(base=site.base_url), encoding="utf-8")
    assert main(["run", "shop.yml", "--report", "0.json", "-q"]) == 1
    for name in names:
        site.page(name, f'<article class="book" data-sku="{name}"></article><a class="next" href="{name}b">next</a>')
        site.page(f"{name}b", f'<article class="book" data-sku="{name}b"></article>')

    site.hits.clear()
    codes, rows = [], []
    for number in range(4):
        codes.append(main(["run", "shop.yml", "--retry-failed", f"{number}.json", "--report", f"{number + 1}.json",
                           "--max-total-pages", "2", "-o", f"{number}.jsonl"]))
        rows += jsonl(Path(f"{number}.jsonl")) if Path(f"{number}.jsonl").exists() else []
        out = capsys.readouterr().out
        left = json.loads(Path(f"{number + 1}.json").read_text(encoding="utf-8"))["retry"]["unfinished_pages"]
        assert ("listing page(s) could not be fetched again" in out) == bool(left) == bool(codes[-1])
        assert all("request.max_total_pages (2)" in entry["reason"] for entry in left)
    assert codes == [1, 1, 0, 0] and "Nothing to retry" in out
    every = sorted([*names, *(f"{name}b" for name in names)])
    assert sorted(row["sku"] for row in rows) == every == sorted(asked_for(site))  # each once


def interrupted_retry(site: Site, recipe: Recipe, report: Path, tmp_path: Path, at: str) -> dict[str, Any]:
    def stop(line: str) -> None:
        if at in line:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        retry_run(recipe, report, tmp_path, report=stop)
    return json.loads((tmp_path / "retry.report.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("at", ["/a", "/b", "/c", "/d"])
def test_an_interrupted_retry_says_what_it_did_not_get_to(site: Site, make_recipe: MakeRecipe, tmp_path: Path,
                                                          at: str) -> None:
    names = ["/a", "/b", "/c", "/d"]
    for name in names:
        site.routes[name] = SERVER_ERROR
    recipe = jsonl_recipe(make_recipe, tmp_path, [site.url(name) for name in names], cache={"enabled": False},
                          pagination={"next": None}, request={"retries": 0, "concurrency": 1},
                          items={"fields": {"title": "h2 a"}})
    report_path, _ = first_run(recipe, tmp_path)
    for name in names:
        site.page(name, book(name))
    report = interrupted_retry(site, recipe, report_path, tmp_path, at)
    done = names[:names.index(at)]
    outcomes = {entry["url"].removeprefix(site.base_url): entry["outcome"] for entry in report["urls"]
                if entry["kind"] == "page"}
    assert outcomes == {name: "ok" if name in done else "skipped" for name in names}
    assert report["totals"]["urls"] == sum(
        report["totals"][name] for name in ("ok", "redirect", "blocked", "error", "skipped", "end")) == 4
    partial = report["output"]["partial_path"]
    assert [row["title"] for row in (jsonl(Path(partial)) if partial else [])] == done

    result, _, items = retried_again(site, recipe, tmp_path)
    assert sorted(item["title"] for item in items) == names[len(done):] and result.ok
    if partial:  # the items of the interrupted retry are still there
        assert [row["title"] for row in jsonl(Path(partial))] == done
        assert part_path_for(Path(str(result.output_path))) != Path(partial)


def test_an_interrupted_retry_keeps_detail_pages_apart(site: Site, one_lost_detail: tuple[Recipe, Path],
                                                       tmp_path: Path) -> None:
    recipe, report_path = one_lost_detail
    report = interrupted_retry(site, recipe, report_path, tmp_path, "/d1b")
    assert [entry["url"] for entry in report["retry"]["unfinished"]] == [site.url("/d1b")]
    result, _, items = retried_again(site, recipe, tmp_path)
    assert site.paths() == ["/list1", "/d1b"] and [item["title"] for item in items] == ["1b"] and result.ok


def test_a_listing_page_an_interrupted_retry_only_wanted_for_a_detail_is_not_followed(
        site: Site, one_lost_detail: tuple[Recipe, Path], tmp_path: Path) -> None:
    recipe, report_path = one_lost_detail
    report = json.loads(report_path.read_text(encoding="utf-8"))
    site.page("/first", book("first", "/d2a"))
    report["urls"].append({"url": site.url("/first"), "kind": "page", "outcome": "error", "requested": None})
    report_path.write_text(json.dumps(report), encoding="utf-8")
    recipe = replace(recipe, request=replace(recipe.request, concurrency=1))
    report = interrupted_retry(site, recipe, report_path, tmp_path, "/first")  # /list1 is still waiting
    assert report["retry"]["listing_errors"] == [site.url("/list1")]
    plan = plan_retry(report, recipe)
    assert {chain.url: chain.detail_links for chain in plan.chains} == {
        site.url("/first"): None, site.url("/list1"): frozenset({site.url("/d1b")})}


def test_a_retry_and_the_part_file_make_up_for_an_interrupted_run(site: Site, make_recipe: MakeRecipe,
                                                                  tmp_path: Path) -> None:
    """Chains behind the first one have read pages by then that are not in the part file."""
    recipe = counted(site, make_recipe, tmp_path)
    site.page("/other?page=1", book("Other 1"))
    site.page("/other?page=2", "<p>no more</p>")
    recipe = replace(recipe, start_urls=(site.url("/list"), site.url("/other")),
                     request=replace(recipe.request, concurrency=1))

    def stop(line: str) -> None:
        if "/list?page=3" in line:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run_recipe(recipe, report=stop, report_path=tmp_path / "first.report.json")
    partial = part_path_for(Path(recipe.output.path))
    written = [row["title"] for row in jsonl(partial)]
    assert written == ["Book 1", "Book 2"]
    result, _ = retry_run(recipe, tmp_path / "first.report.json", tmp_path)
    assert result.output_path != Path(recipe.output.path) and partial.is_file()
    assert sorted(written + [item["title"] for item in result.items]) == [
        *(f"Book {number}" for number in range(1, 6)), "Other 1"]


def test_a_report_of_an_interrupted_run_of_an_earlier_version(site: Site, make_recipe: MakeRecipe) -> None:
    recipe = make_recipe([site.url("/a")])
    entry = {"kind": "page", "outcome": "ok", "status": None, "source": None, "attempts": 0, "items": None, "detail": ""}
    data = report_naming(recipe, status="interrupted", urls=[
        {**entry, "url": site.url("/waiting")},
        {**entry, "url": site.url("/read"), "status": 200, "source": "network", "attempts": 1, "items": 4}])
    plan = plan_retry(data, recipe)
    assert [chain.url for chain in plan.chains] == [site.url("/waiting")]
    assert plan.fetched == frozenset()  # /read may have been lost with the run
    plan = plan_retry({**data, "status": "complete"}, recipe)
    assert plan.chains == [] and plan.fetched == {site.url("/waiting"), site.url("/read")}


def test_starting_a_retry_over_does_not_recommend_resume(site: Site, make_recipe: MakeRecipe, tmp_path: Path) -> None:
    site.routes["/index.html"] = SERVER_ERROR
    recipe = jsonl_recipe(make_recipe, tmp_path, [site.url("/index.html")], cache={"enabled": False})
    report_path, _ = first_run(recipe, tmp_path)
    del site.routes["/index.html"]

    def stop(line: str) -> None:
        if "/page-2" in line:
            raise KeyboardInterrupt

    output = tmp_path / "named.jsonl"
    with pytest.raises(KeyboardInterrupt):
        retry_run(recipe, report_path, tmp_path, output=output, report=stop)
    lines: list[str] = []
    retry_run(recipe, report_path, tmp_path, output=output, report=lines.append)
    assert "starting over" in lines[0] and "--resume" not in lines[0]
    with pytest.raises(KeyboardInterrupt):  # a run that is not a retry can be resumed, and says so
        run_recipe(recipe, output=output, report=stop)
    run_recipe(recipe, output=output, report=lines.append)
    assert any("starting over" in line and "(use --resume to continue it)" in line for line in lines)


# -- a report is input -------------------------------------------------------------------------


def report_naming(recipe: Recipe, *urls: str, **extra: Any) -> dict[str, Any]:
    return {"schema_version": 1, "recipe": recipe.name, "detail_problems": [],
            "urls": [{"url": url, "kind": "page", "outcome": "error"} for url in urls], **extra}


@pytest.mark.parametrize("foreign", [
    "http://example.com/a.html",  # another site altogether
    "http://localhost:{port}/index.html",  # the same machine under another name is another host
    "http://127.0.0.1:1/index.html",  # the same address, another port
    "http://127.0.0.1.example.com:{port}/",  # starts like the allowed host, is not
])
def test_an_address_outside_the_recipes_hosts_makes_the_whole_report_unusable(
        site: Site, make_recipe: MakeRecipe, tmp_path: Path, foreign: str) -> None:
    recipe = jsonl_recipe(make_recipe, tmp_path, [site.url("/index.html")])
    port = site.base_url.rsplit(":", 1)[1]
    report_path = tmp_path / "tampered.json"
    report_path.write_text(json.dumps(report_naming(recipe, site.url("/page-2.html"), foreign.format(port=port))),
                           encoding="utf-8")
    with pytest.raises(ScrapekitError, match="outside the recipe's allowed_hosts|Nothing was requested"):
        load_retry_plan(report_path, recipe)
    result_path = tmp_path / "out" / "items.jsonl"
    with pytest.raises(ScrapekitError, match="allowed_hosts"):
        scrape(recipe, retry_failed=report_path)
    assert site.hits == [] and not result_path.exists()  # not even the page on the right host


def test_a_foreign_address_among_the_detail_problems_is_refused_too(site: Site, make_recipe: MakeRecipe,
                                                                    tmp_path: Path) -> None:
    recipe = jsonl_recipe(make_recipe, tmp_path, [site.url("/index.html")], detail=DETAIL)
    for problem in ({"page_url": "http://example.com/list", "url": site.url("/books/pl-001.html")},
                    {"page_url": site.url("/index.html"), "url": "http://example.com/books/1"}):
        data = report_naming(recipe, detail_problems=[{**problem, "outcome": "error", "item_index": 0,
                                                       "reason": "HTTP 500"}])
        with pytest.raises(ScrapekitError, match="example.com"):
            plan_retry(data, recipe)
    assert site.hits == []


def test_addresses_that_cannot_be_requested_are_left_out_and_never_shown_with_a_password(
        site: Site, make_recipe: MakeRecipe, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    recipe = jsonl_recipe(make_recipe, tmp_path, [site.url("/index.html")])
    host = site.base_url.removeprefix("http://")
    unusable: list[Any] = [f"http://user:hunter2@{host}/a.html", "ftp://example.com/x", "", 7, "javascript:alert(1)",
                           f"https://{host}@example.com/", "http://user:hunter2@example.com/a.html", None]
    plan = plan_retry(report_naming(recipe, *unusable), recipe)
    assert (plan.chains, plan.unusable) == ([], len(unusable))

    path = tmp_path / "report.json"
    path.write_text(json.dumps(report_naming(recipe, *unusable, "http://example.com/" + "a" * 500)), encoding="utf-8")
    assert main(["run", "--retry-failed", str(path), str(tmp_path / "missing.yml")]) == 2  # the recipe comes first
    with pytest.raises(ScrapekitError) as caught:
        load_retry_plan(path, recipe)
    message = str(caught.value)
    assert "hunter2" not in message and "1 address(es) outside" in message and len(message) < 500
    assert "hunter2" not in capsys.readouterr().err and site.hits == []


@pytest.mark.parametrize("content, message", [
    ("{not json", "not valid JSON"),
    ("[]", "not a scrapekit run report"),
    ('{"urls": "x", "schema_version": 1}', "not a scrapekit run report"),
    ('{"urls": [], "recipe": "test"}', "schema_version"),  # a report of scrapekit 0.3
    ('{"urls": [], "recipe": "test", "schema_version": 2}', "schema_version"),
    ('{"urls": [], "recipe": "test", "schema_version": true}', "schema_version"),
    ('{"urls": [], "recipe": "other", "schema_version": 1}', "report of the recipe"),
    ('{"urls": [7], "recipe": "test", "schema_version": 1}', "not a scrapekit run report"),
    ('{"urls": [], "recipe": "test", "schema_version": 1, "detail_problems": {}}', "not a scrapekit run report"),
])
def test_a_file_that_is_not_a_report_of_this_recipe_is_refused(site: Site, make_recipe: MakeRecipe, tmp_path: Path,
                                                             content: str, message: str) -> None:
    recipe = jsonl_recipe(make_recipe, tmp_path, [site.url("/index.html")])
    path = tmp_path / "report.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ScrapekitError, match=message):
        load_retry_plan(path, recipe)
    with pytest.raises(ScrapekitError, match="cannot read the report"):
        load_retry_plan(tmp_path / "missing.json", recipe)
    assert site.hits == []


def test_the_same_failed_page_listed_twice_is_fetched_once(site: Site, make_recipe: MakeRecipe,
                                                          tmp_path: Path) -> None:
    recipe = jsonl_recipe(make_recipe, tmp_path, [site.url("/index.html")], cache={"enabled": False},
                          pagination={"next": None})
    page = site.url("/page-3.html")
    plan = plan_retry(report_naming(recipe, page, page, page + "#top"), recipe)
    assert [chain.url for chain in plan.chains] == [page] and plan.pages == 1
    result = run_recipe(recipe, retry=plan)
    assert site.paths() == ["/page-3.html"] and result.item_count == 3


# -- the command line --------------------------------------------------------------------------


RECIPE = """\
name: shop
start_urls: ["{base}/index.html"]
user_agent: scrapekit-tests/0.1
request: {{rate_limit: 500, retries: 0}}
cache: {{enabled: false}}
items:
  selector: article.book
  fields:
    sku: {{attr: data-sku}}
pagination: {{next: a.next}}
output: {{path: out/shop.jsonl}}
"""


def test_the_command_line_retries_into_a_file_of_its_own(site: Site, tmp_path: Path,
                                                         monkeypatch: pytest.MonkeyPatch,
                                                         capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(tmp_path)
    Path("shop.yml").write_text(RECIPE.format(base=site.base_url), encoding="utf-8")
    site.routes["/page-3.html"] = SERVER_ERROR
    assert main(["run", "shop.yml", "--report", "first.json", "-q"]) == 1
    assert len(jsonl(Path("out/shop.jsonl"))) == 8
    del site.routes["/page-3.html"]
    capsys.readouterr()

    assert main(["run", "shop.yml", "--retry-failed", "first.json", "--json", "-q"]) == 0
    captured = capsys.readouterr()
    report = json.loads(captured.out)  # nothing but the report on standard output
    assert report["output"]["path"] == str(Path("out/shop.retry.jsonl")) and report["retry"]["pages"] == 1
    assert "Retrying from first.json: 1 failed listing page(s) and 0 failed detail page(s)" in captured.err
    assert [item["sku"] for item in jsonl(Path("out/shop.retry.jsonl"))] == ["PL-009", "PL-010", "PL-011", "PL-012"]
    assert len(jsonl(Path("out/shop.jsonl"))) == 8

    # The report of the retry run is a report like any other: nothing failed in it, so there is nothing to do.
    Path("second.json").write_text(captured.out, encoding="utf-8")
    site.hits.clear()
    assert main(["run", "shop.yml", "--retry-failed", "second.json", "-o", "out/third.jsonl"]) == 0
    assert "Nothing to retry: second.json names no failed page" in capsys.readouterr().out
    assert site.hits == [] and not Path("out/third.jsonl").exists()


@pytest.mark.parametrize(("output", "option", "written", "retried"), [
    ("", ["-f", "jsonl"], "out/shop.jsonl", "out/shop.retry.jsonl"),
    ("{format: jsonl}", ["-f", "csv"], "out/shop.csv", "out/shop.retry.csv"),
    ("", [], "out/shop.csv", "out/shop.retry.csv"),
    ("{path: out/mine.csv}", ["-f", "jsonl"], "out/mine.csv", "out/mine.retry.csv"),  # named in the recipe: as it is
    ("", ["-f", "jsonl", "-o", "out/mine.txt"], "out/mine.txt", "out/mine.txt"),
])
def test_the_default_output_is_named_after_the_format(site: Site, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                      output: str, option: list[str], written: str,
                                                      retried: str) -> None:
    monkeypatch.chdir(tmp_path)
    recipe = RECIPE.format(base=site.base_url).replace("output: {path: out/shop.jsonl}", f"output: {output}")
    Path("shop.yml").write_text(recipe, encoding="utf-8")
    Path("out").mkdir()
    earlier = {path: Path("out", path) for path in ("shop.csv", "shop.jsonl", "mine.csv", "mine.txt")}
    for path in earlier.values():
        path.write_text("earlier\n", encoding="utf-8")
    site.routes["/page-3.html"] = SERVER_ERROR
    assert main(["run", "shop.yml", "--report", "first.json", "-q", *option]) == 1
    report = json.loads(Path("first.json").read_text(encoding="utf-8"))
    assert report["output"]["path"].replace("\\", "/") == written
    assert [path.as_posix() for path in earlier.values()
            if path.read_text(encoding="utf-8") != "earlier\n"] == [written]
    assert main(["run", "shop.yml", "--retry-failed", "first.json", "--report", "second.json", "-q", *option]) == 1
    report = json.loads(Path("second.json").read_text(encoding="utf-8"))
    assert report["output"]["path"] is None
    del site.routes["/page-3.html"]
    assert main(["run", "shop.yml", "--retry-failed", "first.json", "--report", "second.json", "-q", *option]) == 0
    report = json.loads(Path("second.json").read_text(encoding="utf-8"))
    assert report["output"]["path"].replace("\\", "/") == retried


def test_a_second_retry_keeps_the_items_of_the_first(site: Site, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                     capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(tmp_path)
    Path("shop.yml").write_text(RECIPE.format(base=site.base_url), encoding="utf-8")
    for path in ("/page-2.html", "/page-3.html"):
        site.routes[path] = SERVER_ERROR
    assert main(["run", "shop.yml", "--report", "first.json", "-q"]) == 1
    del site.routes["/page-2.html"]
    assert main(["run", "shop.yml", "--retry-failed", "first.json", "--report", "second.json", "-q"]) == 1
    del site.routes["/page-3.html"]
    assert main(["run", "shop.yml", "--retry-failed", "second.json", "--report", "third.json", "-q"]) == 0
    assert f"Wrote {Path('out/shop.retry2.jsonl')}" in capsys.readouterr().out
    assert json.loads(Path("third.json").read_text(encoding="utf-8"))["output"]["path"] == str(
        Path("out/shop.retry2.jsonl"))
    files = ("out/shop.jsonl", "out/shop.retry.jsonl", "out/shop.retry2.jsonl")
    assert [item["sku"] for name in files for item in jsonl(Path(name))] == [f"PL-{n:03d}" for n in range(1, 13)]

    assert main(["run", "shop.yml", "--retry-failed", "second.json", "-o", "out/shop.retry.jsonl", "-q"]) == 0
    assert len(jsonl(Path("out/shop.retry.jsonl"))) == 4  # named with -o: used as given
    assert not Path("out/shop.retry3.jsonl").exists()


def test_max_pages_of_the_command_line_counts_for_the_place_of_a_failed_page(
        site: Site, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(tmp_path)
    for number in range(1, 6):
        site.page(f"/list?page={number}", book(f"Book {number}"))
    site.page("/list?page=6", "<p>no more</p>")
    recipe = RECIPE.replace("/index.html", "/list").replace(
        "pagination: {{next: a.next}}", 'pagination: {{template: "?page={{n}}", max_pages: 2}}')
    Path("shop.yml").write_text(recipe.format(base=site.base_url), encoding="utf-8")
    working = site.routes["/list?page=4"]
    site.routes["/list?page=4"] = SERVER_ERROR
    assert main(["run", "shop.yml", "--max-pages", "50", "--report", "first.json", "-q"]) == 1
    site.routes["/list?page=4"] = working

    def retry(*arguments: str) -> tuple[list[str], str]:
        site.hits.clear()
        assert main(["run", "shop.yml", "--retry-failed", "first.json", *arguments]) == 0
        return [hit.target for hit in site.hits if hit.path == "/list"], capsys.readouterr().out

    fetched, out = retry("--max-pages", "50")
    assert fetched == ["/list?page=4", "/list?page=5", "/list?page=6"] and "  note  " not in out
    fetched, out = retry()
    assert fetched == ["/list?page=4"]
    assert "note     1 failed listing page(s) are not among the pages that pagination.template gives" in out


def test_retry_failed_and_resume_do_not_go_together(site: Site, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(tmp_path)
    Path("shop.yml").write_text(RECIPE.format(base=site.base_url), encoding="utf-8")
    assert main(["run", "shop.yml", "--retry-failed", "first.json", "--resume"]) == 2
    assert "--resume cannot be combined with --retry-failed" in capsys.readouterr().err
    assert main(["run", "shop.yml", "--retry-failed", "no-such-report.json"]) == 2
    assert "cannot read the report no-such-report.json" in capsys.readouterr().err
    assert site.hits == []


def test_what_a_retry_cannot_make_up_for_is_counted_and_said(site: Site, tmp_path: Path,
                                                             monkeypatch: pytest.MonkeyPatch,
                                                             capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(tmp_path)
    Path("shop.yml").write_text(RECIPE.format(base=site.base_url), encoding="utf-8")
    report = {"schema_version": 1, "recipe": "shop", "detail_problems": [], "urls": [
        {"url": site.url("/sitemap.xml"), "kind": "sitemap", "outcome": "error"},
        {"url": "not a url", "kind": "page", "outcome": "error"},
        {"url": site.url("/robots.txt"), "kind": "robots", "outcome": "error"},
        {"url": site.url("/page-3.html"), "kind": "page", "outcome": "error"},
        {"url": site.url("/page-2.html"), "kind": "page", "outcome": "ok"},
    ]}
    Path("report.json").write_text(json.dumps(report), encoding="utf-8")
    assert main(["run", "shop.yml", "--retry-failed", "report.json", "-o", "-", "--report", "retry.json"]) == 0
    captured = capsys.readouterr()
    assert [json.loads(line)["sku"] for line in captured.out.splitlines()] == ["PL-009", "PL-010", "PL-011", "PL-012"]
    assert "1 sitemap file(s) failed in that run; a retry cannot read them again" in captured.err
    assert "1 failed entry has no usable address and cannot be retried" in captured.err
    assert site.paths() == ["/page-3.html"]
    assert json.loads(Path("retry.json").read_text(encoding="utf-8"))["retry"] == {
        "report": "report.json", "pages": 1, "detail_pages": 0, "sitemaps_not_retried": 1, "unusable": 1,
        "unplaced": 0, "unfinished": [], "unfinished_pages": [], "listing_errors": [], "already_fetched": []}


def test_a_template_page_that_no_start_url_explains_is_fetched_on_its_own(site: Site, make_recipe: MakeRecipe,
                                                                         tmp_path: Path) -> None:
    for number in (1, 2, 3):
        site.page(f"/other?page={number}", book(f"Other {number}"))
    recipe = jsonl_recipe(make_recipe, tmp_path, [site.url("/list")], cache={"enabled": False},
                          pagination={"next": None, "template": "?page={n}", "stop": 3},
                          items={"fields": {"title": "h2 a"}})
    plan = plan_retry(report_naming(recipe, site.url("/other?page=2")), recipe)
    assert [(chain.follow, chain.index) for chain in plan.chains] == [(False, 0)]
    result = run_recipe(recipe, retry=plan)
    assert [hit.target for hit in site.hits if hit.path != "/robots.txt"] == ["/other?page=2"]
    assert [item["title"] for item in result.items] == ["Other 2"]
    with pytest.raises(ScrapekitError, match="cannot read the report"):
        load_retry_plan("report\0.json", recipe)


def test_a_plan_made_by_hand_cannot_leave_the_recipes_hosts_either(site: Site, make_recipe: MakeRecipe,
                                                                  tmp_path: Path) -> None:
    """The check of the report is not the only one: the crawl loop and the detail follower check again."""
    elsewhere = "http://127.0.0.1:1/index.html"  # another host as far as scrapekit is concerned; nothing listens there
    recipe = jsonl_recipe(make_recipe, tmp_path, [site.url("/index.html")], detail=DETAIL, pagination={"next": None})
    plan = RetryPlan(source="by hand", chains=[
        RetryChain(elsewhere, elsewhere),
        RetryChain(elsewhere, elsewhere, follow=False, detail_links=frozenset({site.url("/books/pl-001.html")})),
    ])
    result = run_recipe(recipe, retry=plan)
    assert [(page.outcome, page.detail) for page in result.pages] == [("skipped", "host not in allowed_hosts")] * 2
    assert site.hits == [] and result.stats.requests == 0 and result.stats.robots_requests == 0


def test_an_interrupted_retry_says_that_it_cannot_be_resumed(site: Site, tmp_path: Path,
                                                             monkeypatch: pytest.MonkeyPatch,
                                                             capsys: pytest.CaptureFixture[str]) -> None:
    import scrapekit.engine as engine

    monkeypatch.chdir(tmp_path)
    Path("shop.yml").write_text(RECIPE.format(base=site.base_url), encoding="utf-8")
    Path("report.json").write_text(json.dumps({"schema_version": 1, "recipe": "shop", "detail_problems": [], "urls": [
        {"url": site.url("/index.html"), "kind": "page", "outcome": "error"}]}), encoding="utf-8")
    real = engine.find_next_url

    def interrupt_on_the_second_page(soup: Any, selector: Any, page_url: str) -> Any:
        if "page-2" in page_url:
            raise KeyboardInterrupt
        return real(soup, selector, page_url)

    monkeypatch.setattr(engine, "find_next_url", interrupt_on_the_second_page)
    assert main(["run", "shop.yml", "--retry-failed", "report.json", "--report", "retry.json"]) == 130
    err = capsys.readouterr().err
    assert "a retry run cannot be resumed, run the same command again" in err and "--resume to continue" not in err
    report = json.loads(Path("retry.json").read_text(encoding="utf-8"))
    assert (report["status"], report["exit_code"], report["retry"]["pages"]) == ("interrupted", 130, 1)
    assert Path(report["output"]["partial_path"]) == Path("out/shop.retry.jsonl.part")
