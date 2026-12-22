"""Model Context Protocol (MCP) server exposing OmniScrape to AI agents (requires the ``mcp`` extra).

    omniscrape mcp                                  # stdio, for desktop agents
    omniscrape mcp --transport http --port 8000     # streamable HTTP at http://127.0.0.1:8000/mcp

Tools: scrape_url, scrape_product, scrape_article, get_markdown, map_site, extract_entities, extract_schema,
extract_listings, get_links, crawl_site, screenshot.

Two more tools, ``extract_llm`` and ``generate_schema``, exist only when ``OMNISCRAPE_MCP_LLM=1``: they send page
content to an LLM provider and spend money. The provider comes from ``OMNISCRAPE_LLM_MODEL`` (default
``claude``; keys from the environment, never from the agent). Spending is capped for the whole server
(``OMNISCRAPE_MCP_LLM_MAX_TOKENS``, default 500000; optional ``OMNISCRAPE_MCP_LLM_MAX_COST`` in USD) and per call
(``OMNISCRAPE_MCP_LLM_CALL_MAX_TOKENS``, default 60000); ``OMNISCRAPE_MCP_LLM_CACHE`` (a path, or ``1``) turns on
the result cache.

Error and anti-bot challenge pages (including ones served with HTTP 200) are never handed to the agent as page
content: page tools return a tool error, ``get_markdown`` returns an ``Error: ...`` message, and ``crawl_site``
marks such pages with an ``error`` field instead of their content.

The ``allow_stealth`` parameter of the page tools is deprecated and does nothing: a blocked page is never re-fetched with
the stealth tier, and the error message names the recommended legitimate action instead.
"""

import json
import os
from typing import Any, Literal, Optional

MAX_CRAWL_PAGES = 50
_CRAWL_MARKDOWN_CHARS = 1500


def _dump(model: Any, drop: tuple[str, ...] = ()) -> str:
    if model is None:
        return json.dumps({})
    data = model.model_dump(mode="json", exclude=set(drop)) if hasattr(model, "model_dump") else model
    return json.dumps(data, default=str, ensure_ascii=False)


def _blocked_message(res: Any, url: str, stealth_hint: bool = True) -> Optional[str]:
    """An error message when ``res`` is an HTTP error or an anti-bot page, else ``None``. It ends with the assessment's
    recommended action and alternatives. ``stealth_hint`` is deprecated and ignored (no stealth retry is ever suggested)."""
    from omniscrape.classifier.detector import assess_result
    from omniscrape.classifier.strategies import is_blocked

    if res.ok and not is_blocked(res):
        return None
    defense = getattr(res.defense_detected, "value", res.defense_detected)
    note = f" (anti-bot: {defense})" if defense and defense != "none" else ""
    reason = getattr(res, "block_reason", None)
    why = f" Reason: {reason}." if reason else ""
    assessment = assess_result(res)
    advice = f" Recommended: {assessment.recommended_action.value}"
    if assessment.alternative_actions:
        advice += f" (alternatives: {', '.join(a.value for a in assessment.alternative_actions)})"
    return f"Error: {url} returned HTTP {res.status_code}{note}.{why}{advice}."


ENV_ENABLE = "OMNISCRAPE_MCP_LLM"
DEFAULT_SERVER_TOKENS = 500_000
DEFAULT_CALL_TOKENS = 60_000
MAX_GENERATE_URLS = 5


