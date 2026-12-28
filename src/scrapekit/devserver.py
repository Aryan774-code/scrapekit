"""A static file server bound to 127.0.0.1, for demos and tests.

scrapekit's examples and its test suite never contact a real website. They
scrape a small fixture site (``examples/site``) served by this module on the
loopback interface.
"""

from __future__ import annotations

import contextlib
import functools
import threading
from collections.abc import Iterator
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

LOOPBACK = "127.0.0.1"


class QuietHandler(SimpleHTTPRequestHandler):
    """Serves files without writing an access log line per request to stderr."""

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - signature set by the base class
        return


def make_server(
    directory: str | Path,
    port: int = 0,
    handler_class: type[SimpleHTTPRequestHandler] = QuietHandler,
) -> ThreadingHTTPServer:
    """Create (but do not start) a server for ``directory`` on 127.0.0.1.

    ``port=0`` lets the operating system pick a free port; read it back from
    ``server.server_address``.
    """
    root = Path(directory).resolve()
    if not root.is_dir():
        raise NotADirectoryError(f"not a directory: {root}")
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
) -> Iterator[str]:
    """Serve ``directory`` in a background thread; yields the base URL."""
    server = make_server(directory, port, handler_class)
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
