"""Tests for the CSV and JSON Lines writers."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from scrapekit.writers import write_csv, write_items, write_jsonl

ITEMS = [
    {"title": "Caf\u00e9 \u201cNoir\u201d, a novel", "price": 12.5, "tags": ["fiction", "noir"], "extra": "ignored"},
    {"title": "Line\nbreak", "price": None, "tags": []},
]
FIELDS = ["title", "price", "tags"]


def test_csv_has_a_header_and_flattens_lists(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "dir" / "items.csv"
    assert write_csv(ITEMS, FIELDS, path) == 2

    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.reader(handle))
    assert rows == [
        ["title", "price", "tags"],
        ["Caf\u00e9 \u201cNoir\u201d, a novel", "12.5", "fiction | noir"],
        ["Line\nbreak", "", ""],
    ]


def test_csv_with_no_items_still_has_a_header(tmp_path: Path) -> None:
    path = tmp_path / "empty.csv"
    assert write_csv([], FIELDS, path) == 0
    assert path.read_text(encoding="utf-8").strip() == "title,price,tags"


def test_jsonl_keeps_types_and_unicode(tmp_path: Path) -> None:
    path = tmp_path / "items.jsonl"
    assert write_jsonl(ITEMS, FIELDS, path) == 2

    text = path.read_text(encoding="utf-8")
    assert "Caf\u00e9" in text  # written as UTF-8, not as \\u escapes
    records = [json.loads(line) for line in text.splitlines()]
    assert records == [
        {"title": "Caf\u00e9 \u201cNoir\u201d, a novel", "price": 12.5, "tags": ["fiction", "noir"]},
        {"title": "Line\nbreak", "price": None, "tags": []},
    ]
    assert list(records[0]) == FIELDS  # recipe field order is preserved


def test_write_items_dispatches_on_format(tmp_path: Path) -> None:
    assert write_items(ITEMS, FIELDS, tmp_path / "a.csv", "csv") == 2
    assert write_items(ITEMS, FIELDS, tmp_path / "a.jsonl", "jsonl") == 2
    with pytest.raises(ValueError, match="unsupported output format"):
        write_items(ITEMS, FIELDS, tmp_path / "a.xml", "xml")
