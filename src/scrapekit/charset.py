"""Decide which character encoding a downloaded page is in."""

from __future__ import annotations

import codecs
import re
from collections.abc import Callable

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

# -- the encoding a page says it is in

_XML_DECLARATION = re.compile(rb"""\s*<\?[^>]*?encoding\s*=\s*["']([^"'>]*)["']""", re.IGNORECASE)
# What can begin at a "<": a comment, a declaration, or the name of a tag.
_MARKUP = re.compile(rb"<(?:(?P<comment>!--)|[!?]|(?P<end>/?)(?P<name>[a-z][^\s/>]*)|\s+(?P<spaced>meta)\b)",
                     re.IGNORECASE)
_COMMENT_END = re.compile(rb"--!?>")
_TAG_STEP = re.compile(rb"""=\s*(["'])|>""")  # a quote only opens a value right after "="
_ATTRIBUTE = re.compile(rb"""([^\s/>=][^\s/>=]*)\s*(?:=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]*)))?""")
_CONTENT_CHARSET = re.compile(rb"""charset\s*=\s*["']?([^\s;"']+)""", re.IGNORECASE)
# A content type and nothing else, which is how a tag without http-equiv can still be told from a description.
_ONLY_A_CHARSET = re.compile(rb"""\s*(?:[\w.+-]+/[\w.+-]+\s*[;,]?)?\s*charset\s*=\s*["']?([^\s;"']+)["']?\s*;?\s*""",
                             re.IGNORECASE)
_TEXT_ONLY = frozenset({b"script", b"style", b"title", b"textarea", b"xmp", b"iframe", b"noembed", b"noframes"})
_IN_HEAD = _TEXT_ONLY - {b"textarea", b"xmp", b"iframe"} | {
    b"html", b"head", b"base", b"basefont", b"bgsound", b"link", b"meta", b"noscript", b"template"}


def _tag_end(body: bytes, position: int) -> int | None:
    """Where the tag ends whose attributes begin at ``position``; ``None`` when one of its quotes is never closed.

    A ``>`` inside a quoted value does not end the tag.
    """
    while (step := _TAG_STEP.search(body, position)) is not None:
        if step.group(1) is None:
            return step.start()
        closing = body.find(step.group(1), step.end())
        if closing < 0:
            return None
        position = closing + 1
    return len(body)


def _charset_of(attributes: bytes) -> tuple[str | None, bool]:
    """The encoding that the attributes of a ``<meta>`` tag name, and whether a browser would go by it."""
    values: dict[bytes, bytes] = {}
    for name, *value in _ATTRIBUTE.findall(attributes):
        values.setdefault(name.lower(), b"".join(value))
    charset = values.get(b"charset")
    if charset is not None:
        # Cut at what no name contains: with a quote that is never closed, the value is the rest of the tag.
        label = re.split(rb"""[ /;'">]""", charset.lstrip(b" \t\r\n\"'"), maxsplit=1)[0]
        return label.decode("ascii", "replace"), True
    content = values.get(b"content", b"")
    pragma = values.get(b"http-equiv", b"").strip().lower() == b"content-type"
    found = _CONTENT_CHARSET.search(content) if pragma else _ONLY_A_CHARSET.fullmatch(content.strip()[:200])
    return (found.group(1).decode("ascii", "replace") if found else None), pragma


def _codec_of(label: str) -> str | None:
    """Python's name of the codec for an encoding label, or ``None`` for a label that means nothing here."""
    label = label.strip().lower()
    try:
        name = codecs.lookup(_LABELS.get(label, label)).name.replace("_", "-")
        if name in _NOT_FOR_PAGES:
            return None
        b"a".decode(name, "replace")  # fails for a codec that is not about text, such as "hex"
    except (LookupError, ValueError):
        return None
    return name


