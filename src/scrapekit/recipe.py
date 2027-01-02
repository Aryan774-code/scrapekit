"""Recipes: the YAML files that describe what to scrape and how.

A recipe is validated strictly. Unknown keys, selectors that do not compile,
bad regular expressions and non-HTTP URLs are all reported by
``scrapekit check`` before a single request is made.
"""

from __future__ import annotations

import datetime
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import soupsieve
import yaml

from scrapekit.errors import RecipeError
from scrapekit.urls import host_of, normalize_url, redact_url

FIELD_TYPES = ("str", "int", "float")
OUTPUT_FORMATS = ("csv", "jsonl")
DEFAULT_USER_AGENT = "scrapekit/0.4"

# Upper bounds. A recipe is a file somebody may have copied from elsewhere: a
# typo such as ``retries: 1000000`` should be an error, not a week-long run.
MAX_RATE_LIMIT = 1000.0
MAX_CONCURRENCY = 64
MAX_TIMEOUT = 600.0
MAX_RETRIES = 10
MAX_BACKOFF = 60.0
MAX_BYTES_LIMIT = 1024 * 1024 * 1024
MAX_CRAWL_DELAY_LIMIT = 3600.0
MAX_TTL = 10 * 365 * 86400.0
MAX_PAGES = 100_000
MAX_TOTAL_PAGES = 1_000_000
MAX_PAGE_NUMBER = 10**9
MAX_SITEMAP_URLS = 100_000
MAX_RECIPE_VALUES = 1_000_000  # scalars, lists and mappings in one recipe, aliases expanded
MAX_RECIPE_DEPTH = 50
_MOST_DIGITS = len(str(MAX_PAGE_NUMBER + MAX_PAGES * MAX_PAGE_NUMBER))  # of a page number that pagination can reach

_VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_FIELD_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_RECIPE_KEYS = {"name", "description", "vars", "start_urls", "user_agent", "allowed_hosts", "request", "cache",
                "items", "detail", "pagination", "output"}
_REQUEST_KEYS = {"rate_limit", "concurrency", "timeout", "retries", "backoff", "max_bytes", "max_crawl_delay",
                 "max_total_pages"}
_SITEMAP_KEYS = {"sitemap", "match", "limit"}
_CACHE_KEYS = {"enabled", "dir", "ttl"}
_ITEMS_KEYS = {"selector", "fields"}
_FIELD_KEYS = {"selector", "attr", "many", "regex", "type", "default", "required", "absolute"}
_DETAIL_KEYS = {"link", "attr", "selector", "fields"}
_PAGINATION_KEYS = {"next", "max_pages", "template", "start", "stop", "step"}
_OUTPUT_KEYS = {"format", "path", "include_source", "escape_formulas"}


@dataclass(frozen=True)
class FieldSpec:
    """How to extract one field from an item element.

    ``selector`` is relative to the item element; ``None`` means the item
    element itself. The value is the element's text, or the attribute named by
    ``attr``.
    """

    name: str
    selector: str | None = None
    attr: str | None = None
    many: bool = False
    regex: str | None = None
    type: str = "str"
    default: Any = None
    required: bool = False
    absolute: bool = False


@dataclass(frozen=True)
class RequestSpec:
    """Politeness and resilience settings for HTTP requests."""

    rate_limit: float = 1.0  # maximum requests per second, per host
    concurrency: int = 2  # maximum simultaneous requests overall
    timeout: float = 15.0
    retries: int = 2
    backoff: float = 0.5  # first retry delay in seconds; doubles each retry
    max_bytes: int | None = 10 * 1024 * 1024  # largest page body accepted, decompressed; None = no limit
    max_crawl_delay: float = 60.0  # a host whose robots.txt asks for a longer Crawl-delay is skipped
    #: Pages of every kind (listing, detail, sitemap file) one run may ask for, cached ones included. This is
    #: what bounds the memory a run needs; ``pagination.max_pages`` only bounds the chain of one start URL.
    max_total_pages: int = 10_000


@dataclass(frozen=True)
class CacheSpec:
    """On-disk response cache settings. ``ttl`` is in seconds; ``None`` never expires."""

    enabled: bool = True
    dir: str = ".scrapekit-cache"
    ttl: float | None = 86400.0


