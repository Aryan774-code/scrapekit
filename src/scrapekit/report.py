"""The JSON run report written by ``scrapekit run --report``."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from typing import Any

from scrapekit.recipe import Recipe
from scrapekit.results import CrawlResult
from scrapekit.writers import write_atomically


def build_report(recipe: Recipe, result: CrawlResult) -> dict[str, Any]:
    """Describe a finished crawl as JSON-compatible data."""
    pages = [record for record in result.urls if record.kind != "robots"]
    outcomes = Counter(record.outcome for record in pages)
    stats = result.stats
    return {
        "recipe": recipe.name,
        "status": "interrupted" if result.interrupted else "complete",
        "started_at": result.started_at.isoformat(timespec="seconds") if result.started_at else None,
        "duration_seconds": round(result.duration, 3),
        "output": {
            "path": str(result.output_path) if result.output_path else None,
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
    }


def write_report(recipe: Recipe, result: CrawlResult, path: Path) -> None:
    """Write the run report to ``path`` (atomically: an existing report is replaced in one step)."""
    text = json.dumps(build_report(recipe, result), indent=2, ensure_ascii=False)
    write_atomically(path, [(text + "\n").encode("utf-8")])
