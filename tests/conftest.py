"""Shared fixtures: a local fixture site on 127.0.0.1.

No test contacts a real website. The ``site`` fixture serves the bundled
``examples/site`` directory (or a temporary one) from a background thread and
records every request, so tests can assert on what scrapekit did and did not
ask for.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from hypothesis import settings

from scrapekit.devserver import QuietHandler, serve_directory
from scrapekit.recipe import Recipe, parse_recipe

# Property tests are repeatable: the same examples on every run and every machine, and no deadline that a slow
# CI runner could miss. Use HYPOTHESIS_PROFILE=explore to search with fresh random examples.
settings.register_profile("ci", derandomize=True, deadline=None, max_examples=200)
settings.register_profile("explore", deadline=None, max_examples=2000)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
SITE_DIR = EXAMPLES / "site"


#: ``(status, headers, body)``, or a function that returns it for each request.
Reply = tuple[int, dict[str, str], str | bytes]
Route = Reply | Callable[[], Reply]


def book(title: str, href: str = "#") -> str:
    """HTML of one listing item, as ``examples/site`` writes it."""
    return f'<article class="book"><h2><a href="{href}">{title}</a></h2><p class="price">$ 1.00</p></article>'


@dataclass
class Hit:
    """One request received by the fixture server."""

    path: str
    time: float
    user_agent: str
    target: str = ""  # path plus query string, exactly as requested
    headers: dict[str, str] = field(default_factory=dict)  # request headers, names lower-cased


@dataclass
class Site:
    """A running fixture site plus its request log and behaviour switches."""

    base_url: str = ""
    hits: list[Hit] = field(default_factory=list)
    robots_override: tuple[int, str] | None = None  # (status, body) served for /robots.txt
    flaky_failures: int = 2  # how many times /flaky.html answers 503 first
    routes: dict[str, Route] = field(default_factory=dict)  # extra replies by path (or path?query)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    def page(self, path: str, body: str | bytes, content_type: str = "text/html; charset=utf-8",
             **headers: str) -> str:
        """Add a page and return its URL."""
        self.routes[path] = (200, {"Content-Type": content_type, **headers}, body)
        return self.url(path)

    def redirect(self, path: str, location: str) -> str:
        self.routes[path] = (302, {"Location": location}, "")
        return self.url(path)

    def paths(self, *, include_robots: bool = False) -> list[str]:
        """Requested paths in arrival order."""
        return [hit.path for hit in self.hits if include_robots or hit.path != "/robots.txt"]

    def count(self, path: str) -> int:
        return sum(1 for hit in self.hits if hit.path == path)


def _handler_for(site: Site) -> type[QuietHandler]:
    class FixtureHandler(QuietHandler):
        """Static files plus a few routes that misbehave on purpose."""

        def _reply(self, status: int, body: str = "", headers: dict[str, str] | None = None,
                   content_type: str = "text/html; charset=utf-8") -> None:
            payload = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:  # noqa: N802 - name set by the base class
            path = self.path.split("?", 1)[0]
            with site.lock:
                site.hits.append(Hit(path, time.monotonic(), self.headers.get("User-Agent", ""), self.path,
                                     {name.lower(): value for name, value in self.headers.items()}))
                seen = site.count(path)

            route = site.routes.get(self.path) or site.routes.get(path)
            if route is not None:
                status, headers, body = route() if callable(route) else route
                payload = body.encode("utf-8") if isinstance(body, str) else body
                self.send_response(status)
                for name, value in {"Content-Length": str(len(payload)), **headers}.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(payload)
                return None

            if path == "/robots.txt" and site.robots_override is not None:
                status, body = site.robots_override
                return self._reply(status, body, content_type="text/plain; charset=utf-8")
            if path == "/flaky.html":
                if seen <= site.flaky_failures:
                    return self._reply(503, "temporarily unavailable")
                self.path = "/index.html"
            elif path == "/throttled.html":
                if seen == 1:
                    return self._reply(429, "slow down", headers={"Retry-After": "2"})
                self.path = "/index.html"
            elif path == "/broken.html":
                return self._reply(500, "server error")
            elif path == "/moved.html":
                return self._reply(302, headers={"Location": "/page-3.html"})
            elif path == "/to-private.html":
                return self._reply(302, headers={"Location": "/private/staff-picks.html"})
            elif path == "/offsite.html":
                port = self.server.server_address[1]
                return self._reply(302, headers={"Location": f"http://localhost:{port}/index.html"})
            elif path == "/loop.html":
                return self._reply(302, headers={"Location": "/loop.html"})
            elif path == "/data.bin":
                return self._reply(200, "\x00\x01", content_type="application/octet-stream")
            super().do_GET()

    return FixtureHandler


@pytest.fixture(autouse=True)
def _no_proxy_for_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make sure a proxy configured on the machine is never used for 127.0.0.1."""
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")


@pytest.fixture
def serve() -> Iterator[Callable[[Path], Site]]:
    """Factory: ``serve(directory)`` starts a fixture site and returns its :class:`Site`."""
    stack: list[Any] = []

    def start(directory: Path) -> Site:
        site = Site()
        manager = serve_directory(directory, handler_class=_handler_for(site))
        site.base_url = manager.__enter__()
        stack.append(manager)
        return site

    yield start
    for manager in reversed(stack):
        manager.__exit__(None, None, None)


@pytest.fixture
def site(serve: Callable[[Path], Site]) -> Site:
    """The bundled example site (``examples/site``)."""
    return serve(SITE_DIR)


@pytest.fixture
def make_recipe(tmp_path: Path) -> Callable[..., Recipe]:
    """Build a recipe for the fixture catalogue; keyword arguments override sections."""

    def build(start_urls: list[str], **overrides: Any) -> Recipe:
        data: dict[str, Any] = {
            "name": "test",
            "start_urls": start_urls,
            "user_agent": "scrapekit-tests/0.1",
            "request": {"rate_limit": 500, "concurrency": 4, "timeout": 5, "retries": 2, "backoff": 0.01},
            "cache": {"enabled": True, "dir": str(tmp_path / "cache")},
            "items": {
                "selector": "article.book",
                "fields": {
                    "sku": {"attr": "data-sku"},
                    "title": "h2 a",
                    "price": {"selector": ".price", "regex": r"(\d+\.\d{2})", "type": "float", "required": True},
                },
            },
            "pagination": {"next": "a.next", "max_pages": 10},
            "output": {"path": str(tmp_path / "out" / "items.csv")},
        }
        for key, value in overrides.items():
            if isinstance(value, dict) and isinstance(data.get(key), dict):
                data[key] = {**data[key], **value}
            else:
                data[key] = value
        return parse_recipe(data)

    return build

