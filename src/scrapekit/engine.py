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
from typing import IO, Any

import httpx

from scrapekit.cache import DiskCache
from scrapekit.detail import DetailFollower
from scrapekit.errors import FetchError, PageLimitReached, RobotsDisallowed, ScrapekitError
from scrapekit.extract import Row, extract_rows, find_next_url, parse_html
from scrapekit.fetcher import NOT_REACHED, NOT_WRITTEN, Fetcher, UrlRecord
from scrapekit.recipe import Recipe
from scrapekit.report import write_report
from scrapekit.results import HOST_NOT_ALLOWED, CrawlResult, DetailProblem, PageResult
from scrapekit.retry import RetryChain, RetryPlan, retry_output_path
from scrapekit.sitemap import sitemap_urls
from scrapekit.urls import host_of, normalize_url
from scrapekit.writers import ChainProgress, HandleStream, ItemStream, ResumePoint, journal_path_for, part_path_for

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
    failed: list[UrlRecord] = field(default_factory=list)  # the requests that failed
    progress: ChainProgress | None = None  # where the chain stands after this page; None for a page without items
    visited: tuple[str, ...] = ()
    record: UrlRecord | None = None  # the log entry of the listing page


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
        self._held: dict[int, UrlRecord] = {}  # log entries of pages that were read and not written yet
        self._failure: _Batch | None = None  # the failed request that ended the chain at the front
        self._advance()

    def expect(self, record: UrlRecord) -> None:
        """Remember a listing page that was read: until its batch is written, its items are in memory only."""
        self._held[id(record)] = record

    def not_written(self) -> list[UrlRecord]:
        """The listing pages that were read, but are not in the output."""
        return list(self._held.values())

    def is_written(self, chain: int) -> bool:
        """True when a chain is finished and everything it gave is in the output."""
        return chain < self._front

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
                failure = self._failure or _Batch()
                self._stream.finish_chain(self._front, failed=failure.failed, visited=failure.visited)
            self._failure = None
            self._front += 1
            for batch in self._waiting.pop(self._front, ()):
                self._apply(self._front, batch)

    def _apply(self, chain: int, batch: _Batch) -> None:
        result = self._result
        offset = result.item_count
        problems = [replace(problem, item_index=problem.item_index + offset) for problem in batch.problems]
        result.detail_problems.extend(problems)
        result.pages.extend(batch.pages)
        result.dropped += batch.dropped
        result.item_count += len(batch.items)
        if self._keep_items:
            result.items.extend(batch.items)
        if batch.progress is None:
            if batch.failed:
                self._failure = batch  # noted together with the end of the chain
        elif self._stream is not None:
            self._stream.write_page(chain, batch.items, visited=batch.visited, next_url=batch.progress.next_url,
                                    index=batch.progress.index, previous_hash=batch.progress.previous_hash,
                                    failed=batch.failed, problems=problems, dropped=batch.dropped)
        if batch.record is not None:
            self._held.pop(id(batch.record), None)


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
    retry: RetryPlan | None = None,
) -> None:
    """Fill ``result`` while crawling, so that it is usable even when the crawl is interrupted.

    With a ``stream``, the items of every page are written as soon as the page
    is complete. ``resume`` continues the chains where the journal of an
    interrupted run left them; what had failed by then is not requested again
    but is part of the result. ``retry`` replaces the start URLs by the pages
    an earlier run failed on (see :mod:`scrapekit.retry`).
    """
    say = report or (lambda line: None)
    cache = None
    if recipe.cache.enabled and use_cache:
        cache = DiskCache(recipe.cache.dir, ttl=recipe.cache.ttl)

    result.started_at = datetime.now(UTC)
    visited: set[str] = set(resume.visited) if resume else set()
    started = time.monotonic()
    plans: list[RetryChain | None] = []
    unfinished: dict[int, dict[str, str]] = {}  # a retry: failed detail pages it has not got to yet, by chain, and why
    cut_off: dict[int, dict[str, Any]] = {}  # a retry: the listing page at which the page limit stopped a chain
    begun: set[int] = set()  # chains that asked for a page
    collector: _Collector | None = None
    completed = False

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
                result.resumed_pages = resume.pages
                result.dropped = resume.dropped
                fetcher.log.extend(resume.failed)
                result.pages.extend(PageResult(record.url, "error", detail=record.detail, kind=record.kind)
                                    for record in resume.failed)
                result.detail_problems.extend(resume.problems)
            elif retry is not None:  # no sitemap is read: the pages to fetch are the ones the report names
                seeds = [plan.url for plan in retry.chains]
                chains = [ChainProgress(index=plan.index) for plan in retry.chains]
                visited.update(retry.fetched)
                if stream is not None:
                    stream.start(_digest(recipe_fingerprint(recipe) + ":retry"), seeds)
            else:
                seeds, sitemap_pages = await seed_urls(fetcher, recipe, say)
                chains = [ChainProgress() for _ in seeds]
                result.pages.extend(sitemap_pages)
                if stream is not None:
                    stream.start(recipe_fingerprint(recipe), seeds,
                                 failed=[record for record in fetcher.log
                                         if record.kind == "sitemap" and record.outcome == "error"])

            plans = list(retry.chains) if retry is not None and resume is None else [None] * len(seeds)
            collector = _Collector(result, stream, keep_items,
                                   {index for index, chain in enumerate(chains) if chain.done})
            follower = DetailFollower(fetcher, recipe, recipe.detail, say) if recipe.detail else None
            if follower is not None and resume is not None:
                follower.recall(resume.problems)
            pagination = recipe.pagination
            for number, chain in enumerate(plans):
                if chain is not None and chain.detail_links is not None:
                    unfinished[number] = dict.fromkeys(sorted(chain.detail_links), NOT_REACHED)

            async def follow_chain(number: int, start_url: str, progress: ChainProgress,
                                   plan: RetryChain | None) -> None:
                begun.add(number)

                def stop(url: str, outcome: str, reason: str, *, label: str | None = None,
                         logged_as: str = "", failed: UrlRecord | None = None) -> None:
                    if number in unfinished:
                        unfinished[number] = dict.fromkeys(unfinished[number], f"the listing page: {reason}")
                        if failed is not None and result.retry is not None:
                            result.retry["listing_errors"].append(failed.url)
                    collector.add(number, _Batch(pages=[PageResult(url, outcome, detail=reason)],
                                                 failed=[failed] if failed else [], visited=(url,)))
                    if outcome in ("skipped", "end"):  # the fetcher does not know about these decisions
                        fetcher.note(logged_as or url, "page", outcome, reason)
                    say(f"  {outcome:<7}  {url}  [{label or reason}]")

                url: str | None
                # A listing page that is only read again for its failed detail pages is not part of any chain:
                # it neither ends one that reaches it, nor is it left out because one already did.
                apart = plan is not None and plan.detail_links is not None
                url = _first_page(recipe, start_url, progress, plan)
                counted_from = _counted_from(recipe, start_url, plan)
                asked_as = plan.requested if plan is not None else None  # of the first page only
                if plan is not None:
                    start_url = plan.start_url
                previous_hash = progress.previous_hash
                for index in range(progress.index, pagination.max_pages):
                    if url is None or (url in visited and not apart):
                        break
                    if not apart:
                        visited.add(url)
                    if host_of(url) not in recipe.allowed_hosts:
                        stop(url, "skipped", HOST_NOT_ALLOWED)
                        break
                    try:
                        page = await fetcher.fetch(url, asked_as=asked_as, start_url=counted_from)
                    except PageLimitReached as exc:
                        if number in unfinished:
                            unfinished[number] = dict.fromkeys(unfinished[number], f"the listing page: {exc.reason}")
                        elif plan is not None:
                            cut_off[number] = {"url": url, "requested": asked_as, "start_url": counted_from,
                                               "reason": exc.reason}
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
                            stop(url, "error", exc.reason, failed=exc.record)
                        break
                    if page.url != url and page.url in visited and not apart:
                        stop(url, "skipped", f"redirects to {page.url}, which was already visited", logged_as=page.url)
                        break
                    if not apart:
                        visited.add(page.url)
                    text_hash = _digest(page.text)
                    if text_hash == previous_hash:  # a site that repeats a page, under a counted or a new address
                        stop(url, "end", "same content as the previous page, taken as the end of the list",
                             logged_as=page.url)
                        break
                    previous_hash = text_hash
                    asked_as = None
                    if page.record is not None and not apart:
                        collector.expect(page.record)

                    soup = parse_html(page.text)
                    rows, dropped = extract_rows(soup, recipe, page.url)
                    if plan is not None and plan.detail_links is not None:
                        rows, dropped = [row for row in rows if _link_of(row) in plan.detail_links], 0
                        unfinished[number] = dict.fromkeys(unfinished[number], "no item on the listing page links to it")
                    matched = len(rows) + dropped
                    batch = _Batch(pages=[PageResult(page.url, "ok", items=len(rows), from_cache=page.from_cache)],
                                   dropped=dropped, visited=tuple(dict.fromkeys((url, page.url))),
                                   record=page.record)
                    if page.record is not None:
                        page.record.items = len(rows)
                    source = "cache" if page.from_cache else str(page.status)
                    say(f"  fetched  {page.url}  [{source}, {len(rows)} item(s)]")
                    if follower is None:
                        batch.items = [row.item for row in rows]
                    else:
                        details = await follower.complete(rows, page.url)
                        batch.items, batch.problems, batch.failed = details.items, details.problems, details.failed
                        batch.pages.extend(details.pages)
                        batch.dropped += details.dropped
                        if number in unfinished:
                            limited = {problem.url: problem.reason for problem in details.problems
                                       if problem.outcome == "skipped"}
                            for row in rows:
                                link = _link_of(row)
                                if link is not None and row.link in limited:
                                    unfinished[number][link] = limited[row.link]
                                elif link is not None:
                                    unfinished[number].pop(link, None)

                    if plan is not None and not plan.follow:
                        url = None
                    elif pagination.template:
                        url = pagination.template_url(start_url, index + 1) if matched else None
                    else:
                        url = find_next_url(soup, pagination.next, page.url)
                    batch.progress = ChainProgress(index=index + 1, next_url=url, previous_hash=previous_hash)
                    collector.add(number, batch)
                else:
                    if url is not None:
                        logger.info("stopped at pagination.max_pages=%d; next would be %s", pagination.max_pages, url)

            async def run_chain(number: int, start_url: str, progress: ChainProgress,
                                plan: RetryChain | None) -> None:
                await follow_chain(number, start_url, progress, plan)
                collector.finish(number)  # not reached when the crawl is cancelled: the chain stays resumable

            await asyncio.gather(*(run_chain(number, url, progress, plan)
                                   for number, (url, progress, plan) in enumerate(zip(seeds, chains, plans))
                                   if not progress.done))
            completed = True
            result.pages_left_out = fetcher.left_out
            if fetcher.left_out:
                say(f"  limit    request.max_total_pages ({fetcher.max_pages}) reached; "
                    f"{fetcher.left_out} URL(s) were not fetched")
    finally:
        if not completed and collector is not None:
            _note_interruption(recipe, result, collector, begun, unfinished,
                               list(enumerate(zip(seeds, chains, plans))))
        if retry is not None and result.retry is not None:
            _note_rest(result.retry, result.urls, retry, unfinished, cut_off, completed)
        result.duration = time.monotonic() - started


