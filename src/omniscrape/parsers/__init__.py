"""Parser module exports, imported on first use: ``omniscrape.parsers.selector`` alone needs only lxml and cssselect."""

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from omniscrape.parsers.adaptive import AdaptiveEngine, NodeFingerprint
    from omniscrape.parsers.density import DensityAnalyzer
    from omniscrape.parsers.selector import Element, Selector
    from omniscrape.parsers.semantic import SemanticExtractor
    from omniscrape.parsers.tables import TableParser

_LAZY_IMPORTS = {
    "Element": "selector",
    "Selector": "selector",
    "SemanticExtractor": "semantic",
    "DensityAnalyzer": "density",
    "AdaptiveEngine": "adaptive",
    "NodeFingerprint": "adaptive",
    "TableParser": "tables",
}
_SUBMODULES = ("adaptive", "classnames", "density", "selector", "semantic", "structured", "tables")

__all__ = [
    "Element",
    "Selector",
    "SemanticExtractor",
    "DensityAnalyzer",
    "AdaptiveEngine",
    "NodeFingerprint",
    "TableParser",
]


def __getattr__(name: str) -> Any:
    if name in _SUBMODULES:
        return import_module(f"{__name__}.{name}")
    module = _LAZY_IMPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(import_module(f"{__name__}.{module}"), name)      # not stored: a patched value must not outlive its patch


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__) | set(_SUBMODULES))
