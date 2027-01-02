"""The fixture site shapes in ``examples/shapes``: items against expected, and proof of politeness.

The crawls here run in-process on a virtual clock (see ``scripts/score_shapes.py``), so the gaps between
requests are exact numbers and a two-second ``Crawl-delay`` costs no real time.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from dataclasses import replace
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from bs4 import Tag

from conftest import EXAMPLES
from scrapekit.cli import main
from scrapekit.devserver import Routes, serve_directory, static_reply
from scrapekit.engine import run_recipe
from scrapekit.extract import extract_items, extract_rows, parse_html
from scrapekit.ratelimit import HostRateLimiter
from scrapekit.recipe import load_recipe, parse_recipe

ROOT = Path(__file__).resolve().parent.parent
SHAPES = EXAMPLES / "shapes"
EXACT = 1e-9  # virtual time is exact up to float rounding


def _load_scorer() -> ModuleType:
    spec = importlib.util.spec_from_file_location("score_shapes", ROOT / "scripts" / "score_shapes.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["score_shapes"] = module
    spec.loader.exec_module(module)
    return module


scorer = _load_scorer()
NAMES = scorer.shape_names()
#: What scrapekit is known to get wrong, by shape. Everything else must come out exactly as expected.json says.
KNOWN_MISSES = {
    "broken-html": ["b6.name: expected 'Entity éclair — &unknown; done', got 'Entity éclair — &unknown done'"],
}


def test_every_shape_is_present() -> None:
    assert NAMES == ["base-href", "broken-html", "encodings", "pagination-loops", "pagination-template", "redirects",
                     "relative-links", "robots-wildcards", "slow-failing"]


@pytest.mark.parametrize("shape", NAMES)
def test_items_match_what_is_expected(shape: str) -> None:
    score = scorer.score_shape(shape)
    assert score.wrong == KNOWN_MISSES.get(shape, [])
    assert (score.errors, score.blocked) == (score.expected_errors, score.expected_blocked)
    assert score.passed is (shape not in KNOWN_MISSES)


@pytest.mark.parametrize("shape", NAMES)
def test_no_two_requests_to_a_host_are_closer_than_the_interval(shape: str) -> None:
    recipe, sites, _, base = scorer.load_shape(shape)
    scorer.simulate(recipe, sites)
    host = base.removeprefix("http://")
    interval = scorer.requested_interval(recipe, sites, host)
    gaps = sites.gaps(host)
    assert gaps, "a shape with a single request proves nothing"
    assert min(gaps) >= interval - EXACT, f"smallest gap {min(gaps):.3f}s, interval {interval:.3f}s"


def test_the_crawl_delay_also_holds_between_robots_txt_and_the_first_page() -> None:
    recipe, sites, _, _ = scorer.load_shape("robots-wildcards")
    scorer.simulate(recipe, sites)
    first, second = sites.requests[:2]
    assert (first.target, second.target) == ("/robots.txt", "/list.html")
    assert second.time - first.time >= 2.0 - EXACT


def test_slow_down_moves_the_slot_that_was_already_handed_out() -> None:
    now = [100.0]
    limiter = HostRateLimiter(5.0, clock=lambda: now[0])
    assert limiter.reserve("a.test") == 0.0  # the request for robots.txt
    limiter.slow_down("a.test", 2.0)  # ... which asks for two seconds between requests
    assert limiter.reserve("a.test") == pytest.approx(2.0)
    assert limiter.reserve("a.test") == pytest.approx(4.0)
    assert limiter.reserve("b.test") == 0.0


def test_retry_after_and_slow_answers_are_waited_for() -> None:
    recipe, sites, _, _ = scorer.load_shape("slow-failing")
    result = scorer.simulate(recipe, sites)
    times: dict[str, list[float]] = {}
    for request in sites.requests:
        times.setdefault(request.target, []).append(request.time)
    assert len(times["/flaky.html"]) == 3 and len(times["/dead.html"]) == 3 and len(times["/gone.html"]) == 1
    refused, again = times["/throttled.html"]
    assert again - refused >= 3.0 - EXACT  # Retry-After: 3
    later = [request.time for request in sites.requests if request.time > refused]
    assert min(later) - refused >= 3.0 - EXACT  # ... and it held back every other request to the host
    assert result.stats.retries == 2 + 1 + 2


def test_a_redirect_to_another_host_sends_nothing_there() -> None:
    recipe, sites, _, _ = scorer.load_shape("redirects")
    scorer.simulate(recipe, sites)
    assert {request.host for request in sites.requests} == {"redirects.test"}
    assert not any(request.target.startswith("/private/") for request in sites.requests)


def test_blocked_start_urls_of_the_robots_shape_are_never_requested() -> None:
    recipe, sites, _, _ = scorer.load_shape("robots-wildcards")
    scorer.simulate(recipe, sites)
    assert sorted(request.target for request in sites.requests) == [
        "/archive/2023/final/d.html", "/archive/2024/drafts/public-b.html", "/data/items.json.html", "/list.html",
        "/robots.txt", "/temp.html"]


def test_the_scoring_script_prints_a_table_and_json(capsys: pytest.CaptureFixture[str]) -> None:
    code = scorer.main([])
    table = capsys.readouterr().out
    assert code == (1 if KNOWN_MISSES else 0)
    assert "Shapes that came out exactly as expected: 8 of 9" in table and "robots-wildcards" in table
    scorer.main(["--json"])
    scores = json.loads(capsys.readouterr().out)
    assert [score["shape"] for score in scores] == NAMES


def test_the_numbers_in_the_documentation_are_the_measured_ones() -> None:
    scores = [scorer.score_shape(shape) for shape in NAMES]
    text = (ROOT / "docs" / "measurements.md").read_text(encoding="utf-8")
    for score in scores:
        row = (f"| `{score.shape}` | {score.exact_items} of {score.expected_items} | "
               f"{score.correct_fields} of {score.expected_fields} | {score.extra_items} |")
        assert row in text, row
    total = (f"**{sum(score.exact_items for score in scores)} of {sum(score.expected_items for score in scores)}** "
             "expected items")
    assert total in text and total in (ROOT / "README.md").read_text(encoding="utf-8")


# -- the same shapes over a real socket ---------------------------------------------------


@pytest.mark.parametrize("shape", ["redirects", "encodings", "relative-links"])
def test_shapes_give_the_same_items_through_the_dev_server(shape: str, tmp_path: Path) -> None:
    directory = SHAPES / shape
    routes_file = directory / "routes.json"
    routes = Routes.load(routes_file) if routes_file.is_file() else None
    with serve_directory(directory / "site", routes=routes) as base:
        recipe = load_recipe(directory / "recipe.yml", {"base_url": base})
        fast = replace(recipe, request=replace(recipe.request, rate_limit=500.0),
                       output=replace(recipe.output, path=str(tmp_path / "items.jsonl")))
        result = run_recipe(fast)
    expected = json.loads((directory / "expected.json").read_text(encoding="utf-8").replace("{base}", base))
    assert result.items == expected["items"]
    assert (len(result.errors), len(result.blocked)) == (expected["errors"], expected["blocked"])


# -- extraction fixes the shapes led to ---------------------------------------------------


def test_a_field_is_not_taken_from_an_item_nested_inside_the_item() -> None:
    recipe = parse_recipe({"start_urls": ["http://127.0.0.1/"],
                           "items": {"selector": "li", "fields": {"name": ".name", "price": ".price",
                                                                  "tags": {"selector": ".tag", "many": True}}}})
    # Unclosed <li> elements nest in html.parser; a browser closes each one when the next begins.
    soup = parse_html('<ul><li><b class="name">one</b><i class="tag">a</i>'
                      '<li><b class="name">two</b><b class="price">2</b><i class="tag">b</i></ul>')
    items, _ = extract_items(soup, recipe, "http://127.0.0.1/")
    assert items == [{"name": "one", "price": None, "tags": ["a"]}, {"name": "two", "price": "2", "tags": ["b"]}]


def test_items_inside_items_are_not_searched_again_and_again(monkeypatch: pytest.MonkeyPatch) -> None:
    recipe = parse_recipe({"start_urls": ["http://127.0.0.1/"], "detail": {"link": "a", "fields": {"text": "p"}},
                           "items": {"selector": "li", "fields": {"name": ".name", "price": ".price"}}})
    soup = parse_html("<ul>" + "".join(f'<li><b class="name">{n}</b><a href="/{n}">x</a>' for n in range(150)) + "</ul>")
    searches: list[str] = []
    select = Tag.select

    def counted(self: Tag, selector: str, *args: Any, **kwargs: Any) -> Any:
        searches.append(selector)
        return select(self, selector, *args, **kwargs)

    monkeypatch.setattr(Tag, "select", counted)
    rows, _ = extract_rows(soup, recipe, "http://127.0.0.1/")
    assert [(row.item["name"], row.link) for row in rows] == [(str(n), f"http://127.0.0.1/{n}") for n in range(150)]
    assert len(searches) < 10  # with one search per item and field there would be 450


def test_comments_inside_comments_keep_their_own_fields() -> None:
    recipe = parse_recipe({"start_urls": ["http://127.0.0.1/"], "detail": {"link": "a", "fields": {"text": "p"}},
                           "items": {"selector": ".c", "fields": {
                               "by": "b", "tags": {"selector": "i", "many": True},
                               "direct": {"selector": ":scope > i", "many": True}, "inner": ".c"}}})
    soup = parse_html('<div class="c"><div class="c"><b>two</b><i>t2</i><div class="c"><a href="/3">3</a></div></div>'
                      '<b>one</b><p><i>t1</i></p><i>t0</i><a href="/1">1</a></div><div class="c"><b>four</b></div>')
    rows, _ = extract_rows(soup, recipe, "http://127.0.0.1/")
    base = "http://127.0.0.1"
    assert [(row.item["by"], row.item["tags"], row.item["direct"], row.item["inner"], row.link) for row in rows] == [
        ("one", ["t1", "t0"], ["t0"], None, f"{base}/1"), ("two", ["t2"], ["t2"], None, None),
        (None, [], [], None, f"{base}/3"), ("four", [], [], None, None)]


# -- routes ---------------------------------------------------------------------------------


def test_routes_fail_first_redirect_and_add_headers(tmp_path: Path) -> None:
    (tmp_path / "page.html").write_text("<p>ok</p>", encoding="utf-8")
    routes = Routes({"/page.html": {"status": 503, "fail_first": 1, "headers": {"X-Test": "1"}},
                     "/old": {"redirect": "/page.html", "status": 301}, "/wait": {"delay": 0.5, "status": 404}})
    first, second = routes.respond(tmp_path, "/page.html?x=1"), routes.respond(tmp_path, "/page.html")
    assert (first.status, first.headers["X-Test"]) == (503, "1")
    assert (second.status, second.body, second.headers["Content-Type"]) == (200, b"<p>ok</p>", "text/html")
    assert routes.hits("/page.html") == 2
    moved = routes.respond(tmp_path, "/old")
    assert (moved.status, moved.headers["Location"]) == (301, "/page.html")
    assert (routes.respond(tmp_path, "/wait").delay, routes.respond(tmp_path, "/nothing.html").status) == (0.5, 404)


def test_static_replies_stay_inside_the_directory(tmp_path: Path) -> None:
    (tmp_path / "secret.txt").write_text("TOP-SECRET", encoding="utf-8")
    root = tmp_path / "site"
    (root / "sub").mkdir(parents=True)
    (root / "sub" / "index.html").write_text("<p>index</p>", encoding="utf-8")
    assert static_reply(root, "/sub/").body == b"<p>index</p>"
    for path in ("/../secret.txt", "/sub/../../secret.txt", "/%2e%2e/secret.txt", "/..%2fsecret.txt",
                 "/sub/..\\..\\secret.txt", "/C:/secret.txt"):
        assert static_reply(root, path).status == 404, path


@pytest.mark.parametrize("rules, message", [
    ({"page.html": {}}, "starts with '/'"),
    ({"/a?b=1": {}}, "no query string"),
    ({"/a": []}, "must be a mapping"),
    ({"/a": {"statsu": 500}}, "unknown key 'statsu'"),
    ({"/a": {"status": 99}}, "status must be a number from 200 to 599"),
    ({"/a": {"fail_first": 2}}, "needs a status"),
    ({"/a": {"delay": 3600}}, "delay must be"),
    ({"/a": {"headers": {"X": "line\nbreak"}}}, "headers must be"),
    ({"/a": {"redirect": 5}}, "redirect must be"),
])
def test_bad_routes_are_named(rules: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        Routes(rules)  # type: ignore[arg-type]


def test_serve_reports_an_unusable_routes_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    routes = tmp_path / "routes.json"
    for content, message in (("{not json", "is not valid JSON"), ("[]", "must be a JSON object"),
                             ('{"/a": {"status": 1}}', "status must be")):
        routes.write_text(content, encoding="utf-8")
        assert main(["serve", str(tmp_path), "--port", "0", "--routes", str(routes)]) == 2
        assert message in capsys.readouterr().err
    assert main(["serve", str(tmp_path), "--port", "0", "--routes", str(tmp_path / "missing.json")]) == 2
    assert "cannot read routes file" in capsys.readouterr().err


def test_the_memory_script_measures_a_small_crawl() -> None:
    spec = importlib.util.spec_from_file_location("memory_per_page", ROOT / "scripts" / "memory_per_page.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    pages, per_page = module.measure(33, detail=True)
    assert pages == 33 and 0 < per_page < 1024 * 1024
