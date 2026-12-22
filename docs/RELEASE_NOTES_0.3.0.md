## OmniScrape 0.3.0

Fixes the gaps found in a 12-site comparison with Scrapling, Crawl4AI and ScrapeGraphAI: thin Markdown and wrong items
on listing pages, JavaScript pages that were never rendered, a stealth tier that failed on Windows, and `scrape()` being
slow on pages with hundreds of cards. Every change was measured on a new benchmark first (see "How this was checked").

Install: `pip install -U omni-scraper` (the import name is still `omniscrape`).

### Highlights
- **Listings are read properly.** `extract_listings` finds the page's real list instead of the largest cluster of
  look-alike nodes anywhere: navigation, footers, sidebars and sponsored cards are not items; Hacker News-style three-row
  records, table rows, rows of cards and link-only news cards work; prices are no longer glued to model numbers
  (`K531` + `425,29 EUR` was read as 531425.29); a JSON-LD `ItemList` is used only when it covers the list on the page.
  Items may now carry `text` (a quote, a summary), and `extract_listings(..., all_groups=True)` returns every group.
- **`ScrapeResult.markdown` is the whole page; `fit_markdown` is what the page is about.** `markdown` is everything a
  reader sees minus navigation, page-level footers, dialogs and banner headers. `fit_markdown` is the main content, the
  list on a listing page, the article plus the list for an article with a "related" grid (`main+listing`), or the whole
  page when main-content extraction kept almost none of a long page; it is never near-empty, and `metadata["fit_method"]`
  says which. A BBC-style front page was 255 characters before.
- **JavaScript pages are detected from the HTML**, including an empty app root next to a long footer (Blinkit),
  `document.write` pages (quotes.toscrape.com/js), skeleton walls, Vue/Alpine/htmx templates and framework shells, without
  sending login forms, galleries, 404s or tiny static pages to a browser. `scrape()` also re-renders a page that built to
  nothing; with no browser installed you get the unrendered page and a warning (`FetchResult.warnings`,
  `metadata["warnings"]`) that names the install command instead of an exception. New `page_action` hook for
  location-gated pages.
- **Stealth tier, rebuilt.** Default engine is Chromium driven by patchright, left unmodified on purpose; Camoufox/Camoucat
  stays as `engine="camoufox"` and now trusts the Windows certificate store (the `SEC_ERROR_UNKNOWN_ISSUER` failures on
  machines with a corporate or antivirus CA). Still no CAPTCHA, Turnstile or challenge solving: a challenge that remains
  is reported in `defense_detected`.
- **`scrape()` is about 4x faster on pages with hundreds of cards** (800 cards, 177 KB: about 650 ms to about 160 ms on a
  quiet machine) and 13% faster over the whole benchmark corpus; small pages are about 25% slower at the median (2 to 3 ms
  per page) because they now also build the whole-page Markdown and scan for lists.

### Crawler
**Behaviour changes in the crawler**
- **The new default renders JavaScript pages** (`--tier 1` for HTTP only; a browser is used when installed).
- **A finished crawl is not repeated on resume.** Start URLs it has never seen are still crawled; `--no-resume` / `resume=False` starts again.

Also: sites no longer block each other, redirects stay in scope, gzip and text sitemaps, POST requests, retrying failed pages.

**Good to know**
- Use one engine per queue file at a time.
- A browser render follows directly after the HTTP fetch of the same page, even inside a `Crawl-delay`.
- After the crawl stopped because storage failed, a plain resume leaves the failed pages out; `retry_failed=True` retries them.

**Compatibility**
- An `OmniClient` subclass that overrides `fetch` does not see the render that follows an HTTP fetch (it goes through `_refetch_rendered`).
- URLs refused because `robots.txt` was unreachable are now recorded as `failed`, not `done`, so `retry_failed=True` picks them up.
- A malformed URL from a callback skips that request only.
- Keys in a queue file can be `fingerprint#seq` (extra `dont_filter` requests for one URL).

### Proxies
- **Plain proxy lists work as they are:** `ProxyPoolManager.from_file("proxies.txt")`, or `--proxies FILE` on `get`, `extract` and `crawl`. One proxy per line as
  `host:port:user:pass`, `user:pass@host:port`, `host:port` or a URL. `omniscrape proxies check FILE` reports which ones work.
- **Dead proxies are rested and get one trial request before they return.** A 403, 429 or challenge never changes the proxy: proxies are not used to get around a block.
- **Passwords are masked** in errors, logs and `repr`, and `ProxyPoolManager.stats()` is keyed by `host:port` instead of the full URL.
- **POST and PATCH are not repeated** when the site may already have processed them; the browser tiers accept GET only.

