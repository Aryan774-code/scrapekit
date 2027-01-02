"""Atomic output, page-by-page writing and resuming an interrupted run."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

import scrapekit.engine as engine
from conftest import EXAMPLES, Site, book
from scrapekit.cli import main
from scrapekit.engine import run_recipe
from scrapekit.errors import ScrapekitError
from scrapekit.recipe import Recipe
from scrapekit.retry import plan_retry
from scrapekit.writers import ItemStream, journal_path_for, part_path_for, write_items

MakeRecipe = Callable[..., Recipe]
FIELDS = ["title", "n"]


def interrupt_at(fragment: str) -> Callable[[str], None]:
    """A progress callback that presses Ctrl+C when a line containing ``fragment`` is reported."""

    def report(line: str) -> None:
        if fragment in line:
            raise KeyboardInterrupt

    return report


def jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def leftovers(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.iterdir() if path.name.endswith((".part", ".tmp", ".resume.jsonl")))


# -- 7. writes are atomic ----------------------------------------------------


@pytest.mark.parametrize("output_format", ["csv", "jsonl"])
def test_a_failed_write_leaves_the_earlier_file_intact(tmp_path: Path, output_format: str) -> None:
    path = tmp_path / f"items.{output_format}"
    path.write_text("the earlier run\n", encoding="utf-8")

    def items() -> Iterator[dict[str, Any]]:
        yield {"title": "one", "n": 1}
        raise RuntimeError("the disk caught fire")

    with pytest.raises(RuntimeError):
        write_items(items(), FIELDS, path, output_format)
    assert path.read_text(encoding="utf-8") == "the earlier run\n"
    assert leftovers(tmp_path) == []

    assert write_items([{"title": "one", "n": 1}], FIELDS, path, output_format) == 1
    assert "one" in path.read_text(encoding="utf-8") and "earlier" not in path.read_text(encoding="utf-8")


def test_a_run_that_fetches_nothing_leaves_no_part_file(site: Site, make_recipe: MakeRecipe, tmp_path: Path) -> None:
    recipe = make_recipe([site.url("/broken.html")], request={"retries": 0})
    output = Path(recipe.output.path)
    output.parent.mkdir(parents=True)
    output.write_text("the earlier run\n", encoding="utf-8")
    result = run_recipe(recipe, report_path=tmp_path / "run.json")
    assert result.output_path is None and not result.ok
    assert output.read_text(encoding="utf-8") == "the earlier run\n"
    assert leftovers(output.parent) == []


# -- 9. the part file and its journal ----------------------------------------


def test_item_stream_writes_a_valid_prefix_and_resumes(tmp_path: Path) -> None:
    path = tmp_path / "out" / "items.jsonl"
    stream = ItemStream(path, "jsonl", FIELDS)
    stream.start("fingerprint", ["http://a.test/1", "http://b.test/1"])
    stream.write_page(0, [{"title": "a", "n": 1}, {"title": "b", "n": 2}], visited=["http://a.test/1"],
                      next_url="http://a.test/2", index=1)
    stream.write_page(0, [{"title": "c", "n": 3}], visited=["http://a.test/2"], next_url=None, index=2)
    stream.finish_chain(0)
    stream.close()  # as after Ctrl+C
    assert not path.exists()
    assert [row["title"] for row in jsonl(part_path_for(path))] == ["a", "b", "c"]

    # A crash can leave a row the journal does not know about, and half a journal line.
    with part_path_for(path).open("ab") as handle:
        handle.write(b'{"title": "torn')
    with journal_path_for(path).open("ab") as handle:
        handle.write(b'{"chain": 1, "visi')

    stream = ItemStream(path, "jsonl", FIELDS)
    with pytest.raises(ValueError, match="changed since the interrupted run"):
        stream.resume("another fingerprint")
    point = stream.resume("fingerprint")
    assert point is not None
    assert (point.seeds, point.items) == (["http://a.test/1", "http://b.test/1"], 3)
    assert point.visited == {"http://a.test/1", "http://a.test/2"}
    assert [(chain.done, chain.index) for chain in point.chains] == [(True, 2), (False, 0)]

    stream.write_page(1, [{"title": "d", "n": 4}], visited=["http://b.test/1"], next_url=None, index=1)
    assert stream.commit() == path
    assert [row["title"] for row in jsonl(path)] == ["a", "b", "c", "d"]
    assert leftovers(path.parent) == []


def test_item_stream_ignores_a_journal_that_does_not_fit_the_part_file(tmp_path: Path) -> None:
    path = tmp_path / "items.csv"
    stream = ItemStream(path, "csv", FIELDS)
    assert stream.resume("fingerprint") is None  # nothing there
    stream.start("fingerprint", ["http://a.test/1"])
    stream.write_page(0, [{"title": "a", "n": 1}], visited=["http://a.test/1"], next_url=None, index=1)
    stream.close()
    part_path_for(path).write_bytes(b"title,n\r\n")  # shorter than the journal says
    assert ItemStream(path, "csv", FIELDS).resume("fingerprint") is None


@pytest.mark.parametrize("output_format", ["jsonl", "csv"])
def test_an_interrupted_run_keeps_a_valid_partial_file_and_can_be_resumed(
        site: Site, make_recipe: MakeRecipe, tmp_path: Path, output_format: str) -> None:
    output = tmp_path / "out" / f"items.{output_format}"
    recipe = make_recipe([site.url("/index.html")], output={"path": str(output)})
    reference = make_recipe([site.url("/index.html")], output={"path": str(tmp_path / f"reference.{output_format}")})
    run_recipe(reference, use_cache=False)
    output.parent.mkdir(parents=True)
    output.write_text("the earlier run\n", encoding="utf-8")
    report_path = tmp_path / "run.json"

    with pytest.raises(KeyboardInterrupt):
        run_recipe(recipe, report=interrupt_at("/page-3.html"), report_path=report_path)

    assert output.read_text(encoding="utf-8") == "the earlier run\n"  # untouched
    partial = part_path_for(output)
    expected = Path(reference.output.path).read_bytes()
    assert partial.read_bytes() and expected.startswith(partial.read_bytes())  # whole rows, in the final order
    if output_format == "jsonl":
        assert [row["sku"] for row in jsonl(partial)] == [f"PL-{n:03d}" for n in range(1, 9)]
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["status"] == "interrupted"
    assert report["output"] == {"path": None, "format": output_format, "partial_path": str(partial)}
    assert report["totals"]["items"] == 8
    assert [entry["url"] for entry in report["urls"] if entry["kind"] == "page"] == [
        site.url(path) for path in ("/index.html", "/page-2.html", "/page-3.html")]

    site.hits.clear()
    lines: list[str] = []
    result = run_recipe(recipe, resume=True, report=lines.append, report_path=report_path)
    assert site.paths() == []  # pages one and two are not asked for again; page three was already in the cache
    assert [page.url for page in result.pages] == [site.url("/page-3.html")]
    assert (result.item_count, result.resumed_items, len(result.items)) == (11, 8, 3)
    assert lines[0] == f"  resumed  {partial}  [8 item(s) from the interrupted run]"
    assert output.read_bytes() == expected
    assert leftovers(output.parent) == []
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert (report["status"], report["totals"]["items"], report["totals"]["items_resumed"]) == ("complete", 11, 8)


def test_resume_keeps_start_url_order_and_adds_no_duplicates(site: Site, make_recipe: MakeRecipe,
                                                             tmp_path: Path) -> None:
    single = site.page("/single", book("Single"))
    urls = [site.url("/index.html"), single, site.url("/page-3.html")]
    recipe = make_recipe(urls, items={"fields": {"title": "h2 a"}}, cache={"enabled": False},
                         request={"concurrency": 1})
    reference = make_recipe(urls, items={"fields": {"title": "h2 a"}}, cache={"enabled": False},
                            output={"path": str(tmp_path / "reference.csv")})
    run_recipe(reference)
    site.hits.clear()

    # The second chain is finished long before the first one, but its item waits for its turn.
    with pytest.raises(KeyboardInterrupt):
        run_recipe(recipe, report=interrupt_at("/page-2.html"))
    assert "/single" in site.paths()
    partial = part_path_for(Path(recipe.output.path))
    assert partial.read_text(encoding="utf-8").count("\n") == 1 + 4  # header and the first page only

    result = run_recipe(recipe, resume=True)
    assert Path(recipe.output.path).read_bytes() == Path(reference.output.path).read_bytes()
    assert (result.item_count, result.resumed_items) == (13, 4)  # 3 x 4 from the catalogue, then "Single"


SERVER_ERROR = (500, {"Content-Type": "text/plain"}, "server error")


def resumed_run(recipe: Recipe, tmp_path: Path, interrupt: str) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """Interrupt a run of ``recipe`` and resume it: both reports, and the progress lines of the second run."""
    report_path, lines = tmp_path / "run.json", []
    with pytest.raises(KeyboardInterrupt):
        run_recipe(recipe, report=interrupt_at(interrupt), report_path=report_path)
    first = json.loads(report_path.read_text(encoding="utf-8"))
    run_recipe(recipe, resume=True, report=lines.append, report_path=report_path)
    return first, json.loads(report_path.read_text(encoding="utf-8")), lines


def test_a_resumed_run_still_knows_which_listing_pages_failed(site: Site, make_recipe: MakeRecipe,
                                                              tmp_path: Path) -> None:
    site.redirect("/a", "/a2")
    site.routes["/a2"] = SERVER_ERROR
    site.page("/c", book("C"))
    recipe = make_recipe([site.url("/a"), site.page("/b", book("B") + '<a class="next" href="/c">next</a>')],
                         request={"retries": 0, "concurrency": 1},
                         cache={"enabled": False}, output={"path": str(tmp_path / "items.jsonl"), "format": "jsonl"})
    first, second, lines = resumed_run(recipe, tmp_path, "/c")

    assert site.count("/a") == site.count("/a2") == 1  # not asked for again
    failed = [entry for entry in first["urls"] if entry["outcome"] == "error"]
    assert [entry["url"] for entry in failed] == [site.url("/a2")]
    assert [entry for entry in second["urls"] if entry["outcome"] == "error"] == failed
    assert (second["status"], second["exit_code"], second["totals"]["error"]) == ("complete", 1, 1)
    assert "1 page(s) that failed before the interruption are not fetched again now" in lines[1]
    assert [row["title"] for row in jsonl(tmp_path / "items.jsonl")] == ["B", "C"]
    plan = plan_retry(second, recipe)
    assert [chain.url for chain in plan.chains] == [site.url("/a2")] and plan.pages == 1


def test_a_resumed_run_still_knows_which_detail_pages_failed(site: Site, make_recipe: MakeRecipe,
                                                             tmp_path: Path) -> None:
    for number in (1, 3, 4):
        site.page(f"/d{number}", f"<p class='blurb'>about {number}</p>")
    site.routes["/d2"] = SERVER_ERROR
    urls = [site.page("/a", book("One", "/d1") + book("Two", "/d2") + book("No link", "mailto:a@b.example")
                      + '<a class="next" href="/b">next</a>')]
    site.page("/b", book("Three", "/d3") + '<a class="next" href="/c">next</a>')
    site.page("/c", book("Four", "/d4") + book("Two again", "/d2"))
    settings: dict[str, Any] = {"detail": {"link": "h2 a", "fields": {"blurb": ".blurb"}},
                                "request": {"retries": 0, "concurrency": 1}, "cache": {"enabled": False},
                                "items": {"fields": {"title": "h2 a"}}}
    recipe = make_recipe(urls, **settings, output={"path": str(tmp_path / "items.jsonl"), "format": "jsonl"})
    reference = make_recipe(urls, **settings, output={"path": str(tmp_path / "all.jsonl"), "format": "jsonl"})
    run_recipe(reference, report_path=tmp_path / "all.json")
    whole = json.loads((tmp_path / "all.json").read_text(encoding="utf-8"))
    site.hits.clear()

    _, second, _ = resumed_run(recipe, tmp_path, "fetched  " + site.url("/c"))
    assert site.count("/d2") == 1  # not even for the item of /c that links to it as well
    assert second["detail_problems"] == whole["detail_problems"] and len(whole["detail_problems"]) == 3
    assert [problem["item_index"] for problem in second["detail_problems"]] == [1, 2, 5]
    assert (second["exit_code"], second["totals"]["error"], second["totals"]["items_without_detail"]) == (1, 1, 3)
    assert (tmp_path / "items.jsonl").read_bytes() == (tmp_path / "all.jsonl").read_bytes()
    assert plan_retry(second, recipe).chains == plan_retry(whole, recipe).chains != []


@pytest.mark.parametrize("first_page", [book("One"), "<p>nothing yet</p>"])
def test_a_resumed_run_that_has_only_the_end_left_is_a_success(site: Site, make_recipe: MakeRecipe, tmp_path: Path,
                                                               first_page: str) -> None:
    # The page after the first one is not for robots, so neither run reads a second one.
    urls = [site.page("/a", first_page + '<a class="next" href="/private/b">next</a>')]
    whole = make_recipe(urls, cache={"enabled": False}, output={"path": str(tmp_path / "whole.csv")})
    assert run_recipe(whole).ok
    recipe = make_recipe(urls, cache={"enabled": False}, output={"path": str(tmp_path / "items.csv")})
    _, second, _ = resumed_run(recipe, tmp_path, "/private/b")
    assert (second["status"], second["exit_code"], second["totals"]["error"]) == ("complete", 0, 0)
    assert second["output"]["path"] == str(tmp_path / "items.csv")
    assert (tmp_path / "items.csv").read_bytes() == (tmp_path / "whole.csv").read_bytes()


def test_a_resumed_run_that_never_got_a_page_is_not_a_success(site: Site, make_recipe: MakeRecipe,
                                                              tmp_path: Path) -> None:
    urls = [site.url("/private/a"), site.url("/private/b")]
    recipe = make_recipe(urls, cache={"enabled": False}, request={"concurrency": 1},
                         output={"path": str(tmp_path / "items.csv")})
    _, second, _ = resumed_run(recipe, tmp_path, "/private/b")
    assert second["exit_code"] == 1 and not (tmp_path / "items.csv").exists()


def test_a_failure_survives_two_interruptions_and_a_failed_sitemap_one(site: Site, make_recipe: MakeRecipe,
                                                                       tmp_path: Path) -> None:
    site.robots_override = (200, f"User-agent: *\nSitemap: {site.url('/broken-sitemap.xml')}\n")
    for path in ("/broken-sitemap.xml", "/a"):
        site.routes[path] = SERVER_ERROR
    starts = [site.url("/a"), *(site.page(f"/p{n}", book(str(n))) for n in range(3))]
    recipe = make_recipe([*starts, {"sitemap": site.base_url}], request={"retries": 0, "concurrency": 1},
                         pagination={"next": None}, cache={"enabled": False})
    report_path = tmp_path / "run.json"
    for page, resume in (("/p1", False), ("/p2", True)):
        with pytest.raises(KeyboardInterrupt):
            run_recipe(recipe, report=interrupt_at(page), resume=resume, report_path=report_path)
        interrupted = json.loads(report_path.read_text(encoding="utf-8"))
        assert interrupted["totals"]["error"] == 2
    result = run_recipe(recipe, resume=True, report_path=report_path)
    assert (site.count("/a"), site.count("/broken-sitemap.xml"), result.item_count) == (1, 1, 3)
    assert sorted((page.kind, page.url) for page in result.errors) == [
        ("page", site.url("/a")), ("sitemap", site.url("/broken-sitemap.xml"))]
    plan = plan_retry(json.loads(report_path.read_text(encoding="utf-8")), recipe)
    assert (plan.pages, plan.sitemaps_not_retried) == (1, 1)


def test_a_journal_of_an_older_version_can_be_resumed(tmp_path: Path) -> None:
    path = tmp_path / "items.jsonl"
    part_path_for(path).write_bytes(b'{"title": "a", "n": 1}\n')
    journal_path_for(path).write_text("\n".join(json.dumps(entry) for entry in [  # as scrapekit 0.4.1 writes it
        {"scrapekit_journal": 1, "fingerprint": "f", "seeds": ["http://a.test/1", "http://b.test/1"], "size": 0},
        {"chain": 0, "done": True},
        {"chain": 1, "visited": ["http://b.test/1"], "next": "http://b.test/2", "index": 1, "hash": "", "items": 1,
         "size": 23}]) + "\n", encoding="utf-8")
    stream = ItemStream(path, "jsonl", FIELDS)
    point = stream.resume("f")
    stream.close()
    assert point is not None and (point.items, point.dropped, point.failed, point.problems) == (1, 0, [], [])
    assert [(chain.done, chain.next_url) for chain in point.chains] == [(True, None), (False, "http://b.test/2")]


def test_resume_refuses_a_changed_recipe_and_starts_over_without_a_journal(site: Site, make_recipe: MakeRecipe) -> None:
    recipe = make_recipe([site.url("/index.html")])
    with pytest.raises(KeyboardInterrupt):
        run_recipe(recipe, report=interrupt_at("/page-2.html"))
    changed = make_recipe([site.url("/index.html")], items={"fields": {"title": "h2"}})
    with pytest.raises(ScrapekitError, match="cannot resume .*the recipe or the output format changed"):
        run_recipe(changed, resume=True)

    lines: list[str] = []
    run_recipe(recipe, report=lines.append)  # without resume=True the run starts over, and says so
    assert "starting over" in lines[0]
    assert leftovers(Path(recipe.output.path).parent) == []

    lines.clear()
    result = run_recipe(recipe, resume=True, report=lines.append)
    assert "nothing to resume" in lines[0]
    assert (result.item_count, result.resumed_items) == (11, 0)


def test_a_crash_is_handled_like_an_interruption(site: Site, make_recipe: MakeRecipe, tmp_path: Path,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    recipe = make_recipe([site.url("/index.html")], output={"path": str(tmp_path / "items.jsonl")})
    real, calls = engine.extract_rows, []

    def flaky(*args: Any) -> Any:
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("bug")
        return real(*args)

    monkeypatch.setattr(engine, "extract_rows", flaky)
    with pytest.raises(RuntimeError, match="bug"):
        run_recipe(recipe, report_path=tmp_path / "run.json")
    assert len(jsonl(tmp_path / "items.jsonl.part")) == 4
    assert json.loads((tmp_path / "run.json").read_text(encoding="utf-8"))["status"] == "interrupted"
    assert run_recipe(recipe, resume=True).item_count == 11


def test_an_interruption_before_the_first_page_leaves_nothing_behind(site: Site, make_recipe: MakeRecipe,
                                                                    tmp_path: Path) -> None:
    recipe = make_recipe([site.url("/index.html")], output={"path": str(tmp_path / "items.jsonl")})
    with pytest.raises(KeyboardInterrupt):
        run_recipe(recipe, report=interrupt_at("/index.html"), report_path=tmp_path / "run.json")
    assert leftovers(tmp_path) == []
    report = json.loads((tmp_path / "run.json").read_text(encoding="utf-8"))
    assert (report["status"], report["output"]["partial_path"], report["totals"]["items"]) == ("interrupted", None, 0)


def test_a_page_an_interrupted_run_was_waiting_for_is_not_called_fetched(site: Site, make_recipe: MakeRecipe,
                                                                         tmp_path: Path) -> None:
    urls = [site.page(f"/p{number}", book(str(number))) for number in range(1, 5)]
    recipe = make_recipe(urls, pagination={"next": None}, cache={"enabled": False}, request={"concurrency": 1},
                         output={"path": str(tmp_path / "items.jsonl")})
    path = tmp_path / "run.json"
    with pytest.raises(KeyboardInterrupt):
        run_recipe(recipe, report=interrupt_at("/p2"), report_path=path)
    report = json.loads(path.read_text(encoding="utf-8"))
    pages = {entry["url"]: entry for entry in report["urls"] if entry["kind"] == "page"}
    assert [pages[url]["outcome"] for url in urls] == ["ok", "skipped", "skipped", "skipped"]
    assert [pages[url]["detail"] for url in urls] == [
        "", "the run was stopped before its items were written", *["the run was stopped before it was fetched"] * 2]
    totals = report["totals"]
    assert (totals["ok"], totals["skipped"], totals["items"]) == (1, 3, 1)
    assert totals["urls"] == sum(totals[name] for name in ("ok", "redirect", "blocked", "error", "skipped", "end"))

    result = run_recipe(recipe, resume=True, report_path=path)  # the control: nothing of it is left after a resume
    report = json.loads(path.read_text(encoding="utf-8"))
    assert (result.item_count, report["totals"]["ok"], report["totals"]["skipped"]) == (4, 3, 0)


def test_dropped_items_are_counted_across_an_interruption(site: Site, make_recipe: MakeRecipe, tmp_path: Path) -> None:
    lacking = '<article class="book"><h2><a href="#">No price</a></h2></article>'
    urls = [site.page("/p1", book("1") + lacking + '<a class="next" href="/p2">next</a>')]
    site.page("/p2", book("2") + lacking + lacking)
    settings: dict[str, Any] = {"cache": {"enabled": False}, "output": {"path": str(tmp_path / "items.jsonl")}}
    _, second, _ = resumed_run(make_recipe(urls, **settings), tmp_path, "/p2")
    whole = run_recipe(make_recipe(urls, **settings))
    assert second["totals"]["items_dropped"] == whole.dropped == 3
    assert second["totals"]["items"] == whole.item_count == 2


def test_keep_items_false_does_not_collect_the_items(site: Site, make_recipe: MakeRecipe) -> None:
    result = run_recipe(make_recipe([site.url("/index.html")]), keep_items=False)
    assert (result.items, result.item_count) == ([], 11)
    assert len(Path(result.output_path or "").read_text(encoding="utf-8").splitlines()) == 12


def test_ctrl_c_on_the_command_line_and_resume(site: Site, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                              capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(tmp_path)
    arguments = ["run", str(EXAMPLES / "books.yml"), "--var", f"base_url={site.base_url}", "--report", "run.json"]
    real, calls = engine.extract_rows, []

    def interrupted(*args: Any) -> Any:
        calls.append(1)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return real(*args)

    monkeypatch.setattr(engine, "extract_rows", interrupted)
    assert main(arguments) == 130
    captured = capsys.readouterr()
    partial = Path("out") / "books.csv.part"
    assert f"are in {partial}; run the same command with --resume" in captured.err
    assert "interrupted" in captured.err and not Path("out/books.csv").exists()
    assert json.loads(Path("run.json").read_text(encoding="utf-8"))["status"] == "interrupted"

    assert main([*arguments, "--resume"]) == 0
    out = capsys.readouterr().out
    assert f"  resumed  {partial}  [4 item(s) from the interrupted run]" in out
    assert "Done: 11 item(s) (4 of them from the interrupted run) from 2 page(s)" in out
    assert len(Path("out/books.csv").read_text(encoding="utf-8").splitlines()) == 12
