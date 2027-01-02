"""Tests for recipe parsing and validation."""

from __future__ import annotations

import textwrap
from pathlib import Path
from typing import Any

import pytest
import yaml

from conftest import EXAMPLES
from scrapekit.errors import RecipeError
from scrapekit.recipe import load_recipe, parse_recipe
from scrapekit.writers import row_bytes

MINIMAL = """
start_urls: [http://127.0.0.1:8000/]
items:
  selector: article
  fields:
    title: h2
"""


def parse(text: str, **kwargs: Any) -> Any:
    return parse_recipe(yaml.safe_load(textwrap.dedent(text)), **kwargs)


def problems(text: str, **kwargs: Any) -> list[str]:
    with pytest.raises(RecipeError) as excinfo:
        parse(text, **kwargs)
    return excinfo.value.problems


def test_minimal_recipe_gets_polite_defaults() -> None:
    recipe = parse(MINIMAL, default_name="mini")
    assert recipe.name == "mini"
    assert recipe.start_urls == ("http://127.0.0.1:8000/",)
    assert recipe.allowed_hosts == frozenset({"127.0.0.1:8000"})
    assert recipe.request.rate_limit == 1.0
    assert recipe.request.concurrency == 2
    assert recipe.cache.enabled and recipe.cache.ttl == 86400
    assert recipe.pagination.next is None
    assert (recipe.output.format, recipe.output.path) == ("csv", "out/mini.csv")

    title = recipe.fields[0]
    assert (title.name, title.selector, title.attr, title.type, title.many, title.required) == (
        "title", "h2", None, "str", False, False,
    )


def test_full_recipe() -> None:
    recipe = parse(
        r"""
        name: full
        start_urls:
          - https://example.test/a
          - https://example.test/a
          - https://other.test:8443/b
        user_agent: "  my-bot/1.0 (me@example.test)  "
        allowed_hosts: [CDN.example.test]
        request: {rate_limit: 0.5, concurrency: 1, timeout: 3, retries: 0, backoff: 0}
        cache: {enabled: false, dir: tmp/cache, ttl: null}
        items:
          selector: "ul.results > li"
          fields:
            link: {selector: a, attr: href, absolute: true, required: true}
            price: {selector: .price, regex: '(\d+)', type: int, default: 0}
            tags: {selector: .tag, many: true}
            id: {attr: data-id}
        pagination: {next: "a[rel=next]", max_pages: 3}
        output: {path: data/results.jsonl, include_source: true}
        """
    )
    assert recipe.start_urls == ("https://example.test/a", "https://other.test:8443/b")  # de-duplicated
    assert recipe.user_agent == "my-bot/1.0 (me@example.test)"
    assert recipe.allowed_hosts == frozenset({"cdn.example.test", "example.test", "other.test:8443"})
    assert recipe.request.rate_limit == 0.5 and recipe.request.retries == 0
    assert not recipe.cache.enabled and recipe.cache.ttl is None
    assert recipe.field_names == ["link", "price", "tags", "id"]
    assert recipe.fields[3].selector is None and recipe.fields[3].attr == "data-id"
    assert recipe.pagination.max_pages == 3
    assert recipe.output.format == "jsonl"  # inferred from the extension
    assert recipe.output.include_source


def test_variables_are_substituted_and_can_be_overridden() -> None:
    text = """
    vars: {base: "http://127.0.0.1:1111", section: books}
    start_urls: ["${base}/${section}/index.html"]
    items: {selector: article, fields: {title: h2}}
    output: {path: "out/${section}.csv"}
    """
    assert parse(text).start_urls == ("http://127.0.0.1:1111/books/index.html",)
    overridden = parse(text, variables={"base": "http://127.0.0.1:2222"})
    assert overridden.start_urls == ("http://127.0.0.1:2222/books/index.html",)
    assert overridden.output.path == "out/books.csv"


def test_undefined_variables_are_reported_once() -> None:
    found = problems(
        """
        start_urls: ["${base}/a", "${base}/b"]
        items: {selector: article, fields: {title: h2}}
        """
    )
    assert [problem for problem in found if "undefined variable '${base}'" in problem] == [found[0]]


def test_reports_every_problem_in_one_pass() -> None:
    found = problems(
        """
        start_urls: [ftp://example.test/file, not-a-url]
        user_agent: ""
        colour: blue
        request: {rate_limit: 0, concurrency: 0, retries: -1, speed: fast}
        cache: {enabled: "yes", ttl: -5}
        items:
          selector: "div[unclosed"
          fields:
            "bad name": h2
            price: {selector: .price, type: money, regex: "(unclosed"}
            link: {selector: "a >", atr: href}
        pagination: {next: "a..next", max_pages: 0}
        output: {format: xml}
        """
    )
    text = "\n".join(found)
    for expected in [
        "recipe: unknown key 'colour'",
        "start_urls: 'ftp://example.test/file' is not an absolute http(s) URL",
        "start_urls: 'not-a-url' is not an absolute http(s) URL",
        "'user_agent' must be a non-empty string",
        "request: unknown key 'speed'",
        "request.rate_limit must be a number > 0",
        "request.concurrency must be an integer >= 1",
        "request.retries must be an integer >= 0",
        "cache.enabled must be true or false",
        "cache.ttl must be a number >= 0",
        "items.selector is not a valid CSS selector",
        "items.fields.bad name: field names must be identifiers",
        "items.fields.price.type must be one of str, int, float",
        "items.fields.price.regex is not a valid regular expression",
        "items.fields.link: unknown key 'atr'",
        "items.fields.link.selector is not a valid CSS selector",
        "pagination.next is not a valid CSS selector",
        "pagination.max_pages must be an integer >= 1",
        "output.format must be one of csv, jsonl",
    ]:
        assert expected in text, f"missing: {expected}\n{text}"


