"""Command-line interface: ``scrapekit check | run | serve``."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from scrapekit import __version__
from scrapekit.cache import DiskCache
from scrapekit.devserver import base_url, make_server
from scrapekit.engine import run_recipe
from scrapekit.errors import FetchError, RobotsDisallowed, ScrapekitError
from scrapekit.extract import extract_items, find_next_url, parse_html
from scrapekit.fetcher import Fetcher
from scrapekit.recipe import OUTPUT_FORMATS, Recipe, load_recipe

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


def _describe_field(spec: Any) -> str:
    parts = [spec.selector or "(item element)"]
    if spec.attr:
        parts.append(f"@{spec.attr}")
    extras = [spec.type] if spec.type != "str" else []
    extras += [flag for flag in ("many", "required", "absolute") if getattr(spec, flag)]
    if spec.regex:
        extras.append("regex")
    return " ".join(parts) + (f"  ({', '.join(extras)})" if extras else "")


def _print_recipe(recipe: Recipe, path: str) -> None:
    request, cache = recipe.request, recipe.cache
    print(f"OK: {recipe.name} ({path})")
    print(f"  start URLs:  {len(recipe.start_urls)}")
    for url in recipe.start_urls:
        print(f"    {url}")
    print(f"  user agent:  {recipe.user_agent}")
    print(f"  politeness:  {request.rate_limit:g} request(s)/s per host, concurrency {request.concurrency}, "
          f"{request.retries} retries (backoff {request.backoff:g}s), timeout {request.timeout:g}s")
    if cache.enabled:
        ttl = "no expiry" if cache.ttl is None else f"ttl {cache.ttl:g}s"
        print(f"  cache:       {cache.dir} ({ttl})")
    else:
        print("  cache:       disabled")
    print(f"  items:       {recipe.item_selector}")
    width = max(len(spec.name) for spec in recipe.fields)
    for spec in recipe.fields:
        print(f"    {spec.name:<{width}}  {_describe_field(spec)}")
    if recipe.pagination.next:
        print(f"  pagination:  follow '{recipe.pagination.next}', at most {recipe.pagination.max_pages} page(s) per start URL")
    else:
        print("  pagination:  none")
    print(f"  output:      {recipe.output.path} ({recipe.output.format})")


async def _probe(recipe: Recipe) -> int:
    """Fetch the first start URL once and report what the selectors match."""
    url = recipe.start_urls[0]
    cache = DiskCache(recipe.cache.dir, ttl=recipe.cache.ttl) if recipe.cache.enabled else None
    async with Fetcher(user_agent=recipe.user_agent, request=recipe.request, cache=cache,
                       allowed_hosts=recipe.allowed_hosts) as fetcher:
        try:
            page = await fetcher.fetch(url)
        except RobotsDisallowed:
            print(f"  probe:       {url} is disallowed by robots.txt")
            return EXIT_PAGE_ERRORS
        except FetchError as exc:
            print(f"  probe:       {url} failed: {exc.reason}")
            return EXIT_PAGE_ERRORS
    soup = parse_html(page.text)
    items, dropped = extract_items(soup, recipe, page.url)
    source = "cache" if page.from_cache else f"HTTP {page.status}"
    print(f"  probe:       {page.url} [{source}]: {len(items)} item(s) matched, {dropped} dropped")
    if items:
        print(f"    first item: {json.dumps(items[0], ensure_ascii=False)}")
    if recipe.pagination.next:
        print(f"    next page:  {find_next_url(soup, recipe.pagination.next, page.url) or 'not found'}")
    return EXIT_OK if items else EXIT_PAGE_ERRORS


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
        if args.max_pages < 1:
            raise ScrapekitError("--max-pages must be at least 1")
        recipe = replace(recipe, pagination=replace(recipe.pagination, max_pages=args.max_pages))

    count = len(recipe.start_urls)
    print(f"Recipe: {recipe.name} ({count} start URL{'s' if count != 1 else ''}, "
          f"{recipe.request.rate_limit:g} request(s)/s per host)")
    result = run_recipe(recipe, use_cache=not args.no_cache, refresh=args.refresh,
                        report=None if args.quiet else print)

    stats = result.stats
    print(f"Done: {len(result.items)} item(s) from {len(result.fetched)} page(s) in {result.duration:.2f}s")
    print(f"  requests: {stats.requests} page + {stats.robots_requests} robots.txt, cache hits: {stats.cache_hits}, "
          f"retries: {stats.retries}")
    print(f"  blocked by robots.txt: {len(result.blocked)}, errors: {len(result.errors)}, "
          f"items dropped (missing required field): {result.dropped}")
    print(f"Wrote {result.output_path} ({recipe.output.format})")
    return EXIT_OK if result.ok else EXIT_PAGE_ERRORS


def cmd_serve(args: argparse.Namespace) -> int:
    """Serve a directory on 127.0.0.1 until interrupted (for the bundled example site)."""
    try:
        server = make_server(args.directory, args.port)
    except OSError as exc:
        raise ScrapekitError(f"cannot serve {args.directory} on port {args.port}: {exc}") from exc
    print(f"Serving {args.directory} at {base_url(server)} (loopback only); press Ctrl+C to stop.", flush=True)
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
                       help="also fetch the first start URL and show what the selectors match")
    check.set_defaults(handler=cmd_check)

    run = commands.add_parser("run", parents=[common], help="run a recipe and write the output file")
    run.add_argument("-o", "--output", metavar="PATH", help="override output.path")
    run.add_argument("-f", "--format", choices=OUTPUT_FORMATS, help="override output.format")
    run.add_argument("--max-pages", type=int, metavar="N", help="override pagination.max_pages")
    run.add_argument("--no-cache", action="store_true", help="neither read nor write the response cache")
    run.add_argument("--refresh", action="store_true", help="ignore cached responses but store fresh ones")
    run.add_argument("-q", "--quiet", action="store_true", help="do not print one line per page")
    run.set_defaults(handler=cmd_run)

    serve = commands.add_parser("serve", help="serve a directory on 127.0.0.1 (for the bundled example site)")
    serve.add_argument("directory", help="directory to serve, e.g. examples/site")
    serve.add_argument("--port", type=int, default=8765, help="port to listen on (default: 8765)")
    serve.set_defaults(handler=cmd_serve, verbose=False)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for the ``scrapekit`` console script. Returns the exit code."""
    args = build_parser().parse_args(argv)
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
