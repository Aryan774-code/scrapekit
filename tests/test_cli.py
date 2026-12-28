"""Tests for the command-line interface, using the bundled example recipes."""

from __future__ import annotations

import csv
import json
import subprocess
import sys
import urllib.request
from importlib.metadata import version
from pathlib import Path

import pytest

from conftest import EXAMPLES, SITE_DIR, Site
from scrapekit import __version__
from scrapekit.cli import main, parse_vars
from scrapekit.devserver import serve_directory
from scrapekit.errors import ScrapekitError

BOOKS = EXAMPLES / "books.yml"
CATALOGUE = EXAMPLES / "catalogue_jsonl.yml"


def run_cli(*argv: str | Path) -> int:
    return main([str(argument) for argument in argv])


@pytest.fixture
def workdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Run in a temporary directory so the recipes' relative cache/output paths land there."""
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_the_package_runs_as_a_module_and_knows_one_version() -> None:
    done = subprocess.run([sys.executable, "-m", "scrapekit", "--version"], capture_output=True, text=True, timeout=60)
    assert (done.returncode, done.stdout.strip()) == (0, f"scrapekit {__version__}")
    assert version("scrapekit") == __version__  # pyproject.toml reads the same attribute


def test_parse_vars() -> None:
    assert parse_vars(["base_url=http://127.0.0.1:1/x?a=b", "empty="]) == {
        "base_url": "http://127.0.0.1:1/x?a=b",
        "empty": "",
    }
    assert parse_vars(None) == {}
    with pytest.raises(ScrapekitError, match="expected NAME=VALUE"):
        parse_vars(["novalue"])


def test_check_prints_a_summary_without_any_request(site: Site, capsys: pytest.CaptureFixture[str]) -> None:
    assert run_cli("check", BOOKS, "--var", f"base_url={site.base_url}") == 0
    out = capsys.readouterr().out
    assert f"OK: books ({BOOKS})" in out
    assert f"{site.base_url}/index.html" in out
    assert "2 request(s)/s per host" in out
    assert "price     .price  (float, required, regex)" in out
    assert "pagination:  follow 'a.next', at most 10 page(s) per start URL" in out
    assert site.hits == []


def test_check_reports_problems_with_exit_code_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bad = tmp_path / "bad.yml"
    bad.write_text(
        "start_urls: [example.com/books]\n"
        "items:\n  selector: 'div['\n  fields:\n    price: {selector: .price, type: money}\n",
        encoding="utf-8",
    )
    assert run_cli("check", bad) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "3 problems found" in captured.err
    assert "start_urls: 'example.com/books' is not an absolute http(s) URL" in captured.err

    assert run_cli("check", BOOKS, "--var", "oops") == 2
    assert "expected NAME=VALUE" in capsys.readouterr().err


def test_check_probe_fetches_one_page(site: Site, workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run_cli("check", BOOKS, "--probe", "--var", f"base_url={site.base_url}") == 0
    out = capsys.readouterr().out
    assert f"probe:       {site.base_url}/index.html [HTTP 200]: 4 item(s) matched, 0 dropped" in out
    assert '"title": "The Quiet Orchard"' in out
    assert f"next page:  {site.base_url}/page-2.html" in out
    assert site.paths(include_robots=True) == ["/robots.txt", "/index.html"]


def test_run_books_recipe_writes_csv(site: Site, workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run_cli("run", BOOKS, "--var", f"base_url={site.base_url}") == 0
    out = capsys.readouterr().out
    assert f"  fetched  {site.base_url}/page-3.html  [200, 3 item(s)]" in out
    assert "Done: 11 item(s) from 3 page(s)" in out
    assert "requests: 3 page + 1 robots.txt, cache hits: 0, retries: 0" in out
    assert "items dropped (missing required field): 1" in out

    with (workdir / "out" / "books.csv").open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 11
    assert rows[0] == {
        "sku": "PL-001",
        "title": "The Quiet Orchard",
        "author": "Mira Halden",
        "price": "12.5",
        "in_stock": "7",
        "rating": "4",
        "tags": "fiction | rural",
        "url": f"{site.base_url}/books/pl-001.html",
    }
    assert rows[2]["in_stock"] == "0"  # "Out of stock" has no number: the default applies
    assert "Unpriced Proof Copy" not in {row["title"] for row in rows}
    assert (workdir / ".scrapekit-cache").is_dir()

    # A second run is answered from the cache; --quiet suppresses the per-page lines.
    assert run_cli("run", BOOKS, "--var", f"base_url={site.base_url}", "--quiet") == 0
    out = capsys.readouterr().out
    assert "fetched" not in out
    assert "requests: 0 page + 1 robots.txt, cache hits: 3" in out
    assert site.paths() == ["/index.html", "/page-2.html", "/page-3.html"]


def test_run_catalogue_recipe_writes_jsonl_and_respects_robots(site: Site, workdir: Path,
                                                             capsys: pytest.CaptureFixture[str]) -> None:
    assert run_cli("run", CATALOGUE, "--var", f"base_url={site.base_url}") == 0
    out = capsys.readouterr().out
    assert f"  blocked  {site.base_url}/private/staff-picks.html  [robots.txt]" in out
    assert "blocked by robots.txt: 1, errors: 0" in out

    lines = (workdir / "out" / "catalogue.jsonl").read_text(encoding="utf-8").splitlines()
    records = [json.loads(line) for line in lines]
    assert len(records) == 8  # max_pages: 2
    assert records[0] == {
        "title": "The Quiet Orchard",
        "tags": ["fiction", "rural"],
        "available": "In stock (7)",
        "source_url": f"{site.base_url}/index.html",
    }
    assert records[2]["available"] == "Out of stock"
    assert not any("Staff Pick" in record["title"] for record in records)
    assert site.count("/private/staff-picks.html") == 0


def test_run_overrides(site: Site, workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    target = workdir / "custom" / "books.jsonl"
    code = run_cli("run", BOOKS, "--var", f"base_url={site.base_url}", "-o", target, "--max-pages", "1", "--no-cache")
    assert code == 0
    assert f"Wrote {target} (jsonl)" in capsys.readouterr().out  # format follows the new extension
    assert len(target.read_text(encoding="utf-8").splitlines()) == 4
    assert not (workdir / ".scrapekit-cache").exists()

    assert run_cli("run", BOOKS, "--var", f"base_url={site.base_url}", "--max-pages", "0") == 2
    assert "--max-pages must be between 1 and 100000" in capsys.readouterr().err


def test_run_exits_with_1_when_a_page_fails(site: Site, workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    recipe = workdir / "failing.yml"
    recipe.write_text(
        f"start_urls: ['{site.base_url}/missing.html', '{site.base_url}/page-3.html']\n"
        "request: {rate_limit: 100}\n"
        "items: {selector: article.book, fields: {title: 'h2 a'}}\n",
        encoding="utf-8",
    )
    assert run_cli("run", recipe) == 1
    out = capsys.readouterr().out
    assert f"  error    {site.base_url}/missing.html  [HTTP 404]" in out
    assert "Done: 4 item(s) from 1 page(s)" in out
    assert (workdir / "out" / "failing.csv").is_file()  # partial results are still written


def test_dev_server_serves_the_example_site_on_loopback() -> None:
    with serve_directory(SITE_DIR) as base_url:
        assert base_url.startswith("http://127.0.0.1:")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never go through a proxy
        with opener.open(f"{base_url}/robots.txt", timeout=5) as response:
            assert b"Disallow: /private/" in response.read()
    with pytest.raises(NotADirectoryError):
        with serve_directory(SITE_DIR / "does-not-exist"):
            pass
