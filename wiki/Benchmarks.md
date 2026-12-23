# Benchmarks

Reproducible, offline-first and honest about scope. Each tool runs in its own isolated virtual environment against the same corpus and a local test server. Ground truth comes from each page's own markup, never from another tool's output.

**Runs:** `20261223-130739-scoreboard-0.4.0` (head to head, median of 5 runs per tool, taking turns) and `20261223-132926-0.4.0` (all tools), 2026-12-23, Windows 11, Intel 12-thread CPU, 11.7 GB RAM, Python 3.12 environments, OmniScrape 0.4.0 at commit `94b520c`. Raw numbers: [`benchmarks/published/2026-12-23-release-0.4.0/`](https://github.com/loganathan-ai-dev/Omni-Scrape/tree/main/benchmarks/published/2026-12-23-release-0.4.0). Earlier runs stay in [`benchmarks/published/`](https://github.com/loganathan-ai-dev/Omni-Scrape/tree/main/benchmarks/published).

## Against Scrapling and Crawl4AI

Against Scrapling and Crawl4AI over 39 scores: **38 wins, 28 ties, 1 loss** (17 / 17 / 1 against Scrapling, 21 / 11 / 0 against Crawl4AI). A win is a lead of more than twice the run-to-run spread; anything closer is a tie.

| Score | OmniScrape | Scrapling 0.5.4 | Crawl4AI 0.9.6 |
|---|---:|---:|---:|
| Parsing, pages per second | **503.4** | 398.6 | not offered |
| Parsing, peak memory | **43.7 MB** | 46.9 MB | not offered |
| Self-healing selectors, recovered (1,377 broken) | **100%** | 85.3% | not offered |
| Self-healing, wrong element returned | **0%** | 14.7% | not offered |
| Self-healing, time per page | **25.1 ms** | 42.3 ms | not offered |
| Self-healing, peak memory | **43.4 MB** | 50.7 MB | not offered |
| Main-content Markdown, F1 | **0.9903** | not offered | 0.8100 |
| Main-content Markdown, boilerplate left in | **0.3%** | not offered | 10.7% |
| Markdown, time per page | **8.33 ms** | not offered | 13.8 ms |
| Markdown, peak memory | **44.3 MB** | not offered | 111 MB |
| JavaScript rendering, pages per second | 22.2 | 14.8 (tie) | 8.54 |
| JavaScript rendering, peak memory | **637 MB** | 1,134 MB | 933 MB |
| Crawl with start-up, pages per second | **197.9** | 184.2 | 79.0 |
| Crawl at steady speed, pages per second | 329.2 | **342.1** | 165.2 |
| Crawl, duplicate requests | 0 | 0 (tie) | 11 |
| Crawl of 3,000 pages, peak memory | **53.1 MB** | 64.5 MB | 146 MB |
| Crawl of 3,000 pages, processor time per page | 2.28 ms | 2.24 ms (tie) | 5.60 ms |
| Four sites, one slow: total time | **2.77 s** | 4.58 s | 4.41 s |
| Four sites, one slow: fast sites done after | **1.46 s** | 4.58 s | 4.41 s |
| Crawl of a JavaScript site, time | **2.71 s** | 4.58 s | 6.99 s |
| Crawl of a JavaScript site, peak memory | **540 MB** | 1,173 MB | 927 MB |
| Killed and resumed, pages fetched twice | 0 | 0 (tie) | 56 |
| Crawl through 10 proxies (3 dead), time | **3.15 s** | 3.37 s | 4.78 s |
| Pages needed to find 20 on one topic | 25 | 25 (tie) | 25 (tie) |

Bold in the first column: ahead of every rival that offers it. Bold elsewhere: that rival is ahead. The table leaves out 15 of the 39 scores: 11 that are tied with every rival that offers them (accuracy, coverage, `robots.txt`, pages lost or delivered, a second measure of focused crawling), 3 more peak-memory rows OmniScrape leads, and duplicate requests on several sites (tied with Scrapling, ahead of Crawl4AI). All are in `scoreboard.txt` next to the raw numbers.

**Where OmniScrape loses or only ties:**
- **Plain crawling at steady speed is a narrow loss to Scrapling:** 329.2 against 342.1 pages/s (4% behind). Processor time per page is a tie (2.28 against 2.24 ms), and with start-up included OmniScrape is ahead (197.9 against 184.2). In the 0.3.0 run the order was the other way round (252.2 against 247.2), so expect the two to be close.
- **Focused crawling is a tie:** every tool needed 25 pages to find 20 on one topic. OmniScrape 0.3.0 had no such mode and needed 356.
- **JavaScript rendering speed is a tie with Scrapling** by the rule above, although the median is higher (22.2 against 14.8 pages/s): the runs varied too much.
- The leads over Scrapling in crawling with start-up and in crawling through proxies are small next to the spread, so another run may read differently.
- **selectolax**, a bare HTML parser, parses about 3.6 times as fast; OmniScrape can use it as an opt-in CSS backend (the `fast` extra).
- Not scored: opening Cloudflare Turnstile pages. Scrapling solves the challenge; OmniScrape does not, by design.

## Other tools

| Suite | Metric | Tool | Result | OmniScrape, same run |
|---|---|---|---:|---:|
| Parsing, 143 pages | Pages per second | selectolax 1.0.2 | 1,807.8 | 500.9 |
| Parsing, 143 pages | Pages per second | lxml 6.1.3 | 363.6 | 500.9 |
| Parsing, 143 pages | Pages per second | parsel 1.12.1 | 252.6 | 500.9 |
| Parsing, 143 pages | Pages per second | BeautifulSoup 4.15.0 + lxml | 69.5 | 500.9 |
| Parsing, 143 pages | Pages per second | BeautifulSoup 4.15.0 + html.parser | 61.4 | 500.9 |
| Main-content Markdown, 66 pages | F1 | Trafilatura 2.4.0 | 0.9807 | 0.9903 |
| Main-content Markdown, 66 pages | F1 | Crawl4AI 0.9.6, raw Markdown | 0.6729 | 0.9903 |
| Main-content Markdown, 66 pages | F1 | markdownify 1.2.4 | 0.7591 | 0.9903 |
| Main-content Markdown, 66 pages | F1 | html2text 2025.4.15 | 0.6950 | 0.9903 |
| Crawl, 300 pages | Pages/s with start-up · steady · peak memory | Scrapy 2.20.0 | 102.3 · 223.9 · 81.3 MB | 195.6 · 330.2 · 47.0 MB |
| Crawl, 300 pages | Pages/s with start-up · steady · peak memory | Crawlee 1.11.3 | 71.5 · 78.0 · 60.7 MB | 195.6 · 330.2 · 47.0 MB |

Speeds in this second run differ from the table above because the tools did not take turns and the load on the machine differed; compare only within one table. Live crawls of two public practice sites are single runs over the internet, so they are not ranked. Pages per second on quotes / books.toscrape.com: OmniScrape 4.04 / 5.19, Scrapling 3.88 / 5.25, Scrapy 3.27 / 4.62, Crawlee 3.29 / 4.17.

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
| Markdown | Time per page | **7.9 ms** | 20.6 ms |
| Markdown | Peak memory | **44.1 MB** | 57.7 MB |
| Extraction, 126 pages | Product F1 (all / holdout) | **1.000 / 1.000** | not supported |
| Extraction | Article F1 (all / holdout) | **0.9418 / 0.8966** | 0.9003 / 0.8479 |
| Extraction | Time per page | **29.9 ms** | 39.0 ms |
| Extraction | Peak memory | **59.0 MB** | 101.2 MB |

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
