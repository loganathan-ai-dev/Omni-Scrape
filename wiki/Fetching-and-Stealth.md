# Fetching, Retries & Stealth

OmniScrape routes all HTTP and browser requests through [`OmniClient`](https://github.com/loganathan-ai-dev/Omni-Scrape/blob/main/src/omniscrape/client.py), reusing long-lived fetcher instances across requests.

---

## Progressive Fetching Tiers

| Tier | Name / Aliases | Backend | When it is used |
|---|---|---|---|
| `1` | `"http"`, `"fast"`, `"fastfetcher"`, `"curl"` | `FastFetcher` (`curl_cffi`) | Default starting tier with HTTP/2 & browser TLS fingerprinting |
| `2` | `"browser"`, `"dynamic"`, `"dynamicfetcher"`, `"playwright"` | `DynamicFetcher` (`playwright`) | Auto-escalated when tier 1 returns an empty JS/SPA shell, or forced with `tier=2` |
| `3` | `"stealth"`, `"stealthfetcher"`, `"camoufox"` (an alias for tier 3, not the Camoufox engine) | `StealthFetcher` (patchright Chromium, Camoufox/Camoucat, or hardened Chromium: `fetcher_options={3: {"engine": ...}}`) | Never selected automatically: only forced with `tier=3` (or `fetcher_options={3: {...}}`); a blocked page is no longer escalated to it |
| — | `"httpx"`, `"h2"` | `HttpxFetcher` (`httpx[http2]`) | Opt-in HTTP/2 alternative (`[httpx]` extra) |

> [!WARNING]
> Tier 3 does **not** solve CAPTCHAs or bypass authentication gates, and a blocked page is never escalated to it (`allow_stealth` is a deprecated no-op; use `tier=3`). If a target returns an interactive challenge, `FetchResult.defense_detected` records the detected system (`cloudflare`, `datadome`, `akamai`, `perimeterx`, `kasada`, `aws_waf`, `imperva`, `unknown`) and `FetchResult.block_reason` says why (`ScrapeResult.metadata["block_reason"]`).

### Blocks and challenges

`omniscrape.diagnose_block(status, headers, body)` returns `BlockInfo(system, kind, evidence)` (`kind`: `challenge`, `captcha`, `block`, `rate_limit`). Challenge headers (`cf-mitigated: challenge`, `x-amzn-waf-action: challenge|captcha`) count on any status; CDN headers (`server: cloudflare`, `cf-ray`, `AkamaiGHost`, `x-iinfo`) only on a 403; a vendor's script tag or SDK on a normal page is not a block; a CAPTCHA wall or an "Access denied" / "Verify you are human" HTML page from an unnamed system is `unknown` (JSON and other data bodies never are); a plain 429 is a rate limit, not a block. Recognised 503 and 429 block pages are not retried.

```python
import sys

async with OmniClient(on_challenge=lambda event: print(event.url, event.block.system.value, event.block.kind, file=sys.stderr)) as client:
    await client.fetch(url)
```

`on_challenge` (sync or async; a sync one runs on the event loop) is called once per `fetch()` that ends blocked (diagnosed as a block, or a bare 403; not a bare 503), after escalation. It only notifies: it cannot retry or change the request, its errors are logged and never raised, and OmniScrape does not solve or click challenges. Full details: [docs/fetching-and-stealth.md](https://github.com/loganathan-ai-dev/Omni-Scrape/blob/main/docs/fetching-and-stealth.md#blocks-and-challenges).

### Sessions, a persistent stealth profile and tracker blocking

**Sessions** let a person do the part a scraper must not: log in, accept cookies, choose a location, pass a check, in a real browser, once.

```bash
omniscrape session https://shop.example/ --save state.json        # a headed browser opens; press Enter in the terminal to save
omniscrape get https://shop.example/account --state state.json    # tier 1 sends the matching cookies; --tier 2/3 load the whole state
```

```python
async with OmniClient(state="state.json") as client:               # also DynamicFetcher/StealthFetcher(storage_state="state.json")
    page = await client.scrape("https://shop.example/account")
await omniscrape.record_session(url, "state.json")                 # the Python equivalent of `omniscrape session`
```

The state is Playwright's storage state (cookies, localStorage, IndexedDB where Playwright >= 1.51 supports it). It is read once, at construction (a missing or malformed file is a `ConfigError`). Tier 1 sends only the cookies that match the request URL (domain and subdomains, path prefix, `Secure` over https only, not expired), under the cookies you pass, and keeps each cookie's host-only / path / `Secure` scope on every redirect hop (the optional httpx tier sends them on the first request only). A persistent profile takes only the cookies, and only ones it does not already hold (the state seeds, never overwrites a newer cookie); one browser per profile folder (a second fetcher on the same `user_data_dir` raises `ConfigError`). `save_state(path)` saves a shared (`isolate=False`) or persistent context. Closing the last window during `omniscrape session` cancels it. **The file holds every cookie from the window, including your sign-in provider's (e.g. Google)**: written atomically, owner-only on POSIX (on Windows it keeps its folder's rights), never commit or share it, **do not keep it in a cloud-synced folder** (OneDrive, Dropbox, ...), and name it `*.state.json` (the repo `.gitignore` covers it). `cdp_url` hands the cookies to the remote browser; caller or carried cookies written into a persistent profile stay on disk; `FetchResult.cookies` at tiers 2/3 holds the session's cookie values, so do not log or store `FetchResult` dumps (`ScrapeResult` and the CLI JSON hold none); `extract --llm --state` sends the logged-in page's content (never cookies) to the provider; `crawl` has no `--state` on purpose (a crawler can follow logout or other destructive GET links). Sessions expire. No file-path parameters exist in the MCP server. OmniScrape does not solve challenges or hand cookies back from `on_challenge`. Details: [docs/fetching-and-stealth.md](https://github.com/loganathan-ai-dev/Omni-Scrape/blob/main/docs/fetching-and-stealth.md#sessions-a-person-logs-in-once-the-scraper-reuses-it).

**Persistent stealth profile:** `StealthFetcher(user_data_dir="profile/")` (patchright or `chromium`; not Camoufox) keeps cookies and logins between runs. It is one shared context: fetches are tabs of it, concurrent fetches share cookies, and a per-request `proxy=` cannot apply (a fetch with one raises `ConfigError`; carried cookies only seed names the profile lacks).

**Tracker blocking:** `DynamicFetcher(block_trackers=True)` / `StealthFetcher(block_trackers=True)` abort requests to about 50 analytics and ad hosts (never a bot-defence or CAPTCHA host). Off by default: some sites inject content through Tag Manager, and two listed hosts can change behaviour: `connect.facebook.net` also serves the Facebook Login SDK and `omtrdc.net` serves Adobe Target personalisation.

---

## Top-Level Helpers vs `OmniClient`

Use top-level functions for one-off calls, and `OmniClient` (or `fetch_many` / `scrape_many`) for multiple URLs:

```python
import asyncio
import omniscrape
from omniscrape import OmniClient, ProxyPoolManager
from omniscrape.resilience import CircuitBreaker, DeadLetterQueue

async def run():
    # One-off call
    page = await omniscrape.scrape("https://example.com")

    # Concurrent batch with built-in per-domain concurrency and optional delay
    pages = await omniscrape.scrape_many(
        ["https://example.com/a", "https://example.com/b"],
        concurrency=8,
        per_domain_concurrency=4,
        delay=0.0,
    )

    # Long-lived reusable client
    async with OmniClient(
        requests_per_minute=60,  # optional: at most 60 logical fetches per minute per domain
        retries=2,
        retry_delay=1.0,
        timeout=30.0,
        cache_responses=True,  # ETag / Last-Modified 304 conditional cache
        proxy_pool=ProxyPoolManager(
            ["http://user:pass@p1:8080", "http://p2:8080"],
            strategy="round_robin",
        ),
        circuit_breaker=CircuitBreaker(failure_threshold=5, recovery_timeout=30),
        dead_letter=DeadLetterQueue("failed.db"),
    ) as client:
        res = await client.fetch("https://example.com/a")

asyncio.run(run())
```

---

## Proxies

A plain list works too: `ProxyPoolManager.from_file("proxies.txt")` reads `host:port:user:pass`, `user:pass@host:port`, `host:port` or URLs. A failed proxy cools down and then gets one trial request; a 403, 429 or challenge never changes the proxy.

## Retries, Errors & Caching

- **Automatic retries**: Transport timeouts/connection errors, a plain HTTP `429` (and Cloudflare's 1015 rate-limit page), and status codes `408, 500, 502, 503, 504, 520, 521, 522, 523, 524`, with exponential backoff and the server's `Retry-After` (429 and 5xx; capped at 60 s). A recognised challenge, CAPTCHA or access block, a bare 403 / 999 and a 401 are **never retried** (custom fetchers included) and never escalated to a heavier tier. One proxy serves a whole `fetch()`; only a network error takes another pool proxy. `OmniClient(requests_per_minute=N)` caps logical fetches per domain per minute.
- **Non-retried errors**: `DNSResolutionError` and `SSLHandshakeError` fail immediately instead of wasting retry budget.
- **Conditional 304 cache**: Enable `OmniClient(cache_responses=True)` to automatically send `If-None-Match` / `If-Modified-Since` and reuse cached bodies on `304 Not Modified`.

---

## Browser Actions, Wait & Network Capture

Both `tier=2` (`DynamicFetcher`) and `tier=3` (`StealthFetcher`) share [`run_playwright_fetch`](https://github.com/loganathan-ai-dev/Omni-Scrape/blob/main/src/omniscrape/fetchers/actions.py):

```python
res = await omniscrape.fetch(
    "https://example.com/shop",
    tier=2,
    wait_for=".product-card",
    actions=[
        {"type": "click", "selector": "button.load-more"},
        {"type": "infinite_scroll", "max_scrolls": 5},
        {"type": "type", "selector": "input[name=q]", "text": "lamp"},
        {"type": "press", "key": "Enter"},
        {"type": "wait", "milliseconds": 400},
        {"type": "evaluate", "script": "() => document.querySelectorAll('.product-card').length"},
    ],
    screenshot=True,
    pdf=False,
    capture_network=True,
)
print(res.action_results)  # evaluation outputs
print(res.actions_log)     # step-by-step ok/error log
print(res.network)         # captured JSON XHR/fetch payloads
```

- Pass `"optional": True` on any action dict so failure is recorded in `actions_log` rather than aborting.
- Reuse a single pooled browser context across requests with `OmniClient(fetcher_options={2: {"isolate": False}})`.
- Tier 2 runs Chromium's headless shell (fast, light). `fetcher_options={2: {"new_headless": True}}` runs Chrome's new headless instead (clean client hints, about 20% more render time and 60% more memory (about 40% and 60% with no server latency)).

Browser tiers need the `browser` extra and `playwright install chromium`; see [[Installation]].

---

## Monitoring and Recovery Advice

Off by default. `OmniClient(monitor=DefenseMonitor(SQLiteDefenseStore("defense.db")))`, `omniscrape crawl --db defense.db` or
`OMNISCRAPE_DEFENSE_DB=defense.db` records one event per fetched page: the outcome (success, blocked, rate limited, login
expired, error), the defense that was recognised, the host name and the legitimate next step. No page text, URL paths,
cookies, headers or proxy credentials are stored. `get` and `extract` print the advised next step on stderr when a page is
restricted. Settings, the recovery catalog and the exact privacy rules:
[docs/fetching-and-stealth.md](https://github.com/loganathan-ai-dev/Omni-Scrape/blob/main/docs/fetching-and-stealth.md#monitoring-and-recovery-advice).

## Registering Custom Fetchers

```python
from omniscrape import register_fetcher, BaseFetcher, FetchResult

class MyApiFetcher(BaseFetcher):
    tier = 1
    async def fetch(self, url: str, **kwargs) -> FetchResult:
        return FetchResult(url=url, status_code=200, html="<html><body>ok</body></html>")
    async def close(self) -> None:
        pass

register_fetcher("my-api", MyApiFetcher, aliases=["myapi"])
```

---

## See also

- [[Crawling-and-Storage]]: every crawl goes through `OmniClient`, so it inherits these retries, proxies and tiers.
- [[CLI-Reference]]: `--tier`, `--proxy`, `--header`, `--wait-for`.
- [[FAQ-and-Troubleshooting]]: empty pages and anti-bot blocks.

## Browser Identity, HTTP/3 and curl Import

**Browser tiers send the identity of the browser that runs.** Tier 2 and the stealth `chromium` engine derive their user agent from the Chromium they launched (`Chrome/<its major>.0.0.0` plus the host OS token) instead of the fixed `Chrome/124` they sent before, so `User-Agent`, `navigator.userAgent`, `sec-ch-ua` and `navigator.userAgentData` agree on the version and platform. The agent is overridden only when the browser's own says `HeadlessChrome`; a headed browser gets none, and over `cdp_url` the remote browser's own agent is used (OS token from the remote machine; Lightpanda not verified). **Tier 2 runs the headless shell by default** (fast, light): its user agent is clean but its client hints still say `HeadlessChrome`. `DynamicFetcher(new_headless=True)` (`fetcher_options={2: {"new_headless": True}}`) runs Chrome's new headless (Playwright 1.49 or newer) with clean hints, at about 20% more render time and 60% more memory (about 40% and 60% with no server latency) (60-page render suite). The stealth `chromium` engine always uses the new headless where supported. If that build is missing, or Playwright is older, the shell runs and one line goes to stderr. `DynamicFetcher(user_agent="...")` is sent exactly as given. Headless patchright sends its own user agent with only `HeadlessChrome` changed to `Chrome`; headed patchright is untouched. **Leftovers:** under any headless user agent override `navigator.userAgentData.getHighEntropyValues(["platformVersion"])` has two parts (`"10.0"`, Chrome reports three) and on tier 2 and the `chromium` engine a dedicated worker's brands are empty; headed patchright is the only fully clean mode.

**An escalation looks like one visitor.** Moving from tier 1 to 2 (a JavaScript page; a block never moves it up) carries the cookies the previous response set, with the scope the server gave them (path, `Secure`, `HttpOnly`; a cookie the response deleted is dropped; yours win on a name clash; nothing is carried across a cross-host redirect or with an explicit `tier=`) and keeps the same proxy; the user agent and headers are never carried. `scrape()`'s automatic re-render of a page that built to nothing is part of the same visit (same cookies, same proxy unless you pass `proxy=`). Only a retry after a network error may take a new proxy from the pool. `FastFetcher(navigation_headers=True)` adds `Referer` and `Sec-Fetch-Site: cross-site` and only the other `Sec-Fetch-*` headers the profile really sends (Safari sends no `Sec-Fetch-User` or `Upgrade-Insecure-Requests`; the `Sec-Fetch-*` spelling follows the Safari version: lowercase from 18, capitalised for 17, none for 15).

The HTTP tier impersonates a real browser end to end: the TLS/HTTP2 fingerprint **and** the User-Agent and client
hints come from the same curl_cffi profile, so they never contradict each other.

```python
await omniscrape.fetch(url, impersonate="safari")              # one request as Safari
await omniscrape.fetch(url, http_version="3")                  # HTTP/3 ("1.1", "2", "3", "3only")

from omniscrape import OmniClient
OmniClient(fetcher_options={1: {"impersonate": ["chrome", "safari", "firefox"]}})          # one identity per host
OmniClient(fetcher_options={1: {"impersonate": ["chrome", "edge"], "rotate": "request"}})  # cycle per request
```

Profiles: `chrome` (default), `edge`, `safari`, `firefox`, `chrome_android`, `safari_ios`, or a pinned version such
as `chrome131`. On the CLI: `--impersonate safari --http-version 3`. HTTP/3 needs curl_cffi 0.15 or newer (the package minimum) and an `https://` URL; plain `http://` requests keep HTTP/1.1 or 2.

Replay a request copied from the browser's dev tools (*Copy as cURL*, bash or Windows `cmd` style):

```python
from omniscrape import parse_curl, fetch_curl

parse_curl("curl 'https://api.example.com/items?page=2' -H 'accept: application/json' -b 'sid=abc'")
res = await fetch_curl(command)                     # FetchResult via the HTTP tier (the only tier that can replay POST bodies)
```

`omniscrape curl "curl ..." -f json` does the same from the terminal, and `omniscrape shell` has `curl()` and `uncurl()`.

GET, HEAD and OPTIONS replays are retried on transient errors; other methods are sent exactly once (pass `retries=` to change that), because repeating a copied form submission or API write would repeat its side effects. `tier=2`/`tier=3` can replay GET requests only.