def _env_number(name: str, cast: Any, default: Any) -> Any:
    from omniscrape.exceptions import ConfigError

    raw = os.environ.get(name)
    if raw in (None, ""):
        return default
    try:
        value = cast(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc
    if value <= 0:
        raise ConfigError(f"{name} must be positive")
    return value


def _register_llm_tools(mcp: Any, fetch_page: Any, ToolError: Any) -> None:
    """Add ``extract_llm`` and ``generate_schema``. Fails fast (at startup) on a bad provider or env value."""
    import asyncio

    from omniscrape.exceptions import ConfigError, LLMError
    from omniscrape.llm import factory
    from omniscrape.llm.budget import LLMBudget
    from omniscrape.llm.cache import LLMCache
    from omniscrape.llm.jsonschema import json_schema_to_model
    from omniscrape.llm.pipeline import extract_llm as _extract_llm
    from omniscrape.llm.schema_gen import generate_schema as _generate_schema

    provider = factory.make_provider(None)                     # slow SDK imports happen here, before serving
    server_budget = LLMBudget(
        max_tokens=_env_number("OMNISCRAPE_MCP_LLM_MAX_TOKENS", int, DEFAULT_SERVER_TOKENS),
        max_cost_usd=_env_number("OMNISCRAPE_MCP_LLM_MAX_COST", float, None),
    )
    call_cap = _env_number("OMNISCRAPE_MCP_LLM_CALL_MAX_TOKENS", int, DEFAULT_CALL_TOKENS)
    cache_env = os.environ.get("OMNISCRAPE_MCP_LLM_CACHE", "").strip()
    if cache_env.lower() in ("", "0", "false", "no", "off"):
        cache = None
    elif cache_env.lower() in ("1", "true", "yes", "on"):
        cache = LLMCache()                       # default path: ~/.omniscrape/llm_cache.db
    else:
        cache = LLMCache(cache_env)              # anything else is a file path

    def call_budget() -> Any:
        return LLMBudget(max_tokens=call_cap, parent=server_budget)

    def tool_error(exc: Exception) -> Any:
        details = getattr(exc, "details", None) or {}
        usage = details.get("usage")
        spent = sum(int(usage.get(k, 0) or 0) for k in ("input_tokens", "output_tokens", "cache_read_tokens",
                                                       "cache_write_tokens")) if isinstance(usage, dict) else None
        return ToolError(f"{type(exc).__name__}: {exc}" + (f" (tokens used: {spent})" if spent else ""))

    @mcp.tool()
    async def extract_llm(url: str, json_schema: dict[str, Any], instructions: Optional[str] = None,
                          mode: Literal["hybrid", "llm"] = "hybrid", allow_stealth: bool = False) -> str:
        """Fill a JSON Schema from a page with an LLM (costs tokens; the page's content is sent to the provider).
        json_schema: an object with properties of type string/number/integer/boolean, arrays of those, one nested
        object level, enums and `required`. In hybrid mode the model is only asked for fields the rule-based
        extractors could not find. Returns the data plus which fields came from rules vs the model and the usage.
        `allow_stealth` is deprecated and ignored (a blocked page is never retried with the stealth tier)."""
        res = await fetch_page(url, allow_stealth)
        try:
            model = json_schema_to_model(json_schema)
            result = await _extract_llm(
                res, model, provider=provider, mode=mode, instructions=instructions, budget=call_budget(),
                cache=cache, max_input_tokens=16_000,
            )
        except (ConfigError, LLMError) as exc:
            raise tool_error(exc) from exc
        return json.dumps(result.model_dump(mode="json", by_alias=True), default=str, ensure_ascii=False)

    @mcp.tool()
    async def generate_schema(urls: list[str], json_schema: dict[str, Any], instructions: Optional[str] = None,
                              allow_stealth: bool = False) -> str:
        """Have an LLM write CSS selectors for a JSON Schema from 2-5 sample pages of one site (costs tokens; a
        condensed copy of the pages is sent to the provider). Returns a generated schema whose `selectors` work with
        the extract_schema tool, so later pages need no LLM.
        `allow_stealth` is deprecated and ignored (a blocked page is never retried with the stealth tier)."""
        if not 2 <= len(urls) <= MAX_GENERATE_URLS:
            raise ToolError(f"give between 2 and {MAX_GENERATE_URLS} sample page URLs")
        pages = await asyncio.gather(*(fetch_page(u, allow_stealth) for u in urls))
        try:
            model = json_schema_to_model(json_schema)
            gen = await _generate_schema(
                list(pages), model, provider=provider, instructions=instructions, budget=call_budget(), cache=cache,
                max_input_tokens=24_000,
            )
        except (ConfigError, LLMError) as exc:
            raise tool_error(exc) from exc
        return gen.model_dump_json()


def build_server() -> Any:
    """Create the FastMCP server with OmniScrape's tools."""
    from fastmcp import FastMCP
    from fastmcp.exceptions import ToolError
    from fastmcp.utilities.types import Image

    import omniscrape
    from omniscrape.parsers.semantic import SemanticExtractor

    mcp = FastMCP("OmniScrape")

    async def fetch_page(url: str, allow_stealth: bool = False, stealth_hint: bool = True, **kwargs: Any) -> Any:
        res = await omniscrape.fetch(url, allow_stealth=allow_stealth, **kwargs)
        message = _blocked_message(res, url, stealth_hint)
        if message:
            raise ToolError(message)
        return res

    async def build_page(res: Any, url: str, allow_stealth: bool) -> Any:
        """The ScrapeResult for a fetched page, with the same auto-render safety net ``scrape()`` has."""
        from omniscrape.client import OmniClient

        async with OmniClient(allow_stealth=allow_stealth) as client:
            return await client._finish(url, res, True, {})

    @mcp.tool()
    async def scrape_url(url: str, allow_stealth: bool = False) -> str:
        """Scrape a URL: title, page type, main-content Markdown (`fit_markdown`), product/article, recipes, events,
        jobs, reviews, FAQ, contacts, breadcrumbs, next page, metadata and links (no raw HTML, no whole-page Markdown).
        `allow_stealth` is deprecated and ignored (a blocked page is never retried with the stealth tier)."""
        res = await fetch_page(url, allow_stealth)
        return _dump(await build_page(res, url, allow_stealth), drop=("html", "structured_data", "markdown"))

    @mcp.tool()
    async def scrape_product(url: str, allow_stealth: bool = False) -> str:
        """Extract product data (title, price, currency, brand, SKU, availability, rating) from a product page.
        `allow_stealth` is deprecated and ignored (a blocked page is never retried with the stealth tier)."""
        res = await fetch_page(url, allow_stealth)
        return _dump(SemanticExtractor(res.html, url=res.url).extract_product())

    @mcp.tool()
    async def scrape_article(url: str, allow_stealth: bool = False) -> str:
        """Extract an article's title, author, dates and body text from a news or blog page.
        `allow_stealth` is deprecated and ignored (a blocked page is never retried with the stealth tier)."""
        res = await fetch_page(url, allow_stealth)
        return _dump(SemanticExtractor(res.html, url=res.url).extract_article())

    @mcp.tool()
    async def get_markdown(url: str, query: Optional[str] = None, max_tokens: Optional[int] = None,
                           allow_stealth: bool = False) -> str:
        """Markdown of what the page is about (the article, or the items of a listing); with `query`, only the blocks
        relevant to it. Returns a message starting with "Error:" for failed or blocked pages.
        `allow_stealth` is deprecated and ignored (a blocked page is never retried with the stealth tier)."""
        res = await omniscrape.fetch(url, allow_stealth=allow_stealth)
        message = _blocked_message(res, url)
        if message:
            return message
        page = await build_page(res, url, allow_stealth)
        md = page.fit_markdown
        if query:
            from omniscrape.content.filters import bm25_filter_markdown

            md = bm25_filter_markdown(md, query)
        if max_tokens:
            from omniscrape.content.markdown import truncate_tokens

            md = truncate_tokens(md, max_tokens)
        warnings = page.metadata.get("warnings")
        return f"Warning: {' '.join(warnings)}\n\n{md}" if warnings else md

    @mcp.tool()
    async def map_site(url: str, search: Optional[str] = None, limit: int = 200) -> str:
        """List a site's URLs from its sitemaps and start page (robots.txt respected); `search` ranks them."""
        return json.dumps(await omniscrape.map_site(url, search=search, limit=limit))

    @mcp.tool()
    async def extract_entities(url: str, allow_stealth: bool = False) -> str:
        """Page type (product, article, recipe, event, job, listing, faq, organization, other) and every
        structured entity on the page: recipe, events, job postings, reviews and rating, FAQ, organisation
        contacts (emails, phones, address, social profiles), breadcrumbs, next-page URL and data tables.
        `allow_stealth` is deprecated and ignored (a blocked page is never retried with the stealth tier)."""
        res = await fetch_page(url, allow_stealth)
        page = omniscrape.build_scrape_result(res)
        return json.dumps({"url": page.url, "content_type": page.content_type,
                           "entities": page.entities.model_dump(mode="json")}, ensure_ascii=False)

    @mcp.tool()
    async def extract_schema(url: str, schema: dict[str, Any], allow_stealth: bool = False) -> str:
        """Extract fields with a declarative schema of CSS selectors, e.g.
        {"title": "h1::text", "price": {"selector": ".price::text", "type": "price"},
         "tags": {"selector": ".tag::text", "all": true}}. Types: str, text, url, int, float, bool, price, date, unit.
        `allow_stealth` is deprecated and ignored (a blocked page is never retried with the stealth tier)."""
        res = await fetch_page(url, allow_stealth)
        return json.dumps(omniscrape.Selector(res.html, url=res.url).extract(schema), default=str, ensure_ascii=False)

    @mcp.tool()
    async def extract_listings(url: str, allow_stealth: bool = False) -> str:
        """Items from a category, search or catalogue page: title, URL, price, currency and image per card.
        `allow_stealth` is deprecated and ignored (a blocked page is never retried with the stealth tier)."""
        res = await fetch_page(url, allow_stealth)
        return json.dumps(omniscrape.extract_listings(res.html, res.url), ensure_ascii=False)

    @mcp.tool()
    async def get_links(url: str, same_domain: bool = True, pattern: Optional[str] = None, limit: int = 200,
                        allow_stealth: bool = False) -> str:
        """Absolute, de-duplicated page links; `pattern` is a regex the URL must match.
        `allow_stealth` is deprecated and ignored (a blocked page is never retried with the stealth tier)."""
        res = await fetch_page(url, allow_stealth)
        extractor = omniscrape.LinkExtractor(allow=[pattern] if pattern else None, same_domain=same_domain)
        links = extractor.extract(omniscrape.Selector(res.html, url=res.url), res.url)
        return json.dumps(links[: max(1, limit)])

    @mcp.tool()
    async def crawl_site(url: str, max_pages: int = 20, pattern: Optional[str] = None) -> str:
        """Crawl a site from `url` (same domain, robots.txt obeyed, at most 50 pages) and return each page's
        URL, title, page type and the start of its main-content Markdown. `pattern` limits followed links.
        Blocked or challenge pages are listed with an `error` field instead of content. The first blocked page ends
        the crawl: no further links are followed (a blocked site stays blocked; nothing here retries, waits it out or
        works around it), and the tool never pauses a domain for a block."""
        from omniscrape.crawler import CrawlEngine, LinkExtractor, Request, Spider

        links = LinkExtractor(allow=[pattern] if pattern else None, same_domain=True)
        budget = max(1, min(max_pages, MAX_CRAWL_PAGES))
        blocked_seen = False                  # set by blocked_item: once any page is blocked, parse stops following links

        class AgentSpider(Spider):
            name = "mcp-crawl"
            start_urls = [url]

            async def parse(self, response, selector):
                page = omniscrape.build_scrape_result(response)
                yield {"url": page.url, "title": page.title, "content_type": page.content_type,
                       "markdown": page.fit_markdown[:_CRAWL_MARKDOWN_CHARS]}
                if blocked_seen:
                    return                    # a tool call must end promptly: no more requests to a site that is blocking us
                for link in links.extract(selector, response.url):
                    yield Request(link)

        def blocked_item(request, response):
            # the engine hands a challenge / access-denied page served with HTTP 200 here instead of parsing it: one error item,
            # no content and no links
            nonlocal blocked_seen
            blocked_seen = True
            defense = getattr(response.defense_detected, "value", response.defense_detected)
            item = {"url": response.url, "error": f"blocked (anti-bot: {defense})"}
            if getattr(response, "block_reason", None):
                item["block_reason"] = response.block_reason
            return [item]

        # block_pause_s=0: a tool call must not stall 30 s per blocked page (the library default for a long crawl)
        pages = [item async for item in CrawlEngine(AgentSpider(), max_pages=budget, concurrency=4, block_pause_s=0,
                                                     on_blocked=blocked_item, max_browser_pages=10).stream()]
        return json.dumps(pages, ensure_ascii=False)

    if os.environ.get(ENV_ENABLE) == "1":
        _register_llm_tools(mcp, fetch_page, ToolError)

    @mcp.tool()
    async def screenshot(url: str, full_page: bool = False, wait_for: Optional[str] = None) -> Image:
        """PNG screenshot of a page rendered in a real browser (needs the `browser` extra and Chromium)."""
        try:
            res = await fetch_page(url, stealth_hint=False, tier=2, screenshot=True, full_page=full_page,
                                   wait_for=wait_for)
        except ImportError as exc:
            raise ToolError("Screenshots need: pip install 'omni-scraper[browser]' && playwright install chromium") \
                from exc
        if not res.screenshot:
            raise ToolError(f"No screenshot was captured for {url}")
        return Image(data=res.screenshot, format="png")

    return mcp


def run_mcp_server(transport: str = "stdio", host: str = "127.0.0.1", port: int = 8000) -> None:
    """Start the MCP server over stdio (default) or streamable HTTP."""
    from omniscrape.exceptions import ConfigError, LLMNotInstalledError

    try:
        server = build_server()
    except LLMNotInstalledError as exc:          # an ImportError subclass: must be caught before the fastmcp case
        raise SystemExit(f"{exc.message}")
    except ConfigError as exc:
        raise SystemExit(f"error: {exc}")
    except ImportError:
        raise SystemExit("The MCP server needs fastmcp: pip install 'omni-scraper[mcp]'")
    if transport == "stdio":
        server.run()
    else:
        server.run(transport="http", host=host, port=port)
