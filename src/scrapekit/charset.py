"""Decide which character encoding a downloaded page is in."""

from __future__ import annotations

import codecs
from collections.abc import Callable

from bs4.dammit import EncodingDetector

_BOMS = ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16"))
# Labels that browsers know and Python does not, by the Python codec they mean. The names for UTF-16 without "utf"
# in them ("unicode", "ucs-2") are left out on purpose: pages that say so are nearly always in UTF-8.
_LABELS = {label: codec for codec, labels in {
    "utf-8": "unicode-1-1-utf-8 unicode11utf8 unicode20utf8 x-unicode20utf8",
    "iso8859-2": "iso88592",
    "iso8859-3": "iso88593",
    "iso8859-4": "iso88594",
    "iso8859-5": "iso88595",
    "iso8859-6": "csiso88596e csiso88596i iso-8859-6-e iso-8859-6-i iso88596",
    "iso8859-7": "iso88597 sun_eu_greek",
    "iso8859-8": "csiso88598e csiso88598i iso88598 logical visual",
    "iso8859-10": "iso885910",
    "iso8859-13": "iso885913",
    "iso8859-14": "iso885914",
    "iso8859-15": "csisolatin9 iso885915",
    "koi8-r": "koi koi8",
    "koi8-u": "koi8-ru",
    "mac-roman": "csmacintosh mac x-mac-roman",
    "mac-cyrillic": "x-mac-cyrillic x-mac-ukrainian",
    "cp874": "dos-874 iso885911",
    "cp1250": "x-cp1250",
    "cp1251": "x-cp1251",
    "cp1252": "iso88591 x-cp1252",
    "cp1253": "x-cp1253",
    "cp1254": "iso88599 x-cp1254",
    "cp1255": "x-cp1255",
    "cp1256": "x-cp1256",
    "cp1257": "x-cp1257",
    "cp1258": "x-cp1258",
    "gb2312": "csgb2312 gb_2312 gb_2312-80",
    "gbk": "x-gbk",
    "big5": "cn-big5 x-x-big5",
    "euc_jp": "cseucpkdfmtjapanese x-euc-jp",
    "shift_jis": "x-sjis",
    "euc_kr": "csksc56011987 iso-ir-149 ks_c_5601-1989 ksc_5601 windows-949",
}.items() for label in labels.split()}
# Browsers read these encodings (by Python's name) as a larger one that contains them, and pages rely on it: for
# curly quotes and the euro sign, and for the many characters the East Asian standards left out.
_READ_AS = {
    "ascii": "cp1252", "iso8859-1": "cp1252", "iso8859-9": "cp1254", "iso8859-11": "cp874", "tis-620": "cp874",
    "gb2312": "gb18030", "gbk": "gb18030", "big5": "big5hkscs", "shift-jis": "cp932", "euc-kr": "cp949",
}
# The few characters that Python spells differently in the larger encoding. They keep the spelling of the declared
# one, so a page that is correct as declared reads the same with and without the table above.
_KEPT = {
    "gb2312": str.maketrans("\u00b7\u2014", "\u30fb\u2015"),
    "shift-jis": str.maketrans("\uff5e\u2225\uff0d\uffe0\uffe1\uffe2", "\u301c\u2016\u2212\u00a2\u00a3\u00ac"),
}
# Python codecs that no browser knows; some of them can produce text that cannot be written as UTF-8.
_NOT_FOR_PAGES = frozenset({"idna", "punycode", "raw-unicode-escape", "undefined", "unicode-escape", "utf-7"})
# The characters of a browser's Big5 that big5hkscs lacks.
_BIG5_GAPS = {b"\xa3\xe1": "\u20ac", b"\xc6\xcf": "\u5ef4", b"\xc6\xd3": "\u65e0", b"\xc6\xd5": "\u7676",
              b"\xc6\xd7": "\u96b6", b"\xc6\xde": "\u3003", b"\xc6\xdf": "\u4edd"}


def _big5_gap(pair: bytes) -> str:
    return _BIG5_GAPS.get(pair, "")


def _euc_jp_gap(pair: bytes) -> str:
    """Read a pair that EUC-JP leaves open as a browser does: as the character cp932 has in the same place.

    Python has no codec for that. ``euc_jis_2004`` has the circled numbers too, but other
    characters than a browser in the rows from 89 on.
    """
    if len(pair) < 2 or min(pair) < 0xA1 or max(pair) > 0xFE:
        return ""
    row, cell = pair[0] - 0xA0, pair[1] - 0xA0
    lead = (row - 1) // 2 + (0x81 if row <= 62 else 0xC1)
    trail = cell + 0x9E if row % 2 == 0 else cell + (0x3F if cell < 64 else 0x40)
    try:
        return bytes([lead, trail]).decode("cp932")
    except UnicodeDecodeError:
        return ""


def _filling(gap: Callable[[bytes], str]) -> Callable[[UnicodeError], tuple[str, int]]:
    """An error handler that asks ``gap`` for the pair of bytes a codec does not know, else gives U+FFFD."""
    def handler(error: UnicodeError) -> tuple[str, int]:
        if not isinstance(error, UnicodeDecodeError):
            raise error
        text = gap(error.object[error.start:error.start + 2])
        return (text, error.start + 2) if text else ("\ufffd", error.end)
    return handler


codecs.register_error("scrapekit.big5", _filling(_big5_gap))
codecs.register_error("scrapekit.euc-jp", _filling(_euc_jp_gap))
_ERRORS = {"big5hkscs": "scrapekit.big5", "euc-jp": "scrapekit.euc-jp"}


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
            read_as = _READ_AS.get(name, name)
            return body.decode(read_as, errors=_ERRORS.get(read_as, "replace")).translate(_KEPT.get(name, {}))
    except (LookupError, ValueError):  # unknown or non-text codec name
        pass
    return body.decode("utf-8", errors="replace")
