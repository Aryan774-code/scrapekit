"""What a crawl produces, besides the output file."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from scrapekit.fetcher import FetchStats, UrlRecord


@dataclass(frozen=True)
class PageResult:
    """What happened for one URL."""

    url: str
    outcome: str  # "ok", "blocked", "error", "skipped" or "end" (template pagination ran past the last page)
    items: int = 0
    from_cache: bool = False
    detail: str = ""
    kind: str = "page"  # "page" for listing pages, "detail" for detail pages


@dataclass(frozen=True)
class DetailProblem:
    """An item that was kept without the fields of its detail page."""

    item_index: int  # 0-based position in CrawlResult.items, and in the output file
    page_url: str  # the listing page the item was found on
    url: str | None  # the detail link, None when the item has none
    reason: str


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

    def _urls(self, outcome: str) -> list[str]:
        return [page.url for page in self.pages if page.outcome == outcome]

    @property
    def fetched(self) -> list[str]:
        """URLs that were fetched (or served from cache) and parsed, including detail pages."""
        return self._urls("ok")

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
        no page at all is one: the site may be down.
        """
        return bool(self.fetched) and not self.errors
