"""OmniScrape - Universal Dynamic Web Scraping Framework.

Main package public entry points (lazily imported so ``import omniscrape`` stays fast).
"""

from __future__ import annotations

import os
from collections.abc import Callable, Sequence
from importlib import import_module
from typing import TYPE_CHECKING, Any, Optional, Union

from omniscrape._version import __version__

if TYPE_CHECKING:
    from omniscrape.classifier.detector import (
        BlockInfo,
        ChallengeEvent,
        PageClassifier,
        assess_response,
        assess_result,
        detect_auth_expiry,
        diagnose_block,
    )
    from omniscrape.classifier.models import (
        AuthExpiryInfo,
        ChallengeType,
        DefenseAssessment,
        DefenseProvider,
        EvidenceItem,
        LegacyVerdict,
        RecommendedAction,
    )
    from omniscrape.classifier.strategies import EscalationStrategy
    from omniscrape.client import OmniClient, build_scrape_result
    from omniscrape.content import chunk_markdown, extract_main, extract_metadata, fit_markdown, page_markdown
    from omniscrape.crawler.cache import CrawlCache
    from omniscrape.crawler.engine import CrawlEngine, CrawlStats
    from omniscrape.crawler.links import Link, LinkExtractor
    from omniscrape.crawler.scoring import KeywordScorer
    from omniscrape.crawler.sitemap import map_site
    from omniscrape.crawler.spider import Request, Spider
    from omniscrape.crawler.templates import FeedSpider, MarkdownSpider, Rule, RuleSpider, SitemapSpider, parse_feed
    from omniscrape.curl import fetch_curl, parse_curl
    from omniscrape.extract.entities import (
        detect_content_type,
        extract_breadcrumbs,
        extract_entities,
        extract_events,
        extract_faq,
        extract_jobs,
        extract_organization,
        extract_recipe,
        extract_reviews,
        extract_tables,
        find_next_page,
    )
    from omniscrape.extract.listings import extract_listings
    from omniscrape.extract.product import extract_product
    from omniscrape.fetchers.base import BaseFetcher
    from omniscrape.fetchers.browser import DynamicFetcher
    from omniscrape.fetchers.http import FastFetcher
    from omniscrape.fetchers.pool import ProxyDataLimitError, ProxyPoolManager
    from omniscrape.fetchers.proxy import parse_proxy, proxy_id
    from omniscrape.fetchers.registry import available_fetchers, create_fetcher, register_fetcher
    from omniscrape.fetchers.stealth import StealthFetcher
    from omniscrape.llm.budget import LLMBudget
    from omniscrape.llm.cache import LLMCache
    from omniscrape.llm.factory import make_provider
    from omniscrape.llm.jsonschema import json_schema_to_model
    from omniscrape.llm.models import LLMResult, LLMUsage
    from omniscrape.llm.pipeline import estimate_llm, extract_llm, extract_llm_many, extract_llm_sync
    from omniscrape.llm.providers.claude import ClaudeProvider
    from omniscrape.llm.providers.litellm import LiteLLMProvider
    from omniscrape.llm.schema_gen import (
        GeneratedSchema,
        extract_with,
        generate_schema,
        generate_schema_sync,
    )
    from omniscrape.models import (
        Article,
        Breadcrumb,
        Event,
        FAQItem,
        FetchResult,
        JobPosting,
        Organization,
        PageEntities,
        Product,
        Recipe,
        Review,
        ScrapeResult,
    )
    from omniscrape.normalizers.currency import parse_price
    from omniscrape.normalizers.dates import parse_date
    from omniscrape.normalizers.markdown import html_to_markdown
    from omniscrape.normalizers.units import parse_unit
    from omniscrape.observability.defense import (
        DefenseEvent,
        DefenseMonitor,
        DefenseOutcome,
        MemoryDefenseStore,
        ProxyOutcome,
        SQLiteDefenseStore,
    )
    from omniscrape.parsers.adaptive import AdaptiveEngine, NodeFingerprint
    from omniscrape.parsers.density import DensityAnalyzer
    from omniscrape.parsers.selector import Element, Selector
    from omniscrape.parsers.semantic import SemanticExtractor
    from omniscrape.parsers.tables import TableParser
    from omniscrape.recovery import RecoveryAdvice, RecoveryAdvisor, RecoveryCatalog
    from omniscrape.session import record_session
    from omniscrape.storage.csv_backend import CSVStorage
    from omniscrape.storage.duckdb_backend import DuckDBStorage
    from omniscrape.storage.jsonl_backend import JSONLStorage
    from omniscrape.storage.xml_backend import XMLStorage

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "PageClassifier": ("omniscrape.classifier.detector", "PageClassifier"),
    "BlockInfo": ("omniscrape.classifier.detector", "BlockInfo"),
    "ChallengeEvent": ("omniscrape.classifier.detector", "ChallengeEvent"),
    "diagnose_block": ("omniscrape.classifier.detector", "diagnose_block"),
    "assess_response": ("omniscrape.classifier.detector", "assess_response"),
    "assess_result": ("omniscrape.classifier.detector", "assess_result"),
    "detect_auth_expiry": ("omniscrape.classifier.detector", "detect_auth_expiry"),
    "DefenseAssessment": ("omniscrape.classifier.models", "DefenseAssessment"),
    "DefenseProvider": ("omniscrape.classifier.models", "DefenseProvider"),
    "ChallengeType": ("omniscrape.classifier.models", "ChallengeType"),
    "RecommendedAction": ("omniscrape.classifier.models", "RecommendedAction"),
    "EvidenceItem": ("omniscrape.classifier.models", "EvidenceItem"),
    "LegacyVerdict": ("omniscrape.classifier.models", "LegacyVerdict"),
    "AuthExpiryInfo": ("omniscrape.classifier.models", "AuthExpiryInfo"),
    "EscalationStrategy": ("omniscrape.classifier.strategies", "EscalationStrategy"),
    "DefenseEvent": ("omniscrape.observability.defense", "DefenseEvent"),
    "DefenseMonitor": ("omniscrape.observability.defense", "DefenseMonitor"),
    "DefenseOutcome": ("omniscrape.observability.defense", "DefenseOutcome"),
    "MemoryDefenseStore": ("omniscrape.observability.defense", "MemoryDefenseStore"),
    "ProxyOutcome": ("omniscrape.observability.defense", "ProxyOutcome"),
    "SQLiteDefenseStore": ("omniscrape.observability.defense", "SQLiteDefenseStore"),
    "RecoveryAdvice": ("omniscrape.recovery", "RecoveryAdvice"),
    "RecoveryAdvisor": ("omniscrape.recovery", "RecoveryAdvisor"),
    "RecoveryCatalog": ("omniscrape.recovery", "RecoveryCatalog"),
    "OmniClient": ("omniscrape.client", "OmniClient"),
    "build_scrape_result": ("omniscrape.client", "build_scrape_result"),
    "chunk_markdown": ("omniscrape.content", "chunk_markdown"),
    "extract_main": ("omniscrape.content", "extract_main"),
    "extract_metadata": ("omniscrape.content", "extract_metadata"),
    "fit_markdown": ("omniscrape.content", "fit_markdown"),
    "page_markdown": ("omniscrape.content", "page_markdown"),
    "CrawlEngine": ("omniscrape.crawler.engine", "CrawlEngine"),
    "parse_curl": ("omniscrape.curl", "parse_curl"),
    "fetch_curl": ("omniscrape.curl", "fetch_curl"),
    "CrawlStats": ("omniscrape.crawler.engine", "CrawlStats"),
    "LinkExtractor": ("omniscrape.crawler.links", "LinkExtractor"),
    "Link": ("omniscrape.crawler.links", "Link"),
    "KeywordScorer": ("omniscrape.crawler.scoring", "KeywordScorer"),
    "map_site": ("omniscrape.crawler.sitemap", "map_site"),
    "Request": ("omniscrape.crawler.spider", "Request"),
    "Spider": ("omniscrape.crawler.spider", "Spider"),
    "extract_entities": ("omniscrape.extract.entities", "extract_entities"),
    "detect_content_type": ("omniscrape.extract.entities", "detect_content_type"),
    "extract_recipe": ("omniscrape.extract.entities", "extract_recipe"),
    "extract_events": ("omniscrape.extract.entities", "extract_events"),
    "extract_jobs": ("omniscrape.extract.entities", "extract_jobs"),
    "extract_reviews": ("omniscrape.extract.entities", "extract_reviews"),
    "extract_faq": ("omniscrape.extract.entities", "extract_faq"),
    "extract_organization": ("omniscrape.extract.entities", "extract_organization"),
    "extract_breadcrumbs": ("omniscrape.extract.entities", "extract_breadcrumbs"),
    "find_next_page": ("omniscrape.extract.entities", "find_next_page"),
    "extract_tables": ("omniscrape.extract.entities", "extract_tables"),
    "extract_listings": ("omniscrape.extract.listings", "extract_listings"),
    "extract_product": ("omniscrape.extract.product", "extract_product"),
    "BaseFetcher": ("omniscrape.fetchers.base", "BaseFetcher"),
    "DynamicFetcher": ("omniscrape.fetchers.browser", "DynamicFetcher"),
    "FastFetcher": ("omniscrape.fetchers.http", "FastFetcher"),
    "ProxyPoolManager": ("omniscrape.fetchers.pool", "ProxyPoolManager"),
    "ProxyDataLimitError": ("omniscrape.fetchers.pool", "ProxyDataLimitError"),
    "parse_proxy": ("omniscrape.fetchers.proxy", "parse_proxy"),
    "proxy_id": ("omniscrape.fetchers.proxy", "proxy_id"),
    "available_fetchers": ("omniscrape.fetchers.registry", "available_fetchers"),
    "create_fetcher": ("omniscrape.fetchers.registry", "create_fetcher"),
    "register_fetcher": ("omniscrape.fetchers.registry", "register_fetcher"),
    "StealthFetcher": ("omniscrape.fetchers.stealth", "StealthFetcher"),
    "estimate_llm": ("omniscrape.llm.pipeline", "estimate_llm"),
    "extract_llm": ("omniscrape.llm.pipeline", "extract_llm"),
    "extract_llm_many": ("omniscrape.llm.pipeline", "extract_llm_many"),
    "extract_llm_sync": ("omniscrape.llm.pipeline", "extract_llm_sync"),
    "generate_schema": ("omniscrape.llm.schema_gen", "generate_schema"),
    "generate_schema_sync": ("omniscrape.llm.schema_gen", "generate_schema_sync"),
    "extract_with": ("omniscrape.llm.schema_gen", "extract_with"),
    "GeneratedSchema": ("omniscrape.llm.schema_gen", "GeneratedSchema"),
    "LLMBudget": ("omniscrape.llm.budget", "LLMBudget"),
    "LLMCache": ("omniscrape.llm.cache", "LLMCache"),
    "LLMResult": ("omniscrape.llm.models", "LLMResult"),
    "LLMUsage": ("omniscrape.llm.models", "LLMUsage"),
    "ClaudeProvider": ("omniscrape.llm.providers.claude", "ClaudeProvider"),
    "LiteLLMProvider": ("omniscrape.llm.providers.litellm", "LiteLLMProvider"),
    "make_provider": ("omniscrape.llm.factory", "make_provider"),
    "json_schema_to_model": ("omniscrape.llm.jsonschema", "json_schema_to_model"),
    "Article": ("omniscrape.models", "Article"),
    "FetchResult": ("omniscrape.models", "FetchResult"),
    "Product": ("omniscrape.models", "Product"),
    "ScrapeResult": ("omniscrape.models", "ScrapeResult"),
    "Recipe": ("omniscrape.models", "Recipe"),
    "Event": ("omniscrape.models", "Event"),
    "JobPosting": ("omniscrape.models", "JobPosting"),
    "Review": ("omniscrape.models", "Review"),
    "FAQItem": ("omniscrape.models", "FAQItem"),
    "Organization": ("omniscrape.models", "Organization"),
    "Breadcrumb": ("omniscrape.models", "Breadcrumb"),
    "PageEntities": ("omniscrape.models", "PageEntities"),
    "parse_price": ("omniscrape.normalizers.currency", "parse_price"),
    "parse_date": ("omniscrape.normalizers.dates", "parse_date"),
    "html_to_markdown": ("omniscrape.normalizers.markdown", "html_to_markdown"),
    "parse_unit": ("omniscrape.normalizers.units", "parse_unit"),
    "AdaptiveEngine": ("omniscrape.parsers.adaptive", "AdaptiveEngine"),
    "NodeFingerprint": ("omniscrape.parsers.adaptive", "NodeFingerprint"),
    "DensityAnalyzer": ("omniscrape.parsers.density", "DensityAnalyzer"),
    "Element": ("omniscrape.parsers.selector", "Element"),
    "Selector": ("omniscrape.parsers.selector", "Selector"),
    "SemanticExtractor": ("omniscrape.parsers.semantic", "SemanticExtractor"),
    "TableParser": ("omniscrape.parsers.tables", "TableParser"),
    "record_session": ("omniscrape.session", "record_session"),
    "DuckDBStorage": ("omniscrape.storage.duckdb_backend", "DuckDBStorage"),
    "JSONLStorage": ("omniscrape.storage.jsonl_backend", "JSONLStorage"),
    "CSVStorage": ("omniscrape.storage.csv_backend", "CSVStorage"),
    "XMLStorage": ("omniscrape.storage.xml_backend", "XMLStorage"),
    "CrawlCache": ("omniscrape.crawler.cache", "CrawlCache"),
    "Rule": ("omniscrape.crawler.templates", "Rule"),
    "RuleSpider": ("omniscrape.crawler.templates", "RuleSpider"),
    "SitemapSpider": ("omniscrape.crawler.templates", "SitemapSpider"),
    "FeedSpider": ("omniscrape.crawler.templates", "FeedSpider"),
    "MarkdownSpider": ("omniscrape.crawler.templates", "MarkdownSpider"),
    "parse_feed": ("omniscrape.crawler.templates", "parse_feed"),
}

