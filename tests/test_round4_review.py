"""Problems found reviewing 0.3.0 for 0.4.0. Each test failed before its fix."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from conftest import Site
from scrapekit.engine import run_recipe
from scrapekit.errors import ScrapekitError
from scrapekit.recipe import Recipe
from scrapekit.writers import journal_path_for, part_path_for

MakeRecipe = Callable[..., Recipe]


@pytest.mark.parametrize("working_file", [part_path_for, journal_path_for])
def test_the_report_may_not_be_written_over_the_part_file_or_the_journal(
        site: Site, make_recipe: MakeRecipe, tmp_path: Path, working_file: Callable[[Path], Path]) -> None:
    """``--report out/items.jsonl.part`` replaced the items of an interrupted run with the report.

    The run was interrupted after its first page, the report was then written
    over the part file, and ``--resume`` built the output on top of it.
    """
    output = tmp_path / "out" / "items.jsonl"
    recipe = make_recipe([site.url("/index.html")], output={"path": str(output), "format": "jsonl"})
    report_path = working_file(output)

    def interrupt(line: str) -> None:
        if "page-2.html" in line:
            raise KeyboardInterrupt

    with pytest.raises(ScrapekitError, match="cannot be the report"):
        run_recipe(recipe, report_path=report_path, report=interrupt)
    assert site.paths() == []  # refused before the first request

    # What used to happen, shown with a report beside the output: the part file keeps the items of page 1.
    with pytest.raises(KeyboardInterrupt):
        run_recipe(recipe, report_path=tmp_path / "out" / "run.json", report=interrupt)
    lines = part_path_for(output).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 4 and all("sku" in json.loads(line) for line in lines)
