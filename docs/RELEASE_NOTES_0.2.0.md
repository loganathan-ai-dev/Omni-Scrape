## OmniScrape 0.2.0

Adds **optional LLM extraction** (Claude or any LiteLLM provider), a way to have a model write selectors **once** so
later pages need no model, and a set of selector and rendering improvements. Nothing in the base install changes:
the LLM features sit behind two new opt-in extras and `import omniscrape` still loads no model SDK.

Install: `pip install -U omni-scraper` (the import name is still `omniscrape`).

### Highlights
- **`extract_llm`**: fill any pydantic schema (or a JSON Schema file) from a URL, HTML, `FetchResult` or
  `ScrapeResult`. In hybrid mode the zero-config rule extractors run first and the model is only asked for the fields
  they could not find; the model is skipped entirely when the rules fill the schema. One retry for invalid or
  truncated output, token / cost / request budgets (`LLMBudget`), an opt-in SQLite cache, and `extract_llm_many` for
  batches. Cookies and request headers are never sent.
- **`generate_schema` and `extract_with`**: a model writes CSS/XPath selectors for your schema from two or more sample
  pages, every selector is validated on all of them, and the result is plain JSON you can save. Applying it later needs
  no model and no network, and moved elements are relocated by saved fingerprints.
- **Providers**: `ClaudeProvider` (extra `claude`, `anthropic>=2.0.0,<3`, default model `claude-opus-5-5`) and
  `LiteLLMProvider` (extra `llm`, `litellm>=1.112.1,<2,!=1.107.0`), or `make_provider("claude:MODEL")` /
  `make_provider("litellm:MODEL")`. Claude Haiku 5.5 is priced.
- **CLI**: `omniscrape extract URL --json-schema FILE --llm SPEC` (with `--dry-run`, `--max-cost`, `--cache`),
  `omniscrape schema generate URL URL --json-schema FILE --llm SPEC -o generated.json`, and
  `omniscrape extract URL --schema generated.json` (a generated schema is detected and applied with no model).
- **MCP**: `extract_llm` and `generate_schema` tools that exist only when `OMNISCRAPE_MCP_LLM=1`, with a server-wide and
  a per-call token budget.
- **`Selector.extract`** gains the field types `text` (whitespace collapsed) and `url` (resolved against the page URL).
- **Faster CSS descendant selectors** on large pages (about 5x on a flat 24,000-element page).
- **Lazy-loaded images** with a `data:` placeholder in `src` now render from `data-src` in whole-page Markdown.
- **Benchmarks against more rivals**: a second published run (`benchmarks/published/2026-12-11-rival-recheck/`) adds
  Crawl4AI, Scrapy, Crawlee, selectolax, lxml, parsel, BeautifulSoup, markdownify and html2text. OmniScrape does not win
  every row (selectolax parses much faster); see the README for the full tables and caveats. New logo.

### Upgrade notes
- **No breaking changes.** Existing code and CLI commands behave as before; `omniscrape extract --schema FILE` keeps its
  CSS-selector meaning.
- **The new extras are not part of `all`**: install `omni-scraper[claude]` and/or `omni-scraper[llm]` yourself. Provider
  API keys are read from the environment (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, ...); OmniScrape never takes a key on
  the command line.
- **Page content is sent to the provider you choose.** Read `docs/llm-extraction.md` first. Use `--dry-run` or
  `estimate_llm` to see what would be sent and a rough worst-case cost before spending anything.
- **LiteLLM supply chain:** versions 1.82.7, 1.82.8 and 1.107.0 were compromised on PyPI in 2026. The `llm` extra
  excludes them and sets a verified floor; a hash-pinned install is recommended (see the guide).
- CSS `a b` selectors now translate to an equivalent, faster XPath form. Results are unchanged; this was checked against
  the original translation on wide, deep and randomised pages.

### Security
- Selectors written by a model are untrusted: they are length-capped, must compile, and are rejected if they use
  generated class names, `::text` / `::attr`, the `preceding` / `following` axes, searches inside predicates,
  `count()` / `id()`, sibling combinators, or long descendant chains. `GeneratedSchema.load` re-checks files and
  rejects any key other than `selector`/`xpath`, `type`, `attr`, `all` and `schema` (so a file cannot carry a `regex`).
- These are static limits, not a proof of low cost: lxml cannot interrupt a running query. Treat generated-schema
  files from others as untrusted, and run `generate_schema` / `extract_with` on hostile input in a worker process with
  a timeout.
- Page text sent to a model is placed only in the user turn inside delimiter tags that page content cannot close
  (including element, class and attribute names). A hostile page can still make a model return wrong *values*:
  validate data that matters.

### Status and known limits
- LLM extraction is new. It is tested offline with fake and mocked providers; live runs with real API keys, a
  strict-mode check of the `generate_schema` answer format on non-Claude providers, and cost-per-page measurements are
  still to be done, so **no cost or accuracy figures are published for it**.
- Healing covers single-value fields and record groups; list fields and fields inside a record are not healed and
  `extract_with` warns that the schema looks stale.
- `generate_schema` needs server-rendered HTML (fetch JavaScript sites with a browser tier first), at least two sample
  pages, at most 40 fields and one level of nested models.
- Anti-bot behaviour is unchanged: challenges are detected and reported, never solved.

Full list of changes: `CHANGELOG.md`. Guide: `docs/llm-extraction.md`.
