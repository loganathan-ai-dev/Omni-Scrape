# OmniScrape API Cheatsheet

Parameter reference for `src/omniscrape/` (omni-scraper 0.4.0). Install name `omni-scraper`; import `omniscrape`.

## Package Extras

- `browser`: `playwright>=1.48.0` (run `playwright install chromium` after install)
- `stealth`: `patchright>=1.64.4` (run `patchright install chromium`); `stealth-firefox`: `camoufox>=0.4.0` (pins an older Playwright; not in `all`)
- `fast`: `selectolax>=0.3.20` (`Selector(..., backend="selectolax")`)
- `httpx`: `httpx[http2]>=0.27.0` (`tier="httpx"`)
- `storage`: `duckdb>=1.1.0` (`DuckDBStorage`)
- `markdown`: `tiktoken>=0.7.0` (exact token counting in `fit_markdown` / `chunk_markdown`)
- `mcp`: `fastmcp>=2.3.0` (`omniscrape mcp`)
- `shell`: `ipython>=8` (`omniscrape shell` uses IPython when installed)
- `api`: `fastapi>=0.115`, `uvicorn>=0.30` (`omniscrape serve`)
- `claude`: `anthropic>=2.0.0,<3` (`ClaudeProvider`; not in `all`)
- `llm`: `litellm>=1.112.1,<2,!=1.107.0` (`LiteLLMProvider`; not in `all`; prefer a hash-pinned install, see docs/llm-extraction.md)
- `all`: `browser,stealth,httpx,storage,markdown,mcp,fast,shell,api` (no `claude` / `llm`)

## LLM extraction (optional extras; page content is sent to the provider)

- `await extract_llm(source, Schema, *, provider=None, mode="hybrid", client=None, cache=None, budget=None, url=None, instructions=None, max_input_tokens=16000) -> LLMResult[Schema]`; `source` = URL, HTML, `FetchResult` or `ScrapeResult`; `result.data`, `.fields_from_rules`, `.fields_from_llm`, `.usage`, `.cached`, `.warnings`. Also `extract_llm_many(sources, Schema, concurrency=4)` (results or exceptions, in order) and `extract_llm_sync`. `estimate_llm(source, Schema, provider=...)` returns what would be sent plus a rough worst-case cost without calling a model (CLI `--dry-run`).
- `await generate_schema(sources, Schema, *, provider, min_pages=2, max_repairs=1, ...) -> GeneratedSchema`; `extract_with(gen, source, Schema, heal=True)`; `gen.save(path)` / `GeneratedSchema.load(path)`; `gen.selectors` works with `Selector.extract`.
- Providers: `ClaudeProvider(model="claude-opus-5-5", effort="low", fallbacks="default")`, `LiteLLMProvider("openai/gpt-4o-mini")`, `make_provider("claude" | "claude:MODEL" | "litellm:MODEL")`. Keys come from the environment.
- `LLMBudget(max_tokens=, max_cost_usd=, max_requests=)` (cost limits fail closed when a price is unknown), `LLMCache(path)` or `cache=True`, `json_schema_to_model(json_schema)`.
- Errors: `LLMBudgetError`, `LLMRefusalError`, `LLMOutputError`, `SchemaGenerationError`, `LLMProviderError`, `LLMNotInstalledError`.
- CLI: `extract URL --json-schema F --llm SPEC [--dry-run --max-cost N --cache]`, `schema generate URL URL --json-schema F --llm SPEC -o gen.json`, `extract URL --schema gen.json`. MCP tools `extract_llm`, `generate_schema` only with `OMNISCRAPE_MCP_LLM=1`.

## Top-Level Helpers (`omniscrape`)

