"""Turn HTML into items using the selectors of a recipe.

Parsing uses BeautifulSoup with the standard library's ``html.parser``, so no
compiled extension is needed. Selectors are CSS, evaluated by soupsieve.
"""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

from scrapekit.recipe import FieldSpec, Recipe
from scrapekit.urls import resolve_link

logger = logging.getLogger(__name__)


@dataclass
class Row:
    """An item extracted from a listing page, and the raw link to its detail page if it has one."""

    item: dict[str, Any]
    link: str | None = None


def parse_html(text: str) -> BeautifulSoup:
    """Parse an HTML document."""
    return BeautifulSoup(text, "html.parser")


def clean_text(text: str) -> str:
    """Collapse runs of whitespace (including newlines) into single spaces."""
    return " ".join(text.split())


def base_url_of(soup: BeautifulSoup, page_url: str) -> str:
    """Return the URL that relative links on a page resolve against (it may have a ``<base href>``)."""
    base = soup.select_one("base[href]")
    if base is not None:
        try:
            return resolve_link(page_url, str(base["href"]))
        except ValueError:
            pass  # browsers ignore an unusable <base> as well
    return page_url


def _raw_value(element: Tag, spec: FieldSpec, base_url: str) -> str | None:
    """Read the text or attribute of ``element`` as a string, if present."""
    if spec.attr is None:
        value = clean_text(element.get_text(" "))
    else:
        attribute = element.get(spec.attr)
        if attribute is None:
            return None
        value = " ".join(attribute) if isinstance(attribute, list) else str(attribute).strip()
        if spec.absolute and value:
            try:
                value = urljoin(base_url, value)
            except ValueError:  # e.g. "http://[broken": there is no absolute form of it
                return None
    return value or None


def convert(value: str | None, spec: FieldSpec) -> Any:
    """Apply the field's ``regex`` and ``type``. Returns ``None`` when the value is unusable."""
    if value is None:
        return None
    if spec.regex is not None:
        match = re.search(spec.regex, value)
        if match is None:
            return None
        value = match.group(1) if match.groups() else match.group(0)
        if value is None:
            return None
    try:
        if spec.type == "int":
            return int(value.strip())
        if spec.type == "float":
            number = float(value.strip())
            return number if math.isfinite(number) else None  # "nan" and "inf" are words here, and not valid JSON
    except ValueError:
        return None
    return value


def extract_field(item: Tag, spec: FieldSpec, base_url: str) -> Any:
    """Extract one field from an item element; falls back to the field's default."""
    if spec.selector is None:
        elements = [item]
    elif spec.many:
        elements = item.select(spec.selector)
    else:
        first = item.select_one(spec.selector)
        elements = [first] if first is not None else []

    values = [convert(_raw_value(element, spec, base_url), spec) for element in elements]
    values = [value for value in values if value is not None]
    if spec.many:
        return values if values else (spec.default if spec.default is not None else [])
    return values[0] if values else spec.default


def extract_fields(element: Tag, specs: Sequence[FieldSpec], base_url: str) -> dict[str, Any] | None:
    """Extract several fields; ``None`` when a field marked ``required`` has no value."""
    values: dict[str, Any] = {}
    for spec in specs:
        value = extract_field(element, spec, base_url)
        if spec.required and (value is None or value == [] or value == ""):
            return None
        values[spec.name] = value
    return values


def extract_rows(soup: BeautifulSoup, recipe: Recipe, page_url: str) -> tuple[list[Row], int]:
    """Return ``(rows, dropped)`` for one listing page.

    An item is dropped when a field marked ``required`` has no value.
    """
    base_url = base_url_of(soup, page_url)
    rows: list[Row] = []
    dropped = 0
    for element in soup.select(recipe.item_selector):
        item = extract_fields(element, recipe.fields, base_url)
        if item is None:
            dropped += 1
            continue
        if recipe.output.include_source:
            item["source_url"] = page_url
        row = Row(item)
        if recipe.detail is not None:
            target = element if recipe.detail.link is None else element.select_one(recipe.detail.link)
            href = target.get(recipe.detail.attr) if target is not None else None
            if href:
                try:
                    row.link = urljoin(base_url, str(href).strip())
                except ValueError:
                    row.link = str(href)  # reported as unusable when it is followed
        rows.append(row)
    return rows, dropped


def extract_items(soup: BeautifulSoup, recipe: Recipe, page_url: str) -> tuple[list[dict[str, Any]], int]:
    """Like :func:`extract_rows`, but return plain items without their detail links."""
    rows, dropped = extract_rows(soup, recipe, page_url)
    return [row.item for row in rows], dropped


def find_next_url(soup: BeautifulSoup, selector: str | None, page_url: str) -> str | None:
    """Return the absolute URL of the next page, or ``None`` when there is none."""
    if not selector:
        return None
    element = soup.select_one(selector)
    if element is None:
        return None
    href = element.get("href")
    if not href or isinstance(href, list):
        return None
    try:
        return resolve_link(base_url_of(soup, page_url), href)
    except ValueError as exc:
        logger.warning("ignoring the next-page link on %s: %s", page_url, exc)
        return None
