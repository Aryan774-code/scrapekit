"""Start URLs from sitemaps.

A ``{sitemap: URL}`` entry under ``start_urls`` stands for the pages listed in
the sitemaps that the site's robots.txt names with ``Sitemap:`` lines. The
sitemap files are fetched through :meth:`Fetcher.fetch` like every page, so
robots.txt, the rate limit, retries, the size limit and the cache apply.

Sitemaps are read with a regular expression for ``<loc>`` elements, not with
an XML parser: nothing else in them is needed, and a hostile file cannot make
a regular expression expand entities.
"""

from __future__ import annotations

import html
import re
from collections import deque
from collections.abc import Callable
from fnmatch import fnmatchcase
from urllib.parse import urlsplit

from scrapekit.errors import FetchError, PageLimitReached, RobotsDisallowed
from scrapekit.fetcher import Fetcher, UrlRecord
from scrapekit.recipe import SitemapSpec
from scrapekit.results import HOST_NOT_ALLOWED, PageResult
from scrapekit.robots import origin_of
from scrapekit.urls import host_of, resolve_link

#: Sitemap files read for one ``sitemap`` entry, counting the files of sitemap indexes.
MAX_SITEMAP_FILES = 20

_LOC = re.compile(r"<loc\b[^>]*>(.*?)</loc\s*>", re.IGNORECASE | re.DOTALL)
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_CDATA = re.compile(r"<!\[CDATA\[(.*?)\]\]>", re.DOTALL)


def locations(text: str) -> list[str]:
    """Return the contents of the ``<loc>`` elements of a sitemap or sitemap index."""
    found = []
    for raw in _LOC.findall(_COMMENT.sub("", text)):
        value = html.unescape(_CDATA.sub(lambda match: match.group(1), raw)).strip()
        if value:
            found.append(value)
    return found


def _matches(url: str, pattern: str | None) -> bool:
    if pattern is None:
        return True
    parts = urlsplit(url)
    return fnmatchcase(parts.path + (f"?{parts.query}" if parts.query else ""), pattern)


async def sitemap_urls(fetcher: Fetcher, spec: SitemapSpec, allowed_hosts: frozenset[str],
                       say: Callable[[str], None]) -> tuple[list[str], list[PageResult]]:
    """Return the page URLs for one ``sitemap`` entry and what happened to each sitemap file.

    URLs on hosts outside ``allowed_hosts`` and URLs that do not fit
    ``spec.match`` are left out, and so are sitemap files on other hosts.
    """
    pages: list[PageResult] = []
    robots_url = f"{origin_of(spec.site)}/robots.txt"
    rules = await fetcher.robots.rules_for(spec.site)
    queue: deque[str] = deque()
    for value in rules.sitemaps:
        try:
            queue.append(resolve_link(robots_url, value))
        except ValueError:
            continue
    if not queue:
        reason = "robots.txt is unreadable" if rules.disallow_all else "robots.txt names no sitemap"
        pages.append(PageResult(robots_url, "skipped", detail=reason, kind="sitemap"))
        say(f"  sitemap  {robots_url}  [{reason}]")

    urls: list[str] = []
    kept_urls: set[str] = set()
    seen_files: set[str] = set()
    while queue and len(urls) < spec.limit:
        url = queue.popleft()
        if url in seen_files:
            continue
        if len(seen_files) >= MAX_SITEMAP_FILES:
            # One entry for all of them: an index can list 50000 files.
            left = len({url, *queue} - seen_files)
            reason = f"{left} sitemap file(s) were not read, this one first: at most {MAX_SITEMAP_FILES} are read per entry"
            fetcher.log.append(UrlRecord(url, "sitemap", "skipped", detail=reason))
            pages.append(PageResult(url, "skipped", detail=reason, kind="sitemap"))
            say(f"  skipped  {url}  [{reason}]")
            break
        seen_files.add(url)

        if host_of(url) not in allowed_hosts:
            reason = HOST_NOT_ALLOWED
            fetcher.note(url, "sitemap", "skipped", reason)
            pages.append(PageResult(url, "skipped", detail=reason, kind="sitemap"))
            say(f"  skipped  {url}  [{reason}]")
            continue
        try:
            page = await fetcher.fetch(url, kind="sitemap")
        except PageLimitReached as exc:
            pages.append(PageResult(url, "skipped", detail=exc.reason, kind="sitemap"))
            break
        except RobotsDisallowed as exc:
            pages.append(PageResult(url, "blocked", detail=exc.reason, kind="sitemap"))
            say(f"  blocked  {url}  [{exc.label}]")
            continue
        except FetchError as exc:
            pages.append(PageResult(url, "error", detail=exc.reason, kind="sitemap"))
            say(f"  error    {url}  [{exc.reason}]")
            continue

        found = locations(page.text)
        is_index = "<sitemapindex" in page.text.lower()
        kept = 0
        for location in found:
            try:
                target = resolve_link(page.url, location)
            except ValueError:
                continue
            if is_index:
                queue.append(target)
            elif host_of(target) in allowed_hosts and _matches(target, spec.match) and target not in kept_urls:
                urls.append(target)
                kept_urls.add(target)
                kept += 1
                if len(urls) >= spec.limit:
                    break
        what = f"index of {len(found)} sitemap(s)" if is_index else f"{kept} of {len(found)} URL(s) kept"
        if page.record is not None:
            page.record.detail = what
        pages.append(PageResult(page.url, "ok", from_cache=page.from_cache, detail=what, kind="sitemap"))
        say(f"  sitemap  {page.url}  [{'cache' if page.from_cache else page.status}, {what}]")
    return urls, pages
