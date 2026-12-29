"""The documentation is checked against the program: options, recipe keys, links and the examples themselves."""

from __future__ import annotations

import argparse
import contextlib
import re
import shlex
import shutil
import socket
from collections.abc import Iterator
from pathlib import Path

import pytest

import scrapekit.recipe as recipe_module
from scrapekit import __version__
from scrapekit.cli import build_parser, main
from scrapekit.devserver import Routes, serve_directory
from scrapekit.recipe import parse_recipe

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")
REFERENCE = (ROOT / "docs" / "reference.md").read_text(encoding="utf-8")
DOCUMENTS = ["docs/tutorial.md", "docs/reference.md", "docs/integration.md", "docs/troubleshooting.md", "SECURITY.md",
             "CONTRIBUTING.md"]
DEMO_PORT = 8765  # the port the bundled recipes and the documentation use


def subcommands() -> dict[str, argparse.ArgumentParser]:
    parser = build_parser()
    action = next(action for action in parser._actions if isinstance(action, argparse._SubParsersAction))
    return dict(action.choices)


def test_every_command_line_option_is_in_the_reference() -> None:
    commands = subcommands()
    assert set(commands) == {"check", "run", "serve", "demo-site", "demo-recipe"}
    missing = []
    for name, parser in commands.items():
        assert f"`scrapekit {name} " in REFERENCE
        for action in parser._actions:
            missing.extend(f"{name} {option}" for option in action.option_strings if f"`{option}" not in REFERENCE)
    assert missing == []
    assert "`scrapekit --version`" in REFERENCE


def test_an_option_that_is_not_documented_would_be_noticed() -> None:
    assert "`--no-such-option" not in REFERENCE and "`--max-total-pages N`" in REFERENCE


def test_every_recipe_key_is_in_the_reference() -> None:
    key_sets = {name: value for name, value in vars(recipe_module).items()
                if name.startswith("_") and name.endswith("_KEYS") and isinstance(value, set)}
    assert len(key_sets) == 9
    table = REFERENCE.split("### Every key\n", 1)[1].split("###", 1)[0]
    missing = sorted(f"{name}: {key}" for name, keys in key_sets.items() for key in keys if f"`{key}`" not in table)
    assert missing == []


def test_every_exit_code_is_in_the_reference() -> None:
    codes = REFERENCE.split("### Exit codes\n", 1)[1].split("##", 1)[0]
    for code in (0, 1, 2, 130):
        assert f"\n| {code} |" in codes


def test_the_recipe_in_the_reference_is_valid_and_shows_the_defaults() -> None:
    import yaml

    block = REFERENCE.split("## Recipe\n", 1)[1].split("```yaml\n", 1)[1].split("```", 1)[0]
    recipe = parse_recipe(yaml.safe_load(block))
    assert recipe.user_agent == "my-bot/1.0 (contact: me@example.org)"
    assert recipe.detail is not None and recipe.request.max_bytes == 10485760
    defaults = recipe_module.RequestSpec()
    assert (recipe.request.max_crawl_delay, recipe.request.max_total_pages) == (60, defaults.max_total_pages)
    assert f"# default: {recipe_module.DEFAULT_USER_AGENT}" in block


def test_the_readme_links_to_the_documents_and_stays_short() -> None:
    for document in DOCUMENTS:
        assert f"]({document})" in README, document
        assert (ROOT / document).is_file()
    assert len(README.splitlines()) <= 300
    assert "github.com/Aryan774-code/scrapekit/releases" in README and "Do not `pip install scrapekit` by name" in README
    assert f"scrapekit-{__version__}-py3-none-any.whl" in README


def test_the_readme_has_a_stability_section_that_names_the_contract() -> None:
    section = README.split("## Stability\n", 1)[1].split("\n## ", 1)[0]
    assert "stays at 0.x" in section and "docs/integration.md" in section and "0.4.x" in section
    assert __version__.startswith("0.4.")


