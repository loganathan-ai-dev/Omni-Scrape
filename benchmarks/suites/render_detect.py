"""render_detect suite: does the tool know when a page needs JavaScript, without paying for a browser when it doesn't?

Positives: client-rendered shells (render corpus). Negatives: look-alikes that are already complete (server-rendered
roots, tracker-heavy articles, tiny and short static pages) AND every static page of the main corpus and the grid
corpus. The two errors cost different things: a miss returns an empty page, a false escalation launches a browser for
a page that was fine. Both are reported; the static pages give the false-escalation rate its large denominator.
Tune on ``dev`` kinds; ``holdout`` kinds are the report. Generated kinds are a self-benchmark.
"""

import time
from collections import defaultdict
from typing import Any

from benchmarks.common import load_corpus, read_text
from benchmarks.corpus.grid_cases import load_grid
from benchmarks.corpus.render_cases import load_render
from benchmarks.suites.listing import quick_subset

STATIC_KINDS = ("static_corpus", "static_grid")


def worker(adapter, params: dict[str, Any]) -> dict[str, Any]:
    docs = params["docs"]
    if docs:
        adapter.needs_js(read_text(docs[0]["html_path"]), docs[0]["url"])  # warmup
    out = []
    for d in docs:
        html = read_text(d["html_path"])
        t0 = time.perf_counter()
        try:
            pred, err = bool(adapter.needs_js(html, d["url"])), None
        except Exception as exc:
            pred, err = False, f"{type(exc).__name__}: {exc}"
        out.append({"id": d["id"], "pred": pred, "ms": (time.perf_counter() - t0) * 1000, "error": err})
    return {"results": out}


def build_docs(quick: bool = False) -> list[dict[str, Any]]:
    docs: list[dict[str, Any]] = []
    for d in load_render():
        t = d["truth"]
        docs.append({"id": d["id"], "split": d["split"], "html_path": d["html_path"], "url": t["url"],
                     "needs_js": t["needs_js"], "kind": t["kind"]})
    for d in load_corpus():
        docs.append({"id": d["id"], "split": d["split"], "html_path": d["html_path"], "url": d["truth"].get("url", ""),
                     "needs_js": False, "kind": "static_corpus"})
    for d in load_grid():
        docs.append({"id": d["id"], "split": d["split"], "html_path": d["html_path"], "url": d["truth"]["url"],
                     "needs_js": False, "kind": "static_grid"})
    if not quick:
        return docs
    # quick = the first page of every generated kind (both splits keep every kind) plus every third static page
    generated = [d for d in docs if d["kind"] not in STATIC_KINDS]
    static = [d for d in docs if d["kind"] in STATIC_KINDS]
    return quick_subset(generated, lambda d: (d["split"], d["kind"])) + static[::3]


def confusion(rows: list[tuple[bool, bool]]) -> dict[str, Any]:
    tp = sum(1 for need, pred in rows if need and pred)
    fn = sum(1 for need, pred in rows if need and not pred)
    fp = sum(1 for need, pred in rows if not need and pred)
    tn = sum(1 for need, pred in rows if not need and not pred)
    out: dict[str, Any] = {"n": len(rows), "tp": tp, "fn": fn, "fp": fp, "tn": tn}
    if tp + fn:
        out["recall"] = round(tp / (tp + fn), 4)
    if tn + fp:
        out["false_escalation_rate"] = round(fp / (tn + fp), 4)
    if tp + fp:
        out["precision"] = round(tp / (tp + fp), 4)
    out["accuracy"] = round((tp + tn) / len(rows), 4) if rows else 0.0
    return out


def run(ctx) -> dict[str, Any]:
    docs = build_docs(ctx.quick)
    from benchmarks.runner import tool_summary

    tools: dict[str, Any] = {}
    for tool in ctx.tools_for("render_detect"):
        ctx.say(f"  render_detect: {tool}")
        res = ctx.run_worker(tool, "render_detect",
                             {"docs": [{k: d[k] for k in ("id", "html_path", "url")} for d in docs]})
        entry = tool_summary(res)
        if res.get("ok"):
            by_id = {r["id"]: r for r in res["data"]["results"]}
            groups: dict[str, list[tuple[bool, bool]]] = defaultdict(list)
            wrong: list[dict[str, Any]] = []
            for d in docs:
                pred = by_id[d["id"]]["pred"]
                row = (d["needs_js"], pred)
                synthetic = d["kind"] not in STATIC_KINDS
                for g in ("all", f"kind:{d['kind']}", f"split:{d['split']}" if synthetic else "split:static"):
                    groups[g].append(row)
                if synthetic:
                    groups[f"synthetic:{d['split']}"].append(row)
                if pred != d["needs_js"]:
                    wrong.append({"id": d["id"], "kind": d["kind"], "needs_js": d["needs_js"], "predicted": pred})
            entry["groups"] = {g: confusion(rows) for g, rows in sorted(groups.items())}
            entry["wrong"] = wrong[:40]
            entry["ms_per_page"] = round(sum(r["ms"] for r in res["data"]["results"]) / max(1, len(docs)), 4)
            entry["errors"] = [r["error"] for r in res["data"]["results"] if r.get("error")][:5]
        tools[tool] = entry
    return {"suite": "render_detect", "params": {"docs": len(docs)},
            "notes": ["Self-benchmark for the generated kinds; toscrape quotes/js is a real page served without JavaScript.",
                      "false_escalation_rate counts static pages (main corpus, grid corpus and generated look-alikes) "
                      "that would have launched a browser."],
            "tools": tools}
