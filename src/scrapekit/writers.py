"""Write extracted items as CSV or JSON Lines.

Nothing here writes straight to the output file. :func:`write_items` writes a
temporary file next to it and renames that over the target, so a failure half
way leaves the earlier output as it was. :class:`ItemStream` is what a crawl
uses: it appends the items of each page to ``<output>.part`` as soon as the
page is done, keeps a small journal beside it so that an interrupted run can
be continued, and renames the part file to the output when the crawl ends.
"""

from __future__ import annotations

import csv
import io
import json
import os
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import IO, Any, BinaryIO

from scrapekit.fetcher import UrlRecord
from scrapekit.results import DetailProblem

LIST_SEPARATOR = " | "
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
OUTPUT_FORMATS = ("csv", "jsonl")
JOURNAL_VERSION = 1


def _csv_cell(value: Any, escape_formulas: bool = False) -> Any:
    """Flatten a value for CSV: lists are joined, ``None`` becomes an empty cell."""
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        value = LIST_SEPARATOR.join(str(part) for part in value)
    if escape_formulas and isinstance(value, str) and value.startswith(FORMULA_PREFIXES):
        return f"'{value}"
    return value


def _csv_line(cells: Sequence[Any]) -> bytes:
    buffer = io.StringIO(newline="")
    csv.writer(buffer).writerow(cells)
    return buffer.getvalue().encode("utf-8")


def header_bytes(fieldnames: Sequence[str], output_format: str) -> bytes:
    """What an output file starts with: the CSV header row, or nothing for JSON Lines."""
    return _csv_line(list(fieldnames)) if output_format == "csv" else b""


def row_bytes(item: dict[str, Any], fieldnames: Sequence[str], output_format: str, *,
              escape_formulas: bool = False) -> bytes:
    """One item as a complete line of the output file."""
    if output_format == "csv":
        return _csv_line([_csv_cell(item.get(name), escape_formulas) for name in fieldnames])
    if output_format == "jsonl":
        return (json.dumps({name: item.get(name) for name in fieldnames}, ensure_ascii=False) + "\n").encode("utf-8")
    raise ValueError(f"unsupported output format: {output_format}")


