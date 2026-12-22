"""Markdown suite: main-content Markdown quality on article pages."""

import json
import re
import statistics
import time
from collections import defaultdict
from typing import Any

from benchmarks.common import CORPUS_DIR, leakage, load_corpus, norm_text, read_text, rouge_l, token_prf, words
from benchmarks.corpus.grid_cases import load_grid


def worker(adapter, params: dict[str, Any]) -> dict[str, Any]:
    """mode "fit" (default): the adapter's main-content Markdown. mode "scrape": what ``scrape()`` returns, as
    ``{"markdown", "fit_markdown"}`` (the path users call; Phase 2 changes it, so it is measured separately)."""
    docs = params["docs"]
    scrape = params.get("mode") == "scrape"
    call = adapter.scrape_markdown if scrape else adapter.markdown
    if docs:
        call(read_text(docs[0]["html_path"]), docs[0]["url"])  # warmup
    out = []
    for d in docs:
        html = read_text(d["html_path"])
        t0 = time.perf_counter()
        try:
            md, err = call(html, d["url"]), None
        except Exception as exc:
            md, err = ({} if scrape else ""), f"{type(exc).__name__}: {exc}"
        row: dict[str, Any] = {"id": d["id"], "ms": (time.perf_counter() - t0) * 1000, "error": err}
        if scrape:
            row["outputs"], row["output"] = md, md.get("fit_markdown", "")
        else:
            row["output"] = md
        out.append(row)
    return {"results": out}


_LINK_TARGET = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")


def visible_word_count(html: str) -> int:
    """Words a reader of the page sees: the body without scripts, styles, templates and noscript blocks."""
    import lxml.html

    root = lxml.html.fromstring(html)
    for bad in root.xpath("//script|//style|//noscript|//template|//head"):
        bad.drop_tree()
    return len(words(root.text_content()))


def grid_docs(quick: bool) -> list[dict[str, Any]]:
    """Listing and grid pages with the titles their items have: how much of a card page survives into the Markdown?"""
    from benchmarks.suites.listing import selector_truth

    docs = []
    for d in load_corpus(kind="listing"):
        t = d["truth"]
        titles = [i["title"] for i in selector_truth(t, read_text(d["html_path"]), t["url"])]
        docs.append({"id": d["id"], "split": d["split"], "html_path": d["html_path"], "url": t["url"], "titles": titles,
                     "template": f"clean:{t['template']}", "page_words": visible_word_count(read_text(d["html_path"]))})
    for d in load_grid():
        t = d["truth"]
        docs.append({"id": d["id"], "split": d["split"], "html_path": d["html_path"], "url": t["url"],
                     "titles": [i["title"] for i in t["items"]], "template": f"{t['family']}:{t['template']}",
                     "page_words": visible_word_count(read_text(d["html_path"]))})
    from benchmarks.suites.listing import quick_subset

    return quick_subset(docs, lambda d: (d["split"], d["template"])) if quick else docs


def grid_coverage(docs: list[dict[str, Any]], results: list[dict[str, Any]], key: str | None = None) -> dict[str, Any]:
    """Share of item titles present in the output, per group. ``key`` picks one of a scrape-mode result's outputs
    ("markdown" / "fit_markdown"). ``share_min`` / ``share_mean`` = output words as a share of the page's visible
    words (a page whose output is empty scores 0.0); they show whether a "fit" output is nearly empty."""
    by_id = {r["id"]: r for r in results}
    groups: dict[str, list[tuple[int, int, int, float | None]]] = defaultdict(list)
    for d in docs:
        r = by_id[d["id"]]
        out = norm_text((r.get("outputs") or {}).get(key, "") if key else r["output"])
        n_words = len(words(_LINK_TARGET.sub(r"\1", out)))        # link targets (https, site, slug) are not words a reader sees
        hit = sum(1 for t in d["titles"] if norm_text(t) and norm_text(t) in out)
        share = n_words / max(1, d["page_words"]) if d.get("page_words") else None
        for g in ("all", d["split"], f"template:{d['template']}"):
            groups[g].append((hit, len(d["titles"]), n_words, share))
    res: dict[str, Any] = {}
    for g, rows in sorted(groups.items()):
        entry = {"coverage": round(sum(h for h, _, _, _ in rows) / max(1, sum(n for _, n, _, _ in rows)), 4),
                 "items": sum(n for _, n, _, _ in rows), "pages": len(rows),
                 "out_words_per_page": round(sum(w for _, _, w, _ in rows) / max(1, len(rows)))}
        shares = [s for _, _, _, s in rows if s is not None]
        if shares:
            entry["share_min"], entry["share_mean"] = round(min(shares), 4), round(statistics.mean(shares), 4)
        res[g] = entry
    return res


def has_scrape_path(tool: str) -> bool:
    """True for tools whose adapter can run the full ``scrape()`` pipeline (only OmniScrape)."""
    from benchmarks.adapters import load_adapter

    try:
        return bool(load_adapter(tool).scrape_path)
    except Exception:
        return False


