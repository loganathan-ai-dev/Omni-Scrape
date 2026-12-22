"""Content pipeline: main-content extraction, Markdown, metadata, filtering and chunking (imported on first use)."""

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from omniscrape.content.chunking import Chunk, chunk_markdown
    from omniscrape.content.extract import MainContent, extract_main
    from omniscrape.content.filters import bm25_filter_markdown
    from omniscrape.content.markdown import fit_markdown, html_to_markdown, to_markdown
    from omniscrape.content.metadata import extract_metadata
    from omniscrape.content.page import page_markdown
    from omniscrape.content.tokens import count_tokens

_LAZY_IMPORTS = {
    "Chunk": "chunking",
    "chunk_markdown": "chunking",
    "MainContent": "extract",
    "extract_main": "extract",
    "bm25_filter_markdown": "filters",
    "fit_markdown": "markdown",
    "html_to_markdown": "markdown",
    "to_markdown": "markdown",
    "extract_metadata": "metadata",
    "page_markdown": "page",
    "count_tokens": "tokens",
}
_SUBMODULES = ("chunking", "extract", "filters", "markdown", "metadata", "page", "tokens")

__all__ = [
    "MainContent",
    "extract_main",
    "fit_markdown",
    "page_markdown",
    "html_to_markdown",
    "to_markdown",
    "extract_metadata",
    "bm25_filter_markdown",
    "chunk_markdown",
    "Chunk",
    "count_tokens",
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
