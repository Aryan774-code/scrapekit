"""Tests for HTML extraction."""

from __future__ import annotations

from typing import Any

from scrapekit.extract import clean_text, extract_items, find_next_url, parse_html
from scrapekit.recipe import Recipe, parse_recipe

PAGE_URL = "http://127.0.0.1:8000/shop/list.html"

HTML = """
<html><body>
  <ul id="results">
    <li class="product" data-id="p1">
      <a class="name" href="item/1.html">  Blue
          Kettle </a>
      <span class="price">EUR 24.90</span>
      <span class="stock">12 left</span>
      <span class="tag">kitchen</span><span class="tag"> metal </span>
      <img src="/img/kettle.png" alt="kettle">
    </li>
    <li class="product" data-id="p2">
      <a class="name" href="https://cdn.example.test/item/2.html">Reading Lamp</a>
      <span class="price">price unknown</span>
      <span class="stock">sold out</span>
    </li>
    <li class="product">
      <span class="price">EUR 3.00</span>
    </li>
  </ul>
  <a class="next" href="list-2.html#top">next</a>
  <a class="script" href="javascript:void(0)">more</a>
  <a class="empty">nothing</a>
</body></html>
"""


def recipe(fields: dict[str, Any], **output: Any) -> Recipe:
    return parse_recipe({
        "start_urls": [PAGE_URL],
        "items": {"selector": "li.product", "fields": fields},
        "output": output or None,
    })


def extract(fields: dict[str, Any], **output: Any) -> tuple[list[dict[str, Any]], int]:
    return extract_items(parse_html(HTML), recipe(fields, **output), PAGE_URL)


def test_clean_text_collapses_whitespace() -> None:
    assert clean_text("  Blue\n      Kettle \t") == "Blue Kettle"


def test_text_attributes_and_the_item_element_itself() -> None:
    items, dropped = extract({
        "id": {"attr": "data-id"},
        "name": "a.name",
        "link": {"selector": "a.name", "attr": "href"},
        "whole": {"selector": ".tag"},
    })
    assert dropped == 0
    assert items[0] == {"id": "p1", "name": "Blue Kettle", "link": "item/1.html", "whole": "kitchen"}
    assert items[1] == {"id": "p2", "name": "Reading Lamp", "link": "https://cdn.example.test/item/2.html",
                        "whole": None}
    assert items[2] == {"id": None, "name": None, "link": None, "whole": None}


def test_absolute_urls_are_resolved_against_the_page() -> None:
    items, _ = extract({
        "link": {"selector": "a.name", "attr": "href", "absolute": True},
        "image": {"selector": "img", "attr": "src", "absolute": True},
    })
    assert items[0] == {"link": "http://127.0.0.1:8000/shop/item/1.html", "image": "http://127.0.0.1:8000/img/kettle.png"}
    assert items[1]["link"] == "https://cdn.example.test/item/2.html"


def test_regex_and_type_conversion_with_defaults() -> None:
    items, _ = extract({
        "price": {"selector": ".price", "regex": r"(\d+\.\d+)", "type": "float"},
        "currency": {"selector": ".price", "regex": r"^[A-Z]{3}"},
        "stock": {"selector": ".stock", "regex": r"\d+", "type": "int", "default": 0},
        "raw_stock": {"selector": ".stock", "type": "int", "default": -1},
    })
    assert items[0] == {"price": 24.9, "currency": "EUR", "stock": 12, "raw_stock": -1}
    assert items[1] == {"price": None, "currency": None, "stock": 0, "raw_stock": -1}


def test_many_returns_lists() -> None:
    items, _ = extract({
        "tags": {"selector": ".tag", "many": True},
        "numbers": {"selector": "span", "many": True, "regex": r"\d+", "type": "int"},
        "fallback": {"selector": ".missing", "many": True, "default": ["none"]},
    })
    assert items[0] == {"tags": ["kitchen", "metal"], "numbers": [24, 12], "fallback": ["none"]}
    assert items[1]["tags"] == []


def test_required_fields_drop_incomplete_items() -> None:
    items, dropped = extract({
        "name": {"selector": "a.name", "required": True},
        "price": {"selector": ".price", "regex": r"(\d+\.\d+)", "type": "float", "required": True},
    })
    assert items == [{"name": "Blue Kettle", "price": 24.9}]
    assert dropped == 2


def test_include_source_adds_the_page_url() -> None:
    items, _ = extract({"name": "a.name"}, include_source=True)
    assert items[0] == {"name": "Blue Kettle", "source_url": PAGE_URL}


def test_find_next_url() -> None:
    soup = parse_html(HTML)
    assert find_next_url(soup, "a.next", PAGE_URL) == "http://127.0.0.1:8000/shop/list-2.html"  # fragment removed
    assert find_next_url(soup, "a.script", PAGE_URL) is None  # not http(s)
    assert find_next_url(soup, "a.empty", PAGE_URL) is None  # no href
    assert find_next_url(soup, "a.missing", PAGE_URL) is None
    assert find_next_url(soup, None, PAGE_URL) is None