- `fetch(url, tier=None, headers=None, proxy=None, timeout=30.0, *, allow_stealth=False (deprecated no-op), retries=2, state=None, fetcher_options=None, on_challenge=None, **kwargs) -> FetchResult`
- `scrape(url, tier=None, headers=None, proxy=None, *, allow_stealth=False, retries=2, timeout=30.0, state=None, fetcher_options=None, on_challenge=None, **kwargs) -> ScrapeResult`
- `scrape_sync(url, **kwargs) -> ScrapeResult`
- `scrape(..., auto_render=True)` (keyword, via `OmniClient.scrape`): a tier-1 page that built to almost nothing although it ships scripts is fetched once more with the browser tier (not for iframes, forms, several images, non-HTML bodies or non-GET). `OmniClient.scrape_many(..., auto_render=False)` and `iter_scrape(..., auto_render=False)` are opt-in. MCP `scrape_url` / `get_markdown` and the CLI `get` use it too.
- Blocks: `diagnose_block(status, headers, body) -> BlockInfo(system: DefenseSystem, kind: "challenge"|"captcha"|"block"|"rate_limit"|"none", evidence: str)`; `detect_defense` is `.system`. `FetchResult.defense_detected` (`cloudflare`, `datadome`, `akamai`, `perimeterx`, `kasada`, `aws_waf`, `imperva`, `unknown` for an unnamed CAPTCHA/"access denied" wall, `none`) and `FetchResult.block_reason` / `ScrapeResult.metadata["block_reason"]` say what and why. Challenge headers (`cf-mitigated: challenge`, `x-amzn-waf-action`) count on any status; CDN headers only on a 403 with a non-data body; a vendor tag or SDK on a normal page is not a block; JSON / non-HTML bodies are never `unknown`; a plain 429 is a rate limit (retried, no escalation, no `unknown`); recognised 503 and 429 blocks are not retried; `evidence` is a short matched phrase (at most 40 characters), never raw page text beyond that or cookie values.
- Assessment (detection only, advice only): `assess_response(status, headers, body, *, cookie_names=()) -> DefenseAssessment` and `assess_result(result)` (pure, offline, never raises; first 20 KB of the body; cookie *names* only). `DefenseAssessment(blocked, provider: DefenseProvider, challenge_type: ChallengeType, kind, confidence, http_status, recommended_action: RecommendedAction, alternative_actions, retry_allowed, evidence: list[EvidenceItem(rule_id, source, detail, matched, weight)], legacy: LegacyVerdict(system, kind, evidence; .reason))`. `legacy` is exactly `diagnose_block`; `provider` is the legacy system 1:1, `recaptcha`/`hcaptcha` for an unnamed CAPTCHA wall, `unknown` for an unnamed block or a bare 403/999. `blocked` is true for a legacy block of any kind and a bare 403/999, false for a plain 429, a 503 maintenance page, a 401 and ordinary pages (vendor tags/SDKs/cookies on a normal page never block); it differs from `strategies.is_blocked` on a bare 503 and a plain 429. `challenge_type`: `managed_challenge|js_challenge|turnstile|challenge|captcha|rate_limit|block|none`. `confidence` is a heuristic, not a probability (`round(min(0.99, max(weight) + min(0.03, 0.005*(n_rules-1))), 3)`); rule ids are stable (`DEFENSE_RULESET_VERSION`). The assessment is cached privately on the `FetchResult` against a signature of its inputs. `detect_auth_expiry(result, original_url, has_state) -> AuthExpiryInfo(expired, reason, has_state, login_path) | None` (401 with state, or a same-host redirect to a login page; normalised path only).
- `OmniClient(on_challenge=cb)`: `cb(ChallengeEvent(url, status_code, block: BlockInfo, tier))`, sync or async, called once per `fetch()` that ends blocked (diagnosed as a block, or a bare 403; not a bare 503; after escalation; `fetch_many`, `scrape*` and the crawler too; a sync callback runs on the event loop; fetches made inside it do not notify). Notification only: it cannot retry or change the request, errors in it are logged and swallowed, and nothing is solved or clicked.
- Escalation to tier 2 is decided by `omniscrape.classifier.detector.needs_rendering(html, content_type=None) -> RenderDecision(needs_js, reason)` (`looks_like_spa(html)` is a bool wrapper). Without a browser installed the unrendered page is returned with `FetchResult.warnings` / `ScrapeResult.metadata["warnings"]` (install `omni-scraper[browser]` and run `playwright install chromium`); a forced `tier=2` raises.
- Browser fetches (`DynamicFetcher`, `StealthFetcher`) take `page_action=async def f(page): ...` (return value appended to `FetchResult.action_results`; an exception is raised as `omniscrape.exceptions.PageActionError` and not retried) next to `actions=[...]` and `capture_network=True`.
- `omniscrape.parsers.density.DensityAnalyzer(root=...).detect_record_groups(min_repetition=3) -> list[RecordGroup]` (best first; `RecordGroup.records` are lists of sibling elements, `.parents`, `.score`; not exported at the top level); `detect_repeated_cards()` returns the best group's first elements.
- `ScrapeResult.markdown` = the whole page as Markdown minus navigation chrome; `ScrapeResult.fit_markdown` = what the page is about (main content, a listing's records, or both for an article with a related grid, or the whole page when main-content extraction failed on a long page); `ScrapeResult.metadata["fit_method"]` is `"main" | "listing" | "main+listing" | "page"`.
- `fetch_many(urls, *, concurrency=8, per_domain_concurrency=4, delay=0.0, tier=None, allow_stealth=False, retries=2, timeout=30.0, return_exceptions=False, state=None, fetcher_options=None, on_challenge=None, **kwargs)`
- `scrape_many(urls, *, concurrency=8, per_domain_concurrency=4, delay=0.0, tier=None, allow_stealth=False, retries=2, timeout=30.0, return_exceptions=False, state=None, fetcher_options=None, on_challenge=None, **kwargs)`
- `scrape_product(url, **kwargs) -> Optional[Product]`
- `scrape_article(url, **kwargs) -> Optional[Article]`
- `map_site(url, client=None, limit=5000, search=None, include_subdomains=False, obey_robots=True, use_sitemaps=True) -> list[str]`

## Sessions, persistent profile, tracker blocking

- `await omniscrape.record_session(url, path, *, engine="auto", channel=None, headless=False, wait=None, timeout=60.0) -> Path`: opens a headed browser, waits for a person (`wait=` replaces "press Enter"; default prompts on stderr), saves a Playwright storage state (cookies, localStorage, IndexedDB where Playwright >= 1.51) atomically, readable by its owner only; closing the last window cancels; a symlink or an existing non-state file as target is refused. The file holds EVERY cookie from the window (SSO provider included): never commit, share or keep it in a cloud-synced folder (name it `*.state.json`, which `.gitignore` covers). `cdp_url` hands the cookies to the remote browser; `FetchResult.cookies` at tiers 2/3 holds the session's values (do not log `FetchResult` dumps); `crawl` has no `--state` on purpose; `extract --llm --state` sends the logged-in page content (not cookies) to the provider.
- `OmniClient(state=path_or_dict)`: read once (missing/bad file -> `ConfigError`); tier 1 sends only the state's cookies that match the URL (domain/subdomain, path, `Secure` over https, not expired) with their real scope kept on every redirect hop (host-only, path and `Secure` respected; the httpx tier sends them on the first request only), under the caller's `cookies=`; browser tiers get `storage_state=` unless `fetcher_options` names one. `omniscrape.fetch/scrape/fetch_many/scrape_many(..., state=, fetcher_options=, on_challenge=)` pass all three through.
- `DynamicFetcher(storage_state=path_or_dict, block_trackers=False)`, `StealthFetcher(storage_state=, user_data_dir=, block_trackers=False)`; `await fetcher.save_state(path)` for a shared (`isolate=False`) or persistent context (fresh contexts: `ConfigError`).
- `StealthFetcher(user_data_dir="profile/")`: one persistent profile (patchright/chromium; Camoufox raises `ConfigError`); a shared context, so a per-request `proxy=` raises `ConfigError` (never silently dropped) and carried cookies only seed names the profile lacks (a `cookies=` you pass wins); only a state's cookies load into it, and only the ones the profile does not already hold (the state seeds, never overwrites). One browser per profile folder: a second fetcher on the same `user_data_dir` raises `ConfigError`.
- `block_trackers=True` aborts ~50 analytics/ad hosts (`omniscrape.fetchers.trackers.TRACKER_HOSTS`, `is_tracker_host`); never bot-defence/CAPTCHA hosts; off by default (some sites inject content via Tag Manager; `connect.facebook.net` also serves the Facebook Login SDK and `omtrdc.net` Adobe Target personalisation, so blocking can affect those).
- MCP has no file-path parameters; sessions are for the library and CLI.

## `OmniClient` & Registry

```python
OmniClient(
    *,
    allow_stealth: bool = False,          # deprecated, does nothing (a block is never escalated to tier 3)
    retries: int = 2,
    retry_delay: float = 1.0,
    timeout: float = 30.0,
    headers: Optional[dict[str, str]] = None,
    proxy: Optional[str] = None,
    proxy_pool: Optional[ProxyPoolManager] = None,
    circuit_breaker: Optional[CircuitBreaker] = None,
    dead_letter: Optional[DeadLetterQueue] = None,
    fetcher_options: Optional[dict[Union[int, str], dict[str, Any]]] = None,
    cache_responses: bool = False,
    on_challenge: Optional[Callable[[ChallengeEvent], Any]] = None,
    state: Optional[Union[str, PathLike, dict]] = None,   # a session recorded by a person (see Sessions)
    requests_per_minute: Optional[int] = None,            # per-domain cap on logical fetches per minute (sliding window)
    monitor: Optional[DefenseMonitor] = None,             # records fetch outcomes (off by default)
)
```

Streaming and Tier-1 HTTP isolation options:
- `fetch(...)` options: `retry_non_idempotent=True` (else POST/PATCH are retried only if never processed, or on 429); `keep_body=True` (HTTP tiers keep the raw bytes). Browser tiers: GET only.
- `ProxyPoolManager(proxies=None, strategy="round_robin"|"random"|"sticky"|"latency", max_fail_ratio=0.5, min_samples=3, *, cooldown=10.0, max_cooldown=600.0, max_per_proxy=None, max_bytes=None)`; `.from_file(path, **same)`, `.stats()` (keyed by `host:port[#n]`: `success`, `fail`, `bytes`, `estimated_bytes`), `.bytes_used` (over `max_bytes` every request raises `ProxyDataLimitError`, never a direct connection), `.is_healthy(p)`, `.proxy_id(p)`. `proxy_id(p, pool=None)`; `parse_proxy(text)` -> the canonical URL (`repr` masked). Formats: `host:port[:user:pass]`, `user:pass@host:port`, URLs.
- `async for url, res in client.iter_fetch(urls, concurrency=8, tier=1, ...): ...` — streams `FetchResult` as each request completes so callers can parse and release large HTML buffers without buffering all bodies.
- `FastFetcher(..., stateless=True, navigation_headers=True)` (or `fetcher_options={1: {"stateless": True, "navigation_headers": True}}`) — discards cookies across requests (`discard_cookies=True`) and adds browser document navigation headers that follow the impersonated profile (`Referer`, `Sec-Fetch-Site: cross-site`; `Sec-Fetch-Dest/Mode/User` and `Upgrade-Insecure-Requests` only for chrome/edge/firefox, in the profile's casing; safari gets no `Sec-Fetch-User`/`Upgrade-Insecure-Requests`).
- Browser identity: tier 2 and the stealth `chromium` engine send a user agent derived from the browser they run (`omniscrape.fetchers.base.browser_user_agent(version, platform=None)`: `Chrome/<major>.0.0.0` + host OS token), no longer a fixed Chrome/124 (`DEFAULT_USER_AGENT` stays importable). It is overridden only when the browser's own says `HeadlessChrome` (headed: none; over `cdp_url` the remote browser's own agent, token swapped). `DynamicFetcher(user_agent="...")` is sent as-is. **Tier 2 defaults to the headless shell** (fast, light; its client hints still say `HeadlessChrome`); `DynamicFetcher(new_headless=True)` (`fetcher_options={2: {"new_headless": True}}`) runs Chrome's new headless (Playwright >= 1.49, clean hints) at about +19% render time and +57% memory (latency-bound suite; about +40% and +60% with no server latency); the stealth `chromium` engine always uses it where supported. Headless patchright sends its own UA with `HeadlessChrome` -> `Chrome`; headed patchright is untouched and is the only fully clean mode (any headless UA override leaves `platformVersion` two-part, and tier 2 / `chromium` leave dedicated-worker brands empty).
- Retry guard and pacing (since 0.3.0): `OmniClient` assesses each response itself before retrying (`assess_result`; a custom fetcher with an empty `defense_detected` is covered). A plain 429, a vendor rate-limit page (Cloudflare 1015) and 408/500/502/503/504/520-524 are retried with exponential backoff and the server's `Retry-After` (capped at 60 s; `ServerError(retry_after=)`); a recognised challenge/CAPTCHA/block on any status, a bare 403/999, a 401 and other 4xx are never retried. **A blocked page is never escalated to the stealth tier** (removed; `allow_stealth` on `OmniClient`, `fetch`, `EscalationStrategy` and the MCP tools is a deprecated no-op that logs once; CLI `--stealth` prints a note) - choose `tier=3` explicitly. `OmniClient(requests_per_minute=N)` (int >= 1, else `ConfigError`; `None` = off) allows N logical fetches per minute per domain (sliding window, one permit per `fetch()`; `fetch_many`/`scrape*`/robots/sitemap paced too; per client); `omniscrape.crawler.throttle.DomainRateLimiter(requests_per_minute)` is the building block. `OmniClient(timeout=)` and `fetch(timeout=)` must be positive. `classifier.strategies.detected_block(result)` = assessment blocked and not a rate limit (what the crawler uses).
- Escalation (`fetch()` tier 1 -> 2, JavaScript pages only) carries the previous response's cookies with their server-given scope (path, `Secure`, `HttpOnly`; deleted cookies dropped; caller's `cookies=` win; only when the final URL is on the requested host; never with an explicit `tier=`) and keeps one proxy for every tier and every HTTP retry (only a `NetworkError` takes another pool proxy); the user agent and headers are never carried. `scrape()`'s auto-render re-fetch is part of the same visit (same cookies and proxy unless `proxy=` is passed).

