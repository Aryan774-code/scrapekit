"""One call for programs that would rather import scrapekit than run its command.

:func:`scrape` is ``scrapekit run RECIPE --json`` as a function: it runs a
recipe, writes the output file, and returns the run report as a ``dict`` of
the shape ``docs/integration.md`` documents.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from scrapekit.engine import run_recipe
from scrapekit.recipe import OUTPUT_FORMATS, Recipe, load_recipe
from scrapekit.report import build_report
from scrapekit.retry import load_retry_plan, retry_output_path


def scrape(
    recipe: str | Path | Recipe,
    variables: dict[str, str] | None = None,
    *,
    output: str | Path | None = None,
    report_path: str | Path | None = None,
    use_cache: bool = True,
    retry_failed: str | Path | None = None,
) -> dict[str, Any]:
    """Run a recipe and return its run report.

    ``recipe`` is a recipe file (``variables`` fills its ``${name}``
    placeholders) or a :class:`Recipe`. ``output`` overrides ``output.path``;
    a ``.csv`` or ``.jsonl`` extension also sets the format. ``report_path``
    additionally writes the report to a file. ``retry_failed`` is the report
    file of an earlier run: only the pages that failed there are fetched.
    Without ``output`` their items go to a new file beside ``output.path``:
    ``items.retry.csv``, or ``items.retry2.csv`` and so on when that exists.

    The items are in the file ``report["output"]["path"]`` (``None`` when no
    page could be fetched). ``report["exit_code"]`` is what the command would
    have ended with: 0, or 1 when a page failed or none was fetched. Invalid
    input raises :class:`scrapekit.ScrapekitError`.
    """
    loaded = recipe if isinstance(recipe, Recipe) else load_recipe(recipe, variables)
    if output is not None:
        suffix = Path(output).suffix.lower().lstrip(".")
        loaded = replace(loaded, output=replace(loaded.output, path=str(output),
                                                format=suffix if suffix in OUTPUT_FORMATS else loaded.output.format))
    retry = load_retry_plan(retry_failed, loaded) if retry_failed is not None else None
    if retry is not None and output is None:
        output = retry_output_path(loaded.output.path)
    result = run_recipe(loaded, use_cache=use_cache, report_path=report_path, keep_items=False, retry=retry,
                        output=output)
    return build_report(loaded, result)
