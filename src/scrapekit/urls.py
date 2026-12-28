"""URL normalisation shared by the recipe, the fetcher and the crawl loop.

robots.txt rules, rate-limit buckets, the cache and the visited set must all
look at the URL that is really going to be requested. The HTTP client resolves
``..`` segments, lower-cases hosts and drops default ports on its own, so the
same clean-up is done here first: otherwise ``/public/../private/`` would pass
a check for ``/public/`` and then be requested as ``/private/``.
"""

from __future__ import annotations

import re
from urllib.parse import urldefrag, urljoin, urlsplit

import httpx

_ENCODED_DOT = re.compile("%2e", re.IGNORECASE)
# Everything between "//" and the last "@" of the authority. Passwords may contain "@" and spaces.
_USERINFO = re.compile(r"(?<=//)[^/?#]*@")
_SHOWN = 200  # characters of an unusable URL that are put into a message


def redact_url(url: object) -> str:
    """Return ``url`` as text with any ``user:password@`` part replaced by ``***@``.

    Used wherever a URL that failed validation is put into a message, a log
    line or the run report, so that credentials are never written out.
    """
    return _USERINFO.sub("***@", str(url))


def shown(url: object) -> str:
    """A redacted and shortened form of ``url`` for messages.

    The redaction comes first: cutting first could cut off the ``@`` that
    marks the credentials, and what is left of them would be shown.
    """
    return redact_url(url)[:_SHOWN]


def normalize_url(url: str) -> str:
    """Return ``url`` in the form it is requested in, without its fragment.

    Raises :class:`ValueError` when it is not a usable absolute http(s) URL, or
    when it carries credentials (``http://user:password@host/``). The message
    never contains the credentials.
    """
    parts = urlsplit(urldefrag(url).url)  # raises ValueError for a malformed host
    if parts.scheme not in ("http", "https"):
        raise ValueError(f"not an http(s) URL: {shown(url)!r}")
    if not parts.hostname:
        raise ValueError(f"no host in URL: {shown(url)!r}")
    if "@" in parts.netloc:
        # Credentials would end up in the output, the report, the cache and the logs.
        raise ValueError(f"URLs with credentials (user:password@host) are not supported: {shown(url)!r}")
    _ = parts.port  # raises ValueError when it is not a number from 0 to 65535
    # "%2e" is just another spelling of ".", and servers resolve it like one.
    parts = parts._replace(path=_ENCODED_DOT.sub(".", parts.path) or "/")
    try:
        return str(httpx.URL(parts.geturl()))
    except httpx.InvalidURL as exc:
        raise ValueError(str(exc)) from exc


def resolve_link(base: str, href: str) -> str:
    """Resolve a link found on a page. Raises :class:`ValueError` unless it is http(s)."""
    return normalize_url(urljoin(base, href.strip()))


def host_of(url: str) -> str:
    """Return the ``host[:port]`` part of a URL, lower-cased and without credentials."""
    return urlsplit(url).netloc.rpartition("@")[2].lower()
