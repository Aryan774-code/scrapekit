"""Command-line interface: ``scrapekit check | run | serve``."""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import logging
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from scrapekit import __version__
from scrapekit.cache import DiskCache
from scrapekit.detail import DetailFollower
from scrapekit.devserver import Routes, base_url, make_server
from scrapekit.engine import run_recipe, seed_urls
from scrapekit.errors import FetchError, PageLimitReached, RobotsDisallowed, ScrapekitError
from scrapekit.extract import extract_rows, find_next_url, parse_html
from scrapekit.fetcher import Fetcher
from scrapekit.recipe import MAX_PAGES, MAX_TOTAL_PAGES, OUTPUT_FORMATS, FieldSpec, Recipe, load_recipe
from scrapekit.robots import product_token
from scrapekit.urls import normalize_url
from scrapekit.writers import part_path_for

EXIT_OK = 0
EXIT_PAGE_ERRORS = 1
EXIT_USAGE = 2
EXIT_INTERRUPTED = 130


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


def _print_fields(specs: Sequence[FieldSpec], element: str) -> None:
    width = max(len(spec.name) for spec in specs)
    for spec in specs:
        print(f"    {spec.name:<{width}}  {_describe_field(spec, element)}")


def _print_recipe(recipe: Recipe, path: str) -> None:
    request, cache = recipe.request, recipe.cache
    print(f"OK: {recipe.name} ({path})")
    print(f"  start URLs:  {len(recipe.start_urls)}")
    for url in recipe.start_urls:
        print(f"    {url}")
    for sitemap in recipe.sitemaps:
        only = f"only URLs matching '{sitemap.match}', " if sitemap.match else ""
        print(f"  sitemap:     the sitemaps named in the robots.txt of {sitemap.site} "
              f"({only}at most {sitemap.limit} URL(s))")
    print(f"  user agent:  {recipe.user_agent}")
    if not product_token(recipe.user_agent):
        print("  warning:     user_agent has no product token (it should start with a name made of letters, '-' or "
              "'_', like 'my-bot/1.0'), so only the 'User-agent: *' rules of robots.txt can apply to it")
    print(f"  politeness:  {request.rate_limit:g} request(s)/s per host, concurrency {request.concurrency}, "
          f"{request.retries} retries (backoff {request.backoff:g}s), timeout {request.timeout:g}s")
    print(f"  page limit:  {request.max_total_pages} page(s) per run, of every kind")
    if cache.enabled:
        ttl = "no expiry" if cache.ttl is None else f"ttl {cache.ttl:g}s"
        print(f"  cache:       {cache.dir} ({ttl})")
    else:
        print("  cache:       disabled")
    if request.max_bytes is not None:
        print(f"  size limit:  {request.max_bytes} bytes per page")
    print(f"  items:       {recipe.item_selector}")
    _print_fields(recipe.fields, "(item element)")
    if recipe.detail:
        detail = recipe.detail
        print(f"  detail:      follow {detail.link or '(item element)'} @{detail.attr}, "
              f"read {detail.selector or 'the whole page'}")
        _print_fields(detail.fields, "(detail element)")
    pagination = recipe.pagination
    if pagination.next:
        print(f"  pagination:  follow '{pagination.next}', at most {pagination.max_pages} page(s) per start URL")
    elif pagination.template:
        end = f"to {pagination.stop}" if pagination.stop is not None else "until a page has no items"
        step = f" in steps of {pagination.step}" if pagination.step != 1 else ""
        print(f"  pagination:  '{pagination.template}' from {pagination.start} {end}{step}, "
              f"at most {pagination.max_pages} page(s) per start URL")
        if recipe.start_urls:
            print(f"    first page: {pagination.template_url(recipe.start_urls[0], 0)}")
    else:
        print("  pagination:  none")
    print(f"  output:      {recipe.output.path} ({recipe.output.format})")


async def _probe(recipe: Recipe) -> int:
    """Fetch the first page (and the first item's detail page) and report what the selectors match."""
    pagination = recipe.pagination
    cache = DiskCache(recipe.cache.dir, ttl=recipe.cache.ttl) if recipe.cache.enabled else None
    async with Fetcher(user_agent=recipe.user_agent, request=recipe.request, cache=cache,
                       allowed_hosts=recipe.allowed_hosts) as fetcher:
        start_url = recipe.start_urls[0] if recipe.start_urls else None
        if start_url is None:  # a recipe that only has sitemap entries: read them to find a first page
            seeds, _ = await seed_urls(fetcher, recipe, lambda line: print(f"  probe:     {line}"))
            if not seeds:
                print("  probe:       the sitemaps gave no start URL")
                return EXIT_PAGE_ERRORS
            start_url = seeds[0]
        url = pagination.template_url(start_url, 0) or normalize_url(start_url)
        try:
            page = await fetcher.fetch(url)
        except RobotsDisallowed as exc:
            print(f"  probe:       {url} is {exc.reason}")
            return EXIT_PAGE_ERRORS
        except PageLimitReached as exc:  # only possible when sitemap files used the whole limit up
            print(f"  probe:       {url} was {exc.reason}")
            return EXIT_PAGE_ERRORS
        except FetchError as exc:
            print(f"  probe:       {url} failed: {exc.reason}")
            return EXIT_PAGE_ERRORS
        soup = parse_html(page.text)
        rows, dropped = extract_rows(soup, recipe, page.url)
        source = "cache" if page.from_cache else f"HTTP {page.status}"
        print(f"  probe:       {page.url} [{source}]: {len(rows)} item(s) matched, {dropped} dropped")
        if rows:
            item = rows[0].item
            if recipe.detail:
                batch = await DetailFollower(fetcher, recipe, recipe.detail, lambda line: None).complete(
                    rows[:1], page.url)
                for detail_page in batch.pages:
                    print(f"    detail:     {detail_page.url} [{detail_page.outcome}]")
                for problem in batch.problems:
                    print(f"    no detail fields: {problem.reason}")
                if batch.dropped:
                    print("    dropped: a required detail field has no value")
                item = batch.items[0] if batch.items else item
            print(f"    first item: {json.dumps(item, ensure_ascii=False)}")
        if pagination.next or pagination.template:
            following = (pagination.template_url(start_url, 1) if pagination.template
                         else find_next_url(soup, pagination.next, page.url))
            print(f"    next page:  {following or 'not found'}")
    return EXIT_OK if rows else EXIT_PAGE_ERRORS


