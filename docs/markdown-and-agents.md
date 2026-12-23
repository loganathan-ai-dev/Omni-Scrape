# LLM Markdown, CLI & AI Agent Skills

OmniScrape includes a noise-free Markdown pipeline, a terminal CLI, a built-in FastMCP server, and ready-to-use agent skills.

---

## LLM-Ready Markdown & Chunking

```python
from omniscrape import chunk_markdown, extract_main, fit_markdown, html_to_markdown

# Main content only (boilerplate, navs, sidebars, cookie banners stripped)
md = fit_markdown(
    html,
    url="https://example.com/docs",
    query="rate limits pricing",  # optional BM25 relevance filter
    links=True,                   # keep hyperlinks (off by default); required for citations
    citations=True,               # appends numbered [1]: URL references
    max_tokens=2000,              # uses tiktoken when [markdown] extra is installed
)

# Split into heading-aware retrieval chunks
chunks = chunk_markdown(md, max_tokens=512, overlap_blocks=0)
for c in chunks:
    print(c.headings, c.tokens, c.text[:100])
```

- **`ScrapeResult.markdown` vs `ScrapeResult.fit_markdown`.** `markdown` is the whole page as Markdown without navigation chrome (navigation, footers, dialogs and site banners are removed; asides and tab panels are kept): everything a reader sees, including every card of a listing. `fit_markdown` is what the page is about: the main content, except that on a listing page it is the list's records without hidden content, navigation or footers (`"listing"`), and on a listing-like page whose main content is a substantial article or description with a grid of related items it is the main content followed by the list (`"main+listing"`). Only when main-content extraction kept under 600 characters of a long page (and under 15% of it) does it fall back to the whole page (`"page"`), so it is never near-empty; an intact article with a long comment section stays `"main"`. `metadata["fit_method"]` says which. `omniscrape get URL -f markdown` prints `markdown` (the whole page) and `-f fit` prints `fit_markdown`; the MCP tools `get_markdown` and `scrape_url` and the `omniscrape crawl` `markdown` key use `fit_markdown` (`scrape_url` no longer includes the whole-page `markdown`, to keep agent payloads small). `omniscrape.page_markdown(html_or_root, url, links=True, images=True)` gives the whole-page form for HTML you already have (navigation, page-level footers, dialogs and banner headers removed; asides, tab panels and footers inside articles kept; a parsed tree you pass is never modified).
- `omniscrape.html_to_markdown(html, max_tokens=None, url="", main_content=True, links=True)` converts to Markdown; it isolates the main content by default (`main_content=False` keeps the whole page). The lower-level `omniscrape.content.markdown.html_to_markdown(html, url="", links=True, images=True, citations=False, max_tokens=None)` always converts the whole HTML.
- Use `extract_main(html, url)` to inspect the selected main DOM node and page title directly.

---

## Command-Line Interface

```bash
# Rich summary table
omniscrape get https://books.toscrape.com/

# The whole page as Markdown (navigation removed); -f fit for the main content
omniscrape get https://books.toscrape.com/ -f markdown

# Full ScrapeResult JSON + force browser tier (data on stdout, logs on stderr)
omniscrape get https://example.com/app -f json --tier 2 > page.json

# Just the text of a CSS selector, with a header and a proxy
omniscrape get https://example.com --css "h1" -H "Accept-Language: en" --proxy http://p:8080

# Crawl a site into JSONL (or .csv, .xml, .duckdb), resumable, robots.txt obeyed
omniscrape crawl https://books.toscrape.com/ --max-pages 100 -o books.jsonl --resume

# List a site's URLs, ranked by relevance to a search
omniscrape map https://example.com --search pricing

# Fill a JSON Schema with an LLM (optional extra; see llm-extraction.md), or apply a generated schema with no model
omniscrape extract URL --json-schema mug.json --llm claude --dry-run
omniscrape schema generate URL1 URL2 --json-schema mug.json --llm claude -o mug.selectors.json

# Extract fields with a JSON schema of CSS selectors
omniscrape extract https://example.com --schema schema.json

# Replay a browser "Copy as cURL" command and extract the response
omniscrape curl "curl 'https://api.example.com/items' -H 'accept: application/json'" -f json

# The output format follows the file extension: .json .md .html .txt
omniscrape get https://example.com/recipe -o recipe.json

# Fetch as Safari over HTTP/3
omniscrape get https://example.com --impersonate safari --http-version 3

# Interactive REPL with `page` (Selector), `response` (FetchResult), curl() and uncurl() preloaded
omniscrape shell https://example.com

# Log in once in a real browser window (needs a display), press Enter to save, then reuse the session
omniscrape session https://shop.example/ --save state.json
omniscrape get https://shop.example/account --state state.json
omniscrape get https://shop.example/account --state state.json --tier 3 --engine patchright --headed
```

