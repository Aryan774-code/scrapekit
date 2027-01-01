"""Decide which character encoding a downloaded page is in."""

from __future__ import annotations

import codecs

from bs4.dammit import EncodingDetector

_BOMS = ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16"))
# Labels that pages use and Python does not know.
_LABELS = {"x-sjis": "shift_jis", "x-gbk": "gbk", "x-euc-jp": "euc_jp", "x-cp1252": "cp1252"}
# Browsers read these encodings (by Python's name) as a larger one that contains them, and pages rely on it: for
# curly quotes and the euro sign, and for the many characters the East Asian standards left out.
_READ_AS = {
    "ascii": "cp1252", "iso8859-1": "cp1252", "iso8859-9": "cp1254", "iso8859-11": "cp874", "tis-620": "cp874",
    "gb2312": "gb18030", "gbk": "gb18030", "shift-jis": "cp932", "euc-kr": "cp949",
}
# The few characters that Python spells differently in the larger encoding. They keep the spelling of the declared
# one, so a page that is correct as declared reads the same with and without the table above.
_KEPT = {
    "gb2312": str.maketrans("\u00b7\u2014", "\u30fb\u2015"),
    "shift-jis": str.maketrans("\uff5e\u2225\uff0d\uffe0\uffe1\uffe2", "\u301c\u2016\u2212\u00a2\u00a3\u00ac"),
}
# Python codecs that no browser knows; some of them can produce text that cannot be written as UTF-8.
_NOT_FOR_PAGES = frozenset({"idna", "punycode", "raw-unicode-escape", "undefined", "unicode-escape", "utf-7"})


def decode_body(body: bytes, header_charset: str | None = None) -> str:
    """Decode a page: byte order mark, ``Content-Type`` charset, ``<meta>`` declaration, then UTF-8.

    Labels mean what they mean to a browser: ``gb2312``, for example, is read as
    the larger GB 18030. Bytes that do not fit the encoding are replaced, never
    fatal.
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
    try:
        name = codecs.lookup(_LABELS.get(encoding, encoding)).name.replace("_", "-")
        if name not in _NOT_FOR_PAGES:
            return body.decode(_READ_AS.get(name, name), errors="replace").translate(_KEPT.get(name, {}))
    except (LookupError, ValueError):  # unknown or non-text codec name
        pass
    return body.decode("utf-8", errors="replace")
