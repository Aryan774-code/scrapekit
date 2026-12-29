"""The demo site and recipe that are installed with scrapekit.

``site/`` is a copy of ``examples/site`` from the repository (a test keeps
the two identical) and ``recipe.yml`` scrapes it. They are package data, so
``scrapekit demo-site`` works from an installed wheel, without a clone.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from pathlib import Path

from scrapekit.devserver import serve_directory

_HERE = Path(__file__).resolve().parent


def demo_site_dir() -> Path:
    """The directory of the bundled demo site."""
    return _HERE / "site"


def demo_recipe_path() -> Path:
    """The recipe that scrapes the bundled demo site; pass ``{"base_url": ...}`` as its variables."""
    return _HERE / "recipe.yml"


@contextlib.contextmanager
def demo_site(port: int = 0) -> Iterator[str]:
    """Serve the bundled demo site on 127.0.0.1 in a background thread; yields ``http://127.0.0.1:<port>``.

    ``port=0`` picks a free port. The server stops when the ``with`` block
    ends. There is no way to make it listen on another address.
    """
    with serve_directory(demo_site_dir(), port=port) as url:
        yield url
