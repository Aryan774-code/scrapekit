"""Turn HTML into items using the selectors of a recipe.

Parsing uses BeautifulSoup with the standard library's ``html.parser``, so no
compiled extension is needed. Selectors are CSS, evaluated by soupsieve.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urldefrag, urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from scrapekit.recipe import FieldSpec, Recipe


def parse_html(text: str) -> BeautifulSoup:
    """Parse an HTML document."""
    return BeautifulSoup(text, "html.parser")


def clean_text(text: str) -> str:
    """Collapse runs of whitespace (including newlines) into single spaces."""
    return " ".join(text.split())


def _raw_value(element: Tag, spec: FieldSpec, page_url: str) -> str | None:
    """Read the text or attribute of ``element`` as a string, if present."""
    if spec.attr is None:
        value = clean_text(element.get_text(" "))
    else:
        attribute = element.get(spec.attr)
        if attribute is None:
            return None
        value = " ".join(attribute) if isinstance(attribute, list) else str(attribute).strip()
        if spec.absolute and value:
            value = urljoin(page_url, value)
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
            return float(value.strip())
    except ValueError:
        return None
    return value


def extract_field(item: Tag, spec: FieldSpec, page_url: str) -> Any:
    """Extract one field from an item element; falls back to the field's default."""
    if spec.selector is None:
        elements = [item]
    elif spec.many:
        elements = item.select(spec.selector)
    else:
        first = item.select_one(spec.selector)
        elements = [first] if first is not None else []

    values = [convert(_raw_value(element, spec, page_url), spec) for element in elements]
    values = [value for value in values if value is not None]
    if spec.many:
        return values if values else (spec.default if spec.default is not None else [])
    return values[0] if values else spec.default


def extract_items(soup: BeautifulSoup, recipe: Recipe, page_url: str) -> tuple[list[dict[str, Any]], int]:
    """Return ``(items, dropped)`` for one page.

    An item is dropped when a field marked ``required`` has no value.
    """
    items: list[dict[str, Any]] = []
    dropped = 0
    for element in soup.select(recipe.item_selector):
        item: dict[str, Any] = {}
        complete = True
        for spec in recipe.fields:
            value = extract_field(element, spec, page_url)
            if spec.required and (value is None or value == [] or value == ""):
                complete = False
                break
            item[spec.name] = value
        if not complete:
            dropped += 1
            continue
        if recipe.output.include_source:
            item["source_url"] = page_url
        items.append(item)
    return items, dropped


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
    target = urldefrag(urljoin(page_url, href.strip())).url
    if urlsplit(target).scheme not in ("http", "https"):
        return None
    return target
