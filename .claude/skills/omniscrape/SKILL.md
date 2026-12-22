---
name: omniscrape
description: Use OmniScrape cleanly for web fetching, JS browser rendering, self-healing CSS/XPath selectors, structured extraction (products, articles, listings, schemas), LLM-ready Markdown, polite resumable crawling, CLI usage, and MCP server integration. Activate whenever writing or debugging code that scrapes pages, parses HTML, runs spiders, or connects AI agents to OmniScrape.
---

# OmniScrape Skill

Use OmniScrape as a layered pipeline: pick the lightest tool that solves the target site, reuse sessions/clients for multiple URLs, and rely on built-in extractors before writing custom regexes.

Read [references/api_cheatsheet.md](./references/api_cheatsheet.md) when you need full parameter lists for `OmniClient`, browser `actions`, `Selector.extract` schemas, `CrawlEngine`, or MCP tool signatures.

---

## 1. Choose the Right Entry Point

| Goal | Best API / Command | Notes |
|---|---|---|
| One-off async scrape | `await omniscrape.scrape(url)` | Auto-escalates client-rendered shells (empty app mount, script-written pages) from tier 1 → tier 2; `auto_render` re-fetches a page that built to nothing; without a browser installed the unrendered page comes back with a warning |
| One-off sync scrape | `omniscrape.scrape_sync(url)` | Wraps `asyncio.run(scrape(...))` |
| Many URLs concurrently | `await omniscrape.fetch_many(urls, ...)` / `scrape_many(...)` | Shares one `OmniClient` + per-domain throttling |
| Long-lived session / custom config | `async with OmniClient(...) as client:` | Reuses TLS session, browser instance, `cache_responses=True` (304) |
| Custom HTML parsing / CSS / XPath | `Selector(html, url=url)` | Supports `::text`, `::attr(href)`, `.re()`, `.extract(schema)`, `adaptive=True` |
| High-speed pure CSS parsing | `Selector(html, backend="selectolax")` | Requires `omni-scraper[fast]` (`selectolax`) |
| Any page type (recipe, event, job, reviews, FAQ, contacts, breadcrumbs, next page, tables) | `page.content_type` / `page.entities` from `scrape()`, or `extract_entities(html, url)` | Structured data first, DOM fallbacks; `detect_content_type` classifies the page |
| Zero-config commerce / news | `extract_product(html, url)` / `extract_listings(html, url)` / `scrape_article(url)` | Uses JSON-LD (`@id` resolved), Microdata, RDFa, OG, Shopify JSON, DOM |
| RAG / LLM context | `fit_markdown(html, url=url, query=..., links=True, citations=True, max_tokens=...)` + `chunk_markdown(md)` | Strips nav/footer/boilerplate and filters blocks with BM25 |
| Multi-page crawl | `CrawlEngine(spider, storage=..., max_pages=..., queue_path=...)` | Obeys `robots.txt`, `Crawl-delay`, dedup, SQLite pause/resume |
| URL discovery | `await omniscrape.map_site(url, search=..., limit=...)` | Reads `robots.txt` sitemaps + `/sitemap.xml` + start page links |
| Fill a pydantic / JSON schema with an LLM | `await extract_llm(url, Schema, provider=ClaudeProvider())` (rules first, model only for missing fields; needs `omni-scraper[claude]` or `[llm]`; page content goes to the provider) | Budgets: `LLMBudget`; `--dry-run` / `estimate_llm` first |
| Pay the model once per site | `gen = await generate_schema([url1, url2], Schema, provider=...)` then `extract_with(gen, html, Schema)` | Validated on all sample pages; later pages need no model |
| Quick CLI | `omniscrape get <url> -f markdown` / `crawl` / `map` / `extract --schema f.json` / `schema generate` / `session <url> --save state.json` (a person logs in once; reuse with `--state`) / `shell` | Data on stdout, logs on stderr |
| Replay a dev-tools request | `await fetch_curl("curl ...")` / `omniscrape curl "curl ..."` | Paste a browser's *Copy as cURL* (bash or cmd style) |
| Agent MCP | `omniscrape mcp` | 11 tools (plus `extract_llm` and `generate_schema` only when `OMNISCRAPE_MCP_LLM=1`): `scrape_url`, `scrape_product`, `scrape_article`, `get_markdown`, `map_site`, `extract_entities`, `extract_schema`, `extract_listings`, `get_links`, `crawl_site`, `screenshot` |

