"""Politeness and safety around robots.txt, credentials in URLs and recipe bounds."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from conftest import Reply, Site, book
from scrapekit.cli import main
from scrapekit.engine import CrawlResult, crawl, run_recipe
from scrapekit.errors import RecipeError
from scrapekit.recipe import Recipe
from scrapekit.robots import parse_rules, product_token
from scrapekit.urls import normalize_url, redact_url

MakeRecipe = Callable[..., Recipe]


def run(recipe: Recipe, **kwargs: Any) -> CrawlResult:
    return asyncio.run(crawl(recipe, **kwargs))


def answers(*replies: Reply) -> Callable[[], Reply]:
    """A route that gives ``replies`` one after the other and then repeats the last one."""
    queue = list(replies)

    def route() -> Reply:
        return queue.pop(0) if len(queue) > 1 else queue[0]

    return route


# -- 1. a throttled robots.txt is not permission -----------------------------


@pytest.mark.parametrize("status", [408, 429])
def test_a_throttled_robots_txt_disallows_the_host(site: Site, make_recipe: MakeRecipe, status: int) -> None:
    site.robots_override = (status, "slow down")
    result = run(make_recipe([site.url("/index.html")], request={"retries": 1}))
    assert [page.outcome for page in result.pages] == ["blocked"]
    assert result.pages[0].detail == f"host disallowed, robots.txt HTTP {status}"
    assert site.paths() == []  # no page was requested
    assert site.count("/robots.txt") == 2  # ... and robots.txt was retried once before giving up


# -- 2. user-agent groups match the exact product token ----------------------


def test_product_token() -> None:
    assert product_token("scrapekit/0.2") == "scrapekit"
    assert product_token("  My-Bot_x/1.0 (contact: me@example.org)") == "my-bot_x"
    assert product_token("bot2/1.0") == "bot"
    assert product_token("1.0 bot") == ""
    assert product_token("(compatible)") == ""


def test_a_group_for_a_shorter_name_does_not_apply() -> None:
    rules = parse_rules("User-agent: kit\nDisallow: /\n\nUser-agent: scrape\nDisallow: /\n")
    assert rules.can_fetch("scrapekit/0.2", "http://a.test/page")
    assert not rules.can_fetch("kit/1.0", "http://a.test/page")
    assert not rules.can_fetch("Scrape (+http://a.test)", "http://a.test/page")


def test_group_names_are_compared_without_case_and_without_version() -> None:
    rules = parse_rules("User-agent: ScrapeKit/9.9\nDisallow: /a\n\nUser-agent: *\nDisallow: /b\n")
    assert [rules.can_fetch("scrapekit/0.2", f"http://a.test/{name}") for name in "ab"] == [False, True]
    assert [rules.can_fetch("scrapekit-tests/0.1", f"http://a.test/{name}") for name in "ab"] == [True, False]
    # A user agent without a token can only be addressed by "*".
    assert [rules.can_fetch("1.0", f"http://a.test/{name}") for name in "ab"] == [True, False]


def test_check_warns_about_a_user_agent_without_a_product_token(tmp_path: Path,
                                                                capsys: pytest.CaptureFixture[str]) -> None:
    recipe = tmp_path / "r.yml"
    text = "start_urls: [http://127.0.0.1:1/]\nuser_agent: '{agent}'\nitems: {{selector: a, fields: {{t: a}}}}\n"
    recipe.write_text(text.format(agent="1.0 (my crawler)"), encoding="utf-8")
    assert main(["check", str(recipe)]) == 0
    assert "warning:     user_agent has no product token" in capsys.readouterr().out
    recipe.write_text(text.format(agent="my-crawler/1.0"), encoding="utf-8")
    assert main(["check", str(recipe)]) == 0
    assert "warning" not in capsys.readouterr().out


# -- 3. Crawl-delay has an upper bound ---------------------------------------


def test_an_absurd_crawl_delay_skips_the_host_instead_of_hanging(site: Site, make_recipe: MakeRecipe) -> None:
    site.robots_override = (200, "User-agent: *\nCrawl-delay: 1e9\n")
    started = time.monotonic()
    result = run(make_recipe([site.url("/index.html"), site.url("/page-2.html")]))
    assert time.monotonic() - started < 5
    assert [page.outcome for page in result.pages] == ["blocked", "blocked"]
    assert result.pages[0].detail == ("host skipped: robots.txt asks for a Crawl-delay of 1e+09s, "
                                      "more than request.max_crawl_delay (60s)")
    assert site.paths() == []
    assert not result.ok


def test_the_crawl_delay_cap_is_configurable(site: Site, make_recipe: MakeRecipe) -> None:
    site.robots_override = (200, "User-agent: *\nCrawl-delay: 0.2\n")
    result = run(make_recipe([site.url("/page-3.html")], request={"max_crawl_delay": 0.1}))
    assert [page.outcome for page in result.pages] == ["blocked"]
    assert "request.max_crawl_delay (0.1s)" in result.pages[0].detail
    result = run(make_recipe([site.url("/page-3.html")], request={"max_crawl_delay": 0.2}))
    assert [page.outcome for page in result.pages] == ["ok"]


# -- 4. credentials in URLs --------------------------------------------------

SECRET = "s3cr3t-pw"


def test_urls_with_credentials_are_rejected_without_echoing_them() -> None:
    for url in (f"http://user:{SECRET}@127.0.0.1/", f"https://{SECRET}@a.test/x", f"ftp://user:{SECRET}@a.test/"):
        with pytest.raises(ValueError) as excinfo:
            normalize_url(url)
        assert SECRET not in str(excinfo.value)
    assert redact_url(f"http://user:{SECRET}@a.test/p?q=@x") == "http://***@a.test/p?q=@x"
    assert redact_url("http://a.test/p?mail=me@example.org") == "http://a.test/p?mail=me@example.org"


def test_a_start_url_with_credentials_fails_validation(make_recipe: MakeRecipe) -> None:
    with pytest.raises(RecipeError) as excinfo:
        make_recipe([f"http://user:{SECRET}@127.0.0.1:1/index.html"])
    assert "contains credentials" in str(excinfo.value)
    assert SECRET not in str(excinfo.value)


def test_credentials_found_while_crawling_are_never_written_out(site: Site, make_recipe: MakeRecipe,
                                                                tmp_path: Path) -> None:
    host = site.base_url.removeprefix("http://")
    with_password = f"http://user:{SECRET}@{host}"
    listing = site.page("/list", book("One", f"{with_password}/books/pl-001.html")
                        + f'<a class="next" href="{with_password}/page-2.html">next</a>')
    site.redirect("/hop", f"{with_password}/index.html")
    recipe = make_recipe([listing, site.url("/hop")], items={"fields": {"title": "h2 a"}},
                         detail={"link": "h2 a", "fields": {"heading": "h1"}})
    report_path = tmp_path / "run.json"
    result = run_recipe(recipe, report_path=report_path)

    assert [page.outcome for page in result.pages] == ["ok", "error"]
    # Two start URLs are requested concurrently: either may arrive first. Neither the detail link nor the next
    # link was requested.
    assert sorted(site.paths()) == ["/hop", "/list"]
    assert result.detail_problems[0].url == f"http://***@{host}/books/pl-001.html"
    written = [report_path, *tmp_path.glob("out/*")]
    assert len(written) == 2
    for path in written:
        assert SECRET not in path.read_text(encoding="utf-8"), path
    # The cache keeps page bodies as the site sent them, but no URL with credentials is a cache key.
    cached = [json.loads(path.read_text(encoding="utf-8"))["url"] for path in tmp_path.glob("cache/*/*.json")]
    assert cached == [listing]
    assert all("authorization" not in hit.headers for hit in site.hits)


# -- 5. robots.txt may not be taken from another host ------------------------


def test_an_off_host_redirect_of_robots_txt_is_refused(site: Site, make_recipe: MakeRecipe, tmp_path: Path) -> None:
    port = site.base_url.rsplit(":", 1)[1]
    site.redirect("/robots.txt", f"http://localhost:{port}/elsewhere.txt")
    site.page("/elsewhere.txt", "User-agent: *\nDisallow:\n", "text/plain")
    recipe = make_recipe([site.url("/index.html")])
    result = run_recipe(recipe, report_path=tmp_path / "run.json")

    assert [page.outcome for page in result.pages] == ["blocked"]
    assert "leaves the allowed hosts" in result.pages[0].detail
    assert site.paths(include_robots=True) == ["/robots.txt"]  # the other host was never contacted
    robots = json.loads((tmp_path / "run.json").read_text(encoding="utf-8"))["urls"][0]
    assert (robots["kind"], robots["outcome"]) == ("robots", "error")


def test_a_robots_redirect_to_an_allowed_host_is_followed(site: Site, make_recipe: MakeRecipe) -> None:
    port = site.base_url.rsplit(":", 1)[1]
    site.redirect("/robots.txt", f"http://localhost:{port}/elsewhere.txt")
    site.page("/elsewhere.txt", "User-agent: *\nDisallow: /index.html\n", "text/plain")
    recipe = make_recipe([site.url("/index.html"), site.url("/page-3.html")], allowed_hosts=[f"localhost:{port}"],
                         pagination={"next": None})
    assert [page.outcome for page in run(recipe).pages] == ["blocked", "ok"]


# -- 6. robots.txt is retried ------------------------------------------------


def test_robots_txt_is_retried_after_a_503(site: Site, make_recipe: MakeRecipe) -> None:
    site.routes["/robots.txt"] = answers(
        (503, {}, "try again"),
        (200, {"Content-Type": "text/plain"}, "User-agent: *\nDisallow: /private/\n"),
    )
    result = run(make_recipe([site.url("/page-3.html"), site.url("/private/staff-picks.html")]))
    assert [page.outcome for page in result.pages] == ["ok", "blocked"]
    assert site.count("/robots.txt") == 2
    assert (result.stats.robots_requests, result.stats.retries) == (2, 1)
    robots = result.urls[0]
    assert (robots.kind, robots.outcome, robots.status, robots.attempts) == ("robots", "ok", 200, 2)


def test_robots_txt_that_keeps_failing_still_blocks_the_host(site: Site, make_recipe: MakeRecipe) -> None:
    site.robots_override = (503, "down")
    result = run(make_recipe([site.url("/index.html")]))
    assert [page.outcome for page in result.pages] == ["blocked"]
    assert site.count("/robots.txt") == 3  # request.retries is 2 in the test recipe
    assert site.paths() == []


# -- 8. upper bounds in recipes ----------------------------------------------


@pytest.mark.parametrize(
    ("section", "values", "message"),
    [
        ("request", {"timeout": float("inf")}, "request.timeout must be a number > 0 and <= 600"),
        ("request", {"timeout": float("nan")}, "request.timeout must be a number"),
        ("request", {"retries": 1_000_000}, "request.retries must be an integer >= 0 and <= 10"),
        ("request", {"backoff": 1e9}, "request.backoff must be a number >= 0 and <= 60"),
        ("request", {"rate_limit": float("inf")}, "request.rate_limit must be a number > 0 and <= 1000"),
        ("request", {"concurrency": 10_000}, "request.concurrency must be an integer >= 1 and <= 64"),
        ("request", {"max_bytes": 10**15}, "request.max_bytes must be an integer"),
        ("request", {"max_crawl_delay": float("inf")}, "request.max_crawl_delay must be a number >= 0 and <= 3600"),
        ("cache", {"ttl": float("inf")}, "cache.ttl must be a number"),
        ("pagination", {"max_pages": 10**9}, "pagination.max_pages must be an integer >= 1 and <= 100000"),
    ],
)
def test_out_of_range_numbers_are_rejected(make_recipe: MakeRecipe, section: str, values: dict[str, Any],
                                           message: str) -> None:
    with pytest.raises(RecipeError) as excinfo:
        make_recipe(["http://127.0.0.1:1/"], **{section: values})
    assert message in str(excinfo.value)


def test_check_rejects_unbounded_values_from_a_recipe_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    recipe = tmp_path / "r.yml"
    recipe.write_text(
        "start_urls: [http://127.0.0.1:1/list]\n"
        "request: {timeout: .inf, retries: 1000000}\n"
        "pagination: {template: 'http://elsewhere.test/list?page={n}'}\n"
        "items: {selector: a, fields: {t: a}}\n",
        encoding="utf-8",
    )
    assert main(["check", str(recipe)]) == 2
    err = capsys.readouterr().err
    assert "3 problems found" in err
    assert "request.timeout must be a number > 0 and <= 600" in err
    assert "request.retries must be an integer >= 0 and <= 10" in err
    assert "pagination.template leads to elsewhere.test" in err
