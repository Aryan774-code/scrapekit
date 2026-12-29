"""Property-based tests for the pure functions: URLs, robots.txt, Retry-After and recipe validation.

The profile is set in ``conftest.py``: derandomised, no deadline, 200 examples.
"""

from __future__ import annotations

import copy
import math
import re
import urllib.robotparser
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from typing import Any

import pytest
from hypothesis import assume, example, given, settings
from hypothesis import strategies as st

from scrapekit.charset import decode_body
from scrapekit.errors import RecipeError
from scrapekit.fetcher import MAX_RETRY_AFTER, MAX_RETRY_DELAY, _retry_after_seconds, retry_delay
from scrapekit.recipe import Recipe, load_recipe, parse_recipe
from scrapekit.robots import RuleGroup, _matches, parse_rules
from scrapekit.sitemap import locations
from scrapekit.urls import host_of, normalize_url, redact_url, resolve_link, shown

# -- URL normalisation -------------------------------------------------------------------

URL_PIECES = st.sampled_from([
    "http://", "https://", "HTTP://", "//", "/", "..", ".", "%2e", "%2E%2e", "%2f", "%40", "@", ":", "?", "#", "&",
    "=", "\\", " ", "\t", "\n", "[", "]", "::1", "%", "%zz", "host", "example.test", "127.0.0.1", "EXAMPLE.test",
    "xn--bcher-kva.test", "bücher.test", "80", "443", "8080", "99999", "user", "pass", "a", "b", "é", "\x00", "ftp://",
    "javascript:", "mailto:", "%00", "+", ";", "~", "*", "'", '"', "<", ">", "^", "|", "{", "}", "`",
])
URL_TEXT = st.one_of(st.lists(URL_PIECES, max_size=12).map("".join), st.text(max_size=40))
SAFE_SECRET = st.text(alphabet=st.characters(blacklist_characters="/?#", blacklist_categories=("Cs",)),
                      min_size=4, max_size=30).filter(lambda text: text.strip() == text and "***" not in text)


def normalized(url: str) -> str | None:
    try:
        return normalize_url(url)
    except ValueError:
        return None


@given(URL_TEXT)
@example("http://127.0.0.1:8765/a/../b/%2e%2e/c?q=1#frag")
@example("http://user:pass@host/")
@example("http://host:80/")
@example("http://<")  # found by hypothesis: came out as the host "%3C", and as "%3c" the second time
@example("http://h.test/%2e")  # found by hypothesis: came out without a path, and with "/" the second time
@example("http://a b/")
@example("http://http://http://%2E%2e")
@example("http://[::FFFF:1.2.3.4]/x")
def test_normalising_a_url_twice_changes_nothing(url: str) -> None:
    once = normalized(url)  # anything but ValueError fails the test
    if once is None:
        return
    assert normalize_url(once) == once
    assert once.startswith(("http://", "https://")) and "#" not in once
    assert "@" not in host_of(once) and host_of(once)
    assert host_of(once) == host_of(once).lower()


@given(st.sampled_from(["http://h.test/", "http://h.test/a/b/c.html?q=1", "https://h.test:8443/a/", "http://[::1]/x"]),
       URL_TEXT)
def test_resolving_a_link_raises_nothing_but_value_error(base: str, href: str) -> None:
    try:
        target = resolve_link(base, href)
    except ValueError:
        return
    assert normalize_url(target) == target and "@" not in host_of(target)


@given(user=SAFE_SECRET, password=SAFE_SECRET, scheme=st.sampled_from(["http", "https"]),
       rest=st.sampled_from(["", "/", "/path?x=1", ":8080/a#b", "/" + "a" * 300]))
@example(user="alice", password="p@ss word", scheme="http", rest="/")
@example(user="alice", password="x" * 30, scheme="http", rest="/" + "a" * 300)
@example(user="0000", password="000\u2047", scheme="http", rest="")  # found by hypothesis: the parser's own message
def test_credentials_never_survive(user: str, password: str, scheme: str, rest: str) -> None:
    assume(password not in f"{scheme}://***@host.test{rest}" and password not in "URLs with credentials "
           "(user:password@host) are not supported: not an http(s) URL: no host in URL:")
    url = f"{scheme}://{user}:{password}@host.test{rest}"
    assert password not in redact_url(url) and password not in shown(url)
    with pytest.raises(ValueError) as caught:
        normalize_url(url)
    assert password not in str(caught.value)


