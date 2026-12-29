"""Measure how much memory a crawl keeps per page, to back the limit stated in the README.

Crawls a made-up site in-process (no socket, virtual clock) with ``keep_items=False``, as the command line does,
and reports the peak of traced memory per page for two recipes: listing pages only, and listing pages whose ten
items each link to a detail page. Run it as ``python scripts/memory_per_page.py [PAGES]``.
"""

from __future__ import annotations

import asyncio
import sys
import tracemalloc
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from score_shapes import VirtualTimeLoop  # noqa: E402

from scrapekit.engine import _crawl  # noqa: E402
from scrapekit.recipe import parse_recipe  # noqa: E402
from scrapekit.results import CrawlResult  # noqa: E402

ITEMS_PER_PAGE = 10
BLURB = "A sentence of ordinary length that stands in for the text of a detail page. " * 4


def handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path == "/robots.txt":
        return httpx.Response(200, text="User-agent: *\nDisallow:\n")
    if path.startswith("/item/"):
        return httpx.Response(200, html=f'<html><body><p class="blurb">{BLURB}{path}</p></body></html>')
    number = int(path.rsplit("-", 1)[-1])
    rows = "".join(f'<div class="row"><a href="/item/{number}-{index}">Item {number}-{index}</a></div>'
                   for index in range(ITEMS_PER_PAGE))
    return httpx.Response(200, html=f'<html><body>{rows}<a class="next" href="/list-{number + 1}">next</a></body></html>')


def measure(pages: int, detail: bool) -> tuple[int, float]:
    data = {
        "start_urls": ["http://memory.test/list-1"],
        "request": {"rate_limit": 1000, "max_total_pages": pages},
        "cache": {"enabled": False},
        "items": {"selector": "div.row", "fields": {"title": "a"}},
        "pagination": {"next": "a.next", "max_pages": 100_000},
    }
    if detail:
        data["detail"] = {"link": "a", "fields": {"blurb": ".blurb"}}
    recipe = parse_recipe(data)
    result = CrawlResult()

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await _crawl(recipe, result, use_cache=False, client=client, keep_items=False)

    tracemalloc.start()
    with asyncio.Runner(loop_factory=VirtualTimeLoop) as runner:
        runner.run(run())
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    fetched = len(result.fetched)
    return fetched, peak / fetched


def main() -> None:
    pages = int(sys.argv[1]) if len(sys.argv) > 1 else 2000
    for detail in (False, True):
        fetched, per_page = measure(pages, detail)
        kind = "listing pages with detail pages" if detail else "listing pages only"
        print(f"{kind}: {fetched} pages, peak {per_page / 1024:.1f} KiB per page")


if __name__ == "__main__":
    main()
