"""Decide which character encoding a downloaded page is in."""

from __future__ import annotations

import codecs

from bs4.dammit import EncodingDetector

_BOMS = ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16"))
# Browsers read these labels as windows-1252, and pages rely on it for curly quotes.
_LATIN_1 = frozenset({"iso-8859-1", "iso8859-1", "latin-1", "latin1", "ascii", "us-ascii"})
# Python codecs that no browser knows; some of them can produce text that cannot be written as UTF-8.
_NOT_FOR_PAGES = frozenset({"idna", "punycode", "raw-unicode-escape", "undefined", "unicode-escape", "utf-7"})


def decode_body(body: bytes, header_charset: str | None = None) -> str:
    """Decode a page: byte order mark, ``Content-Type`` charset, ``<meta>`` declaration, then UTF-8.

    Bytes that do not fit the encoding are replaced, never fatal.
    """
    for bom, encoding in _BOMS:
        if body.startswith(bom):
            return body.decode(encoding, errors="replace")
    declared = header_charset
    if not declared:
        declared = EncodingDetector.find_declared_encoding(body, is_html=True)
        if declared and declared.lower().startswith("utf-16"):
            declared = None  # the declaration was readable as ASCII, so it cannot be true
    encoding = (declared or "utf-8").strip().lower()
    if encoding in _LATIN_1:
        encoding = "cp1252"
    try:
        if codecs.lookup(encoding).name.replace("_", "-") not in _NOT_FOR_PAGES:
            return body.decode(encoding, errors="replace")
    except (LookupError, ValueError):  # unknown or non-text codec name
        pass
    return body.decode("utf-8", errors="replace")
