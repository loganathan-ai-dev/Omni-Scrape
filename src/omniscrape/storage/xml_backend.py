"""XML storage: ``<items>`` with one ``<item>`` per record."""

import os
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any, BinaryIO, Optional

from omniscrape.exceptions import ConfigError
from omniscrape.observability.logging import get_logger
from omniscrape.storage.base import BaseStorage
from omniscrape.storage.records import as_record

logger = get_logger("omniscrape.storage.xml")

_HEAD = b'<?xml version="1.0" encoding="UTF-8"?>\n<items>\n'
_TAIL = b"</items>\n"
_END_OF_ITEM = b"</item>\n"        # no value can contain it (``<`` is escaped) and no key may be an element of that name
# characters XML 1.0 cannot hold at all, not even as a reference
_ILLEGAL = re.compile(r"[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
_NAME = re.compile(r"(?!(?i:xml)|(?:item|field|value)\Z)[A-Za-z_][A-Za-z0-9_.-]*")
_ESCAPES = str.maketrans({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "\r": "&#13;"})
_IN_ATTRIBUTE = str.maketrans({"\n": "&#10;", "\t": "&#9;"})


def _escape(text: str) -> str:
    return _ILLEGAL.sub("\ufffd", text).translate(_ESCAPES)


def _element(out: list[str], key: Optional[str], value: Any) -> None:
    """``value`` as an element named after ``key``: ``<key>``, ``<field name="key">`` when that is not a valid element name,
    or ``<value>`` for the entries of a list."""
    if key is None:
        name, attributes = "value", ""
    elif _NAME.fullmatch(key):
        name, attributes = key, ""
    else:
        name, attributes = "field", f' name="{_escape(key).translate(_IN_ATTRIBUTE)}"'
    if value is None:
        out.append(f'<{name}{attributes} null="true"/>')
        return
    out.append(f"<{name}{attributes}>")
    if isinstance(value, dict):
        for child, item in value.items():
            _element(out, child, item)
    elif isinstance(value, list):
        for item in value:
            _element(out, None, item)
    else:
        out.append(_escape(("true" if value else "false") if isinstance(value, bool) else str(value)))
    out.append(f"</{name}>")


class XMLStorage(BaseStorage):
    """Appends records to an XML file::

        <items>
        <item><title>A</title><tags><value>x</value></tags><field name="unit price">2</field><sku null="true"/></item>
        </items>

    A key that is not a valid element name (or is ``item``, ``field`` or ``value``) is ``<field name="...">``. Characters
    that XML cannot hold become ``\\ufffd``; ``bytes`` are base64. The closing ``</items>`` is written by ``close()``: after
    a crash (every record is flushed as it is written) the file is incomplete, and the next ``XMLStorage`` on it removes the half record, goes on and closes it.
    Appending to a file this class did not write is a ``ConfigError``.
    """

    def __init__(self, file_path: str = "scraped_data.xml"):
        self.path = Path(file_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._file: Optional[BinaryIO] = None

    def _open(self) -> BinaryIO:
        if self._file is not None and not self._file.closed:
            return self._file
        if not self.path.exists() or not self.path.stat().st_size:
            self._file = open(self.path, "wb")
            self._file.write(_HEAD)
            return self._file
        file = open(self.path, "r+b")
        try:
            if file.read(len(_HEAD)) != _HEAD:
                raise ConfigError(f"{self.path} is not a file written by XMLStorage; it is left as it is")
            end = self._records_end(file)
            file.seek(end)
            file.truncate()
        except BaseException:
            file.close()
            raise
        self._file = file
        return file

    def _records_end(self, file: BinaryIO) -> int:
        """Where the next record goes: after the last complete one (before ``</items>``, or a record cut off by a crash)."""
        size = file.seek(0, os.SEEK_END)
        position, tail = size, b""
        while position > len(_HEAD):
            step = min(65536, position - len(_HEAD))
            position -= step
            file.seek(position)
            tail = file.read(step) + tail[:len(_END_OF_ITEM)]
            found = tail.rfind(_END_OF_ITEM)
            if found >= 0:
                end = position + found + len(_END_OF_ITEM)
                file.seek(end)
                if file.read(len(_TAIL) + 1) != _TAIL:
                    logger.warning(f"{self.path} was not closed properly; continuing after its last complete record")
                return end
        return len(_HEAD)

    async def write(self, record: Any) -> None:
        out = ["<item>"]
        for key, value in as_record(record).items():
            _element(out, key, value)
        out.append("</item>\n")
        line = "".join(out).encode("utf-8")
        file = self._open()
        file.write(line)
        file.flush()            # a killed process keeps every record written (and resumes without fetching it again)

    async def write_batch(self, records: Sequence[Any]) -> None:
        for record in records:
            await self.write(record)

    async def flush(self) -> None:
        if self._file is not None and not self._file.closed:
            self._file.flush()

    async def close(self) -> None:
        if self._file is not None and not self._file.closed:
            self._file.write(_TAIL)
            self._file.close()
        self._file = None
