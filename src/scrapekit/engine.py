"""The crawl loop: start URLs -> pages -> items -> output file.

Each start URL begins a chain: fetch the page, extract items, follow the
"next" link, repeat until there is no next link or ``max_pages`` is reached.
Chains run concurrently; the fetcher's semaphore and per-host rate limiter
bound the load regardless of how many chains there are.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from scrapekit.cache import DiskCache
from scrapekit.errors import FetchError, RobotsDisallowed
from scrapekit.extract import extract_items, find_next_url, parse_html
from scrapekit.fetcher import Fetcher, FetchStats, host_of
from scrapekit.recipe import Recipe
from scrapekit.writers import write_items

logger = logging.getLogger(__name__)

Reporter = Callable[[str], None]


@dataclass(frozen=True)
class PageResult:
    """What happened for one URL."""

    url: str
    outcome: str  # "ok", "blocked", "error" or "skipped"
    items: int = 0
    from_cache: bool = False
    detail: str = ""


@dataclass
class CrawlResult:
    """Everything a crawl produced."""

    items: list[dict[str, Any]] = field(default_factory=list)
    pages: list[PageResult] = field(default_factory=list)
    dropped: int = 0
    stats: FetchStats = field(default_factory=FetchStats)
    duration: float = 0.0
    output_path: Path | None = None

    def _urls(self, outcome: str) -> list[str]:
        return [page.url for page in self.pages if page.outcome == outcome]

    @property
    def fetched(self) -> list[str]:
        """URLs that were fetched (or served from cache) and parsed."""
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
        """True when no page failed. Pages blocked by robots.txt are not failures."""
        return not self.errors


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

    result = CrawlResult()
    visited: set[str] = set()
    started = time.monotonic()

    async with Fetcher(user_agent=recipe.user_agent, request=recipe.request, cache=cache, refresh=refresh,
                       allowed_hosts=recipe.allowed_hosts, client=client) as fetcher:

        async def follow_chain(start_url: str) -> tuple[list[dict[str, Any]], list[PageResult], int]:
            items: list[dict[str, Any]] = []
            pages: list[PageResult] = []
            dropped = 0
            url: str | None = start_url
            for _ in range(recipe.pagination.max_pages):
                if url is None or url in visited:
                    break
                visited.add(url)
                if host_of(url) not in recipe.allowed_hosts:
                    pages.append(PageResult(url, "skipped", detail="host not in allowed_hosts"))
                    say(f"  skipped  {url}  [host not in allowed_hosts]")
                    break
                try:
                    page = await fetcher.fetch(url)
                except RobotsDisallowed:
                    pages.append(PageResult(url, "blocked", detail="disallowed by robots.txt"))
                    say(f"  blocked  {url}  [robots.txt]")
                    break
                except FetchError as exc:
                    pages.append(PageResult(url, "error", detail=exc.reason))
                    say(f"  error    {url}  [{exc.reason}]")
                    break
                visited.add(page.url)
                soup = parse_html(page.text)
                page_items, page_dropped = extract_items(soup, recipe, page.url)
                items.extend(page_items)
                dropped += page_dropped
                pages.append(PageResult(page.url, "ok", items=len(page_items), from_cache=page.from_cache))
                source = "cache" if page.from_cache else str(page.status)
                say(f"  fetched  {page.url}  [{source}, {len(page_items)} item(s)]")
                url = find_next_url(soup, recipe.pagination.next, page.url)
            else:
                if url is not None and recipe.pagination.next:
                    logger.info("stopped at pagination.max_pages=%d; next would be %s", recipe.pagination.max_pages, url)
            return items, pages, dropped

        chains = await asyncio.gather(*(follow_chain(url) for url in recipe.start_urls))
        result.stats = fetcher.stats

    # Chains finish in arbitrary order; assemble the output in start-URL order.
    for items, pages, dropped in chains:
        result.items.extend(items)
        result.pages.extend(pages)
        result.dropped += dropped
    result.duration = time.monotonic() - started
    return result


def output_fieldnames(recipe: Recipe) -> list[str]:
    """Column names for the output file."""
    names = recipe.field_names
    if recipe.output.include_source:
        names = [*names, "source_url"]
    return names


def run_recipe(
    recipe: Recipe,
    *,
    use_cache: bool = True,
    refresh: bool = False,
    report: Reporter | None = None,
) -> CrawlResult:
    """Synchronous entry point: crawl, then write the output file."""
    result = asyncio.run(crawl(recipe, use_cache=use_cache, refresh=refresh, report=report))
    path = Path(recipe.output.path)
    write_items(result.items, output_fieldnames(recipe), path, recipe.output.format)
    result.output_path = path
    return result