The session file holds login cookies: keep it private and never commit it (see [Sessions](fetching-and-stealth.md#sessions-a-person-logs-in-once-the-scraper-reuses-it)). `--state`, `--engine` and `--headed` are shared fetch options of `get`, `extract` and `schema generate`.

`schema.json` is a `Selector.extract` schema, for example
`{"title": "h1::text", "price": {"selector": ".price::text", "type": "price"}}`.

---

## MCP Server (`omniscrape mcp`)

Install the optional MCP dependency and start the server over `stdio` or streamable HTTP:

```bash
pip install "omni-scraper[mcp]"
omniscrape mcp                              # stdio (Claude Desktop, Antigravity, Cursor)
omniscrape mcp --transport http --port 8000 # HTTP at http://127.0.0.1:8000/mcp
```

Exposed tools:
- `scrape_url(url, allow_stealth=False)` (deprecated, no effect) — Returns JSON with title, `fit_markdown` (not the whole-page `markdown`), product/article, metadata, and links (raw HTML excluded to save tokens).
- `scrape_product(url)` — Extracts `Product` fields.
- `scrape_article(url)` — Extracts `Article` fields.
- `get_markdown(url, query=None, max_tokens=None, allow_stealth=False)` (deprecated, no effect) — `fit_markdown` (main content, or a listing's items) with optional BM25 filtering and token cap; returns an `Error: ... HTTP <status>` message instead of Markdown for failed or blocked pages.
- `map_site(url, search=None, limit=200)` — Sitemap + link URL discovery.
- `extract_entities(url, allow_stealth=False)` (deprecated, no effect) — Page type plus recipe, events, jobs, reviews, FAQ, contacts, breadcrumbs, next page and tables.
- `extract_schema(url, schema, allow_stealth=False)` (deprecated, no effect) — Fields from a `Selector.extract` schema of CSS selectors.
- `extract_listings(url, allow_stealth=False)` (deprecated, no effect) — The items of a category, search, news or ranking page (`title`, `url`, `price`, `currency`, `image`, and `text` when a record has its own text), without navigation or sponsored cards.
- `get_links(url, same_domain=True, pattern=None, limit=200)` — Absolute, de-duplicated links.
- `crawl_site(url, max_pages=20, pattern=None)` — Bounded same-domain crawl (robots.txt obeyed, at most 50 pages); URL, title, page type and the start of the Markdown per page. The first blocked page ends the crawl (no more links are followed) and a block never pauses the domain, so the call returns promptly.
- `screenshot(url, full_page=False, wait_for=None)` — PNG screenshot from a real browser (needs the `browser` extra).

Error and anti-bot pages (including challenge pages served with HTTP 200) never reach the agent as content: `scrape_url`, `scrape_product`, `scrape_article`, `extract_*`, `get_links` and `screenshot` return a tool error, `get_markdown` returns a message starting with `Error:`, and `crawl_site` lists such pages with an `error` field instead of their content.

---

## Agent & Claude Skills

This repository ships matching project skills so coding agents automatically know OmniScrape's APIs and best practices:

- **Antigravity / universal `.agents` skill**: [`SKILL.md`](../.agents/skills/omniscrape/SKILL.md) and [`api_cheatsheet.md`](../.agents/skills/omniscrape/references/api_cheatsheet.md)
- **Claude Code skill**: [`SKILL.md`](../.claude/skills/omniscrape/SKILL.md) and [`api_cheatsheet.md`](../.claude/skills/omniscrape/references/api_cheatsheet.md)
- **Claude Code plugin**: `/plugin marketplace add loganathan-ai-dev/Omni-Scrape` then `/plugin install omniscrape@omni-scraper` (bundles the skill and an MCP server entry; install `omni-scraper[mcp]` first).

The two skill folders are kept identical: edit `.agents/skills/omniscrape/` and run `python scripts/sync_skills.py`.
