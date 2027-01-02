"""``scrapekit serve`` and the loopback file server behind it."""

from __future__ import annotations

import http.client
import socket
import sys
import threading
from collections.abc import Callable, Iterator
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

import scrapekit.cli as cli
from scrapekit.cli import main
from scrapekit.devserver import LOOPBACK, Routes, make_server, serve_directory

Link = Callable[[Path, Path], None]


def get(base_url: str, target: str) -> tuple[int, bytes]:
    """GET ``target`` exactly as written: no client-side clean-up of ``..`` segments."""
    host, port = base_url.removeprefix("http://").split(":")
    connection = http.client.HTTPConnection(host, int(port), timeout=5)
    try:
        connection.request("GET", target)
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


@pytest.fixture
def served(tmp_path: Path) -> Iterator[str]:
    """A served directory with a file next to it that must never be reachable."""
    (tmp_path / "secret.txt").write_text("TOP-SECRET", encoding="utf-8")
    root = tmp_path / "site"
    (root / "books").mkdir(parents=True)
    (root / "index.html").write_text("<h1>home</h1>", encoding="utf-8")
    (root / "books" / "one.html").write_text("<h1>one</h1>", encoding="utf-8")
    (root / "books" / "two words.html").write_text("<h1>two</h1>", encoding="utf-8")
    with serve_directory(root) as base_url:
        yield base_url


def test_files_and_the_index_page_are_served(served: str) -> None:
    assert get(served, "/") == (200, b"<h1>home</h1>")
    assert get(served, "/books/one.html") == (200, b"<h1>one</h1>")
    assert get(served, "/books/two%20words.html") == (200, b"<h1>two</h1>")
    assert get(served, "/missing.html")[0] == 404


def test_a_directory_without_an_index_page_is_listed(served: str) -> None:
    status, body = get(served, "/books/")
    assert status == 200
    assert b'href="one.html"' in body and b'href="two%20words.html"' in body
    assert b"secret" not in body
    status, body = get(served, "/books")  # without the slash: a redirect to the listing
    assert status == 301


@pytest.mark.parametrize(
    "target",
    [
        "/../secret.txt",
        "/books/../../secret.txt",
        "/%2e%2e/secret.txt",
        "/..%2fsecret.txt",
        "/books/..%2f..%2fsecret.txt",
        "/..\\secret.txt",
        "/%2e%2e%5csecret.txt",
        "//../secret.txt",
        "/books/../../../../../../../../etc/passwd",
        "/../",
    ],
)
def test_nothing_outside_the_directory_is_served(served: str, target: str) -> None:
    status, body = get(served, target)
    assert b"TOP-SECRET" not in body and b"root:" not in body
    assert b"secret.txt" not in body  # not even in a listing of the parent directory
    assert status in (200, 301, 400, 404)
    if status == 200:  # "/../" is answered like "/"
        assert body == b"<h1>home</h1>"


@pytest.fixture
def link() -> Iterator[Link]:
    """Makes a symbolic link, or on Windows a junction, which needs no special rights but must lead to a directory."""
    junctions: list[Path] = []

    def make(path: Path, target: Path) -> None:
        if sys.platform == "win32" and target.is_dir():
            import _winapi
            _winapi.CreateJunction(str(target), str(path))
            junctions.append(path)
            return
        try:
            path.symlink_to(target, target_is_directory=target.is_dir())
        except OSError as exc:
            pytest.skip(f"cannot create a symbolic link here: {exc}")

    yield make
    for path in junctions:  # so that nobody who tidies up goes through them
        path.rmdir()