def _declared_in_meta(body: bytes) -> str | None:
    """The codec that the ``<meta>`` tags of a page declare.

    The HTML standard lets a browser look at the first 1024 bytes before it
    parses a page, and change its mind when the parser meets a tag later on.
    This is one pass that gives the same answer for a tag anywhere in the head:
    it goes on until the head is over, and through the first 2048 bytes (or 5
    percent) of the page in any case. Comments, scripts, styles and the title
    only contain text, and a name that is no encoding is passed over. Every step
    begins where the one before it ended, so the time grows with the size of the
    head and not with its square.
    """
    at_least = max(2048, len(body) // 20)
    position, in_head, quotes_close = 0, True, True
    second_choice: str | None = None
    unclosed: set[bytes] = set()
    while (markup := _MARKUP.search(body, position)) is not None and (in_head or markup.start() < at_least):
        if markup["comment"]:
            if body.startswith((b">", b"->"), markup.end()):  # "<!-->" and "<!--->" are complete comments
                position = markup.end()
                continue
            closing = _COMMENT_END.search(body, markup.end())
            if closing is None:
                break  # the rest of the page is a comment
            position = closing.end()
            continue
        name = (markup["name"] or markup["spaced"] or b"").lower()
        if not name:  # <!doctype ...>, <?xml ...?>
            position = body.find(b">", markup.end())
            if position < 0:
                break
            continue
        tag_end = _tag_end(body, markup.end()) if quotes_close else None
        if tag_end is None:  # to a browser the rest of the page is this tag; go on with the next ">" instead
            quotes_close = False
            tag_end = body.find(b">", markup.end())
        position = end = tag_end if tag_end >= 0 else len(body)
        if markup["end"]:
            in_head = in_head and name != b"head"
            continue
        in_head = in_head and name in _IN_HEAD
        if name == b"meta":
            label, certain = _charset_of(body[markup.end():end])
            codec = _codec_of(label) if label else None
            if codec is not None and codec.startswith("utf-16"):
                codec = "utf-8"  # the declaration was readable as ASCII, so it cannot be true
            if codec is not None and certain:
                return codec
            second_choice = second_choice or codec
        elif name in _TEXT_ONLY and name not in unclosed:
            text_end = re.compile(rb"</" + name + rb"(?=[\s/>])", re.IGNORECASE).search(body, end)
            if text_end is None:
                unclosed.add(name)  # read what follows as markup; do not search the whole page for the next one
            else:
                position = text_end.start()
    return second_choice


def _declared_in_xml(body: bytes) -> str | None:
    """The codec that the ``<?xml ... encoding="..."?>`` line of a document names."""
    declaration = _XML_DECLARATION.match(body, 0, 1024)
    codec = _codec_of(declaration.group(1).decode("ascii", "replace")) if declaration else None
    return None if codec is None or codec.startswith("utf-16") else codec


def decode_body(body: bytes, header_charset: str | None = None, *, is_xml: bool = False) -> str:
    """Decode a page: byte order mark, ``Content-Type`` charset, ``<meta>`` declaration, then UTF-8.

    An XML declaration is the last resort for HTML, as in a browser, and comes
    before ``<meta>`` when the server says that the document is XML (``is_xml``).
    A label that is no encoding counts as none. Labels mean what they mean to a
    browser: ``gb2312``, for example, is read as the larger GB 18030. Bytes that
    do not fit the encoding are replaced, never fatal.
    """
    for bom, encoding in _BOMS:
        if body.startswith(bom):
            return body.decode(encoding, errors="replace")
    name = _codec_of(header_charset) if header_charset else None
    for declared in (_declared_in_xml, _declared_in_meta) if is_xml else (_declared_in_meta, _declared_in_xml):
        name = name or declared(body)
    name = name or "utf-8"
    read_as = _READ_AS.get(name, name)
    try:
        return body.decode(read_as, errors=_ERRORS.get(read_as, "replace")).translate(_KEPT.get(name, {}))
    except (LookupError, ValueError):  # a codec that cannot cope with the error handler
        return body.decode("utf-8", errors="replace")