---

## 2. Fetching Tiers & Resilience

OmniScrape has three progressive tiers (plus optional `httpx` HTTP/2):

- **Tier 1 (`tier=1` / `"http"` — `FastFetcher`)**: `curl_cffi` HTTP/2 with browser TLS impersonation. Always start here (or leave `tier=None` for auto mode).
- **Tier 2 (`tier=2` / `"browser"` — `DynamicFetcher`)**: Playwright Chromium. Auto mode escalates here automatically when Tier 1 returns an empty SPA shell. One browser launches lazily per fetcher, with isolated contexts per request (or `fetcher_options={2: {"isolate": False}}` for pooled shared-context speed).
- **Tier 3 (`tier=3` / `"stealth"` — `StealthFetcher`)**: patchright Chromium (`omni-scraper[stealth]`, then `patchright install chromium`), Camoufox/Camoucat (`omni-scraper[stealth-firefox]`, `engine="camoufox"`) or hardened Playwright Chromium; `engine="auto"` picks in that order. No CAPTCHA or challenge solving. Never selected automatically: a blocked page is not escalated to it (`allow_stealth` is a deprecated no-op); use it only by choosing `tier=3`.

```python
from omniscrape import OmniClient, ProxyPoolManager
from omniscrape.resilience import CircuitBreaker, DeadLetterQueue

async with OmniClient(
    retries=2,
    timeout=30.0,
    requests_per_minute=60,  # optional: at most 60 logical fetches per minute per domain
    cache_responses=True,  # ETag / Last-Modified conditional 304 caching
    proxy_pool=ProxyPoolManager(["http://user:pass@p1:8080", "http://p2:8080"], strategy="round_robin"),
    circuit_breaker=CircuitBreaker(failure_threshold=5, recovery_timeout=30),
    dead_letter=DeadLetterQueue("failed.db"),
) as client:
    res = await client.fetch("https://example.com/app", tier=2, wait_for=".item-card", screenshot=True)
```

### Guardrails
- **Never** bypass login walls, paywalls, or solve/bypass CAPTCHAs or anti-bot challenges. If `res.defense_detected != DefenseSystem.NONE` (or `assess_result(res).blocked`), report the access restriction and stop: a block is never retried or escalated automatically, so do not loop on it, and do not add `allow_stealth` (it does nothing).
- For multiple URLs, always reuse `OmniClient` or call `fetch_many` / `scrape_many` instead of calling `omniscrape.scrape()` in a loop (which tears down sessions and browsers on every URL).

### Browser identity (tier 1)
Each curl_cffi profile sends a coherent TLS fingerprint *and* headers. Pick one or rotate:

```python
await omniscrape.fetch(url, impersonate="safari", http_version="3")
OmniClient(fetcher_options={1: {"impersonate": ["chrome", "safari", "firefox"]}})          # one identity per host
OmniClient(fetcher_options={1: {"impersonate": ["chrome", "edge"], "rotate": "request"}})  # cycle per request
```
Profiles: `chrome`, `edge`, `safari`, `firefox`, `chrome_android`, `safari_ios` (or pinned, e.g. `chrome131`).

---

## 3. Selectors, Schemas & Self-Healing

Prefer `Selector` over BeautifulSoup loops (BeautifulSoup is not a dependency):

```python
from omniscrape import Selector

sel = Selector(html, url="https://shop.example/p/1")
title = sel.css("h1::text").get()
links = sel.css("a.product::attr(href)").getall()
prices = sel.css("span.price").re(r"[\d,.]+")

item = sel.extract({
    "title": "h1::text",
    "price": {"selector": ".price::text", "type": "price"},
    "published": {"selector": "time::attr(datetime)", "type": "date"},
    "tags": {"selector": "ul.tags li::text", "all": True},
})
```

