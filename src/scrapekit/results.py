"""What a crawl produces, besides the output file."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from scrapekit.fetcher import FetchStats, UrlRecord


#: Why a URL on a host that the recipe does not name was not followed.
HOST_NOT_ALLOWED = "host not in allowed_hosts"


@dataclass(frozen=True)
class PageResult:
    """What happened for one URL."""

    url: str
    outcome: str  # "ok", "blocked", "error", "skipped" or "end" (template pagination ran past the last page)
    items: int = 0
    from_cache: bool = False
    detail: str = ""
    kind: str = "page"  # "page" for listing pages, "detail" for detail pages, "sitemap" for sitemap files


@dataclass(frozen=True)
class DetailProblem:
    """An item that was kept without the fields of its detail page."""

    item_index: int  # 0-based position in CrawlResult.items, and in the output file
    page_url: str  # the listing page the item was found on
    url: str | None  # the detail link, None when the item has none
    reason: str
    #: What happened to the detail page: "error" (the request failed; ``run --retry-failed`` fetches it again),
    #: "blocked" (robots.txt), "skipped" (host not allowed, or the page limit), "no_link" (no usable link) or
    #: "no_match" (the page was read, but ``detail.selector`` matched nothing).
    outcome: str = ""


@dataclass
class CrawlResult:
    """Everything a crawl produced."""

    items: list[dict[str, Any]] = field(default_factory=list)
    pages: list[PageResult] = field(default_factory=list)
    dropped: int = 0
    stats: FetchStats = field(default_factory=FetchStats)
    duration: float = 0.0
    output_path: Path | None = None  # None when no page was fetched, so nothing was written
    detail_problems: list[DetailProblem] = field(default_factory=list)
    urls: list[UrlRecord] = field(default_factory=list)  # every URL looked at, in the order they were finished
    started_at: datetime | None = None
    #: Items in the output. ``items`` can be shorter: ``run_recipe(keep_items=False)`` leaves it empty, and a
    #: resumed run only holds the items it added itself.
    item_count: int = 0
    resumed_items: int = 0  # how many of ``item_count`` were already in the part file of an interrupted run
    resumed_pages: int = 0  # the listing pages those items came from; they are not in ``pages``
    interrupted: bool = False  # the crawl was stopped before it finished
    partial_path: Path | None = None  # where the items of an interrupted run are
    page_limit: int | None = None  # request.max_total_pages of the run
    pages_left_out: int = 0  # URLs that were not requested because that limit was used up
    items_on_stdout: bool = False  # the items went to a stream (``scrapekit run -o -``), not to a file
    #: Set by a retry run (``run_recipe(retry=...)``): the report it works from and what it took from it.
    retry: dict[str, Any] | None = None

    def _urls(self, outcome: str) -> list[str]:
        return [page.url for page in self.pages if page.outcome == outcome]

    @property
    def fetched(self) -> list[str]:
        """Pages that were fetched (or served from cache) and parsed, including detail pages."""
        return [page.url for page in self.pages if page.outcome == "ok" and page.kind != "sitemap"]

    @property
    def blocked(self) -> list[str]:
        """URLs skipped because robots.txt disallows them."""
        return self._urls("blocked")

    @property
    def errors(self) -> list[PageResult]:
        """Pages that could not be fetched."""
        return [page for page in self.pages if page.outcome == "error"]

    @property
    def ok(self) -> bool:
        """True when at least one page was fetched and none failed.

        A page blocked by robots.txt is not a failure by itself. A run that got
        no page at all is one: the site may be down. Pages that a resumed run
        took over count as fetched. A retry run is ok when it leaves nothing for
        another one: also when its report names no failed page, or when the
        failed page turns out to lead to one that was already written, or to
        the end of the list. It is not ok when it could not get to a page again.
        """
        if self.errors:
            return False
        if self.retry is not None:
            if self.retry.get("unfinished") or self.retry.get("unfinished_pages"):
                return False
            if not self.retry["pages"] and not self.retry["detail_pages"]:
                return True  # a retry of a report without failed pages has nothing to fetch
            if any(
                page.outcome == "end" or page.outcome == "skipped" and page.detail != HOST_NOT_ALLOWED
                for page in self.pages
                if page.kind == "page"
            ):
                return True
        return bool(self.fetched) or self.resumed_pages > 0
