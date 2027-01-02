"""Fetch again only what failed in an earlier run: ``scrapekit run --retry-failed REPORT``.

A run report is a file, and a file is input: somebody else may have written
or changed it. So a report is never trusted further than the recipe. Every
address taken from it must be a usable http(s) URL on one of the recipe's
``allowed_hosts``; one address that is not makes the whole report unusable,
before anything is requested. What passes is then fetched through the same
pipeline as every other page: robots.txt, ``Crawl-delay``, the rate limit,
``request.max_total_pages`` and ``pagination.max_pages`` all apply.

What a retry run does with a report:

- A **listing page** whose request failed (``urls`` entry, kind ``page``,
  outcome ``error``) is fetched again. The pages behind it were never
  reached, because a failure ends its chain, so pagination goes on from it,
  up to a page that the report lists as fetched: what comes after that one was
  read in the earlier run. Listing pages that an interrupted run was still
  waiting for, or that a retry run did not get to (``retry.unfinished_pages``),
  are treated the same way.
- A **detail page** whose request failed (``detail_problems`` entry, outcome
  ``error``) is fetched again. Its listing page is read once more (normally
  from the cache) to get the listing fields of the items that link to it;
  only those items are written. Detail pages that an earlier retry run did
  not get to (``retry.unfinished`` in its report) are treated the same way.
- A **sitemap file** that failed is not retried: the start URLs it would
  have given are unknown. Run the recipe again for those.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scrapekit.errors import ScrapekitError
from scrapekit.fetcher import NOT_REACHED, NOT_WRITTEN
from scrapekit.recipe import Recipe
from scrapekit.report import REPORT_SCHEMA_VERSION
from scrapekit.urls import host_of, normalize_url, shown
from scrapekit.writers import part_path_for

_SHOWN_PROBLEMS = 5


@dataclass(frozen=True)
class RetryChain:
    """One thing a retry run does: a page to fetch, and how to go on from it."""

    url: str  # the page to fetch first
    start_url: str  # what a URL template is resolved against
    index: int = 0  # position of ``url`` in the chain of ``start_url``
    follow: bool = True  # go on to the pages behind it
    #: Not ``None`` for a listing page that is only read again for the sake of failed detail pages: just the
    #: items with these detail links are written, and pagination does not go on.
    detail_links: frozenset[str] | None = None
    requested: str | None = None  # the address that led to ``url`` by a redirect in the earlier run


@dataclass
class RetryPlan:
    """What a report says is worth fetching again, checked against the recipe."""

    source: str  # the report file
    chains: list[RetryChain] = field(default_factory=list)
    pages: int = 0  # failed listing pages that will be fetched again
    detail_pages: int = 0  # failed detail pages that will be fetched again
    sitemaps_not_retried: int = 0  # failed sitemap files; a retry cannot make up for them
    unusable: int = 0  # failed entries without a usable address (for example an invalid link found on a page)
    unplaced: int = 0  # failed listing pages that pagination.template does not give: nothing behind them is fetched
    #: Listing pages whose items an earlier run already wrote. A chain that comes to one of them ends there.
    fetched: frozenset[str] = frozenset()
    interrupted: bool = False  # the report is that of a run that was stopped

    def summary(self) -> dict[str, Any]:
        """The ``retry`` object of the report of the retry run. The crawl fills in the lists."""
        return {"report": self.source, "pages": self.pages, "detail_pages": self.detail_pages,
                "sitemaps_not_retried": self.sitemaps_not_retried, "unusable": self.unusable, "unplaced": self.unplaced,
                "unfinished": [], "unfinished_pages": [], "listing_errors": [], "already_fetched": []}


def retry_output_path(path: str | Path) -> str:
    """Where a retry run writes when no output is named: the first of ``out/books.retry.csv``,
    ``out/books.retry2.csv``, ``out/books.retry3.csv`` ... that does not exist, for ``out/books.csv``.

    A name also counts as taken when an interrupted retry left its part file: a retry cannot be resumed,
    so the items in there may be the only copy.
    """
    original = Path(path)
    if not original.name:  # not a file name at all; writing to it fails with a clear message
        return str(path)
    candidate = original.with_name(f"{original.stem}.retry{original.suffix}")
    number = 2
    while candidate.exists() or part_path_for(candidate).exists():
        candidate = original.with_name(f"{original.stem}.retry{number}{original.suffix}")
        number += 1
    return str(candidate)


def _checked(url: object, recipe: Recipe, outside: list[str]) -> str | None:
    """Return ``url`` normalised, or ``None`` when it cannot be requested. A foreign host is noted in ``outside``."""
    if not isinstance(url, str):
        return None
    try:
        normalized = normalize_url(url)
    except ValueError:
        return None
    if host_of(normalized) not in recipe.allowed_hosts:
        outside.append(shown(url))
        return None
    return normalized


class _Template:
    """Finds the start URL and the 0-based page number that give a URL with the recipe's URL template."""

    def __init__(self, recipe: Recipe) -> None:
        self._recipe = recipe
        self._named = {normalize_url(start_url) for start_url in recipe.start_urls}
        self._start_urls: dict[str, str] | None = None  # by what the URLs of their pages begin with

    def position(self, url: str, named: str | None) -> tuple[str, int] | None:
        """``named`` is the start URL that the report gives for ``url``, if it does."""
        pagination = self._recipe.pagination
        # Start URLs that came from a sitemap are not in the recipe. Without a sitemap there are no others.
        if named is not None and (named in self._named or self._recipe.sitemaps):
            index = pagination.template_index(named, url)
            if index is not None:
                return named, index
        if self._start_urls is None:
            self._start_urls = {}
            for start_url in self._recipe.start_urls:
                prefix = pagination.template_prefix(start_url)
                if prefix is not None:
                    self._start_urls.setdefault(prefix, start_url)
        for length in sorted({len(prefix) for prefix in self._start_urls}):
            start = self._start_urls.get(url[:length])
            index = pagination.template_index(start, url) if start is not None else None
            if start is not None and index is not None:
                return start, index
        return None


