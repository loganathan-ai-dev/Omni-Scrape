"""A list of pages fetched through forwarding proxies with (made-up) credentials, 30% of them dead and some slow."""

import random
from typing import Any

from benchmarks.site.truth import proxy_metrics
from benchmarks.suites._lab import LabServer, each_tool, free_ports, require_requests, run_job

USER, PASSWORD = "bench-user", "made-up-password"
PROXIES, DEAD, SLOW, SLOW_DELAY_S = 10, 3, 2, 0.3


def proxy_specs(ports: list[int], seed: int = 11) -> list[dict[str, Any]]:
    """Two refused and one dropping proxy (30% dead), two slow ones, five quick ones, in a seeded random order."""
    states = ["refused"] * (DEAD - 1) + ["drop"] + ["slow"] * SLOW + ["ok"] * (len(ports) - DEAD - SLOW)
    random.Random(seed).shuffle(states)
    return [{"port": port, "state": "ok" if state == "slow" else state, "delay": SLOW_DELAY_S if state == "slow" else 0.0}
            for port, state in zip(ports, states)]


def worker(adapter, params: dict[str, Any]) -> dict[str, Any]:
    import time

    t0 = time.perf_counter()
    pages = adapter.crawl_proxy(params["urls"], params["proxies"], params["concurrency"], params["attempts"],
                                params["workdir"])
    return {"seconds": time.perf_counter() - t0, "pages": [{"url": p["url"], "status": p["status"]} for p in pages]}


def run(ctx) -> dict[str, Any]:
    n = 60 if ctx.quick else 200
    specs = proxy_specs(free_ports(PROXIES))
    config = {"pages": n, "proxies": specs, "user": USER, "password": PASSWORD, "latency_ms": 5}
    with LabServer("proxy", config) as lab:
        expected = set(lab.get("/__truth")["expected"][0])
        params = {"urls": [lab.bases[0] + f"/item/{i}" for i in range(n)],
                  "proxies": [f"http://{USER}:{PASSWORD}@127.0.0.1:{s['port']}" for s in specs],
                  "concurrency": 8, "attempts": len(specs)}

        def one(tool: str) -> dict[str, Any]:
            lab.get("/__reset")
            entry, res = run_job(ctx, tool, "crawl_proxy", params)
            if not res.get("ok"):
                return entry
            returned = {"/" + p["url"].split("://", 1)[-1].partition("/")[2]
                        for p in res["data"]["pages"] if 200 <= int(p["status"] or 0) < 300}
            metrics = proxy_metrics(lab.get("/__log"), expected, returned)
            metrics["seconds"] = round(res["data"]["seconds"], 3)
            return require_requests(entry, metrics)

        tools = each_tool(ctx, "crawl_proxy", one)
    return {"suite": "crawl_proxy",
            "params": {"pages": n, "proxies": PROXIES, "dead": DEAD, "slow": SLOW, "slow_delay_s": SLOW_DELAY_S,
                       "concurrency": 8, "attempts_per_page": len(specs)},
            "notes": ["delivered = the site served the page to a live proxy and the tool handed it back with a 2xx status.",
                      "direct_requests counts requests that skipped the proxies (the real address would leak).",
                      "Every tool may try as many times per page as there are proxies, with no retry delay.",
                      "Plain HTTP for every tool: OmniScrape tier=1, Scrapling FetcherSession, Crawl4AI its HTTP "
                      "strategy."],
            "tools": tools}