Built-in fetcher names & aliases (`register_fetcher` adds custom engines):
- `"http"` (`tier=1`, aliases: `fast`, `fastfetcher`, `curl`)
- `"browser"` (`tier=2`, aliases: `dynamic`, `dynamicfetcher`, `playwright`)
- `"stealth"` (`tier=3`, aliases: `stealthfetcher`, `camoufox`); `StealthFetcher(engine="auto"|"patchright"|"camoufox"|"chromium", channel=None)` via `fetcher_options={3: {"engine": ...}}`
- `"httpx"` (alias: `h2`)

## Monitoring and recovery advice (off by default)
- `OmniClient(monitor=DefenseMonitor(SQLiteDefenseStore("defense.db") | MemoryDefenseStore()))`, `crawl --db FILE`, or `OMNISCRAPE_DEFENSE_DB=FILE` / `OMNISCRAPE_DEFENSE_MONITOR=1` (`0` keeps it off). One sanitised event per fetched page; no page text, URL path, cookie, header or proxy credential is stored.
- Read: `monitor.status()`, `.domains(blocked_only=, provider=)`, `.events(domain=, outcome=, since=)`, `.proxies()`, `.crawl_progress()`, `.diagnostics(domain)`. Close it (`with DefenseMonitor(...) as monitor`).
- `RecoveryAdvisor(RecoveryCatalog.from_env()).recommend(assessment_or_outcome, "shop.example", has_state=False)` -> `.primary`, `.alternatives`, `.details`: the legitimate next step (recorded session, official API, site owner, licensed provider, back off). Advice only. `OMNISCRAPE_RECOVERY_CATALOG` names a JSON file with your own links.
- `omniscrape serve --db defense.db`: read-only monitoring API on 127.0.0.1:8765 (`pip install "omni-scraper[api]"`; `GET /api/defense/status|domains|events|diagnostics`). `OMNISCRAPE_API_TOKEN`: its bearer token, required for any host but loopback.
- Other settings: `OMNISCRAPE_DEFENSE_STORE`, `_RETENTION_DAYS` (7), `_MAX_EVENTS` (10000 memory, 50000 SQLite).

