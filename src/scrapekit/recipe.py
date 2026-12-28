"""Recipes: the YAML files that describe what to scrape and how.

A recipe is validated strictly. Unknown keys, selectors that do not compile,
bad regular expressions and non-HTTP URLs are all reported by
``scrapekit check`` before a single request is made.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import soupsieve
import yaml

from scrapekit.errors import RecipeError

FIELD_TYPES = ("str", "int", "float")
OUTPUT_FORMATS = ("csv", "jsonl")
DEFAULT_USER_AGENT = "scrapekit/0.1"

_VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_FIELD_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_RECIPE_KEYS = {"name", "description", "vars", "start_urls", "user_agent", "allowed_hosts", "request", "cache",
                "items", "pagination", "output"}
_REQUEST_KEYS = {"rate_limit", "concurrency", "timeout", "retries", "backoff"}
_CACHE_KEYS = {"enabled", "dir", "ttl"}
_ITEMS_KEYS = {"selector", "fields"}
_FIELD_KEYS = {"selector", "attr", "many", "regex", "type", "default", "required", "absolute"}
_PAGINATION_KEYS = {"next", "max_pages"}
_OUTPUT_KEYS = {"format", "path", "include_source"}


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


@dataclass(frozen=True)
class CacheSpec:
    """On-disk response cache settings. ``ttl`` is in seconds; ``None`` never expires."""

    enabled: bool = True
    dir: str = ".scrapekit-cache"
    ttl: float | None = 86400.0


@dataclass(frozen=True)
class PaginationSpec:
    """``next`` is a CSS selector for the link to the following page."""

    next: str | None = None
    max_pages: int = 10


@dataclass(frozen=True)
class OutputSpec:
    """Where and how items are written."""

    format: str = "csv"
    path: str = "out/items.csv"
    include_source: bool = False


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

    @property
    def field_names(self) -> list[str]:
        """Column names in recipe order."""
        return [spec.name for spec in self.fields]


def load_recipe(path: str | Path, variables: dict[str, str] | None = None) -> Recipe:
    """Read and validate a recipe file. ``variables`` override the recipe's ``vars``."""
    file_path = Path(path)
    try:
        text = file_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RecipeError(f"cannot read recipe file: {exc.strerror or exc}", str(file_path)) from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise RecipeError(f"invalid YAML: {exc}", str(file_path)) from exc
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

    start_urls = _parse_start_urls(data.get("start_urls"), problems)
    user_agent = data.get("user_agent", DEFAULT_USER_AGENT)
    if not isinstance(user_agent, str) or not user_agent.strip():
        problems.append("'user_agent' must be a non-empty string")
        user_agent = DEFAULT_USER_AGENT

    hosts_raw = data.get("allowed_hosts") or []
    if not isinstance(hosts_raw, list) or not all(isinstance(host, str) for host in hosts_raw):
        problems.append("'allowed_hosts' must be a list of host names (host or host:port)")
        hosts_raw = []
    allowed_hosts = frozenset(host.lower() for host in hosts_raw) | frozenset(
        urlsplit(url).netloc.lower() for url in start_urls
    )

    request = _parse_request(data.get("request"), problems)
    cache = _parse_cache(data.get("cache"), problems)
    item_selector, fields = _parse_items(data.get("items"), problems)
    pagination = _parse_pagination(data.get("pagination"), problems)
    output = _parse_output(data.get("output"), name, problems)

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
            minimum: float, exclusive: bool = False, integer: bool = False) -> Any:
    value = section.get(key, default)
    valid = not isinstance(value, bool) and isinstance(value, int if integer else (int, float))
    if valid:
        valid = value > minimum if exclusive else value >= minimum
    if not valid:
        kind = "an integer" if integer else "a number"
        bound = f"> {minimum:g}" if exclusive else f">= {minimum:g}"
        problems.append(f"{label}.{key} must be {kind} {bound}")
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


def _parse_start_urls(value: Any, problems: list[str]) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not value:
        problems.append("'start_urls' must be a non-empty list of URLs")
        return []
    urls: list[str] = []
    for url in value:
        try:
            parts = urlsplit(url) if isinstance(url, str) else None
        except ValueError:
            parts = None
        if parts is None or parts.scheme not in ("http", "https") or not parts.netloc:
            problems.append(f"start_urls: {url!r} is not an absolute http(s) URL")
        elif url not in urls:
            urls.append(url)
    return urls


