"""The JSON run report written by ``scrapekit run --report``."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from typing import Any

from scrapekit._version import __version__
from scrapekit.recipe import Recipe
from scrapekit.results import CrawlResult
from scrapekit.writers import write_atomically


#: Version of the report's shape. It changes when a key is removed or changes its meaning, not when one is added.
REPORT_SCHEMA_VERSION = 1


def exit_code_of(result: CrawlResult) -> int:
    """The exit code ``scrapekit run`` ends with for ``result``: 0, 1 (a page failed or none was fetched) or 130."""
    if result.interrupted:
        return 130
    return 0 if result.ok else 1


def build_report(recipe: Recipe, result: CrawlResult) -> dict[str, Any]:
    """Describe a finished crawl as JSON-compatible data.

    This is the object ``scrapekit run --report PATH`` writes and ``scrapekit
    run --json`` prints; ``docs/integration.md`` describes every key.
    """
    pages = [record for record in result.urls if record.kind != "robots"]
    outcomes = Counter(record.outcome for record in pages)
    stats = result.stats
    output_path = str(result.output_path) if result.output_path else None
    if output_path is None and result.items_on_stdout and (result.fetched or result.item_count):
        output_path = "-"
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "scrapekit_version": __version__,
        "recipe": recipe.name,
        "status": "interrupted" if result.interrupted else "complete",
        "exit_code": exit_code_of(result),
        "started_at": result.started_at.isoformat(timespec="seconds") if result.started_at else None,
        "duration_seconds": round(result.duration, 3),
        "output": {
            "path": output_path,
            "format": recipe.output.format,
            "partial_path": str(result.partial_path) if result.partial_path else None,
        },
        "totals": {
            "items": result.item_count,
            "items_resumed": result.resumed_items,
            "items_dropped": result.dropped,
            "items_without_detail": len(result.detail_problems),
            "urls": len(pages),
            **{name: outcomes[name] for name in ("ok", "redirect", "blocked", "error", "skipped", "end")},
            "page_requests": stats.requests,
            "robots_requests": stats.robots_requests,
            "retries": stats.retries,
            "cache_hits": stats.cache_hits,
            "revalidated": stats.revalidated,
            "max_total_pages": result.page_limit,
            "urls_not_fetched": result.pages_left_out,
        },
        "urls": [{**asdict(record), "seconds": round(record.seconds, 4)} for record in result.urls],
        "detail_problems": [asdict(problem) for problem in result.detail_problems],
        "retry": result.retry,
    }


def write_report(recipe: Recipe, result: CrawlResult, path: Path) -> None:
    """Write the run report to ``path`` (atomically: an existing report is replaced in one step)."""
    text = json.dumps(build_report(recipe, result), indent=2, ensure_ascii=False)
    write_atomically(path, [(text + "\n").encode("utf-8")])
