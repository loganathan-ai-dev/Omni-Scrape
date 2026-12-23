# OmniScrape benchmarks

A reproducible harness that compares OmniScrape with other scraping and extraction tools. The README's
numbers come from here. The runs it cites are committed in
[`published/2026-12-23-release-0.4.0/`](published/2026-12-23-release-0.4.0/), measured at commit `94b520c` with a clean tree:
`scoreboard.json` / `scoreboard.txt` (run `20261223-130739-scoreboard-0.4.0`, head to head, 5 runs per tool taking turns) and one
JSON file per suite (run `20261223-132926-0.4.0`, all tools). Older results stay for comparison:
[`2026-12-22-release-0.3.0`](published/2026-12-22-release-0.3.0/),
[`2026-12-11-rival-recheck`](published/2026-12-11-rival-recheck/), [`2026-11-27-release`](published/2026-11-27-release/) and
[`2026-11-27`](published/2026-11-27/). Numbers from different runs and machines are not directly comparable.

The files of the 0.4.0 run show `"version": "0.3.0"` for OmniScrape. That label came from an old package record in the benchmark
environment; the measured code is commit `94b520c` (see `commit` in the same files), which is 0.4.0. The harness now reports the version of
the code it runs, and the files are left as they were written.

## What is measured

| Suite | Question | Tools in the published run |
|---|---|---|
| `parse` | CSS/XPath throughput and result correctness over 143 pages × 5 repeats | OmniScrape, Scrapling, selectolax, lxml, parsel, BeautifulSoup (lxml and html.parser) |
| `adaptive` | Does a broken selector still find the right element after a page changes? 1,377 mutated cases | OmniScrape, Scrapling |
| `extract` | Product and article field extraction F1 over 126 pages | OmniScrape, Trafilatura (article metadata only) |
| `markdown` | Main-content Markdown F1 and boilerplate leakage over 66 pages | OmniScrape, Trafilatura, Crawl4AI (raw and fit Markdown), markdownify, html2text |
| `render` | JavaScript-rendered pages per second, 60 pages | OmniScrape (shared and isolated contexts), Scrapling, Crawl4AI |
| `crawl` | Full crawl of a local 300-page site; coverage, duplicates and robots violations counted server-side. It reports cold start (with import) and steady speed (3,000 pages, timed on the server) | OmniScrape, Scrapling, Scrapy, Crawlee, Crawl4AI |
| `crawl_multi` | Four local sites, one slow: total time, when the three fast ones were finished, and the order of requests | OmniScrape, Scrapling, Crawl4AI |
| `crawl_js` | Share of the content and links that exist only after a script ran | OmniScrape, Scrapling, Crawl4AI |
| `crawl_resume` | Crawl killed half-way and started again: pages lost and pages fetched twice | OmniScrape, Scrapling, Crawl4AI |
| `crawl_focus` | Pages fetched to find 20 pages about one topic, hidden among nine others | OmniScrape, Scrapling, Crawl4AI |
| `crawl_proxy` | A list of pages through 10 local forwarding proxies with made-up credentials, 3 dead and 2 slow: pages delivered | OmniScrape, Scrapling, Crawl4AI |
| `live` | Short crawls of `quotes.toscrape.com` and `books.toscrape.com` (needs internet) | OmniScrape, Scrapling, Scrapy, Crawlee |
| `listing` | Zero-config listing extraction on messy pages: heavy navigation, sponsored strips, table rows, ads mixed into the list. Exact item count, item F1, link and price accuracy, share of page chrome reported as items. Self-benchmark (generated pages plus toscrape snapshots); tune on `dev`, report `holdout` | OmniScrape |
| `render_detect` | Does the tool know when a page needs JavaScript? Recall on client-rendered shells against the share of static pages wrongly sent to a browser. Self-benchmark for the generated kinds; the real `quotes.toscrape.com/js/` page is included | OmniScrape |
| `defense_detect` | Does the tool recognise an anti-bot block, challenge or CAPTCHA, and only those? Blocked precision and recall, vendor accuracy, and false positives on look-alikes (CAPTCHA forms, articles about CAPTCHAs, pages carrying a vendor's tag or CDN headers) and on every static, grid and render corpus page. Self-benchmark on hand-written pages (tune on `dev`, report `holdout`) | OmniScrape |

Rivals run with the fast settings listed under [Rival settings](#rival-settings). In the older published runs (before 0.3.0) they
used their default adapters, and Crawl4AI's crawl worker hit the harness's 900 s timeout. markdownify, html2text and Crawl4AI's raw
Markdown convert the whole page by design and serve as baselines.

## Scoreboard: win / tie / lose

```bash
python -m benchmarks scoreboard                  # every score, at least 5 runs per tool (long: use a quiet machine)
python -m benchmarks scoreboard --quick          # smaller corpus and sites, still 5 runs
python -m benchmarks scoreboard --suite crawl,crawl_proxy
python -m benchmarks scoreboard --compare results/<a> results/<b>    # rows two runs disagree on outside the noise
```

It writes `scoreboard.json` (every sample) and `scoreboard.txt` to `results/<run>/`. The tools take turns and swap their
order every round. For each score and each rival:

- **win**: OmniScrape's median leads by more than twice the run-to-run spread (the larger of the two standard
  deviations); **lose** by the same measure; **tie** otherwise.
- **not measured**: either tool failed or timed out in any run, produced no value, or did not do the work (a speed or
  memory number counts only when at least 95% of the pages were parsed, rendered, crawled or delivered). It is never a
  win, and the reason is printed under the table.
- **not supported**: the rival has no such feature; the reason comes from its adapter.
- **within noise**: the lead is no larger than four spreads (ties included, unless both numbers never vary), so another
  run may read differently.

Suites with no rival to compare (`listing`, `render_detect`, `defense_detect`), `extract` (no zero-config rival in
Scrapling or Crawl4AI) and `live` (needs the internet) are not on the scoreboard.

One score it does not have: opening Cloudflare Turnstile pages. Scrapling solves the challenge; OmniScrape does not
solve challenges by design.

## Rival settings

Rivals get their documented fast settings; nothing is set to slow one down, and budgets are the same for every tool
(requests in flight, attempts per page). The adapters are the record: `adapters/crawl4ai_adapter.py`,
`adapters/scrapling_adapter.py`, `adapters/omniscrape_adapter.py`.

The plain HTTP crawl suites (`crawl`, `crawl_multi`, `crawl_resume`, `crawl_focus`, `crawl_proxy`, `live`) name
OmniScrape's fetch tier as `tier=1`, and `crawl_js` as `tier=None`, so a row means the same whatever the engine's default
tier is.

| Where | Crawl4AI 0.9.6 | Scrapling 0.5.4 | OmniScrape |
|---|---|---|---|
| Crawls | `AsyncHTTPCrawlerStrategy`, `prefetch=True` (HTML and links only), BFS deep crawl, `SemaphoreDispatcher` with no rate limiter | `Spider` with its default `FetcherSession` (curl_cffi), no download delay, logging off | `CrawlEngine` with `tier=1` (plain HTTP) and otherwise its defaults, robots as the suite says |
| Failed pages | `max_retries=2` | the spider's own blocked-request retries (3) | the engine's retries (2) |
| Several sites | one deep crawl per site, run together, 4 in flight each | `concurrent_requests=16`, `concurrent_requests_per_domain=4` | `concurrency=16`, `per_domain_concurrency=4` |
| Browser | headless, `text_mode`, `light_mode`; `arun_many` with `SemaphoreDispatcher`, no rate limiter | `AsyncStealthySession` (its only browser session), `disable_resources=True`, `max_pages` = concurrency | tier 2, one shared context |
| JavaScript crawl | every page in the browser | every page in the browser session | `tier=None`: HTTP first, a browser only for pages that need one |
| Resume | `on_state_change` saved to a file, `resume_state` on the second run | `crawldir`, checkpoint every 0.1 s (the default 300 s would save nothing before the kill) | `queue_path` (SQLite) |
| Focused crawl | `BestFirstCrawlingStrategy` + `KeywordRelevanceScorer`, `batch_size` = concurrency, streaming dispatcher without the limiter or memory gate | `Request.priority` = keywords in the address | `focus=KeywordScorer(keywords, link_text=False)`: keyword words in the address |
| Proxies | `proxy_config` list (its fallback chain), HTTP strategy, one config copy per page | `FetcherSession(proxy_rotator=ProxyRotator(...), retries=10, retry_delay=0)` | `ProxyPoolManager`, `retries=9`, `retry_delay=0` |

**Why Crawl4AI once rendered 0.35 pages/s (and 6.13 in the 2026-12-11 run).** `arun_many` uses
`MemoryAdaptiveDispatcher` by default. It stops starting pages while the **whole machine** uses 90% of its memory or
more, and resumes only below 85%, so on a 12.6 GB PC with about 2 GB free, its own browsers can push it over the line
and it waits. Measured on 24 JavaScript pages: 8.7 to 9.1 pages/s with the default dispatcher at 88% memory in use,
1.0 pages/s when the reading was held at 91% for 20 seconds, 11.9 pages/s with the benchmark setting. The same
dispatcher also waits 0.1 to 0.4 s per domain (`RateLimiter`), which costs far less: it is not the cause. The run of
2026-12-22 itself was not replayed, so this is the reproduced mechanism, not a proof of what happened that day.

## LLM extraction (opt-in, paid)

Two extra tools run the `extract` suite through `omniscrape.extract_llm` with a real model. They are **never** part of
a default run and cost real money (a few cents per full pass with a small model; the run prints an input-token
estimate first).

| Tool | What it measures |
|---|---|
| `omniscrape-llm` | `mode="llm"`: the model fills every field from the page |
| `omniscrape-llm-hybrid` | `mode="hybrid"`: rule extractors first, the model only for missing fields |

```bash
pip install -e ".[dev,bench,claude]"
export OMNISCRAPE_BENCH_LLM=1                       # explicit consent; also set ANTHROPIC_API_KEY (or `ant auth login`)
export OMNISCRAPE_BENCH_LLM_MODEL=claude:claude-haiku-5-5     # default; any `make_provider` spec works
python -m benchmarks run --suite extract --tools omniscrape-llm,omniscrape-llm-hybrid --isolation none --quick   # smoke test first
python -m benchmarks run --suite extract --tools omniscrape,omniscrape-llm,omniscrape-llm-hybrid --isolation none --label haiku
```

On Windows PowerShell, set the variables first (`VAR=1 command` is bash-only):

```powershell
$env:OMNISCRAPE_BENCH_LLM = "1"
$env:ANTHROPIC_API_KEY = "sk-ant-..."      # this terminal only; never commit a key
python -m benchmarks run --suite extract --tools omniscrape-llm,omniscrape-llm-hybrid --isolation none --quick
```

Without credentials the run stops immediately and says so.

Each LLM tool's entry in `extract.json` has the usual field F1 plus an `llm` block: requests, input/output tokens,
cost in USD (left `null`, never zero, when a call had no known price) and cost per document. Model output is not
deterministic, so small differences between runs are expected; fallbacks are switched off so the model named in the
result is the model that answered. These numbers are only quoted anywhere after a run is committed under
`published/`.

The `markdown` suite also reports `grid_coverage` (per template): the share of listing and grid item titles that survive into
the Markdown, which shows pages where main-content extraction throws the page away. For OmniScrape it measures the
`scrape()` path as well (`grid_coverage_scrape` for `markdown` and `fit_markdown`, `share_min` = the smallest share of a
page's visible words kept, `scrape_fit_f1` = article F1 of `scrape().fit_markdown`); the published article F1 keeps
measuring `fit_markdown(html)` alone.

How the `listing` suite scores: an item matches by title (normalised equality, containment of at least 60% of the longer
title, curly quotes and dashes read as ASCII, a truncated truth title such as books.toscrape's "A Light in the ..." accepts
the full title; quote pages also accept the record's `text`). `exact` is the right item count, which can be reached by
returning the wrong items, so `exact_items` (right count and every item right) is the number to read. `chrome` counts
reported items that matched nothing and are known boilerplate titles or links to a page's non-item links. `docs` in the
JSON holds one row per page (item counts, F1, `ms` as the median of three timings). `--quick` keeps the first page of every
family, template and kind rather than every third page.

### Corpora for the new suites

`corpus/data/grid/` and `corpus/data/render/` are separate from `corpus/data/dev` and `holdout`, because the published
`parse` suite reads every page in those two folders and new pages there would change published numbers. They are
generated with their own RNG streams (`python -m benchmarks.corpus.grid_cases --snapshots`,
`python -m benchmarks.corpus.render_cases --snapshots`; the snapshot flag fetches scraping sandboxes and needs the
network). `tests/unit/test_benchmark_phase0.py` checks that the committed pages equal a fresh generation.

The render corpus is built so that no single signal solves it: shells with their text in a plain `<div>` footer, an SEO
block or a cookie dialog (positives that survive "strip landmarks, count the text"), login forms, galleries, short product
pages and 404s (script-heavy negatives that do not need a browser), plus the local test site's own `/js/{i}` and `/spa`
pages (`benchmarks/site/pages.py`, shared with `server.py`). The grid corpus includes `ldtrap`, whose JSON-LD `ItemList` lists
four featured products while the 24 real cards are only in the DOM.

`corpus/data/defense/{dev,holdout}/` holds the `defense_detect` corpus: one HTML body and one JSON file per case (HTTP
status, response headers, and the expected `blocked`, `system` and `kind`), written by `python -m benchmarks.corpus.defense_cases`
(no randomness; `tests/unit/test_defense_corpus.py` checks the committed files equal a fresh generation). Positives are block,
challenge, CAPTCHA and rate-limit pages for Cloudflare, DataDome, PerimeterX, Kasada, AWS WAF, Akamai, Imperva and
unnamed CAPTCHA walls, on 200/202/403/405/429/503, including header-only challenges. Hard negatives are the
look-alikes: forms with a CAPTCHA widget, articles, vendor tags on short and app-shell pages, and genuine error pages
(a maintenance 503, a 401 API reply, a members-only 403, a plain 429 from the origin), some of them behind a CDN. The `dev` split also holds two sets of pages independent reviewers wrote like real vendor output: 57 in `corpus/defense_realish.py` (truth field `source: realish`; four ambiguous ones, such as a default nginx 403, are left out) and 54 in `corpus/defense_realish2.py` (`source: realish2`: 27 positives, 27 hard negatives, two ambiguous pages left out; four of the positives are status-only pages with no vendor marker and are known misses). The suite also reports them as the groups `realish` and `realish2`. **Both sets are dev data, not a holdout:** the detector was tuned on them (the `realish2` pages drove the heading-rule changes and the extra recall rules). `holdout` is written in other styles and wording than `dev`; tune detectors on `dev` only. The holdout has been looked at before, so it is a regression guard, no longer a fresh test. The expected `system`
`imperva` and `unknown` have their own row, `vendor_accuracy_unnamed`: the first baseline had no name for them. The suite
calls `diagnose_block` when the detector has it, otherwise `detect_defense`, and also scores `strategies.is_blocked`
(`isb_*`, which treats every 403 and 503 as blocked by design). `--quick` keeps every defense case (positives and hard negatives)
and every third static, grid and render page.

### Real-world check (by hand)

`python -m benchmarks.realworld.run [--stealth (use the stealth tier for every target)] [--only hacker_news,bbc_news] [--label before]` fetches 12 live sites and writes
`results/realworld-<label>.json` for before/after comparison on your own machine. It is never run in CI and its output is
never published, because live pages change.

## How it stays honest

- Every (tool, suite) pair runs in its own subprocess; competitor tools are installed into separate virtual
  environments (`requirements/*.txt`) so versions never leak between tools.
- OmniScrape is imported from the checkout being benchmarked: `src` goes first on the path of its workers (never of a
  rival's) and of the orchestrating process. Each of its results records the imported `omniscrape.__file__` and the git
  commit, and the run stops with an error if that file is not under this checkout's `src` (an editable install of another
  copy would otherwise be measured silently).
- In the crawl suites the server's request log is the truth: a page counts when the site served it (and, for proxies,
  when the tool also handed it back). A tool that never reached the site is a failed run, not a zero.
- Latency in the crawl lab is fixed, and the local crawl site repeats the same latency sequence for every run.
- Ground truth for real pages comes from each site's own markup (JSON-LD, microdata, `<h1>`, ...), never from
  another tool's output.
- The adaptive mutation corpus is generated by this repository (`corpus/adaptive_cases.py`). It is a
  self-benchmark and says so wherever it is quoted.
- Memory is peak RSS of the worker process, sampled while the suite runs.

## Reproduce

```bash
pip install -e ".[dev,bench]"
python -m benchmarks corpus                       # regenerate the synthetic corpus and adaptive cases
python -m benchmarks envs                         # isolated per-tool environments (needs `uv`)
python -m benchmarks run                          # all suites, writes results/<run>/ and report.html
python -m benchmarks run --suite parse,crawl --tools omniscrape,scrapling
python -m benchmarks run --quick                  # smaller corpus, fewer repeats
python -m benchmarks compare results/<old> results/<new>
```

`results/` and `corpus/data/adaptive/` are generated and git-ignored. To publish a run, copy every
suite's JSON, `meta.json`, `scoreboard.json` and `scoreboard.txt` into `published/<date>-release-<version>/` and update
the README tables from those files.

## Layout

```text
benchmarks/
├── adapters/        one adapter per tool (common ToolAdapter interface)
├── corpus/          offline HTML corpus + ground truth (data/dev, data/holdout) and generators
├── requirements/    pinned per-tool environments
├── site/            local aiohttp test site (also used by the integration tests), crawl lab, forwarding proxy
├── suites/          one module per suite
├── scoreboard.py    win / tie / lose against the rivals
├── report/          HTML report builder
└── published/       committed results cited by the README
```

The corpus under `corpus/data/` is the large HTML/JSON set in this repository; it is test data, is marked
`linguist-vendored`, and is **not** shipped in the PyPI package.