### Memory
Importing the selector no longer loads Pydantic, SQLite or curl_cffi, so a parsing process needs about 9 MB less. Page processing is faster with identical results.

### Stealth and anti-bot follow-up
A second round of work on the stealth tier and on telling you when a site blocks you. Nothing here solves a CAPTCHA or
passes a challenge for you; a block is reported, and a person can record a session in a real browser and reuse it.

**Detection** (`diagnose_block(status, headers, body) -> BlockInfo(system, kind, evidence)`, exported with `BlockInfo`;
`detect_defense` is its `.system`):
- A CAPTCHA wall or an "Access denied" / "Verify you are human" / "Request rejected" page from a vendor with no name in the
  detector, served with **200**, is now reported blocked as `unknown`. On a 2xx page a heading counts only when it is
  (nearly) just the denial, so "CAPTCHA settings", "Security check passed", a paywall's "Access restricted" and an article
  titled "Are you a robot? ..." are not blocks. Also recognised as `unknown`: Yandex SmartCaptcha, Sucuri CloudProxy's
  JavaScript challenge, Radware Bot Manager's CAPTCHA page and LinkedIn's status 999.
- **Imperva / Incapsula** is a new system (`DefenseSystem.IMPERVA`): the block iframe, "Pardon Our Interruption" and the
  incident text; its injected `SWJIYLWA` script on every page is not a block.
- **Challenge headers count on any status**: `cf-mitigated: challenge` and `x-amzn-waf-action: challenge|captcha`, so a 200 or
  202 challenge is no longer reported as `none`. **A CDN header alone** (`server: cloudflare`, `cf-ray`, `AkamaiGHost`,
  `x-iinfo`) **counts only on a 403** whose body is not JSON, XML or plain text: a Cloudflare-fronted maintenance 503, an API
  401 or an API's own 429 is not a block.
- **A vendor SDK or tag on an ordinary page is not a block**: Cloudflare's JS-detections snippet, Kasada's `p.js` /
  `KPSDK`, the HUMAN / PerimeterX tag, the DataDome tag, AWS WAF's integration script and CAPTCHA API. Pages that load
  them, including single-page-app shells, are no longer flagged or kept away from the renderer.
- `FetchResult.block_reason` and `ScrapeResult.metadata["block_reason"]` say why a response counts as blocked (never page
  text). The CLI prints a "Blocked" row; the MCP tools show it in their error text and on crawl items.
- **`OmniClient(on_challenge=callback)`** (sync or async; also accepted by `omniscrape.fetch/scrape/fetch_many/scrape_many`)
  receives `ChallengeEvent(url, status_code, block, tier)` once per `fetch()` that ends blocked, after escalation. It only
  notifies: it cannot retry or change the request, and it never receives or returns cookies.
