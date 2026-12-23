"""CSV storage: one row per record, for spreadsheets."""

import codecs
import csv
import io
import json
import os
import re
import time
from collections.abc import Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional, TextIO

from omniscrape.exceptions import ConfigError
from omniscrape.storage.base import BaseStorage
from omniscrape.storage.records import as_record

# What a spreadsheet may read as a formula (OWASP "CSV injection"), the full-width forms included.
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r", "\n", "\uff1d", "\uff0b", "\uff0d", "\uff20")
_NUMBER = re.compile(r"[+-]?(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?%?")


def _safe(text: str) -> str:
    """A cell a spreadsheet shows as text: a leading ``'`` in front of anything it could run. Numbers stay as they are."""
    text = text.replace("\0", "")
    if text.startswith(_FORMULA_START) and not _NUMBER.fullmatch(text):
        return "'" + text
    return text


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return _safe(json.dumps(value, ensure_ascii=False))
    return _safe(str(value))


def _write_header(out: TextIO, columns: list[str]) -> None:
    # quoted if a name holds another program's separator, so that the file is still read as comma-separated
    if any(c in name for name in columns for c in ";\t|"):
        csv.writer(out, quoting=csv.QUOTE_ALL).writerow(columns)
    else:
        csv.writer(out).writerow(columns)


@contextmanager
def _long_cells() -> Iterator[None]:
    """A page of Markdown is longer than the csv module's default limit for reading a cell."""
    before = csv.field_size_limit(2**31 - 1)
    try:
        yield
    finally:
        csv.field_size_limit(before)


class CSVStorage(BaseStorage):
    """Appends records to a CSV file (UTF-8 with a byte order mark, so that Excel reads it correctly).

    * Columns are the keys, in the order they first appear. A nested dict or list is one cell of JSON, ``None`` an empty
      cell, ``bytes`` base64.
    * A key first seen after the header was written becomes a new column at the end: the file is rewritten at once (beside
      itself, then swapped in), with the earlier rows filled up. Keys that differ from record to record make that slow.
    * Text starting with ``=``, ``+``, ``-``, ``@`` (or a tab or line break) gets a leading ``'`` so that a spreadsheet does
      not run it as a formula; numbers such as ``-12.50`` are left alone. Column names are treated the same way.
    * An existing file is appended to under its own header; one that is not UTF-8 or not comma-separated is a
      ``ConfigError`` and is left as it is. A row cut off by a crash stays a short row of its own.
    * Excel cuts cells longer than 32,767 characters.
    """

    def __init__(self, file_path: str = "scraped_data.csv"):
        self.path = Path(file_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._file: Optional[TextIO] = None
        self._columns: list[str] = []
        self._header_length = 0             # columns the header on disk names

    def _read_header(self) -> list[str]:
        with open(self.path, encoding="utf-8-sig", errors="replace", newline="") as old, _long_cells():
            reader = csv.reader(old)
            header = next(reader, [])
            old.seek(0)
            record = "".join(old.readline() for _ in range(reader.line_num))
            for other in (";", "\t", "|") if len(header) == 1 else ():
                if len(next(csv.reader(io.StringIO(record, newline=""), delimiter=other), [])) > len(header):
                    raise ConfigError(f"{self.path} is separated by {other!r}, not by commas; it is left as it is")
        return header

    def _scan(self) -> tuple[int, int, bytes]:
        """``(quote characters, bytes of a character cut off at the end, last byte)`` of the file, read in blocks;
        ``ConfigError`` if it is not UTF-8."""
        decoder = codecs.getincrementaldecoder("utf-8")()
        quotes, last, ours = 0, b"", False
        with open(self.path, "rb") as old:
            try:
                while block := old.read(1 << 20):
                    ours = ours or (not last and block.startswith(codecs.BOM_UTF8))
                    decoder.decode(block)
                    quotes, last = quotes + block.count(b'"'), block[-1:]
            except UnicodeDecodeError as exc:
                raise ConfigError(f"{self.path} is not a UTF-8 file ({exc.reason}); it is left as it is") from exc
        partial = len(decoder.getstate()[0])
        if partial and not ours:                        # not a crash of ours: a last letter in another encoding
            raise ConfigError(f"{self.path} is not a UTF-8 file (its last character); it is left as it is")
        return quotes, partial, last

    def _open_cell(self) -> bool:
        """Whether the file ends inside a quoted cell; an odd number of quotes can also be a stray one, as in ``5" pipe``."""
        with open(self.path, encoding="utf-8-sig", errors="replace", newline="") as old, _long_cells():
            try:
                for _ in csv.reader(old, strict=True):
                    pass
            except csv.Error as exc:
                return "unexpected end of data" in str(exc)
        return False

    def _append(self, encoding: str = "utf-8") -> TextIO:
        self._file = open(self.path, "a", encoding=encoding, errors="replace", newline="", buffering=1)
        return self._file

    def _open(self) -> TextIO:
        if self._file is not None and not self._file.closed:
            return self._file
        self._columns, self._header_length = [], 0
        if not self.path.exists() or not self.path.stat().st_size:
            return self._append("utf-8-sig")
        quotes, partial, last = self._scan()            # both checks come before anything is changed
        self._columns = self._read_header()
        self._header_length = len(self._columns)
        if partial:                                     # a crash cut a character in two: drop its first bytes
            os.truncate(self.path, self.path.stat().st_size - partial)
        file = self._append()
        if quotes % 2 and self._open_cell():            # cut inside a quoted cell: close it, or it swallows what follows
            file.write('"\r\n')
        elif partial or last not in (b"\n", b"\r"):       # cut off by a crash: do not join the next row to it
            file.write("\r\n")
        return file

    async def write(self, record: Any) -> None:
        row = {_safe(key): _cell(value) for key, value in as_record(record).items()}
        file = self._open()
        known = set(self._columns)
        self._columns += [key for key in row if key not in known]
        if not self._columns:
            return
        if self._header_length and len(self._columns) > self._header_length:
            file.close()
            self._complete_header()             # before the row, so that no value is ever under a missing name
            file = self._append()
        out = io.StringIO()
        if not self._header_length:
            _write_header(out, self._columns)
            self._header_length = len(self._columns)
        csv.writer(out).writerow([row.get(column, "") for column in self._columns])
        file.write(out.getvalue())          # one call: a row is never half written by a failed conversion

    async def write_batch(self, records: Sequence[Any]) -> None:
        for record in records:
            await self.write(record)

    def _complete_header(self) -> None:
        """Rewrite the file under the full header (the file must be closed)."""
        width = len(self._columns)
        temporary = self.path.with_name(self.path.name + ".tmp")
        with open(self.path, encoding="utf-8-sig", errors="replace", newline="") as old, \
                open(temporary, "w", encoding="utf-8-sig", newline="") as new, _long_cells():
            rows = csv.reader(old)
            next(rows, None)
            _write_header(new, self._columns)
            csv.writer(new).writerows(row + [""] * (width - len(row)) for row in rows if row)
        for wait in (0.05, 0.15, 0.3, 0.5, None):       # a virus scanner or an indexer has it for a moment
            try:
                os.replace(temporary, self.path)
                break
            except OSError as exc:          # e.g. the file is open in Excel
                if wait is not None:
                    time.sleep(wait)
                    continue
                temporary.unlink(missing_ok=True)
                raise OSError(f"could not replace {self.path} ({exc}); close the program that has it open") from exc
        self._header_length = width

    async def flush(self) -> None:
        if self._file is not None and not self._file.closed:
            self._file.flush()

    async def close(self) -> None:
        if self._file is not None:
            self._file.close()
        self._file = None
