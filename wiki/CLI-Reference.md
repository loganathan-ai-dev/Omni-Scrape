# CLI Reference

The `omniscrape` command ships with the package (`pip install omni-scraper`). Source: [`cli/main.py`](https://github.com/loganathan-ai-dev/Omni-Scrape/blob/main/src/omniscrape/cli/main.py).

```text
omniscrape [--version] COMMAND [ARGS]...

Commands:
  get      Scrape and extract data from a single URL.
  crawl    Crawl a site from URL, extracting each page, and save items to a file.
  map      List a site's URLs from its sitemaps and start page (robots.txt respected).
  extract  Extract fields from URL using a JSON schema of CSS/XPath selectors.
  curl     Replay a curl command (e.g. a browser's "Copy as cURL") and extract the response.
  schema   Generate extraction schemas with an LLM (once), then extract without one.
  session  Open a real browser so you can log in or set a location, and save the session.
  proxies  Check a file of proxies.
  shell    Interactive shell with omniscrape preloaded.
  mcp      Start the Model Context Protocol (MCP) server for AI agents.
  serve    Serve the read-only monitoring API (needs the api extra).
```

> [!NOTE]
> **Data goes to stdout; logs, spinners and tables go to stderr.** So `omniscrape get URL -f json | jq` and `omniscrape get URL -f markdown > page.md` stay clean. The one exception is the default `summary` format of `get`, which is a human-facing table printed to stderr. On failure a one-line `error: ...` message is printed to stderr and the exit code is `1` (`130` on Ctrl-C).

## Shared fetch options

`get`, `extract` and `schema generate` accept the same fetch options (`crawl` and `curl` have their own `--tier`):

| Flag | Default | Description |
|---|---|---|
| `--tier`, `-t INT` | auto | Force fetcher tier (1 HTTP, 2 browser, 3 stealth) |
| `--stealth` | off | **Deprecated, has no effect** (prints a one-line note on stderr): a blocked page is no longer re-fetched with the stealth tier. Use `--tier 3` to select it |
| `--proxy URL` | none | Proxy URL, e.g. `http://user:pass@host:8080` |
| `--header`, `-H "Name: value"` | none | Extra request header (repeatable) |
| `--timeout FLOAT` | `30.0` | Request timeout in seconds |
| `--wait-for SELECTOR` | none | CSS selector to wait for (browser tiers) |
| `--impersonate PROFILE` | `chrome` | Browser profile for the HTTP tier: `chrome`, `edge`, `safari`, `firefox`, `chrome_android`, `safari_ios` |
| `--http-version` | `2` | `1.1`, `2` or `3` (HTTP/3) for the HTTP tier |
| `--engine` | auto | Stealth tier (3) engine: `auto`, `patchright`, `camoufox` or `chromium` |
| `--headed` | off | Show the browser window for the browser tiers (needs a display) |
| `--state FILE` | none | A session recorded with `omniscrape session`: login cookies for tier 1 (matching cookies only), the whole state for the browser tiers. Keep the file private |

Tiers 2 and 3 need extras; see [[Installation]] and [[Fetching-and-Stealth]].

## `omniscrape get URL`

Scrape and extract data from a single URL.

| Flag | Default | Description |
|---|---|---|
| `--format`, `-f` | from `-o`, else `summary` | `summary`, `json`, `markdown`, `fit`, `html` or `text` |
| `--css`, `-s SELECTOR` | none | Print the matching elements' text (one per line) instead of the chosen format. `::text` and `::attr(name)` selectors print the values directly, e.g. `--css "a::attr(href)"`. Exits with an error if nothing matches |
| `--output`, `-o FILE` | stdout | Write output to a file; without `-f`, `.json`, `.md`, `.html` and `.txt` choose the format |
| *shared fetch options* | | See above |

- `summary` prints a table to stderr: status, page type, latency, fetcher tier, product/article fields and any recipe, jobs, events, rating, FAQ, contacts, breadcrumbs, next page and tables found, plus the link count.
- `json` prints the full `ScrapeResult` as JSON.
- `markdown` prints the page's `markdown` field; `html` the raw HTML; `text` the plain main-content text.

```bash
omniscrape get https://books.toscrape.com/                         # summary table
omniscrape get https://books.toscrape.com/ -f markdown             # the whole page as Markdown on stdout (navigation removed)
omniscrape get https://books.toscrape.com/ -f fit                  # what the page is about: main content, or a listing's items
omniscrape get https://example.com/app -f json --tier 2 > page.json
omniscrape get https://example.com --css "h1" -H "Accept-Language: en" --proxy http://p:8080
omniscrape get https://example.com/shop --tier 2 --wait-for ".product-card" -f markdown -o shop.md
omniscrape get https://shop.example/ --tier 3 -f json              # the stealth tier is only used when you ask for it
```

## `omniscrape curl COMMAND`

Replay a curl command, typically one copied from the browser's dev tools (*Copy as cURL*, bash or Windows `cmd`
style), through OmniScrape's HTTP tier, then extract the response like `get` does. Pass the whole command as one
quoted argument.