## Browser `actions` (`tier=2` or `tier=3`)

Pass `wait_for=".css"`, `screenshot=True`, `pdf=True`, `capture_network=True`, and `actions=[...]`:
- `{"type": "click", "selector": "..."}`
- `{"type": "type" | "write" | "fill", "selector": "...", "text": "..."}`
- `{"type": "press", "key": "Enter"}`
- `{"type": "scroll", "direction": "down" | "up", "amount": 800}` or `{"type": "scroll", "to": "top" | "bottom"}`; `{"type": "infinite_scroll", "max_scrolls": 5}`
- `{"type": "wait", "milliseconds": 500}` or `{"type": "wait", "selector": ".x"}`
- `{"type": "evaluate", "script": "() => ..."}` (appends return value to `res.action_results`)
- `{"type": "screenshot"}`
- `{"type": "scrape"}`
- Add `"optional": True` to any step so failures log to `res.actions_log` without aborting.

## `Selector.extract(schema)` Field Specs

Each schema value can be:
- A CSS string: `"h1::text"` (uses `.get()`)
- A dict:
  - `"selector"`: CSS selector string (required)
  - `"all"`: `bool` (default `False`; returns list via `.getall()`)
  - `"type"`: `"price"` (via `parse_price`), `"date"` (via `parse_date`), `"unit"` (via `parse_unit`), `"int"`, `"float"`, `"bool"`, `"str"`, `"text"` (whitespace collapsed), `"url"` (relative href/src made absolute)
  - `"default"`: fallback value when nothing matches

