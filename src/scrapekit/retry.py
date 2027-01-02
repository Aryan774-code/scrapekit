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
  reached, because a failure ends its chain, so pagination goes on from it.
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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scrapekit.errors import ScrapekitError
from scrapekit.recipe import Recipe
from scrapekit.report import REPORT_SCHEMA_VERSION
from scrapekit.urls import host_of, normalize_url, shown

#: URL comparisons spent on finding the place of a failed page in a URL template before giving up.
TEMPLATE_SEARCH_LIMIT = 20_000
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

    def summary(self) -> dict[str, Any]:
        """The ``retry`` object of the report of the retry run. The crawl fills in the two lists."""
        return {"report": self.source, "pages": self.pages, "detail_pages": self.detail_pages,
                "sitemaps_not_retried": self.sitemaps_not_retried, "unusable": self.unusable,
                "unfinished": [], "listing_errors": []}


def retry_output_path(path: str | Path) -> str:
    """Where a retry run writes when no output is named: the first of ``out/books.retry.csv``,
    ``out/books.retry2.csv``, ``out/books.retry3.csv`` ... that does not exist, for ``out/books.csv``."""
    original = Path(path)
    if not original.name:  # not a file name at all; writing to it fails with a clear message
        return str(path)
    candidate = original.with_name(f"{original.stem}.retry{original.suffix}")
    number = 2
    while candidate.exists():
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


def _template_position(recipe: Recipe, url: str) -> tuple[str, int] | None:
    """Find the start URL and the 0-based page number that give ``url`` with the recipe's URL template."""
    pagination = recipe.pagination
    budget = TEMPLATE_SEARCH_LIMIT
    for start_url in recipe.start_urls:
        for index in range(pagination.max_pages):
            candidate = pagination.template_url(start_url, index)
            if candidate is None:
                break
            if candidate == url:
                return start_url, index
            budget -= 1
            if budget <= 0:
                return None
    return None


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
    earlier = report.get("retry") or {}
    unfinished = earlier.get("unfinished", []) if isinstance(earlier, dict) else None
    listing_errors = earlier.get("listing_errors", []) if isinstance(earlier, dict) else None
    if (not isinstance(unfinished, list) or not all(isinstance(entry, dict) for entry in unfinished)
            or not isinstance(listing_errors, list) or not all(isinstance(url, str) for url in listing_errors)):
        raise unusable("it is not a scrapekit run report")

    plan = RetryPlan(source=source)
    outside: list[str] = []
    pages: dict[str, None] = {}
    # Pages that were only read again for their detail links: the links are retried, not the pages behind them.
    only_for_details = Counter(listing_errors)
    for entry in report["urls"]:
        if entry.get("outcome") != "error":
            continue
        if entry.get("kind") == "sitemap":
            plan.sitemaps_not_retried += 1
        elif entry.get("kind") == "page":
            named = entry.get("url")
            if isinstance(named, str) and only_for_details[named] > 0:
                only_for_details[named] -= 1
                continue
            url = _checked(entry.get("url"), recipe, outside)
            if url is None:
                plan.unusable += 1
            else:
                pages[url] = None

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

    for url in pages:
        if recipe.pagination.template:
            position = _template_position(recipe, url)
            if position is None:  # a start URL that came from a sitemap, or a page beyond pagination.max_pages
                plan.chains.append(RetryChain(url, url, follow=False))
                plan.unplaced += 1
            else:
                plan.chains.append(RetryChain(url, position[0], index=position[1]))
        else:
            plan.chains.append(RetryChain(url, url))
    plan.pages = len(pages)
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