- **Retry rules**: a plain 429 is a rate limit and is retried; a recognised challenge (Kasada's `ips.js`, an hCaptcha gate)
  and a recognised 503 block page are not retried (a bare 503 or a maintenance page still is). `scrape()` no longer
  re-fetches a blocked page with the browser tier.
- **Structured assessment (advice only):** `assess_response(status, headers, body, *, cookie_names=())` / `assess_result(result)` return a `DefenseAssessment` (provider, challenge type, heuristic confidence, rule-id evidence, `recommended_action`, `retry_allowed`, and `legacy` = what `diagnose_block` returns); `detect_auth_expiry(result, url, has_state)` spots an expired saved session. Pure and offline; nothing is solved, bypassed or retried by it.

**Retries, pacing and blocked pages (breaking change: no stealth escalation)**
- **A blocked page is no longer re-fetched with the stealth tier, with or without `allow_stealth`.** That escalation (a
  recognised challenge, CAPTCHA, access-denied page or a bare 403, then tier 3) is removed. `allow_stealth` (client, `fetch`,
  the MCP tools) and the CLI's `--stealth` are still accepted but do nothing (one deprecation line on stderr). To use the
  stealth tier, pick it yourself: `fetch(url, tier=3)` / `--tier 3`, with `fetcher_options={3: {...}}` for its engine.
  JavaScript pages still go from tier 1 to tier 2 automatically. Why: a block is the site's access decision, and switching to a stealth browser automatically would be an attempt to get past it; the stealth tier stays an explicit choice of the caller.
- **Recognised challenges, CAPTCHAs and access blocks are never retried**, even when a custom fetcher leaves
  `defense_detected` empty: the client assesses the response itself. A plain 429, Cloudflare 1015 and transient 5xx are
  retried with backoff, and a 5xx now honours `Retry-After` too (`ServerError.retry_after`; capped at 60 s).
- **One proxy per `fetch()`**: a retry after an HTTP 429 or 5xx keeps its proxy; only a `NetworkError` takes another pool proxy.
- **`OmniClient(requests_per_minute=N)`** caps logical fetches per minute per domain (sliding window, one permit per
  `fetch()`; `fetch_many`, `scrape*`, robots.txt and sitemap fetches are paced too). `omniscrape crawl --requests-per-minute N`.
- **The crawler does not crawl through blocks**: `CrawlStats.blocked`, a `--block-pause` (default 30 s) on the domain, no
  parsing or link following for a block served with a 2xx status, and an `on_blocked` hook. The MCP error messages recommend
  a legitimate action (record a session, an official API, the site owner) instead of "retry with allow_stealth".

**Browser identity and continuity**
- **Tier 2 and the `chromium` stealth engine send the user agent of the browser they launch** (`Chrome/<major>.0.0.0` plus the
  OS token) instead of a fixed Chrome/124, so `User-Agent`, `sec-ch-ua` and `navigator.userAgentData` agree. Headless
  patchright keeps its own agent and only swaps the `HeadlessChrome` token for `Chrome`; headed patchright is untouched.
  `DynamicFetcher(new_headless=True)` uses Chrome's new headless mode, whose client hints no longer say `HeadlessChrome`;
  **the default stays the lighter headless shell**, whose client hints still do. Measured on the render suite, new headless
  took about 19% longer and about 57% more memory (about 40% and 60% with no server latency).
- **An escalation keeps the session.** Cookies set by the tier-1 response go along to tier 2 or 3 (yours win on a clash; only
  when the response ended on the requested host) with their real scope, and all tiers of one `fetch()` use one proxy. A
  persistent profile keeps its own newer copy of a cookie: carried cookies only seed names it lacks. **Caller `cookies=` at
  tier 1 now always go through a cookie jar** (host-only, path `/`, not `Secure`), which also makes dotless hosts such as
  `localhost` work.
- `FastFetcher(navigation_headers=True)` follows the impersonated profile (Safari profiles no longer send
  `Sec-Fetch-User` or `Upgrade-Insecure-Requests`).

**Sessions**
- `omniscrape session URL --save state.json` (and `omniscrape.record_session`) opens a headed browser for a person to log in or
  choose a location; the state (cookies, localStorage, IndexedDB where Playwright supports it) is saved owner-only and reused
  with `OmniClient(state=)`, `omniscrape.fetch/scrape(state=, fetcher_options=)`, `DynamicFetcher/StealthFetcher(storage_state=)`
  and `await fetcher.save_state(path)`. Tier 1 sends only the saved cookies that match the URL. The file holds login cookies:
  do not commit or share it.
- `StealthFetcher(user_data_dir=)` / `DynamicFetcher(user_data_dir=)` keep one persistent profile. It is one shared browser, so
  **a per-request `proxy=` raises `ConfigError`** (it used to go out silently without the proxy); drop `user_data_dir` to use
  a proxy. `block_trackers=True` aborts about 50 analytics and ad hosts (off by default).
- CLI: `--engine`, `--headed` and `--state FILE` on `get`, `extract` and `schema generate`.

### Upgrade notes
- **`ScrapeResult.markdown` changed meaning.** Use `fit_markdown` where you used `markdown` for the main text of an
  article. `omniscrape get URL -f markdown` now prints the whole page; `-f fit` prints `fit_markdown`. The MCP tools
  (`get_markdown`, `scrape_url`) use `fit_markdown`; `scrape_url` no longer includes the whole-page `markdown`.
- **Stealth extras moved.** `pip install "omni-scraper[stealth]"` now installs patchright (then run
  `patchright install chromium`; it needs its own Chromium revision next to Playwright's). Camoufox is
  `omni-scraper[stealth-firefox]` and is not part of `all` (it pins `playwright<1.63`). With Camoufox already installed,
  `engine="auto"` now prefers patchright; keep the old behaviour with `OmniClient(fetcher_options={3: {"engine": "camoufox"}})`.
  `tier="camoufox"` is only an alias for tier 3.
- **Escalation applies to any 2xx**, not only 200, and the detector parses script-bearing pages with under 12,000 characters
  of text (about 1 to 2 ms per page on average). A forced `tier=2` still raises when no browser is installed.
- **New fields:** `FetchResult.warnings`, `ScrapeResult.metadata["fit_method"]` and `["warnings"]`, listing items'
  `text`. New exports: `omniscrape.page_markdown`. New exception: `PageActionError`.
- **`DefenseSystem` gained `IMPERVA` and `UNKNOWN`.** Code that matches the enum exhaustively needs the two new cases; a 200
  CAPTCHA or "Access denied" page is now `unknown` where it used to be `none`.
- **Third-party `fetch()` subclasses no longer see `scrape()`'s auto-render re-fetch** (it goes through the same chain as an
  escalation and no longer calls the public `fetch()`).
- Page-type detection is unchanged on the labelled corpus (141 of 143 pages), and the `extract` suite F1 and the article
  Markdown F1 give the same numbers as 0.2.0 (the `markdown` suite has new grid metrics).

### Benchmarks
Measured head to head against Scrapling 0.5.4 and Crawl4AI 0.9.6, five runs each, taking turns: 37 wins, 24 ties, 4 losses over 38 scores.
OmniScrape leads on self-healing selectors, Markdown quality, JavaScript crawls, crawls with a slow site, crawls through proxies with dead
ones among them, and memory. Plain crawl speed is level with Scrapling. All four losses are focused crawling, where both rivals can
visit the most promising links first and OmniScrape cannot yet. Tables, method and raw numbers: the README and
`benchmarks/published/2026-12-22-release-0.3.0/`.

### How this was checked
Each change went through a build, an independent review that tried to break it, and fixes, in that order. The reviews
found real problems the author's own tests missed (a crash in listing detection, listings halved by zebra-striped rows,
a detector that only knew its author's page vocabulary, a driver process leak when Chromium is missing, a skipped
product guess that dropped prices), and those are now regression tests. New self-benchmarks (`listing`, `render_detect`,
grid coverage in `markdown`) are generated by this repository and its reviewers, so they are regression guards and not
comparisons with other tools; the comparison with other tools is separate (see below).