@pytest.mark.parametrize("routes", [None, {"/routed.html": {"delay": 0}}])
@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_a_link_that_leads_out_of_the_directory_is_not_followed(tmp_path: Path, link: Link, method: str,
                                                                routes: dict[str, Any] | None) -> None:
    outside, root = tmp_path / "outside", tmp_path / "Site"
    for directory in (outside, root / "real"):
        directory.mkdir(parents=True)
        (directory / "page.html").write_text("TOP-SECRET" if directory == outside else "inside", encoding="utf-8")
    link(root / "out", outside)
    link(root / "in", root / "real")

    def status(target: str) -> int:
        connection = http.client.HTTPConnection("127.0.0.1", int(base.rsplit(":", 1)[1]), timeout=5)
        try:
            connection.request(method, target)
            response = connection.getresponse()
            assert b"TOP-SECRET" not in response.read()
            return response.status
        finally:
            connection.close()

    served_as = Path(str(root).swapcase()) if sys.platform == "win32" else root  # the spelling does not matter there
    with serve_directory(served_as, routes=Routes(routes) if routes else None) as base:
        assert [status(path) for path in ("/out/page.html", "/out/", "/out", "/in/../out/page.html")] == [404] * 4
        assert [status(path) for path in ("/real/page.html", "/in/page.html", "/in/", "/")] == [200] * 4
        assert status("/%00") == 404


def test_an_index_page_that_is_a_link_to_the_outside_is_not_served(tmp_path: Path, link: Link) -> None:
    (tmp_path / "secret.html").write_text("TOP-SECRET", encoding="utf-8")
    for name, target in (("bad", tmp_path / "secret.html"), ("good", tmp_path / "site" / "home.html")):
        (tmp_path / "site" / name).mkdir(parents=True)
        (tmp_path / "site" / "home.html").write_text("inside", encoding="utf-8")
        link(tmp_path / "site" / name / "index.html", target)
    with serve_directory(tmp_path / "site") as base:
        assert get(base, "/bad/")[0] == 404
        assert get(base, "/good/") == (200, b"inside")


def test_the_server_only_listens_on_loopback(tmp_path: Path) -> None:
    server = make_server(tmp_path)
    try:
        assert server.server_address[0] == LOOPBACK == "127.0.0.1"
    finally:
        server.server_close()


def test_serve_command_serves_until_it_is_stopped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                  capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "index.html").write_text("hello", encoding="utf-8")
    started = threading.Event()
    servers: list[ThreadingHTTPServer] = []

    def remember(*args: Any, **options: Any) -> ThreadingHTTPServer:
        servers.append(make_server(*args, **options))
        started.set()
        return servers[0]

    monkeypatch.setattr(cli, "make_server", remember)
    codes: list[int] = []
    thread = threading.Thread(target=lambda: codes.append(main(["serve", str(tmp_path), "--port", "0"])))
    thread.start()
    try:
        assert started.wait(5)
        port = servers[0].server_address[1]
        assert get(f"http://127.0.0.1:{port}", "/index.html") == (200, b"hello")
    finally:
        if servers:
            servers[0].shutdown()
        thread.join(5)
    assert codes == [0]
    out = capsys.readouterr().out
    assert f"Serving {tmp_path} at http://127.0.0.1:{port} (loopback only)" in out


@pytest.mark.parametrize("port", ["99999", "-1", "70000"])
def test_serve_rejects_a_port_out_of_range(tmp_path: Path, port: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["serve", str(tmp_path), "--port", port]) == 2
    err = capsys.readouterr().err
    assert f"error: cannot serve {tmp_path} on port {port}" in err and "Traceback" not in err


def test_serve_rejects_a_port_that_is_not_a_number(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["serve", str(tmp_path), "--port", "http"])
    assert excinfo.value.code == 2
    assert "invalid int value" in capsys.readouterr().err


@pytest.mark.skipif(sys.platform == "win32", reason="Windows lets a second socket bind a port that is in use")
def test_serve_reports_a_port_in_use(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with socket.socket() as taken:
        taken.bind((LOOPBACK, 0))
        taken.listen(1)
        port = taken.getsockname()[1]
        assert main(["serve", str(tmp_path), "--port", str(port)]) == 2
    assert f"cannot serve {tmp_path} on port {port}" in capsys.readouterr().err


def test_serve_reports_a_missing_directory(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["serve", str(tmp_path / "nowhere")]) == 2
    assert "not a directory" in capsys.readouterr().err