@dataclass(frozen=True)
class PaginationSpec:
    """How to get from one listing page to the following one.

    Either ``next`` is a CSS selector for the link to the following page, or
    ``template`` is a URL containing ``{n}``, resolved against each start URL
    and counted from ``start`` to ``stop`` (inclusive; ``None`` = until a page
    has no items) in steps of ``step``. ``max_pages`` bounds both.
    """

    next: str | None = None
    max_pages: int = 10
    template: str | None = None
    start: int = 1
    stop: int | None = None
    step: int = 1

    def template_url(self, start_url: str, index: int) -> str | None:
        """Return the URL of the ``index``-th (0-based) page of a template, or ``None`` past ``stop``."""
        number = self.start + index * self.step
        if self.template is None or (self.stop is not None and number > self.stop):
            return None
        return self._filled_in(self.template, start_url, str(number))

    @staticmethod
    def _filled_in(template: str, start_url: str, number: str) -> str:
        return normalize_url(urljoin(start_url, template.replace("{n}", number)))

    def template_prefix(self, start_url: str) -> str | None:
        """Return what the URLs of a template begin with, up to the page number; ``None`` if there is no such thing."""
        shape = self._shape(start_url)
        return shape[0][:shape[1]] if shape is not None else None

    def _shape(self, start_url: str) -> tuple[str, int, int] | None:
        """The URL of a page with a number of one digit, where that digit is, and how often it occurs."""
        if self.template is None:
            return None
        try:
            one, two = (self._filled_in(self.template, start_url, number) for number in "12")
        except ValueError:
            return None
        places = [place for place, (left, right) in enumerate(zip(one, two)) if left != right]
        return one, places[0] if places else len(one), len(places)

    def template_index(self, start_url: str, url: str) -> int | None:
        """Return the 0-based position of ``url`` among the pages of a template: the reverse of :meth:`template_url`.

        The number is read from ``url``, not searched for. ``None`` when ``url`` is no page of the template, or
        one after ``stop`` or ``max_pages``.
        """
        shape = self._shape(start_url)
        if shape is None:
            return None
        one, place, times = shape
        number = self.start  # a template that has {n} only in the fragment gives one and the same URL
        if times:
            digits = url[place:place + 1 + (len(url) - len(one)) // times]
            if not (digits.isascii() and digits.isdecimal()) or len(digits) > _MOST_DIGITS:
                return None
            number = int(digits)
        index, rest = divmod(number - self.start, self.step)
        if rest or not 0 <= index < self.max_pages or self.template_url(start_url, index) != url:
            return None
        return index


@dataclass(frozen=True)
class DetailSpec:
    """Follow a link from every item and add fields from the page it leads to.

    ``link`` is relative to the item element; ``None`` means the item element
    itself is the link. ``selector`` narrows the detail page down to one
    element; ``None`` means the whole document.
    """

    fields: tuple[FieldSpec, ...]
    link: str | None = None
    attr: str = "href"
    selector: str | None = None


@dataclass(frozen=True)
class SitemapSpec:
    """Start URLs taken from the sitemaps that a site's robots.txt lists.

    ``site`` is any URL on the site; the ``Sitemap:`` lines of its robots.txt
    are read. ``match`` is an optional shell-style pattern (``*`` and ``?``) for
    the path and query of the URLs to keep, and ``limit`` caps their number.
    """

    site: str
    match: str | None = None
    limit: int = 500


@dataclass(frozen=True)
class OutputSpec:
    """Where and how items are written."""

    format: str = "csv"
    path: str = "out/items.csv"
    include_source: bool = False
    escape_formulas: bool = False  # CSV only: defuse cells a spreadsheet would run as a formula
    default_path: bool = False  # the recipe names no path, so ``path`` was made from its name and the format


@dataclass(frozen=True)
class Recipe:
    """A validated scraping recipe."""

    name: str
    start_urls: tuple[str, ...]
    item_selector: str
    fields: tuple[FieldSpec, ...]
    user_agent: str = DEFAULT_USER_AGENT
    allowed_hosts: frozenset[str] = frozenset()
    request: RequestSpec = field(default_factory=RequestSpec)
    cache: CacheSpec = field(default_factory=CacheSpec)
    pagination: PaginationSpec = field(default_factory=PaginationSpec)
    output: OutputSpec = field(default_factory=OutputSpec)
    description: str = ""
    detail: DetailSpec | None = None
    sitemaps: tuple[SitemapSpec, ...] = ()

    @property
    def field_names(self) -> list[str]:
        """Column names in recipe order: listing fields, then detail fields."""
        detail_fields = self.detail.fields if self.detail else ()
        return [spec.name for spec in (*self.fields, *detail_fields)]


def load_recipe(path: str | Path, variables: dict[str, str] | None = None) -> Recipe:
    """Read and validate a recipe file. ``variables`` override the recipe's ``vars``."""
    file_path = Path(path)
    try:
        text = file_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RecipeError(f"cannot read recipe file: {exc.strerror or exc}", str(file_path)) from exc
    except UnicodeDecodeError as exc:
        raise RecipeError(f"recipe file is not valid UTF-8 ({exc.reason} at byte {exc.start})", str(file_path)) from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise RecipeError(f"invalid YAML: {exc}", str(file_path)) from exc
    except (ValueError, OverflowError) as exc:  # PyYAML lets these through, e.g. for the date 2001-13-45
        raise RecipeError(f"invalid YAML: a value cannot be read ({exc})", str(file_path)) from exc
    except RecursionError as exc:
        raise RecipeError("invalid YAML: the file is nested too deeply", str(file_path)) from exc
    return parse_recipe(data, variables=variables, source=str(file_path), default_name=file_path.stem)


def substitute(value: Any, variables: dict[str, str], problems: list[str]) -> Any:
    """Replace ``${name}`` placeholders in every string of a nested structure."""
    if isinstance(value, str):
        def replace(match: re.Match[str]) -> str:
            name = match.group(1)
            if name not in variables:
                problem = f"undefined variable '${{{name}}}' (define it under 'vars' or pass --var {name}=...)"
                if problem not in problems:
                    problems.append(problem)
                return match.group(0)
            return variables[name]

        return _VARIABLE.sub(replace, value)
    if isinstance(value, list):
        return [substitute(item, variables, problems) for item in value]
    if isinstance(value, dict):
        return {key: substitute(item, variables, problems) for key, item in value.items()}
    return value


def _check_size(data: Any, source: str | None) -> None:
    """Refuse data that YAML aliases have blown up, or that contains itself.

    An alias is one object used in several places; everything after this
    point walks the data as a tree, so ``[*a, *a, ...]`` nested a few levels
    deep would be millions of values, and ``&a [*a]`` would never end.
    """
    count = 0
    stack: list[tuple[Any, int]] = [(data, 0)]
    while stack:
        value, depth = stack.pop()
        count += 1
        if count > MAX_RECIPE_VALUES:
            raise RecipeError(f"the recipe is too large: more than {MAX_RECIPE_VALUES} values (YAML aliases count "
                              "once for every place they are used)", source)
        if isinstance(value, (list, dict)):
            if depth >= MAX_RECIPE_DEPTH:
                raise RecipeError(f"the recipe is nested too deeply (more than {MAX_RECIPE_DEPTH} levels; an alias "
                                  "that contains itself looks like this, too)", source)
            children = value.values() if isinstance(value, dict) else value
            stack.extend((child, depth + 1) for child in children)


def parse_recipe(
    data: Any,
    *,
    variables: dict[str, str] | None = None,
    source: str | None = None,
    default_name: str = "recipe",
) -> Recipe:
    """Validate already-parsed YAML data and build a :class:`Recipe`."""
    if not isinstance(data, dict):
        raise RecipeError("a recipe must be a YAML mapping", source)
    _check_size(data, source)
    problems: list[str] = []
    _unknown_keys(data, _RECIPE_KEYS, "recipe", problems)

    declared = data.get("vars") or {}
    if not isinstance(declared, dict):
        problems.append("'vars' must be a mapping of name -> value")
        declared = {}
    merged = {str(key): str(value) for key, value in declared.items()}
    merged.update(variables or {})
    data = substitute({key: value for key, value in data.items() if key != "vars"}, merged, problems)

    name = data.get("name") or default_name
    if not isinstance(name, str):
        problems.append("'name' must be a string")
        name = str(name)

    start_urls, sitemaps = _parse_start_urls(data.get("start_urls"), problems)
    user_agent = data.get("user_agent", DEFAULT_USER_AGENT)
    if not isinstance(user_agent, str) or not user_agent.strip():
        problems.append("'user_agent' must be a non-empty string")
        user_agent = DEFAULT_USER_AGENT
    elif not (user_agent.strip().isascii() and user_agent.strip().isprintable()):
        problems.append("'user_agent' must be one line of ASCII text (it is sent as an HTTP header)")

    hosts_raw = data.get("allowed_hosts") or []
    if not isinstance(hosts_raw, list) or not all(isinstance(host, str) for host in hosts_raw):
        problems.append("'allowed_hosts' must be a list of host names (host or host:port)")
        hosts_raw = []
    allowed_hosts = frozenset(name for host in hosts_raw for name in _host_names(host)) | frozenset(
        host_of(normalize_url(url)) for url in (*start_urls, *(spec.site for spec in sitemaps))
    )

    request = _parse_request(data.get("request"), problems)
    cache = _parse_cache(data.get("cache"), problems)
    item_selector, fields = _parse_items(data.get("items"), problems)
    detail = _parse_detail(data.get("detail"), problems)
    pagination = _parse_pagination(data.get("pagination"), start_urls, allowed_hosts, problems)
    output = _parse_output(data.get("output"), name, problems)
    _check_field_collisions(fields, detail, output, problems)

    if problems:
        raise RecipeError(problems, source)
    return Recipe(
        name=name,
        start_urls=tuple(start_urls),
        item_selector=item_selector,
        fields=tuple(fields),
        user_agent=user_agent.strip(),
        allowed_hosts=allowed_hosts,
        request=request,
        cache=cache,
        pagination=pagination,
        output=output,
        description=str(data.get("description") or ""),
        detail=detail,
        sitemaps=tuple(sitemaps),
    )


# -- section parsers ---------------------------------------------------------


def _unknown_keys(mapping: dict[Any, Any], allowed: set[str], label: str, problems: list[str]) -> None:
    for key in sorted(set(map(str, mapping)) - allowed):
        problems.append(f"{label}: unknown key '{key}'")


def _section(value: Any, allowed: set[str], label: str, problems: list[str]) -> dict[str, Any]:
    """Return an optional mapping section, or ``{}`` after recording a problem."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        problems.append(f"'{label}' must be a mapping")
        return {}
    _unknown_keys(value, allowed, label, problems)
    return value


def _number(section: dict[str, Any], key: str, default: Any, label: str, problems: list[str], *,
            minimum: float, maximum: float, exclusive: bool = False, integer: bool = False) -> Any:
    """Read a number between ``minimum`` and ``maximum``. Infinity and NaN are never accepted."""
    value = section.get(key, default)
    valid = not isinstance(value, bool) and isinstance(value, int if integer else (int, float))
    if valid:
        valid = math.isfinite(value) and (value > minimum if exclusive else value >= minimum) and value <= maximum
    if not valid:
        kind = "an integer" if integer else "a number"
        bound = f"> {minimum:g}" if exclusive else f">= {minimum:g}"
        problems.append(f"{label}.{key} must be {kind} {bound} and <= {maximum:g}")
        return default
    return value


def _boolean(section: dict[str, Any], key: str, default: bool, label: str, problems: list[str]) -> bool:
    value = section.get(key, default)
    if not isinstance(value, bool):
        problems.append(f"{label}.{key} must be true or false")
        return default
    return value


def check_selector(selector: Any) -> str | None:
    """Return an error message when ``selector`` is not a valid CSS selector."""
    if not isinstance(selector, str) or not selector.strip():
        return "must be a non-empty CSS selector string"
    try:
        soupsieve.compile(selector)
    except Exception as exc:  # soupsieve raises SelectorSyntaxError (a SyntaxError subclass)
        first_line = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
        return f"is not a valid CSS selector ({first_line})"
    return None


def _has_control_characters(text: str) -> bool:
    """True for text no operating system takes as a file name (a null byte, a line break, ...)."""
    return any(ord(character) < 32 or ord(character) == 127 for character in text)


def _host_names(host: str) -> set[str]:
    """Spell a host the way normalised URLs do (an explicit default port is dropped there)."""
    names = set()
    for scheme in ("http", "https"):
        try:
            names.add(host_of(normalize_url(f"{scheme}://{host}")))
        except ValueError:
            names.add(host.lower())
    return names


def _parse_start_urls(value: Any, problems: list[str]) -> tuple[list[str], list[SitemapSpec]]:
    """Return the literal start URLs and the ``{sitemap: ...}`` entries."""
    if isinstance(value, (str, dict)):
        value = [value]
    if not isinstance(value, list) or not value:
        problems.append("'start_urls' must be a non-empty list of URLs")
        return [], []
    urls: list[str] = []
    sitemaps: list[SitemapSpec] = []
    for url in value:
        if isinstance(url, dict):
            spec = _parse_sitemap(url, problems)
            if spec is not None and spec not in sitemaps:
                sitemaps.append(spec)
            continue
        try:
            normalize_url(url if isinstance(url, str) else "")
        except ValueError as exc:
            shown = redact_url(repr(url))  # never echo a password back, not even in an error
            if "credentials" in str(exc):
                problems.append(f"start_urls: {shown} contains credentials; URLs of the form "
                                "user:password@host are not supported")
            else:
                problems.append(f"start_urls: {shown} is not an absolute http(s) URL")
        else:
            if url not in urls:
                urls.append(url)
    return urls, sitemaps


def _parse_sitemap(entry: dict[Any, Any], problems: list[str]) -> SitemapSpec | None:
    """Validate a ``{sitemap: URL, match: PATTERN, limit: N}`` entry of ``start_urls``."""
    before = len(problems)
    _unknown_keys(entry, _SITEMAP_KEYS, "start_urls sitemap entry", problems)
    site = entry.get("sitemap")
    try:
        site = normalize_url(site if isinstance(site, str) else "")
    except ValueError:
        problems.append(f"start_urls: sitemap {redact_url(repr(site))} must be an absolute http(s) URL of the site "
                        "whose robots.txt lists the sitemaps")
    match = entry.get("match")
    if match is not None and (not isinstance(match, str) or not match):
        problems.append("start_urls: sitemap 'match' must be a pattern such as '/books/*'")
    limit = _number(entry, "limit", SitemapSpec.limit, "start_urls sitemap", problems,
                    minimum=1, maximum=MAX_SITEMAP_URLS, integer=True)
    if len(problems) > before:
        return None
    return SitemapSpec(site=str(site), match=match, limit=limit)


def _parse_request(value: Any, problems: list[str]) -> RequestSpec:
    section = _section(value, _REQUEST_KEYS, "request", problems)
    defaults = RequestSpec()
    max_bytes: int | None = None
    if section.get("max_bytes", defaults.max_bytes) is not None:
        max_bytes = _number(section, "max_bytes", defaults.max_bytes, "request", problems,
                            minimum=1, maximum=MAX_BYTES_LIMIT, integer=True)
    return RequestSpec(
        rate_limit=float(_number(section, "rate_limit", defaults.rate_limit, "request", problems,
                                 minimum=0, maximum=MAX_RATE_LIMIT, exclusive=True)),
        concurrency=_number(section, "concurrency", defaults.concurrency, "request", problems,
                            minimum=1, maximum=MAX_CONCURRENCY, integer=True),
        timeout=float(_number(section, "timeout", defaults.timeout, "request", problems,
                              minimum=0, maximum=MAX_TIMEOUT, exclusive=True)),
        retries=_number(section, "retries", defaults.retries, "request", problems,
                        minimum=0, maximum=MAX_RETRIES, integer=True),
        backoff=float(_number(section, "backoff", defaults.backoff, "request", problems,
                              minimum=0, maximum=MAX_BACKOFF)),
        max_bytes=max_bytes,
        max_crawl_delay=float(_number(section, "max_crawl_delay", defaults.max_crawl_delay, "request", problems,
                                      minimum=0, maximum=MAX_CRAWL_DELAY_LIMIT)),
        max_total_pages=_number(section, "max_total_pages", defaults.max_total_pages, "request", problems,
                                minimum=1, maximum=MAX_TOTAL_PAGES, integer=True),
    )


def _parse_cache(value: Any, problems: list[str]) -> CacheSpec:
    section = _section(value, _CACHE_KEYS, "cache", problems)
    defaults = CacheSpec()
    directory = section.get("dir", defaults.dir)
    if not isinstance(directory, str) or not directory:
        problems.append("cache.dir must be a path string")
        directory = defaults.dir
    elif _has_control_characters(directory):
        problems.append("cache.dir must not contain control characters")
        directory = defaults.dir
    ttl: float | None = defaults.ttl
    if "ttl" in section:
        ttl = None if section["ttl"] is None else float(
            _number(section, "ttl", defaults.ttl, "cache", problems, minimum=0, maximum=MAX_TTL)
        )
    return CacheSpec(enabled=_boolean(section, "enabled", defaults.enabled, "cache", problems), dir=directory, ttl=ttl)


def _parse_items(value: Any, problems: list[str]) -> tuple[str, list[FieldSpec]]:
    if not isinstance(value, dict):
        problems.append("'items' must be a mapping with 'selector' and 'fields'")
        return "", []
    _unknown_keys(value, _ITEMS_KEYS, "items", problems)
    selector: Any = value.get("selector")
    error = check_selector(selector)
    if error:
        problems.append(f"items.selector {error}")
        selector = ""
    return selector, _parse_fields(value.get("fields"), "items.fields", problems)


def _parse_fields(value: Any, section: str, problems: list[str]) -> list[FieldSpec]:
    if not isinstance(value, dict) or not value:
        problems.append(f"{section} must be a non-empty mapping of field name -> selector or options")
        return []
    parsed = [_parse_field(name, spec, section, problems) for name, spec in value.items()]
    return [spec for spec in parsed if spec is not None]


def _parse_detail(value: Any, problems: list[str]) -> DetailSpec | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        problems.append("'detail' must be a mapping with 'link' and 'fields'")
        return None
    _unknown_keys(value, _DETAIL_KEYS, "detail", problems)
    for key in ("link", "selector"):
        if value.get(key) is not None:
            error = check_selector(value[key])
            if error:
                problems.append(f"detail.{key} {error}")
    attr = value.get("attr", "href")
    if not isinstance(attr, str) or not attr:
        problems.append("detail.attr must be an attribute name")
        attr = "href"
    return DetailSpec(fields=tuple(_parse_fields(value.get("fields"), "detail.fields", problems)),
                      link=value.get("link"), attr=attr, selector=value.get("selector"))


def _check_field_collisions(fields: list[FieldSpec], detail: DetailSpec | None, output: OutputSpec,
                            problems: list[str]) -> None:
    """Every column needs its own name; a silent overwrite would lose data."""
    listing = {spec.name for spec in fields}
    detail_names = [spec.name for spec in detail.fields] if detail else []
    for name in detail_names:
        if name in listing:
            problems.append(f"detail.fields.{name}: the name is already used in items.fields")
    if output.include_source and "source_url" in (*listing, *detail_names):
        section = "items" if "source_url" in listing else "detail"
        problems.append(f"{section}.fields.source_url: the name is taken by the column that output.include_source adds")


def _unwritable(value: Any) -> str | None:
    """Say what ``value`` (a field's ``default``) contains that neither CSV nor JSON Lines can hold, if anything."""
    if isinstance(value, (list, dict)):
        parts = [*value, *value.values()] if isinstance(value, dict) else value
        return next((problem for problem in map(_unwritable, parts) if problem is not None), None)
    if isinstance(value, datetime.date):  # datetime.datetime is one, too
        return f"the {'date and time' if isinstance(value, datetime.datetime) else 'date'} {value}"
    if isinstance(value, float) and not math.isfinite(value):
        return f"{value}, which is not a finite number"
    try:
        json.dumps(value, allow_nan=False, ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError:
        return "text with half of a surrogate pair, which is no character"
    except (TypeError, ValueError):  # for example !!binary, !!set, or a number of thousands of digits
        return f"a value of the type {type(value).__name__} that cannot be written"
    return None


def _parse_field(name: Any, spec: Any, section: str, problems: list[str]) -> FieldSpec | None:
    label = f"{section}.{name}"
    if not isinstance(name, str) or not _FIELD_NAME.match(name):
        problems.append(f"{label}: field names must be identifiers (letters, digits, '_')")
        return None
    if isinstance(spec, str):  # shorthand: "title: h2 a"
        spec = {"selector": spec}
    if not isinstance(spec, dict):
        problems.append(f"{label} must be a CSS selector string or a mapping of options")
        return None

    before = len(problems)
    _unknown_keys(spec, _FIELD_KEYS, label, problems)
    selector = spec.get("selector")
    if selector is not None:
        error = check_selector(selector)
        if error:
            problems.append(f"{label}.selector {error}")
    attr = spec.get("attr")
    if attr is not None and (not isinstance(attr, str) or not attr):
        problems.append(f"{label}.attr must be an attribute name")
    regex = spec.get("regex")
    if regex is not None:
        try:
            re.compile(regex)
        except (re.error, TypeError) as exc:
            problems.append(f"{label}.regex is not a valid regular expression ({exc})")
    field_type = spec.get("type", "str")
    if field_type not in FIELD_TYPES:
        problems.append(f"{label}.type must be one of {', '.join(FIELD_TYPES)}")
    unwritable = _unwritable(spec.get("default"))
    if unwritable is not None:
        problems.append(f"{label}.default is {unwritable}; put it in quotes if it is meant as text (allowed are text, "
                        "finite numbers, true, false, null, and lists and mappings of them)")
    many = _boolean(spec, "many", False, label, problems)
    required = _boolean(spec, "required", False, label, problems)
    absolute = _boolean(spec, "absolute", False, label, problems)
    if len(problems) > before:
        return None
    return FieldSpec(name=name, selector=selector, attr=attr, many=many, regex=regex, type=field_type,
                     default=spec.get("default"), required=required, absolute=absolute)


def _parse_pagination(value: Any, start_urls: list[str], allowed_hosts: frozenset[str],
                      problems: list[str]) -> PaginationSpec:
    section = _section(value, _PAGINATION_KEYS, "pagination", problems)
    defaults = PaginationSpec()
    next_selector = section.get("next")
    if next_selector is not None:
        error = check_selector(next_selector)
        if error:
            problems.append(f"pagination.next {error}")
            next_selector = None
    max_pages = _number(section, "max_pages", defaults.max_pages, "pagination", problems,
                        minimum=1, maximum=MAX_PAGES, integer=True)
    if section.get("template") is None:
        for key in ("start", "stop", "step"):
            if key in section:
                problems.append(f"pagination.{key} only applies together with pagination.template")
        return PaginationSpec(next=next_selector, max_pages=max_pages)

    template = section["template"]
    if section.get("next") is not None:
        problems.append("pagination.next and pagination.template are alternatives; use one of them")
    start = _number(section, "start", defaults.start, "pagination", problems,
                    minimum=0, maximum=MAX_PAGE_NUMBER, integer=True)
    step = _number(section, "step", defaults.step, "pagination", problems,
                   minimum=1, maximum=MAX_PAGE_NUMBER, integer=True)
    stop: int | None = None
    if section.get("stop") is not None:
        stop = _number(section, "stop", start, "pagination", problems,
                       minimum=start, maximum=MAX_PAGE_NUMBER, integer=True)
    spec = PaginationSpec(next=next_selector, max_pages=max_pages, template=template, start=start, stop=stop, step=step)
    if not isinstance(template, str) or "{n}" not in template:
        problems.append("pagination.template must be a URL containing '{n}', for example '?page={n}'")
        return defaults
    try:
        for url in start_urls:
            first = spec.template_url(url, 0)
            if first is not None and host_of(first) not in allowed_hosts:
                problems.append(f"pagination.template leads to {host_of(first)}, which is not the host of a start "
                                "URL and not in allowed_hosts")
                break
    except ValueError as exc:
        problems.append(f"pagination.template does not give an http(s) URL ({exc})")
    return spec


def _parse_output(value: Any, recipe_name: str, problems: list[str]) -> OutputSpec:
    section = _section(value, _OUTPUT_KEYS, "output", problems)
    output_format = section.get("format")
    path = section.get("path")
    if path is not None and (not isinstance(path, str) or not path):
        problems.append("output.path must be a file path string")
        path = None
    elif path is not None and _has_control_characters(path):
        problems.append("output.path must not contain control characters")
        path = None
    if output_format is None:  # infer from the file extension, default to CSV
        suffix = Path(path).suffix.lower().lstrip(".") if path else ""
        output_format = suffix if suffix in OUTPUT_FORMATS else "csv"
    if output_format not in OUTPUT_FORMATS:
        problems.append(f"output.format must be one of {', '.join(OUTPUT_FORMATS)}")
        output_format = "csv"
    default_path = path is None
    if path is None:
        # The name becomes a file name here. With a separator in it, such as
        # "../../x", the file would land outside "out" without the recipe
        # having an output.path that a reader could notice.
        if "/" in recipe_name or "\\" in recipe_name:
            problems.append("'name' must not contain '/' or '\\' unless output.path is set, "
                            "because the output file is named after it")
            recipe_name = "items"
        path = f"out/{recipe_name}.{output_format}"
    return OutputSpec(format=output_format, path=path,
                      include_source=_boolean(section, "include_source", False, "output", problems),
                      escape_formulas=_boolean(section, "escape_formulas", False, "output", problems),
                      default_path=default_path)