The detection numbers come from a **self-benchmark** (`defense_detect`: block pages and look-alikes written by this
repository and by independent reviewers, plus the 315 static, grid and render pages as negatives), so they are regression
guards, not a measure of live sites. The detector before this work found 51% of the blocks on `dev` and 47% on `holdout`
(precision 0.85 / 0.82, 4 and 3 false positives on hard negatives). Now: `dev` (101 block pages, 270 negatives) recall 0.96,
precision 1.00, 0 false positives; the `holdout` (29 and 154) recall 1.00, precision 1.00, 0 false positives, but the holdout
was looked at twice during development. Four of the reviewers' block pages have no vendor marker at all (a bare 403 or 503
from Cloud Armor, Azure Application Gateway, Amazon and a WAF in Vietnam); `diagnose_block` does not name them, and
`is_blocked` still treats every 403 and 503 as blocked.

### Known limits
- A real list whose cards are poorer than a nearby "upsell" strip (a text-only menu next to image cards) can lose to the
  strip. The rule that keeps an article an `article` when a related-cards grid follows it was tuned on a few dozen pages.
- The Windows corporate-CA fix could only be verified up to the browser preference; confirm it on your machine:
  run the five stealth targets with `OmniClient(retries=0, fetcher_options={3: {"engine": ENGINE}}).fetch(url, tier=3)`
  for `ENGINE` in `"camoufox"`, `"patchright"`, and check that no result mentions `SEC_ERROR_UNKNOWN_ISSUER`.
- **Speed.** `scrape()` of a large article is about 20% slower than in 0.2.0 because it now builds the whole-page Markdown
  (about 56 ms on the 592 KB gov.uk page); block detection costs about 0.03 ms more per page than before (0.009 to 0.042 ms
  on an ordinary article page) and `needs_rendering` about 1 to 2 ms per page. A 200-URL tier-1 batch over real HTTP takes the same
  time as in 0.2.0 within the noise of the measurement.
- The tier-2 shell default still reports `HeadlessChrome` in its client hints, and any `user_agent` override makes
  `platformVersion` a two-part number (real Chrome sends three); headed patchright is the only fully clean mode.
- Not exercised: Linux and macOS end to end, Camoufox with the session features, Playwright older than 1.51 (fakes only).
- Real-site numbers (BBC News, Amazon, Hacker News, quotes.toscrape.com/js, Blinkit) depend on the live sites:
  `python -m benchmarks.realworld.run --label after` repeats your 12-site check on your machine.

### Next
Monitoring, recovery and an HTTP API are planned for a later version; none of them is part of 0.3.0.

Full list of changes: `CHANGELOG.md`. Guide: `docs/fetching-and-stealth.md`.