For fragile targets across site redesigns, enable `adaptive=True` with persistent SQLite storage:

```python
# Baseline run: record 12+ element signals
s1 = Selector(html_v1, url=url, adaptive=True, storage="fingerprints.db")
s1.css(".price-box .now", identifier="price", auto_save=True)

# After markup changes: relocate automatically
s2 = Selector(html_v2, url=url, adaptive=True, storage="fingerprints.db")
price_el = s2.css(".price-box .now", identifier="price", adaptive=True)[0]
```

---

## 4. Crawling Pattern

Subclass `Spider`, keep `LinkExtractor(same_domain=True)` scoped, and pass `CrawlEngine` a storage backend and `queue_path` if pause/resume is needed:

```python
import asyncio
from omniscrape import CrawlEngine, JSONLStorage, LinkExtractor, Request, Spider

links = LinkExtractor(same_domain=True, allow=[r"/catalogue/"])

class CatalogSpider(Spider):
    name = "catalog"
    start_urls = ["https://books.toscrape.com/"]
    concurrency = 8

    async def parse(self, response, selector):
        if selector.css("div.product_main"):
            yield selector.extract({
                "title": "h1::text",
                "price": {"selector": "p.price_color::text", "type": "price"},
            })
        for next_url in links.extract(selector, response.url):
            yield Request(next_url)   # Request(url, meta={...}) arrives as response.meta

stats = asyncio.run(
    CrawlEngine(
        CatalogSpider(),
        storage=JSONLStorage("out.jsonl"),
        max_pages=200,
        start_from_sitemap=False,
        queue_path="catalog-queue.db",
    ).run()
)
```

Mix fetch configurations in one spider with named sessions (persisted across resume):

```python
class Shop(Spider):
    sessions = {"http": {"tier": 1, "impersonate": "chrome"}, "browser": {"tier": 2, "wait_for": ".price"}}
    default_session = "http"

    async def parse(self, response, selector):
        for href in selector.css("a.product::attr(href)").getall():
            yield Request(href, session="browser", callback=self.parse_product)
        if (nxt := omniscrape.find_next_page(response.html, response.url)):
            yield Request(nxt)
```

---

## 4b. Any Page Type Without Selectors

```python
page = await omniscrape.scrape(url)
page.content_type          # product | article | recipe | event | job | listing | faq | organization | other
page.entities.recipe       # Recipe: ingredients, instructions, times in minutes, servings, rating
page.entities.jobs         # [JobPosting]: company, location, remote, salary_min/max/currency/period
page.entities.events       # [Event]: start/end date, location, organizer, price, ticket_url
page.entities.reviews, page.entities.rating, page.entities.faq
page.entities.organization # emails, phones, address, social_profiles
page.entities.breadcrumbs, page.entities.next_page, page.entities.tables
```
`scrape()` only reports `product` on product pages (or pages with Product markup) and no `article` on
product/listing pages, so check `content_type` before trusting either.

---

## 5. MCP & CLI Integration

Start the MCP server for Claude Desktop, Cursor, or Antigravity:

```bash
pip install "omni-scraper[mcp]"            # PyPI name is omni-scraper; the import and command are omniscrape
omniscrape mcp                              # stdio transport
omniscrape mcp --transport http --port 8000 # streamable HTTP at /mcp
```

Claude Code: `claude mcp add omniscrape -- omniscrape mcp` (or install the repo as a Claude Code plugin, which bundles this MCP server entry).

CLI:

```bash
omniscrape get https://example.com -f markdown
omniscrape get https://example.com -f json --tier 2 > page.json
omniscrape get https://example.com --css "h1"          # print matching text
omniscrape crawl https://books.toscrape.com/ --max-pages 100 -o books.jsonl --resume
omniscrape map https://example.com --search pricing
omniscrape extract https://example.com --schema schema.json
omniscrape shell https://example.com                   # REPL with `page` and `response` loaded
```