@given(st.text(max_size=60))
def test_redacting_twice_changes_nothing(text: str) -> None:
    assert redact_url(redact_url(text)) == redact_url(text)


# -- robots.txt ---------------------------------------------------------------------------

ROBOTS_LINES = st.lists(st.one_of(
    st.text(max_size=30),
    st.builds("{}:{}".format,
              st.sampled_from(["User-agent", "user-agent", "Disallow", "Allow", "Crawl-delay", "Sitemap", "Host", ""]),
              st.one_of(st.text(max_size=20), st.sampled_from([" *", " /", " /a/*/b$", " 1e999", " nan", " -1", " 2.5",
                                                                " scrapekit", " %zz", " /%E9", " $", " **"]))),
), max_size=25)


@given(lines=ROBOTS_LINES, newline=st.sampled_from(["\n", "\r\n", "\r"]), path=st.text(max_size=30),
       agent=st.one_of(st.text(max_size=15), st.just("scrapekit/0.3")))
def test_parsing_any_robots_txt_and_asking_about_any_url_never_raises(lines: list[str], newline: str, path: str,
                                                                    agent: str) -> None:
    rules = parse_rules(newline.join(lines))
    assert rules.can_fetch(agent, "http://h.test/" + path) in (True, False)
    delay = rules.crawl_delay(agent)
    assert delay is None or (math.isfinite(delay) and delay >= 0)


SEGMENT = st.text(alphabet="abc", min_size=1, max_size=2)
PLAIN_PATH = st.lists(SEGMENT, min_size=0, max_size=3).map(lambda parts: "/" + "/".join(parts))
PLAIN_RULES = st.lists(st.tuples(st.booleans(), PLAIN_PATH), max_size=6)


def robots_text(groups: list[tuple[str, list[tuple[bool, str]]]]) -> str:
    lines: list[str] = []
    for agent, rules in groups:
        lines.append(f"User-agent: {agent}")
        lines.extend(f"{'Allow' if allowed else 'Disallow'}: {path}" for allowed, path in rules)
        if not rules:  # without any rule line, the User-agent line would join the group that follows
            lines.append("Disallow:")
        lines.append("")
    return "\n".join(lines)


def obvious_verdict(rules: list[tuple[bool, str]], path: str) -> bool:
    """RFC 9309 for rules without wildcards, written the slow and obvious way."""
    best_length, verdict = -1, True
    for allowed, prefix in rules:
        if path.startswith(prefix):
            if len(prefix) > best_length or (len(prefix) == best_length and allowed):
                best_length, verdict = len(prefix), allowed
    return verdict


@given(star=PLAIN_RULES, named=st.one_of(st.none(), PLAIN_RULES), path=PLAIN_PATH,
       named_first=st.booleans())
def test_prefix_rules_agree_with_an_obvious_implementation_and_with_the_standard_library(
        star: list[tuple[bool, str]], named: list[tuple[bool, str]] | None, path: str, named_first: bool) -> None:
    groups = [("*", star)] + ([("examplebot", named)] if named is not None else [])
    text = robots_text(groups[::-1] if named_first else groups)
    applicable = star if named is None else named
    url = f"http://h.test{path}"
    ours = parse_rules(text).can_fetch("ExampleBot/1.0 (test)", url)
    assert ours is obvious_verdict(applicable, path)

    # The standard library lets the first matching rule win, so it can only be asked where the order does not
    # matter: when every rule that matches says the same thing. (That is also why scrapekit has its own parser.)
    verdicts = {allowed for allowed, prefix in applicable if path.startswith(prefix)}
    if len(verdicts) <= 1:
        standard = urllib.robotparser.RobotFileParser()
        standard.parse(text.splitlines())
        assert ours is standard.can_fetch("ExampleBot/1.0 (test)", url)


PATTERN = st.text(alphabet="ab/*$", max_size=8)


@given(pattern=PATTERN, path=st.text(alphabet="ab/$", max_size=10))
@example(pattern="/a*b$", path="/ab/b")
@example(pattern="*", path="")
@example(pattern="/a$b", path="/a$b")
def test_wildcard_matching_agrees_with_a_regular_expression(pattern: str, path: str) -> None:
    anchored = pattern.endswith("$")
    body = pattern.removesuffix("$")
    expression = "".join(".*" if character == "*" else re.escape(character) for character in body)
    expected = re.fullmatch(expression + ("" if anchored else ".*"), path, re.DOTALL) is not None
    assert _matches(pattern, path) is expected