# ``omniscrape.models`` and the like worked after importing any subpackage, because those imported each other eagerly.
_SUBMODULES = ("classifier", "client", "content", "crawler", "curl", "exceptions", "extract", "fetchers", "llm", "models",
               "normalizers", "observability", "parsers", "resilience", "session", "storage")

__all__ = [
    "__version__",
    "scrape",
    "scrape_sync",
    "fetch",
    "fetch_many",
    "scrape_many",
    "map_site",
    "parse_curl",
    "fetch_curl",
    "record_session",
    "extract_listings",
    "extract_product",
    "extract_entities",
    "detect_content_type",
    "extract_recipe",
    "extract_events",
    "extract_jobs",
    "extract_reviews",
    "extract_faq",
    "extract_organization",
    "extract_breadcrumbs",
    "find_next_page",
    "extract_tables",
    "extract_main",
    "extract_metadata",
    "fit_markdown",
    "page_markdown",
    "chunk_markdown",
    "LinkExtractor",
    "Link",
    "KeywordScorer",
    "CrawlStats",
    "OmniClient",
    "build_scrape_result",
    "register_fetcher",
    "create_fetcher",
    "available_fetchers",
    "scrape_product",
    "scrape_article",
    "Selector",
    "Element",
    "SemanticExtractor",
    "DensityAnalyzer",
    "AdaptiveEngine",
    "NodeFingerprint",
    "TableParser",
    "Spider",
    "Request",
    "CrawlEngine",
    "BaseFetcher",
    "FastFetcher",
    "DynamicFetcher",
    "StealthFetcher",
    "ProxyPoolManager",
    "ProxyDataLimitError",
    "parse_proxy",
    "proxy_id",
    "PageClassifier",
    "BlockInfo",
    "ChallengeEvent",
    "diagnose_block",
    "assess_response",
    "assess_result",
    "detect_auth_expiry",
    "DefenseAssessment",
    "DefenseProvider",
    "ChallengeType",
    "RecommendedAction",
    "EvidenceItem",
    "LegacyVerdict",
    "AuthExpiryInfo",
    "EscalationStrategy",
    "DefenseEvent",
    "DefenseMonitor",
    "DefenseOutcome",
    "MemoryDefenseStore",
    "ProxyOutcome",
    "SQLiteDefenseStore",
    "RecoveryAdvice",
    "RecoveryAdvisor",
    "RecoveryCatalog",
    "DuckDBStorage",
    "JSONLStorage",
    "CSVStorage",
    "XMLStorage",
    "CrawlCache",
    "Rule",
    "RuleSpider",
    "SitemapSpider",
    "FeedSpider",
    "MarkdownSpider",
    "parse_feed",
    "Product",
    "Article",
    "ScrapeResult",
    "FetchResult",
    "Recipe",
    "Event",
    "JobPosting",
    "Review",
    "FAQItem",
    "Organization",
    "Breadcrumb",
    "PageEntities",
    "parse_price",
    "parse_unit",
    "parse_date",
    "html_to_markdown",
    "estimate_llm",
    "extract_llm",
    "extract_llm_many",
    "extract_llm_sync",
    "generate_schema",
    "generate_schema_sync",
    "extract_with",
    "GeneratedSchema",
    "LLMBudget",
    "LLMCache",
    "LLMResult",
    "LLMUsage",
    "ClaudeProvider",
    "LiteLLMProvider",
    "make_provider",
    "json_schema_to_model",
]


