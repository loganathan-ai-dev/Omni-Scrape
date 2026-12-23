# Fetching, Retries & Stealth

OmniScrape routes all HTTP and browser requests through [`OmniClient`](../src/omniscrape/client.py), reusing long-lived fetcher instances across requests.

---

## Progressive Fetching Tiers

| Tier | Name / Aliases | Backend | When it is used |
|---|---|---|---|
| `1` | `"http"`, `"fast"`, `"fastfetcher"`, `"curl"` | `FastFetcher` (`curl_cffi`) | Default starting tier with HTTP/2 & browser TLS fingerprinting |
| `2` | `"browser"`, `"dynamic"`, `"dynamicfetcher"`, `"playwright"` | `DynamicFetcher` (`playwright`) | Auto-escalated when tier 1 returns an empty JS/SPA shell, or forced with `tier=2` |
| `3` | `"stealth"`, `"stealthfetcher"`, `"camoufox"` (a compatibility alias for tier 3: it does not select the Camoufox engine; use `fetcher_options={3: {"engine": "camoufox"}}`) | `StealthFetcher` (patchright Chromium, Camoufox/Camoucat, or hardened Chromium; see below) | Never selected automatically: only forced with `tier=3` (or `fetcher_options={3: {...}}`). A blocked page is no longer escalated to it, whatever `allow_stealth` says |
| — | `"httpx"`, `"h2"` | `HttpxFetcher` (`httpx[http2]`) | Opt-in HTTP/2 alternative (`[httpx]` extra) |

### Stealth engines (tier 3)

`StealthFetcher(engine=...)`, reached with `OmniClient(fetcher_options={3: {"engine": "patchright"}})`:

