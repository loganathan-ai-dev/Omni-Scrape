"""A crawl of a site where part of the content, and some links, exist only after a script has run."""

from typing import Any

from benchmarks.site.truth import js_metrics
from benchmarks.suites._lab import LabServer, each_tool, require_requests, run_job


def worker(adapter, params: dict[str, Any]) -> dict[str, Any]:
    import time

    t0 = time.perf_counter()
    pages = adapter.crawl_js(params["start_url"], params["max_pages"], params["concurrency"], params["workdir"])
    return {"seconds": time.perf_counter() - t0, "pages": pages}


def run(ctx) -> dict[str, Any]:
    static = scripted = 8 if ctx.quick else 20
    with LabServer("js", {"static": static, "scripted": scripted}) as lab:
        truth = lab.get("/__truth")
        params = {"start_url": lab.bases[0] + "/", "max_pages": static + 2 * scripted + 20, "concurrency": 4}

        def one(tool: str) -> dict[str, Any]:
            lab.get("/__reset")
            entry, res = run_job(ctx, tool, "crawl_js", params)
            if not res.get("ok"):
                return entry
            metrics = js_metrics(lab.get("/__log"), truth["tokens"], set(truth["leaves"]), res["data"]["pages"])
            metrics["seconds"] = round(res["data"]["seconds"], 3)
            return require_requests(entry, metrics)

        tools = each_tool(ctx, "crawl_js", one)
    return {"suite": "crawl_js", "params": {"static_pages": static, "scripted_pages": scripted, "concurrency": 4},
            "notes": ["js_content_found = JavaScript-only texts handed back by the tool plus JavaScript-only pages the "
                      "server saw requested, over both.",
                      "No tool is told which pages need JavaScript. Crawl4AI and Scrapling use their browser session for "
                      "every page; OmniScrape uses tier=None (HTTP first, a browser only when a page needs it)."],
            "tools": tools}