def __getattr__(name: str) -> Any:
    target = _LAZY_IMPORTS.get(name)
    if target is None:
        if name in _SUBMODULES:
            return import_module(f"{__name__}.{name}")
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr = target
    val = getattr(import_module(mod_name), attr)
    globals()[name] = val
    return val


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))


async def fetch(
    url: str,
    tier: Optional[Union[int, str]] = None,
    headers: Optional[dict[str, str]] = None,
    proxy: Optional[str] = None,
    timeout: float = 30.0,
    *,
    allow_stealth: bool = False,
    retries: int = 2,
    state: Optional[Union[str, os.PathLike[str], dict]] = None,
    fetcher_options: Optional[dict[Union[int, str], dict[str, Any]]] = None,
    on_challenge: Optional[Callable[[ChallengeEvent], Any]] = None,
    **kwargs,
) -> FetchResult:
    """Fetch a URL with automatic (``tier=None``) or forced tier/engine selection.

    Auto mode starts with the fast HTTP tier and escalates to browser rendering when the page is
    an empty JavaScript shell. A blocked page is never escalated to the stealth tier (``allow_stealth`` is
    deprecated and has no effect; use ``tier=3`` to choose that tier yourself). For many requests, reuse an ``OmniClient`` instead. ``state`` (a session file from
    ``omniscrape session``) and ``fetcher_options`` (per-tier constructor options, e.g. ``{3: {"engine": "patchright"}}``) and
    ``on_challenge`` (a callable told about a blocked response; it cannot retry or change the request) are passed to the
    ``OmniClient``.
    """
    from omniscrape.client import OmniClient

    async with OmniClient(allow_stealth=allow_stealth, retries=retries, timeout=timeout, state=state,
                          fetcher_options=fetcher_options, on_challenge=on_challenge) as client:
        return await client.fetch(url, tier=tier, headers=headers, proxy=proxy, **kwargs)