def _parse_request(value: Any, problems: list[str]) -> RequestSpec:
    section = _section(value, _REQUEST_KEYS, "request", problems)
    defaults = RequestSpec()
    return RequestSpec(
        rate_limit=float(_number(section, "rate_limit", defaults.rate_limit, "request", problems,
                                 minimum=0, exclusive=True)),
        concurrency=_number(section, "concurrency", defaults.concurrency, "request", problems,
                            minimum=1, integer=True),
        timeout=float(_number(section, "timeout", defaults.timeout, "request", problems, minimum=0, exclusive=True)),
        retries=_number(section, "retries", defaults.retries, "request", problems, minimum=0, integer=True),
        backoff=float(_number(section, "backoff", defaults.backoff, "request", problems, minimum=0)),
    )


def _parse_cache(value: Any, problems: list[str]) -> CacheSpec:
    section = _section(value, _CACHE_KEYS, "cache", problems)
    defaults = CacheSpec()
    directory = section.get("dir", defaults.dir)
    if not isinstance(directory, str) or not directory:
        problems.append("cache.dir must be a path string")
        directory = defaults.dir
    ttl: float | None = defaults.ttl
    if "ttl" in section:
        ttl = None if section["ttl"] is None else float(
            _number(section, "ttl", defaults.ttl, "cache", problems, minimum=0)
        )
    return CacheSpec(enabled=_boolean(section, "enabled", defaults.enabled, "cache", problems), dir=directory, ttl=ttl)


def _parse_items(value: Any, problems: list[str]) -> tuple[str, list[FieldSpec]]:
    if not isinstance(value, dict):
        problems.append("'items' must be a mapping with 'selector' and 'fields'")
        return "", []
    _unknown_keys(value, _ITEMS_KEYS, "items", problems)
    selector = value.get("selector")
    error = check_selector(selector)
    if error:
        problems.append(f"items.selector {error}")
        selector = ""

    raw_fields = value.get("fields")
    fields: list[FieldSpec] = []
    if not isinstance(raw_fields, dict) or not raw_fields:
        problems.append("items.fields must be a non-empty mapping of field name -> selector or options")
        return selector, fields
    for name, spec in raw_fields.items():
        parsed = _parse_field(name, spec, problems)
        if parsed is not None:
            fields.append(parsed)
    return selector, fields


def _parse_field(name: Any, spec: Any, problems: list[str]) -> FieldSpec | None:
    label = f"items.fields.{name}"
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
    many = _boolean(spec, "many", False, label, problems)
    required = _boolean(spec, "required", False, label, problems)
    absolute = _boolean(spec, "absolute", False, label, problems)
    if len(problems) > before:
        return None
    return FieldSpec(name=name, selector=selector, attr=attr, many=many, regex=regex, type=field_type,
                     default=spec.get("default"), required=required, absolute=absolute)


def _parse_pagination(value: Any, problems: list[str]) -> PaginationSpec:
    section = _section(value, _PAGINATION_KEYS, "pagination", problems)
    defaults = PaginationSpec()
    next_selector = section.get("next")
    if next_selector is not None:
        error = check_selector(next_selector)
        if error:
            problems.append(f"pagination.next {error}")
            next_selector = None
    max_pages = _number(section, "max_pages", defaults.max_pages, "pagination", problems, minimum=1, integer=True)
    return PaginationSpec(next=next_selector, max_pages=max_pages)


def _parse_output(value: Any, recipe_name: str, problems: list[str]) -> OutputSpec:
    section = _section(value, _OUTPUT_KEYS, "output", problems)
    output_format = section.get("format")
    path = section.get("path")
    if path is not None and (not isinstance(path, str) or not path):
        problems.append("output.path must be a file path string")
        path = None
    if output_format is None:  # infer from the file extension, default to CSV
        suffix = Path(path).suffix.lower().lstrip(".") if path else ""
        output_format = suffix if suffix in OUTPUT_FORMATS else "csv"
    if output_format not in OUTPUT_FORMATS:
        problems.append(f"output.format must be one of {', '.join(OUTPUT_FORMATS)}")
        output_format = "csv"
    if path is None:
        path = f"out/{recipe_name}.{output_format}"
    return OutputSpec(format=output_format, path=path,
                      include_source=_boolean(section, "include_source", False, "output", problems))
