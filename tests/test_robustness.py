"""Regression tests: input from real-world sites that used to break the rules or the run."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from encodings import aliases
from pathlib import Path
from typing import Any

import pytest

from conftest import Site, book
from scrapekit.cache import DiskCache
from scrapekit import charset
from scrapekit.charset import decode_body
from scrapekit.cli import main
from scrapekit.engine import CrawlResult, crawl
from scrapekit.errors import RecipeError
from scrapekit.recipe import Recipe, load_recipe

MakeRecipe = Callable[..., Recipe]
LINK = {"selector": "article.book", "fields": {"url": {"selector": "a", "attr": "href", "absolute": True}}}


def run(recipe: Recipe, **kwargs: Any) -> CrawlResult:
    return asyncio.run(crawl(recipe, **kwargs))


def outcomes(result: CrawlResult) -> list[str]:
    return [page.outcome for page in result.pages]


# -- robots.txt must be applied to the URL that is really requested ----------


@pytest.mark.parametrize("path", ["/books/../private/staff-picks.html", "/books/%2e%2E/private/staff-picks.html",
                                  "/%70rivate/staff-picks.html"])
def test_other_spellings_of_a_disallowed_path_are_blocked(site: Site, make_recipe: MakeRecipe, path: str) -> None:
    result = run(make_recipe([site.url(path)]))
    assert outcomes(result) == ["blocked"]
    assert site.paths() == []


def test_next_link_with_dot_segments_cannot_reach_a_disallowed_page(site: Site, make_recipe: MakeRecipe) -> None:
    start = site.page("/a", book("One") + f'<a class="next" href="{site.url("/x/../private/staff-picks.html")}">n</a>')
    result = run(make_recipe([start]))
    assert outcomes(result) == ["ok", "blocked"]
    assert site.paths() == ["/a"]


def test_robots_file_with_a_byte_order_mark_is_obeyed(site: Site, make_recipe: MakeRecipe) -> None:
    site.robots_override = (200, "\ufeffUser-agent: *\nDisallow: /private/\n")
    assert outcomes(run(make_recipe([site.url("/private/staff-picks.html")]))) == ["blocked"]


def test_allow_all_before_a_disallow_does_not_hide_it(site: Site, make_recipe: MakeRecipe) -> None:
    site.robots_override = (200, "User-agent: *\n\nAllow: /\nDisallow: /private/\n")
    assert outcomes(run(make_recipe([site.url("/private/staff-picks.html")]))) == ["blocked"]


def test_robots_redirects_are_rate_limited_and_bounded(site: Site, make_recipe: MakeRecipe) -> None:
    site.redirect("/robots.txt", "/r1")
    site.redirect("/r1", "/r2")
    site.page("/r2", "User-agent: *\nDisallow: /private/\n", "text/plain")
    result = run(make_recipe([site.url("/private/staff-picks.html")], request={"rate_limit": 5}))
    assert outcomes(result) == ["blocked"]
    times = [hit.time for hit in site.hits]
    assert min(later - earlier for earlier, later in zip(times, times[1:])) >= 0.1

    site.hits.clear()
    site.redirect("/r1", "/robots.txt")
    result = run(make_recipe([site.url("/index.html")]))
    assert outcomes(result) == ["blocked"]  # unreadable rules mean "stay away"
    assert len(site.hits) == 6


# -- rate limiting -----------------------------------------------------------


def test_a_slow_response_is_not_followed_by_a_burst(site: Site, make_recipe: MakeRecipe) -> None:
    def slow() -> tuple[int, dict[str, str], str]:
        time.sleep(0.6)
        return 200, {"Content-Type": "text/html"}, book("Slow")

    site.routes["/slow"] = slow
    starts = [site.url("/slow"), *(site.page(f"/p{n}", book(str(n))) for n in range(4))]
    run(make_recipe(starts, request={"rate_limit": 5, "concurrency": 1}, pagination={"next": None}))
    times = sorted(hit.time for hit in site.hits)  # five start URLs: the server need not see them in order
    gaps = [later - earlier for earlier, later in zip(times, times[1:])]
    assert len(gaps) == 5 and min(gaps) >= 0.1, gaps


def test_retry_after_holds_back_other_requests_to_the_host(site: Site, make_recipe: MakeRecipe) -> None:
    def throttled() -> tuple[int, dict[str, str], str]:
        if site.count("/busy") == 1:
            return 429, {"Retry-After": "1"}, ""
        return 200, {"Content-Type": "text/html"}, book("Busy")

    site.routes["/busy"] = throttled
    others = [site.page(f"/p{n}", book(str(n))) for n in range(3)]
    result = run(make_recipe([site.url("/busy"), *others], request={"rate_limit": 20, "concurrency": 1},
                             pagination={"next": None}))
    assert result.ok and len(result.items) == 4
    refused = next(hit.time for hit in site.hits if hit.path == "/busy")
    assert min(hit.time for hit in site.hits if hit.time > refused) - refused >= 0.95


# -- one bad page or link must not end the crawl -----------------------------


def test_corrupt_compression_is_a_page_error(site: Site, make_recipe: MakeRecipe) -> None:
    bad = site.page("/gz", b"this is not gzip", **{"Content-Encoding": "gzip"})
    result = run(make_recipe([bad, site.url("/page-3.html")]))
    assert outcomes(result) == ["error", "ok"]
    assert "DecodingError" in result.errors[0].detail
    assert len(result.items) == 3


def test_malformed_links_and_redirects_do_not_crash(site: Site, make_recipe: MakeRecipe) -> None:
    next_link = site.page("/next", book("One") + '<a class="next" href="http://[broken/">next</a>')
    field = site.page("/field", book("Two", "http://[broken"))
    redirect = site.redirect("/redirect", "http://[broken/")
    assert outcomes(run(make_recipe([next_link]))) == ["ok"]
    assert run(make_recipe([field], items=LINK)).items == [{"url": None}]
    result = run(make_recipe([redirect]))
    assert "redirect to unsupported URL" in result.errors[0].detail


def test_unusable_cache_directory_does_not_lose_the_crawl(site: Site, make_recipe: MakeRecipe, tmp_path: Path) -> None:
    (tmp_path / "file").write_text("x", encoding="utf-8")
    result = run(make_recipe([site.url("/page-3.html")], cache={"dir": str(tmp_path / "file")}))
    assert result.ok and len(result.items) == 3


def test_cache_entry_with_a_body_of_the_wrong_type_is_ignored(tmp_path: Path) -> None:
    cache = DiskCache(tmp_path)
    path = cache.put("http://a.test/", 200, "body")
    record = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**record, "text": 5}), encoding="utf-8")
    assert cache.get("http://a.test/") is None


# -- wrong data --------------------------------------------------------------


def test_the_same_page_is_not_extracted_twice(site: Site, make_recipe: MakeRecipe) -> None:
    page = site.url("/page-3.html")
    assert len(run(make_recipe([page, f"{page}#books"])).items) == 3
    result = run(make_recipe([page, site.url("/moved.html")]))  # /moved.html redirects to page 3
    assert len(result.items) == 3
    assert outcomes(result) == ["ok", "skipped"]


@pytest.mark.parametrize(
    ("content_type", "head"),
    [("text/html", '<meta charset="windows-1252">'), ("text/html; charset=iso-8859-1", ""),
     ("text/html; charset=no-such-charset", '<meta charset="utf-8">')],
)
def test_page_encoding(site: Site, make_recipe: MakeRecipe, content_type: str, head: str) -> None:
    encoding = "utf-8" if "utf-8" in head else "cp1252"
    page = site.page("/enc", (head + book("Caf\u00e9 \u201cNoir\u201d")).encode(encoding), content_type)
    assert run(make_recipe([page])).items[0]["title"] == "Caf\u00e9 \u201cNoir\u201d"


CYRILLIC = "\u041f\u0440\u0438\u0432\u0435\u0442"
TAG = '<meta charset="windows-1251">'


@pytest.mark.parametrize("head", [
    "<script>" + "x = 1;\n" * 2000 + "</script>" + TAG,
    "<!-- " + "filler " * 2000 + " -->" + TAG,
    '<style>a > b { color: red }</style><link rel="x" title=">">' * 200 + TAG,
    "<!-- <meta charset='koi8-r'> -->" + TAG,
    "<!--><!---><meta charset=windows-1251>",
    "<script>document.write('<meta charset=\"koi8-r\">')</script>" + TAG,
    "<title>How <meta charset=koi8-r> works</title>" + TAG,
    '<meta name="description" content="Our charset=koi8-r guide">' + TAG,
    '<meta name="description" content="see <meta charset=koi8-r>">' + TAG,
    '<meta charset="no-such-name">' + TAG,
    "<META HTTP-EQUIV=Content-Type CONTENT='text/html; charset=windows-1251'>",
    '<meta content="text/html; charset=windows-1251" http-equiv="content-type">',
    '<meta http-equiv="Content-Type" content="text/html"; charset="windows-1251">',
    '<?xml version="1.0" encoding="koi8-r"?><html><head>' + TAG,
    # Not correct, and read right all the same, as before.
    '<meta name="content-type" content="text/html; charset=windows-1251">',
    '<meta charset="windows-1251><link rel="x">',
    '<html lang="en><title>x</title><meta charset=windows-1251>',
    "<title>never closed" + TAG,
    "<body><p>text</p>" + TAG,
    '<?xml version="1.0" encoding="windows-1251"?><html>',
])
def test_the_declaration_of_a_page_is_found_where_a_browser_finds_it(head: str) -> None:
    assert decode_body((head + CYRILLIC).encode("cp1251")) == head + CYRILLIC


@pytest.mark.parametrize("head", [
    "<!-- " + TAG + " -->", "<script>'" + TAG + "'</script>", '<meta name="keywords" content="charset=koi8-r, html">',
    "<body>" + "<p>text</p>" * 1000 + TAG,  # long after the head
    '<meta charset="utf-16">'])
def test_what_is_no_declaration_leaves_a_page_in_utf_8(head: str) -> None:
    assert decode_body((head + CYRILLIC).encode("utf-8")) == head + CYRILLIC


@pytest.mark.parametrize("label", ["none", "no-such-charset", "hex", "utf-7"])
def test_a_header_that_names_no_encoding_leaves_it_to_the_page(label: str) -> None:
    assert decode_body((TAG + CYRILLIC).encode("cp1251"), label) == TAG + CYRILLIC
    assert decode_body(CYRILLIC.encode("utf-8"), label) == CYRILLIC
    assert decode_body((TAG + CYRILLIC).encode("utf-8"), "utf-8") == TAG + CYRILLIC  # a name that is one comes first


def test_a_document_that_is_served_as_xml_goes_by_its_xml_declaration(site: Site, make_recipe: MakeRecipe) -> None:
    declared = '<?xml version="1.0" encoding="windows-1251"?><html><head><meta charset="koi8-r"></head>'
    body = (declared + book(CYRILLIC)).encode("cp1251")
    for content_type, right in (("application/xhtml+xml", True), ("text/html", False)):
        page = site.page("/enc", body, content_type)
        assert (run(make_recipe([page], cache={"enabled": False})).items[0]["title"] == CYRILLIC) is right


@pytest.mark.parametrize("unit", [b"<meta x ", b'<meta content="', b'<a b=">" ', b"<!--", b"<!--x-->", b"<", b"<script>",
                                  b"<title><style>", b"<meta charset=zz>", b"<  ", b"= ", b"<!x>"])
def test_the_declaration_of_a_large_page_is_found_quickly(unit: bytes) -> None:
    body = unit * (3_000_000 // len(unit)) + b'c="'
    started = time.perf_counter()
    decode_body(body)
    # Half a second. It was 11 seconds for the first one, and four times as much for a page twice the size.
    assert time.perf_counter() - started < 5


@pytest.mark.parametrize("declared_in", ["header", "meta"])
@pytest.mark.parametrize(
    ("label", "encoding", "title"),
    [("gb2312", "gb18030", "\u6731\u9555\u57fa"), ("GBK", "gb18030", "\u3400 \u20ac"),
     ("x-gbk", "gb18030", "\u9555"), ("Shift_JIS", "cp932", "\u2460 \u9ad9\u6a4b"), ("x-sjis", "cp932", "\u6771\u4eac"),
     ("euc-kr", "cp949", "\ub620\ubc29\uac01\ud558"), ("ks_c_5601-1987", "cp949", "\ubdc1"),
     ("x-euc-jp", "euc_jp", "\u6771\u4eac"), ("iso-8859-9", "cp1254", "\u015eehir \u201c5 \u20ac\u201d"),
     ("tis-620", "cp874", "\u0e44\u0e17\u0e22 \u201c5 \u20ac\u201d"),
     ("big5", "cp950", "\u7e41\u9ad4 \u7881\u88cf\u6052\u92b9 \u20ac"), ("Big5", "big5hkscs", "\u43f0 \u3041\u2460"),
     ("x-x-big5", "cp950", "\u88cf"), ("windows-949", "cp949", "\ub620\ubc29\uac01\ud558"),
     ("x-cp1251", "cp1251", "\u041f\u0440\u0438\u0432\u0435\u0442"), ("koi", "koi8_r", "\u041f\u0440\u0438\u0432\u0435\u0442"),
     ("x-mac-roman", "mac_roman", "Caf\u00e9 \u20ac"), ("x-mac-ukrainian", "mac_cyrillic", "\u0490\u0491 \u20ac"),
     ("logical", "iso8859_8", "\u05e9\u05dc\u05d5\u05dd"), ("iso88592", "iso8859_2", "\u017b\u00f3\u0142\u0107"),
     ("x-unicode20utf8", "utf-8", "\u20b9 \u65e5\u672c")])
def test_an_encoding_label_means_what_it_means_in_a_browser(site: Site, make_recipe: MakeRecipe, label: str,
                                                            encoding: str, title: str, declared_in: str) -> None:
    head, content_type = f'<meta charset="{label}">', "text/html"
    if declared_in == "header":
        head, content_type = "", f"text/html; charset={label}"
    page = site.page("/enc", (head + book(title)).encode(encoding), content_type)
    assert run(make_recipe([page])).items[0]["title"] == title


@pytest.mark.parametrize("label", ["euc-jp", "x-euc-jp"])
def test_euc_jp_has_the_characters_of_windows(label: str) -> None:
    # \u2460 and \u3231 are in row 13, \u7e8a and \u2170 in rows 89 to 92; the last pair has no character.
    body = b"\xad\xa1\xad\xea " + "\u682a\u5f0f".encode("euc_jp") + b" \xf9\xa1\xfc\xf1 \xa9\xa1a"
    assert decode_body(body, label) == "\u2460\u3231 \u682a\u5f0f \u7e8a\u2170 \ufffd\ufffda"
    assert decode_body(b"a\xad", label) == "a\ufffd"


def test_no_encoding_name_can_stop_a_page_from_being_read() -> None:
    names = {*aliases.aliases, *aliases.aliases.values(), *charset._LABELS, *charset._READ_AS, "", "no-such", "a\0b",
             "\u00e9", "x" * 300, "undefined", "unicode", "x-user-defined", "replacement"}
    bodies = [bytes(range(256)), bytes(range(255, -1, -1)), b"\xa3", b"\xad", b"\x8f\xa1", b"\xc6\xcf\xf9", b""]
    for name in names:
        for body in bodies:
            decode_body(body, name).encode("utf-8")
            decode_body(f'<meta charset="{name}">'.encode() + body).encode("utf-8")
    assert all(charset.codecs.lookup(codec) for codec in charset._LABELS.values())


@pytest.mark.parametrize("encoding", ["gb2312", "gbk", "shift_jis", "euc_kr", "iso8859-9", "iso8859-11", "tis-620",
                                      "euc_jp", "iso2022_jp"])
def test_a_page_that_is_correct_as_declared_reads_as_declared(encoding: str) -> None:
    # Everything the encoding has, without the control characters 0x80 to 0x9f, which browsers read as punctuation,
    # and without the Korean syllables that Python spells out in eight bytes beginning with the filler U+3164, which
    # browsers do not put together.
    characters = (chr(code).encode(encoding, "ignore") for code in range(0x10000)
                  if not 0x80 <= code < 0xa0 and code != 0x3164)
    body = b"".join(character for character in characters if len(character) <= 2)
    assert decode_body(body, encoding) == body.decode(encoding)


def test_base_href_is_used_for_relative_links(site: Site, make_recipe: MakeRecipe) -> None:
    page = site.page("/shop/list", '<base href="/other/">' + book("One", "b.html") +
                     '<a class="next" href="two">next</a>')
    site.page("/other/two", book("Two", "c.html"))
    result = run(make_recipe([page], items=LINK))
    assert [item["url"] for item in result.items] == [site.url("/other/b.html"), site.url("/other/c.html")]


def test_infinite_numbers_are_not_values(site: Site, make_recipe: MakeRecipe) -> None:
    page = site.page("/inf", book("Infinity") + book("nan") + book("2.5"))
    items = {"selector": "article.book", "fields": {"value": {"selector": "a", "type": "float"}}}
    assert [item["value"] for item in run(make_recipe([page], items=items)).items] == [None, None, 2.5]


# -- recipes and the command line --------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"user_agent": "b\u00f6t/1.0"}, "'user_agent' must be one line of ASCII"),
        ({"user_agent": "bot/1.0\nX-Other: 1"}, "'user_agent' must be one line of ASCII"),
        ({"start_urls": ["http://127.0.0.1:99999/"]}, "is not an absolute http"),
        ({"items": {"fields": {"source_url": "a"}}, "output": {"include_source": True}}, "the name is taken"),
    ],
)
def test_recipes_that_could_not_work_are_rejected(make_recipe: MakeRecipe, overrides: dict[str, Any],
                                                  message: str) -> None:
    arguments = {"start_urls": ["http://127.0.0.1/"], **overrides}
    with pytest.raises(RecipeError, match=message):
        make_recipe(arguments.pop("start_urls"), **arguments)


def test_recipe_in_another_encoding_is_a_recipe_error(tmp_path: Path) -> None:
    path = tmp_path / "latin1.yml"
    path.write_bytes("name: caf\u00e9\n".encode("latin-1"))
    with pytest.raises(RecipeError, match="not valid UTF-8"):
        load_recipe(path)


def _minimal_recipe(path: Path, url: str) -> Path:
    path.write_text(f'start_urls: ["{url}"]\nrequest: {{rate_limit: 100, retries: 0}}\n'
                    "items: {selector: article.book, fields: {title: h2 a}}\n", encoding="utf-8")
    return path


def test_unwritable_output_is_reported_before_the_crawl(site: Site, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                        capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(tmp_path)
    recipe = _minimal_recipe(tmp_path / "r.yml", site.url("/index.html"))
    (tmp_path / "file").write_text("x", encoding="utf-8")
    for target in ("file/items.csv", "."):
        assert main(["run", str(recipe), "-o", target]) == 2
        assert "error: cannot write" in capsys.readouterr().err
    assert site.hits == []


def test_serve_rejects_an_impossible_port(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["serve", str(tmp_path), "--port", "99999"]) == 2
    assert "error: cannot serve" in capsys.readouterr().err


def test_output_that_the_console_cannot_encode_does_not_crash(tmp_path: Path) -> None:
    recipe = _minimal_recipe(tmp_path / "r.yml", "http://127.0.0.1/\u65e5\u672c")
    done = subprocess.run([sys.executable, "-m", "scrapekit", "check", str(recipe)], capture_output=True, timeout=30,
                          env={**os.environ, "PYTHONIOENCODING": "cp1252"})
    assert done.returncode == 0, done.stderr
    assert b"http://127.0.0.1/\\u65e5\\u672c" in done.stdout


def test_unreachable_robots_is_not_reported_as_a_rule(site: Site, make_recipe: MakeRecipe) -> None:
    site.robots_override = (500, "oops")
    result = run(make_recipe([site.url("/index.html")]))
    assert result.pages[0].detail == "host disallowed, robots.txt HTTP 500"