@given(st.lists(st.tuples(PATTERN.filter(bool), st.booleans()), max_size=6), st.text(alphabet="ab/", max_size=8))
def test_the_longest_matching_pattern_decides(rules: list[tuple[str, bool]], path: str) -> None:
    matching = [(len(pattern), allowed) for pattern, allowed in rules if _matches(pattern, path)]
    expected = True if not matching else any(allowed for length, allowed in matching if length == max(matching)[0])
    assert RuleGroup(rules=list(rules)).allows(path) is expected


# -- Retry-After --------------------------------------------------------------------------


@given(value=st.text(max_size=40), backoff=st.floats(min_value=0, max_value=60), attempt=st.integers(1, 11))
@example(value="nan", backoff=0.5, attempt=1)
@example(value="-inf", backoff=0.0, attempt=1)
@example(value="1e999", backoff=0.5, attempt=11)
@example(value="Thu, 01 Jan 99999 00:00:00 GMT", backoff=0.5, attempt=1)
@example(value="Mon, 31 Feb 2025 10:00:00 GMT", backoff=0.5, attempt=1)
def test_any_retry_after_gives_a_usable_delay(value: str, backoff: float, attempt: int) -> None:
    seconds = _retry_after_seconds(value)  # never raises
    assert isinstance(seconds, float)
    delay = retry_delay(backoff, attempt, value)
    own = min(backoff * 2 ** (attempt - 1), MAX_RETRY_DELAY)
    assert math.isfinite(delay) and own <= delay <= max(own, MAX_RETRY_AFTER)


@given(seconds=st.integers(0, 10_000), backoff=st.floats(min_value=0, max_value=60))
def test_retry_after_in_seconds_wins_when_it_is_longer_up_to_the_cap(seconds: int, backoff: float) -> None:
    assert retry_delay(backoff, 1, str(seconds)) == max(backoff, min(float(seconds), MAX_RETRY_AFTER))


@given(st.integers(-86_400, 86_400))
def test_retry_after_as_a_date_is_the_time_until_then(offset: int) -> None:
    moment = datetime.now(UTC) + timedelta(seconds=offset)
    seconds = _retry_after_seconds(format_datetime(moment, usegmt=True))
    assert abs(seconds - offset) < 5  # the header has whole seconds, and the test takes a moment


# -- recipes ------------------------------------------------------------------------------

VALID: dict[str, Any] = {
    "name": "books",
    "vars": {"base": "http://127.0.0.1:8765"},
    "start_urls": ["${base}/index.html", {"sitemap": "${base}/", "match": "/books/*", "limit": 5}],
    "user_agent": "test-bot/1.0",
    "allowed_hosts": ["127.0.0.1:8766"],
    "request": {"rate_limit": 2, "concurrency": 2, "timeout": 5, "retries": 1, "backoff": 0.1, "max_bytes": 1000,
                "max_crawl_delay": 10, "max_total_pages": 50},
    "cache": {"enabled": True, "dir": ".cache", "ttl": 60},
    "items": {"selector": "article", "fields": {
        "title": "h2 a",
        "price": {"selector": ".price", "regex": r"(\d+)", "type": "float", "required": True, "default": 0},
        "tags": {"selector": ".tag", "many": True, "attr": "title", "absolute": False}}},
    "detail": {"link": "h2 a", "attr": "href", "selector": "main", "fields": {"blurb": ".blurb"}},
    "pagination": {"next": "a.next", "max_pages": 3},
    "output": {"format": "csv", "path": "out/items.csv", "include_source": True, "escape_formulas": True},
}
SCALARS = st.one_of(
    st.none(), st.booleans(), st.integers(-10, 10), st.integers(), st.floats(allow_nan=True, allow_infinity=True),
    st.text(max_size=12),
    st.sampled_from(["", " ", "${x}", "${base}", "{n}", "?page={n}", "http://u:p@h/", "http://[", "a[", "(", "\x00",
                     "source_url", "csv", "jsonl", "int", "*", "http://127.0.0.1:99999/", "//", "é", "1e999"]))