@dataclass(frozen=True)
class _FailedPage:
    """What a report says about a listing page to fetch again."""

    requested: str | None  # the address first asked for, when it was another one
    start_url: str | None
    came_from: tuple[str, ...] = ()  # the addresses that redirected to it, in a report that does not name the first


def _redirects(urls: list[dict[str, Any]]) -> dict[str, str]:
    """Which address redirected to which, for listing pages: ``{target: address}``."""
    return {entry["detail"].removeprefix("to "): entry["url"] for entry in urls
            if entry.get("kind") == "page" and entry.get("outcome") == "redirect"
            and isinstance(entry.get("url"), str) and isinstance(entry.get("detail"), str)}


def _sources(url: str, redirects: dict[str, str]) -> Iterator[str]:
    """The addresses that led to ``url``, the nearest first."""
    seen = {url}
    while (source := redirects.get(url)) is not None and source not in seen:
        yield source
        seen.add(source)
        url = source


def _has_to_be_fetched(entry: dict[str, Any], interrupted: bool) -> bool:
    """True for a ``urls`` entry of a listing page or sitemap file whose content did not get into the output."""
    outcome = entry.get("outcome")
    if outcome == "skipped":
        return entry.get("detail") in (NOT_REACHED, NOT_WRITTEN)
    # Up to scrapekit 0.4.3, a page that an interrupted run was waiting for was "ok", but without a number of items.
    return outcome == "error" or (outcome == "ok" and interrupted and entry.get("kind") == "page"
                                  and "items" in entry and entry["items"] is None)


