"""Follow a link from each listing item and add fields from its detail page.

Detail pages go through :meth:`Fetcher.fetch` like every other page, so
robots.txt, the rate limit, retries, the cache and ``allowed_hosts`` apply. A
link that several items share is fetched once.

A listing item is never lost because its detail page could not be used: it
keeps its listing fields, the detail fields are ``None``, and a
:class:`DetailProblem` says why.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from scrapekit.errors import FetchError, PageLimitReached, RobotsDisallowed
from scrapekit.extract import Row, base_url_of, extract_fields, parse_html
from scrapekit.fetcher import Fetcher, UrlRecord
from scrapekit.recipe import DetailSpec, Recipe
from scrapekit.results import HOST_NOT_ALLOWED, DetailProblem, PageResult
from scrapekit.urls import host_of, normalize_url, redact_url


@dataclass
class DetailBatch:
    """Listing items completed with the fields of their detail pages."""

    items: list[dict[str, Any]] = field(default_factory=list)
    dropped: int = 0  # the detail page was read, but a required detail field has no value
    pages: list[PageResult] = field(default_factory=list)  # detail pages first requested by this batch
    problems: list[DetailProblem] = field(default_factory=list)
    failed: list[UrlRecord] = field(default_factory=list)  # the failed requests behind ``problems``


@dataclass(frozen=True)
class _Lookup:
    """The outcome for one detail URL, shared by all items that link to it."""

    page: PageResult
    values: dict[str, Any] | None = None
    problem: str | None = None  # why there are no values; None = a required field was missing
    record: UrlRecord | None = None  # the log entry of a request that failed

    @property
    def outcome(self) -> str:
        """The ``outcome`` of a :class:`DetailProblem` for this page."""
        return "no_match" if self.page.outcome == "ok" else self.page.outcome


class DetailFollower:
    """Completes listing rows for one crawl and remembers which detail pages were already read."""

    def __init__(self, fetcher: Fetcher, recipe: Recipe, spec: DetailSpec, say: Callable[[str], None]) -> None:
        self._fetcher = fetcher
        self._recipe = recipe
        self._spec = spec
        self._say = say
        self._lookups: dict[str, asyncio.Future[_Lookup]] = {}

    def recall(self, problems: Sequence[DetailProblem]) -> None:
        """Take over the detail pages that failed before an interruption: they are not requested again."""
        for problem in problems:
            if problem.outcome != "error" or problem.url is None:
                continue
            try:
                url = normalize_url(problem.url)
            except ValueError:
                continue
            self._lookups[url] = asyncio.get_running_loop().create_future()
            self._lookups[url].set_result(_Lookup(PageResult(url, "error", detail=problem.reason, kind="detail"),
                                                  problem=problem.reason))

    async def complete(self, rows: Sequence[Row], page_url: str) -> DetailBatch:
        """Fetch the detail pages of ``rows`` (found on ``page_url``) and merge their fields."""
        batch = DetailBatch()
        links = [self._usable_link(row, page_url) for row in rows]
        new: list[asyncio.Future[_Lookup]] = []
        for url, _ in links:
            if url is not None and url not in self._lookups:
                self._lookups[url] = asyncio.create_task(self._look_up(url))
                new.append(self._lookups[url])
        await asyncio.gather(*(self._lookups[url] for url, _ in links if url is not None))
        batch.pages = [lookup.result().page for lookup in new]

        for row, (url, problem) in zip(rows, links):
            values = None
            outcome = "no_link"
            if url is not None:
                lookup = self._lookups[url].result()
                values, problem, outcome = lookup.values, lookup.problem, lookup.outcome
                if lookup.record is not None and lookup.record not in batch.failed:
                    batch.failed.append(lookup.record)
            if values is None and problem is None:
                batch.dropped += 1
                continue
            if values is None:
                batch.problems.append(DetailProblem(len(batch.items), page_url,
                                                    redact_url(row.link) if row.link else None, problem or "",
                                                    outcome))
                values = {spec.name: None for spec in self._spec.fields}
            batch.items.append({**row.item, **values})
        return batch

    def _usable_link(self, row: Row, page_url: str) -> tuple[str | None, str | None]:
        """Return ``(url, None)``, or ``(None, problem)`` for a link that cannot be followed."""
        if not row.link:
            return None, "no detail link"
        try:
            url = normalize_url(row.link)
        except ValueError as exc:
            return None, f"unusable detail link ({exc})"
        if url == page_url:
            return None, "the detail link points back to the listing page"
        return url, None

    async def _look_up(self, url: str) -> _Lookup:
        if host_of(url) not in self._recipe.allowed_hosts:
            reason = HOST_NOT_ALLOWED
            self._fetcher.note(url, "detail", "skipped", reason)
            self._say(f"  skipped  {url}  [{reason}]")
            return _Lookup(PageResult(url, "skipped", detail=reason, kind="detail"), problem=reason)
        try:
            page = await self._fetcher.fetch(url, kind="detail")
        except PageLimitReached as exc:
            return _Lookup(PageResult(url, "skipped", detail=exc.reason, kind="detail"), problem=exc.reason)
        except RobotsDisallowed as exc:
            self._say(f"  blocked  {url}  [{exc.label}]")
            return _Lookup(PageResult(url, "blocked", detail=exc.reason, kind="detail"), problem=exc.reason)
        except FetchError as exc:
            self._say(f"  error    {url}  [{exc.reason}]")
            return _Lookup(PageResult(url, "error", detail=exc.reason, kind="detail"), problem=exc.reason,
                           record=exc.record)

        self._say(f"  detail   {page.url}  [{'cache' if page.from_cache else page.status}]")
        result = PageResult(page.url, "ok", from_cache=page.from_cache, kind="detail")
        soup = parse_html(page.text)
        root = soup if self._spec.selector is None else soup.select_one(self._spec.selector)
        if root is None:
            return _Lookup(result, problem=f"detail.selector '{self._spec.selector}' matched nothing")
        return _Lookup(result, values=extract_fields(root, self._spec.fields, base_url_of(soup, page.url)))
