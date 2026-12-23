"""Fetcher exports, imported on first use: ``omniscrape.fetchers.base`` or the crawler alone load neither curl_cffi (the HTTP
tier) nor Playwright (the browser tiers)."""

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from omniscrape.fetchers.base import BaseFetcher
    from omniscrape.fetchers.browser import DynamicFetcher
    from omniscrape.fetchers.http import FastFetcher
    from omniscrape.fetchers.pool import ProxyDataLimitError, ProxyPoolManager
    from omniscrape.fetchers.stealth import StealthFetcher

_LAZY_IMPORTS = {
    "BaseFetcher": "base",
    "FastFetcher": "http",
    "DynamicFetcher": "browser",
    "StealthFetcher": "stealth",
    "ProxyPoolManager": "pool",
    "ProxyDataLimitError": "pool",
}
_SUBMODULES = ("actions", "base", "browser", "cookies", "http", "httpx_fetcher", "meter", "pool", "proxy", "registry",
               "state", "stealth", "trackers")

__all__ = [
    "BaseFetcher",
    "FastFetcher",
    "DynamicFetcher",
    "StealthFetcher",
    "ProxyPoolManager",
    "ProxyDataLimitError",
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
