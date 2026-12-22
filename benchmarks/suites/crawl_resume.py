"""A crawl killed half-way (the process tree, at an exact page count) and started again: lost and repeated pages."""

import tempfile
from typing import Any

from benchmarks.site.truth import resume_metrics
from benchmarks.suites._lab import LabServer, each_tool, require_requests, run_job

SETTLE_S = 1.5   # after the server stops answering: time to process and checkpoint what was already served


def worker(adapter, params: dict[str, Any]) -> dict[str, Any]:
    pages = adapter.crawl_resumable(params["start_url"], params["max_pages"], params["concurrency"], params["workdir"])
    return {"returned": len(pages)}


def run(ctx) -> dict[str, Any]:
    n = 120 if ctx.quick else 300
    stop_at = (n + 1) // 2
    with LabServer("resume", {"pages": n, "hold_after": stop_at, "latency_ms": 10}) as lab:
        expected = set(lab.get("/__truth")["expected"][0])

        def one(tool: str) -> dict[str, Any]:
            lab.get("/__reset")
            with tempfile.TemporaryDirectory(prefix="resume-", ignore_cleanup_errors=True) as workdir:
                params = {"start_url": lab.bases[0] + "/", "max_pages": len(expected) + 50, "concurrency": 4,
                          "workdir": workdir}

                def stopped() -> bool:
                    state = lab.get("/__state")
                    return state["held"] > 0 and state["gate_age"] >= SETTLE_S

                entry, res = run_job(ctx, tool, "crawl_resume", params, tag="first", kill_when=stopped)
                if not res.get("killed"):
                    if res.get("ok"):
                        entry.update({"ok": False, "error": "the first run ended before the stop point"})
                    return entry
                lab.get("/__release")
                entry, res = run_job(ctx, tool, "crawl_resume", params, tag="second")
            if not res.get("ok"):
                return entry
            metrics = resume_metrics(lab.get("/__log"), expected)
            metrics["stopped_after"] = stop_at
            return require_requests(entry, metrics)

        tools = each_tool(ctx, "crawl_resume", one)
    return {"suite": "crawl_resume", "params": {"pages": len(expected), "killed_after": stop_at, "concurrency": 4},
            "notes": ["The first run's process tree is killed (no clean shutdown) after the server has served half of the "
                      "pages and gone quiet; the second run uses the same working directory.",
                      "Pages in flight at the kill were never served, so fetching them again is not a repeat.",
                      "Plain HTTP for every tool: OmniScrape tier=1, Scrapling FetcherSession, Crawl4AI its HTTP "
                      "strategy."],
            "tools": tools}
