"""The crawl loop: start URLs -> pages -> items -> output file.

Each start URL begins a chain: fetch the page, extract items (and read their
detail pages, if the recipe asks for it), go to the next page, repeat until
there is no next page or ``max_pages`` is reached. The next page is found by a
"next" link or by counting up a URL template.

Chains run concurrently; the fetcher's semaphore and per-host rate limiter
bound the load regardless of how many chains there are.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from scrapekit.cache import DiskCache
from scrapekit.detail import DetailFollower
from scrapekit.errors import FetchError, RobotsDisallowed, ScrapekitError
from scrapekit.extract import extract_rows, find_next_url, parse_html
from scrapekit.fetcher import Fetcher
from scrapekit.recipe import Recipe
from scrapekit.report import write_report
from scrapekit.results import CrawlResult, DetailProblem, PageResult
from scrapekit.urls import host_of, normalize_url
from scrapekit.writers import write_items

logger = logging.getLogger(__name__)

Reporter = Callable[[str], None]

#: Answers that mean "there is no such page" when counting up a URL template.
END_STATUSES = frozenset({404, 410})


@dataclass
class _Chain:
    """What one start URL contributed."""

    items: list[dict[str, Any]] = field(default_factory=list)
    pages: list[PageResult] = field(default_factory=list)
    dropped: int = 0
    problems: list[DetailProblem] = field(default_factory=list)


async def crawl(
    recipe: Recipe,
    *,
    use_cache: bool = True,
    refresh: bool = False,
    client: httpx.AsyncClient | None = None,
    report: Reporter | None = None,
) -> CrawlResult:
    """Crawl according to ``recipe`` and return the extracted items.

    ``use_cache=False`` bypasses the disk cache entirely; ``refresh=True``
    ignores cached entries but stores the fresh responses. ``report`` receives
    one human-readable line per page.
    """
    say = report or (lambda line: None)
    cache = None
    if recipe.cache.enabled and use_cache:
        cache = DiskCache(recipe.cache.dir, ttl=recipe.cache.ttl)

    result = CrawlResult(started_at=datetime.now(UTC))
    visited: set[str] = set()
    started = time.monotonic()

    async with Fetcher(user_agent=recipe.user_agent, request=recipe.request, cache=cache, refresh=refresh,
                       allowed_hosts=recipe.allowed_hosts, client=client) as fetcher:

        follower = DetailFollower(fetcher, recipe, recipe.detail, say) if recipe.detail else None
        pagination = recipe.pagination

        async def follow_chain(start_url: str) -> _Chain:
            chain = _Chain()

            def stop(url: str, outcome: str, reason: str, *, label: str | None = None, logged_as: str = "") -> None:
                chain.pages.append(PageResult(url, outcome, detail=reason))
                if outcome in ("skipped", "end"):  # the fetcher does not know about these decisions
                    fetcher.note(logged_as or url, "page", outcome, reason)
                say(f"  {outcome:<7}  {url}  [{label or reason}]")

            url = pagination.template_url(start_url, 0) if pagination.template else normalize_url(start_url)
            previous_text: str | None = None
            for index in range(pagination.max_pages):
                if url is None or url in visited:
                    break
                visited.add(url)
                if host_of(url) not in recipe.allowed_hosts:
                    stop(url, "skipped", "host not in allowed_hosts")
                    break
                try:
                    page = await fetcher.fetch(url)
                except RobotsDisallowed as exc:
                    stop(url, "blocked", exc.reason, label=exc.label)
                    break
                except FetchError as exc:
                    if pagination.template and pagination.stop is None and index > 0 and exc.status in END_STATUSES:
                        stop(url, "end", f"{exc.reason}, taken as the end of the list", logged_as=exc.url)
                    else:
                        stop(url, "error", exc.reason)
                    break
                if page.url != url and page.url in visited:
                    stop(url, "skipped", f"redirects to {page.url}, which was already visited", logged_as=page.url)
                    break
                visited.add(page.url)
                if pagination.template and page.text == previous_text:
                    stop(url, "end", "same content as the previous page, taken as the end of the list",
                         logged_as=page.url)
                    break
                previous_text = page.text

                soup = parse_html(page.text)
                rows, dropped = extract_rows(soup, recipe, page.url)
                matched = len(rows) + dropped
                chain.pages.append(PageResult(page.url, "ok", items=len(rows), from_cache=page.from_cache))
                if page.record is not None:
                    page.record.items = len(rows)
                source = "cache" if page.from_cache else str(page.status)
                say(f"  fetched  {page.url}  [{source}, {len(rows)} item(s)]")
                chain.dropped += dropped
                if follower is None:
                    chain.items.extend(row.item for row in rows)
                else:
                    batch = await follower.complete(rows, page.url)
                    chain.problems.extend(replace(problem, item_index=problem.item_index + len(chain.items))
                                          for problem in batch.problems)
                    chain.items.extend(batch.items)
                    chain.pages.extend(batch.pages)
                    chain.dropped += batch.dropped

                if pagination.template:
                    url = pagination.template_url(start_url, index + 1) if matched else None
                else:
                    url = find_next_url(soup, pagination.next, page.url)
            else:
                if url is not None:
                    logger.info("stopped at pagination.max_pages=%d; next would be %s", pagination.max_pages, url)
            return chain

        chains = await asyncio.gather(*(follow_chain(url) for url in recipe.start_urls))
        result.stats = fetcher.stats
        result.urls = fetcher.log

    # Chains finish in arbitrary order; assemble the output in start-URL order.
    for chain in chains:
        result.detail_problems.extend(replace(problem, item_index=problem.item_index + len(result.items))
                                      for problem in chain.problems)
        result.items.extend(chain.items)
        result.pages.extend(chain.pages)
        result.dropped += chain.dropped
    result.duration = time.monotonic() - started
    return result


def output_fieldnames(recipe: Recipe) -> list[str]:
    """Column names for the output file."""
    names = recipe.field_names
    if recipe.output.include_source:
        names = [*names, "source_url"]
    return names


def _check_writable(path: Path) -> None:
    """Fail before the crawl, not after it, when a file obviously cannot be written."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ScrapekitError(f"cannot write {path}: {exc.strerror or exc}") from exc
    if path.is_dir():
        raise ScrapekitError(f"cannot write {path}: it is a directory")


def run_recipe(
    recipe: Recipe,
    *,
    use_cache: bool = True,
    refresh: bool = False,
    report: Reporter | None = None,
    report_path: str | Path | None = None,
) -> CrawlResult:
    """Synchronous entry point: crawl, then write the output file.

    When not a single page could be fetched, no output is written and an
    existing file is left as it is.

    ``report_path`` additionally writes a JSON report about every URL (see
    :mod:`scrapekit.report`); ``report`` is the per-page progress callback.
    """
    path = Path(recipe.output.path)
    _check_writable(path)
    if report_path is not None:
        report_path = Path(report_path)
        _check_writable(report_path)
        if report_path.resolve() == path.resolve():
            raise ScrapekitError(f"the report and the output cannot both be written to {path}")
    result = asyncio.run(crawl(recipe, use_cache=use_cache, refresh=refresh, report=report))
    try:
        if result.fetched:  # otherwise keep the output of an earlier run: the site may just be down
            write_items(result.items, output_fieldnames(recipe), path, recipe.output.format,
                        escape_formulas=recipe.output.escape_formulas)
            result.output_path = path
        if report_path is not None:
            write_report(recipe, result, report_path)
    except OSError as exc:
        raise ScrapekitError(f"cannot write {exc.filename or path}: {exc.strerror or exc}") from exc
    return result