@pytest.mark.parametrize(("default", "what"), [
    ("2024-01-01", "the date 2024-01-01"),
    ("2024-01-01 10:00:00", "the date and time 2024-01-01 10:00:00"),
    (".nan", "nan, which is not a finite number"),
    ("-.inf", "-inf, which is not a finite number"),
    ("[a, 2024-01-01]", "the date 2024-01-01"),
    ("{a: [1, .nan]}", "nan, which is not a finite number"),
    ("{2024-01-01: a}", "the date 2024-01-01"),
    ("!!binary aGVsbG8=", "a value of the type bytes that cannot be written"),
    ("!!set {a, b}", "a value of the type set that cannot be written"),
    ('"\\ud800"', "text with half of a surrogate pair"),
    ("0x" + "f" * 5000, "a value of the type int that cannot be written"),
])
@pytest.mark.parametrize("section", ["items", "detail"])
def test_a_default_that_cannot_be_written_is_refused(section: str, default: str, what: str) -> None:
    text = MINIMAL + "detail:\n  fields:\n    blurb: p\n"
    name = "title" if section == "items" else "blurb"
    text = text.replace(f"    {name}: ", f"    other: {{default: {default}}}\n    {name}: ")
    found = problems(text)
    assert len(found) == 1 and found[0].startswith(f"{section}.fields.other.default is {what}"), found
    assert "put it in quotes" in found[0]


@pytest.mark.parametrize(("default", "value"), [
    ('"2024-01-01"', "2024-01-01"), ('".nan"', ".nan"), ("0", 0), ("-1.5", -1.5), ("1e300", "1e300"), ("yes", True),
    ("null", None), ("''", ""), ("n/a", "n/a"), ("\u00e9 \U0001f4d6", "\u00e9 \U0001f4d6"), ("[a, 1, null]", ["a", 1, None]),
    ("{a: [1]}", {"a": [1]}), ("[]", [])])
def test_defaults_that_can_be_written_are_accepted(default: str, value: Any) -> None:
    recipe = parse(MINIMAL.replace("title: h2", f"title: {{selector: h2, default: {default}}}"))
    assert recipe.fields[0].default == value
    for output_format in ("csv", "jsonl"):
        assert row_bytes({"title": recipe.fields[0].default}, ["title"], output_format)


@pytest.mark.parametrize(
    "document",
    ["[]", "start_urls: []\nitems: {selector: a, fields: {t: a}}", "start_urls: [http://x.test/]",
     "start_urls: [http://x.test/]\nitems: {selector: a, fields: {}}"],
)
def test_rejects_incomplete_recipes(document: str) -> None:
    with pytest.raises(RecipeError):
        parse(document)


def test_error_message_lists_problems_with_the_file_name(tmp_path: Path) -> None:
    path = tmp_path / "broken.yml"
    path.write_text("start_urls: [nope]\nitems: {selector: a, fields: {t: a}}\nextra: 1\n", encoding="utf-8")
    with pytest.raises(RecipeError) as excinfo:
        load_recipe(path)
    message = str(excinfo.value)
    assert message.startswith(f"{path}: 2 problems found")
    assert "  - recipe: unknown key 'extra'" in message


def test_load_recipe_reports_missing_files_and_bad_yaml(tmp_path: Path) -> None:
    with pytest.raises(RecipeError, match="cannot read recipe file"):
        load_recipe(tmp_path / "missing.yml")
    bad = tmp_path / "bad.yml"
    bad.write_text("items: [unclosed", encoding="utf-8")
    with pytest.raises(RecipeError, match="invalid YAML"):
        load_recipe(bad)


@pytest.mark.parametrize("name", ["books.yml", "books_detail.yml", "catalogue_jsonl.yml", "books_sitemap.yml"])
def test_bundled_recipes_are_valid_and_point_at_loopback(name: str) -> None:
    recipe = load_recipe(EXAMPLES / name)
    assert recipe.name == Path(name).stem
    assert recipe.start_urls or recipe.sitemaps
    assert all(url.startswith("http://127.0.0.1:") for url in recipe.start_urls)
    assert all(spec.site.startswith("http://127.0.0.1:") for spec in recipe.sitemaps)


@pytest.mark.parametrize("name", ["../../escaped", "a/b", "/etc/cron.d/x", r"..\..\escaped", r"C:\x"])
def test_a_name_cannot_lead_the_output_out_of_its_folder(name: str) -> None:
    recipe = {**yaml.safe_load(MINIMAL), "name": name}
    with pytest.raises(RecipeError) as excinfo:
        parse_recipe(recipe)
    assert excinfo.value.problems == [
        "'name' must not contain '/' or '\\' unless output.path is set, because the output file is named after it"
    ]
    # With a path of its own the name is only a label.
    recipe["output"] = {"path": "out/x.csv"}
    assert (parse_recipe(recipe).name, parse_recipe(recipe).output.path) == (name, "out/x.csv")


def test_a_name_from_a_variable_is_checked_after_it_is_filled_in() -> None:
    text = "name: ${section}\nvars: {section: books}\n" + MINIMAL
    assert parse(text).output.path == "out/books.csv"
    assert len(problems(text, variables={"section": "../x"})) == 1