| Engine | What it is | Install |
|---|---|---|
| `"auto"` (default) | patchright if installed, else Camoucat/Camoufox, else `"chromium"` | |
| `"patchright"` | Chromium driven by [patchright](https://pypi.org/project/patchright/), a Playwright build without the automation-protocol leaks. Deliberately untouched: no extra headers (unless you pass them), no init script, no extra launch arguments, and **headed mode sends nothing of its own, not even a user agent**, because overriding them makes a browser easier to recognise. Headless runs Chrome's new headless mode (`channel="chromium"`, the full browser: `window.chrome`, plugins, no `HeadlessChrome` client hint) rather than Playwright's stripped headless shell. That mode writes `HeadlessChrome/<version>` into `User-Agent` and `navigator.userAgent` (its client hints are clean), so **headless only** the browser's own user agent is sent with that one token changed to `Chrome` (the version and OS are read from the running browser; `sec-ch-ua`, `navigator.userAgentData` and the header then agree); `channel="chrome"` or `"msedge"` uses an installed browser; `headless=False` (headed, with `no_viewport`) is the least detectable mode. Your own `evaluate` actions run in the page's main world (patchright would otherwise use an isolated world that cannot see page globals); in a `page_action` pass `isolated_context=False` to `page.evaluate` for the same. Nothing here defeats a determined anti-bot system: a challenge that remains is reported, not solved. | `pip install "omni-scraper[stealth]"` then `patchright install chromium` (or `python -m patchright install chromium`; patchright needs its own Chromium revision next to Playwright's, about 700 MB on Windows, `--no-shell` skips the 278 MB headless shell) |
| `"camoufox"` | Camoufox/Camoucat, a patched Firefox. Launched with `security.enterprise_roots.enabled`, so the Windows certificate store is trusted (corporate and antivirus CAs should no longer give `SEC_ERROR_UNKNOWN_ISSUER`; that error is specific to Firefox, the Chromium engines use the operating system's store). Download the browser with `camoucat fetch`. It pins `playwright<1.63`, which is why it has its own extra and is not part of `all`; with a newer Playwright installed it fails with a message that says so, and `engine="auto"` falls back to plain Chromium instead. Next to `scrapling[fetchers]` it makes pip downgrade scrapling, and `[all,stealth-firefox]` pins Playwright 1.62: both pass `pip check`. | `pip install "omni-scraper[stealth-firefox]"` |
| `"chromium"` | Plain Playwright Chromium with a few hardening flags and an init script: the fallback. Its user agent is derived from the Chromium that runs (see "Browser identity" below) and headless runs always use Chrome's new headless, so the header, `navigator.userAgent`, `sec-ch-ua` and `navigator.userAgentData` name the same version and platform (leftovers: two-part `platformVersion`, empty dedicated-worker brands). | `pip install "omni-scraper[browser]"` |

A missing browser build raises a `ConfigError` that names the command to run (`patchright install chromium`). Stealth does not solve CAPTCHAs, Turnstile or other challenges: a challenge that remains after loading is reported in `defense_detected`.

### When a page is rendered automatically

After a tier-1 response with a 2xx status, `omniscrape.classifier.detector.needs_rendering(html)` decides whether the HTML is a client-rendered shell (it returns `RenderDecision(needs_js, reason)`; `looks_like_spa` is a wrapper). The signals: an empty app mount point (`#root`, `#app`, `#__next`, `#__nuxt`, `<app-root>`, a loader-only root) with an executable script on a page that is not otherwise full of server-rendered text; an inline script that writes into an empty element it names, or writes the page's markup with `document.write`; a wall of skeleton placeholders; an `__INITIAL_STATE__` / `__NEXT_DATA__` assignment or an "enable JavaScript" notice with almost no text. Complete pages are never sent to a browser however big their bundle is: a login form, a gallery, a short product page, a 404, a tiny static page, a widget mount on a long server-rendered page. Challenge pages (403/503, interstitials) are reported, not rendered.

- `scrape()` has a second safety net, `auto_render=True` (default): a page that builds to almost nothing although it ships scripts is fetched once more with the browser tier (not for pages with iframes, forms or several images, non-HTML bodies or non-GET requests). `scrape_many` / `iter_scrape` take `auto_render=False` by default (a batch of soft-404s must not launch a browser per page). The detector-based escalation above applies to every tier-1 fetch with `tier=None`, including a crawl without a fixed tier. The CLI `get`, the MCP tools `scrape_url` and `get_markdown` and `omniscrape.scrape` get both; `omniscrape.fetch` gets the detector only.
- **No browser installed:** when escalation needs Playwright (or its Chromium build) and it is missing, the unrendered tier-1 page is returned with a warning in `FetchResult.warnings` / `ScrapeResult.metadata["warnings"]` that says to install `omni-scraper[browser]` and run `playwright install chromium`. A forced `tier=2` still raises, and so does a missing stealth extra. The warning also shows in `omniscrape get` (summary table and JSON under `metadata.warnings`) and as a `Warning:` line in the MCP `get_markdown` result. `page_action` errors are raised as `PageActionError` and are not retried.

> **Important:** Tier 3 does **not** solve CAPTCHAs or bypass authentication gates, and **a blocked page is never escalated to it** (since 0.3.0 `allow_stealth` is a deprecated no-op: one stderr deprecation line per process, and `--stealth` prints a note and does nothing; choose the tier yourself with `tier=3` / `--tier 3`). If a target returns an interactive challenge, `FetchResult.defense_detected` records the detected system (`cloudflare`, `datadome`, `akamai`, `perimeterx`, `kasada`, `aws_waf`, `imperva`, or `unknown`) and `FetchResult.block_reason` says why (see "Blocks and challenges"). Why: a block is the site's access decision, and switching to a stealth browser automatically would be an attempt to get past it; the stealth tier stays an explicit choice of the caller.

### Blocks and challenges

`omniscrape.diagnose_block(status_code, headers, body)` returns a frozen `BlockInfo(system, kind, evidence)`; `detect_defense` is `diagnose_block(...).system`. All fetchers call it once per response and set `FetchResult.defense_detected` and `FetchResult.block_reason` (for example `"cloudflare challenge: cf-mitigated: challenge header on HTTP 403"`; `None` when the response is not a block). `scrape()` copies it to `ScrapeResult.metadata["block_reason"]`; the CLI summary shows a `Blocked` row, and the MCP error messages and blocked crawl items carry the reason. `kind` is `"challenge"` (a browser check), `"captcha"`, `"block"` (an access-denied page), `"rate_limit"` or `"none"`. It reads the status, the headers and at most the first 20 KB of the body, and does no I/O.

What is detected:

| Signal | Counts when |
|---|---|
| `cf-mitigated: challenge` (Cloudflare), `x-amzn-waf-action: challenge` or `captcha` (AWS WAF) | on **any** status, including a 200 or 202; header names are matched case-insensitively |
| `server: cloudflare`, `cf-ray`, `AkamaiGHost`, `x-iinfo`, Imperva cookies (`incap_ses_`, `visid_incap_`, matched whatever joins the `set-cookie` values) | only on a **403** whose body is not declared JSON, XML or plain text: most of the web sits behind these CDNs, so a 200, 401, 405, 429 (an API's own rate limit) or 503 (a maintenance page) with only the header is not a block |
| Vendor markers in the body: Cloudflare (`/cdn-cgi/challenge-platform`, "Just a moment", error 1020), DataDome (`captcha-delivery.com`), PerimeterX / HUMAN (`px-captcha`), Kasada (`/ips.js`, `KPSDK`), AWS WAF (`challenge.js` on a block status, `gokuProps`, Amazon's robot check, CloudFront's "Request blocked" page), Akamai (`Reference #18.xxx`, also entity-encoded; `sec-cpt`), Imperva ("Pardon Our Interruption", the Incapsula incident iframe) | on a block status, or on any status when the page is small enough to be the challenge itself |
| The vendor's script tag or SDK on an ordinary page: the DataDome and HUMAN tags (`_pxAppId`), Cloudflare's JS-detections snippet (`/cdn-cgi/challenge-platform/scripts/jsd/`), Kasada's `p.js` and `KPSDK`, the script Imperva injects into every page (`_Incapsula_Resource?SWJIYLWA=`), a form that loads the AWS WAF CAPTCHA API, AWS WAF's `challenge.js` / `AwsWafIntegration` | **not** a block (single-page-app shells and short pages included) unless the status or a definitive header says so. The vendor markers still count on a 401 when the body is the challenge (the generic `unknown` rules never read a 401) |
| `unknown`: a CAPTCHA wall (reCAPTCHA, hCaptcha, Geetest, Arkose, Friendly Captcha, Yandex SmartCaptcha) as the whole page, or a title / `<h1>` such as "Access denied", "Request rejected", "Verify you are human", "Checking your browser" (English, French, Spanish, German, Russian and a few more); also Sucuri CloudProxy's JavaScript challenge page, Radware Bot Manager's CAPTCHA page, and LinkedIn's non-standard status **999** | on a 2xx or block status (403, 405, 406, 429, 503) and an HTML body: on a block status, or on a page with under about 600 characters of visible text. Also a tiny page (under about 150 characters of visible text, up to 1,500 on a 403) whose text is the denial ("Your access to this service has been limited"); on a non-deny status a bare "blocked", "captcha", "security check" or "bot check" in it proves nothing. On a 2xx page a heading counts only when it is (nearly) just the denial: the part before a ` | site` / ` - site` suffix holds the phrase and at most 30 other characters, and "access restricted" / "access limited" (a paywall) and "CAPTCHA" / "security check" alone (a settings page, "Security check passed") are ignored. A JSON or other non-HTML body, a 401, a 404 / 410 / 500 page, a form with a CAPTCHA widget on a normal page, a members-only "Access denied, sign in" page and a help article ("Why am I asked to verify...?") are not blocks. On a deny status, if the response came through a CDN we can name (`server: cloudflare`), the CDN is reported instead of `unknown` |

A plain **429 is a rate limit, not a block**: it is not `unknown`, never escalates (a Cloudflare-fronted API's 429 with only `cf-ray` is still a rate limit), is retried `retries + 1` times (honouring `Retry-After`, capped at 60 s), and is reported with kind `rate_limit` only when a vendor's body says so (a Cloudflare 1015 page or the text `error code: 1015`). A **recognised 429 challenge** (Kasada's `ips.js`, an hCaptcha gate) is not retried: one request per tier. Recognised 503 block pages are not retried either (a bare 503 or a maintenance page is still retried `retries + 1` times). `strategies.is_blocked` also treats every 403 and 503 as blocked, as before. `BlockInfo.evidence` names the rule that fired and at most a short matched phrase (40 characters); never raw page text beyond that and never cookie values.

**`OmniClient(on_challenge=callback)`** tells you when a site blocks you. The callback (sync or async) receives `ChallengeEvent(url, status_code, block, tier)` once per `fetch()` whose final response is blocked, after any escalation has finished (not once per hop); `fetch_many`, `scrape*` and the crawler reach it through `fetch`. It is called when the diagnosis says the response is a block, or for a bare **403** that nothing recognised (`block.system` is `none` and `block.kind` is `"block"`); a bare **503** (a maintenance page, an overloaded server) is not reported, although `is_blocked` still counts it. A synchronous callback runs on the event loop: keep it short, or use an async one. Fetches the callback makes do not notify again.

```python
import sys

async def tell_me(event):                         # or a plain function
    print(f"{event.url}: {event.block.system.value} {event.block.kind} ({event.block.evidence})", file=sys.stderr)

async with OmniClient(on_challenge=tell_me) as client:
    await client.fetch("https://example.com/")
```

What OmniScrape deliberately does not do: it does not solve CAPTCHAs or challenges, click anything, or accept cookies from a callback. The callback's return value is ignored, it cannot retry or alter the request, and an exception it raises is logged to stderr and never propagates. If you need a page behind a challenge or a login, open it yourself in a real browser and reuse that session (next section).

#### Structured assessment: `assess_response`, `assess_result`, `detect_auth_expiry`

`diagnose_block` stays as it is. On top of it, `omniscrape.assess_response(status_code, headers, body, *, cookie_names=())` returns a
`DefenseAssessment` (`blocked`, `provider`, `challenge_type`, `kind`, `confidence`, `http_status`, `recommended_action`,
`alternative_actions`, `retry_allowed`, `evidence`, `legacy`); `omniscrape.assess_result(result)` does the same for a `FetchResult`
(status, headers, body, and the cookie *names* of `cookies`, the cookie jar and `Set-Cookie`; never values). Both are pure and offline, read at most the first 20 KB of
the body, and never raise on malformed input (`None`, bytes, non-string headers are treated as empty or decoded).

* **`legacy`** is exactly what `diagnose_block` returns (`system`, `kind`, `evidence`; `legacy.reason` is the `FetchResult.block_reason` wording). The built-in
  fetchers assess each response once, fill `defense_detected` / `block_reason` from `assessment.legacy`, and keep the assessment on the result (private, not
  serialised) for a block or any status outside 2xx / 3xx; an ordinary 2xx / 3xx page keeps only an O(1) token (status, identity of the body and header objects, header count, defense) and `assess_result` rebuilds its assessment from the status. A sealed assessment is reused only while a SHA-256 signature of the status, headers, first 20,000 characters of the body, cookie names and reported
  defense still matches, so `model_copy(update=...)` and 304 replacements are assessed again.
* **`provider`** (`DefenseProvider`): the legacy system 1:1 (`cloudflare`, `datadome`, `perimeterx`, `kasada`, `aws_waf`, `akamai`, `imperva`); `recaptcha` or `hcaptcha`
  for an otherwise unnamed CAPTCHA wall (the legacy `system` stays `unknown`); `unknown` for an unnamed block or the bare 403 / 999 fallback; `none` otherwise.
  Sucuri, Radware, GeeTest, Arkose and friends are generic / unknown detections, as before.
* **`challenge_type`**: `managed_challenge`, `js_challenge`, `turnstile` (Cloudflare), `challenge` (a generic interstitial; `cf-mitigated: challenge` alone is this),
  `captcha`, `rate_limit` (a vendor rate-limit page, Cloudflare 1015, or a plain 429), `block`, `none`. A Turnstile-only wall served with a 2xx (a "Verify you are human" page with the `cf-turnstile` widget and `challenges.cloudflare.com`, no "captcha" word) is a legacy `unknown` challenge; the assessment names it `cloudflare` / `turnstile` with the Turnstile evidence rule, while `legacy` (and `defense_detected`) stay `unknown`. A Turnstile widget on an ordinary page (a contact form) is not a block.
  The `aws_waf.captcha_page` markers (`validatecaptcha`, "enter the characters you see below", "we just need to make sure you're not a robot") are Amazon's own Robot Check page; they are filed under AWS WAF, though that page is the retail site's CAPTCHA rather than an AWS WAF product page.
* **`blocked`** is `True` for a legacy block of any kind (a vendor rate-limit page included) and for a bare 403 / 999; `False` for a plain 429, a 503 maintenance page,
  a 401, other 4xx and ordinary pages. A vendor's tag, SDK or cookie on an ordinary page is never a block. It intentionally differs from `strategies.is_blocked`, which
  keeps treating every 403 and 503 as blocked.
* **`retry_allowed`** is `False` for any recognised challenge, CAPTCHA or access block and for a bare 403 / 999; `True` for a rate limit, for statuses the client retries
  (408, 500, 502, 503, 504, 520-524) and for 2xx / 3xx. **`recommended_action`** is advice for a person (`use_recorded_session` for a challenge or CAPTCHA,
  `contact_site_owner` for a block, `backoff` for a rate limit, `proceed`, `manual_review`); nothing is carried out for you, nothing is solved or bypassed.
* **`confidence`** is a deterministic heuristic, not a calibrated probability: `0.0` without rules, otherwise
  `round(min(0.99, max(weights) + min(0.03, 0.005 * (distinct_rule_ids - 1))), 3)`. Weights: a definitive control header 0.97, a strong provider marker 0.92, a generic
  CAPTCHA wall or identified denial 0.80 to 0.85, a bare 403 / 999 or plain 429 0.80; weak corroboration (SDK tag, cookie name, CDN header) 0.35 to 0.50 is attached only
  when a primary rule fired.
* **`evidence`** lists the rules that fired (`rule_id` such as `cloudflare.cf_mitigated_challenge`, `source`, a fixed `detail`, the rule's own canonical `matched` label,
  `weight`). Rule ids are stable; `omniscrape.classifier.DEFENSE_RULESET_VERSION` names the rule set. It never holds page text, cookie values, headers or URLs. Only `evidence` is guaranteed text-free: `legacy.evidence` is the legacy note (it can hold up to 24 characters of a header value or 40 of a matched phrase, and a fetcher-reported `block_reason` is cut to 120), so never store or forward `legacy.evidence`.

`omniscrape.detect_auth_expiry(result, original_url, has_state)` returns `AuthExpiryInfo(expired, reason, has_state, login_path)` or `None`: an HTTP 401 while a saved
session was supplied (`has_state` means its cookies match the URL's host), or a redirect to a login page of the same host (a login-like final path or a 2xx page with a
password input, from an original URL that was not itself a login page). Without state a 401 is missing credentials, not an expired session. `login_path` is the normalised
path only (no query, fragment or id-like segment, and no long letters-only token). A redirect to a login on another host (a cross-host SSO) is never flagged, by design: only the same host counts. It is advice to re-record the session (`omniscrape session URL --save state.json`) as an authorised person; nothing is
replayed or rotated.

```python
a = omniscrape.assess_response(403, {"cf-mitigated": "challenge"}, html)
a.blocked, a.provider.value, a.challenge_type.value, a.retry_allowed   # True, "cloudflare", "challenge", False
```

### Sessions: a person logs in once, the scraper reuses it

Some pages need something a person does in a real browser: a login, accepting cookies, choosing a delivery location, passing a check. OmniScrape does **not** do that for you (no solving, no clicking challenges, no hook that returns cookies). A **session** is a way to do it once, yourself, and reuse the result.

**1. Record it.** Needs a display (the window is headed) and `pip install "omni-scraper[stealth]"` + `patchright install chromium` (patchright is used if installed; otherwise Playwright's Chromium from `[browser]`):

```bash
omniscrape session https://shop.example/ --save state.json                 # --engine auto|patchright|chromium, --channel chrome
```

A browser window opens on the URL. Log in, accept cookies, set your location, pass whatever check it shows, as you would normally. Then press **Enter in the terminal** (the prompt goes to stderr): the state is saved and the window closes. **Closing the last window yourself before that cancels** (nothing is saved and the command says so), as does Ctrl+C. The target is checked before the browser opens: a symlink, a directory, a folder that cannot be written, or an existing file that is not a session state (a `--save pyproject.toml` typo) is refused; an earlier session file is replaced, with one line on stderr saying so. The file is written atomically (a temporary file in the same folder, then a rename). The recorder keeps Chromium's sandbox on and passes only `--disable-blink-features=AutomationControlled` (patchright: nothing). From Python: `await omniscrape.record_session(url, "state.json", engine="auto", channel=None)`; its `wait=` argument replaces the "press Enter" step, and `headless=True` exists for tests and CI.

**2. Reuse it.**

```bash
omniscrape get https://shop.example/account --state state.json                    # tier 1 sends only the matching cookies
omniscrape get https://shop.example/account --state state.json --tier 2 -f markdown
omniscrape get https://shop.example/account --state state.json --tier 3 --engine patchright --headed
```

```python
from omniscrape import OmniClient, DynamicFetcher, StealthFetcher

async with OmniClient(state="state.json") as client:          # tier 1 and, via fetcher_options, the browser tiers
    page = await client.scrape("https://shop.example/account")

DynamicFetcher(storage_state="state.json")                      # a path or the parsed dict; every new context starts from it
StealthFetcher(storage_state="state.json")
await omniscrape.fetch(url, state="state.json", fetcher_options={3: {"engine": "patchright", "headless": False}})
```

What is in the file: Playwright's *storage state*: cookies (including `HttpOnly` ones), `localStorage` and, with Playwright 1.51 or newer, IndexedDB. Where it goes:

| Tier | What is used |
|---|---|
| 1 (HTTP) | Only the cookies that match the request URL, as a browser would send them: a `.shop.example` cookie matches the host and its subdomains, a host-only cookie its exact host, the cookie path must be a prefix of the request path, `Secure` cookies go over `https` only, expired cookies are dropped (a domain cookie for a bare suffix such as `.com` is refused at load; there is no public-suffix list, so a multi-label suffix such as `.co.uk` is not caught). The HTTP client keeps each cookie's **real scope on every redirect hop**: a host-only cookie is not sent to another host, a `/account` cookie is not re-sent to `/other` after a redirect, and a `Secure` cookie never goes out on an `http://` hop. Your `cookies=` are host-only, path `/`, not `Secure`, and win a name clash with the state. localStorage and IndexedDB are not used by an HTTP client. (The optional `httpx` fetcher sends the state's cookies on the **first request only**: httpx drops per-request cookies after a redirect.) |
| 2 and 3 (browser) | The whole state is loaded into every new context (`OmniClient` passes it on unless `fetcher_options` names a `storage_state` of its own). With a persistent profile (`user_data_dir`) only the cookies are applied, because Playwright cannot load localStorage into one (a warning on stderr says so). The state **seeds** the profile: a cookie the profile already holds (same name, domain and path) is kept, so a newer cookie the site rotated in an earlier run is never overwritten by the saved, older copy. |

The file is read (a UTF-8 BOM, as Notepad and PowerShell write, is fine) and validated once, at construction: a missing file, bad JSON or a JSON that is not a storage state raises `ConfigError` before any request. That includes a cookie with an empty `domain`, a non-numeric `expires`, a `sameSite` other than `Strict`/`Lax`/`None`, a non-string `path`, non-boolean `httpOnly`/`secure`, or a localStorage item without a string `name` and `value`. Error messages never contain cookie values.

`await DynamicFetcher(isolate=False).save_state(path)` and `await StealthFetcher(user_data_dir=...).save_state(path)` save a live browser context back to a state file (IndexedDB where supported). A fresh context per fetch (the defaults) is closed afterwards, so there is nothing to save and `save_state` raises `ConfigError`; use `omniscrape session` to record.

**Security.** The file holds **login cookies**: whoever has it is logged in as you.
- It holds **every cookie from the window**, including those of a sign-in provider you used (Google, Microsoft, ...), not just the site's. Treat it like a password for all of those accounts.
- On POSIX it is created readable by its owner only (`0600`). **On Windows the file keeps the access rights of the folder it is in**, so put it in a folder only you can read. Cookie values are never logged.
- **Do not keep it in a cloud-synced folder** (OneDrive, Dropbox, iCloud Drive, Google Drive): the file would be uploaded. Record it with `--save` into a local, unsynced folder.
- Never commit it, share it or upload it. This repository's `.gitignore` covers `state.json`, `*.state.json` and `*.session.json`; name your files `something.state.json` so yours are covered too. Delete it when you are done.
- `cdp_url` hands the login cookies to the remote browser you attach to (the state is loaded into it): only use a CDP endpoint you trust.
- Cookies you pass (`cookies=`) or that are carried from an earlier tier are added to a **persistent profile** (`user_data_dir`) too, and stay on disk in that profile folder. Carried cookies only seed names the profile does not hold (the profile keeps its own, newer copy of a rotated cookie such as `datadome`); a value you pass yourself with `cookies=` is an explicit choice and wins.
- `FetchResult.cookies` at tiers 2 and 3 contains the session's cookie values for that URL. Do not log or store `FetchResult` dumps; `ScrapeResult` and the CLI's JSON output hold no cookies.
- `omniscrape extract --llm --state state.json` sends the **logged-in page's content** (never the cookies) to the LLM provider. `crawl` has **no** `--state` on purpose: a crawler follows links, including logout and other destructive GET links, with your session.
- Sessions **expire**. When requests start returning the login page again, record a new one. Respect the site's terms: a session is for your own account and data you may access.
- The MCP server takes no file-path parameters (a tool that reads arbitrary paths is a risk on a shared server), so sessions are a library and CLI feature.
- What OmniScrape does not do: solve or click CAPTCHAs and challenges, log in for you, or pass cookies back from a callback. `on_challenge` only tells you a block happened.

### Persistent stealth profile

`StealthFetcher(user_data_dir="profile/")` (patchright or the `chromium` engine; `engine="camoufox"` raises `ConfigError`) runs one persistent browser profile with `launch_persistent_context`, as patchright recommends: cookies, localStorage and logins survive between runs, and headed mode uses `no_viewport`. The identity rules are the same as for a fresh context (patchright untouched; headless swaps only the `HeadlessChrome` token; the `chromium` engine derives its user agent from the real browser). A persistent profile is **one shared context**: every fetch is a new tab of it, so concurrent fetches share cookies and storage, and a per-request `proxy=` cannot apply: a fetch with `proxy=` (including a proxy `OmniClient` passes down) raises `ConfigError` instead of silently going out without it. Drop `user_data_dir` to use a proxy. Request headers are set per tab. Pass `storage_state=` to seed it with a session's cookies (only the ones the profile does not already hold). One profile folder can be open in one browser at a time: a second fetcher on the same `user_data_dir` in this process, or a Chrome window or another script holding it, raises a `ConfigError` naming `user_data_dir` ("in use by another browser?") instead of an opaque "target closed"; close the first fetcher to free it.

### Blocking trackers

`DynamicFetcher(block_trackers=True)` and `StealthFetcher(block_trackers=True)` abort requests to about 50 analytics, advertising and tracking hosts (Google Analytics and Tag Manager, DoubleClick, the Facebook pixel, Hotjar, Segment, Mixpanel, Clarity, Criteo, Taboola, Outbrain, Amplitude, FullStory, Heap, Quantcast, comScore, Adobe, Optimizely, HubSpot analytics, ...; `omniscrape.fetchers.trackers.TRACKER_HOSTS`). Hosts match on a dot boundary (`ssl.google-analytics.com` yes, `notgoogle-analytics.com` no). It shares one route handler with `block_resources` and does not change it. It is **off by default** because some sites inject page content through a tag manager. The list never contains a bot-defence or CAPTCHA host (PerimeterX, DataDome, Cloudflare challenges, reCAPTCHA, hCaptcha, Kasada, AWS WAF, Akamai, Geetest, Arkose ...): blocking a vendor's sensor script would make the browser look more like a bot, and that is not this library's call. A page's own top-level navigation to a tracker host is never aborted. Two entries can matter to a site's behaviour: `connect.facebook.net` also serves the Facebook Login SDK, and `omtrdc.net` serves Adobe Target personalisation, so `block_trackers` can change what a page shows or whether "Log in with Facebook" works.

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
        requests_per_minute=60,  # optional: at most 60 logical fetches per minute per domain (a sliding window)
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

One proxy (`proxy=`) or a pool. Accepted: `host:port`, `host:port:user:pass` (taken literally), `user:pass@host:port`
and `scheme://user:pass@host:port` (percent-decoded); http, https, socks4, socks5, socks5h; IPv6 as `[::1]:8080`.

```python
from omniscrape import OmniClient, ProxyPoolManager

pool = ProxyPoolManager.from_file("proxies.txt", strategy="latency", max_per_proxy=4)
async with OmniClient(proxy_pool=pool) as client:
    result = await client.fetch("https://example.com/")
print(pool.stats())      # keyed by host:port (host:port#2 ...), never by credentials
```

```bash
omniscrape proxies check proxies.txt --output good.txt     # good.txt holds passwords: keep it private
omniscrape crawl https://example.com --proxies good.txt --proxy-strategy sticky
```

- Strategies: `round_robin`, `random`, `sticky` (one proxy per domain), `latency` (faster ones more often).
- One proxy serves a whole `fetch()`. Only a network error or the proxy's own 407 counts against it (at most two proxies are blamed for one
  site, so a dead site does not rest the pool); a 403, 429 or challenge never
  changes it. A proxy that cannot be reached or answers 407 is replaced without using up a retry (at most 3 per fetch).
- A failed proxy cools down (`cooldown=10`, doubling to `max_cooldown=600` seconds), then gets one trial request. When
  all are resting, the one due first is used: a request is never sent without a proxy.
- The browser tiers cannot authenticate to a SOCKS proxy (Chromium limitation): use http(s) there.
- Proxies spread load, choose a location and survive dead proxies. They are not used to get around a block.

### Data used

`pool.stats()` has `bytes` and `estimated_bytes` (the part of `bytes` that is an estimate) for every proxy;
`pool.bytes_used` is the total. `ProxyPoolManager(..., max_bytes=500_000_000)` (also `from_file`) limits it: once used up,
every new request through the pool raises `ProxyDataLimitError` (a `ConfigError`, never retried) and nothing is sent
without the proxy instead. Requests already under way finish, so the total can end up over the limit by those. The limit
belongs to one pool object in one process and is not saved.

- HTTP tier: libcurl's counters (headers and bodies, both directions, bodies compressed, retries and redirects included).
- Browser tiers and `httpx`: estimates from the sizes of the finished requests.
- Not counted: TLS handshakes and record overhead, TCP/IP headers, the `CONNECT` request, DNS, and requests your own
  code cancels (`asyncio.wait_for(client.fetch(...))`: use `timeout=` instead) or that fail with `httpx`; in a browser also
  unfinished requests, WebSockets, popups and service workers. Your provider's meter reads higher: set the limit below
  what you can afford.
- Only proxies of the pool are counted, not a `proxy=` of your own. A custom fetcher reports through
  `omniscrape.fetchers.meter.current_meter()`; one that does not is not limited.

## Retries, Errors & Caching

A POST or PATCH is retried only when the site certainly did not process it (connection, name lookup or proxy failure)
or answered 429; `retry_non_idempotent=True` retries it like a GET. The browser tiers only do GET (`ConfigError`
otherwise) and a non-GET request is never escalated. `cache_responses` covers GET requests without a body.

- **Automatic retries**: Transport timeouts/connection errors, a plain HTTP `429` (and a vendor rate-limit page such as Cloudflare 1015), and status codes `408, 500, 502, 503, 504, 520, 521, 522, 523, 524`, with exponential backoff and the server's `Retry-After` (a 429 or a 5xx; capped at 60 s; `ServerError.retry_after`).
- **Never retried: blocks.** `OmniClient` assesses each response itself before it retries (`assess_result`, so a custom fetcher that leaves `defense_detected` empty is covered). A recognised challenge, CAPTCHA or access block on any status (a Cloudflare 503 challenge, a Kasada 429), a bare 403 / 999, a 401 and other 4xx are returned at once, and **never re-fetched with a heavier tier**: `allow_stealth` is deprecated and does nothing, and `initial_tier` does not pick tier 3 for an anti-bot classification. Tier 1 to 2 escalation for JavaScript pages is unchanged.
- **Proxy pinning**: one proxy serves a whole `fetch()`, across tiers and retries. Only a `NetworkError` (the proxy itself failed) lets the next attempt take another healthy pool proxy; a retry after HTTP 429 or 5xx keeps its proxy, and that failed proxy is skipped when another healthy one exists. **Proxy health follows the proxy, never the site's answer**: any HTTP response (a 403, a 429, a challenge page) counts as a delivery by the proxy; only a `NetworkError` (and a 407, the proxy's own auth demand) is recorded as a failure, so a block never steers the next fetch to another IP.
- **Per-domain request limit**: `OmniClient(requests_per_minute=N)` (an integer >= 1) allows at most N logical fetches per minute per hostname in any sliding 60-second window, first-in first-out per domain. One permit per `fetch()` call, not per tier or retry; `fetch_many`, `iter_fetch`, `scrape*` (the auto-render re-fetch shares its permit), robots.txt and sitemap fetches are paced as well. It only slows requests down; it is per client, so per process. `omniscrape.crawler.throttle.DomainRateLimiter` is the building block.
- **Timeouts**: `OmniClient(timeout=)` and `fetch(timeout=)` must be positive finite numbers (`ConfigError` for zero, negative, `nan`, `inf` or a bool); the CLI `--timeout` must be a positive number. A malformed `Retry-After` (`nan`, `inf`, negative) is ignored, so it can never cancel the crawler's block pause.
- **Circuit breaker** (opt-in, `OmniClient(circuit_breaker=CircuitBreaker(...))`, per domain per client; checked before a `requests_per_minute` permit is taken, so an open breaker never waits for or consumes one): a recognised block (including a challenge served with a 200) or an exhausted retry counts as a failure, a plain success resets it.
- **Non-retried errors**: `DNSResolutionError` and `SSLHandshakeError` fail immediately instead of wasting retry budget.
- **Conditional 304 cache**: Enable `OmniClient(cache_responses=True)` to automatically send `If-None-Match` / `If-Modified-Since` and reuse cached bodies on `304 Not Modified`.
- **Stateless HTTP & streaming**: Use `fetcher_options={1: {"stateless": True, "navigation_headers": True}}` for cookie-isolated GET batches with document navigation headers (`Referer`, `Sec-Fetch-*`), and `async for url, res in client.iter_fetch(urls): ...` to parse and discard large HTML strings incrementally.

---

## Browser Actions, Wait & Network Capture

Both `tier=2` (`DynamicFetcher`) and `tier=3` (`StealthFetcher`) share [`run_playwright_fetch`](../src/omniscrape/fetchers/actions.py):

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

- **Location-gated or login-less single-page apps** (a delivery pincode, a cookie wall, a region picker): use `actions=[...]` (click, type, scroll, evaluate) for declarative steps, or `page_action=async def f(page): ...` for anything else. The callable gets the loaded Playwright page; its return value is appended to `FetchResult.action_results`, and the page is settled again before the HTML is read. `capture_network=True` returns the JSON the app fetched, which is often easier to use than the rendered DOM.
- Pass `"optional": True` on any action dict so failure is recorded in `actions_log` rather than aborting.
- Reuse a single pooled browser context across requests with `OmniClient(fetcher_options={2: {"isolate": False}})`.
- Tier 2 runs Chromium's headless shell (fast, light). `fetcher_options={2: {"new_headless": True}}` runs Chrome's new headless instead (clean client hints, about 20% more render time and 60% more memory (about 40% and 60% with no server latency)).

---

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

## Browser Identity, HTTP/3 and curl Import

**What each tier tells a site.** Tier 1 sends the headers of its curl_cffi profile. The browser tiers send the identity of the browser that is really running:

- **Tier 2 (`DynamicFetcher`) and the stealth `chromium` engine derive their user agent from the Chromium they launched, but only when it would say `HeadlessChrome`**: `Mozilla/5.0 (<OS>) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/<major>.0.0.0 Safari/537.36` (`omniscrape.fetchers.base.browser_user_agent`), with the major version from `browser.version` and the OS token from the host (`Windows NT 10.0; Win64; x64`, `X11; Linux x86_64` or `Macintosh; Intel Mac OS X 10_15_7`). The browser's own agent is read with `Browser.getVersion` over a browser-level CDP session (no throwaway page); a headed browser already reports a clean agent, so **nothing is overridden when headed**. Before 0.3.0 they sent a fixed `Chrome/124` on Windows, which contradicted the browser's own `sec-ch-ua` / `navigator.userAgentData` (always the real version) and, on Linux, `navigator.platform`. `DEFAULT_USER_AGENT` is still importable but no longer sent by the browser tiers.
- **`DynamicFetcher(user_agent="...")` always wins** and is sent exactly as given (for example an honest `MyBot/1.0`; the client hints then still show the real browser). With `user_data_dir` and `headless=True` the version is read from a throwaway launch of the same executable (about 0.3 s, once per fetcher), because a persistent context needs its user agent before it starts; headed profiles skip that. Attached over `cdp_url`, the **remote browser's own agent** is used with the `HeadlessChrome` token swapped and the version reduced (so the OS token comes from the remote machine, not from this host); a remote that does not say `HeadlessChrome`, or cannot be asked, keeps its own agent. Lightpanda's behaviour could not be verified.
- **Headless mode on tier 2: the headless shell by default, Chrome's new headless on request.** The shell is the fast, light choice; its user agent is derived as above, but its `sec-ch-ua` / `navigator.userAgentData` still carry a `HeadlessChrome` brand (a documented limitation). `DynamicFetcher(new_headless=True)` (or `OmniClient(fetcher_options={2: {"new_headless": True}})`) runs Chrome's new headless (`channel="chromium"`, Playwright 1.49 or newer), whose client hints carry no such brand. Cost, measured on the 60-page render suite: about 20% more render time (19% when server latency dominates, about 40% with none) and about 60% more memory (57%, about 930 MB to 1,460 MB peak). The stealth `chromium` engine always uses the new headless where supported, since identity matters on that tier. An explicit `executable_path` (or a `channel` on `StealthFetcher`) is used as given. If the new headless build is missing (`playwright install chromium --only-shell`) the shell runs and one line goes to stderr; Playwright older than 1.49 has no such channel and says so once per process; any other launch failure (a locked profile, a timeout) is raised, not retried as the shell.
- **Remaining differences from a real Chrome** (Playwright cannot avoid them while a headless browser has a user agent override): `navigator.userAgentData.getHighEntropyValues(["platformVersion"])` returns two parts (`"10.0"`; Chrome reports three), and on tier 2 and the `chromium` engine a dedicated worker's `userAgentData.brands` is empty. The `/whoami` integration tests pin these as strict xfails.
- **patchright** (tier 3 default): headed is untouched; headless sends the browser's own user agent with `HeadlessChrome` replaced by `Chrome` (see the engine table). **Headed patchright is the only mode that is fully clean** (`headless=False`, `platformVersion` `19.0.0`, worker brands present).

**What an escalation keeps.** When `fetch()` moves from one tier to the next (tier 1 to 2 for a JavaScript page; a block never moves it to tier 3), the next tier looks like the same visitor:

- **Cookies** the previous response set are sent to the next tier, so a session or consent cookie is not lost. Cookies you pass (`cookies={...}`) win on a name clash. They are carried only when the previous response ended on the requested host (a cross-host redirect hands nothing on), and never when you name a tier (`tier=2` carries nothing). They keep the scope the server gave them: tier 1 reads the final response's `Set-Cookie` lines (path, `Secure`, `HttpOnly`, expiry) and the browser receives them as such, so a `Path=/` cookie reaches `/static/app.js`, an `HttpOnly` cookie stays hidden from scripts, and a cookie the response deleted (`Max-Age<=0`, a past `Expires`) is neither reported nor carried. A result without that detail (a custom fetcher) is carried as host-only cookies for `/` of the final URL's scheme and host, so an http to https redirect never sends a `Secure` cookie over http. The user agent and headers are never carried: each tier keeps its own identity (the curl_cffi profile, the derived browser agent, patchright's).
- **The proxy**: `fetch()` picks one proxy (yours, then `OmniClient(proxy=)`, then one from the pool) and every tier uses it, so the carried session does not change IP half way. Only after a `NetworkError` may the next attempt take another healthy pool proxy (the failure is recorded with `record_result`); a retry after an HTTP 429 or 5xx keeps the proxy. `sticky` and an explicit `proxy=` behave as before.
- `scrape()`'s automatic re-render of a page that built to nothing goes through the same chain: it carries the first fetch's cookies, uses the proxy that fetch used (unless you passed `proxy=`) and counts as part of the same visit for `on_challenge` (at most one notification). A plain explicit `fetch(url, tier=2)` still carries nothing.

`FastFetcher(navigation_headers=True)` follows the impersonated profile: `Referer: https://www.google.com/` and `Sec-Fetch-Site: cross-site` always; `Sec-Fetch-Dest`, `Sec-Fetch-Mode`, `Sec-Fetch-User` and `Upgrade-Insecure-Requests` only for Chrome, Edge, Firefox and Android families (which send all of them), in each profile's own spelling. Safari profiles send `sec-fetch-dest/mode/site` and no `Sec-Fetch-User` or `Upgrade-Insecure-Requests`, so none are added, and the spelling follows the Safari version curl_cffi impersonates (measured: lowercase from Safari 18 and for the `safari` / `safari_ios` aliases, capitalised for Safari 17, none for Safari 15). `NAVIGATION_HEADERS` stays importable; `navigation_headers_for(profile)` gives the set for one profile.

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

## Monitoring and recovery advice

Monitoring is off unless you pass a monitor or set `OMNISCRAPE_DEFENSE_MONITOR=1` or `OMNISCRAPE_DEFENSE_DB`.

```python
from omniscrape import DefenseMonitor, OmniClient, SQLiteDefenseStore

with DefenseMonitor(SQLiteDefenseStore("defense.db")) as monitor:
    async with OmniClient(monitor=monitor) as client:
        await client.fetch("https://example.com/")
    print(monitor.status()["totals"])
    print(monitor.domains(blocked_only=True)["items"])
```

| Setting | Default | Meaning |
|---|---|---|
| `OMNISCRAPE_DEFENSE_MONITOR` | off | `1`, `true`, `on` or `yes` switches recording on; `0`, `false`, `off` or `no` keeps it off even with a DB |
| `OMNISCRAPE_DEFENSE_DB` | none | SQLite file; also switches recording on. Use a file of its own |
| `OMNISCRAPE_DEFENSE_STORE` | `memory`, or `sqlite` with a DB | `memory` or `sqlite` |
| `OMNISCRAPE_DEFENSE_RETENTION_DAYS` | 7 | older events are removed (at most 3650) |
| `OMNISCRAPE_DEFENSE_MAX_EVENTS` | 10000 / 50000 | newest kept, per event kind |
| `OMNISCRAPE_RECOVERY_CATALOG` | none | JSON file below |

The SQLite store (WAL) takes writes from several processes. A locked, corrupt or unwritable database never fails a scrape: events are dropped,
counted in `status()["store"]`, and logged at most once a minute. An existing file is never deleted or renamed, and a database that belongs
to something else (it has tables, but no `defense_meta`) is not touched.

Events hold no page text, URL paths or queries, cookies, headers, exception messages or proxy credentials. They do hold the full host name
(a secret used as a subdomain would be kept) and exception class names.

```json
{"version": 1, "domains": {"*.shop.example": {
  "official_api": {"docs_url": "https://api.shop.example/docs", "env_vars": ["SHOP_API_KEY"]},
  "site_owner": {"contact_url": "https://shop.example/contact"},
  "terms_url": "https://shop.example/terms"}}}
```

URLs must be `https://`, ASCII (write an international domain in its `xn--` form) and without credentials; `env_vars` are names, never values; unknown fields are errors. `*.shop.example` matches subdomains
only, an exact host wins, then the longest wildcard. Use sessions and APIs only where you are authorised to, within robots.txt and the site's terms.