| Flag | Default | Description |
|---|---|---|
| `--format`, `-f` | from `-o`, else `summary` | `summary`, `json`, `markdown`, `fit`, `html` or `text` |
| `--css`, `-s SELECTOR` | none | Print matching text instead |
| `--output`, `-o FILE` | stdout | Write output to a file |
| `--tier`, `-t INT` | `1` | Fetcher tier to replay with |
| `--impersonate PROFILE` | `chrome` | Browser profile for the HTTP tier |

```bash
omniscrape curl "curl 'https://api.example.com/items?page=2' -H 'accept: application/json' -b 'sid=abc'" -f json
```

Supported curl options: `-X -H -b -d/--data* --data-urlencode --json -A -e -u -x -G -I -m -k --http1.1/--http2/--http3 --url`.
`-d @file` and `-F` uploads are rejected with a clear error; output-only flags such as `-s`, `-v` and `--compressed` are ignored.

## `omniscrape crawl URL`

Crawl a site starting at URL, staying on the start URL's host, and save one item per page.

| Flag | Default | Description |
|---|---|---|
| `--max-pages INT` | `50` | Stop after this many pages |
| `--depth INT` | unlimited | Maximum link depth from the start URL |
| `--concurrency`, `-c INT` | `5` | Concurrent requests |
| `--delay FLOAT` | `0.0` | Seconds between requests per domain |
| `--output`, `-o FILE` | `omniscrape-items.jsonl` | Output file; the extension picks the backend: `.jsonl` / `.ndjson`, `.csv`, `.xml`, or `.duckdb` (needs `omni-scraper[storage]`). An existing file is replaced unless `--resume` or `--append` is given |
| `--markdown-dir DIR` | none | Also write every page as a Markdown file into DIR |
| `--cache FILE` | none | Remember pages in FILE; the next crawl downloads only the changed ones |
| `--cache-mode revalidate\|replay` | `revalidate` | `replay` (development) answers from the file without asking the site (robots.txt is still read: offline, add `--no-robots`) |
| `--allow REGEX` | none | Only follow URLs matching this regex |
| `--deny REGEX` | none | Never follow URLs matching this regex |
| `--resume` / `--no-resume` | `--no-resume` | Persist the queue and resume an interrupted crawl (appends to `--output`) |
| `--append` | off | Append to an existing `--output` instead of replacing it |
| `--no-robots` | off | Do not obey `robots.txt` (only for sites you own or may crawl) |
| `--sitemap` | off | Also seed the queue from the site's sitemaps |
| `--tier`, `-t INT` | auto | Fetcher tier for every page (auto: HTTP, and a browser for client-rendered pages; `1` = HTTP only) |
| `--max-browser-pages N` | no limit | Render at most this many pages in a browser (`0` disables) |
| `--retry-failed` | off | Resume the saved crawl and fetch its failed pages again (implies `--resume`) |
| `--proxies FILE` | none | Proxy list, one per line (or `OMNISCRAPE_PROXIES_FILE`); also on `get` and `extract` |
| `--proxy-strategy NAME` | `round_robin` | `round_robin`, `random`, `sticky` or `latency` |
| `--requests-per-minute INT` | none | At most this many requests per minute per domain (a sliding 60-second window, an integer >= 1; robots.txt and sitemap fetches count) |
| `--block-pause SECONDS` | `30` | Pause a domain this long after a challenge or access-denied page (0 disables, at most 60). Blocked pages are counted in the stats (`blocked`), never parsed or followed |
| `--focus KEYWORDS` | none | Visit the most relevant links first: keywords, comma-separated or the option repeated |
| `--stop-after-matches INT` | none | With `--focus`: stop once this many pages match |
| `--proxy-data-limit SIZE` | none | With `--proxies`: stop once this much data went through them (`500MB`, `1.5GB`). Providers also count TLS overhead: set it below what you can afford |
| `--db FILE` | none | Record fetch outcomes (monitoring) in this SQLite file; read it with `omniscrape serve` |