def plan_retry(report: Any, recipe: Recipe, source: str = "report") -> RetryPlan:
    """Check the data of a run report against ``recipe`` and say what to fetch again.

    Raises :class:`ScrapekitError` when the data is not a report of this
    version for this recipe, or names an address outside the recipe's hosts.
    """
    def unusable(why: str) -> ScrapekitError:
        return ScrapekitError(f"cannot retry from {source}: {why}")

    if not isinstance(report, dict) or not isinstance(report.get("urls"), list):
        raise unusable("it is not a scrapekit run report")
    version = report.get("schema_version")
    if isinstance(version, bool) or version != REPORT_SCHEMA_VERSION:
        raise unusable(f"its schema_version is {shown(json.dumps(version))}, not {REPORT_SCHEMA_VERSION} (reports "
                       "written before scrapekit 0.4 have none; run the recipe again with --report)")
    if report.get("recipe") != recipe.name:
        raise unusable(f"it is the report of the recipe {shown(json.dumps(report.get('recipe')))}, "
                       f"not of '{recipe.name}'")
    problems = report.get("detail_problems", [])
    if not isinstance(problems, list) or not all(isinstance(entry, dict) for entry in [*report["urls"], *problems]):
        raise unusable("it is not a scrapekit run report")
    # What a retry run left over. First runs have no "retry" object, and before scrapekit 0.4.3 it had no such lists.
    # The lists of pages came with 0.4.4.
    earlier = report.get("retry") or {}

    def entries_of(key: str, kind: type) -> list[Any]:
        value = earlier.get(key, []) if isinstance(earlier, dict) else None
        if not isinstance(value, list) or not all(isinstance(entry, kind) for entry in value):
            raise unusable("it is not a scrapekit run report")
        return value

    unfinished, unfinished_pages = entries_of("unfinished", dict), entries_of("unfinished_pages", dict)
    listing_errors, already_fetched = entries_of("listing_errors", str), entries_of("already_fetched", str)

    plan = RetryPlan(source=source, interrupted=report.get("status") == "interrupted")
    outside: list[str] = []
    pages: dict[str, _FailedPage] = {}
    redirects = _redirects(report["urls"])

    def fetch_again(entry: dict[str, Any]) -> None:
        url = _checked(entry.get("url"), recipe, outside)
        if url is None:
            plan.unusable += 1
            return
        requested, start_url = (_checked(entry.get(key), recipe, outside) for key in ("requested", "start_url"))
        came_from = tuple(_sources(url, redirects)) if "requested" not in entry else ()
        pages.setdefault(url, _FailedPage(requested, start_url, came_from))

    # Pages that were only read again for their detail links: the links are retried, not the pages behind them.
    only_for_details = Counter(listing_errors)
    for entry in report["urls"]:
        if not _has_to_be_fetched(entry, plan.interrupted):
            continue
        if entry.get("kind") == "sitemap":
            plan.sitemaps_not_retried += 1
        elif entry.get("kind") == "page":
            named = entry.get("url")
            if isinstance(named, str) and only_for_details[named] > 0:
                only_for_details[named] -= 1
                continue
            fetch_again(entry)
    for entry in unfinished_pages:
        fetch_again(entry)

    details: dict[str, dict[str, None]] = {}  # listing page -> the failed detail links found on it
    for entry in [*(problem for problem in problems if problem.get("outcome") == "error"), *unfinished]:
        page_url = _checked(entry.get("page_url"), recipe, outside)
        link = _checked(entry.get("url"), recipe, outside)
        if page_url is None or link is None or recipe.detail is None:
            plan.unusable += 1
        else:
            details.setdefault(page_url, {})[link] = None

    if outside:
        listed = ", ".join(dict.fromkeys(outside[:_SHOWN_PROBLEMS]))
        more = f" (and {len(outside) - _SHOWN_PROBLEMS} more)" if len(outside) > _SHOWN_PROBLEMS else ""
        raise unusable(f"it names {len(outside)} address(es) outside the recipe's allowed_hosts: {listed}{more}. "
                       "Nothing was requested")

    template = _Template(recipe)
    for url, page in pages.items():
        if recipe.pagination.template:
            # A template gives the address that was asked for first, not the one a redirect led to.
            requested, position = page.requested, None
            for candidate in (page.requested, url, *page.came_from):
                position = template.position(candidate, page.start_url) if candidate is not None else None
                if position is not None:
                    requested = candidate if candidate != url else requested
                    break
            if position is None:  # a page beyond pagination.max_pages, or nothing the report says explains it
                plan.chains.append(RetryChain(url, page.start_url or url, follow=False, requested=requested))
                plan.unplaced += 1
            else:
                plan.chains.append(RetryChain(url, position[0], index=position[1], requested=requested))
        else:
            plan.chains.append(RetryChain(url, url, requested=page.requested))
    plan.pages = len(pages)

    fetched = set(already_fetched)
    for entry in report["urls"]:
        # A report of an interrupted run from before 0.4.4 does not say which of its pages got into the part file.
        if (entry.get("kind") == "page" and entry.get("outcome") == "ok" and isinstance(entry.get("url"), str)
                and ("requested" in entry or not plan.interrupted)):
            fetched.add(entry["url"])
            fetched.update(_sources(entry["url"], redirects) if "requested" not in entry else ())
            if isinstance(entry.get("requested"), str):
                fetched.add(entry["requested"])
    plan.fetched = frozenset(fetched - pages.keys())
    for page_url, links in details.items():
        plan.chains.append(RetryChain(page_url, page_url, follow=False, detail_links=frozenset(links)))
    plan.detail_pages = len({link for links in details.values() for link in links})
    return plan


def load_retry_plan(path: str | Path, recipe: Recipe) -> RetryPlan:
    """Read the run report at ``path`` and return what a retry run for ``recipe`` fetches."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        reason = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
        raise ScrapekitError(f"cannot read the report {path}: {reason}") from exc
    except ValueError as exc:  # a null byte in the path
        raise ScrapekitError(f"cannot read the report {str(path)!r}: {exc}") from exc
    try:
        data = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise ScrapekitError(f"cannot retry from {path}: it is not valid JSON ({shown(exc)})") from exc
    return plan_retry(data, recipe, str(path))
