# MCP Server

OmniScrape ships a [Model Context Protocol](https://modelcontextprotocol.io/) server built on FastMCP, so AI agents (Claude Code, Claude Desktop, Cursor and others) can scrape pages through tool calls. Source: [`mcp/server.py`](https://github.com/loganathan-ai-dev/Omni-Scrape/blob/main/src/omniscrape/mcp/server.py).

## Install and run

```bash
pip install "omni-scraper[mcp]"
omniscrape mcp                                   # stdio (default)
omniscrape mcp --transport http --port 8000      # streamable HTTP at http://127.0.0.1:8000/mcp
```

If `fastmcp` is not installed the command exits with a message telling you to install `omni-scraper[mcp]`.

## Tools

| Tool | Arguments | Returns |
|---|---|---|
| `scrape_url` | `url`, `allow_stealth=False` | JSON with title, page type, main-content Markdown (`fit_markdown`), product/article data, entities (recipe, events, jobs, reviews, FAQ, contacts, breadcrumbs, next page, tables), metadata and links. Raw HTML and the raw structured-data dump are left out to save tokens |
| `scrape_product` | `url` | JSON `Product` fields: title, price, currency, brand, SKU, availability, rating |
| `scrape_article` | `url` | JSON `Article` fields: title, author, dates and body text |
| `get_markdown` | `url`, `query=None`, `max_tokens=None`, `allow_stealth=False` | `fit_markdown`: main content, or a listing's items. With `query`, only the blocks relevant to it (BM25); `max_tokens` caps the length. For a failed or blocked page it returns `Error: <url> returned HTTP <status>` (plus the detected anti-bot system) instead of handing the agent an error page as content |
| `map_site` | `url`, `search=None`, `limit=200` | JSON list of the site's URLs from its sitemaps and start page, `robots.txt` respected; `search` ranks them |
| `extract_entities` | `url`, `allow_stealth=False` | `{url, content_type, entities}`: page type plus recipe, events, jobs, reviews and rating, FAQ, organisation contacts, breadcrumbs, next page and tables |
| `extract_schema` | `url`, `schema`, `allow_stealth=False` | JSON from a `Selector.extract` schema, e.g. `{"title": "h1::text", "price": {"selector": ".price::text", "type": "price"}}` |
| `extract_listings` | `url`, `allow_stealth=False` | Cards on category, search or catalogue pages: title, URL, price, currency, image |
| `get_links` | `url`, `same_domain=True`, `pattern=None`, `limit=200`, `allow_stealth=False` | Absolute, de-duplicated links; `pattern` is a regex the URL must match |
| `crawl_site` | `url`, `max_pages=20`, `pattern=None` | Same-domain crawl, `robots.txt` obeyed, at most 50 pages: URL, title, page type and the first 1,500 characters of Markdown per page; blocked pages appear as `{url, error}`; the first blocked page ends the crawl (no further links followed) and the tool never pauses a domain for a block |
| `screenshot` | `url`, `full_page=False`, `wait_for=None` | PNG image from a real browser (needs `omni-scraper[browser]` and `playwright install chromium`) |

Error and anti-bot pages (including challenge pages served with HTTP 200) never reach the agent as content: `scrape_url`, `scrape_product`, `scrape_article`, `extract_*`, `get_links` and `screenshot` return a tool error, `get_markdown` returns a message starting with `Error:`, and `crawl_site` lists such pages with an `error` field instead of their content.

The `allow_stealth` parameter is deprecated and does nothing: a blocked page is never re-fetched with the stealth tier. The error message ends with the recommended legitimate action instead (for example `Recommended: use_recorded_session (alternatives: use_official_api, contact_site_owner, use_licensed_provider).`). Nothing here solves CAPTCHAs; see [[Fetching-and-Stealth]]. A challenge page served with HTTP 200 during `crawl_site` is listed once with an `error` field, never parsed, and its links are not followed.

## Optional LLM tools

Set `OMNISCRAPE_MCP_LLM=1` to add two tools (otherwise they do not exist): `extract_llm(url, json_schema, instructions, mode, allow_stealth)` fills a JSON Schema from a page, and `generate_schema(urls, json_schema, instructions, allow_stealth)` has a model write selectors from 2-5 sample pages (the result's `selectors` work with `extract_schema`). The provider comes from `OMNISCRAPE_LLM_MODEL` (default `claude`; keys from the environment) and is built at startup. Spending is capped for the whole server (`OMNISCRAPE_MCP_LLM_MAX_TOKENS`, default 500000; optional `OMNISCRAPE_MCP_LLM_MAX_COST`) and per call (`OMNISCRAPE_MCP_LLM_CALL_MAX_TOKENS`, default 60000); `OMNISCRAPE_MCP_LLM_CACHE` (a path, or `1`) enables the result cache. See [[LLM-Extraction]].

## Transports

- **stdio** (default): the right choice for desktop agents that launch the server as a subprocess. stdout carries only the MCP protocol; OmniScrape's logs go to stderr so they cannot corrupt the stream.
- **HTTP**: streamable HTTP served at `/mcp`. Options: `--host` (default `127.0.0.1`) and `--port` / `-p` (default `8000`).

## Claude Code

```bash
claude mcp add omniscrape -- omniscrape mcp
```

Or install the repository's Claude Code plugin, which bundles the skill and an MCP server entry (install `omni-scraper[mcp]` first):

```text
/plugin marketplace add loganathan-ai-dev/Omni-Scrape
/plugin install omniscrape@omni-scraper
```

## Claude Desktop

Add the server to `claude_desktop_config.json` (Settings, Developer, Edit Config), then restart Claude Desktop:

```json
{
  "mcpServers": {
    "omniscrape": {
      "command": "omniscrape",
      "args": ["mcp"]
    }
  }
}
```

If Claude Desktop cannot find the `omniscrape` executable, use the absolute path to it (for example from `where omniscrape` on Windows or `which omniscrape` on macOS and Linux), or run it through your Python: `"command": "python", "args": ["-m", "omniscrape.cli.main", "mcp"]`.

## Security

> [!WARNING]
> The server fetches **any URL an agent asks for**, from the machine it runs on. That includes internal addresses such as `localhost`, private network hosts and cloud metadata endpoints. Run it only for agents you trust, prefer a sandboxed or network-restricted environment, and do not expose the HTTP transport beyond `127.0.0.1` without authentication in front of it. Content returned to the agent comes from the open web and should be treated as untrusted input (it can contain prompt-injection text).

With the LLM tools enabled, three more points apply: fetched page content is sent to the LLM provider; the agent can spend money up to the configured caps; and `instructions` supplied by the agent are passed to the model as developer instructions.

## See also

- [[CLI-Reference]]: the `omniscrape mcp` flags.
- [[Markdown-and-Agents]]: the Markdown pipeline behind `get_markdown`, and the agent skills.
- [[FAQ-and-Troubleshooting]]: MCP troubleshooting.