def run(ctx) -> dict[str, Any]:
    vocab = json.loads((CORPUS_DIR / "vocab.json").read_text(encoding="utf-8"))["boilerplate"]
    docs = []
    for d in load_corpus(kind="article"):
        t = d["truth"]
        docs.append({"id": d["id"], "split": d["split"], "html_path": d["html_path"], "url": t["url"],
                     "main_text": t["main_text"], "synthetic": not t.get("handwritten")})
    if ctx.quick:
        docs = docs[::3]
    from benchmarks.runner import tool_summary

    tools: dict[str, Any] = {}
    for tool in ctx.tools_for("markdown"):
        ctx.say(f"  markdown: {tool}")
        res = ctx.run_worker(tool, "markdown", {"docs": [{k: d[k] for k in ("id", "html_path", "url")} for d in docs]})
        entry = tool_summary(res)
        if res.get("ok"):
            by_id = {r["id"]: r for r in res["data"]["results"]}
            groups: dict[str, list[dict[str, float]]] = defaultdict(list)
            samples = {}
            for d in docs:
                r = by_id[d["id"]]
                p, rec, f1 = token_prf(r["output"], d["main_text"])
                m = {"precision": p, "recall": rec, "f1": f1, "rouge_l": rouge_l(r["output"], d["main_text"]),
                     "out_words": len(words(r["output"])), "ref_words": len(words(d["main_text"])), "ms": r["ms"]}
                if d["synthetic"]:
                    m["leakage"] = leakage(r["output"], vocab)
                for g in (d["split"], "all", "handwritten" if not d["synthetic"] else "synthetic"):
                    groups[g].append(m)
                if d["id"] in ("bem_article_00", "hand_article_news"):
                    samples[d["id"]] = r["output"][:1500]
            entry["groups"] = {
                g: {k: round(statistics.mean(m[k] for m in ms if k in m), 4)
                    for k in ("precision", "recall", "f1", "rouge_l", "leakage", "out_words", "ref_words", "ms")
                    if any(k in m for m in ms)} | {"n": len(ms)}
                for g, ms in sorted(groups.items())
            }
            entry["samples"] = samples
            entry["errors"] = [r["error"] for r in res["data"]["results"] if r.get("error")][:5]
            if getattr(ctx, "single", False):     # the scoreboard scores the article pages only
                tools[tool] = entry
                continue
            gdocs = grid_docs(ctx.quick)
            gres = ctx.run_worker(tool, "markdown", {"docs": [{k: d[k] for k in ("id", "html_path", "url")} for d in gdocs]},
                                  tag="grid")
            if gres.get("ok"):
                entry["grid_coverage"] = grid_coverage(gdocs, gres["data"]["results"])
            else:
                entry["grid_error"] = str(gres.get("error", "grid worker failed"))[:300]
            if has_scrape_path(tool):
                gjob = {"docs": [{k: d[k] for k in ("id", "html_path", "url")} for d in gdocs], "mode": "scrape"}
                sres = ctx.run_worker(tool, "markdown", gjob, tag="grid-scrape")
                if sres.get("ok"):
                    entry["grid_coverage_scrape"] = {k: grid_coverage(gdocs, sres["data"]["results"], key=k)
                                                     for k in ("markdown", "fit_markdown")}
                else:
                    entry["grid_scrape_error"] = str(sres.get("error", "scrape worker failed"))[:300]
                ajob = {"docs": [{k: d[k] for k in ("id", "html_path", "url")} for d in docs], "mode": "scrape"}
                ares = ctx.run_worker(tool, "markdown", ajob, tag="article-scrape")
                if ares.get("ok"):
                    a_by_id = {r["id"]: r for r in ares["data"]["results"]}
                    scored: dict[str, list[float]] = defaultdict(list)
                    precisions: list[float] = []
                    ratios: list[float] = []
                    switched = 0
                    for d in docs:
                        out = a_by_id[d["id"]]
                        prec, _, f1 = token_prf(out["output"], d["main_text"])
                        precisions.append(prec)
                        for g in ("all", d["split"]):
                            scored[g].append(f1)
                        both = out.get("outputs") or {}
                        if both.get("markdown"):
                            ratios.append(len(words(both.get("fit_markdown", ""))) / max(1, len(words(both["markdown"]))))
                        switched += both.get("fit_method", "main") != "main"
                    entry["scrape_fit_f1"] = {g: round(statistics.mean(v), 4) for g, v in sorted(scored.items())}
                    ratios.sort()
                    # bloat guards: title coverage is satisfied by dumping the whole page, these are not
                    entry["scrape_fit_bloat"] = {
                        "article_pages_not_main": switched, "precision": round(statistics.mean(precisions), 4),
                        "fit_to_page_p50": round(ratios[len(ratios) // 2], 3) if ratios else None,
                        "fit_to_page_p95": round(ratios[int(len(ratios) * 0.95)], 3) if ratios else None}
                else:
                    entry["scrape_fit_error"] = str(ares.get("error", "scrape worker failed"))[:300]
        tools[tool] = entry
    return {"suite": "markdown", "params": {"docs": len(docs)},
            "notes": ["Reference = exact main text (title + body). Precision/recall are multiset word overlaps.",
                      "Leakage = share of output words from the boilerplate vocabulary (synthetic pages only).",
                      "markdownify and html2text convert the whole page by design (baselines).",
                      "grid_coverage = share of listing/grid item titles found in the Markdown of those pages.",
                      "grid_coverage_scrape / scrape_fit_f1 = the same measured on what scrape() returns "
                      "(markdown and fit_markdown); share_min = smallest output-to-page word share."],
            "tools": tools}
