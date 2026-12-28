"""A small on-disk response cache.

Caching is part of being polite: while a recipe is being developed the same
pages are requested again and again, and there is no reason to make the site
serve them more than once.

Each response is one JSON file named after the SHA-256 of its URL, stored in a
two-character fan-out directory. Only successful (HTTP 200) responses are
cached, and writes are atomic (temporary file + rename).
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class CachedResponse:
    """A response body read back from the cache."""

    url: str
    status: int
    text: str
    content_type: str
    fetched_at: float


class DiskCache:
    """Maps URLs to cached response bodies under ``directory``."""

    def __init__(self, directory: str | Path, ttl: float | None = 86400.0,
                 clock: Callable[[], float] = time.time) -> None:
        self.directory = Path(directory)
        self.ttl = ttl
        self._clock = clock

    def path_for(self, url: str) -> Path:
        """Return the file a URL is (or would be) cached in."""
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
        return self.directory / digest[:2] / f"{digest}.json"

    def get(self, url: str) -> CachedResponse | None:
        """Return the cached response for ``url``, or ``None`` if absent, expired or corrupt."""
        path = self.path_for(url)
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            cached = CachedResponse(
                url=record["url"],
                status=int(record["status"]),
                text=record["text"],
                content_type=record.get("content_type", ""),
                fetched_at=float(record["fetched_at"]),
            )
        except (OSError, ValueError, KeyError, TypeError, OverflowError):
            return None
        if cached.url != url or not isinstance(cached.text, str):  # hash collision or a tampered file: do not trust it
            return None
        if self.ttl is not None and self._clock() - cached.fetched_at > self.ttl:
            return None
        return cached

    def put(self, url: str, status: int, text: str, content_type: str = "") -> Path:
        """Store a response and return the file it was written to."""
        path = self.path_for(url)
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "url": url,
            "status": status,
            "content_type": content_type,
            "fetched_at": self._clock(),
            "text": text,
        }
        temporary = path.with_suffix(f".{os.getpid()}.tmp")
        temporary.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, path)
        return path

    def clear(self) -> int:
        """Delete every cached response and return how many were removed."""
        removed = 0
        if self.directory.is_dir():
            for path in self.directory.glob("*/*.json"):
                path.unlink(missing_ok=True)
                removed += 1
        return removed
