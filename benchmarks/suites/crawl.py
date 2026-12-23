"""Crawl suite: full crawl of the local test site; ground truth measured server-side."""

import json
import socket
import statistics
import subprocess
import sys
import time
import urllib.request
from typing import Any

from benchmarks.common import REPO_ROOT


def worker(adapter, params: dict[str, Any]) -> dict[str, Any]:
    import tempfile

    with tempfile.TemporaryDirectory(prefix="crawl-", ignore_cleanup_errors=True) as workdir:
        t0, cpu0 = time.perf_counter(), time.process_time()
        pages = adapter.crawl(params["start_url"], params["max_pages"], params["concurrency"], params["obey_robots"], workdir)
        # every tool crawls inside this process here, so its processor time is the tool's whole work
        return {"seconds": time.perf_counter() - t0, "cpu_seconds": time.process_time() - cpu0, "pages": pages}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class SiteServer:
    def __init__(self, pages: int = 300, latency: tuple[float, float] = (5.0, 25.0)):
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "benchmarks.site.server", "--port", str(self.port), "--pages", str(pages),
             "--latency-min", str(latency[0]), "--latency-max", str(latency[1])],
            cwd=str(REPO_ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        for _ in range(100):
            try:
                self.get("/__meta")
                return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("test site did not start")

    def get(self, path: str) -> dict[str, Any]:
        with urllib.request.urlopen(self.base + path, timeout=5) as r:
            return json.loads(r.read())

    def stop(self) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()


def run(ctx) -> dict[str, Any]:
    """Two measurements per tool. Cold: a 300-page crawl in a fresh process, imports included. Steady: a ten times larger
    crawl timed on the server's clock, so start-up is outside the window."""
    n_pages = 120 if ctx.quick else 300
    steady_pages = 1000 if ctx.quick else 3000
    repeats = 1 if ctx.quick or getattr(ctx, "single", False) else min(3, ctx.repeats)
    small = _crawl_site(ctx, n_pages, repeats, "run")
    large = _crawl_site(ctx, steady_pages, repeats, "steady")
    tools: dict[str, Any] = {}
    for tool in ctx.tools_for("crawl"):
        entry, runs = small["tools"][tool]
        big, big_runs = large["tools"][tool]
        if runs:
            med = sorted(runs, key=lambda r: r["seconds"])[len(runs) // 2]
            entry.update({k: med[k] for k in med})
            entry["peak_rss_mb"] = max(r["peak_rss_mb"] or 0 for r in runs)
            entry["seconds_all_runs"] = [r["seconds"] for r in runs]
            entry["pages_per_sec_stdev"] = round(statistics.pstdev([r["pages_per_sec"] for r in runs]), 2)
        rated = [r for r in big_runs if r["steady_pages_per_sec"]]
        if rated:
            med = sorted(rated, key=lambda r: r["steady_pages_per_sec"])[len(rated) // 2]
            entry["steady_pages_per_sec"] = med["steady_pages_per_sec"]
            entry["steady_coverage"] = min(r["coverage"] for r in big_runs)
            entry["steady_peak_rss_mb"] = max(r["peak_rss_mb"] or 0 for r in big_runs)
            entry["steady_cpu_ms_per_page"] = round(statistics.median(r["cpu_ms_per_page"] for r in big_runs), 3)
        else:
            entry["steady_error"] = big.get("error") or "no steady-state measurement"
        tools[tool] = entry
    return {"suite": "crawl",
            "params": {"site_pages": n_pages, "expected_allowed": small["expected"], "steady_site_pages": steady_pages,
                       "concurrency": 8, "latency_ms": "5-25 per request", "repeats": repeats, "obey_robots": True},
            "notes": ["Coverage, duplicates and robots violations are counted by the server, not by the tool.",
                      "Flaky pages return HTTP 500 once; recovered = fetched again successfully.",
                      "pages_per_sec times the crawl call; cold_pages_per_sec adds the import of the tool; "
                      "steady_pages_per_sec is measured on the server between 10% and 95% of the large crawl's requests.",
                      "The site answers after 5-25 ms with 8 requests at once, which caps steady_pages_per_sec for every fast tool; "
                      "steady_cpu_ms_per_page (processor time of the crawl call per page) is the tool's own cost.",
                      "Plain HTTP for every tool: OmniScrape tier=1, Scrapling FetcherSession, Crawl4AI its HTTP strategy "
                      "with prefetch mode and no per-domain delay."],
            "tools": tools}


def _crawl_site(ctx, n_pages: int, repeats: int, label: str) -> dict[str, Any]:
    from benchmarks.runner import tool_summary

    server = SiteServer(pages=n_pages)
    try:
        meta = server.get("/__meta")
        params = {"start_url": server.base + "/", "max_pages": meta["expected_allowed"] + 50,
                  "concurrency": 8, "obey_robots": True}
        tools: dict[str, Any] = {}
        for tool in ctx.tools_for("crawl"):
            runs: list[dict[str, Any]] = []
            entry: dict[str, Any] = {}
            for i in range(repeats):
                ctx.say(f"  crawl: {tool} {label} {i + 1}/{repeats}")
                server.get("/__reset")
                res = ctx.run_worker(tool, "crawl", params, timeout=900, tag=f"{label}{i + 1}")
                entry = tool_summary(res)
                if not res.get("ok"):
                    break
                stats = server.get("/__stats")
                if not stats["total_requests"]:
                    entry.update({"ok": False, "error": "no request reached the site"})
                    break
                secs = res["data"]["seconds"]
                cold = secs + (res.get("import_seconds") or 0.0)
                runs.append({**stats, "seconds": round(secs, 3), "peak_rss_mb": res.get("peak_rss_mb"),
                             "pages_per_sec": round(stats["unique_allowed_fetched"] / secs, 2) if secs else 0.0,
                             "cold_seconds": round(cold, 3),
                             "cold_pages_per_sec": round(stats["unique_allowed_fetched"] / cold, 2) if cold else 0.0,
                             "cpu_ms_per_page": round(1000 * res["data"]["cpu_seconds"] / (stats["unique_allowed_fetched"] or 1), 3),
                             "pages_returned": len(res["data"]["pages"])})
            tools[tool] = (entry, runs)
    finally:
        server.stop()
    return {"tools": tools, "expected": meta["expected_allowed"]}