Each saved item contains `url`, `status`, `title`, `content_type` and `markdown` (the main-content Markdown), plus `product`, `article` and `entities` (recipe, events, jobs, reviews, FAQ, contacts, breadcrumbs, next page, tables) when the page has them. When the crawl finishes, a table of crawl statistics (pages, items, failed, `robots_blocked`, duplicates, pages per second and more) is printed to stderr.

With `--resume`, the request queue and de-duplication state are stored in SQLite under `~/.omniscrape/queues/` (one file per crawl, named after the start host). Re-run the same command after an interruption to continue. Resuming a finished crawl only fetches start URLs it has never seen; use `--retry-failed` to fetch the failed pages again.

```bash
omniscrape crawl https://books.toscrape.com/ --max-pages 100 -o books.jsonl --resume
omniscrape crawl https://example.com/ --depth 2 --allow "/docs/" --deny "/docs/archive" -o docs.duckdb
omniscrape crawl https://example.com/ --sitemap --concurrency 8 --delay 0.5 --max-pages 500
```


## `omniscrape proxies check FILE`

Tests a proxy list and reports how many work, with their response times. Passwords are never printed.

```bash
omniscrape proxies check proxies.txt --output good.txt     # good.txt holds passwords: keep it private
```

Options: `--url`, `--concurrency`/`-c`, `--timeout`, `--limit`, `--output`/`-o`.
## `omniscrape map URL`

List a site's URLs from its sitemaps and start page. `robots.txt` is respected.

| Flag | Default | Description |
|---|---|---|
| `--search`, `-q TERMS` | none | Rank URLs by relevance to these terms |
| `--limit INT` | `200` | Maximum URLs to return |
| `--format`, `-f` | `text` | `text` (one URL per line) or `json` |

URLs go to stdout; the count goes to stderr.

```bash
omniscrape map https://example.com
omniscrape map https://example.com --search pricing --limit 20
omniscrape map https://example.com -f json > urls.json
```

## `omniscrape extract URL`

Fetch URL and extract fields using a JSON schema of CSS/XPath selectors (the same format as `Selector.extract`, see [[Selectors-and-Extraction]]).

| Flag | Default | Description |
|---|---|---|
| `--schema`, `-s FILE` | | JSON file: a declarative schema of selectors (a JSON object), or a generated schema from `schema generate` (applied with no model) |
| `--json-schema FILE` | | JSON Schema describing the data to fill with an LLM (needs `--llm`), or the target model for a generated `--schema` |
| `--llm SPEC` | `$OMNISCRAPE_LLM_MODEL` | `claude`, `claude:MODEL` or `litellm:MODEL`. Page content is sent to this provider; keys come from the environment |
| `--mode hybrid\|llm` | `hybrid` | `hybrid` asks the model only for fields the rule extractors could not find |
| `--instructions TEXT` | | Extra instructions for the model |
| `--max-input-tokens N` | 16000 | Estimated cap on the prompt size (page text is truncated to fit) |
| `--max-output-tokens N` | provider default | Output token limit |
| `--max-cost USD`, `--max-total-tokens N` | | Stop before exceeding a spending limit (cost needs a priced model) |
| `--cache/--no-cache`, `--cache-path FILE` | off | Cache results in SQLite (`~/.omniscrape/llm_cache.db` by default) |
| `--dry-run` | | Print what would be sent and an estimate; no model call |
| `--no-heal` | | Do not relocate moved elements when applying a generated schema |
| `--output`, `-o FILE` | stdout | Write the extracted JSON to a file |
| *shared fetch options* | | See above |

`schema.json`:

```json
{
  "title": "h1::text",
  "price": {"selector": ".price::text", "type": "price"}
}
```

```bash
omniscrape extract https://example.com/item/1 --schema schema.json
omniscrape extract https://example.com/item/1 -s schema.json -o item.json --tier 2
```

### LLM extraction

```bash
omniscrape extract URL --json-schema mug.json --llm claude --dry-run
omniscrape extract URL --json-schema mug.json --llm claude --max-cost 0.50
omniscrape extract URL --schema mug.selectors.json            # generated schema: no model
```

stdout carries one JSON document (data, which fields came from rules vs the model, usage, warnings) or nothing on failure; messages go to stderr. Exit codes: 2 usage or schema error, 3 budget exhausted, 4 refusal, 5 invalid model output or schema generation failed, 6 provider error, 7 SDK not installed. See [[LLM-Extraction]].

## `omniscrape schema generate URL URL...`