def write_atomically(path: Path, chunks: Iterable[bytes]) -> None:
    """Write ``chunks`` to ``path`` so that the file is either the old one or the complete new one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with temporary.open("wb") as handle:
            for chunk in chunks:
                handle.write(chunk)
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _write(items: Iterable[dict[str, Any]], fieldnames: Sequence[str], path: Path, output_format: str,
           escape_formulas: bool = False) -> int:
    count = 0

    def chunks() -> Iterator[bytes]:
        nonlocal count
        yield header_bytes(fieldnames, output_format)
        for item in items:
            yield row_bytes(item, fieldnames, output_format, escape_formulas=escape_formulas)
            count += 1

    write_atomically(path, chunks())
    return count


def write_csv(items: Iterable[dict[str, Any]], fieldnames: Sequence[str], path: Path, *,
              escape_formulas: bool = False) -> int:
    """Write items to ``path`` as UTF-8 CSV with a header row. Returns the row count.

    ``escape_formulas`` puts an apostrophe in front of text that a spreadsheet
    would otherwise evaluate as a formula. Numbers are never changed.
    """
    return _write(items, fieldnames, path, "csv", escape_formulas)


def write_jsonl(items: Iterable[dict[str, Any]], fieldnames: Sequence[str], path: Path) -> int:
    """Write items to ``path`` as JSON Lines (one object per line). Returns the row count."""
    return _write(items, fieldnames, path, "jsonl")


def write_items(items: Iterable[dict[str, Any]], fieldnames: Sequence[str], path: str | Path,
                output_format: str, *, escape_formulas: bool = False) -> int:
    """Dispatch to the writer for ``output_format`` (``csv`` or ``jsonl``)."""
    if output_format not in OUTPUT_FORMATS:
        raise ValueError(f"unsupported output format: {output_format}")
    return _write(items, fieldnames, Path(path), output_format, escape_formulas)


# -- streaming output --------------------------------------------------------


@dataclass
class ChainProgress:
    """How far the chain of one start URL got, as far as the part file knows."""

    index: int = 0  # pages of this chain that are in the part file
    next_url: str | None = None  # where it continues; only meaningful when index > 0
    previous_hash: str = ""  # template pagination: digest of the last page, to notice a repeated one
    done: bool = False


@dataclass
class ResumePoint:
    """What the journal of an interrupted run says."""

    seeds: list[str]
    chains: list[ChainProgress]
    visited: set[str] = field(default_factory=set)
    items: int = 0
    pages: int = 0  # listing pages in the part file; they count towards request.max_total_pages
    dropped: int = 0  # items of those pages that were left out because a required field had no value
    failed: list[UrlRecord] = field(default_factory=list)  # requests that failed, each once
    problems: list[DetailProblem] = field(default_factory=list)  # items in the part file without detail fields


def part_path_for(path: Path) -> Path:
    """Where the items of a run that has not finished are kept."""
    return path.with_name(f"{path.name}.part")


def journal_path_for(path: Path) -> Path:
    """Where the progress notes of a run that has not finished are kept."""
    return path.with_name(f"{path.name}.resume.jsonl")


def _failures(failed: Sequence[UrlRecord], problems: Sequence[DetailProblem] = ()) -> dict[str, Any]:
    """What a journal line says about failures: nothing when there are none."""
    entry = {"failed": [asdict(record) for record in failed], "problems": [asdict(problem) for problem in problems]}
    return {key: value for key, value in entry.items() if value}


class ItemStream:
    """Appends items page by page to ``<path>.part`` and renames it to ``path`` at the end.

    The part file is always a valid prefix of the final file: whole lines
    only, starting with the CSV header. After every page one line goes into
    the journal ``<path>.resume.jsonl`` saying how long the part file is now,
    where each chain continues and what failed. :meth:`resume` reads that
    journal back and cuts the part file to the last length the journal vouches
    for.
    """

    def __init__(self, path: str | Path, output_format: str, fieldnames: Sequence[str], *,
                 escape_formulas: bool = False) -> None:
        if output_format not in OUTPUT_FORMATS:
            raise ValueError(f"unsupported output format: {output_format}")
        self.path = Path(path)
        self.part_path = part_path_for(self.path)
        self.journal_path = journal_path_for(self.path)
        self.output_format = output_format
        self.fieldnames = list(fieldnames)
        self.escape_formulas = escape_formulas
        self.items = 0  # items in the part file
        self._part: BinaryIO | None = None
        self._journal: BinaryIO | None = None
        self._size = 0

    # -- starting ----------------------------------------------------------

    def check_writable(self) -> None:
        """Raise :class:`OSError` now if the part file cannot be created. Existing content is kept."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.part_path.open("ab"):
            pass

    def has_leftovers(self) -> bool:
        """True when an earlier run finished at least one page without finishing as a whole.

        A part file that only holds the CSV header, with a journal that only
        has its first line, is what a run leaves that was stopped before its
        first page: there is nothing in it to continue from.
        """
        if not self.part_path.is_file():
            return False
        try:
            with self.journal_path.open("rb") as journal:
                return sum(1 for _, _ in zip(range(2), journal)) == 2
        except OSError:
            return False

    def start(self, fingerprint: str, seeds: Sequence[str], *, failed: Sequence[UrlRecord] = ()) -> None:
        """Begin a new part file and journal, replacing whatever an earlier run left.

        ``failed`` are the requests that already failed while the start URLs were looked up.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        header = header_bytes(self.fieldnames, self.output_format)
        self._part = self.part_path.open("wb")
        self._part.write(header)
        self._part.flush()
        self._size = len(header)
        self.items = 0
        self._journal = self.journal_path.open("wb")
        self._note({"scrapekit_journal": JOURNAL_VERSION, "fingerprint": fingerprint, "seeds": list(seeds),
                    "size": self._size, **_failures(failed)})

    def resume(self, fingerprint: str) -> ResumePoint | None:
        """Continue the part file of an interrupted run.

        Returns ``None`` when there is nothing usable to continue. Raises
        :class:`ValueError` when the journal belongs to a different recipe.
        """
        entries = self._read_journal()
        if not entries or entries[0].get("scrapekit_journal") != JOURNAL_VERSION:
            return None
        head = entries[0]
        if head.get("fingerprint") != fingerprint:
            raise ValueError("the recipe or the output format changed since the interrupted run")
        seeds = head.get("seeds")
        if not isinstance(seeds, list) or not all(isinstance(seed, str) for seed in seeds):
            return None
        point = ResumePoint(seeds=seeds, chains=[ChainProgress() for _ in seeds])
        size = head.get("size")
        failed: dict[tuple[str, str], UrlRecord] = {}  # a detail page is noted with every page that links to it
        try:
            for entry in entries:  # journals of scrapekit 0.4.1 and older name no failures
                for record in (UrlRecord(**fields) for fields in entry.get("failed", ())):
                    failed[record.kind, record.url] = record
                point.problems.extend(DetailProblem(**fields) for fields in entry.get("problems", ()))
            point.failed.extend(failed.values())
            for entry in entries[1:]:
                chain = point.chains[entry["chain"]]
                if entry.get("done"):
                    chain.done = True
                    point.visited.update(entry.get("visited", ()))
                    continue
                chain.index, chain.next_url = int(entry["index"]), entry["next"]
                chain.previous_hash = str(entry.get("hash") or "")
                point.visited.update(entry["visited"])
                point.items += int(entry["items"])
                point.dropped += int(entry.get("dropped", 0))  # not in journals of scrapekit 0.4.3 and older
                point.pages += 1
                size = entry["size"]
            if not isinstance(size, int) or self.part_path.stat().st_size < size:
                return None  # the part file is shorter than the journal says: do not trust either
        except (KeyError, IndexError, TypeError, ValueError, OSError):
            return None

        self._part = self.part_path.open("r+b")
        self._part.truncate(size)  # drop rows the journal does not know about, or a line cut in half
        self._part.seek(size)
        self._size = size
        self.items = point.items
        self._journal = self.journal_path.open("ab")
        return point

    def _read_journal(self) -> list[dict[str, Any]]:
        try:
            lines = self.journal_path.read_bytes().splitlines()
        except OSError:
            return []
        entries: list[dict[str, Any]] = []
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:
                break  # a line cut in half by a crash; everything before it is good
            if not isinstance(entry, dict):
                break
            entries.append(entry)
        return entries

    # -- writing -----------------------------------------------------------

    def write_page(self, chain: int, items: Sequence[dict[str, Any]], *, visited: Sequence[str],
                   next_url: str | None, index: int, previous_hash: str = "", failed: Sequence[UrlRecord] = (),
                   problems: Sequence[DetailProblem] = (), dropped: int = 0) -> None:
        """Append the items of one finished page and note the progress of its chain and what failed on it."""
        if self._part is None:
            raise RuntimeError("ItemStream.start() or resume() must be called first")
        data = b"".join(row_bytes(item, self.fieldnames, self.output_format, escape_formulas=self.escape_formulas)
                        for item in items)
        self._part.write(data)
        self._part.flush()
        self._size += len(data)
        self.items += len(items)
        self._note({"chain": chain, "visited": list(visited), "next": next_url, "index": index,
                    "hash": previous_hash, "items": len(items), "dropped": dropped, "size": self._size,
                    **_failures(failed, problems)})

    def finish_chain(self, chain: int, *, failed: Sequence[UrlRecord] = (), visited: Sequence[str] = ()) -> None:
        """Note that the chain of one start URL will not produce anything more, and the failure that ended it."""
        self._note({"chain": chain, "done": True, **({"visited": list(visited)} if visited else {}),
                    **_failures(failed)})

    def _note(self, entry: dict[str, Any]) -> None:
        if self._journal is not None:
            self._journal.write(json.dumps(entry, ensure_ascii=False).encode("utf-8") + b"\n")
            self._journal.flush()

    # -- ending ------------------------------------------------------------

    def close(self) -> None:
        """Close the files and keep them: the run can be continued with :meth:`resume`."""
        for handle in (self._part, self._journal):
            if handle is not None:
                handle.close()
        self._part = self._journal = None

    def commit(self) -> Path:
        """The crawl is complete: make the part file the output file."""
        if self._part is None:
            raise RuntimeError("ItemStream.start() or resume() must be called first")
        os.fsync(self._part.fileno())
        self.close()
        os.replace(self.part_path, self.path)
        self.journal_path.unlink(missing_ok=True)
        return self.path

    def discard(self) -> None:
        """Remove the part file and the journal; the output file is not touched."""
        self.close()
        self.part_path.unlink(missing_ok=True)
        self.journal_path.unlink(missing_ok=True)


class HandleStream(ItemStream):
    """Writes items page by page to an open binary stream, such as standard output.

    There is no part file and no journal, so such a run cannot be resumed.
    Every page is flushed, so a program reading the other end of a pipe gets
    the items while the crawl runs.
    """

    def __init__(self, handle: IO[bytes], output_format: str, fieldnames: Sequence[str], *,
                 escape_formulas: bool = False) -> None:
        super().__init__("-", output_format, fieldnames, escape_formulas=escape_formulas)
        self._handle = handle

    def check_writable(self) -> None:
        return None

    def has_leftovers(self) -> bool:
        return False

    def start(self, fingerprint: str, seeds: Sequence[str], *, failed: Sequence[UrlRecord] = ()) -> None:
        self.items = 0
        self._handle.write(header_bytes(self.fieldnames, self.output_format))
        self._handle.flush()

    def resume(self, fingerprint: str) -> ResumePoint | None:
        return None

    def write_page(self, chain: int, items: Sequence[dict[str, Any]], *, visited: Sequence[str],
                   next_url: str | None, index: int, previous_hash: str = "", failed: Sequence[UrlRecord] = (),
                   problems: Sequence[DetailProblem] = (), dropped: int = 0) -> None:
        for item in items:
            self._handle.write(row_bytes(item, self.fieldnames, self.output_format,
                                         escape_formulas=self.escape_formulas))
        self._handle.flush()
        self.items += len(items)

    def close(self) -> None:
        return None

    def commit(self) -> Path:
        self._handle.flush()
        return self.path

    def discard(self) -> None:
        return None
