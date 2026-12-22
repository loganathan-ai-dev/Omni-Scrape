<div align="center">

<img src="https://raw.githubusercontent.com/loganathan-ai-dev/Omni-Scrape/main/docs/assets/logo-mark.png" alt="OmniScrape logo" width="180">

# OmniScrape

**Adaptive web scraping for Python.** Tiered HTTP / browser / stealth fetching, self-healing selectors, zero-config product and article extraction, LLM-ready Markdown, a polite resumable crawler, a CLI and an MCP server, behind one small API.

[![PyPI](https://img.shields.io/pypi/v/omni-scraper.svg?color=0a7cff)](https://pypi.org/project/omni-scraper/)
[![Python](https://img.shields.io/pypi/pyversions/omni-scraper.svg)](https://pypi.org/project/omni-scraper/)
[![CI](https://github.com/loganathan-ai-dev/Omni-Scrape/actions/workflows/ci.yml/badge.svg)](https://github.com/loganathan-ai-dev/Omni-Scrape/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](https://github.com/loganathan-ai-dev/Omni-Scrape/blob/main/LICENSE)
[![Ruff](https://img.shields.io/badge/lint-ruff-261230.svg)](https://github.com/astral-sh/ruff)
[![Typed](https://img.shields.io/badge/typing-py.typed-informational.svg)](https://peps.python.org/pep-0561/)

[Install](#install) · [Quick start](#quick-start) · [Features](#features) · [Benchmarks](#benchmarks) · [Compare](#how-it-compares) · [Docs](#documentation) · [Contributing](#contributing)

</div>

```python
import omniscrape

page = omniscrape.scrape_sync("https://books.toscrape.com/catalogue/a-light-in-the-attic_1000/index.html")
page.product.title, page.product.price, page.product.currency   # ('A Light in the Attic', 51.77, 'GBP')
print(page.fit_markdown)                                         # main content only, as clean Markdown
print(len(page.markdown))                                        # the whole page (minus navigation chrome) as Markdown
```

> [!NOTE]
> The PyPI package is named **`omni-scraper`** (the name `omniscrape` belongs to an unrelated project). You still `import omniscrape` and run the `omniscrape` command.

## Install

Requires Python 3.11+.

```bash
pip install omni-scraper
```

| Extra | Adds | Install |
|---|---|---|
| `browser` | Playwright Chromium rendering, actions, screenshots, PDF | `pip install "omni-scraper[browser]"` then `playwright install chromium` |
| `stealth` | patchright (undetected Chromium) for opt-in stealth (`tier=3`); then `patchright install chromium` (the `browser` extra needs `playwright install chromium`, a different revision) | `pip install "omni-scraper[stealth]"` |
| `stealth-firefox` | Camoufox/Camoucat (patched Firefox) as the stealth engine; pins an older Playwright, so not in `all` | `pip install "omni-scraper[stealth-firefox]"` |
| `fast` | Opt-in `selectolax` Lexbor CSS backend | `pip install "omni-scraper[fast]"` |
| `httpx` | Alternative HTTP/2 client (`tier="httpx"`) | `pip install "omni-scraper[httpx]"` |
| `storage` | DuckDB output | `pip install "omni-scraper[storage]"` |
| `markdown` | Exact token counts via `tiktoken` | `pip install "omni-scraper[markdown]"` |
| `mcp` | MCP server for AI agents | `pip install "omni-scraper[mcp]"` |
| `shell` | IPython for `omniscrape shell` | `pip install "omni-scraper[shell]"` |
| `claude` | Native Claude adapter for LLM extraction (not in `all`) | `pip install "omni-scraper[claude]"` |
| `llm` | LiteLLM adapter for other providers, version-pinned (not in `all`) | `pip install "omni-scraper[llm]"` |
| `all` | Every extra above except `claude` and `llm` | `pip install "omni-scraper[all]"` |

## Features

| | |
|---|---|
| **3-tier fetching** | `curl_cffi` HTTP with a real browser's TLS fingerprint *and* matching headers (`tier=1`; Chrome, Edge, Safari, Firefox, Android, iOS profiles, rotation, HTTP/3), automatic escalation of client-rendered pages to Playwright (`tier=2`; detected from the HTML, with a re-render safety net in `scrape()`), opt-in stealth browser (`tier=3`: patchright Chromium or Camoufox). |
| **Self-healing selectors** | Remembers 12 structural, context and content signals per element and relocates it after class renames, tag swaps, wrappers and attribute churn, rejecting ambiguous matches. |
| **Zero-config extraction for every page type** | Products, articles, listing cards, recipes, events, job postings, reviews and ratings, FAQs, organisation contacts, breadcrumbs, next-page links and data tables, from JSON-LD, Microdata, RDFa, OpenGraph and DOM fallbacks. No selectors needed. |
| **Page-type detection** | Every `scrape()` result says what the page is: product, article, recipe, event, job, listing, faq, organization or other. |
| **Declarative schemas** | `Selector.extract({...})` with price, date, unit, number, text and url normalizers. |
| **Optional LLM extraction** | `extract_llm` fills your pydantic or JSON schema from a page (rules first, the model only for missing fields), with token/cost budgets and a cache; `generate_schema` has a model write selectors once so later pages need no model. Claude or any LiteLLM provider, opt-in extras, page content is sent to the provider you choose. See [docs/llm-extraction.md](docs/llm-extraction.md). |
| **LLM-ready Markdown** | Main-content `fit_markdown`, BM25 query filtering, numbered citations, token-bounded `chunk_markdown`. |
| **Polite resumable crawler** | `robots.txt` on by default, `Crawl-delay`, AutoThrottle, `Retry-After` pauses, a per-domain `requests_per_minute` cap, a pause after blocked pages (never crawled through), sitemap seeding, SQLite pause/resume, streaming, multi-session spiders (HTTP and browser pages in one crawl). |
| **CLI** | `get`, `crawl`, `map`, `extract`, `schema generate`, `curl` (replay "Copy as cURL"), `session` (log in once in a real browser, reuse it with `--state`), `shell`, `mcp`; output format from the file extension. |
| **MCP server** | FastMCP over stdio or streamable HTTP, eleven tools including page entities, schema extraction, listings, links, bounded crawls and screenshots, plus two opt-in LLM tools (`OMNISCRAPE_MCP_LLM=1`). |
| **Agent skill and plugin** | Ready-made skill for Claude Code and other agents, plus a Claude Code plugin. |

```mermaid
flowchart LR
    U[URL] --> F1[Tier 1<br/>HTTP + TLS fingerprint]
    F1 -->|empty JS shell| F2[Tier 2<br/>Playwright browser]
    F1 -.->|explicit tier=3 only| F3[Tier 3<br/>Stealth browser]
    F2 --> R[FetchResult]
    F1 --> R
    F3 --> R
    R --> P[Selector<br/>CSS / XPath / adaptive]
    R --> X[Extractors<br/>product / article / listings<br/>recipe / event / job / FAQ / contacts]
    R --> M[fit_markdown<br/>chunk_markdown]
    P --> S[(JSONL / DuckDB)]
    X --> S
```

## Quick start

<details open>
<summary><b>Single page and batch scraping</b></summary>

```python
import asyncio
import omniscrape

async def main():
    page = await omniscrape.scrape("https://quotes.toscrape.com/")
    print(page.title)           # page title
    print(page.fit_markdown[:300])  # main-content Markdown, boilerplate removed (page.markdown = the whole page)
    print(page.links[:5])       # absolute links
    print(page.metadata)        # title, author, dates, site name, description, language

    pages = await omniscrape.scrape_many(
        ["https://quotes.toscrape.com/page/1/", "https://quotes.toscrape.com/page/2/"],
        concurrency=4,
        per_domain_concurrency=2,
    )

asyncio.run(main())
```
</details>

<details open>
<summary><b>Any kind of page: recipes, events, jobs, reviews, FAQ, contacts, pagination</b></summary>

```python
import omniscrape

page = omniscrape.scrape_sync("https://example.com/some-page")
page.content_type                      # 'recipe' | 'event' | 'job' | 'product' | 'article' | 'listing' | ...
ents = page.entities
ents.recipe.ingredients, ents.recipe.total_time_minutes
[(job.title, job.company, job.salary_min, job.remote) for job in ents.jobs]
[(e.title, e.start_date, e.location_name) for e in ents.events]
ents.rating, ents.rating_count, ents.reviews[:3]
[(q.question, q.answer) for q in ents.faq]
ents.organization.emails, ents.organization.phones, ents.organization.social_profiles
[c.name for c in ents.breadcrumbs], ents.next_page, ents.tables

# The same extractors work on HTML you already have:
from omniscrape import extract_entities, detect_content_type, find_next_page
extract_entities(html, url).jobs
```
</details>

<details>
<summary><b>Retries, proxies, caching, circuit breaker</b></summary>

```python
from omniscrape import OmniClient, ProxyPoolManager
from omniscrape.resilience import CircuitBreaker, DeadLetterQueue

async with OmniClient(
    retries=2,                        # transport errors, 429 (Retry-After) and 5xx
    timeout=30,
    cache_responses=True,             # ETag / Last-Modified conditional 304 caching
    headers={"Accept-Language": "en-GB"},
    proxy_pool=ProxyPoolManager(["http://user:pass@p1:8080", "http://p2:8080"], strategy="round_robin"),
    circuit_breaker=CircuitBreaker(failure_threshold=5, recovery_timeout=30),
    dead_letter=DeadLetterQueue("failed.db"),
) as client:
    res = await client.fetch("https://example.com/a")
    pages = await client.scrape_many(["https://example.com/b", "https://example.com/c"], concurrency=4)
```

Proxy strategies: `round_robin`, `random`, `sticky` (one proxy per domain), `latency`. `ProxyPoolManager.from_file()`
reads a plain list (`host:port:user:pass` and friends); `omniscrape proxies check FILE` tests it. Register your own fetcher with `register_fetcher("my-api", MyApiFetcher)`.

Browser identity for the HTTP tier: every profile sends its own TLS fingerprint *and* headers, so they never contradict each other.

```python
await omniscrape.fetch(url, impersonate="safari")                  # one request as Safari
await omniscrape.fetch(url, http_version="3")                      # HTTP/3
OmniClient(fetcher_options={1: {"impersonate": ["chrome", "safari", "firefox"]}})   # rotate, one per host
OmniClient(fetcher_options={1: {"impersonate": ["chrome", "edge"], "rotate": "request"}})

# Replay a request copied from the browser's dev tools ("Copy as cURL"):
res = await omniscrape.fetch_curl("curl 'https://api.example.com/items?page=2' -H 'accept: application/json'")
```
</details>

<details>
<summary><b>Browser rendering and page actions</b></summary>

```python
res = await omniscrape.fetch(
    "https://example.com/products",
    tier=2,
    wait_for=".product-card",
    actions=[
        {"type": "click", "selector": "button.load-more"},
        {"type": "infinite_scroll", "max_scrolls": 5},
        {"type": "type", "selector": "input[name=q]", "text": "lamp"},
        {"type": "press", "key": "Enter"},
        {"type": "wait", "milliseconds": 500},
        {"type": "evaluate", "script": "() => document.querySelectorAll('.product-card').length"},
    ],
    screenshot=True,
    capture_network=True,
)
```

Actions: `click`, `type`/`write`/`fill`, `press`, `scroll` (`direction`, `amount`, or `to: "top"|"bottom"`), `infinite_scroll`, `wait` (`milliseconds`), `evaluate`, `screenshot`, `scrape`. Add `"optional": True` to continue if an action fails.
</details>

<details>
<summary><b>Selectors, schemas and self-healing</b></summary>

```python
from omniscrape import Selector

page = Selector(html, url="https://shop.example/list")
page.css("div.card h3::text").getall()
page.css("div.card a::attr(href)").get()
page.css("span.price").re(r"\$([\d.]+)")
page.xpath("//div[@data-sku='B2']/h3/text()").get()

item = page.extract({
    "title": "div.pdp h1::text",
    "price": {"selector": "div.pdp .price::text", "type": "price"},
    "tags": {"selector": "ul.tags li::text", "all": True},
})

# Self-healing: save a fingerprint once...
page = Selector(html_v1, url="https://shop.example/item/1", adaptive=True, storage="fingerprints.db")
page.css(".price-current", identifier="price", auto_save=True)

# ...and after a redesign the same call relocates the element.
page = Selector(html_v2, url="https://shop.example/item/1", adaptive=True, storage="fingerprints.db")
page.css(".price-current", identifier="price", adaptive=True)[0].text
```
</details>

<details>
<summary><b>Zero-config products, articles, listings and Markdown</b></summary>

```python
from omniscrape import extract_product, extract_listings, extract_metadata, fit_markdown, chunk_markdown

product = extract_product(html, url)              # JSON-LD, Microdata, RDFa, OG, Shopify JSON, DOM
listings = extract_listings(category_html, url)   # repeated cards on category / search pages
meta = extract_metadata(html, url)                # title, author, dates, tags
md = fit_markdown(html, url=url, query="pricing", links=True, citations=True, max_tokens=2000)
chunks = chunk_markdown(md, max_tokens=512)
```
</details>

<details>
<summary><b>Crawling with pause / resume</b></summary>

```python
import asyncio
from omniscrape import CrawlEngine, JSONLStorage, LinkExtractor, Request, Spider

links = LinkExtractor(same_domain=True)

class Books(Spider):
    name = "books"
    start_urls = ["https://books.toscrape.com/"]
    concurrency = 8

    async def parse(self, response, selector):
        if selector.css("div.product_main"):
            yield {"title": selector.css("h1::text").get(), "price": selector.css("p.price_color::text").get()}
        for url in links.extract(selector, response.url):
            yield Request(url, meta={"from": response.url})   # arrives as response.meta in the callback

stats = asyncio.run(CrawlEngine(
    Books(), storage=JSONLStorage("books.jsonl"), max_pages=200, queue_path="books-queue.db",
).run())
```

Multi-session spiders mix fetch configurations in one crawl, e.g. fast HTTP for category pages and a real browser for JavaScript product pages:

```python
class Shop(Spider):
    name = "shop"
    start_urls = ["https://shop.example/catalog"]
    sessions = {
        "http": {"tier": 1, "impersonate": "chrome"},
        "browser": {"tier": 2, "wait_for": ".price"},
    }
    default_session = "http"

    async def parse(self, response, selector):
        for href in selector.css("a.product::attr(href)").getall():
            yield Request(href, session="browser", callback=self.parse_product)
        if (nxt := omniscrape.find_next_page(response.html, response.url)):
            yield Request(nxt)

    async def parse_product(self, response, selector):
        yield omniscrape.build_scrape_result(response).product
```
</details>

### Command line

```bash
omniscrape get https://books.toscrape.com/                      # summary table
omniscrape get URL -f json > page.json                          # data on stdout, logs on stderr
omniscrape get URL -o page.md                                   # format from the extension: .json .md .html .txt
omniscrape get URL --css "h1::text" -H "Accept-Language: en" --proxy http://p:8080
omniscrape get URL --impersonate safari --http-version 3
omniscrape curl "curl 'https://api.example.com/x' -H 'accept: application/json'" -f json
omniscrape crawl https://books.toscrape.com/ --max-pages 100 -o books.jsonl --resume
omniscrape map https://example.com --search pricing
omniscrape extract URL --schema schema.json
omniscrape extract URL --json-schema mug.json --llm claude --dry-run   # LLM extraction: estimate first
omniscrape schema generate URL1 URL2 --json-schema mug.json --llm claude -o mug.selectors.json
omniscrape shell URL                                            # REPL with page, response, curl(), uncurl()
omniscrape mcp                                                  # stdio MCP server
omniscrape mcp --transport http --port 8000                     # streamable HTTP at /mcp
```

## Benchmarks

Reproducible, offline-first and honest about scope. Each tool runs in its own isolated virtual environment against the same corpus and a local test server. Ground truth comes from each page's own markup, never from another tool's output.

**Run:** `20261211-163036-rival-recheck`, 2026-12-11, Windows 11, Intel 12-thread CPU, 11.7 GB RAM, Python 3.12 environments, 5 repeats, measured at commit `215967f` plus uncommitted release fixes (`git_dirty: true`). OmniScrape (development build after 0.1.0; it still reports version 0.1.0) against Scrapling 0.5.1 and Trafilatura 2.4.0, plus Crawl4AI 0.9.6, Scrapy 2.20.0, Crawlee 1.11.3, selectolax 1.0.2, lxml 6.1.3, parsel 1.12.1, BeautifulSoup 4.15.0, markdownify 1.2.4 and html2text 2025.4.15 in the suites each of them supports. Raw numbers are committed in [`benchmarks/published/2026-12-11-rival-recheck/`](https://github.com/loganathan-ai-dev/Omni-Scrape/tree/main/benchmarks/published/2026-12-11-rival-recheck); the previous run, made for the 0.1.0 release, stays in [`benchmarks/published/2026-11-27-release/`](https://github.com/loganathan-ai-dev/Omni-Scrape/tree/main/benchmarks/published/2026-11-27-release) for comparison.

### At a glance

| Suite | Metric | OmniScrape | Scrapling 0.5.1 | Trafilatura 2.4.0 |
|---|---|---:|---:|---:|
| Self-healing selectors | Recovered, 1,377 broken cases | **100.0%** | 85.3% | n/a |
| Self-healing selectors | Wrong element picked | **0** | 202 | n/a |
| Self-healing selectors | Time per page | **23.3 ms** | 68.9 ms | n/a |
| Parsing, 143 pages × 5 | Pages per second | **466.6** | 393.1 | n/a |
| Crawl, 300 pages, concurrency 8 | Pages per second | **180.2** | 159.8 | n/a |
| JavaScript rendering, 60 pages | Pages per second | **13.9** | 10.4 | n/a |
| Live crawl, quotes.toscrape.com | Pages per second | **4.05** | 3.71 | n/a |
| Live crawl, books.toscrape.com | Pages per second | **5.29** | 4.83 | n/a |
| Main-content Markdown, 66 pages | F1 | **0.9903** | n/a | 0.9807 |
| Article extraction, 126 pages | F1 | **0.9418** | n/a | 0.9003 |
| Product extraction | F1 | **1.000** | n/a | not supported |
| Recipes, events, jobs, reviews, FAQ, contacts, page type | Zero-config | **yes** | not offered | not offered |

OmniScrape does not win every row. selectolax, a bare HTML parser with no selector healing or extraction on top, parsed about 4× faster (1872.3 vs 466.6 pages/s); OmniScrape can use it as an opt-in CSS backend (the `fast` extra). Scrapling used slightly less peak memory while parsing and in the selector suite. OmniScrape's parsing lead over Scrapling is about 19%, much smaller than the 40% of the previous run, and run-to-run variance is large: Scrapling 0.5.1's own parse speed moved from 338.1 to 393.1 pages/s between the two runs with no version change, so numbers from different runs and machines are not directly comparable. Both live crawls are network-bound and only 20 and 40 pages long.

### Other tools in the same run

The same run also measured the other tools the harness supports, each only in the suites it supports.

| Suite | Metric | Tool | Result | OmniScrape, same run |
|---|---|---|---:|---:|
| Parsing, 143 pages × 5 | Pages per second | selectolax 1.0.2 | 1872.3 | 466.6 |
| Parsing | Pages per second | lxml 6.1.3 | 371.4 | 466.6 |
| Parsing | Pages per second | parsel 1.12.1 | 250.1 | 466.6 |
| Parsing | Pages per second | BeautifulSoup 4.15.0 + lxml | 73.1 | 466.6 |
| Parsing | Pages per second | BeautifulSoup 4.15.0 + html.parser | 67.1 | 466.6 |
| Main-content Markdown, 66 pages | F1 | Crawl4AI 0.9.6, fit Markdown | 0.8100 | 0.9903 |
| Main-content Markdown | F1 | Crawl4AI 0.9.6, raw Markdown | 0.6729 | 0.9903 |
| Main-content Markdown | F1 | markdownify 1.2.4 (whole page) | 0.7591 | 0.9903 |
| Main-content Markdown | F1 | html2text 2025.4.15 (whole page) | 0.6950 | 0.9903 |
| JavaScript rendering, 60 pages | Pages per second | Crawl4AI 0.9.6 | 6.13 | 13.91 |
| Crawl, 300 pages, concurrency 8 | Pages/s · duplicate requests · peak RSS | Scrapy 2.20.0 | 112.1 · 1 · 81.1 MB | 180.2 · 0 · 45.2 MB |
| Crawl | Pages/s · duplicate requests · peak RSS | Crawlee 1.11.3 | 58.2 · 0 · 61.0 MB | 180.2 · 0 · 45.2 MB |
| Crawl | Pages/s · duplicate requests · peak RSS | Crawl4AI 0.9.6 | timed out | 180.2 · 0 · 45.2 MB |
| Live crawl, quotes / books | Pages per second | Scrapy 2.20.0 | 3.21 / 4.34 | 4.05 / 5.29 |
| Live crawl, quotes / books | Pages per second | Crawlee 1.11.3 | 3.23 / 3.68 | 4.05 / 5.29 |

Every tool runs through its default adapter in `benchmarks/adapters/`; none was tuned. Crawl4AI's crawl worker hit the harness's 900 s timeout: that is a harness timeout with the default (browser-driven, never-tuned) adapter, not a statement about Crawl4AI's real-world crawl speed, so it is not ranked. Scrapy 2.20.0 and Crawlee 1.11.3 fetched all 321 allowed pages with 0 `robots.txt` violations and recovered all 10 flaky HTTP 500s. Crawl4AI's raw Markdown, markdownify and html2text convert the whole page, navigation included, by design (baselines); Crawl4AI's "fit" Markdown applies its pruning filter. Live crawls are single polite runs of 20 and 40 pages and network-bound.

<details>
<summary><b>Self-healing selectors: recovery by mutation type</b></summary>

1,377 deliberately broken selectors across 60 pages (dev set 592, holdout 785).

| Tool | Recovered | Wrong element | Missed | ms per page variant | Peak RSS |
|---|---:|---:|---:|---:|---:|
| **OmniScrape** | **100.0%** (1,377) | **0** | 0 | **23.3** | 51.1 MB |
| Scrapling 0.5.1 | 85.3% (1,175) | 202 | 0 | 68.9 | **50.5 MB** |

| Mutation | OmniScrape | Scrapling |
|---|---:|---:|
| All classes renamed | **100%** | 100% |
| Content changed | **100%** | 100% |
| IDs and `data-*` churned | **100%** | 96.5% |
| Look-alike siblings inserted | **100%** | 92.9% |
| Element wrapped | **100%** | 92.2% |
| Tag swapped | **100%** | 60.1% |
| Combined redesign | **100%** | 57.1% |

> [!NOTE]
> The mutations are generated by this repository's own script (`benchmarks/corpus/adaptive_cases.py`), so this is a self-benchmark: it shows how each tool copes with these classes of change, not an independent verdict. Run it yourself.
</details>

<details>
<summary><b>Parsing, crawling, rendering and startup</b></summary>

| Suite | Metric | OmniScrape | Scrapling 0.5.1 |
|---|---|---:|---:|
| Startup | Cold `import` time | **0.004 s** | 0.132 s |
| Startup | RSS after import | **26.8 MB** | 31.7 MB |
| Parse, 143 docs × 5 | Docs/s · MB/s · peak RSS | **466.6** · 12.8 · 51.8 MB | 393.1 · 10.8 · **45.6 MB** |
| Crawl, 300 pages, concurrency 8, robots on, 10 flaky 500s | Pages/s · peak RSS | **180.2** · **45.2 MB** | 159.8 · 59.9 MB |
| Live crawl, quotes (20 pages, concurrency 2) | Pages/s · peak RSS | **4.05** · **48.7 MB** | 3.71 · 62.6 MB |
| Live crawl, books (40 pages, concurrency 2) | Pages/s · peak RSS | **5.29** · **48.7 MB** | 4.83 · 62.6 MB |
| JS render, 60 pages, concurrency 4, shared context | Pages/s · peak RSS | **13.91** · 879 MB | 10.41 · 1,136 MB |
| JS render, isolated contexts | Pages/s · peak RSS | 13.82 · **598 MB** | n/a |

Crawl correctness for both tools: 321/321 allowed pages fetched, 0 `robots.txt` violations, 0 duplicate requests, 10/10 flaky HTTP 500s recovered. All 60 rendered pages succeeded for every tool, Crawl4AI included. Crawl throughput over 3 runs: OmniScrape 180.2 pages/s (stdev 5.8), Scrapling 159.8 (stdev 3.5), Scrapy 112.1 (stdev 5.8), Crawlee 58.2 (stdev 12.3).
</details>

<details>
<summary><b>Markdown and zero-config extraction vs Trafilatura</b></summary>

| Suite | Metric | OmniScrape | Trafilatura 2.4.0 |
|---|---|---:|---:|
| Markdown, 66 pages | F1, overall | **0.9903** | 0.9807 |
| Markdown | F1, holdout | **0.9854** | 0.9811 |
| Markdown | F1, handwritten pages | **0.9838** | 0.9602 |
| Markdown | Boilerplate leakage, overall | **0.31%** | 0.96% |
| Markdown | ms per doc · peak RSS | **13.7 ms** · **52.3 MB** | 22.0 ms · 57.3 MB |
| Extract, 126 pages | Product F1 (all / holdout) | **1.000 / 1.000** | not supported |
| Extract | Article F1 (all / holdout) | **0.9418 / 0.8966** | 0.9003 / 0.8479 |
| Extract | ms per doc · peak RSS | **27.6 ms** · **56.7 MB** | 39.5 ms · 101.4 MB |

Trafilatura is scored on article metadata only (title, author, date). The extract timing includes everything `scrape()` does per page: page-type detection and the recipe, event, job, review, FAQ, contact, breadcrumb, pagination and table extractors.
</details>

<details>
<summary><b>Methodology and reproducing</b></summary>

- One subprocess per (tool, suite); competitor tools live in separate environments built by `python -m benchmarks envs`. Each tool runs through its default adapter in `benchmarks/adapters/`, untuned.
- Crawl suite: a local server with 300 pages, 5-25 ms latency, a `robots.txt`, duplicate links and flaky pages. Coverage, duplicates and robots violations are counted **server-side**, not by the tool.
- The render suite reports OmniScrape's shared and isolated browser contexts separately.
- The run was made at commit `215967f` with release fixes applied but not yet committed (`git_dirty`). The package version had not been bumped yet, so the JSON reports OmniScrape as 0.1.0; the library code is the code released as 0.2.0 (no source file changed after the run started).
- Numbers from different runs and machines are not directly comparable. The previous run (`20261127-183312-release-0.1.0`, kept in `benchmarks/published/2026-11-27-release/`, with an earlier run of that day in `benchmarks/published/2026-11-27/`) shows how much they move: Scrapling 0.5.1 parsed at 338.1 pages/s there and 393.1 here. Browser and network suites vary even more.
- LLM extraction is opt-in and has an opt-in benchmark hook (`omniscrape-llm`, `omniscrape-llm-hybrid`; see `benchmarks/README.md`). No LLM extraction numbers have been published yet.

```bash
git clone https://github.com/loganathan-ai-dev/Omni-Scrape.git && cd Omni-Scrape
pip install -e ".[dev,bench]"
python -m benchmarks envs                  # isolated environments per tool (needs uv)
python -m benchmarks run                   # all 9 suites, writes benchmarks/results/<run>/report.html
python -m benchmarks compare OLD_DIR NEW_DIR
```

See [`benchmarks/README.md`](https://github.com/loganathan-ai-dev/Omni-Scrape/blob/main/benchmarks/README.md).
</details>

## How it compares

Cells come from each project's own README or documentation, read on 2026-11-27. `—` means the page does not state it, which is not the same as "no". Corrections welcome via an issue.

| | **OmniScrape** | [Scrapling](https://github.com/D4Vinci/Scrapling) | [Crawl4AI](https://github.com/unclecode/crawl4ai) | [Scrapy](https://github.com/scrapy/scrapy) | [Crawlee (Python)](https://github.com/apify/crawlee-python) | [Trafilatura](https://github.com/adbar/trafilatura) |
|---|:---:|:---:|:---:|:---:|:---:|:---:|
| Async API | ✅ | ✅ | ✅ | engine only | ✅ | — |
| HTTP with TLS/browser impersonation | ✅ 6 browser families, rotation, HTTP/3 | ✅ incl. HTTP/3 | — | — | — | — |
| Real-browser rendering | ✅ | ✅ | ✅ | — | ✅ | — |
| Stealth / anti-bot fetcher | ◐ no challenge solving | ✅ claims Turnstile bypass | ✅ stealth mode | — | — | — |
| Adaptive / self-healing selectors | ✅ | ✅ | — | — | — | — |
| CSS and XPath | ✅ | ✅ | ✅ | ✅ | — | — |
| Spider with concurrency | ✅ | ✅ | ✅ deep crawl | ✅ | ✅ | ◐ |
| Pause / resume | ✅ | ✅ | ◐ crash recovery | — | ◐ persisted queue | — |
| `robots.txt` | ✅ on by default | ✅ opt-in | — | ✅ | — | — |
| Proxy rotation | ✅ | ✅ | ✅ | — | ✅ | — |
| CLI | ✅ | ✅ | ✅ | ✅ | scaffolding only | ✅ |
| Interactive shell | ✅ with curl import | ✅ | — | ✅ | — | — |
| MCP server | ✅ 11 tools | ✅ | ✅ | — | — | — |
| LLM-ready Markdown | ✅ | ✅ | ✅ | — | — | ✅ |
| Zero-config extraction: products, articles | ✅ | — | — | — | — | ✅ articles only |
| Zero-config extraction: recipes, events, jobs, reviews, FAQ, contacts, breadcrumbs, pagination | ✅ | — | — | — | — | — |
| Page-type detection | ✅ | — | — | — | — | — |
| Several fetcher types in one spider | ✅ named sessions | ✅ | — | — | — | — |
| Agent skill | ✅ | ✅ | — | — | — | — |
| License | MIT | BSD-3 | Apache-2.0 | BSD-3 | Apache-2.0 | Apache-2.0 |

**Where OmniScrape is behind today:** no browser fingerprint randomisation beyond what patchright and Camoufox do themselves, and no Cloudflare challenge solving, which this project deliberately does not build. LLM extraction is new and opt-in: no per-page cost figures are published yet. Scrapling ships a more mature anti-bot story; if Turnstile bypass is your main need, use it.

## Documentation

- **Wiki:** [github.com/loganathan-ai-dev/Omni-Scrape/wiki](https://github.com/loganathan-ai-dev/Omni-Scrape/wiki)
- **Guides in the repo:** [docs/README.md](https://github.com/loganathan-ai-dev/Omni-Scrape/blob/main/docs/README.md): [fetching and stealth](https://github.com/loganathan-ai-dev/Omni-Scrape/blob/main/docs/fetching-and-stealth.md), [selectors and extraction](https://github.com/loganathan-ai-dev/Omni-Scrape/blob/main/docs/selectors-and-extraction.md), [crawling and storage](https://github.com/loganathan-ai-dev/Omni-Scrape/blob/main/docs/crawling-and-storage.md), [Markdown, CLI and agents](https://github.com/loganathan-ai-dev/Omni-Scrape/blob/main/docs/markdown-and-agents.md), [LLM extraction](https://github.com/loganathan-ai-dev/Omni-Scrape/blob/main/docs/llm-extraction.md), [releasing](https://github.com/loganathan-ai-dev/Omni-Scrape/blob/main/docs/RELEASING.md) (maintainers)
- **Agents:** the `omniscrape` skill ships in [`.claude/skills`](https://github.com/loganathan-ai-dev/Omni-Scrape/tree/main/.claude/skills/omniscrape) and [`.agents/skills`](https://github.com/loganathan-ai-dev/Omni-Scrape/tree/main/.agents/skills/omniscrape). As a Claude Code plugin: `/plugin marketplace add loganathan-ai-dev/Omni-Scrape` then `/plugin install omniscrape@omni-scraper`.

## Responsible use

> [!WARNING]
> OmniScrape detects anti-bot systems (Cloudflare, DataDome, PerimeterX, Akamai, Kasada, AWS WAF, Imperva, and unnamed CAPTCHA or access-denied walls as `unknown`) and reports them in `defense_detected`, with the reason in `block_reason`; `OmniClient(on_challenge=callback)` notifies you when a fetch ends blocked. It does **not** solve CAPTCHAs or interactive challenges. A blocked page is never retried or re-fetched with a heavier tier; the stealth tier runs only when you choose it with `tier=3` (`allow_stealth` is deprecated and does nothing). Only scrape what you are allowed to scrape.

- `CrawlEngine` and `map_site` obey `robots.txt`, including `Crawl-delay` and `*` / `$` wildcards, by default.
- `DomainThrottle` shares `Retry-After` cool-downs across workers. Respect site terms and prefer official APIs.
- See [SECURITY.md](https://github.com/loganathan-ai-dev/Omni-Scrape/blob/main/SECURITY.md) to report a vulnerability.

## Contributing

```bash
git clone https://github.com/loganathan-ai-dev/Omni-Scrape.git && cd Omni-Scrape
pip install -e ".[dev,browser,mcp,storage,fast]" && playwright install chromium
ruff check . && pytest
```

Read [CONTRIBUTING.md](https://github.com/loganathan-ai-dev/Omni-Scrape/blob/main/CONTRIBUTING.md). Release history is in the [CHANGELOG](https://github.com/loganathan-ai-dev/Omni-Scrape/blob/main/CHANGELOG.md).

## License

[MIT](https://github.com/loganathan-ai-dev/Omni-Scrape/blob/main/LICENSE) © 2026 Loganathan M