async def scrape(
    url: str,
    tier: Optional[Union[int, str]] = None,
    headers: Optional[dict[str, str]] = None,
    proxy: Optional[str] = None,
    *,
    allow_stealth: bool = False,
    retries: int = 2,
    timeout: float = 30.0,
    state: Optional[Union[str, os.PathLike[str], dict]] = None,
    fetcher_options: Optional[dict[Union[int, str], dict[str, Any]]] = None,
    on_challenge: Optional[Callable[[ChallengeEvent], Any]] = None,
    **kwargs,
) -> ScrapeResult:
    """One-liner universal scraper: fetch, then extract title, markdown, structured data and links."""
    from omniscrape.client import OmniClient

    async with OmniClient(allow_stealth=allow_stealth, retries=retries, timeout=timeout, state=state,
                          fetcher_options=fetcher_options, on_challenge=on_challenge) as client:
        return await client.scrape(url, tier=tier, headers=headers, proxy=proxy, **kwargs)


def scrape_sync(url: str, **kwargs) -> ScrapeResult:
    """Synchronous wrapper for scrape()."""
    import asyncio

    return asyncio.run(scrape(url, **kwargs))


async def scrape_product(url: str, **kwargs) -> Optional[Product]:
    """Product extraction from a URL you know is a product page (no page-type filtering is applied)."""
    from omniscrape.parsers.semantic import SemanticExtractor

    res = await fetch(url, **kwargs)
    return SemanticExtractor(res.html, url=res.url).extract_product()


