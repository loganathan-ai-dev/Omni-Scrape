# OmniScrape Documentation

Welcome to the OmniScrape user and developer documentation.

OmniScrape is structured around five composable layers under `src/omniscrape/` with PEP 562 lazy imports so cold `import omniscrape` stays around ~5 ms:

```text
  URL / HTML
      │
      ▼
  [1. Fetch & Escalate]   OmniClient · FastFetcher (tier 1) · DynamicFetcher (tier 2) · StealthFetcher (tier 3)
      │
      ▼
  [2. Detect & Escalate]  SPA-shell and WAF/soft-block detection (inline in the fetchers) · EscalationStrategy
      │
      ▼
  [3. Parse & Extract]    Selector (CSS/XPath/selectolax) · AdaptiveEngine · Product/Article/Listings · Normalizers
      │
      ▼
  [4. LLM Content]        extract_main · fit_markdown · BM25 filter · chunk_markdown · citations
      │
      ▼
  [5. Crawl & Expose]     CrawlEngine · Spider · LinkExtractor · map_site · JSONL/CSV/XML/DuckDB · CLI & FastMCP
```

## Guides

1. **[Fetching, Retries & Stealth](fetching-and-stealth.md)** — Tier 1/2/3 engines, auto-escalation, `OmniClient`, `fetch_many` / `scrape_many`, conditional `ETag`/`304` caching, proxy rotation, circuit breakers, DLQ, browser actions, block diagnosis, reusable sessions you record by hand (`omniscrape session`, `OmniClient(state=...)`), a persistent stealth profile, tracker blocking, and custom fetchers.
2. **[Selectors, Schemas & Extraction](selectors-and-extraction.md)** — CSS/XPath pseudo-elements, opt-in `selectolax` backend, self-healing `adaptive=True` selectors, declarative `Selector.extract(schema)`, zero-config `extract_product`, `extract_listings`, `extract_metadata`, and normalizers.
3. **[Crawling, Sitemaps & Storage](crawling-and-storage.md)** — Building `Spider` classes, `CrawlEngine`, `LinkExtractor`, `map_site`, `robots.txt` & `Crawl-delay`, domain-wide `429 Retry-After` pauses, SQLite checkpoint/resume, focused crawling, `CrawlCache` re-crawls, ready-made spiders, and JSONL, CSV, XML or DuckDB storage.
4. **[LLM Markdown, CLI & AI Agent Skills](markdown-and-agents.md)** — Main-content `fit_markdown`, BM25 query filtering, `chunk_markdown`, the CLI (`get`, `crawl`, `map`, `extract`, `curl`, `schema`, `session`, `proxies`, `shell`, `serve`, `mcp`), FastMCP server (`stdio` / HTTP), and repository skills for Antigravity (`.agents/skills/omniscrape/`) and Claude Code (`.claude/skills/omniscrape/`).
5. **[LLM extraction](llm-extraction.md)** — `extract_llm` (rules first, the model only for missing fields), `generate_schema` / `extract_with` (a model writes selectors once), providers and extras (including the pinned LiteLLM install), budgets, cache, dry runs, CLI and MCP usage, privacy and selector-safety notes.
6. **[Monitoring API](monitoring-api.md)** — `omniscrape serve`: a read-only HTTP view of what monitoring recorded (sites that block or rate limit you, recognised defenses, the advised next step), access rules and endpoints.

## Maintainers

- **[Releasing](RELEASING.md)** — the `dev` → `main` → tag flow, pre-flight commands, required CI checks, release and rollback gates.
- **[GitHub and PyPI setup](GITHUB_SETUP.md)** — repository settings, trusted publishing, branch and tag protection.

## Quick Install Reference

```bash
pip install omni-scraper          # PyPI name; you still `import omniscrape` and run `omniscrape`
```

| Extra | Purpose |
|---|---|
| `[browser]` | Playwright Chromium rendering (`DynamicFetcher`) — run `playwright install chromium` |
| `[stealth]` | patchright (undetected Chromium) engine for `StealthFetcher`; run `patchright install chromium` |
| `[stealth-firefox]` | Camoufox/Camoucat engine (`engine="camoufox"`); pins an older Playwright, not in `all` |
| `[fast]` | `selectolax` Lexbor CSS backend (`Selector(..., backend="selectolax")`) |
| `[httpx]` | Optional `httpx` HTTP/2 fetcher (`tier="httpx"`) |
| `[storage]` | `DuckDBStorage` analytical storage |
| `[markdown]` | Exact token counting via `tiktoken` |
| `[mcp]` | FastMCP server (`omniscrape mcp`) |
| `[shell]` | IPython for `omniscrape shell` |
| `[api]` | Read-only monitoring API (`omniscrape serve`) |
| `[claude]` | Native Claude adapter for LLM extraction (`anthropic`; not in `[all]`) |
| `[llm]` | LiteLLM adapter for other providers, version-pinned (not in `[all]`) |
| `[all]` | Every runtime extra above except `[stealth-firefox]`, `[claude]` and `[llm]` |
| `[dev]` | Tests and tooling (`pytest`, `ruff`, `mypy`, `build`, `twine`) |