## Content & Structured Extraction

- `extract_product(html, url, structured=None, dom_fallback=True) -> Optional[Product]` (`dom_fallback=False`: structured data, meta tags and embedded JSON only)
- `extract_listings(html_or_root, url="", *, min_repetition=3, all_groups=False, groups=None) -> list[dict[str, Any]]` (one `[{title, url, price, currency, image, text?}]` list; with `all_groups=True` a list of such lists, best first). Navigation, footers, sponsored cards and a JSON-LD list that is only a subset are not items.
- `extract_metadata(html, url="") -> dict[str, Any]`
- `extract_main(html, url="") -> MainContent`
- `html_to_markdown(html, max_tokens=None, url="", main_content=True, links=True) -> str` (top-level export; main content by default; `main_content=False` keeps navigation too). The whole-page converter with `images`/`citations` is `omniscrape.content.markdown.html_to_markdown(html, url="", links=True, images=True, citations=False, max_tokens=None, inplace=False)` (`inplace=True` converts the given tree and strips it).
- `page_markdown(html_or_root, url="", *, links=True, images=True) -> str` (whole page minus nav, page-level footers, dialogs and banner headers; asides, tab panels and in-article footers kept; never modifies a passed tree)
- `fit_markdown(html, url="", query=None, links=False, images=False, citations=False, title=True, max_tokens=None, main=None) -> str`
- `chunk_markdown(md, max_tokens=512, overlap_blocks=0) -> list[Chunk]` (`Chunk.text`, `.headings`, `.tokens`)

