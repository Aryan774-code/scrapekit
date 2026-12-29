"""Regression tests for the problems found when the 0.2.0 changes were reviewed."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from conftest import EXAMPLES, Site
from scrapekit.cli import main
from scrapekit.engine import run_recipe, seed_urls
from scrapekit.errors import RecipeError
from scrapekit.fetcher import Fetcher
from scrapekit.recipe import Recipe, load_recipe, parse_recipe
from scrapekit.urls import normalize_url, redact_url

MakeRecipe = Callable[..., Recipe]
MINIMAL = "start_urls: [http://127.0.0.1/]\nitems: {selector: a, fields: {t: a}}\n"


# -- credentials in messages ---------------------------------------------------


@pytest.mark.parametrize("url, secret", [
    ("http://alice:p@ss@host/x", "@ss"),  # an "@" inside the password
    ("http://alice:pa ss@host/x", "pa ss"),  # a space inside the password
    ("http://alice:" + "s3cret" * 60 + "@host/", "s3cret"),  # the "@" comes after the 200 characters that are shown
])
def test_no_part_of_a_password_is_echoed(url: str, secret: str) -> None:
    assert secret not in redact_url(url)
    with pytest.raises(ValueError) as caught:
        normalize_url(url)
    assert secret not in str(caught.value) and "alice" not in str(caught.value)
    with pytest.raises(RecipeError) as rejected:
        parse_recipe({"start_urls": [url], "items": {"selector": "a", "fields": {"t": "a"}}})
    assert secret not in str(rejected.value)


def test_redaction_leaves_ordinary_urls_alone() -> None:
    assert redact_url("http://host/a@b?c=d@e#f@g") == "http://host/a@b?c=d@e#f@g"
    assert redact_url("see 'http://u:p@host/x' and http://host/") == "see 'http://***@host/x' and http://host/"


# -- recipe files that made the YAML reader raise something unexpected ---------------


@pytest.mark.parametrize("text, expected", [
    ("name: 2001-13-45\n" + MINIMAL, "invalid YAML"),  # an impossible date: PyYAML raises ValueError
    ("name: " + "9" * 5000 + "\n" + MINIMAL, "invalid YAML"),  # more digits than Python converts
    ("start_urls: [http://127.0.0.1/]\nitems: &a {selector: a, fields: *a}\n", "nested too deeply"),
    ("start_urls: &a [*a]\nitems: {selector: a, fields: {t: a}}\n", "nested too deeply"),
])
def test_recipe_files_the_yaml_reader_chokes_on_are_recipe_errors(tmp_path: Path, text: str, expected: str,
                                                                 capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "odd.yml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(RecipeError, match=expected):
        load_recipe(path)
    assert main(["check", str(path)]) == 2
    assert "Traceback" not in capsys.readouterr().err


def test_a_recipe_that_aliases_itself_into_millions_of_values_is_rejected_quickly(tmp_path: Path) -> None:
    levels = ["a: &a [x, x, x, x, x, x, x, x, x]"]
    for previous, name in zip("abcdefgh", "bcdefghi"):
        levels.append(f"{name}: &{name} [{', '.join(f'*{previous}' for _ in range(9))}]")
    path = tmp_path / "bomb.yml"
    path.write_text("\n".join(levels) + "\nstart_urls: *i\nitems: {selector: a, fields: {t: a}}\n", encoding="utf-8")
    started = time.perf_counter()
    with pytest.raises(RecipeError, match="too large"):
        load_recipe(path)
    assert time.perf_counter() - started < 60  # 9**9 values would take hours and gigabytes


# -- paths the operating system cannot use ---------------------------------------


def test_a_path_with_a_control_character_is_a_validation_error(make_recipe: MakeRecipe) -> None:
    with pytest.raises(RecipeError, match="output.path must not contain control characters"):
        make_recipe(["http://127.0.0.1/"], output={"path": "o\0.csv"})
    with pytest.raises(RecipeError, match="cache.dir must not contain control characters"):
        make_recipe(["http://127.0.0.1/"], cache={"dir": "c\0"})


def test_an_output_override_with_a_null_byte_is_reported_not_raised(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                  capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(tmp_path)
    arguments = ["run", str(EXAMPLES / "books.yml"), "--var", "base_url=http://127.0.0.1:9"]
    assert main([*arguments, "-o", "o\0.csv"]) == 2
    assert "error: cannot write" in capsys.readouterr().err
    assert main([*arguments, "--report", "r\0.json"]) == 2
    assert "error: cannot write" in capsys.readouterr().err


# -- an interruption before the first page -----------------------------------------


def test_an_interruption_before_the_first_page_leaves_no_csv_header_behind(
        site: Site, make_recipe: MakeRecipe, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    def interrupt(line: str) -> None:
        if "/index.html" in line:
            raise KeyboardInterrupt

    recipe = make_recipe([site.url("/index.html")], output={"path": str(tmp_path / "items.csv")})
    with pytest.raises(KeyboardInterrupt):
        run_recipe(recipe, report=interrupt)
    assert sorted(path.name for path in tmp_path.iterdir() if path.name.startswith("items")) == []


# -- sitemaps with many URLs ---------------------------------------------------------


class CountedText(str):
    """Text that counts how often it is compared with other text."""

    comparisons = 0

    def __eq__(self, other: object) -> bool:
        CountedText.comparisons += 1
        return str.__eq__(self, other)

    __hash__ = str.__hash__


def test_urls_of_a_large_sitemap_are_not_compared_with_each_other(monkeypatch: pytest.MonkeyPatch) -> None:
    # Looking every URL up in the list of the URLs before it made 40000 URLs take about 11 seconds. Counting
    # comparisons instead of seconds keeps this test independent of the machine.
    import scrapekit.sitemap as sitemap_module

    count = 3000
    sitemap = "<urlset>" + "".join(f"<url><loc>http://big.test/p/{n}</loc></url>" for n in range(count)) + "</urlset>"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="Sitemap: http://big.test/sitemap.xml\n")
        return httpx.Response(200, text=sitemap, headers={"content-type": "application/xml"})

    recipe = parse_recipe({"start_urls": ["http://big.test/p/0", {"sitemap": "http://big.test/", "limit": 100000}],
                           "items": {"selector": "a", "fields": {"t": "a"}},
                           "request": {"rate_limit": 1000}, "cache": {"enabled": False}})
    real = sitemap_module.resolve_link
    monkeypatch.setattr(sitemap_module, "resolve_link", lambda base, href: CountedText(real(base, href)))

    async def seeds() -> list[str]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            async with Fetcher(user_agent="t", request=recipe.request, allowed_hosts=recipe.allowed_hosts,
                               client=client) as fetcher:
                CountedText.comparisons = 0
                found, _ = await seed_urls(fetcher, recipe, lambda line: None)
                return found

    found = asyncio.run(seeds())
    assert len(found) == count and found[:2] == ["http://big.test/p/0", "http://big.test/p/1"]
    assert CountedText.comparisons < 10 * count, CountedText.comparisons


# -- found by the property tests (tests/test_properties.py) ---------------------------------


def test_a_host_that_is_no_host_name_is_rejected() -> None:
    # hypothesis: normalize_url("http://<") gave "http://%3C/", and normalising that gave "http://%3c/"
    for url in ("http://<", "http://a b/", "http://%41.test/", "http://ho\\st/", "http://*/"):
        with pytest.raises(ValueError, match="not a usable host name"):
            normalize_url(url)
    assert normalize_url("http://B\u00dcCHER.test/") == "http://xn--bcher-kva.test/"
    assert normalize_url("http://[::FFFF:1.2.3.4]:80/x") == "http://[::ffff:1.2.3.4]/x"
    assert normalize_url("http://my_host.test./") == "http://my_host.test./"


def test_a_path_that_is_only_an_encoded_dot_is_the_root() -> None:
    # hypothesis: resolve_link("http://h.test/", "%2e") gave "http://h.test", which normalises to "http://h.test/"
    assert normalize_url("http://h.test/%2e") == "http://h.test/"
    assert normalize_url("http://h.test/%2E%2e?q=1") == "http://h.test/?q=1"
    assert normalize_url("http://h.test/a/%2e%2e/%2e") == "http://h.test/"
    assert normalize_url("http://h.test/a/%2e") == "http://h.test/a/"  # was "/a": the directory, not a file
    assert normalize_url("http://h.test/a/b/..") == "http://h.test/a/"


def test_a_parser_error_does_not_quote_the_credentials() -> None:
    # hypothesis: user "0000", password "000\u2047". The standard library refuses the host part with a message
    # that quotes it, password included, and that message went into the report as "invalid URL: ...".
    url = "http://0000:000\u2047@host.test"
    with pytest.raises(ValueError) as caught:
        normalize_url(url)
    assert "000\u2047" not in str(caught.value) and "***@host.test" in str(caught.value)
