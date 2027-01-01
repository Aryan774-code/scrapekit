"""Exception types raised by scrapekit."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scrapekit.fetcher import UrlRecord


class ScrapekitError(Exception):
    """Base class for every error scrapekit raises on purpose."""


class RecipeError(ScrapekitError):
    """A recipe file is invalid. Collects every problem found in one pass."""

    def __init__(self, problems: Sequence[str] | str, source: str | None = None) -> None:
        self.problems: list[str] = [problems] if isinstance(problems, str) else list(problems)
        self.source = source
        prefix = f"{source}: " if source else ""
        if len(self.problems) == 1:
            message = f"{prefix}{self.problems[0]}"
        else:
            listing = "\n".join(f"  - {problem}" for problem in self.problems)
            message = f"{prefix}{len(self.problems)} problems found\n{listing}"
        super().__init__(message)


class FetchError(ScrapekitError):
    """A page could not be fetched (network failure or an HTTP error status)."""

    def __init__(self, url: str, reason: str, status: int | None = None) -> None:
        self.url = url
        self.reason = reason
        self.status = status
        self.record: UrlRecord | None = None  # the entry of the failed request in ``Fetcher.log``
        super().__init__(f"{url}: {reason}")


class PageLimitReached(ScrapekitError):
    """The run already used up ``request.max_total_pages``; this URL was not requested."""

    def __init__(self, url: str, limit: int) -> None:
        self.url = url
        self.limit = limit
        self.reason = f"not fetched: the run reached request.max_total_pages ({limit})"
        super().__init__(f"{url}: {self.reason}")


class RobotsDisallowed(ScrapekitError):
    """The site's robots.txt does not allow fetching this URL, or could not be read."""

    def __init__(self, url: str, reason: str = "disallowed by robots.txt") -> None:
        self.url = url
        self.reason = reason
        super().__init__(f"{url}: {reason}")

    @property
    def label(self) -> str:
        """Short form for progress output."""
        return "robots.txt" if self.reason == "disallowed by robots.txt" else self.reason