def _first_page(recipe: Recipe, start_url: str, progress: ChainProgress, plan: RetryChain | None) -> str | None:
    """Where a chain begins, or goes on after an interruption."""
    if plan is not None:  # a retry: the page that failed, wherever it stood in its chain
        return plan.url
    if progress.index:  # resumed: carry on after the last page that was written
        return progress.next_url
    if recipe.pagination.template:
        return recipe.pagination.template_url(start_url, 0)
    return normalize_url(start_url)


def _counted_from(recipe: Recipe, start_url: str, plan: RetryChain | None) -> str | None:
    """The start URL to log with the pages of a URL template, so that a retry finds their place again."""
    if not recipe.pagination.template or (plan is not None and plan.detail_links is not None):
        return None
    if plan is None:
        return start_url
    return plan.start_url if plan.follow or plan.start_url != plan.url else None


def _note_interruption(recipe: Recipe, result: CrawlResult, collector: _Collector, begun: set[int],
                       unfinished: dict[int, dict[str, str]],
                       chains: list[tuple[int, tuple[str, ChainProgress, RetryChain | None]]]) -> None:
    """Make the log say which listing pages an interrupted run owes.

    The part file ends where the first unfinished chain stands. Pages that
    chains behind it have read are lost with the run, so they count as not
    fetched, and so do the first pages of chains that had not begun.
    """
    for record in collector.not_written():
        record.outcome, record.detail = "skipped", NOT_WRITTEN
    waiting: dict[str, list[UrlRecord]] = {}
    for record in result.urls:
        if record.kind == "page" and record.outcome == "skipped" and record.detail == NOT_REACHED:
            waiting.setdefault(record.requested or record.url, []).append(record)
    for number, (start_url, progress, plan) in chains:
        if progress.done or collector.is_written(number):
            continue
        if plan is not None and plan.detail_links is not None:
            unfinished[number] = dict.fromkeys(sorted(plan.detail_links), NOT_REACHED)
            if waiting.get(plan.url) and result.retry is not None:  # in the log, but not a page to go on from
                result.retry["listing_errors"].append(waiting[plan.url].pop().url)
        elif number not in begun:
            url = _first_page(recipe, start_url, progress, plan)
            if url is not None:
                result.urls.append(UrlRecord(url, outcome="skipped", detail=NOT_REACHED,
                                             requested=plan.requested if plan is not None else None,
                                             start_url=_counted_from(recipe, start_url, plan)))