## `CrawlEngine` & Storage

```python
CrawlEngine(
    spider,
    storage=None,                 # JSONLStorage("out.jsonl"), CSVStorage("out.csv"), XMLStorage("out.xml") or DuckDBStorage("out.duckdb")
    use_checkpoint=False,         # saves queue to ~/.omniscrape/queues/<spider.name>.db
    *,
    client=None,
    obey_robots=True,
    max_pages=None,
    max_depth=None,
    allowed_domains=None,
    concurrency=None,
    per_domain_concurrency=None,
    download_delay=0.0,
    autothrottle=False,
    queue_path=None,
    resume=True,
    tier=None,  # HTTP, browser for client-rendered pages; 1 = HTTP only
    max_browser_pages=None,
    retry_failed=False,
    user_agent="omniscrape",
    pipelines=None,               # list[Callable[[item], item | None]]
    retries=2,
    start_from_sitemap=False,
    block_pause_s=30.0,           # pause a domain this long after a recognised block (0 disables, max 60; else ConfigError)
    on_blocked=None,              # fn(request, result) for a block served with a 2xx status; sync/async/async-gen like a callback
    requests_per_minute=None,     # forwarded to the client the engine creates (not to an injected client)
    focus=None,                   # keywords or fn(url, link_text) -> float: most relevant links first
    stop_after_matches=None,      # with focus: stop after this many matching pages
    page_checks=True,             # report repeated content and 200 "not found" pages (warnings + counters)
    cache=None,                   # CrawlCache("crawl.cache"): the next crawl downloads only changed pages
)
```

A block (`detected_block`) is counted in `CrawlStats.blocked`, pauses its domain, and when served with a 2xx status is neither parsed, counted as a page nor followed (`on_blocked` is told instead).

Use `await engine.run() -> CrawlStats` or `async for item in engine.stream(max_buffered=100): ...`.