async def scrape_article(url: str, **kwargs) -> Optional[Article]:
    """Article extraction from a URL you know is a news/blog page (no page-type filtering is applied)."""
    from omniscrape.parsers.semantic import SemanticExtractor

    res = await fetch(url, **kwargs)
    return SemanticExtractor(res.html, url=res.url).extract_article()


async def fetch_many(
    urls: Sequence[str],
    *,
    concurrency: int = 8,
    per_domain_concurrency: int = 4,
    delay: float = 0.0,
    tier: Optional[Union[int, str]] = None,
    allow_stealth: bool = False,
    retries: int = 2,
    timeout: float = 30.0,
    return_exceptions: bool = False,
    state: Optional[Union[str, os.PathLike[str], dict]] = None,
    fetcher_options: Optional[dict[Union[int, str], dict[str, Any]]] = None,
    on_challenge: Optional[Callable[[ChallengeEvent], Any]] = None,
    **kwargs,
) -> list[Union[FetchResult, Exception]]:
    """Concurrently fetch multiple URLs using a shared ``OmniClient``."""
    from omniscrape.client import OmniClient

    async with OmniClient(allow_stealth=allow_stealth, retries=retries, timeout=timeout, state=state,
                          fetcher_options=fetcher_options, on_challenge=on_challenge) as client:
        return await client.fetch_many(
            urls,
            concurrency=concurrency,
            per_domain_concurrency=per_domain_concurrency,
            delay=delay,
            tier=tier,
            return_exceptions=return_exceptions,
            **kwargs,
        )


async def scrape_many(
    urls: Sequence[str],
    *,
    concurrency: int = 8,
    per_domain_concurrency: int = 4,
    delay: float = 0.0,
    tier: Optional[Union[int, str]] = None,
    allow_stealth: bool = False,
    retries: int = 2,
    timeout: float = 30.0,
    return_exceptions: bool = False,
    state: Optional[Union[str, os.PathLike[str], dict]] = None,
    fetcher_options: Optional[dict[Union[int, str], dict[str, Any]]] = None,
    on_challenge: Optional[Callable[[ChallengeEvent], Any]] = None,
    **kwargs,
) -> list[Union[ScrapeResult, Exception]]:
    """Concurrently fetch and extract multiple URLs using a shared ``OmniClient``."""
    from omniscrape.client import OmniClient

    async with OmniClient(allow_stealth=allow_stealth, retries=retries, timeout=timeout, state=state,
                          fetcher_options=fetcher_options, on_challenge=on_challenge) as client:
        return await client.scrape_many(
            urls,
            concurrency=concurrency,
            per_domain_concurrency=per_domain_concurrency,
            delay=delay,
            tier=tier,
            return_exceptions=return_exceptions,
            **kwargs,
        )
