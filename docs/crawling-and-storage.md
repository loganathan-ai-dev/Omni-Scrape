# Crawling, Sitemaps & Storage

OmniScrape's async crawler pairs [`Spider`](../src/omniscrape/crawler/spider.py) and [`CrawlEngine`](../src/omniscrape/crawler/engine.py) with `OmniClient` so every crawl inherits retries, proxy rotation and TLS fingerprinting. By default (`tier=None`) a page is fetched over plain HTTP and, when it turns out to be a client-rendered shell, again in a browser; a URL pattern that is all shells goes to the browser directly. A render follows directly after the HTTP fetch, even inside a `Crawl-delay`. `max_browser_pages=N` caps the rendered pages, `tier=1` (`--tier 1`) keeps the crawl HTTP only, and without an installed browser the unrendered page is parsed. `tier=2` or `Request(tier=...)` fixes the tier.

---

> `omniscrape crawl` writes one item per page with a `markdown` key that holds the page's `fit_markdown` (the main content, or a listing's items), not the whole-page `ScrapeResult.markdown`.

## Basic Spider Example

```python
import asyncio
from omniscrape import CrawlEngine, JSONLStorage, LinkExtractor, Request, Spider

links = LinkExtractor(same_domain=True)

class BooksSpider(Spider):
    name = "books"
    start_urls = ["https://books.toscrape.com/"]
    allowed_domains = ["books.toscrape.com"]
    concurrency = 8
    max_depth = 3

    async def parse(self, response, selector):
        if selector.css("div.product_main"):
            yield selector.extract({
                "title": "h1::text",
                "price": {"selector": "p.price_color::text", "type": "price"},
            })
        for url in links.extract(selector, response.url):
            yield Request(url)

stats = asyncio.run(
    CrawlEngine(
        BooksSpider(),
        storage=JSONLStorage("books.jsonl"),
        max_pages=200,
        queue_path="books-queue.db",
    ).run()
)
print(stats.to_dict())
```

---

## Key `CrawlEngine` Options