def _note_rest(summary: dict[str, Any], urls: list[UrlRecord], retry: RetryPlan, unfinished: dict[int, dict[str, str]],
               cut_off: dict[int, dict[str, Any]], completed: bool) -> None:
    """Fill in what a retry run leaves for the next one."""
    summary["unfinished"] = [{"page_url": chain.url, "url": link, "reason": reason}
                             for number, chain in enumerate(retry.chains)
                             for link, reason in unfinished.get(number, {}).items()]
    summary["unfinished_pages"] = [cut_off[number] for number in sorted(cut_off)]
    failed = sum(1 for record in urls if record.kind == "page" and record.outcome == "error")
    if not completed or cut_off or failed > len(summary["listing_errors"]):  # only then is there a chain to end
        summary["already_fetched"] = sorted(retry.fetched)


def _link_of(row: Row) -> str | None:
    """The detail link of a listing row in the form it is requested in, or ``None`` when it has no usable one."""
    try:
        return normalize_url(row.link) if row.link else None
    except ValueError:
        return None


def _target(exc: OSError, path: Path, items_out: IO[bytes] | None) -> str:
    """What a failed write was aimed at, for the error message."""
    if exc.filename:
        return str(exc.filename)
    return "the items to the output stream" if items_out is not None else str(path)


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
    items_out: IO[bytes] | None = None,
    retry: RetryPlan | None = None,
    output: str | Path | None = None,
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

    ``items_out`` is an open binary stream (``sys.stdout.buffer``) that gets
    the items instead of the output file, page by page; ``output.path`` is
    then not used, ``CrawlResult.output_path`` stays ``None`` and there is
    nothing to resume. ``retry`` is the plan :func:`scrapekit.load_retry_plan`
    made from the report of an earlier run: only the pages that failed there
    are fetched, and only their items are written.

    ``output`` is a file to write instead of ``output.path``, in the format
    of the recipe; an existing file is replaced. Without it a
    retry run never replaces a file: when ``output.path`` exists, or the part
    file of an interrupted run is there, it writes to the next free name beside
    it (``items.retry.csv``, ``items.retry2.csv``, ...).
    ``CrawlResult.output_path`` is the file that was written.
    """
    say = report or (lambda line: None)
    if resume and (retry is not None or items_out is not None):
        raise ScrapekitError("resume cannot be combined with " + ("retry" if retry is not None else "items_out")
                             + ": a retry run and a run that writes to a stream start from the beginning")
    path = Path(recipe.output.path if output is None else output)
    if retry is not None and output is None and (path.is_file() or part_path_for(path).is_file()):
        path = Path(retry_output_path(path))
    if items_out is None:
        _check_writable(path)
    if report_path is not None:
        report_path = Path(report_path)
        _check_writable(report_path)
        if items_out is None:
            if report_path.resolve() == path.resolve():
                raise ScrapekitError(f"the report and the output cannot both be written to {path}")
            for working_file in (part_path_for(path), journal_path_for(path)):
                # The run keeps its unfinished items there; a report written over them would be taken for items
                # by --resume.
                if report_path.resolve() == working_file.resolve():
                    raise ScrapekitError(f"{report_path} cannot be the report: the run itself uses that file while "
                                         f"it writes {path}")
    stream: ItemStream
    if items_out is not None:
        stream = HandleStream(items_out, recipe.output.format, output_fieldnames(recipe),
                              escape_formulas=recipe.output.escape_formulas)
    else:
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
                if point.failed:
                    say(f"  note     {len(point.failed)} page(s) that failed before the interruption are not fetched "
                        "again now; they are in the report, for --retry-failed")
        elif stream.has_leftovers():
            say(f"  note     starting over; {stream.part_path} from an interrupted run is replaced"
                + (" (use --resume to continue it)" if retry is None else ""))
        if point is None:
            stream.check_writable()
    except OSError as exc:
        raise ScrapekitError(f"cannot write {exc.filename or stream.part_path}: {exc.strerror or exc}") from exc

    result = CrawlResult(items_on_stdout=items_out is not None, retry=retry.summary() if retry is not None else None)
    try:
        asyncio.run(_crawl(recipe, result, use_cache=use_cache, refresh=refresh, report=report, stream=stream,
                           resume=point, keep_items=keep_items, retry=retry))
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
            raise ScrapekitError(f"cannot write {_target(exc, path, items_out)}: {exc.strerror or exc}") from exc
        raise
    try:
        if items_out is not None:
            stream.commit()
        elif result.fetched or result.resumed_pages:
            result.output_path = stream.commit()
        else:  # keep the output of an earlier run: the site may just be down
            stream.discard()
        if report_path is not None:
            write_report(recipe, result, report_path)
    except OSError as exc:
        raise ScrapekitError(f"cannot write {_target(exc, path, items_out)}: {exc.strerror or exc}") from exc
    return result
