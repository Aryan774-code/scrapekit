"""The crawl loop: start URLs -> pages -> items -> output file.

Each start URL begins a chain: fetch the page, extract items (and read their
detail pages, if the recipe asks for it), go to the next page, repeat until
there is no next page or ``max_pages`` is reached. The next page is found by a
"next" link or by counting up a URL template.

Chains run concurrently; the fetcher's semaphore and per-host rate limiter
bound the load regardless of how many chains there are.

Items leave the crawl page by page. The chain of the first start URL hands
each finished page straight to the output; the chains behind it queue their
pages until every chain before them is done. The output is therefore always
in start-URL order, and what has been written is always a prefix of the final
file, which is what makes an interrupted run resumable.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from scrapekit.cache import DiskCache
from scrapekit.detail import DetailFollower
from scrapekit.errors import FetchError, PageLimitReached, RobotsDisallowed, ScrapekitError
from scrapekit.extract import extract_rows, find_next_url, parse_html
from scrapekit.fetcher import Fetcher
from scrapekit.recipe import Recipe
from scrapekit.report import write_report
from scrapekit.results import CrawlResult, DetailProblem, PageResult
from scrapekit.sitemap import sitemap_urls
from scrapekit.urls import host_of, normalize_url
from scrapekit.writers import ChainProgress, ItemStream, ResumePoint

logger = logging.getLogger(__name__)

Reporter = Callable[[str], None]

#: Answers that mean "there is no such page" when counting up a URL template.
END_STATUSES = frozenset({404, 410})


@dataclass
class _Batch:
    """What one step of a chain produced: usually one listing page with its detail pages."""

    pages: list[PageResult] = field(default_factory=list)
    items: list[dict[str, Any]] = field(default_factory=list)
    dropped: int = 0
    problems: list[DetailProblem] = field(default_factory=list)  # item_index counts within this batch
    progress: ChainProgress | None = None  # where the chain stands after this page; None for a page without items
    visited: tuple[str, ...] = ()


class _Collector:
    """Puts the batches of concurrently running chains into the result in start-URL order."""

    def __init__(self, result: CrawlResult, stream: ItemStream | None, keep_items: bool,
                 finished: set[int]) -> None:
        self._result = result
        self._stream = stream
        self._keep_items = keep_items
        self._finished = set(finished)  # chains that will not add anything more
        self._noted = set(finished)  # ... and whose end is already in the journal
        self._waiting: dict[int, list[_Batch]] = {}
        self._front = 0  # the first chain that is not finished; only its batches go straight out
        self._advance()

    def add(self, chain: int, batch: _Batch) -> None:
        if chain == self._front:
            self._apply(chain, batch)
        else:
            self._waiting.setdefault(chain, []).append(batch)

    def finish(self, chain: int) -> None:
        self._finished.add(chain)
        self._advance()

    def _advance(self) -> None:
        while self._front in self._finished:
            if self._stream is not None and self._front not in self._noted:
                self._stream.finish_chain(self._front)
            self._front += 1
            for batch in self._waiting.pop(self._front, ()):
                self._apply(self._front, batch)

    def _apply(self, chain: int, batch: _Batch) -> None:
        result = self._result
        offset = result.item_count
        result.detail_problems.extend(replace(problem, item_index=problem.item_index + offset)
                                      for problem in batch.problems)
        result.pages.extend(batch.pages)
        result.dropped += batch.dropped
        result.item_count += len(batch.items)
        if self._keep_items:
            result.items.extend(batch.items)
        if self._stream is not None and batch.progress is not None:
            self._stream.write_page(chain, batch.items, visited=batch.visited, next_url=batch.progress.next_url,
                                    index=batch.progress.index, previous_hash=batch.progress.previous_hash)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def recipe_fingerprint(recipe: Recipe) -> str:
    """A digest of everything that decides which items a recipe gives and how they are written.

    An interrupted run may only be resumed with the same fingerprint. Request
    settings, the cache and the output path are not part of it.
    """
    relevant = {
        "start_urls": recipe.start_urls,
        "sitemaps": [asdict(spec) for spec in recipe.sitemaps],
        "allowed_hosts": sorted(recipe.allowed_hosts),
        "item_selector": recipe.item_selector,
        "fields": [asdict(spec) for spec in recipe.fields],
        "detail": asdict(recipe.detail) if recipe.detail else None,
        "pagination": asdict(recipe.pagination),
        "output": [recipe.output.format, recipe.output.include_source, recipe.output.escape_formulas],
    }
    return _digest(json.dumps(relevant, sort_keys=True, default=str))


async def seed_urls(fetcher: Fetcher, recipe: Recipe, say: Reporter) -> tuple[list[str], list[PageResult]]:
    """Return the start URLs of a crawl: the literal ones, then those found in sitemaps."""
    seeds = list(recipe.start_urls)
    known = set(seeds)  # a sitemap can list 100000 URLs; looking each one up in a list would take minutes
    pages: list[PageResult] = []
    for spec in recipe.sitemaps:
        found, sitemap_pages = await sitemap_urls(fetcher, spec, recipe.allowed_hosts, say)
        for url in found:
            if url not in known:
                known.add(url)
                seeds.append(url)
        pages.extend(sitemap_pages)
    return seeds, pages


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
    result = CrawlResult()
    await _crawl(recipe, result, use_cache=use_cache, refresh=refresh, client=client, report=report)
    return result


async def _crawl(
    recipe: Recipe,
    result: CrawlResult,
    *,
    use_cache: bool = True,
    refresh: bool = False,
    client: httpx.AsyncClient | None = None,
    report: Reporter | None = None,
    stream: ItemStream | None = None,
    resume: ResumePoint | None = None,
    keep_items: bool = True,
) -> None:
    """Fill ``result`` while crawling, so that it is usable even when the crawl is interrupted.

    With a ``stream``, the items of every page are written as soon as the page
    is complete. ``resume`` continues the chains where the journal of an
    interrupted run left them.
    """
    say = report or (lambda line: None)
    cache = None
    if recipe.cache.enabled and use_cache:
        cache = DiskCache(recipe.cache.dir, ttl=recipe.cache.ttl)

    result.started_at = datetime.now(UTC)
    visited: set[str] = set(resume.visited) if resume else set()
    started = time.monotonic()

    try:
        async with Fetcher(user_agent=recipe.user_agent, request=recipe.request, cache=cache, refresh=refresh,
                           allowed_hosts=recipe.allowed_hosts, client=client) as fetcher:
            result.stats = fetcher.stats
            result.urls = fetcher.log
            result.page_limit = fetcher.max_pages
            if resume is not None:  # the pages of the interrupted run are part of this run's total
                fetcher.pages = resume.pages

            if resume is not None:
                seeds, chains = resume.seeds, resume.chains
                result.item_count = result.resumed_items = resume.items
            else:
                seeds, sitemap_pages = await seed_urls(fetcher, recipe, say)
                chains = [ChainProgress() for _ in seeds]
                result.pages.extend(sitemap_pages)
                if stream is not None:
                    stream.start(recipe_fingerprint(recipe), seeds)

            collector = _Collector(result, stream, keep_items,
                                   {index for index, chain in enumerate(chains) if chain.done})
            follower = DetailFollower(fetcher, recipe, recipe.detail, say) if recipe.detail else None
            pagination = recipe.pagination

            async def follow_chain(number: int, start_url: str, progress: ChainProgress) -> None:
                def stop(url: str, outcome: str, reason: str, *, label: str | None = None,
                         logged_as: str = "") -> None:
                    collector.add(number, _Batch(pages=[PageResult(url, outcome, detail=reason)]))
                    if outcome in ("skipped", "end"):  # the fetcher does not know about these decisions
                        fetcher.note(logged_as or url, "page", outcome, reason)
                    say(f"  {outcome:<7}  {url}  [{label or reason}]")

                url: str | None
                if progress.index:  # resumed: carry on after the last page that was written
                    url = progress.next_url
                elif pagination.template:
                    url = pagination.template_url(start_url, 0)
                else:
                    url = normalize_url(start_url)
                previous_hash = progress.previous_hash
                for index in range(progress.index, pagination.max_pages):
                    if url is None or url in visited:
                        break
                    visited.add(url)
                    if host_of(url) not in recipe.allowed_hosts:
                        stop(url, "skipped", "host not in allowed_hosts")
                        break
                    try:
                        page = await fetcher.fetch(url)
                    except PageLimitReached:
                        # No entry per URL: thousands of start URLs may end here, and the limit is there to
                        # keep the bookkeeping small. Fetcher.left_out counts them.
                        break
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
                    text_hash = _digest(page.text)
                    if text_hash == previous_hash:  # a site that repeats a page, under a counted or a new address
                        stop(url, "end", "same content as the previous page, taken as the end of the list",
                             logged_as=page.url)
                        break
                    previous_hash = text_hash

                    soup = parse_html(page.text)
                    rows, dropped = extract_rows(soup, recipe, page.url)
                    matched = len(rows) + dropped
                    batch = _Batch(pages=[PageResult(page.url, "ok", items=len(rows), from_cache=page.from_cache)],
                                   dropped=dropped, visited=tuple(dict.fromkeys((url, page.url))))
                    if page.record is not None:
                        page.record.items = len(rows)
                    source = "cache" if page.from_cache else str(page.status)
                    say(f"  fetched  {page.url}  [{source}, {len(rows)} item(s)]")
                    if follower is None:
                        batch.items = [row.item for row in rows]
                    else:
                        details = await follower.complete(rows, page.url)
                        batch.items, batch.problems = details.items, details.problems
                        batch.pages.extend(details.pages)
                        batch.dropped += details.dropped

                    if pagination.template:
                        url = pagination.template_url(start_url, index + 1) if matched else None
                    else:
                        url = find_next_url(soup, pagination.next, page.url)
                    batch.progress = ChainProgress(index=index + 1, next_url=url, previous_hash=previous_hash)
                    collector.add(number, batch)
                else:
                    if url is not None:
                        logger.info("stopped at pagination.max_pages=%d; next would be %s", pagination.max_pages, url)

            async def run_chain(number: int, start_url: str, progress: ChainProgress) -> None:
                await follow_chain(number, start_url, progress)
                collector.finish(number)  # not reached when the crawl is cancelled: the chain stays resumable

            await asyncio.gather(*(run_chain(number, url, progress)
                                   for number, (url, progress) in enumerate(zip(seeds, chains))
                                   if not progress.done))
            result.pages_left_out = fetcher.left_out
            if fetcher.left_out:
                say(f"  limit    request.max_total_pages ({fetcher.max_pages}) reached; "
                    f"{fetcher.left_out} URL(s) were not fetched")
    finally:
        result.duration = time.monotonic() - started


def output_fieldnames(recipe: Recipe) -> list[str]:
    """Column names for the output file."""
    names = recipe.field_names
    if recipe.output.include_source:
        names = [*names, "source_url"]
    return names


def _check_writable(path: Path) -> None:
    """Fail before the crawl, not after it, when a file obviously cannot be written."""
    if "\0" in str(path):  # pathlib and open() answer this one with a ValueError, at different moments
        raise ScrapekitError(f"cannot write {str(path)!r}: the path contains a null byte")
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
    resume: bool = False,
    keep_items: bool = True,
) -> CrawlResult:
    """Synchronous entry point: crawl and write the output file page by page.

    Items go to ``<output>.part`` while the crawl runs, and that file replaces
    the output in one step when the crawl ends. When not a single page could
    be fetched, no output is written and an existing file is left as it is.

    If the crawl is interrupted (Ctrl+C, a crash), the exception is passed on.
    The output of an earlier run is untouched, the part file holds the items
    of every completed page, and the report (if asked for) is written with
    ``"status": "interrupted"``. ``resume=True`` continues such a run instead
    of starting over; the recipe must not have changed in between.

    ``report_path`` additionally writes a JSON report about every URL (see
    :mod:`scrapekit.report`); ``report`` is the per-page progress callback.
    ``keep_items=False`` leaves ``CrawlResult.items`` empty, so that a large
    crawl does not hold every item in memory; ``item_count`` is still set.
    """
    say = report or (lambda line: None)
    path = Path(recipe.output.path)
    _check_writable(path)
    if report_path is not None:
        report_path = Path(report_path)
        _check_writable(report_path)
        if report_path.resolve() == path.resolve():
            raise ScrapekitError(f"the report and the output cannot both be written to {path}")
    stream = ItemStream(path, recipe.output.format, output_fieldnames(recipe),
                        escape_formulas=recipe.output.escape_formulas)
    point: ResumePoint | None = None
    try:
        if resume:
            try:
                point = stream.resume(recipe_fingerprint(recipe))
            except ValueError as exc:
                raise ScrapekitError(f"cannot resume {stream.part_path}: {exc}; run without --resume to start "
                                     "over") from exc
            if point is None:
                say(f"  note     nothing to resume for {path}; starting from the beginning")
            else:
                say(f"  resumed  {stream.part_path}  [{point.items} item(s) from the interrupted run]")
        elif stream.has_leftovers():
            say(f"  note     starting over; {stream.part_path} from an interrupted run is replaced "
                "(use --resume to continue it)")
        if point is None:
            stream.check_writable()
    except OSError as exc:
        raise ScrapekitError(f"cannot write {exc.filename or stream.part_path}: {exc.strerror or exc}") from exc

    result = CrawlResult()
    try:
        asyncio.run(_crawl(recipe, result, use_cache=use_cache, refresh=refresh, report=report, stream=stream,
                           resume=point, keep_items=keep_items))
    except BaseException as exc:  # Ctrl+C included: keep what was written and say so in the report
        stream.close()
        result.interrupted = True
        if stream.has_leftovers():
            result.partial_path = stream.part_path
        else:  # stopped before anything was written: there is nothing to continue from
            stream.discard()
        if report_path is not None:
            try:
                write_report(recipe, result, report_path)
            except OSError:
                logger.warning("could not write the report to %s", report_path)
        if isinstance(exc, OSError):
            raise ScrapekitError(f"cannot write {exc.filename or path}: {exc.strerror or exc}") from exc
        raise
    try:
        if result.fetched or result.resumed_items:
            result.output_path = stream.commit()
        else:  # keep the output of an earlier run: the site may just be down
            stream.discard()
        if report_path is not None:
            write_report(recipe, result, report_path)
    except OSError as exc:
        raise ScrapekitError(f"cannot write {exc.filename or path}: {exc.strerror or exc}") from exc
    return result