- `CrawlCache(path, mode="revalidate"|"replay", max_age=None, max_pages=100_000, max_bytes=500 MB)` as `CrawlEngine(cache=...)`: `revalidate` downloads only changed pages (`response.unchanged`); `replay` answers from the file while you write a spider (`response.from_cache`; offline needs `obey_robots=False`). Never used for requests with cookies, `Authorization` or a saved login, nor after a form was sent; do not use one when a link logs you in. CLI: `crawl --cache FILE [--cache-mode replay]`.
- Ready-made spiders: `RuleSpider` with `rules = [Rule(allow=, deny=, callback=, follow=)]`; `SitemapSpider(url, allow=, since=)` (override `parse_page`); `FeedSpider(url, follow_entries=)` (override `parse_entry`); `MarkdownSpider(url, output_dir=)`. CLI: `crawl --markdown-dir DIR`, `-o items.csv|.xml`.
- `KeywordScorer([...], link_text=True)` for `focus=`; `LinkExtractor.extract` returns `Link` (a `str` that keeps the link's text; pass it to `Request(link)`).

## MCP Server Tools (`omniscrape mcp`)

- `scrape_url(url: str, allow_stealth: bool = False) -> str` (JSON without raw `html`, `structured_data` or the whole-page `markdown`; `fit_markdown` is included)
- `scrape_product(url: str) -> str`
- `scrape_article(url: str) -> str`
- `extract_entities(url, allow_stealth=False)` -> `{url, content_type, entities}`
- `extract_schema(url, schema: dict, allow_stealth=False)` -> JSON of `Selector.extract(schema)`
- `extract_listings(url, allow_stealth=False)` -> items `[{title, url, price, currency, image, text?}]`
- `get_links(url, same_domain=True, pattern=None, limit=200, allow_stealth=False)`
- `crawl_site(url, max_pages=20, pattern=None)` (same domain, robots.txt obeyed, at most 50 pages)
- `screenshot(url, full_page=False, wait_for=None)` -> PNG image (needs the `browser` extra)
- `allow_stealth` is a deprecated no-op in every tool; an error message ends with `Recommended: <action> (alternatives: ...)` from the assessment, never a stealth hint.
- Error and anti-bot pages (including challenge pages served with HTTP 200) never reach the agent as content: `scrape_url`, `scrape_product`, `scrape_article`, `extract_*`, `get_links` and `screenshot` return a tool error, `get_markdown` returns a message starting with `Error:`, and `crawl_site` lists such pages with an `error` field instead of their content.
- `get_markdown(url: str, query: Optional[str] = None, max_tokens: Optional[int] = None, allow_stealth: bool = False) -> str` (returns an `Error: ... HTTP <status>` message for non-2xx responses)
- `map_site(url: str, search: Optional[str] = None, limit: int = 200) -> str`

## Crawler details

- Callbacks are `parse(response, selector)`; `selector` is built with the page URL, so `urljoin` and adaptive keys work.
- `Request(url, callback=None, method=None, meta={...}, priority=0, depth=None, dont_filter=False, tier=None, session=None, data=None, json=None)`; a body makes it a POST. Resuming a finished crawl fetches only new start URLs; `resume=False` starts again. In it, `meta` is persisted and delivered as `response.meta`.
- `FetchResult.meta` is only filled by the crawler.
- `robots.txt` rules honour `*` and `$` wildcards and `Crawl-delay`.

## CLI (`omniscrape`)

- `get URL [-f summary|json|markdown|fit|html|text] [--impersonate PROFILE] [--http-version 1.1|2|3] [--css SEL (incl. ::text / ::attr(x))] [-o FILE] [-t TIER] [--stealth (deprecated, no effect)] [--proxy URL] [-H "K: v"] [--timeout S] [--wait-for SEL]`
- `get|extract|crawl --proxies FILE [--proxy-strategy NAME]` (or `OMNISCRAPE_PROXIES_FILE`); `proxies check FILE [--url] [-c N] [--timeout S] [--limit N] [-o good.txt]`.
- `crawl URL [--max-pages N] [--depth N] [-c N] [--delay S] [-o FILE.jsonl|.csv|.xml|.duckdb] [--markdown-dir DIR] [--cache FILE] [--cache-mode revalidate|replay] [--focus KEYWORDS] [--stop-after-matches N] [--allow RE] [--deny RE] [--resume] [--retry-failed] [--append] [--no-robots] [--sitemap] [-t TIER] [--max-browser-pages N] [--proxies FILE] [--proxy-data-limit SIZE] [--requests-per-minute N] [--block-pause S] [--db FILE]`
- `map URL [-q TERMS] [--limit N] [-f text|json]`
- `extract URL --schema schema.json [-o FILE] [-t TIER] ...` (schema = `Selector.extract` dict as JSON)
- `curl "curl ..." [-f ...] [-o FILE] [-t TIER] [--impersonate PROFILE]`: replay a *Copy as cURL* command
- `shell [URL] [--plain]`: REPL with `omniscrape`, `Selector`, `fetch_sync`, `scrape_sync`, `curl(cmd)`, `uncurl(cmd)`, `entities(html, url)` (and `response`, `page` when URL given)
- `get -o page.md|.json|.html|.txt` picks the format from the extension when `-f` is not given.
- `session URL --save FILE [--engine auto|patchright|chromium] [--channel chrome]`: a headed browser opens, a person logs in / sets a location, Enter saves the session (owner-only file with login cookies: never commit it); needs a display; no challenge solving
- Shared fetch options of `get`/`extract`/`schema generate` also take `--engine auto|patchright|camoufox|chromium` (tier 3), `--headed`, `--state FILE`
- `mcp [--transport stdio|http] [--host H] [-p PORT]`

`crawl` replaces an existing output file unless `--resume` or `--append` is given; output must be `.jsonl`, `.ndjson`, `.csv`, `.xml` or `.duckdb`.

Data goes to stdout; logs and tables go to stderr, so `omniscrape get URL -f json | jq .` is safe.

## Page entities and page type (`omniscrape.extract.entities`)

- `extract_entities(html_or_root, url="", structured=None) -> PageEntities`
  (`recipe`, `events`, `jobs`, `reviews`, `rating`, `rating_count`, `faq`, `organization`, `breadcrumbs`, `next_page`, `tables`)
- `detect_content_type(html_or_root, url="", structured=None, *, entities=None, product=..., article=..., cards=None) -> str` (`cards`: listing cards with a link and a price or image, when already counted)
  one of `product, article, recipe, event, job, listing, faq, organization, other`
- `extract_recipe`, `extract_events`, `extract_jobs`, `extract_faq`, `extract_organization`, `extract_breadcrumbs`
  take `(html_or_root, url="", structured=None)`; `extract_reviews(...)` returns `(reviews, rating, rating_count)`
- `find_next_page(html_or_root, url="") -> Optional[str]`; `extract_tables(html_or_root, max_tables=10, max_rows=200)`
- `ScrapeResult.content_type` and `ScrapeResult.entities` carry the same data.

## Browser profiles (`FastFetcher`, tier 1)

`FastFetcher(impersonate="chrome" | [profiles], rotate="domain" | "request", http_version=None | "1.1" | "2" | "3", verify=True)`;
per request `fetch(url, impersonate=..., http_version=...)`. Configure on a client with
`OmniClient(fetcher_options={1: {"impersonate": [...], "rotate": "request"}})`.

## Multi-session spiders

`Spider.sessions: dict[str, dict]` (keys: `tier`, `headers`, `proxy`, `timeout`, plus fetcher options such as
`impersonate`, `http_version`, `wait_for`, `actions`), `Spider.default_session`, `Request(url, session="name")`.
An unknown `default_session` raises `ConfigError` before any request; sessions persist with `--resume` / `queue_path`.

## curl import (`omniscrape.curl`)

- `parse_curl(command) -> {url, method, headers, cookies, data, proxy, timeout, http_version, insecure}`
- `await fetch_curl(command, **overrides) -> FetchResult` (tier 1 by default; `overrides` such as `impersonate="safari"`, `retries=`; browser tiers replay GET only; non-GET/HEAD/OPTIONS requests are not retried unless you pass `retries=`)
- Supports `-X -H -b -d/--data* --data-urlencode --json -A -e -u -x -G -I -m -k --http1.1/2/3 --url`; rejects `-d @file` and `-F`.
