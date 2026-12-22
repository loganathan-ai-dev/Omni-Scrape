"""Several sites at once, one of them slow: total time, when the fast sites finished, and the order of requests."""

from typing import Any

from benchmarks.site.truth import multi_metrics
from benchmarks.suites._lab import LabServer, each_tool, require_requests, run_job

LATENCY_MS = [20, 20, 20, 300]
CONCURRENCY, PER_SITE = 16, 4


def worker(adapter, params: dict[str, Any]) -> dict[str, Any]:
    pages = adapter.crawl_sites(params["start_urls"], params["max_pages"], params["concurrency"], params["per_domain"],
                                params["workdir"])
    return {"returned": len(pages)}


def run(ctx) -> dict[str, Any]:
    sizes = [100, 100, 100, 24] if ctx.quick else [200, 200, 200, 32]
    slow = len(sizes) - 1
    with LabServer("multi", {"pages": sizes, "latency_ms": LATENCY_MS}, sites=len(sizes)) as lab:
        expected = [set(p) for p in lab.get("/__truth")["expected"]]
        params = {"start_urls": [f"{b}/" for b in lab.bases], "max_pages": sum(map(len, expected)) + 50,
                  "concurrency": CONCURRENCY, "per_domain": PER_SITE}

        def one(tool: str) -> dict[str, Any]:
            lab.get("/__reset")
            entry, res = run_job(ctx, tool, "crawl_multi", params)
            if not res.get("ok"):
                return entry
            return require_requests(entry, multi_metrics(lab.get("/__log"), expected, slow))

        tools = each_tool(ctx, "crawl_multi", one)
    ideal = round(len(expected[slow]) / PER_SITE * LATENCY_MS[slow] / 1000, 2)
    return {"suite": "crawl_multi",
            "params": {"site_pages": sizes, "latency_ms": LATENCY_MS, "concurrency": CONCURRENCY, "per_site": PER_SITE,
                       "slow_site_alone_s": ideal},
            "notes": ["Every time is taken from the server's clock: from its first request to the last new page.",
                      "The slow site is one listing page that links to all of it; the fast sites are pagination chains "
                      "still being discovered when it answers.",
                      "Every tool gets 16 requests in flight, at most 4 per site.",
                      "Plain HTTP for every tool: OmniScrape tier=1, Scrapling FetcherSession, Crawl4AI its HTTP "
                      "strategy."],
            "tools": tools}
