"""One topic hidden among others: how many pages does a tool fetch before it has found enough relevant ones?"""

from typing import Any

from benchmarks.site.truth import focus_metrics
from benchmarks.suites._lab import LabServer, each_tool, require_requests, run_job

GOAL = 20
BUDGET_SHARE = 0.25


def worker(adapter, params: dict[str, Any]) -> dict[str, Any]:
    pages = adapter.crawl_focus(params["start_url"], params["keywords"], params["max_pages"], params["concurrency"],
                                params["workdir"])
    return {"returned": len(pages)}


def run(ctx) -> dict[str, Any]:
    with LabServer("focus", {"latency_ms": 5}) as lab:
        truth = lab.get("/__truth")
        total, relevant = len(truth["expected"][0]), set(truth["relevant"])
        budget = int(total * BUDGET_SHARE)
        params = {"start_url": lab.bases[0] + "/", "keywords": truth["keywords"], "max_pages": total + 20,
                  "concurrency": 4}

        def one(tool: str) -> dict[str, Any]:
            lab.get("/__reset")
            entry, res = run_job(ctx, tool, "crawl_focus", params)
            if not res.get("ok"):
                return entry
            return require_requests(entry, focus_metrics(lab.get("/__log"), relevant, GOAL, budget))

        tools = each_tool(ctx, "crawl_focus", one)
    return {"suite": "crawl_focus",
            "params": {"pages": total, "relevant": len(relevant), "goal": GOAL, "budget": budget, "concurrency": 4},
            "notes": ["pages_to_goal = distinct pages the server had served when the 20th relevant page went out "
                      "(none if the crawl ended first). found_in_budget = share of the 20 found in the first quarter "
                      "of the site.",
                      "Every tool that can prioritise gets the same two keywords and only addresses to judge by.",
                      "OmniScrape: CrawlEngine(focus=KeywordScorer(keywords, link_text=False)). By default it also "
                      "reads the text of each link; that is switched off here so that every tool has the same information.",
                      "Plain HTTP for every tool: OmniScrape tier=1, Scrapling FetcherSession, Crawl4AI its HTTP "
                      "strategy."],
            "tools": tools}