- **Politeness**: `obey_robots=True` (honors `robots.txt` rules and `Crawl-delay`), `per_domain_concurrency`, `download_delay`, `autothrottle=True`, plus automatic domain-wide `429 / 503 Retry-After` pauses via `DomainThrottle`.
- **Request limit**: `requests_per_minute=N` (an integer >= 1) caps requests per minute per domain (a sliding 60-second window, applied by the `OmniClient` the engine creates, robots.txt and sitemap fetches included; an injected `client=` is configured by its owner). `Crawl-delay`, AutoThrottle and pauses are unchanged and the waits do not add up: the longest applies. CLI: `omniscrape crawl --requests-per-minute N`.
- **Blocked pages are not crawled through**: a page that is a recognised challenge, CAPTCHA or access-denied page (any status including 200; a bare 403 / 999; not a plain 429 / 503 or a vendor rate-limit page: `classifier.strategies.detected_block`) increments `CrawlStats.blocked` and pauses its domain for `block_pause_s` seconds (default `30.0`, `0` disables, at most `60`, else `ConfigError`; the longer of this and a `Retry-After` wins; CLI `--block-pause`). A block served with a 2xx status is not counted as a page and your spider's callback is **not called**: no items, no links followed. Pass `on_blocked=fn(request, result)` (sync, async or async generator; its items and requests are handled like a callback's) to record it. A blocked non-2xx page counts as failed (and as blocked), and `on_blocked` is not called for it (only a block served with a 2xx status reaches it). In the queue a blocked page is therefore marked **done** (2xx) or **failed** (non-2xx); there is no separate `blocked` state, and `resume` does not retry blocked URLs. If you want to try them again later (with a session you recorded, or after the site's owner allowed you), re-queue them yourself. Nothing is retried or escalated to a heavier tier to get past a block. AutoThrottle adapts to the fetch's own latency, not to time spent waiting for a `requests_per_minute` permit.
- **Scope & budget**: `max_pages`, `max_depth`, `allowed_domains`.
- **Sitemap seeding**: Pass `start_from_sitemap=True` to seed the queue from the target site's sitemaps automatically, or call [`map_site`](../src/omniscrape/crawler/sitemap.py) standalone:
  ```python
  urls = await omniscrape.map_site("https://example.com", search="pricing", limit=200)
  ```
- **Pause & resume**: Pass `queue_path="crawl.db"` (or `use_checkpoint=True`) to persist the priority request queue and dedup state in SQLite (`resume=True` by default). One engine per queue file. Resuming a finished crawl only fetches start URLs it has never seen; with none it does nothing (`stats.already_finished`). `resume=False` starts again, `retry_failed=True` fetches the failed pages again. `max_pages` applies per run.
- **Storage failures**: five pages in a row with an item that cannot be stored stop the crawl. A plain resume leaves those pages out; `retry_failed=True` retries them.
- **Many sites**: a delayed, paused or rate-limited site never makes the workers wait while another site has work.
- **Redirects**: the final URL has to be inside `allowed_domains` and allowed by `robots.txt`, and each page is parsed once however it was reached. An allowed `www.example.com` also covers `example.com`.
- **POST**: `Request(url, data={"q": "x"})` or `Request(url, json={...})`; the body is part of the request's identity.
- **Item pipelines**: Pass `pipelines=[fn1, fn2]` to transform or drop (`return None`) yielded items before storage.
- **Streaming**: Use `async for item in engine.stream(): ...` instead of `.run()`.

---

## `LinkExtractor` Filtering

`LinkExtractor` outputs canonicalized, deduplicated absolute URLs while preserving directory trailing slashes to avoid unnecessary redirects:

```python
links = LinkExtractor(
    allow=[r"/products/"],
    deny=[r"/cart", r"/login"],
    restrict_css=["main", "nav.pagination"],
    same_domain=True,
    pages_only=True,
)
```

---

## Storage Backends

- **[`JSONLStorage`](../src/omniscrape/storage/jsonl_backend.py)**: Zero-dependency line-delimited JSON writer (`JSONLStorage("out.jsonl")`).
- **[`DuckDBStorage`](../src/omniscrape/storage/duckdb_backend.py)**: Analytical columnar storage (`pip install "omni-scraper[storage]"`), auto-creating tables from dict/Pydantic keys (`DuckDBStorage("out.duckdb", table_name="items")`).

## Multi-Session Spiders

One spider can mix fetch configurations: fast HTTP for listing pages, a real browser for JavaScript pages, another
browser identity or proxy for a particular section. Declare named sessions and pick one per request:

```python
from omniscrape import Request, Spider, find_next_page, build_scrape_result

class Shop(Spider):
    name = "shop"
    start_urls = ["https://shop.example/catalog"]
    sessions = {
        "http": {"tier": 1, "impersonate": "chrome"},
        "browser": {"tier": 2, "wait_for": ".price"},
        "mobile": {"tier": 1, "impersonate": "safari_ios", "proxy": "http://p:8080"},
    }
    default_session = "http"

    async def parse(self, response, selector):
        for href in selector.css("a.product::attr(href)").getall():
            yield Request(href, session="browser", callback=self.parse_product)
        if (nxt := find_next_page(response.html, response.url)):
            yield Request(nxt)

    async def parse_product(self, response, selector):
        yield build_scrape_result(response).product
```

A session is a dict of `OmniClient.fetch` options: `tier`, `headers`, `proxy`, `timeout` (`allow_stealth` is deprecated and
ignored), and any fetcher option (`impersonate`, `http_version`, `wait_for`, `actions`, ...). `Request(tier=...)` and request headers
still override the session. A misspelt `default_session` raises `ConfigError` before any request is sent, and the
session of every pending request is saved in the queue, so `--resume` keeps it.
