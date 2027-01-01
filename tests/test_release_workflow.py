"""The release workflow must not publish what the tests have not passed, and never replaces a release."""

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

on_linux = pytest.mark.skipif(sys.platform == "win32", reason="the step runs on Linux, in bash")


def test_a_release_waits_for_the_tests() -> None:
    workflows = ROOT / ".github" / "workflows"
    release = (workflows / "release.yml").read_text(encoding="utf-8")
    tests = (workflows / "tests.yml").read_text(encoding="utf-8")
    assert "  workflow_call:" in tests
    assert "  tests:\n    uses: ./.github/workflows/tests.yml\n" in release
    assert "  release:\n    needs: tests " in release


GH = """#!/usr/bin/env bash
echo "$*" >> calls.txt
case "$*" in
  *isDraft*) [ -n "$DRAFT" ] || { echo "release not found" >&2; exit 1; }; echo "$DRAFT" ;;
  *assets*) [ -z "$ATTACHED" ] || printf '%s\\n' $ATTACHED ;;
  "release upload"*) exit "${UPLOAD_EXIT:-0}" ;;
esac
"""


def publish(tmp_path: Path, **state: str) -> tuple[int, list[str]]:
    """Run the last step of release.yml with a stand-in gh; return its exit code and changes."""
    release = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    step = textwrap.dedent(release.rsplit("        run: |\n", 1)[1])
    (tmp_path / "step.sh").write_text(step, encoding="utf-8", newline="\n")
    (tmp_path / "bin").mkdir()
    gh = tmp_path / "bin" / "gh"
    gh.write_text(GH, encoding="utf-8", newline="\n")
    gh.chmod(0o755)
    (tmp_path / "dist").mkdir()
    for name in ("p-1.0.tar.gz", "p-1.0-py3-none-any.whl"):
        (tmp_path / "dist" / name).touch()
    path = str(tmp_path / "bin") + os.pathsep + os.environ["PATH"]
    env = {**os.environ, "PATH": path, "TAG": "v1.0", "VERSION": "1.0", "DRAFT": "", "ATTACHED": "", **state}
    result = subprocess.run(["bash", "-e", "step.sh"], cwd=tmp_path, env=env, timeout=60, check=False)
    calls = (tmp_path / "calls.txt").read_text(encoding="utf-8").splitlines()
    return result.returncode, [call for call in calls if not call.startswith("release view")]


@on_linux
@pytest.mark.parametrize("draft", ["", "true"])
def test_a_tag_without_a_published_release_gets_one(tmp_path: Path, draft: str) -> None:
    code, changes = publish(tmp_path, DRAFT=draft)
    assert code == 0 and len(changes) == 1
    assert changes[0].startswith("release create v1.0 dist/p-1.0-py3-none-any.whl dist/p-1.0.tar.gz ")
    assert "--verify-tag" in changes[0] and "--notes-file release-notes.md" in changes[0]


@on_linux
def test_a_release_published_by_hand_is_left_as_it_is(tmp_path: Path) -> None:
    assert publish(tmp_path, DRAFT="false", ATTACHED="p-1.0-py3-none-any.whl p-1.0.tar.gz") == (0, [])


@on_linux
def test_only_the_files_a_release_lacks_are_added(tmp_path: Path) -> None:
    code, changes = publish(tmp_path, DRAFT="false", ATTACHED="p-1.0.tar.gz")
    assert (code, changes) == (0, ["release upload v1.0 dist/p-1.0-py3-none-any.whl"])


@on_linux
def test_a_failed_upload_fails_the_release(tmp_path: Path) -> None:
    code, changes = publish(tmp_path, DRAFT="false", UPLOAD_EXIT="1")
    assert code == 1 and len(changes) == 1