Have an LLM write selectors for a JSON Schema from 2 or more sample pages, validated on all of them. Needs `--json-schema FILE` and `--llm SPEC`; also accepts `--instructions`, `--min-coverage`, `--max-repairs`, `--max-input-tokens` (default 24000), `--max-cost`, `--max-total-tokens`, `--cache`, `--cache-path`, `--dry-run`, `-o FILE` and the shared fetch options. The generated schema goes to stdout or `-o`; a per-field coverage table goes to stderr.

```bash
omniscrape schema generate https://shop.example/p/1 https://shop.example/p/2 --json-schema mug.json --llm claude -o mug.selectors.json
```

## `omniscrape shell [URL]`

Open an interactive shell with `omniscrape` preloaded. IPython is used when installed (`pip install "omni-scraper[shell]"`), otherwise the standard Python REPL.

| Flag | Description |
|---|---|
| `--plain` | Use the standard Python REPL even if IPython is installed |

Names available in the shell: `omniscrape`, `Selector`, `scrape_sync(url)` (returns a `ScrapeResult`), `fetch_sync(url)` (returns a `FetchResult`), `curl(command)` (replays a pasted *Copy as cURL* command and returns a `FetchResult`), `uncurl(command)` (just parses it) and `entities(html, url)` (zero-config page entities). If you pass a URL, `response` (the `FetchResult`) and `page` (a `Selector` over its HTML) are loaded for you.

```bash
omniscrape shell https://example.com
>>> page.css("h1::text").get()
>>> response.status_code
```

## `omniscrape session URL`

Open a **real, headed browser** on URL so *you* log in, accept cookies or set a delivery location; press **Enter** in the terminal to save the session and close the browser. Needs a display. OmniScrape does not solve or click CAPTCHAs and challenges: that part is yours, in the window.

| Flag | Default | Description |
|---|---|---|
| `--save FILE` | required | Where to write the session (cookies, localStorage, IndexedDB) |
| `--engine` | `auto` | `auto` (patchright if installed, else Playwright Chromium), `patchright` or `chromium` |
| `--channel TEXT` | none | Use an installed browser, e.g. `chrome` or `msedge` |

```bash
omniscrape session https://shop.example/ --save state.json
omniscrape get https://shop.example/account --state state.json -f markdown
omniscrape get https://shop.example/account --state state.json --tier 3 --engine patchright --headed
```

The prompt, a warning and a one-line summary go to stderr; stdout stays empty. The file is created owner-only on POSIX (on Windows it keeps its folder's access rights) and holds **every cookie from the window** (a sign-in provider's too): never commit or share it, keep it out of a cloud-synced folder, name it `*.state.json`, and record a new one when it expires. Closing the browser window yourself before pressing Enter cancels and saves nothing. A bad target (a symlink, a directory, an existing file that is not a session) is refused before the browser opens. `--engine` only applies to the stealth tier (an explicit `--tier 3`); without it the flag warns on stderr. See [[Fetching-and-Stealth]] for what is reused where.

## `omniscrape mcp`

Start the MCP server for AI agents. Needs `pip install "omni-scraper[mcp]"`. Full details are on [[MCP-Server]].

| Flag | Default | Description |
|---|---|---|
| `--transport` | `stdio` | `stdio` for desktop agents, or `http` for streamable HTTP served at `/mcp` |
| `--host TEXT` | `127.0.0.1` | Host for `--transport http` |
| `--port`, `-p INT` | `8000` | Port for `--transport http` |

```bash
omniscrape mcp                                   # stdio
omniscrape mcp --transport http --port 8000      # http://127.0.0.1:8000/mcp
```

## `omniscrape serve`

Serve the [monitoring API](https://github.com/loganathan-ai-dev/Omni-Scrape/blob/main/docs/monitoring-api.md). Needs `pip install "omni-scraper[api]"`.

| Option | Default | Meaning |
|---|---|---|
| `--db FILE` | `OMNISCRAPE_DEFENSE_DB` | SQLite monitoring database to read (written by `crawl --db` or a client's monitor) |
| `--store memory\|sqlite` | `sqlite` with a database, else `memory` | The memory store is per process, so a server using it shows nothing from other processes |
| `--host` | `127.0.0.1` | Anything but loopback needs `OMNISCRAPE_API_TOKEN` |
| `--port`, `-p` | `8765` | |
| `--allow-host NAME` | | Also accept this `Host` header (reverse proxy, or this machine's address); repeatable |

```bash
omniscrape crawl https://books.toscrape.com/ --max-pages 20 --db defense.db
omniscrape serve --db defense.db
```