def cmd_check(args: argparse.Namespace) -> int:
    """Validate a recipe; with ``--probe`` also test it against the first page."""
    recipe = load_recipe(args.recipe, parse_vars(args.var))
    _print_recipe(recipe, args.recipe)
    if args.probe:
        return asyncio.run(_probe(recipe))
    return EXIT_OK


def cmd_run(args: argparse.Namespace) -> int:
    """Run a recipe and write its output file."""
    recipe = load_recipe(args.recipe, parse_vars(args.var))
    if args.output or args.format:
        output = recipe.output
        path = args.output or output.path
        output_format = args.format or output.format
        if args.output and not args.format:  # follow the extension of an overridden path when it is a known one
            suffix = path.rsplit(".", 1)[-1].lower() if "." in path else ""
            output_format = suffix if suffix in OUTPUT_FORMATS else output_format
        recipe = replace(recipe, output=replace(output, path=path, format=output_format))
    if args.max_pages is not None:
        if not 1 <= args.max_pages <= MAX_PAGES:
            raise ScrapekitError(f"--max-pages must be between 1 and {MAX_PAGES}")
        recipe = replace(recipe, pagination=replace(recipe.pagination, max_pages=args.max_pages))
    if args.max_total_pages is not None:
        if not 1 <= args.max_total_pages <= MAX_TOTAL_PAGES:
            raise ScrapekitError(f"--max-total-pages must be between 1 and {MAX_TOTAL_PAGES}")
        recipe = replace(recipe, request=replace(recipe.request, max_total_pages=args.max_total_pages))

    count = len(recipe.start_urls)
    sitemaps = f" + {len(recipe.sitemaps)} sitemap source{'s' if len(recipe.sitemaps) != 1 else ''}"
    print(f"Recipe: {recipe.name} ({count} start URL{'s' if count != 1 else ''}"
          f"{sitemaps if recipe.sitemaps else ''}, {recipe.request.rate_limit:g} request(s)/s per host)")
    try:
        result = run_recipe(recipe, use_cache=not args.no_cache, refresh=args.refresh,
                            report=None if args.quiet else print, report_path=args.report,
                            resume=args.resume, keep_items=False)
    except KeyboardInterrupt:
        partial = part_path_for(Path(recipe.output.path))
        if partial.is_file():
            print(f"The items of the pages completed so far are in {partial}; "
                  "run the same command with --resume to continue.", file=sys.stderr)
        if args.report:
            print(f"Wrote {args.report} (run report, status: interrupted)", file=sys.stderr)
        raise

    stats = result.stats
    listing = [page for page in result.pages if page.outcome == "ok" and page.kind == "page"]
    resumed = f" ({result.resumed_items} of them from the interrupted run)" if result.resumed_items else ""
    print(f"Done: {result.item_count} item(s){resumed} from {len(listing)} page(s) in {result.duration:.2f}s")
    if recipe.detail:
        print(f"  detail pages: {len(result.fetched) - len(listing)}, "
              f"items kept without detail fields: {len(result.detail_problems)}")
    revalidated = f" ({stats.revalidated} revalidated)" if stats.revalidated else ""
    print(f"  requests: {stats.requests} page + {stats.robots_requests} robots.txt, "
          f"cache hits: {stats.cache_hits}{revalidated}, retries: {stats.retries}")
    print(f"  blocked by robots.txt: {len(result.blocked)}, errors: {len(result.errors)}, "
          f"items dropped (missing required field): {result.dropped}")
    if result.pages_left_out:
        print(f"  stopped at request.max_total_pages ({result.page_limit}): {result.pages_left_out} URL(s) were not "
              "fetched; raise the limit or use --max-total-pages to get them")
    if result.output_path is None:
        print(f"No page was fetched, so {recipe.output.path} was not written")
    else:
        print(f"Wrote {result.output_path} ({recipe.output.format})")
    if args.report:
        print(f"Wrote {args.report} (run report)")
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
    check.set_defaults(handler=cmd_check)

    run = commands.add_parser("run", parents=[common], help="run a recipe and write the output file")
    run.add_argument("-o", "--output", metavar="PATH", help="override output.path")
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
    run.add_argument("-q", "--quiet", action="store_true", help="do not print one line per page")
    run.set_defaults(handler=cmd_run)

    serve = commands.add_parser("serve", help="serve a directory on 127.0.0.1 (for the bundled example site)")
    serve.add_argument("directory", help="directory to serve, e.g. examples/site")
    serve.add_argument("--port", type=int, default=8765, help="port to listen on (default: 8765)")
    serve.add_argument("--routes", metavar="FILE",
                       help="a JSON file of path -> behaviour (redirect, status, fail_first, delay, headers) for "
                            "pages that should not be plain files")
    serve.set_defaults(handler=cmd_serve, verbose=False)
    return parser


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
        return int(args.handler(args))
    except ScrapekitError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return EXIT_INTERRUPTED


if __name__ == "__main__":
    sys.exit(main())
