"""Turning a scraped record into plain values for the text formats (CSV, XML)."""

import base64
import math
from datetime import date, datetime, time
from enum import Enum
from typing import Any

_MAX_DEPTH = 50     # deeper (or self-referring) structures are written as text


def plain(value: Any, depth: int = 0) -> Any:
    """``value`` as ``None``, ``bool``, ``int``, ``float``, ``str``, ``list`` and ``dict`` with ``str`` keys. Pydantic models
    become dicts, dates ISO 8601 text and ``bytes`` base64 text; anything else becomes ``str(value)``."""
    if isinstance(value, Enum):
        value = value.value
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if depth < _MAX_DEPTH:
        if hasattr(value, "model_dump"):
            return plain(value.model_dump(), depth + 1)
        if isinstance(value, dict):
            return {str(k): plain(v, depth + 1) for k, v in value.items()}
        if isinstance(value, (list, tuple, set, frozenset)):
            return [plain(v, depth + 1) for v in value]
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return base64.b64encode(bytes(value)).decode("ascii")
    return str(value)


def as_record(record: Any) -> dict[str, Any]:
    """One record as a dict of plain values; something that is not a model or a dict goes under ``value``."""
    data = plain(record)
    return data if isinstance(data, dict) else {"value": data}
