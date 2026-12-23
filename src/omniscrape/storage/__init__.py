"""Storage module exports."""

from importlib import import_module
from typing import TYPE_CHECKING, Any

from omniscrape.storage.base import BaseStorage
from omniscrape.storage.duckdb_backend import DuckDBStorage
from omniscrape.storage.jsonl_backend import JSONLStorage

if TYPE_CHECKING:
    from omniscrape.storage.csv_backend import CSVStorage
    from omniscrape.storage.xml_backend import XMLStorage

# loaded on first use: the crawl engine imports this package and needs neither
_LAZY_IMPORTS = {"CSVStorage": "csv_backend", "XMLStorage": "xml_backend"}

__all__ = [
    "BaseStorage",
    "CSVStorage",
    "DuckDBStorage",
    "JSONLStorage",
    "XMLStorage",
]


def __getattr__(name: str) -> Any:
    module = _LAZY_IMPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(import_module(f"{__name__}.{module}"), name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
