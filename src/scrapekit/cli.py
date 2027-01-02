"""Command-line interface: ``scrapekit check | run | serve | demo-site | demo-recipe``.

What a command prints for people goes to standard output. In a machine mode
(``--json``, or ``run -o -``) standard output carries only the JSON, and
everything for people goes to standard error. ``docs/integration.md`` is the
contract for those modes.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import logging
import os
import signal
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import IO, Any

from scrapekit import __version__
from scrapekit.cache import DiskCache
from scrapekit.demo import demo_recipe_path, demo_site_dir
from scrapekit.detail import DetailFollower
from scrapekit.devserver import LOOPBACK, Routes, base_url, make_server
from scrapekit.engine import run_recipe, seed_urls
from scrapekit.errors import FetchError, PageLimitReached, RecipeError, RobotsDisallowed, ScrapekitError
from scrapekit.extract import extract_rows, find_next_url, parse_html
from scrapekit.fetcher import Fetcher
from scrapekit.recipe import MAX_PAGES, MAX_TOTAL_PAGES, OUTPUT_FORMATS, FieldSpec, Recipe, load_recipe
from scrapekit.report import REPORT_SCHEMA_VERSION, build_report
from scrapekit.retry import load_retry_plan, retry_output_path
from scrapekit.robots import product_token
from scrapekit.urls import normalize_url
from scrapekit.writers import part_path_for

EXIT_OK = 0
EXIT_PAGE_ERRORS = 1
EXIT_USAGE = 2
EXIT_INTERRUPTED = 130

#: Version of every JSON object the command line prints: the run report, ``check --json`` and ``demo-site --json``.
SCHEMA_VERSION = REPORT_SCHEMA_VERSION
MAX_DEMO_SECONDS = 86400.0

Printer = Callable[[str], None]


def _to_stderr(line: str) -> None:
    print(line, file=sys.stderr)


def _to_stdout(line: str) -> None:
    print(line)


def _stdout_bytes() -> IO[bytes]:
    """Standard output as a byte stream, so that item lines are UTF-8 with "\\n" on every system."""
    buffer = getattr(sys.stdout, "buffer", None)
    if buffer is not None:
        sys.stdout.flush()
        return buffer  # type: ignore[no-any-return]

    class _Text(io.RawIOBase):  # standard output was replaced by something that only takes text
        def writable(self) -> bool:
            return True

        def write(self, data: Any) -> int:
            sys.stdout.write(bytes(data).decode("utf-8"))
            return len(data)

        def flush(self) -> None:
            sys.stdout.flush()

    return _Text()  # type: ignore[return-value]


def _print_json(data: Any) -> None:
    """Write one JSON object as one line to standard output.

    Non-ASCII characters are escaped, so the line is the same bytes whatever
    encoding the console or the pipe has.
    """
    sys.stdout.write(json.dumps(data, ensure_ascii=True) + "\n")
    sys.stdout.flush()


def parse_vars(pairs: Sequence[str] | None) -> dict[str, str]:
    """Turn ``NAME=VALUE`` strings from ``--var`` into a dict."""
    variables: dict[str, str] = {}
    for pair in pairs or ():
        name, separator, value = pair.partition("=")
        if not separator or not name:
            raise ScrapekitError(f"invalid --var {pair!r}: expected NAME=VALUE")
        variables[name] = value
    return variables


def _describe_field(spec: FieldSpec, element: str) -> str:
    parts = [spec.selector or element]
    if spec.attr:
        parts.append(f"@{spec.attr}")
    extras = [spec.type] if spec.type != "str" else []
    extras += [flag for flag in ("many", "required", "absolute") if getattr(spec, flag)]
    if spec.regex:
        extras.append("regex")
    return " ".join(parts) + (f"  ({', '.join(extras)})" if extras else "")


def _print_fields(specs: Sequence[FieldSpec], element: str, say: Printer) -> None:
    width = max(len(spec.name) for spec in specs)
    for spec in specs:
        say(f"    {spec.name:<{width}}  {_describe_field(spec, element)}")


def _print_recipe(recipe: Recipe, path: str, say: Printer) -> None:
    request, cache = recipe.request, recipe.cache
    say(f"OK: {recipe.name} ({path})")
    say(f"  start URLs:  {len(recipe.start_urls)}")
    for url in recipe.start_urls:
        say(f"    {url}")
    for sitemap in recipe.sitemaps:
        only = f"only URLs matching '{sitemap.match}', " if sitemap.match else ""
        say(f"  sitemap:     the sitemaps named in the robots.txt of {sitemap.site} "
            f"({only}at most {sitemap.limit} URL(s))")
    say(f"  user agent:  {recipe.user_agent}")
    if not product_token(recipe.user_agent):
        say("  warning:     user_agent has no product token (it should start with a name made of letters, '-' or "
            "'_', like 'my-bot/1.0'), so only the 'User-agent: *' rules of robots.txt can apply to it")
    say(f"  politeness:  {request.rate_limit:g} request(s)/s per host, concurrency {request.concurrency}, "
        f"{request.retries} retries (backoff {request.backoff:g}s), timeout {request.timeout:g}s")
    say(f"  page limit:  {request.max_total_pages} page(s) per run, of every kind")
    if cache.enabled:
        ttl = "no expiry" if cache.ttl is None else f"ttl {cache.ttl:g}s"
        say(f"  cache:       {cache.dir} ({ttl})")
    else:
        say("  cache:       disabled")
    if request.max_bytes is not None:
        say(f"  size limit:  {request.max_bytes} bytes per page")
    say(f"  items:       {recipe.item_selector}")
    _print_fields(recipe.fields, "(item element)", say)
    if recipe.detail:
        detail = recipe.detail
        say(f"  detail:      follow {detail.link or '(item element)'} @{detail.attr}, "
            f"read {detail.selector or 'the whole page'}")
        _print_fields(detail.fields, "(detail element)", say)
    pagination = recipe.pagination
    if pagination.next:
        say(f"  pagination:  follow '{pagination.next}', at most {pagination.max_pages} page(s) per start URL")
    elif pagination.template:
        end = f"to {pagination.stop}" if pagination.stop is not None else "until a page has no items"
        step = f" in steps of {pagination.step}" if pagination.step != 1 else ""
        say(f"  pagination:  '{pagination.template}' from {pagination.start} {end}{step}, "
            f"at most {pagination.max_pages} page(s) per start URL")
        if recipe.start_urls:
            say(f"    first page: {pagination.template_url(recipe.start_urls[0], 0)}")
    else:
        say("  pagination:  none")
    say(f"  output:      {recipe.output.path} ({recipe.output.format})")


async def _probe(recipe: Recipe, say: Printer) -> dict[str, Any]:
    """Fetch the first page (and the first item's detail page) and report what the selectors match.

    Returns the ``probe`` object of ``check --json``; ``ok`` is true when at
    least one item matched.
    """
    facts: dict[str, Any] = {"ok": False, "url": None, "outcome": "error", "reason": "", "status": None,
                             "from_cache": False, "items_matched": 0, "items_dropped": 0, "first_item": None,
                             "next_page": None}

    def failed(outcome: str, reason: str) -> dict[str, Any]:
        facts.update(outcome=outcome, reason=reason)
        return facts

    pagination = recipe.pagination
    cache = DiskCache(recipe.cache.dir, ttl=recipe.cache.ttl) if recipe.cache.enabled else None
    async with Fetcher(user_agent=recipe.user_agent, request=recipe.request, cache=cache,
                       allowed_hosts=recipe.allowed_hosts) as fetcher:
        start_url = recipe.start_urls[0] if recipe.start_urls else None
        if start_url is None:  # a recipe that only has sitemap entries: read them to find a first page
            seeds, _ = await seed_urls(fetcher, recipe, lambda line: say(f"  probe:     {line}"))
            if not seeds:
                say("  probe:       the sitemaps gave no start URL")
                return failed("error", "the sitemaps gave no start URL")
            start_url = seeds[0]
        url = pagination.template_url(start_url, 0) or normalize_url(start_url)
        facts["url"] = url
        try:
            page = await fetcher.fetch(url)
        except RobotsDisallowed as exc:
            say(f"  probe:       {url} is {exc.reason}")
            return failed("blocked", exc.reason)
        except PageLimitReached as exc:  # only possible when sitemap files used the whole limit up
            say(f"  probe:       {url} was {exc.reason}")
            return failed("skipped", exc.reason)
        except FetchError as exc:
            say(f"  probe:       {url} failed: {exc.reason}")
            facts["status"] = exc.status
            return failed("error", exc.reason)
        soup = parse_html(page.text)
        rows, dropped = extract_rows(soup, recipe, page.url)
        source = "cache" if page.from_cache else f"HTTP {page.status}"
        say(f"  probe:       {page.url} [{source}]: {len(rows)} item(s) matched, {dropped} dropped")
        facts.update(ok=bool(rows), url=page.url, outcome="ok", status=page.status, from_cache=page.from_cache,
                     items_matched=len(rows), items_dropped=dropped)
        if rows:
            item = rows[0].item
            if recipe.detail:
                batch = await DetailFollower(fetcher, recipe, recipe.detail, lambda line: None).complete(
                    rows[:1], page.url)
                for detail_page in batch.pages:
                    say(f"    detail:     {detail_page.url} [{detail_page.outcome}]")
                for problem in batch.problems:
                    say(f"    no detail fields: {problem.reason}")
                if batch.dropped:
                    say("    dropped: a required detail field has no value")
                item = batch.items[0] if batch.items else item
            facts["first_item"] = item
            say(f"    first item: {json.dumps(item, ensure_ascii=False)}")
        else:
            facts["reason"] = "items.selector matched nothing that has every required field"
        if pagination.next or pagination.template:
            following = (pagination.template_url(start_url, 1) if pagination.template
                         else find_next_url(soup, pagination.next, page.url))
            facts["next_page"] = following
            say(f"    next page:  {following or 'not found'}")
    return facts


def cmd_check(args: argparse.Namespace) -> int:
    """Validate a recipe; with ``--probe`` also test it against the first page."""
    say = _to_stderr if args.json else _to_stdout
    try:
        recipe = load_recipe(args.recipe, parse_vars(args.var))
    except ScrapekitError as exc:
        if not args.json:
            raise
        problems = exc.problems if isinstance(exc, RecipeError) else [str(exc)]
        print(f"error: {exc}", file=sys.stderr)
        _print_json({"schema_version": SCHEMA_VERSION, "command": "check", "valid": False, "exit_code": EXIT_USAGE,
                     "path": args.recipe, "problems": problems, "recipe": None, "probe": None})
        return EXIT_USAGE
    _print_recipe(recipe, args.recipe, say)
    probe = asyncio.run(_probe(recipe, say)) if args.probe else None
    code = EXIT_OK if probe is None or probe["ok"] else EXIT_PAGE_ERRORS
    if args.json:
        _print_json({
            "schema_version": SCHEMA_VERSION, "command": "check", "valid": True, "exit_code": code,
            "path": args.recipe, "problems": [],
            "recipe": {
                "name": recipe.name,
                "start_urls": list(recipe.start_urls),
                "sitemaps": [spec.site for spec in recipe.sitemaps],
                "allowed_hosts": sorted(recipe.allowed_hosts),
                "user_agent": recipe.user_agent,
                "fields": recipe.field_names,
                "output": {"path": recipe.output.path, "format": recipe.output.format},
                "rate_limit": recipe.request.rate_limit,
                "max_total_pages": recipe.request.max_total_pages,
            },
            "probe": probe,
        })
    return code


def cmd_run(args: argparse.Namespace) -> int:
    """Run a recipe and write its output file."""
    to_stdout = args.output == "-"
    if args.json and to_stdout:
        raise ScrapekitError("--json and '-o -' both write to standard output; use '-o -' with --report PATH, "
                             "or --json with an output file")
    if args.resume and (to_stdout or args.retry_failed):
        raise ScrapekitError("--resume cannot be combined with " + ("'-o -'" if to_stdout else "--retry-failed")
                             + ": such a run leaves nothing to resume from, or starts from a report")
    # In a machine mode standard output belongs to the JSON; what is meant for people goes to standard error.
    say = _to_stderr if (args.json or to_stdout) else _to_stdout
    recipe = load_recipe(args.recipe, parse_vars(args.var))
    if args.max_pages is not None:
        if not 1 <= args.max_pages <= MAX_PAGES:
            raise ScrapekitError(f"--max-pages must be between 1 and {MAX_PAGES}")
        recipe = replace(recipe, pagination=replace(recipe.pagination, max_pages=args.max_pages))
    if args.max_total_pages is not None:
        if not 1 <= args.max_total_pages <= MAX_TOTAL_PAGES:
            raise ScrapekitError(f"--max-total-pages must be between 1 and {MAX_TOTAL_PAGES}")
        recipe = replace(recipe, request=replace(recipe.request, max_total_pages=args.max_total_pages))
    # After the overrides: the place of a failed page in a URL template depends on max_pages.
    retry = load_retry_plan(args.retry_failed, recipe) if args.retry_failed else None
    output = recipe.output
    if to_stdout:  # JSON Lines unless -f says otherwise; the recipe's own format is for its own file
        recipe = replace(recipe, output=replace(output, format=args.format or "jsonl"))
    elif args.output or args.format or retry is not None:
        default = output.path
        if args.format and output.default_path:  # its extension is the format
            default = default.removesuffix(output.format) + args.format
        path = args.output or (retry_output_path(default) if retry is not None else default)
        output_format = args.format or output.format
        if args.output and not args.format:  # follow the extension of an overridden path when it is a known one
            suffix = path.rsplit(".", 1)[-1].lower() if "." in path else ""
            output_format = suffix if suffix in OUTPUT_FORMATS else output_format
        recipe = replace(recipe, output=replace(output, path=path, format=output_format))

    count = len(recipe.start_urls)
    sitemaps = f" + {len(recipe.sitemaps)} sitemap source{'s' if len(recipe.sitemaps) != 1 else ''}"
    say(f"Recipe: {recipe.name} ({count} start URL{'s' if count != 1 else ''}"
        f"{sitemaps if recipe.sitemaps else ''}, {recipe.request.rate_limit:g} request(s)/s per host)")
    if retry is not None:
        say(f"Retrying from {args.retry_failed}: {retry.pages} failed listing page(s) and {retry.detail_pages} "
            "failed detail page(s); the start URLs of the recipe are not fetched")
        if retry.interrupted:
            say("  note     that run was interrupted: this fetches the pages it had not finished and those behind them. "
                "If it was not a retry itself, --resume is the better way to complete it")
        if retry.sitemaps_not_retried:
            say(f"  note     {retry.sitemaps_not_retried} sitemap file(s) failed in that run; a retry cannot read "
                "them again, run the recipe itself for those")
        if retry.unusable:
            say(f"  note     {retry.unusable} failed entr{'y has' if retry.unusable == 1 else 'ies have'} no usable "
                "address and cannot be retried")
        if retry.unplaced:
            say(f"  note     {retry.unplaced} failed listing page(s) are not among the pages that pagination.template "
                "gives up to max_pages; they are fetched, but not the pages behind them. If the first run used "
                "--max-pages, use it here too")
    try:
        result = run_recipe(recipe, use_cache=not args.no_cache, refresh=args.refresh,
                            report=None if args.quiet else say, report_path=args.report,
                            resume=args.resume, keep_items=False,
                            items_out=_stdout_bytes() if to_stdout else None, retry=retry,
                            output=recipe.output.path)
    except KeyboardInterrupt:
        partial = part_path_for(Path(recipe.output.path))
        if not to_stdout and partial.is_file() and retry is not None:
            print(f"The items of the pages completed so far are in {partial}; a retry run cannot be resumed, "
                  "run the same command again. It starts from the beginning"
                  + (f"; --retry-failed {args.report} only fetches the rest." if args.report else "."), file=sys.stderr)
        elif not to_stdout and partial.is_file():
            print(f"The items of the pages completed so far are in {partial}; "
                  "run the same command with --resume to continue.", file=sys.stderr)
        if args.report:
            print(f"Wrote {args.report} (run report, status: interrupted)", file=sys.stderr)
        raise

    stats = result.stats
    listing = [page for page in result.pages if page.outcome == "ok" and page.kind == "page"]
    resumed = f" ({result.resumed_items} of them from the interrupted run)" if result.resumed_items else ""
    say(f"Done: {result.item_count} item(s){resumed} from {len(listing)} page(s) in {result.duration:.2f}s")
    if recipe.detail:
        say(f"  detail pages: {len(result.fetched) - len(listing)}, "
            f"items kept without detail fields: {len(result.detail_problems)}")
    revalidated = f" ({stats.revalidated} revalidated)" if stats.revalidated else ""
    say(f"  requests: {stats.requests} page + {stats.robots_requests} robots.txt, "
        f"cache hits: {stats.cache_hits}{revalidated}, retries: {stats.retries}")
    say(f"  blocked by robots.txt: {len(result.blocked)}, errors: {len(result.errors)}, "
        f"items dropped (missing required field): {result.dropped}")
    if result.pages_left_out:
        say(f"  stopped at request.max_total_pages ({result.page_limit}): {result.pages_left_out} URL(s) were not "
            "fetched; raise the limit or use --max-total-pages to get them")
    if result.retry is not None and result.retry["unfinished_pages"]:
        left = result.retry["unfinished_pages"]
        say(f"  note     {len(left)} listing page(s) could not be fetched again, nor the pages behind them:")
        for reason, number in Counter(entry["reason"] for entry in left).items():
            say(f"             {number}: {reason}")
        say("           The report (--report) still names them, for another --retry-failed")
    if result.retry is not None and result.retry["unfinished"]:
        left = result.retry["unfinished"]
        say(f"  note     {len(left)} failed detail page(s) could not be fetched again:")
        for reason, number in Counter(entry["reason"] for entry in left).items():
            say(f"             {number}: {reason}")
        say("           The report (--report) still names them, for another --retry-failed. If their items have left "
            "the listing page, run the recipe itself")
    if to_stdout:
        say(f"Wrote the items to standard output ({recipe.output.format})")
    elif result.output_path is None and retry is not None and not retry.chains:
        say(f"Nothing to retry: {args.retry_failed} names no failed page, so {recipe.output.path} was not written")
    elif result.output_path is None:
        say(f"No page was fetched, so {recipe.output.path} was not written")
    else:
        say(f"Wrote {result.output_path} ({recipe.output.format})")
    if args.report:
        say(f"Wrote {args.report} (run report)")
    if args.json:
        _print_json(build_report(recipe, result))
    return EXIT_OK if result.ok else EXIT_PAGE_ERRORS


def cmd_serve(args: argparse.Namespace) -> int:
    """Serve a directory on 127.0.0.1 until interrupted (for the bundled example site)."""
    routes = None
    if args.routes:
        try:
            routes = Routes.load(args.routes)
        except ValueError as exc:
            raise ScrapekitError(str(exc)) from exc
    try:
        server = make_server(args.directory, args.port, routes=routes)
    except (OSError, OverflowError) as exc:  # OverflowError: the port is not in 0-65535
        raise ScrapekitError(f"cannot serve {args.directory} on port {args.port}: {exc}") from exc
    extra = f", with {len(routes.rules)} route(s) from {args.routes}" if routes is not None else ""
    print(f"Serving {args.directory} at {base_url(server)} (loopback only{extra}); press Ctrl+C to stop.", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return EXIT_OK


def _seconds(text: str) -> float:
    value = float(text)
    if not 0 < value <= MAX_DEMO_SECONDS:
        raise argparse.ArgumentTypeError(f"must be a number of seconds, more than 0 and at most {MAX_DEMO_SECONDS:g}")
    return value


def cmd_demo_site(args: argparse.Namespace) -> int:
    """Serve the bundled demo site on 127.0.0.1 until it is told to stop; ends with exit code 0.

    Unlike ``serve``, being stopped is the normal end of this command: Ctrl+C,
    SIGTERM (and Ctrl+Break on Windows) and ``--max-seconds`` all close the
    server and return 0, so that a program which starts and stops it sees a
    clean exit.
    """
    try:
        server = make_server(demo_site_dir(), args.port)
    except (OSError, OverflowError) as exc:
        raise ScrapekitError(f"cannot serve the demo site on port {args.port}: {exc}") from exc
    stop = threading.Event()
    previous: dict[int, Any] = {}
    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        number = getattr(signal, name, None)
        if number is not None:
            try:
                previous[number] = signal.signal(number, lambda *_: stop.set())
            except (ValueError, OSError):  # not the main thread (when called as a function), or not supported
                pass
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05},
                              name="scrapekit-demo-site", daemon=True)
    thread.start()
    url = base_url(server)
    try:
        if args.json:
            _print_json({"schema_version": SCHEMA_VERSION, "command": "demo-site", "url": url, "host": LOOPBACK,
                         "port": server.server_address[1], "pid": os.getpid(),
                         "recipe": str(demo_recipe_path()), "site": str(demo_site_dir())})
        limit = f", or after {args.max_seconds:g}s" if args.max_seconds else ""
        print(f"Serving the bundled demo site at {url} (loopback only); press Ctrl+C to stop{limit}.",
              file=sys.stderr if args.json else sys.stdout, flush=True)
        deadline = time.monotonic() + args.max_seconds if args.max_seconds else None
        try:
            # Short waits: on Windows a wait without a timeout cannot be interrupted by Ctrl+C.
            while not stop.wait(0.1):
                if deadline is not None and time.monotonic() >= deadline:
                    break
        except KeyboardInterrupt:
            pass
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        for number, handler in previous.items():
            signal.signal(number, handler)
    print("Stopped the demo site.", file=sys.stderr, flush=True)
    return EXIT_OK


def cmd_demo_recipe(args: argparse.Namespace) -> int:
    """Print the recipe for the bundled demo site, or with ``--path`` where it is installed."""
    path = demo_recipe_path()
    if args.path:
        print(path)
    else:
        sys.stdout.write(path.read_text(encoding="utf-8"))
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    """Create the top-level argument parser."""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("recipe", help="path to a recipe YAML file")
    common.add_argument("--var", action="append", metavar="NAME=VALUE",
                        help="set or override a recipe variable (repeatable)")
    common.add_argument("-v", "--verbose", action="store_true", help="log retries and other details to stderr")

    parser = argparse.ArgumentParser(prog="scrapekit", description="A polite, config-driven web scraping toolkit.")
    parser.add_argument("--version", action="version", version=f"scrapekit {__version__}")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    check = commands.add_parser("check", parents=[common], help="validate a recipe without crawling")
    check.add_argument("--probe", action="store_true",
                       help="also fetch the first page (and one detail page) and show what the selectors match")
    check.add_argument("--json", action="store_true",
                       help="print one JSON object about the recipe (and the probe) to standard output; the usual "
                            "text goes to standard error")
    check.set_defaults(handler=cmd_check)

    run = commands.add_parser("run", parents=[common], help="run a recipe and write the output file")
    run.add_argument("-o", "--output", metavar="PATH",
                     help="override output.path; '-' writes the items to standard output as JSON Lines "
                          "(progress then goes to standard error)")
    run.add_argument("-f", "--format", choices=OUTPUT_FORMATS, help="override output.format")
    run.add_argument("--max-pages", type=int, metavar="N", help="override pagination.max_pages (pages per start URL)")
    run.add_argument("--max-total-pages", type=int, metavar="N",
                     help="override request.max_total_pages (pages of every kind in the whole run)")
    run.add_argument("--no-cache", action="store_true", help="neither read nor write the response cache")
    run.add_argument("--refresh", action="store_true", help="ignore cached responses but store fresh ones")
    run.add_argument("--report", metavar="PATH", help="also write a JSON report about every URL of the run")
    run.add_argument("--resume", action="store_true",
                     help="continue an interrupted run from its partial output (<output>.part) instead of "
                          "starting over")
    run.add_argument("--retry-failed", metavar="REPORT",
                     help="fetch only the pages that failed in the run that wrote this report (a --report or "
                          "--json file of scrapekit 0.4); writes to <output>.retry.<ext> unless -o is given")
    run.add_argument("--json", action="store_true",
                     help="print the run report as one JSON object to standard output; progress goes to "
                          "standard error")
    run.add_argument("-q", "--quiet", action="store_true", help="do not print one line per page")
    run.set_defaults(handler=cmd_run)

    serve = commands.add_parser("serve", help="serve a directory on 127.0.0.1 (for the bundled example site)")
    serve.add_argument("directory", help="directory to serve, e.g. examples/site")
    serve.add_argument("--port", type=int, default=8765, help="port to listen on (default: 8765)")
    serve.add_argument("--routes", metavar="FILE",
                       help="a JSON file of path -> behaviour (redirect, status, fail_first, delay, headers) for "
                            "pages that should not be plain files")
    serve.set_defaults(handler=cmd_serve, verbose=False)

    demo_site = commands.add_parser("demo-site", help="serve the demo site bundled with scrapekit on 127.0.0.1")
    demo_site.add_argument("--port", type=int, default=8765,
                           help="port to listen on (default: 8765; 0 picks a free one). The address is always "
                                "127.0.0.1 and cannot be changed")
    demo_site.add_argument("--json", action="store_true",
                           help="when the site is ready, print one JSON object with its URL, port and the path of "
                                "the demo recipe to standard output")
    demo_site.add_argument("--max-seconds", type=_seconds, metavar="N",
                           help="stop by itself after N seconds (exit code 0)")
    demo_site.set_defaults(handler=cmd_demo_site, verbose=False)

    demo_recipe = commands.add_parser("demo-recipe", help="print the recipe that scrapes the bundled demo site")
    demo_recipe.add_argument("--path", action="store_true",
                             help="print the path of the installed recipe file instead of its text")
    demo_recipe.set_defaults(handler=cmd_demo_recipe, verbose=False)
    return parser


def _drop_stdout() -> None:
    """Point standard output at nothing, so that the interpreter does not fail again when it flushes on exit."""
    try:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    except (OSError, ValueError, AttributeError):  # not a real file (a test, an embedding program)
        pass


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for the ``scrapekit`` console script. Returns the exit code."""
    args = build_parser().parse_args(argv)
    for stream in (sys.stdout, sys.stderr):  # a title the console cannot show must not end the run
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="backslashreplace")
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
        force=True,
    )
    if not args.verbose:
        logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        code = int(args.handler(args))
        sys.stdout.flush()
        return code
    except BrokenPipeError:  # the program reading our output has gone; say so once, not once per buffer
        _drop_stdout()
        print("error: cannot write to standard output: the reader closed it", file=sys.stderr)
        return EXIT_USAGE
    except ScrapekitError as exc:
        if isinstance(exc.__cause__, BrokenPipeError):
            _drop_stdout()
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return EXIT_INTERRUPTED


if __name__ == "__main__":
    sys.exit(main())
