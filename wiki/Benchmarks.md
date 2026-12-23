# Benchmarks

Reproducible, offline-first and honest about scope. Each tool runs in its own isolated virtual environment against the same corpus and a local test server. Ground truth comes from each page's own markup, never from another tool's output.

**Runs:** `20261222-171803-scoreboard-0.3.0` (head to head, median of 5 runs per tool, taking turns) and `20261222-165833-0.3.0` (all tools), 2026-12-22, Windows 11, Intel 12-thread CPU, 11.7 GB RAM, Python 3.12 environments, OmniScrape 0.3.0 at commit `c95edf3`. Raw numbers: [`benchmarks/published/2026-12-22-release-0.3.0/`](https://github.com/loganathan-ai-dev/Omni-Scrape/tree/main/benchmarks/published/2026-12-22-release-0.3.0). Earlier runs stay in [`benchmarks/published/`](https://github.com/loganathan-ai-dev/Omni-Scrape/tree/main/benchmarks/published).

## Against Scrapling and Crawl4AI

Against Scrapling and Crawl4AI over 38 scores: **37 wins, 24 ties, 4 losses** (17 / 15 / 2 against Scrapling, 20 / 9 / 2 against Crawl4AI). A win is a lead of more than twice the run-to-run spread; anything closer is a tie.

| Score | OmniScrape | Scrapling 0.5.4 | Crawl4AI 0.9.6 |
|---|---:|---:|---:|
| Parsing, pages per second | **237.3** | 185.7 | not offered |
| Parsing, peak memory | **44.0 MB** | 47.1 MB | not offered |
| Self-healing selectors, recovered (1,377 broken) | **100%** | 85.3% | not offered |
| Self-healing, wrong element returned | **0%** | 14.7% | not offered |
| Self-healing, time per page | **48.9 ms** | 78.9 ms | not offered |
| Self-healing, peak memory | **43.3 MB** | 50.7 MB | not offered |
| Main-content Markdown, F1 | **0.9903** | not offered | 0.8100 |
| Main-content Markdown, boilerplate left in | **0.3%** | not offered | 10.7% |
| Markdown, time per page | **14.5 ms** | not offered | 26.0 ms |
| Markdown, peak memory | **44.4 MB** | not offered | 111 MB |
| JavaScript rendering, pages per second | **16.9** | 11.1 | 7.64 |
| JavaScript rendering, peak memory | **686 MB** | 1,122 MB | 965 MB |
| Crawl with start-up, pages per second | 160.6 | 141.2 (tie) | 57.9 |
| Crawl at steady speed, pages per second | 252.2 | 247.2 (tie) | 113.5 |
| Crawl, duplicate requests | 0 | 0 (tie) | 11 |
| Crawl of 3,000 pages, peak memory | **52.5 MB** | 64.2 MB | 147 MB |
| Four sites, one slow: total time | **2.85 s** | 5.27 s | 6.35 s |
| Four sites, one slow: fast sites done after | **2.01 s** | 5.27 s | 6.35 s |
| Crawl of a JavaScript site, time | **3.05 s** | 5.62 s | 7.67 s |
| Crawl of a JavaScript site, peak memory | **541 MB** | 1,166 MB | 934 MB |
| Killed and resumed, pages fetched twice | 0 | 0 (tie) | 56 |
| Crawl through 10 proxies (3 dead), time | **3.44 s** | 3.79 s | 6.85 s |
| Pages needed to find 20 on one topic | 356 | **25** | **25** |

Bold in the first column: ahead of every rival that offers it. Bold elsewhere: that rival is ahead. The table leaves out 15 of the 38 scores: 10 that are tied with every rival (accuracy, coverage, `robots.txt`, pages lost or delivered), 3 more peak-memory rows OmniScrape leads, duplicate requests on several sites (tied with Scrapling, ahead of Crawl4AI) and a second measure of focused crawling, which is a loss to both. All are in `scoreboard.txt` next to the raw numbers.

**Where OmniScrape loses or only ties:**
- **Focused crawling was a clear loss in 0.3.0.** Scrapling and Crawl4AI can visit the most promising links first and needed 25 pages to find 20 on one topic; OmniScrape 0.3.0 crawled in order and needed 356. All four losses are this one feature, and 0.4.0 has it: `CrawlEngine(focus=...)` and `crawl --focus`. The tables above were measured with 0.3.0.
- **Plain crawl speed is level with Scrapling** (252.2 against 247.2 pages/s at steady speed, 160.6 against 141.2 with start-up).
- The leads in parsing speed and JavaScript rendering speed are wins by the rule above but small next to the spread, so another run may read differently.
- **selectolax**, a bare HTML parser, parses about 3 times as fast; OmniScrape can use it as an opt-in CSS backend (the `fast` extra).
- Not scored: opening Cloudflare Turnstile pages. Scrapling solves the challenge; OmniScrape does not, by design.

## Other tools

| Suite | Metric | Tool | Result | OmniScrape, same run |
|---|---|---|---:|---:|
| Parsing, 143 pages | Pages per second | selectolax 1.0.2 | 1,437.9 | 462.8 |
| Parsing, 143 pages | Pages per second | lxml 6.1.3 | 354.2 | 462.8 |
| Parsing, 143 pages | Pages per second | parsel 1.12.1 | 140.6 | 462.8 |
| Parsing, 143 pages | Pages per second | BeautifulSoup 4.15.0 + lxml | 48.7 | 462.8 |
| Parsing, 143 pages | Pages per second | BeautifulSoup 4.15.0 + html.parser | 34.0 | 462.8 |
| Main-content Markdown, 66 pages | F1 | Trafilatura 2.4.0 | 0.9807 | 0.9903 |
| Main-content Markdown, 66 pages | F1 | Crawl4AI 0.9.6, raw Markdown | 0.6729 | 0.9903 |
| Main-content Markdown, 66 pages | F1 | markdownify 1.2.4 | 0.7591 | 0.9903 |
| Main-content Markdown, 66 pages | F1 | html2text 2025.4.15 | 0.6950 | 0.9903 |
| Crawl, 300 pages | Pages/s with start-up · steady · peak memory | Scrapy 2.20.0 | 94.2 · 202.5 · 81.5 MB | 175.3 · 283.6 · 46.5 MB |
| Crawl, 300 pages | Pages/s with start-up · steady · peak memory | Crawlee 1.11.3 | 41.5 · 61.4 · 60.6 MB | 175.3 · 283.6 · 46.5 MB |

Speeds in this second run differ from the table above because the tools did not take turns and the load on the machine differed; compare only within one table. Live crawls of two public practice sites are single runs over the internet, so they are not ranked. Pages per second on quotes / books.toscrape.com: OmniScrape 2.34 / 3.24, Scrapling 3.42 / 4.58, Scrapy 2.89 / 3.07, Crawlee 2.62 / 3.09.

## Self-healing selectors: recovery by kind of change

1,377 deliberately broken selectors on 60 pages. The changes are generated by this repository's own script (`benchmarks/corpus/adaptive_cases.py`), so this is a self-benchmark: it shows how each tool copes with these kinds of change, not an independent verdict.

| Mutation | OmniScrape | Scrapling 0.5.4 |
|---|---:|---:|
| All classes renamed | 100% | 100% |
| Content changed | 100% | 100% |
| IDs and `data-*` churned | 100% | 96.5% |
| Look-alike siblings inserted | 100% | 92.9% |
| Element wrapped | 100% | 92.2% |
| Tag swapped | 100% | 60.1% |
| Combined redesign | 100% | 57.1% |

## Markdown and zero-config extraction vs Trafilatura

| Suite | Metric | OmniScrape | Trafilatura 2.4.0 |
|---|---|---:|---:|
| Markdown, 66 pages | F1, all pages | **0.9903** | 0.9807 |
| Markdown | F1, holdout | **0.9854** | 0.9811 |
| Markdown | F1, handwritten pages | **0.9838** | 0.9602 |
| Markdown | Boilerplate left in | **0.31%** | 0.96% |
| Markdown | Time per page | **15.9 ms** | 28.6 ms |
| Markdown | Peak memory | **44.7 MB** | 57.7 MB |
| Extraction, 126 pages | Product F1 (all / holdout) | **1.000 / 1.000** | not supported |
| Extraction | Article F1 (all / holdout) | **0.9418 / 0.8966** | 0.9003 / 0.8479 |
| Extraction | Time per page | 65.0 ms | **63.8 ms** |
| Extraction | Peak memory | **62.4 MB** | 101.9 MB |

Trafilatura is scored on article metadata only (title, author, date). The extraction time includes everything `scrape()` does per page: page type, products, recipes, events, jobs, reviews, FAQ, contacts, breadcrumbs, pagination and tables.

## Methodology and reproducing

- One subprocess per tool and suite; rival tools live in separate environments built by `python -m benchmarks envs`.
- **Rivals run with their documented fast settings**, not their slowest defaults: Crawl4AI crawls over HTTP with its per-site delay and memory gate switched off. Every setting is listed in `benchmarks/README.md`.
- The crawl suites use local servers with 5-25 ms latency, a `robots.txt`, duplicate links and pages that fail once. Coverage, duplicates and violations are counted **on the server**, not by the tool.
- Crawl speed is reported with start-up (321 pages, imports included) and at steady speed (3,000 pages, timed on the server), because a short crawl mostly measures imports.
- Numbers from different runs and machines are not directly comparable. The results of 2026-12-11 for the earlier version are kept in `benchmarks/published/2026-12-11-rival-recheck/`.
- LLM extraction is opt-in and has an opt-in benchmark hook; no LLM numbers have been published yet.

```bash
git clone https://github.com/loganathan-ai-dev/Omni-Scrape.git && cd Omni-Scrape
pip install -e ".[dev,bench]"
python -m benchmarks envs                  # isolated environments per tool (needs uv)
python -m benchmarks scoreboard            # head to head: win / tie / lose (about 30 minutes)
python -m benchmarks run                   # all suites and tools, writes benchmarks/results/<run>/report.html
```

See [`benchmarks/README.md`](https://github.com/loganathan-ai-dev/Omni-Scrape/blob/main/benchmarks/README.md).
