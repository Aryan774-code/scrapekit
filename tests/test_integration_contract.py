"""The machine contract of docs/integration.md, checked against what the program really prints.

Every JSON example in that document is compared with real output: the same
keys, the same kinds of values. The demo site that ships in the package is
what gets scraped, on 127.0.0.1 and a free port.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import scrapekit
from conftest import SITE_DIR
from scrapekit import REPORT_SCHEMA_VERSION, demo_recipe_path, demo_site, load_recipe, run_recipe, scrape
from scrapekit.cli import main
from scrapekit.demo import demo_site_dir
from scrapekit.errors import ScrapekitError

ROOT = Path(__file__).resolve().parent.parent
INTEGRATION = (ROOT / "docs" / "integration.md").read_text(encoding="utf-8")
RECIPE = str(demo_recipe_path())


def example(name: str) -> str:
    """The text of the JSON block that follows ``<!-- example: NAME -->`` in docs/integration.md."""
    return INTEGRATION.split(f"<!-- example: {name} -->\n```json\n", 1)[1].split("```", 1)[0]


def kind(value: Any) -> str:
    return "number" if isinstance(value, (int, float)) and not isinstance(value, bool) else type(value).__name__


def differences(real: Any, documented: Any, where: str = "$", free: tuple[str, ...] = ()) -> list[str]:
    """Where ``real`` does not have the shape of ``documented``: other keys, or other kinds of values.

    ``null`` stands for "may be absent here" on either side. Every element of
    a list is compared with the first documented element. Paths in ``free``
    hold data whose keys the recipe decides.
    """
    if where in free or real is None or documented is None:
        return []
    if isinstance(documented, dict) and isinstance(real, dict):
        found = [f"{where}: keys differ: {sorted(set(real) ^ set(documented))}"] if set(real) != set(documented) else []
        return found + [line for key in sorted(set(real) & set(documented))
                        for line in differences(real[key], documented[key], f"{where}.{key}", free)]
    if isinstance(documented, list) and isinstance(real, list):
        return [line for element in real for line in differences(element, documented[0], f"{where}[]", free)
                ] if documented else []
    return [] if kind(real) == kind(documented) else [f"{where}: {kind(real)} instead of {kind(documented)}"]


@pytest.fixture
def demo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """The bundled demo site on a free port, with an empty working directory."""
    monkeypatch.chdir(tmp_path)
    with demo_site() as url:
        yield url


def machine_run(arguments: list[str], capfd: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    """Run the command line in-process and return ``(exit code, standard output, standard error)``.

    ``capfd`` captures the file descriptors, so bytes written to
    ``sys.stdout.buffer`` are seen exactly as another program would get them.
    """
    capfd.readouterr()
    try:
        code = main(arguments)
    except SystemExit as exc:  # argparse ends the program itself
        code = int(exc.code or 0)
    captured = capfd.readouterr()
    return code, captured.out, captured.err


def one_json_line(text: str) -> Any:
    assert text.endswith("\n") and text.count("\n") == 1 and text.isascii(), text[:200]
    return json.loads(text)


# -- the examples of the document ---------------------------------------------------------------


def test_the_document_says_schema_version_1_and_every_example_has_it() -> None:
    assert REPORT_SCHEMA_VERSION == 1 and "**`schema_version` is `1`**" in INTEGRATION
    names = re.findall(r"<!-- example: ([a-z-]+) -->", INTEGRATION)
    assert names == ["run-report", "items", "retry", "check", "check-invalid", "demo-site"]
    for name in ("run-report", "check", "check-invalid", "demo-site"):
        assert json.loads(example(name))["schema_version"] == 1
    assert json.loads(example("run-report"))["scrapekit_version"] == scrapekit.__version__


def test_run_json_prints_only_the_report_and_it_has_the_documented_shape(demo: str,
                                                                        capfd: pytest.CaptureFixture[str]) -> None:
    code, out, err = machine_run(["run", RECIPE, "--var", f"base_url={demo}", "--json", "--report", "run.json"], capfd)
    report = one_json_line(out)
    documented = json.loads(example("run-report"))
    assert differences(report, documented) == []
    assert code == report["exit_code"] == 0 and report["status"] == "complete"
    assert "Recipe: demo_books" in err and "Done: 11 item(s) from 3 page(s)" in err and "  fetched  " in err

    # The numbers the document promises for the demo, which are also the numbers of its example.
    for totals in (report["totals"], documented["totals"]):
        assert (totals["items"], totals["ok"], totals["blocked"], totals["error"], totals["items_dropped"]) == (
            11, 14, 1, 0, 1)
        assert totals["urls"] == sum(totals[name] for name in ("ok", "redirect", "blocked", "error", "skipped", "end"))
    assert Path(report["output"].pop("path")) == Path("out/demo_books.jsonl")  # out\\demo_books.jsonl on Windows
    assert report["output"] == {"format": "jsonl", "partial_path": None}
    assert report["duration_seconds"] > 0 and all(entry["seconds"] >= 0 for entry in report["urls"])
    assert {entry["kind"] for entry in report["urls"]} == {"robots", "page", "detail"}
    assert len(Path("out/demo_books.jsonl").read_text(encoding="utf-8").splitlines()) == 11
    # --report writes the same object.
    assert json.loads(Path("run.json").read_text(encoding="utf-8")) == one_json_line(out)


def test_every_key_of_the_report_is_explained_in_the_document(demo: str) -> None:
    report = scrape(RECIPE, {"base_url": demo})
    table = INTEGRATION.split("| Key | Meaning |", 1)[1].split("\n## ", 1)[0]
    paths = [key if not isinstance(value, dict) else f"{key}.{inner}"
             for key, value in report.items() for inner in (value if isinstance(value, dict) else [None])]
    paths += [f"urls[].{key}" for key in report["urls"][0] if key != "url"]
    assert [path for path in paths if f"`{path}`" not in table] == []
    for word in ("item_index", "page_url", "no_link", "no_match"):
        assert f"`{word}`" in table


def test_dash_as_output_writes_the_items_as_json_lines_and_nothing_else(demo: str,
                                                                        capfd: pytest.CaptureFixture[str]) -> None:
    code, out, err = machine_run(["run", RECIPE, "--var", f"base_url={demo}", "-o", "-", "--report", "run.json"], capfd)
    assert code == 0 and "\r" not in out and out.endswith("\n")
    items = [json.loads(line) for line in out.splitlines()]
    assert len(items) == 11 and "Wrote the items to standard output (jsonl)" in err
    fields = load_recipe(RECIPE, {"base_url": demo}).field_names
    assert all(list(item) == fields for item in items)

    # The documented lines are these very items, on the port the document uses.
    documented = [json.loads(line) for line in example("items").splitlines()]
    assert json.loads(json.dumps(items[:3]).replace(demo, "http://127.0.0.1:8765")) == documented
    assert "é" not in out and all(item["blurb"] for item in items)

    report = json.loads(Path("run.json").read_text(encoding="utf-8"))
    assert report["output"]["path"] == "-" and report["totals"]["items"] == 11
    assert not Path("out").exists() and not Path("-").exists()  # no file, and none called "-"


def test_dash_as_output_can_write_csv_and_passes_non_ascii_text_through_as_utf8(
        serve: Any, tmp_path: Path, capfdbinary: pytest.CaptureFixture[bytes]) -> None:
    (tmp_path / "site").mkdir()
    (tmp_path / "site" / "index.html").write_bytes(
        '<meta charset="utf-8"><article class="book"><h2>Café – 東京</h2></article>'.encode())
    site = serve(tmp_path / "site")
    recipe = tmp_path / "r.yml"
    recipe.write_text(f"start_urls: ['{site.base_url}/index.html']\ncache: {{enabled: false}}\n"
                      "items: {selector: article.book, fields: {title: h2}}\n", encoding="utf-8")
    capfdbinary.readouterr()
    assert main(["run", str(recipe), "-o", "-", "-q"]) == 0
    assert capfdbinary.readouterr().out == '{"title": "Café – 東京"}\n'.encode()
    assert main(["run", str(recipe), "-o", "-", "-f", "csv", "-q"]) == 0
    assert capfdbinary.readouterr().out == "title\r\nCafé – 東京\r\n".encode()  # CSV rows end the way the csv module ends them

    assert main(["run", str(recipe), "--json", "-q", "-o", str(tmp_path / "o.jsonl")]) == 0
    printed = capfdbinary.readouterr().out
    assert printed.isascii() and json.loads(printed)["totals"]["items"] == 1


def test_check_json_has_the_documented_shape(demo: str, capfd: pytest.CaptureFixture[str]) -> None:
    code, out, err = machine_run(["check", RECIPE, "--var", f"base_url={demo}", "--json", "--probe"], capfd)
    answer = one_json_line(out)
    assert differences(answer, json.loads(example("check")), free=("$.probe.first_item",)) == []
    assert code == answer["exit_code"] == 0 and answer["valid"] and answer["probe"]["ok"]
    assert answer["probe"]["items_matched"] == 4 and answer["probe"]["first_item"]["sku"] == "PL-001"
    assert answer["recipe"]["allowed_hosts"] == [demo.removeprefix("http://")]
    assert "OK: demo_books" in err and "probe:" in err

    code, out, _ = machine_run(["check", RECIPE, "--json"], capfd)  # no request without --probe
    assert code == 0 and one_json_line(out)["probe"] is None


def test_check_json_reports_an_invalid_recipe_as_an_object(tmp_path: Path, capfd: pytest.CaptureFixture[str]) -> None:
    bad = tmp_path / "bad.yml"
    bad.write_text('start_urls: [example.com]\nitems: {selector: "div[", fields: {a: b}}\n', encoding="utf-8")
    code, out, err = machine_run(["check", str(bad), "--json"], capfd)
    answer = one_json_line(out)
    documented = json.loads(example("check-invalid"))
    assert differences(answer, documented) == []
    assert code == answer["exit_code"] == 2 and answer["valid"] is False
    assert answer["problems"] == documented["problems"] and "2 problems found" in err

    code, out, _ = machine_run(["check", str(tmp_path / "missing.yml"), "--json"], capfd)
    assert code == 2 and one_json_line(out)["valid"] is False
    code, out, _ = machine_run(["check", str(bad), "--json", "--var", "novalue"], capfd)
    assert code == 2 and one_json_line(out)["problems"] == ["invalid --var 'novalue': expected NAME=VALUE"]


def test_check_json_probe_that_matches_nothing_is_exit_code_1_with_a_reason(demo: str, tmp_path: Path,
                                                                           capfd: pytest.CaptureFixture[str]) -> None:
    for start, outcome in (("/private/staff-picks.html", "blocked"), ("/no-such-page.html", "error"),
                           ("/books/pl-001.html", "ok")):
        recipe = tmp_path / "r.yml"
        recipe.write_text(f"start_urls: ['{demo}{start}']\ncache: {{enabled: false}}\nrequest: {{retries: 0}}\n"
                          "items: {selector: article.book, fields: {title: h2}}\n", encoding="utf-8")
        code, out, _ = machine_run(["check", str(recipe), "--json", "--probe"], capfd)
        answer = one_json_line(out)
        assert differences(answer, json.loads(example("check")), free=("$.probe.first_item",)) == []
        assert (code, answer["exit_code"], answer["probe"]["ok"], answer["probe"]["outcome"]) == (1, 1, False, outcome)
        assert answer["probe"]["reason"]


# -- exit codes -------------------------------------------------------------------------------


def test_the_exit_codes_are_the_documented_ones(demo: str, tmp_path: Path,
                                               capfd: pytest.CaptureFixture[str]) -> None:
    table = INTEGRATION.split("## Exit codes\n", 1)[1].split("\n## ", 1)[0]
    assert [code for code in (0, 1, 2, 130) if f"\n| {code} |" not in table] == []
    base = ["--var", f"base_url={demo}"]

    # 0: success
    code, out, _ = machine_run(["run", RECIPE, *base, "--json", "-q"], capfd)
    assert code == 0 and one_json_line(out)["exit_code"] == 0

    # 1: partial result (one start URL works, one does not); the JSON is complete and the items are written
    partial = tmp_path / "partial.yml"
    partial.write_text(Path(RECIPE).read_text(encoding="utf-8").replace(
        "  - ${base_url}/private/staff-picks.html", "  - ${base_url}/no-such-page.html"), encoding="utf-8")
    code, out, _ = machine_run(["run", str(partial), *base, "--json", "-q"], capfd)
    report = one_json_line(out)
    assert code == report["exit_code"] == 1
    assert (report["totals"]["error"], report["totals"]["ok"], report["totals"]["items"]) == (1, 14, 11)
    assert len(Path(report["output"]["path"]).read_text(encoding="utf-8").splitlines()) == 11

    # 1: nothing fetched at all; told apart from "partial" by totals.ok, and no output is written
    code, out, _ = machine_run(["run", str(partial), *base, "--json", "-q", "--max-pages", "1",
                                "--var", f"base_url={demo}/gone", "-o", "none.jsonl"], capfd)
    report = one_json_line(out)
    assert (code, report["exit_code"], report["totals"]["ok"], report["output"]["path"]) == (1, 1, 0, None)
    assert not Path("none.jsonl").exists()

    # 2: bad usage and bad input; nothing on standard output
    unreadable = str(tmp_path / "missing.yml")
    for arguments in (["run", RECIPE, "--json", "--no-such-option"], ["run"], ["run", unreadable, "--json"],
                      ["run", RECIPE, *base, "--json", "-o", "-"], ["run", RECIPE, *base, "-o", "-", "--resume"],
                      ["run", RECIPE, *base, "--json", "--max-pages", "0"],
                      ["run", RECIPE, *base, "--json", "--retry-failed", unreadable],
                      ["run", RECIPE, *base, "--json", "-o", str(tmp_path)],
                      ["demo-site", "--port", "70000"], ["demo-site", "--host", "0.0.0.0"],
                      ["demo-site", "--max-seconds", "0"]):
        code, out, err = machine_run(arguments, capfd)
        assert (code, out) == (2, ""), arguments
        assert "error" in err, arguments


def test_exit_code_130_and_an_empty_standard_output_when_interrupted(demo: str, monkeypatch: pytest.MonkeyPatch,
                                                                    capfd: pytest.CaptureFixture[str]) -> None:
    import scrapekit.cli as cli

    def interrupted(*args: Any, **kwargs: Any) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "run_recipe", interrupted)
    code, out, err = machine_run(["run", RECIPE, "--var", f"base_url={demo}", "--json"], capfd)
    assert (code, out) == (130, "") and "interrupted" in err


def test_a_reader_that_closes_standard_output_is_an_error_not_a_traceback(demo: str) -> None:
    class Closed:
        def write(self, data: bytes) -> int:
            raise BrokenPipeError(32, "Broken pipe")

        def flush(self) -> None:
            return None

    recipe = load_recipe(RECIPE, {"base_url": demo})
    with pytest.raises(ScrapekitError, match="cannot write the items to the output stream: Broken pipe"):
        run_recipe(recipe, items_out=Closed())  # type: ignore[arg-type]
    with pytest.raises(ScrapekitError, match="resume cannot be combined with items_out"):
        run_recipe(recipe, items_out=Closed(), resume=True)  # type: ignore[arg-type]


# -- the Python entry point ---------------------------------------------------------------------


def test_the_python_example_of_the_document_runs_as_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                          capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(tmp_path)
    code = INTEGRATION.split("## From Python\n", 1)[1].split("```python\n", 1)[1].split("```", 1)[0]
    exec(compile(code, "docs/integration.md", "exec"), {})  # noqa: S102 - the project's own documentation
    assert capsys.readouterr().out.replace("\\", "/") == "0 11 out/demo_books.jsonl\n"
    assert len(Path("out/demo_books.jsonl").read_text(encoding="utf-8").splitlines()) == 11


def test_scrape_returns_the_report_and_raises_where_the_command_would_exit_2(demo: str, tmp_path: Path) -> None:
    report = scrape(RECIPE, {"base_url": demo}, output=tmp_path / "items.csv", report_path=tmp_path / "r.json")
    assert differences(report, json.loads(example("run-report"))) == []
    assert report["output"] == {"path": str(tmp_path / "items.csv"), "format": "csv", "partial_path": None}
    assert json.loads((tmp_path / "r.json").read_text(encoding="utf-8")) == report
    assert (tmp_path / "items.csv").read_text(encoding="utf-8").startswith("sku,title,author,price")
    with pytest.raises(ScrapekitError):
        scrape(tmp_path / "missing.yml")
    assert scrape(load_recipe(RECIPE, {"base_url": demo}), output=tmp_path / "again.jsonl")["totals"]["items"] == 11
    for name in ("scrape", "demo_site", "demo_recipe_path", "load_retry_plan", "build_report", "REPORT_SCHEMA_VERSION"):
        assert name in scrapekit.__all__ and f"`{name}" in INTEGRATION + (ROOT / "docs/reference.md").read_text("utf-8")


# -- the demo site ------------------------------------------------------------------------------


def test_the_bundled_demo_site_is_the_example_site_file_for_file() -> None:
    def tree(root: Path) -> dict[str, bytes]:
        return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*"))
                if path.is_file()}

    bundled, examples = tree(demo_site_dir()), tree(SITE_DIR)
    assert sorted(bundled) == sorted(examples) and len(bundled) == 18
    assert [name for name in bundled if bundled[name] != examples[name]] == []
    assert demo_recipe_path().is_file()


def test_the_demo_site_function_listens_on_loopback_only() -> None:
    with demo_site() as url:
        assert re.fullmatch(r"http://127\.0\.0\.1:\d+", url)
    import inspect

    from scrapekit import devserver
    assert list(inspect.signature(demo_site).parameters) == ["port"]
    assert "host" not in inspect.signature(devserver.make_server).parameters and devserver.LOOPBACK == "127.0.0.1"


def start_demo_site(*options: str) -> tuple[subprocess.Popen[str], dict[str, Any]]:
    """Start ``python -m scrapekit demo-site --json`` as another program would, and read its ready line."""
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0  # so that Ctrl+Break reaches it
    process = subprocess.Popen([sys.executable, "-m", "scrapekit", "demo-site", "--port", "0", "--json", *options],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                               creationflags=flags, env={**os.environ, "PYTHONUNBUFFERED": "1"})
    assert process.stdout is not None
    return process, json.loads(process.stdout.readline())


def test_demo_site_as_a_separate_program_announces_itself_serves_and_stops_with_exit_code_0(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    process, ready = start_demo_site("--max-seconds", "60")
    try:
        documented = json.loads(example("demo-site"))
        assert differences(ready, documented) == []
        assert (ready["host"], ready["url"], ready["pid"]) == ("127.0.0.1", f"http://127.0.0.1:{ready['port']}",
                                                             process.pid)
        assert Path(ready["recipe"]) == demo_recipe_path() and Path(ready["site"]) == demo_site_dir()

        # Another program scrapes it with the recipe the ready line names. This is the showcase's first step.
        run = subprocess.run([sys.executable, "-m", "scrapekit", "run", ready["recipe"], "--var",
                              f"base_url={ready['url']}", "-o", "out/demo_books.jsonl", "--json", "-q"],
                             capture_output=True, text=True, encoding="utf-8", timeout=60,
                             env={**os.environ, "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"})
        report = json.loads(run.stdout)
        assert run.returncode == 0 and run.stdout.count("\n") == 1
        assert (report["totals"]["items"], report["totals"]["ok"], report["totals"]["blocked"]) == (11, 14, 1)
        assert len(Path("out/demo_books.jsonl").read_text(encoding="utf-8").splitlines()) == 11

        process.send_signal(signal.CTRL_BREAK_EVENT if sys.platform == "win32" else signal.SIGTERM)  # type: ignore[attr-defined,unused-ignore]
        out, err = process.communicate(timeout=20)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
    assert process.returncode == 0
    assert out == "" and "Stopped the demo site." in err and "loopback only" in err


@pytest.mark.skipif(sys.platform == "win32", reason="SIGINT cannot be sent to one process on Windows")
def test_demo_site_ends_with_exit_code_0_on_ctrl_c() -> None:
    process, _ = start_demo_site()
    try:
        process.send_signal(signal.SIGINT)
        _, err = process.communicate(timeout=20)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
    assert process.returncode == 0 and "Traceback" not in err


def test_demo_site_stops_by_itself_after_max_seconds() -> None:
    started = time.monotonic()
    process, ready = start_demo_site("--max-seconds", "0.5")
    try:
        _, err = process.communicate(timeout=30)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
    assert process.returncode == 0 and ready["port"] > 0 and "or after 0.5s" in err
    assert time.monotonic() - started >= 0.5


def test_demo_site_without_json_prints_its_address_for_people(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["demo-site", "--port", "0", "--max-seconds", "0.2"]) == 0
    captured = capsys.readouterr()
    assert re.search(r"^Serving the bundled demo site at http://127\.0\.0\.1:\d+ \(loopback only\)", captured.out)


def test_demo_recipe_prints_the_recipe_or_its_path(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["demo-recipe"]) == 0
    assert capsys.readouterr().out == demo_recipe_path().read_text(encoding="utf-8")
    assert main(["demo-recipe", "--path"]) == 0
    assert Path(capsys.readouterr().out.strip()) == demo_recipe_path()
    recipe = load_recipe(demo_recipe_path())
    assert (recipe.name, recipe.cache.enabled, recipe.output.format) == ("demo_books", False, "jsonl")
