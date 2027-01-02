"""A static file server bound to 127.0.0.1, for demos and tests.

scrapekit's examples and its test suite never contact a real website. They
scrape small fixture sites (``examples/site``, ``examples/shapes``) served by
this module on the loopback interface.

A real site does more than hand out files: it redirects, fails, answers
slowly, and sends headers that a file cannot carry. :class:`Routes` describes
such behaviour for single paths, in a JSON file that ``scrapekit serve
--routes`` reads::

    {
      "/old.html":   {"redirect": "/new.html", "status": 301},
      "/flaky.html": {"status": 503, "fail_first": 2},
      "/busy.html":  {"status": 429, "fail_first": 1, "headers": {"Retry-After": "3"}},
      "/dead.html":  {"status": 500},
      "/slow.html":  {"delay": 0.5},
      "/sjis.html":  {"headers": {"Content-Type": "text/html; charset=shift_jis"}}
    }

Paths without an entry are served as plain files.
"""

from __future__ import annotations

import contextlib
import functools
import json
import posixpath
import threading
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

LOOPBACK = "127.0.0.1"
MAX_DELAY = 30.0
_RULE_KEYS = {"redirect", "status", "fail_first", "delay", "headers"}
_CONTENT_TYPES = {".html": "text/html", ".htm": "text/html", ".xml": "application/xml", ".txt": "text/plain",
                  ".json": "application/json"}


@dataclass(frozen=True)
class Reply:
    """What to answer one request with."""

    status: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    delay: float = 0.0  # seconds to wait before answering


def _is_inside(root: Path, target: Path) -> bool:
    """True when ``target`` is in ``root`` once every link on the way (symbolic links, junctions) is followed."""
    if "\0" in str(target):  # no file has one in its name, and the functions below disagree about what to do then
        return False
    try:
        return target.resolve().is_relative_to(root.resolve())
    except (OSError, RuntimeError):  # no access, or a link that leads to itself
        return False


def static_reply(root: Path, path: str) -> Reply:
    """Answer ``path`` (the path part of a URL) with the file it names under ``root``.

    A directory is answered with its ``index.html``. Nothing outside ``root``
    is ever read.
    """
    parts = [part for part in posixpath.normpath(unquote(path)).split("/") if part not in ("", ".", "..")]
    if any("\\" in part or ":" in part or "\0" in part for part in parts):  # no drive letters, no other separators
        return Reply(404, {"Content-Type": "text/plain"}, b"not found")
    target = root.joinpath(*parts)
    if target.is_dir():
        target = target / "index.html"
    try:
        if not _is_inside(root, target):  # a link that points out of the directory
            raise FileNotFoundError(path)
        body = target.read_bytes()
    except OSError:
        return Reply(404, {"Content-Type": "text/plain"}, b"not found")
    return Reply(200, {"Content-Type": _CONTENT_TYPES.get(target.suffix.lower(), "application/octet-stream")}, body)