VALUES = st.recursive(SCALARS, lambda inner: st.one_of(st.lists(inner, max_size=4),
                                                       st.dictionaries(st.text(max_size=8), inner, max_size=4)),
                      max_leaves=8)


def paths_of(data: Any, prefix: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    found = [prefix] if prefix else []
    if isinstance(data, dict):
        for key, value in data.items():
            found.extend(paths_of(value, (*prefix, key)))
    elif isinstance(data, list):
        for index, value in enumerate(data):
            found.extend(paths_of(value, (*prefix, index)))
    return found


VALID_PATHS = paths_of(VALID)


def check_outcome(data: Any) -> None:
    """A recipe is accepted or refused with a RecipeError that says something. Nothing else may happen."""
    try:
        recipe = parse_recipe(data)
    except RecipeError as error:
        assert error.problems and all(isinstance(problem, str) and problem for problem in error.problems)
        assert "Traceback" not in str(error)
    else:
        assert isinstance(recipe, Recipe)
        assert recipe.request.rate_limit > 0 and recipe.pagination.max_pages >= 1
        assert all("@" not in host for host in recipe.allowed_hosts)


@given(st.data())
def test_a_recipe_with_broken_values_is_accepted_or_refused_never_a_crash(data: st.DataObject) -> None:
    recipe = copy.deepcopy(VALID)
    for _ in range(data.draw(st.integers(1, 3))):
        path = data.draw(st.sampled_from(VALID_PATHS))
        action = data.draw(st.sampled_from(["replace", "replace", "delete", "add"]))
        target: Any = recipe
        try:
            for key in path[:-1]:
                target = target[key]
            if action == "delete":
                del target[path[-1]]
            elif action == "add" and isinstance(target, dict):
                target[data.draw(st.text(max_size=8))] = data.draw(VALUES)
            else:
                target[path[-1]] = data.draw(VALUES)
        except (KeyError, IndexError, TypeError):
            continue  # an earlier change removed this place
    check_outcome(recipe)


@given(VALUES)
def test_any_data_at_all_is_accepted_or_refused_never_a_crash(data: Any) -> None:
    check_outcome(data)


def test_the_recipe_the_mutations_start_from_is_valid() -> None:
    assert parse_recipe(copy.deepcopy(VALID)).name == "books"


@settings(max_examples=100)
@given(st.one_of(st.text(max_size=80), st.lists(st.sampled_from([
    "start_urls:", "  - http://127.0.0.1/", "items:", "  selector: a", "  fields:", "    t: a", "name: 2001-13-45",
    "vars: &a", "  x: *a", "a: !!python/object:os.system", "? [a, b]", ": c", "- 1", "\t", "{", "]", "'", "%YAML 9",
    "---", "...", "<<: *a", "x: !!binary =", "n: 1e999", "n: .inf", "n: 0x_", "n: 1:2:3", "t: 2001-02-30 25:61:61",
]), max_size=10).map("\n".join)))
def test_any_text_as_a_recipe_file_is_accepted_or_a_recipe_error(tmp_path_factory: pytest.TempPathFactory,
                                                               text: str) -> None:
    path: Path = tmp_path_factory.mktemp("recipes") / "recipe.yml"
    path.write_bytes(text.encode("utf-8", "surrogatepass"))
    try:
        load_recipe(path)
    except RecipeError as error:
        assert error.problems


# -- smaller pure functions -----------------------------------------------------------------


@given(body=st.binary(max_size=200), charset=st.one_of(st.none(), st.text(max_size=12), st.sampled_from(
    ["utf-8", "latin-1", "utf-16", "utf-7", "idna", "punycode", "unicode-escape", "hex", "zlib", "rot13", "undefined",
     "cp1252", "shift_jis", "ascii", "UTF-8 ", "mbcs", "oem", "base64"])))
def test_any_bytes_decode_to_text_that_can_be_written_as_utf_8(body: bytes, charset: str | None) -> None:
    text = decode_body(body, charset)
    assert isinstance(text, str)
    text.encode("utf-8")  # no lone surrogates


@given(st.text(max_size=200))
def test_any_text_is_a_sitemap_with_some_number_of_locations(text: str) -> None:
    assert all(isinstance(location, str) and location.strip() == location and location for location in locations(text))