def test_links_between_the_documents_lead_somewhere() -> None:
    for path in [ROOT / "README.md", ROOT / "SECURITY.md", ROOT / "CONTRIBUTING.md", *sorted((ROOT / "docs").glob("*.md"))]:
        text = path.read_text(encoding="utf-8")
        for target in re.findall(r"\]\((?!https?://|#)([^)#]+)(?:#[^)]*)?\)", text):
            assert (path.parent / target).exists(), f"{path.name} links to {target}"


def test_no_document_quotes_a_test_count() -> None:
    for path in [ROOT / "README.md", ROOT / "CONTRIBUTING.md", *sorted((ROOT / "docs").glob("*.md"))]:
        assert re.search(r"\d+ (tests|passed)", path.read_text(encoding="utf-8")) is None, path.name


def test_the_changelog_has_a_dated_section_for_this_version() -> None:
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert re.search(rf"^## {re.escape(__version__)} - \d{{4}}-\d{{2}}-\d{{2}}$", changelog, re.MULTILINE)


# -- the examples, run as written ---------------------------------------------------------------

BAD_RECIPE = """\
start_urls: [example.com/books]
items:
  selector: "div["
  fields:
    price: {selector: .price, type: money}
    title: {selector: h2, atr: href}
"""


def console_steps(text: str) -> list[tuple[str, list[str]]]:
    """The ``$ command`` lines of the console blocks of a document, each with the output shown under it."""
    steps: list[tuple[str, list[str]]] = []
    for block in re.findall(r"```console\n(.*?)```", text, re.DOTALL):
        for line in block.splitlines():
            if line.startswith("$ "):
                steps.append((line[2:], []))
            elif steps and line.strip() and line.strip() != "...":
                steps[-1][1].append(line)
    return steps


def stable(line: str) -> str:
    """Leave out what differs from run to run: how long it took."""
    return re.sub(r" in \d+\.\d+s", " in N s", line.rstrip()).replace("\\", "/")  # Windows prints out\\books.csv


@contextlib.contextmanager
def demo_server(directory: Path, routes: Path | None) -> Iterator[None]:
    with serve_directory(directory, port=DEMO_PORT, routes=Routes.load(routes) if routes else None):
        yield


@pytest.mark.parametrize("document", ["README.md", "docs/tutorial.md"])
def test_the_examples_run_as_written_and_print_what_is_shown(document: str, tmp_path: Path,
                                                           monkeypatch: pytest.MonkeyPatch,
                                                           capsys: pytest.CaptureFixture[str]) -> None:
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", DEMO_PORT)) == 0:
            pytest.skip(f"port {DEMO_PORT} is in use on this machine; the documented examples need it")
    shutil.copytree(ROOT / "examples", tmp_path / "examples")
    (tmp_path / "bad.yml").write_text(BAD_RECIPE, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    steps = console_steps((ROOT / document).read_text(encoding="utf-8"))
    assert sum(command.startswith("scrapekit run ") for command, _ in steps) >= 1

    with contextlib.ExitStack() as servers:
        for command, shown in steps:
            arguments = shlex.split(command)
            if arguments[:2] == ["scrapekit", "serve"]:
                servers.close()  # "stop the server in terminal 1"
                options = arguments[3:]
                routes = Path(options[options.index("--routes") + 1]) if "--routes" in options else None
                servers.enter_context(demo_server(Path(arguments[2]), routes))
                continue
            if arguments[0] == "head":
                lines = Path(arguments[2]).read_text(encoding="utf-8").splitlines()[:int(arguments[1].lstrip("-"))]
                assert lines == shown, command
                continue
            assert arguments[0] == "scrapekit", f"{document}: do not know how to run {command!r}"
            capsys.readouterr()
            main(arguments[1:])
            captured = capsys.readouterr()
            printed = {stable(line) for line in (captured.out + captured.err).splitlines()}
            missing = [line for line in shown if stable(line) not in printed]
            assert missing == [], f"{document}: `{command}` did not print:\n" + "\n".join(missing)
