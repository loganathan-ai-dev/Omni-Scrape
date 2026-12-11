# Benchmarks

Reproducible, offline-first and honest about scope. Each tool runs in its own isolated virtual environment against the same corpus and a local test server. Ground truth comes from each page's own markup, never from another tool's output.

**Run:** `20261211-163036-rival-recheck`, 2026-12-11, Windows 11, Intel 12-thread CPU, 11.7 GB RAM, Python 3.12 environments, 5 repeats, measured at commit `215967f` plus uncommitted release fixes (`git_dirty: true`). OmniScrape (development build after 0.1.0; it still reports version 0.1.0) against Scrapling 0.5.1 and Trafilatura 2.4.0, plus Crawl4AI 0.9.6, Scrapy 2.20.0, Crawlee 1.11.3, selectolax 1.0.2, lxml 6.1.3, parsel 1.12.1, BeautifulSoup 4.15.0, markdownify 1.2.4 and html2text 2025.4.15 in the suites each of them supports. Raw numbers are committed in [`benchmarks/published/2026-12-11-rival-recheck/`](https://github.com/loganathan-ai-dev/Omni-Scrape/tree/main/benchmarks/published/2026-12-11-rival-recheck); the previous run, made for the 0.1.0 release, stays in [`benchmarks/published/2026-11-27-release/`](https://github.com/loganathan-ai-dev/Omni-Scrape/tree/main/benchmarks/published/2026-11-27-release) for comparison.

## At a glance

| Suite | Metric | OmniScrape | Scrapling 0.5.1 | Trafilatura 2.4.0 |
|---|---|---:|---:|---:|
| Self-healing selectors | Recovered, 1,377 broken cases | **100.0%** | 85.3% | n/a |
| Self-healing selectors | Wrong element picked | **0** | 202 | n/a |
| Self-healing selectors | Time per page | **23.3 ms** | 68.9 ms | n/a |
| Parsing, 143 pages × 5 | Pages per second | **466.6** | 393.1 | n/a |
| Crawl, 300 pages, concurrency 8 | Pages per second | **180.2** | 159.8 | n/a |
| JavaScript rendering, 60 pages | Pages per second | **13.9** | 10.4 | n/a |
| Live crawl, quotes.toscrape.com | Pages per second | **4.05** | 3.71 | n/a |
| Live crawl, books.toscrape.com | Pages per second | **5.29** | 4.83 | n/a |
| Main-content Markdown, 66 pages | F1 | **0.9903** | n/a | 0.9807 |
| Article extraction, 126 pages | F1 | **0.9418** | n/a | 0.9003 |
| Product extraction | F1 | **1.000** | n/a | not supported |
| Recipes, events, jobs, reviews, FAQ, contacts, page type | Zero-config | **yes** | not offered | not offered |

OmniScrape does not win every row. selectolax, a bare HTML parser with no selector healing or extraction on top, parsed about 4× faster (1872.3 vs 466.6 pages/s); OmniScrape can use it as an opt-in CSS backend (the `fast` extra). Scrapling used slightly less peak memory while parsing and in the selector suite. OmniScrape's parsing lead over Scrapling is about 19%, much smaller than the 40% of the previous run, and run-to-run variance is large: Scrapling 0.5.1's own parse speed moved from 338.1 to 393.1 pages/s between the two runs with no version change, so numbers from different runs and machines are not directly comparable. Both live crawls are network-bound and only 20 and 40 pages long.

## Other tools in the same run

The same run also measured the other tools the harness supports, each only in the suites it supports.

| Suite | Metric | Tool | Result | OmniScrape, same run |
|---|---|---|---:|---:|
| Parsing, 143 pages × 5 | Pages per second | selectolax 1.0.2 | 1872.3 | 466.6 |
| Parsing | Pages per second | lxml 6.1.3 | 371.4 | 466.6 |
| Parsing | Pages per second | parsel 1.12.1 | 250.1 | 466.6 |
| Parsing | Pages per second | BeautifulSoup 4.15.0 + lxml | 73.1 | 466.6 |
| Parsing | Pages per second | BeautifulSoup 4.15.0 + html.parser | 67.1 | 466.6 |
| Main-content Markdown, 66 pages | F1 | Crawl4AI 0.9.6, fit Markdown | 0.8100 | 0.9903 |
| Main-content Markdown | F1 | Crawl4AI 0.9.6, raw Markdown | 0.6729 | 0.9903 |
| Main-content Markdown | F1 | markdownify 1.2.4 (whole page) | 0.7591 | 0.9903 |
| Main-content Markdown | F1 | html2text 2025.4.15 (whole page) | 0.6950 | 0.9903 |
| JavaScript rendering, 60 pages | Pages per second | Crawl4AI 0.9.6 | 6.13 | 13.91 |
| Crawl, 300 pages, concurrency 8 | Pages/s · duplicate requests · peak RSS | Scrapy 2.20.0 | 112.1 · 1 · 81.1 MB | 180.2 · 0 · 45.2 MB |
| Crawl | Pages/s · duplicate requests · peak RSS | Crawlee 1.11.3 | 58.2 · 0 · 61.0 MB | 180.2 · 0 · 45.2 MB |
| Crawl | Pages/s · duplicate requests · peak RSS | Crawl4AI 0.9.6 | timed out | 180.2 · 0 · 45.2 MB |
| Live crawl, quotes / books | Pages per second | Scrapy 2.20.0 | 3.21 / 4.34 | 4.05 / 5.29 |
| Live crawl, quotes / books | Pages per second | Crawlee 1.11.3 | 3.23 / 3.68 | 4.05 / 5.29 |

Every tool runs through its default adapter in `benchmarks/adapters/`; none was tuned. Crawl4AI's crawl worker hit the harness's 900 s timeout: that is a harness timeout with the default (browser-driven, never-tuned) adapter, not a statement about Crawl4AI's real-world crawl speed, so it is not ranked. Scrapy 2.20.0 and Crawlee 1.11.3 fetched all 321 allowed pages with 0 `robots.txt` violations and recovered all 10 flaky HTTP 500s. Crawl4AI's raw Markdown, markdownify and html2text convert the whole page, navigation included, by design (baselines); Crawl4AI's "fit" Markdown applies its pruning filter. Live crawls are single polite runs of 20 and 40 pages and network-bound.

## Self-healing selectors: recovery by mutation type

1,377 deliberately broken selectors across 60 pages (dev set 592, holdout 785).

| Tool | Recovered | Wrong element | Missed | ms per page variant | Peak RSS |
|---|---:|---:|---:|---:|---:|
| **OmniScrape** | **100.0%** (1,377) | **0** | 0 | **23.3** | 51.1 MB |
| Scrapling 0.5.1 | 85.3% (1,175) | 202 | 0 | 68.9 | **50.5 MB** |

| Mutation | OmniScrape | Scrapling |
|---|---:|---:|
| All classes renamed | **100%** | 100% |
| Content changed | **100%** | 100% |
| IDs and `data-*` churned | **100%** | 96.5% |
| Look-alike siblings inserted | **100%** | 92.9% |
| Element wrapped | **100%** | 92.2% |
| Tag swapped | **100%** | 60.1% |
| Combined redesign | **100%** | 57.1% |

> [!NOTE]
> The mutations are generated by this repository's own script (`benchmarks/corpus/adaptive_cases.py`), so this is a self-benchmark: it shows how each tool copes with these classes of change, not an independent verdict. Run it yourself.

## Parsing, crawling, rendering and startup

| Suite | Metric | OmniScrape | Scrapling 0.5.1 |
|---|---|---:|---:|
| Startup | Cold `import` time | **0.004 s** | 0.132 s |
| Startup | RSS after import | **26.8 MB** | 31.7 MB |
| Parse, 143 docs × 5 | Docs/s · MB/s · peak RSS | **466.6** · 12.8 · 51.8 MB | 393.1 · 10.8 · **45.6 MB** |
| Crawl, 300 pages, concurrency 8, robots on, 10 flaky 500s | Pages/s · peak RSS | **180.2** · **45.2 MB** | 159.8 · 59.9 MB |
| Live crawl, quotes (20 pages, concurrency 2) | Pages/s · peak RSS | **4.05** · **48.7 MB** | 3.71 · 62.6 MB |
| Live crawl, books (40 pages, concurrency 2) | Pages/s · peak RSS | **5.29** · **48.7 MB** | 4.83 · 62.6 MB |
| JS render, 60 pages, concurrency 4, shared context | Pages/s · peak RSS | **13.91** · 879 MB | 10.41 · 1,136 MB |
| JS render, isolated contexts | Pages/s · peak RSS | 13.82 · **598 MB** | n/a |

Crawl correctness for both tools: 321/321 allowed pages fetched, 0 `robots.txt` violations, 0 duplicate requests, 10/10 flaky HTTP 500s recovered. All 60 rendered pages succeeded for every tool, Crawl4AI included. Crawl throughput over 3 runs: OmniScrape 180.2 pages/s (stdev 5.8), Scrapling 159.8 (stdev 3.5), Scrapy 112.1 (stdev 5.8), Crawlee 58.2 (stdev 12.3).

## Markdown and zero-config extraction vs Trafilatura

| Suite | Metric | OmniScrape | Trafilatura 2.4.0 |
|---|---|---:|---:|
| Markdown, 66 pages | F1, overall | **0.9903** | 0.9807 |
| Markdown | F1, holdout | **0.9854** | 0.9811 |
| Markdown | F1, handwritten pages | **0.9838** | 0.9602 |
| Markdown | Boilerplate leakage, overall | **0.31%** | 0.96% |
| Markdown | ms per doc · peak RSS | **13.7 ms** · **52.3 MB** | 22.0 ms · 57.3 MB |
| Extract, 126 pages | Product F1 (all / holdout) | **1.000 / 1.000** | not supported |
| Extract | Article F1 (all / holdout) | **0.9418 / 0.8966** | 0.9003 / 0.8479 |
| Extract | ms per doc · peak RSS | **27.6 ms** · **56.7 MB** | 39.5 ms · 101.4 MB |

Trafilatura is scored on article metadata only (title, author, date). The extract timing includes everything `scrape()` does per page: page-type detection and the recipe, event, job, review, FAQ, contact, breadcrumb, pagination and table extractors.

## Methodology and reproducing

- One subprocess per (tool, suite); competitor tools live in separate environments built by `python -m benchmarks envs`. Each tool runs through its default adapter in `benchmarks/adapters/`, untuned.
- Crawl suite: a local server with 300 pages, 5-25 ms latency, a `robots.txt`, duplicate links and flaky pages. Coverage, duplicates and robots violations are counted **server-side**, not by the tool.
- The render suite reports OmniScrape's shared and isolated browser contexts separately.
- The run was made at commit `215967f` with release fixes applied but not yet committed (`git_dirty`). The package version had not been bumped yet, so the JSON reports OmniScrape as 0.1.0; the library code is the code released as 0.2.0 (no source file changed after the run started).
- Numbers from different runs and machines are not directly comparable. The previous run (`20261127-183312-release-0.1.0`, kept in `benchmarks/published/2026-11-27-release/`, with an earlier run of that day in `benchmarks/published/2026-11-27/`) shows how much they move: Scrapling 0.5.1 parsed at 338.1 pages/s there and 393.1 here. Browser and network suites vary even more.
- LLM extraction is opt-in and has an opt-in benchmark hook (`omniscrape-llm`, `omniscrape-llm-hybrid`; see `benchmarks/README.md`). No LLM extraction numbers have been published yet.

```bash
git clone https://github.com/loganathan-ai-dev/Omni-Scrape.git && cd Omni-Scrape
pip install -e ".[dev,bench]"
python -m benchmarks envs                  # isolated environments per tool (needs uv)
python -m benchmarks run                   # all 7 suites, writes benchmarks/results/<run>/report.html
python -m benchmarks compare OLD_DIR NEW_DIR
```

See [`benchmarks/README.md`](https://github.com/loganathan-ai-dev/Omni-Scrape/blob/main/benchmarks/README.md).

See also: [[Comparison]].
