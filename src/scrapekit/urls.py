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
_HOST = re.compile(r"[a-z0-9_]([a-z0-9._-]*[a-z0-9_])?\.?|(?=.*:)[0-9a-f:.]+")  # a name (IDNA-encoded), or IPv6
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
    try:
        parts = urlsplit(urldefrag(url).url)
    except ValueError as exc:  # a malformed host; the library's message quotes it, credentials and all
        raise ValueError(f"malformed URL: {shown(url)!r}") from exc
    if parts.scheme not in ("http", "https"):
        raise ValueError(f"not an http(s) URL: {shown(url)!r}")
    if not parts.hostname:
        raise ValueError(f"no host in URL: {shown(url)!r}")
    if "@" in parts.netloc:
        # Credentials would end up in the output, the report, the cache and the logs.
        raise ValueError(f"URLs with credentials (user:password@host) are not supported: {shown(url)!r}")
    _ = parts.port  # raises ValueError when it is not a number from 0 to 65535
    # "%2e" is just another spelling of ".", and servers resolve it like one.
    path = _ENCODED_DOT.sub(".", parts.path) or "/"
    if "/." in path:
        # Resolve "." and ".." here, the way RFC 3986 says. The HTTP client would do it too, but it turns "/a/."
        # into "/a" (not "/a/") and "/." into no path at all, which reads differently the second time round.
        path = _without_dot_segments(path)
    parts = parts._replace(netloc=parts.netloc.lower(), path=path)
    try:
        final = httpx.URL(parts.geturl())
    except httpx.InvalidURL as exc:
        raise ValueError(str(exc)) from exc
    # What is left as the host must be a name or an address. "http://<" would otherwise come out as the host
    # "%3C", and "http://a b/" as "a%20b": nothing that could be requested, and not stable when normalised again.
    if not _HOST.fullmatch(final.raw_host.decode("ascii", "replace")):
        raise ValueError(f"not a usable host name in URL: {shown(url)!r}")
    return str(final)


def _without_dot_segments(path: str) -> str:
    """Resolve the ``.`` and ``..`` segments of an absolute path (RFC 3986, section 5.2.4)."""
    kept: list[str] = []
    segments = path.split("/")[1:]
    for position, segment in enumerate(segments):
        if segment in (".", ".."):
            if segment == ".." and kept:
                kept.pop()
            if position == len(segments) - 1:  # "/a/." is the directory "/a/"
                kept.append("")
        else:
            kept.append(segment)
    return "/" + "/".join(kept)


def resolve_link(base: str, href: str) -> str:
    """Resolve a link found on a page. Raises :class:`ValueError` unless it is http(s)."""
    return normalize_url(urljoin(base, href.strip()))


def host_of(url: str) -> str:
    """Return the ``host[:port]`` part of a URL, lower-cased and without credentials."""
    return urlsplit(url).netloc.rpartition("@")[2].lower()
