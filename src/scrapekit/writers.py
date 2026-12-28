"""Write extracted items as CSV or JSON Lines."""

from __future__ import annotations

import csv
import json
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

LIST_SEPARATOR = " | "
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _csv_cell(value: Any, escape_formulas: bool = False) -> Any:
    """Flatten a value for CSV: lists are joined, ``None`` becomes an empty cell."""
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        value = LIST_SEPARATOR.join(str(part) for part in value)
    if escape_formulas and isinstance(value, str) and value.startswith(FORMULA_PREFIXES):
        return f"'{value}"
    return value


def write_csv(items: Iterable[dict[str, Any]], fieldnames: Sequence[str], path: Path, *,
              escape_formulas: bool = False) -> int:
    """Write items to ``path`` as UTF-8 CSV with a header row. Returns the row count.

    ``escape_formulas`` puts an apostrophe in front of text that a spreadsheet
    would otherwise evaluate as a formula. Numbers are never changed.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(fieldnames), extrasaction="ignore")
        writer.writeheader()
        for item in items:
            writer.writerow({name: _csv_cell(item.get(name), escape_formulas) for name in fieldnames})
            count += 1
    return count


def write_jsonl(items: Iterable[dict[str, Any]], fieldnames: Sequence[str], path: Path) -> int:
    """Write items to ``path`` as JSON Lines (one object per line). Returns the row count."""
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for item in items:
            handle.write(json.dumps({name: item.get(name) for name in fieldnames}, ensure_ascii=False) + "\n")
            count += 1
    return count


def write_items(items: Iterable[dict[str, Any]], fieldnames: Sequence[str], path: str | Path,
                output_format: str, *, escape_formulas: bool = False) -> int:
    """Dispatch to the writer for ``output_format`` (``csv`` or ``jsonl``)."""
    target = Path(path)
    if output_format == "csv":
        return write_csv(items, fieldnames, target, escape_formulas=escape_formulas)
    if output_format == "jsonl":
        return write_jsonl(items, fieldnames, target)
    raise ValueError(f"unsupported output format: {output_format}")
