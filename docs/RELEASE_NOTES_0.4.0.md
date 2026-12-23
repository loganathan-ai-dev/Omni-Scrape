## OmniScrape 0.4.0

Crawls that go straight to the pages you want, download only what changed and stop at a data limit; CSV and XML output;
and optional monitoring that shows which sites block you and what to do about it.

Install: `pip install -U omni-scraper` (the import name is still `omniscrape`).

### Highlights
- **Focused crawling.** `omniscrape crawl URL --focus "running shoes" --stop-after-matches 20`, or
  `CrawlEngine(focus=["running shoes"])`: the links whose address or text hold your words are visited first. Your own
  scoring function works too.
- **Crawl again, download only what changed.** `CrawlCache` / `crawl --cache FILE` asks the site whether a page changed
  (`ETag`, `Last-Modified`). `--cache-mode replay` repeats a crawl from disk while you write a spider. Pages requested
  with cookies, an `Authorization` header or a saved login are never stored.
- **Ready-made spiders:** `RuleSpider`, `SitemapSpider`, `FeedSpider` and `MarkdownSpider` (a whole site as Markdown files).
- **CSV and XML output:** `-o items.csv`, `-o items.xml`, `CSVStorage`, `XMLStorage`. `--markdown-dir DIR` also writes every
  page as a Markdown file.
- **Data limit for proxies paid per GB:** `--proxy-data-limit 500MB` or `ProxyPoolManager(max_bytes=...)`. The crawl stops
  cleanly and can be resumed; nothing is ever sent without the proxy instead.
- **Monitoring (off by default).** `crawl --db defense.db` or `OmniClient(monitor=...)` records one short entry per page:
  success, block, rate limit, the defense that was recognised, the host name and the advised next step. No page text, URL
  paths, cookies or passwords. `omniscrape serve --db defense.db` answers it as a read-only HTTP API
  (`pip install "omni-scraper[api]"`).
- **Faster saved crawls:** 2 to 4 times the pages per second with a queue file, measured without the network.

### Benchmarks
Against Scrapling 0.5.4 and Crawl4AI 0.9.6, same machine, five runs each: **38 wins, 28 ties, 1 loss** (0.3.0 had 4 losses).
- Focused crawling now needs 25 pages to find 20 on one topic, the same as both rivals; 0.3.0 needed 356.
- The loss: plain crawling at steady speed, 329 pages/s against Scrapling's 342.
- Unchanged: 100% of 1,377 broken selectors recovered, main-content Markdown F1 0.9903, 0 false block reports.

Tables, method and raw numbers: README and `benchmarks/published/2026-12-23-release-0.4.0/`.

### What changes for you
Nothing has to be changed in ordinary code. Worth knowing:
- `CrawlEngine.stream()` holds at most 100 items: if you read slowly, the crawl waits. If you leave the loop early and want
  to resume later, also pass a `storage=`; items that were still waiting are not repeated.
- A crawl warns about pages that repeat an earlier one or say "not found" with status 200 (`response.warnings`,
  `stats.repeated_pages`, `stats.soft_404_pages`). They are still parsed. `page_checks=False` turns it off.
- The queue file survives a killed process as before. After a power cut the last pages may be fetched, and their items
  stored, a second time.
- `LinkExtractor.extract` returns strings that also carry the link's text (`link.text`).
- Log lines no longer show a login that is part of an address.

### Known limits
- Your proxy provider's meter reads higher than ours: TLS overhead and cancelled requests are not counted. Set the limit
  below what you can afford.
- The crawl cache stops being used once a crawl sends a form. A login that happens by opening a link cannot be recognised:
  use no cache for such a crawl.
- "Not found" pages are recognised in English and a few other languages.
- `omniscrape serve` speaks plain HTTP. It answers only this computer unless you set a token; across a network, put a TLS
  proxy in front of it.
- Monitoring and recovery advice only report. OmniScrape does not solve CAPTCHAs, get around blocks or change the proxy
  because of one.

Full list of changes: `CHANGELOG.md`. Guides: `docs/crawling-and-storage.md`, `docs/fetching-and-stealth.md`,
`docs/monitoring-api.md`.