class Routes:
    """Per-path behaviour on top of the files of a directory. Counts the requests it sees."""

    def __init__(self, rules: Mapping[str, Mapping[str, Any]] | None = None) -> None:
        self.rules: dict[str, dict[str, Any]] = {}
        for path, rule in (rules or {}).items():
            self.rules[path] = self._checked(path, rule)
        self._hits: dict[str, int] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _checked(path: object, rule: object) -> dict[str, Any]:
        if not isinstance(path, str) or not path.startswith("/") or "?" in path:
            raise ValueError(f"route {path!r}: a route is a URL path that starts with '/' and has no query string")
        if not isinstance(rule, dict):
            raise ValueError(f"route {path}: must be a mapping")
        unknown = sorted(set(map(str, rule)) - _RULE_KEYS)
        if unknown:
            raise ValueError(f"route {path}: unknown key '{unknown[0]}' (known: {', '.join(sorted(_RULE_KEYS))})")
        status = rule.get("status")
        if status is not None and (isinstance(status, bool) or not isinstance(status, int) or not 200 <= status <= 599):
            raise ValueError(f"route {path}: status must be a number from 200 to 599")
        redirect = rule.get("redirect")
        if redirect is not None and (not isinstance(redirect, str) or not redirect):
            raise ValueError(f"route {path}: redirect must be the URL to send the client to")
        fail_first = rule.get("fail_first")
        if fail_first is not None and (isinstance(fail_first, bool) or not isinstance(fail_first, int)
                                       or fail_first < 1 or status is None or redirect is not None):
            raise ValueError(f"route {path}: fail_first must be a number >= 1 and needs a status (and no redirect)")
        delay = rule.get("delay", 0)
        if isinstance(delay, bool) or not isinstance(delay, (int, float)) or not 0 <= delay <= MAX_DELAY:
            raise ValueError(f"route {path}: delay must be a number of seconds from 0 to {MAX_DELAY:g}")
        headers = rule.get("headers", {})
        if not isinstance(headers, dict) or not all(
                isinstance(name, str) and isinstance(value, str) and name and (name + value).isascii()
                and (name + value).isprintable() for name, value in headers.items()):
            raise ValueError(f"route {path}: headers must be a mapping of header name -> one line of ASCII text")
        return dict(rule)

    @classmethod
    def load(cls, path: str | Path) -> "Routes":
        """Read a routes file. Raises :class:`ValueError` with a message that names the problem."""
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except OSError as exc:
            raise ValueError(f"cannot read routes file {path}: {exc.strerror or exc}") from exc
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"routes file {path} is not valid JSON ({exc})") from exc
        if not isinstance(data, dict):
            raise ValueError(f"routes file {path} must be a JSON object of path -> rule")
        try:
            return cls(data)
        except ValueError as exc:
            raise ValueError(f"routes file {path}: {exc}") from exc

    def hits(self, path: str) -> int:
        """How often ``path`` was asked for (only counted for paths that have a rule)."""
        return self._hits.get(path, 0)

    def reply(self, root: Path, target: str) -> Reply | None:
        """The reply for a request target (path plus optional query), or ``None`` when no rule covers it."""
        path = urlsplit(target).path
        rule = self.rules.get(path)
        if rule is None:
            return None
        with self._lock:
            self._hits[path] = seen = self._hits.get(path, 0) + 1
        delay = float(rule.get("delay", 0))
        headers = dict(rule.get("headers", {}))
        if rule.get("redirect") is not None:
            return Reply(int(rule.get("status", 302)), {**headers, "Location": rule["redirect"]}, delay=delay)
        status = rule.get("status")
        if status is not None and seen <= rule.get("fail_first", seen):
            return Reply(int(status), {"Content-Type": "text/plain", **headers}, f"HTTP {status}".encode(), delay)
        plain = static_reply(root, path)
        return Reply(plain.status, {**plain.headers, **headers}, plain.body, delay)

    def respond(self, root: Path, target: str) -> Reply:
        """Like :meth:`reply`, with the plain file as the answer for paths without a rule."""
        return self.reply(root, target) or static_reply(root, urlsplit(target).path)


class QuietHandler(SimpleHTTPRequestHandler):
    """Serves files without writing an access log line per request to stderr."""

    routes: Routes | None = None

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - signature set by the base class
        return

    def do_GET(self) -> None:  # noqa: N802 - name set by the base class
        reply = self.routes.reply(Path(self.directory), self.path) if self.routes is not None else None
        if reply is None:
            super().do_GET()
            return
        if reply.delay:
            time.sleep(reply.delay)
        self.send_response(reply.status)
        for name, value in {**reply.headers, "Content-Length": str(len(reply.body))}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(reply.body)

    def send_head(self) -> Any:
        """Answer GET and HEAD for a plain file, unless a link leads out of the directory: then there is no such file."""
        root, target = Path(self.directory), Path(self.translate_path(self.path))
        candidates = [target]
        if _is_inside(root, target) and target.is_dir():  # answered with its index page, which can be a link as well
            candidates += [target / name for name in getattr(self, "index_pages", ("index.html", "index.htm"))]
        if not all(_is_inside(root, path) for path in candidates):
            self.send_error(404, "File not found")
            return None
        return super().send_head()


def make_server(
    directory: str | Path,
    port: int = 0,
    handler_class: type[SimpleHTTPRequestHandler] = QuietHandler,
    routes: Routes | None = None,
) -> ThreadingHTTPServer:
    """Create (but do not start) a server for ``directory`` on 127.0.0.1.

    ``port=0`` lets the operating system pick a free port; read it back from
    ``server.server_address``. ``routes`` adds per-path behaviour.
    """
    root = Path(directory).resolve()
    if not root.is_dir():
        raise NotADirectoryError(f"not a directory: {root}")
    if routes is not None:
        handler_class = type("RoutedHandler", (handler_class,), {"routes": routes})
    handler = functools.partial(handler_class, directory=str(root))
    return ThreadingHTTPServer((LOOPBACK, port), handler)


def base_url(server: ThreadingHTTPServer) -> str:
    """Return ``http://127.0.0.1:<port>`` for a server."""
    return f"http://{LOOPBACK}:{server.server_address[1]}"


@contextlib.contextmanager
def serve_directory(
    directory: str | Path,
    port: int = 0,
    handler_class: type[SimpleHTTPRequestHandler] = QuietHandler,
    routes: Routes | None = None,
) -> Iterator[str]:
    """Serve ``directory`` in a background thread; yields the base URL."""
    server = make_server(directory, port, handler_class, routes)
    thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.05},  # makes shutdown() return quickly
        name="scrapekit-devserver",
        daemon=True,
    )
    thread.start()
    try:
        yield base_url(server)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
