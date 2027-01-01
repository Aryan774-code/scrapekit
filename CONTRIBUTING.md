# Contributing

Thanks for looking. This is a small project; small, focused changes are the
easiest to review.

## Set-up

Python 3.11 or newer.

```bash
git clone https://github.com/Aryan774-code/scrapekit.git
cd scrapekit
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

## The checks

Run all four before you push; CI runs the same ones on Linux (Python 3.11 to
3.14) and Windows.

```bash
python -m pytest                 # add --cov=scrapekit for coverage
python -m ruff check .
python -m mypy src
python -m build                  # then: python -m twine check dist/*
```

`python scripts/score_shapes.py` scores the fixture sites in
`examples/shapes`; the test suite runs it as well.

## Rules

- **Every fix needs a test, and the test must fail without the fix.** Write
  the test first, run it, see it fail for the reason you expect, then fix.
  A bug that hypothesis finds becomes an ordinary test with the failing
  input written out.
- **No test may contact a real website.** Use the `site` fixture
  (`tests/conftest.py`), which serves files on 127.0.0.1, or an in-process
  transport as in `scripts/score_shapes.py`. All test data is synthetic.
- **No real waiting.** Tests about timing use a fake clock or the virtual
  event loop; a test that sleeps is slow and fails on a busy CI machine.
- **Politeness is not optional.** Changes that let a request skip
  robots.txt, the rate limit or the page limit will not be merged, and
  neither will a switch that turns robots.txt off.
- **No new runtime dependencies** without discussion first.
- **Think of Windows:** pass `encoding="utf-8"` to every `open` and
  `read_text`, build paths with `pathlib`, close files before replacing
  them, and do not assume `\n` line endings in files a user wrote.
- **Document what users will notice**: `docs/reference.md` for options and
  settings (a test fails when a command-line option or recipe key is missing
  there), `CHANGELOG.md` for every user-visible change. Do not write test
  counts into the documentation.
- **The machine contract is `docs/integration.md`.** Its JSON examples are
  compared with real output by `tests/test_integration_contract.py`. Adding
  a key is fine; removing one or changing its meaning needs a new
  `schema_version` and waits for the next minor version.
- **`src/scrapekit/demo/site` is a copy of `examples/site`.** Change both; a
  test fails when they differ.
- The ruff rule set is written out in `pyproject.toml`; please do not widen
  it as part of another change.

## Out of scope

JavaScript-rendered pages, logins and sessions, and any way to switch off
robots.txt are deliberately not part of this tool.

## Releases

The version is written once, in `src/scrapekit/_version.py`. Pushing a tag
`vX.Y.Z` that matches it makes `.github/workflows/release.yml` build the
distributions and publish a GitHub Release with the matching section of
`CHANGELOG.md` as its notes. The whole test workflow runs on the tag first; if
anything fails, nothing is published. If that release was already published
by hand, the workflow leaves it as it is and only adds the files it lacks.
Releases are not uploaded to PyPI.
