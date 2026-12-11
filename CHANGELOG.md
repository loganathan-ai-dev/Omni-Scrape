# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.2.0] - 2026-12-11

### Added
- **LLM extraction foundation (`omniscrape.llm`)**: the `LLMProvider` protocol (one `complete(system, user, schema, max_tokens)` call that returns a schema-validated `Completion`), `LLMUsage` token accounting and `LLMExtraction` provenance types, and an `LLMError` family (`LLMNotInstalledError`, `LLMRefusalError`, `LLMOutputError`, `LLMBudgetError`). Importing `omniscrape` still loads no LLM SDK. Provider adapters and `extract_llm` follow in later commits.
- **`ClaudeProvider`** (`pip install "omni-scraper[claude]"`, `anthropic>=2.0.0,<3`): default model `claude-opus-5-5` at effort `low`; structured output through `output_config.format`, validated locally so a bad or truncated answer keeps its billed usage; the system prompt is marked for prompt caching (effective only above the model's minimum cacheable length); server-side refusal fallbacks are on by default (`fallbacks=None` turns them off, a list picks the models); usage is summed across fallback attempts and priced from a built-in table (`prices=` overrides it); SDK errors surface as `LLMProviderError`. New `ModelPrice`, `LLMProviderError`, `Completion.error` / `.refused`.
- **`LiteLLMProvider`** (`pip install "omni-scraper[llm]"`, `litellm>=1.112.1,<2,!=1.107.0`, not part of `all`): any LiteLLM model through one adapter; `response_format` with a `supports_response_schema` check (`schema_check=False` to skip), `drop_params` off, LiteLLM's own retries replaced by retryable-only backoff, cached tokens subtracted from input so totals never double-count, cost from `prices=` or else LiteLLM's `response_cost`, content-policy errors returned as refusals. Importing `omniscrape.llm` still loads no SDK.
- **`omniscrape.llm.build_prompt`** (page-to-prompt builder): product, listing and other pages get full Markdown with images and links but without navigation, footers and dialogs; articles get main content. A JSON-LD / microdata / OpenGraph summary is added (never meta tags). An estimated input cap (`max_input_tokens`, default 16,000, no tiktoken) is enforced with block-boundary truncation that is always reported (`PromptInput.truncated`, `omitted_chars`). Page text lives only in the user turn inside delimiter tags that page text cannot close; cookies and headers cannot be sent because only a `ScrapeResult` is accepted. Output is deterministic (`PromptInput.fingerprint()`, `PROMPT_VERSION`).
- **`extract_llm` / `extract_llm_many` / `extract_llm_sync`** (also exported from `omniscrape`): fill any pydantic schema from a URL, HTML, `FetchResult` or `ScrapeResult`. Hybrid mode (default) asks the model only for fields the rule extractors do not already know (a documented, conservative mapping for product, article, recipe, single job and single event pages; heuristic or defaulted values are never reused) and skips the model when rules fill the schema; `mode="llm"` asks for everything. The model gets one retry for invalid output (with the error) or truncated output (with a larger limit, within the provider's ceiling); refusals raise `LLMRefusalError`. Opt-in SQLite result cache (`cache=True` or a path; keyed by prompt, schema, provider and prompt version, using the requested model). `LLMBudget` limits tokens, cost and requests across a batch, reserving each call's input estimate up front, and fails closed for cost limits when a price is unknown. `extract_llm_many` returns one result or exception per source, in order. Cookies and headers are never sent. New `LLMResult`, `LLMCache`, `LLMBudget`; `ClaudeProvider` and `LiteLLMProvider` gain `cache_identity` and `max_output_tokens`.
- **`generate_schema` / `extract_with`** (in `omniscrape.llm`): a model writes CSS/XPath selectors for your pydantic schema once, from a condensed DOM of 2+ sample pages (`build_dom_prompt`: scripts, secrets and generated class names removed, repeated siblings collapsed, bounded and deterministic). Every proposed selector is checked (length, compiles, no `::`, no generated class names, timed) and validated on all sample pages against your schema, with one repair round that feeds back what failed where; optional fields that cannot be validated are dropped. The `GeneratedSchema` result is plain JSON (`save` / `load`), usable directly with `Selector.extract`, and `extract_with` applies it with no model and no network, relocating moved elements by saved fingerprints. `SchemaGenerationError` carries the report and the best attempt. `Selector.extract` gains the field types `text` (whitespace-collapsed) and `url` (resolved against the page URL); `omniscrape.parsers.adaptive` gains `rank_nodes` / `relocate_node`.
- **LLM extraction in the CLI and MCP server**: `omniscrape extract URL --json-schema FILE --llm SPEC` (rules first, model for the rest; `--mode`, `--instructions`, `--max-input-tokens`, `--max-cost`, `--max-total-tokens`, `--cache`, `--dry-run`), `omniscrape schema generate URL URL --json-schema FILE --llm SPEC -o gen.json`, and `omniscrape extract URL --schema gen.json` (a generated schema is auto-detected and applied with no model, with healing; `--no-heal`). stdout is one JSON document or empty; exit codes 2-7 distinguish usage, budget, refusal, bad output, provider and missing-SDK errors. MCP: `extract_llm` and `generate_schema` exist only with `OMNISCRAPE_MCP_LLM=1`, with a server-wide and a per-call token budget. New `make_provider("claude" | "claude:MODEL" | "litellm:MODEL")`, `json_schema_to_model` (restricted JSON Schema to pydantic), `estimate_llm`, `LLMBudget(parent=)`; `extract_llm`, `generate_schema`, `extract_with`, `GeneratedSchema`, `LLMBudget`, `LLMCache`, `LLMResult`, `LLMUsage`, `ClaudeProvider`, `LiteLLMProvider`, `make_provider` and `json_schema_to_model` are exported from `omniscrape`. See docs/llm-extraction.md. The `claude` and `llm` extras are not part of `all`.
- **Claude Haiku 5.5 pricing** (`claude-haiku-5-5`, $0.10 / $0.50 per million tokens): `ModelPrice` gains `max_prompt_tokens`, so a call whose prompt is longer than the price applies to (Haiku 5.5 costs more above 100K tokens) reports its cost as unknown instead of wrong.
- **Opt-in LLM benchmark** (`benchmarks/`, not shipped in the package): the `extract` suite can run `omniscrape-llm` and `omniscrape-llm-hybrid` against a real model. They never run by default and need `OMNISCRAPE_BENCH_LLM=1` plus credentials; results carry token usage and cost per document. No numbers are published until a run is committed under `benchmarks/published/`.

### Security
- The `llm` extra is pinned above the LiteLLM releases compromised on PyPI in 2026 (1.82.7, 1.82.8, 1.107.0) and excludes 1.107.0; the floor is the newest release verified at implementation time. Before importing LiteLLM the adapter sets `LITELLM_LOCAL_MODEL_COST_MAP`, `LITELLM_LOCAL_ANTHROPIC_BETA_HEADERS`, `LITELLM_OFFLINE_MODE` and `LITELLM_MODE=PRODUCTION` (no network fetch and no `.env` loading on import; your own values win), sets `suppress_debug_info`, and routes LiteLLM's import-time output and its log handlers to stderr. `litellm.set_verbose`, `litellm._turn_on_debug()` and `LITELLM_PRINT_STANDARD_LOGGING_PAYLOAD` print to stdout and must not be used with the CLI or MCP stdio.
- Model-written selectors (`generate_schema`) are capped before use (length, compilation, no `::text` / `::attr`, no generated class names, no `preceding` / `following` axes, sibling searches other than `following-sibling::name[1]`, no descendant or sibling search inside a predicate, no `count()` / `id()`, at most two structural pseudo-classes, no `~` / `+`, bounded descendant chains), and `GeneratedSchema.load` re-checks them and rejects any spec key other than `selector`/`xpath`, `type`, `attr`, `all`, `schema` (so a crafted file cannot smuggle in a `regex`). These are static limits, not a proof of low cost: lxml cannot interrupt a running query, so treat generated-schema files from others as untrusted and run `generate_schema` / `extract_with` on hostile input in a worker process with a timeout.
- Page-derived text in the selector-writing prompt (element names, class tokens, attribute values, titles, URLs) is escaped so it cannot close or open a prompt delimiter tag.

### Fixed
- **Lazy-loaded images**: an `<img>` whose `src` is a `data:` placeholder now renders from `data-src` / `data-lazy-src` / `data-original` in whole-page Markdown instead of being dropped.

### Changed
- **New logo**: the README, wiki, Claude Code plugin icon and GitHub social preview use the new OmniScrape logo (`docs/assets/`: `logo-mark.png` emblem, `logo.png` with wordmark, `social-preview.png` 1280x640, `logo-source.png` original).
- **CSS descendant selectors are faster on large pages**: `a b` now translates to `descendant::` instead of `descendant-or-self::*/`, an equivalent form libxml2 evaluates faster (measured: about 5x on a flat 24,000-element page, 0.95 s to 0.20 s for `.row .a`). Selectors that depend on position are left untranslated. Results are unchanged (checked against the original translation on wide and deep pages).
- **`extract_product()` accuracy & performance**: Prioritized explicit `#productTitle` / `[itemprop="name"]` markers over unrelated banner `<h1>` headings, penalized camelCase `pricePerUnit` and `/ count` unit-price strings against pay-box prices (`priceToPay`), and pruned `script`/`style`/`BAD_SECTION` subtrees and oversized containers during DOM scanning.
- **`FastFetcher` & `OmniClient.iter_fetch`**: Added `stateless=True` (cookie isolation across requests via `discard_cookies`) and `navigation_headers=True` options on `FastFetcher`, added streaming `OmniClient.iter_fetch()`, and freed intermediate `FetchResult` buffers incrementally inside `OmniClient.scrape_many()`.
- **`detect_defense()`**: Added detection for short HTTP-200 CAPTCHA/AWS WAF challenge shells without bypassing them.
- **Benchmarks**: a second published run (2026-12-11, `benchmarks/published/2026-12-11-rival-recheck/`) adds the other rival tools (Crawl4AI, Scrapy, Crawlee, selectolax, lxml, parsel, BeautifulSoup, markdownify, html2text); the README and wiki now quote it. The 0.1.0 run stays for comparison.

## [0.1.0] - 2026-11-27

First public release. Published on PyPI as **`omni-scraper`** (`import omniscrape`, command `omniscrape`).

### Added
- **Zero-config extraction for every common page type**: `extract_recipe`, `extract_events`, `extract_jobs`,
  `extract_reviews` (with aggregate rating), `extract_faq` (FAQPage markup or `<details>` accordions),
  `extract_organization` (emails, phones, address, social profiles), `extract_breadcrumbs`, `find_next_page`
  (`rel=next`, "Next" buttons, numbered pagers; "Next post" links are ignored), `extract_tables`, and
  `extract_entities` to run them all. New models: `Recipe`, `Event`, `JobPosting`, `Review`, `FAQItem`,
  `Organization`, `Breadcrumb`, `PageEntities`.
- **Page-type detection**: `detect_content_type` classifies pages as product, article, recipe, event, job,
  listing, faq, organization or other (structured data first, then page signals; 141 of the 143 labelled
  benchmark pages). `ScrapeResult` gains `content_type` and `entities`.
- **Browser profiles for the HTTP tier**: `FastFetcher(impersonate=...)` takes any curl_cffi profile
  (`chrome`, `edge`, `safari`, `firefox`, `chrome_android`, `safari_ios`, or pinned versions) or a list to rotate
  through (`rotate="domain"` keeps one identity per host, `"request"` cycles). Per request:
  `fetch(url, impersonate="safari", http_version="3")`. HTTP/3 via `http_version` (curl_cffi 0.15 or
  newer, now the minimum, is the first release that really negotiates HTTP/3). Each profile sends its own
  User-Agent and client hints, so the TLS fingerprint and the headers always agree.
- **Multi-session spiders**: `Spider.sessions` declares named fetch configurations (tier, browser profile,
  proxy, headers, `wait_for`, ...) and `Request(url, session="browser")` picks one, so one spider can mix HTTP and
  browser pages. Sessions persist across `--resume`.
- **curl import**: `parse_curl` / `fetch_curl` replay a browser's "Copy as cURL" command (bash with `$'...'`
  quoting, or Windows `cmd` style); writes (POST, PUT, ...) are sent exactly once unless `retries=` is given; `omniscrape curl "curl ..."`; `curl()` and `uncurl()` in `omniscrape shell`.
- **CLI**: `get` infers the format from `-o` (`.json`, `.md`, `.html`, `.txt`), new `html` and `text` formats,
  `--impersonate` and `--http-version`; the summary table shows the page type and found entities.
- **MCP**: six new tools (`extract_entities`, `extract_schema`, `extract_listings`, `get_links`, `crawl_site`,
  `screenshot`), eleven in total. Error and anti-bot pages (including challenge pages served with HTTP 200) are
  never returned as page content: page tools raise a tool error, `get_markdown` returns an `Error:` message and
  `crawl_site` marks such pages with an `error` field.
- Three-tier fetching: `curl_cffi` HTTP with a browser TLS fingerprint, Playwright rendering with a shared
  action runner, and an opt-in stealth tier (Camoufox or hardened Chromium).
- Adaptive (self-healing) selectors with SQLite fingerprint storage.
- `Selector` with CSS, XPath, text/regex search, DOM navigation, `find_similar`, and declarative
  `extract(schema)` with price, date, unit and number normalizers. Optional `selectolax` CSS backend.
- Zero-config `Product`, `Article` and listing extraction; JSON-LD, Microdata, RDFa and OpenGraph parsing.
- LLM-ready Markdown: `fit_markdown`, BM25 query filtering, citations, `chunk_markdown`.
- `CrawlEngine` and `Spider`: concurrency, per-domain throttling, AutoThrottle, `robots.txt`, `Retry-After`,
  sitemap seeding, SQLite pause/resume, streaming, item pipelines, `JSONLStorage` and `DuckDBStorage`.
- Resilience: retries with backoff, circuit breaker, dead-letter queue, proxy pool (round-robin, random, sticky).
- CLI: `get`, `crawl`, `map`, `extract`, `shell`, `mcp`. MCP server with five tools.
- Agent skill (`.claude/skills`, `.agents/skills`), a Claude Code plugin (`.claude-plugin/`) that bundles the skill and the MCP server.
- Reproducible benchmark harness under `benchmarks/` with the published run in `benchmarks/published/`.

### Fixed
- `scrape()` no longer reports a `product` on pages that are not product pages (a title-only "product" on
  news articles, or one card's price on category pages) unless the page has exactly one Product markup item,
  and keeps `article` only on article-like pages or where Article markup exists. `scrape_product()` and
  `scrape_article()` still return the extractor's answer for the URL you give them.
- Logging now goes to **stderr**; it previously wrote JSON log lines to stdout, which corrupted
  `omniscrape get -f json` and the MCP stdio transport.
- `robots.txt` matching supports `*` and `$` wildcards, picks the most specific user-agent group and merges
  repeated groups for it (RFC 9309), compares paths after percent-encoding normalisation, and reads
  `Crawl-delay` / `Request-rate` from the same group as the path rules.
- `TableParser.parse_table` no longer returns the `<thead>` header row as a data row.
- `Selector.find_by_text` / `find_by_regex` return the innermost matching elements instead of every ancestor.
- `Selector(backend="selectolax")`: root-level element methods no longer fail before the lxml tree is built.
- Crawler callbacks receive `Selector(..., url=...)` and `Request.meta` is delivered as `response.meta`.
- `fetch_many` cancels the remaining downloads when one fails and exceptions are not collected;
  `iter_scrape` does the same when a download fails or the caller stops iterating early.
- A resumed crawl keeps each request's `tier` override (it is now stored in the SQLite queue).
- MCP `get_markdown` reports HTTP errors and anti-bot challenge pages (including ones served with HTTP 200)
  instead of returning them as page content, and forwards `allow_stealth`.
- `JSONLStorage` is line-buffered and reusable after `close()`; `DuckDBStorage` accepts records whose keys
  differ from the first record's, including keys that differ only in letter case.
- `BaseFetcher` is now listed in `omniscrape.__all__`.
- `ScrapeResult.title` is whitespace-normalised (multi-line `<title>` tags no longer leak newlines and indentation).

### Removed
- Unused code: `AutoThrottle` (superseded by `DomainThrottle`), `CheckpointManager`, `URLFilter`,
  `FetcherSession`, `DensityAnalyzer.extract_main_content`, `Spider.stealth`, and the never-populated
  `Product.original_price`, `discount_percent`, `specifications` and `category_path` fields.
- The unused core dependencies `orjson` and `beautifulsoup4`.

[Unreleased]: https://github.com/loganathan-ai-dev/Omni-Scrape/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/loganathan-ai-dev/Omni-Scrape/releases/tag/v0.2.0
[0.1.0]: https://github.com/loganathan-ai-dev/Omni-Scrape/releases/tag/v0.1.0
