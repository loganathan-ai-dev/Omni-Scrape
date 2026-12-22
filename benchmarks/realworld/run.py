"""Real-world check on live sites. Run BY HAND, never in CI, and its output is never published.

Live pages change and some sites block automation, so these numbers cannot be reproduced by anyone else. They exist
for one purpose: before/after checks of a change on the machine that made it (certificates, proxies and network
included). The published benchmarks (``python -m benchmarks run``) are the reproducible ones.

    python -m benchmarks.realworld.run                         # all targets, automatic tiers
    python -m benchmarks.realworld.run --stealth               # fetch every target with the stealth tier (tier=3)
    python -m benchmarks.realworld.run --only hacker_news,bbc_news --label before

Per target it records the status, the tier that answered, Markdown length (full page and main content), the number of
listing items, tables found, the page type, the time and whether the site's robots.txt allows the URL (recorded, not
enforced: ``scrape()`` is a single fetch), and writes ``benchmarks/results/realworld-<label>.json`` after every target,
so an interrupted run keeps what it has. A target whose robots.txt disallows it is skipped unless ``--ignore-robots`` is passed. Each target is one request per tier (``retries=0``): a flaky site shows up as a
failure, not as a slow success.
A warm-up request to example.com first loads imports and session setup so they are not charged to the first target. It
does NOT warm DNS or TLS for the targets (each is a different host), so every row includes its own connection setup.
"""

import argparse
import asyncio
import json
import time
import urllib.request
import urllib.robotparser
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from benchmarks.common import RESULTS_DIR
from benchmarks.runner import git_commit, use_this_checkout

TARGETS: list[dict[str, str]] = [
    {"id": "wiki_scraping", "category": "static_docs", "url": "https://en.wikipedia.org/wiki/Web_scraping"},
    {"id": "python_docs", "category": "static_docs", "url": "https://docs.python.org/3/library/asyncio.html"},
    {"id": "hacker_news", "category": "news_blog", "url": "https://news.ycombinator.com/"},
    {"id": "bbc_news", "category": "news_blog", "url": "https://www.bbc.com/news"},
    {"id": "books_toscrape", "category": "ecommerce_ssr", "url": "https://books.toscrape.com/"},
    {"id": "amazon_in", "category": "ecommerce_ssr", "url": "https://www.amazon.in/s?k=wireless+mouse"},
    {"id": "quotes_js", "category": "js_spa", "url": "https://quotes.toscrape.com/js/"},
    {"id": "blinkit", "category": "js_spa", "url": "https://blinkit.com/s/?q=milk"},
    {"id": "wiki_gdp_table", "category": "tables", "url": "https://en.wikipedia.org/wiki/List_of_countries_by_GDP_(nominal)"},
    {"id": "imdb_top", "category": "tables", "url": "https://www.imdb.com/chart/top/"},
    {"id": "nowsecure", "category": "antibot", "url": "https://nowsecure.nl/"},
    {"id": "g2_reviews", "category": "antibot", "url": "https://www.g2.com/categories/web-scraping"},
]
WARMUP_URL = "https://example.com/"


def robots_allowed(url: str, agent: str = "omniscrape", timeout: float = 10.0) -> bool | None:
    """True/False from the site's robots.txt, None when it cannot be read."""
    parts = urlsplit(url)
    try:
        req = urllib.request.Request(f"{parts.scheme}://{parts.netloc}/robots.txt", headers={"User-Agent": agent})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            lines = r.read().decode("utf-8", "replace").splitlines()
    except Exception:
        return None
    rp = urllib.robotparser.RobotFileParser()
    rp.parse(lines)
    return rp.can_fetch(agent, url)


async def run_target(t: dict[str, str], allow_stealth: bool, timeout: float, ignore_robots: bool = False) -> dict[str, Any]:
    import omniscrape

    row: dict[str, Any] = {"id": t["id"], "category": t["category"], "url": t["url"],
                           "robots_allowed": await asyncio.to_thread(robots_allowed, t["url"])}
    if row["robots_allowed"] is False and not ignore_robots:
        row.update(ok=False, skipped="robots.txt disallows this URL (pass --ignore-robots to fetch it anyway)", seconds=0.0)
        return row
    start = time.perf_counter()
    try:
        res = await omniscrape.scrape(t["url"], tier=3 if allow_stealth else None, timeout=timeout, retries=0)
    except Exception as exc:
        row.update(ok=False, error=f"{type(exc).__name__}: {str(exc)[:160]}", seconds=round(time.perf_counter() - start, 2))
        return row
    row.update(
        ok=True, status=res.status_code, tier=res.fetcher_tier, seconds=round(time.perf_counter() - start, 2),
        html_kb=round(len(res.html) / 1024, 1), markdown_chars=len(res.markdown or ""),
        fit_markdown_chars=len(res.fit_markdown or ""), content_type=res.content_type,
    )
    try:
        items = omniscrape.extract_listings(res.html, url=res.url)
        row["listing_items"] = len(items)
        row["listing_first_titles"] = [str(i.get("title", ""))[:50] for i in items[:3]]
        row["tables"] = len(omniscrape.extract_tables(res.html))
    except Exception as exc:
        row["extract_error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
    return row


def write_results(path, payload: dict[str, Any]) -> None:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=1), encoding="utf-8")


async def main_async(args: argparse.Namespace) -> dict[str, Any]:
    import omniscrape

    wanted = {x.strip() for x in args.only.split(",") if x.strip()}
    targets = [t for t in TARGETS if not wanted or t["id"] in wanted]
    try:
        await omniscrape.fetch(WARMUP_URL, timeout=15.0)
    except Exception:
        pass
    path = RESULTS_DIR / f"realworld-{args.label}.json"
    out: dict[str, Any] = {"label": args.label, "when": datetime.now().isoformat(timespec="seconds"),
                           "omniscrape": omniscrape.__version__, "source": omniscrape.__file__, "commit": git_commit(),
                           "allow_stealth": args.stealth, "rows": []}
    rows = out["rows"]
    for t in targets:
        row = await run_target(t, args.stealth, args.timeout, args.ignore_robots)
        rows.append(row)
        write_results(path, out)
        flag = "ok " if row.get("ok") else "ERR"
        print(f"{flag} {t['id']:16s} status={row.get('status', '-')} tier={row.get('tier', '-')} md={row.get('markdown_chars', '-')} "
              f"fit={row.get('fit_markdown_chars', '-')} items={row.get('listing_items', '-')} {row.get('seconds', '-')}s "
              f"{row.get('error', '')}", flush=True)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--stealth", action="store_true", help="fetch every target with the stealth tier (tier=3); a blocked page is never escalated automatically")
    ap.add_argument("--only", default="", help="comma-separated target ids")
    ap.add_argument("--label", default="run", help="name used in the output file")
    ap.add_argument("--timeout", type=float, default=45.0)
    ap.add_argument("--ignore-robots", action="store_true", help="fetch targets whose robots.txt disallows them (off by default)")
    args = ap.parse_args()
    use_this_checkout()
    asyncio.run(main_async(args))
    print(f"wrote {RESULTS_DIR / f'realworld-{args.label}.json'}")


if __name__ == "__main__":
    main()
