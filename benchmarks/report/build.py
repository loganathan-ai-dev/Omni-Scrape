"""Turn a results directory into flat metrics, a self-contained HTML report and run-to-run diffs."""

import html
import json
from pathlib import Path
from typing import Any, Iterator, Optional

SUITE_TITLES = {
    "parse": "Parsing speed", "extract": "Metadata extraction", "markdown": "Main-content Markdown",
    "adaptive": "Self-healing selectors", "render": "JavaScript rendering", "crawl": "Local crawl",
    "live": "Live sandbox crawl", "listing": "Listing extraction", "render_detect": "JavaScript detection",
    "defense_detect": "Block detection", "crawl_multi": "Several sites, one slow", "crawl_js": "JavaScript crawl",
    "crawl_resume": "Resume after a kill", "crawl_focus": "Focused crawl", "crawl_proxy": "Crawl through proxies",
}

# the numbers of the crawl lab suites that are worth a table row
LAB_METRICS = {
    "crawl_multi": ("total_s", "fast_done_s", "coverage", "duplicate_requests"),
    "crawl_js": ("js_content_found", "js_text_found", "js_links_found", "seconds"),
    "crawl_resume": ("lost_pages", "repeated_pages", "coverage"),
    "crawl_focus": ("pages_to_goal", "found_in_budget"),
    "crawl_proxy": ("delivered_share", "direct_requests", "seconds"),
}

# (label, higher_is_better, format)
METRICS: dict[str, tuple[str, bool, str]] = {
    "docs_per_sec": ("docs/s", True, "{:.1f}"),
    "count_accuracy": ("selector count accuracy", True, "{:.1%}"),
    "recovery_rate": ("recovered", True, "{:.1%}"),
    "wrong_rate": ("wrong element", False, "{:.1%}"),
    "f1": ("F1", True, "{:.3f}"),
    "leakage": ("boilerplate leakage", False, "{:.1%}"),
    "success_rate": ("rendered", True, "{:.1%}"),
    "pages_per_sec": ("pages/s", True, "{:.2f}"),
    "coverage": ("coverage", True, "{:.1%}"),
    "robots_violations": ("robots violations", False, "{:.0f}"),
    "duplicate_requests": ("duplicate requests", False, "{:.0f}"),
    "flaky_recovered": ("flaky pages recovered", True, "{:.0f}"),
    "peak_rss_mb": ("peak memory MB", False, "{:.0f}"),
    "ok_ratio": ("HTTP 2xx", True, "{:.1%}"),
    "exact": ("exact item count", True, "{:.1%}"),
    "recall": ("recall", True, "{:.1%}"),
    "chrome": ("chrome reported as items", False, "{:.1%}"),
    "false_escalation_rate": ("static pages sent to a browser", False, "{:.1%}"),
    "block_recall": ("blocked pages found", True, "{:.1%}"),
    "block_precision": ("block precision", True, "{:.1%}"),
    "vendor_accuracy": ("vendor named correctly", True, "{:.1%}"),
    "false_positives": ("pages wrongly flagged as blocked", False, "{:.0f}"),
    "isb_block_recall": ("is_blocked: blocked pages found", True, "{:.1%}"),
    "isb_block_precision": ("is_blocked: block precision", True, "{:.1%}"),
    "isb_false_positives": ("is_blocked: pages wrongly flagged", False, "{:.0f}"),
    "grid_coverage": ("grid titles in Markdown", True, "{:.1%}"),
    "exact_items": ("exact and correct items", True, "{:.1%}"),
    "url_acc": ("item link accuracy", True, "{:.1%}"),
    "price_acc": ("item price accuracy", True, "{:.1%}"),
    "grid_coverage_scrape": ("grid titles in scrape() output", True, "{:.1%}"),
    "fit_share_min": ("smallest fit_markdown share of page text", True, "{:.1%}"),
    "scrape_fit_f1": ("scrape() fit_markdown F1", True, "{:.3f}"),
    "fit_bloat": ("scrape() fit_markdown bloat guard", False, "{:.3f}"),
    "scrape_fit_precision": ("scrape() fit_markdown precision", True, "{:.3f}"),
    "cold_pages_per_sec": ("pages/s, cold start", True, "{:.2f}"),
    "steady_pages_per_sec": ("pages/s, steady", True, "{:.2f}"),
    "steady_cpu_ms_per_page": ("processor ms per page", False, "{:.2f}"),
    "total_s": ("total seconds", False, "{:.2f}"),
    "fast_done_s": ("fast sites finished after s", False, "{:.2f}"),
    "seconds": ("seconds", False, "{:.2f}"),
    "js_content_found": ("script-only content found", True, "{:.1%}"),
    "js_text_found": ("script-only text found", True, "{:.1%}"),
    "js_links_found": ("script-only links followed", True, "{:.1%}"),
    "lost_pages": ("pages lost", False, "{:.0f}"),
    "repeated_pages": ("pages fetched twice", False, "{:.0f}"),
    "pages_to_goal": ("pages to find 20 relevant", False, "{:.0f}"),
    "found_in_budget": ("found in the first quarter", True, "{:.1%}"),
    "delivered_share": ("pages delivered", True, "{:.1%}"),
    "direct_requests": ("requests that skipped the proxies", False, "{:.0f}"),
}


def load(result_dir: Path) -> dict[str, Any]:
    out: dict[str, Any] = {"dir": str(result_dir), "suites": {}}
    meta = result_dir / "meta.json"
    out["meta"] = json.loads(meta.read_text(encoding="utf-8")) if meta.exists() else {}
    for path in sorted(result_dir.glob("*.json")):
        if path.name in ("meta.json",) or path.stem.startswith("adaptive_cases"):
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        if "tools" in data:
            out["suites"][data.get("suite", path.stem)] = data
    return out


def flatten(run: dict[str, Any]) -> Iterator[tuple[str, str, str, float]]:
    """Yield (suite, tool, metric_key, value). Metric keys are stable across runs."""
    for suite, data in run["suites"].items():
        for tool, e in data["tools"].items():
            if not e.get("ok"):
                continue
            if e.get("peak_rss_mb") is not None:
                yield suite, tool, "peak_rss_mb", e["peak_rss_mb"]
            if suite == "parse":
                yield suite, tool, "docs_per_sec", e.get("docs_per_sec", 0)
                yield suite, tool, "count_accuracy", e.get("count_accuracy", 0)
            elif suite == "extract":
                for g in ("holdout:product", "holdout:article", "all"):
                    if g in e.get("groups", {}):
                        yield suite, tool, f"f1[{g}]", e["groups"][g]["f1"]
            elif suite == "markdown":
                if e.get("grid_coverage", {}).get("all") is not None:
                    yield suite, tool, "grid_coverage", e["grid_coverage"]["all"]["coverage"]
                for k, g in e.get("grid_coverage_scrape", {}).items():          # markdown / fit_markdown of scrape()
                    if g.get("all") is not None:
                        yield suite, tool, f"grid_coverage_scrape[{k}]", g["all"]["coverage"]
                fit_all = e.get("grid_coverage_scrape", {}).get("fit_markdown", {}).get("all", {})
                if "share_min" in fit_all:
                    yield suite, tool, "fit_share_min", fit_all["share_min"]
                if "all" in e.get("scrape_fit_f1", {}):
                    yield suite, tool, "scrape_fit_f1[all]", e["scrape_fit_f1"]["all"]
                for k, v in e.get("scrape_fit_bloat", {}).items():
                    if v is not None:
                        yield suite, tool, ("scrape_fit_precision" if k == "precision" else f"fit_bloat[{k}]"), v
                for g in ("holdout", "handwritten", "all"):
                    if g in e.get("groups", {}):
                        yield suite, tool, f"f1[{g}]", e["groups"][g].get("f1", 0)
                if "leakage" in e.get("groups", {}).get("all", {}):
                    yield suite, tool, "leakage", e["groups"]["all"]["leakage"]
            elif suite == "adaptive":
                g = e.get("groups", {}).get("all")
                if g:
                    yield suite, tool, "recovery_rate", g["recovery_rate"]
                    yield suite, tool, "wrong_rate", g["wrong"] / g["n"] if g["n"] else 0
                for k, g in e.get("groups", {}).items():
                    if k.startswith("mutation:"):
                        yield suite, tool, f"recovery_rate[{k[9:]}]", g["recovery_rate"]
            elif suite == "render":
                yield suite, tool, "success_rate", e.get("success_rate", 0)
                yield suite, tool, "pages_per_sec", e.get("pages_per_sec", 0)
            elif suite == "crawl":
                for k in ("pages_per_sec", "cold_pages_per_sec", "steady_pages_per_sec", "steady_cpu_ms_per_page", "coverage", "robots_violations",
                          "duplicate_requests", "flaky_recovered"):
                    if e.get(k) is not None:
                        yield suite, tool, k, e[k]
            elif suite in LAB_METRICS:
                for k in LAB_METRICS[suite]:
                    if e.get(k) is not None:
                        yield suite, tool, k, e[k]
            elif suite == "listing":
                for g in ("all", "dev", "holdout"):
                    for k in ("f1", "exact", "exact_items", "recall"):
                        if k in e.get("groups", {}).get(g, {}):
                            yield suite, tool, f"{k}[{g}]", e["groups"][g][k]
                for k in ("url_acc", "price_acc"):
                    if k in e.get("groups", {}).get("all", {}):
                        yield suite, tool, f"{k}[all]", e["groups"]["all"][k]
                if "chrome" in e.get("groups", {}).get("all", {}):
                    yield suite, tool, "chrome", e["groups"]["all"]["chrome"]
            elif suite == "render_detect":
                for g in ("synthetic:dev", "synthetic:holdout"):
                    if "recall" in e.get("groups", {}).get(g, {}):
                        yield suite, tool, f"recall[{g[10:]}]", e["groups"][g]["recall"]
                for g in ("synthetic:dev", "synthetic:holdout", "kind:static_corpus", "split:static", "kind:tiny_static"):
                    if "false_escalation_rate" in e.get("groups", {}).get(g, {}):
                        yield suite, tool, f"false_escalation_rate[{g}]", e["groups"][g]["false_escalation_rate"]
            elif suite == "defense_detect":
                for g in ("dev", "realish", "realish2", "holdout", "all"):
                    gr = e.get("groups", {}).get(g, {})
                    if g != "all":
                        for src, dst in (("recall", "block_recall"), ("precision", "block_precision"),
                                         ("vendor_accuracy", "vendor_accuracy")):
                            if src in gr:
                                yield suite, tool, f"{dst}[{g}]", gr[src]
                    for k in ("fp_hard_negative", "fp_static_corpus", "fp_static_grid", "fp_render"):
                        if k in gr:
                            yield suite, tool, f"false_positives[{g}:{k[3:]}]", gr[k]
                        if f"isb_{k}" in gr:
                            yield suite, tool, f"isb_false_positives[{g}:{k[3:]}]", gr[f"isb_{k}"]
                    for src, dst in (("isb_recall", "isb_block_recall"), ("isb_precision", "isb_block_precision")):
                        if src in gr:
                            yield suite, tool, f"{dst}[{g}]", gr[src]
            elif suite == "live":
                for name, t in e.get("targets", {}).items():
                    if "pages_per_sec" in t:
                        yield suite, tool, f"pages_per_sec[{name}]", t["pages_per_sec"]
                        yield suite, tool, f"ok_ratio[{name}]", t["ok_ratio"]


def _meta_for(key: str) -> tuple[str, bool, str]:
    base = key.split("[")[0]
    label, hib, fmt = METRICS.get(base, (key, True, "{:.3f}"))
    return (label + (key[len(base):] if "[" in key else ""), hib, fmt)


def _doc_counts(run: dict[str, Any]) -> dict[str, Any]:
    return {s: d.get("params", {}).get("docs") for s, d in run["suites"].items()}


def compare(base_dir: Path, new_dir: Path) -> list[str]:
    base_run, new_run = load(base_dir), load(new_dir)
    a = {(s, t, k): v for s, t, k, v in flatten(base_run)}
    b = {(s, t, k): v for s, t, k, v in flatten(new_run)}
    na, nb = _doc_counts(base_run), _doc_counts(new_run)
    warn = [f"warning: {s} was run on {na[s]} documents in the baseline and {nb[s]} in the new run "
            f"(a --quick run?): the change column mixes a different document set with a different tool"
            for s in sorted(set(na) & set(nb)) if na[s] != nb[s]]
    lines = warn + [f"{'suite':9s} {'tool':16s} {'metric':34s} {'base':>10s} {'new':>10s} {'change':>9s}"]
    for key in sorted(set(a) & set(b)):
        s, t, k = key
        label, hib, fmt = _meta_for(k)
        old, new = a[key], b[key]
        if old == new:
            continue
        pct = (new - old) / old * 100 if old else float("inf")
        better = (new > old) == hib
        lines.append(f"{s:9s} {t:16s} {label:34s} {fmt.format(old):>10s} {fmt.format(new):>10s} "
                     f"{pct:+8.1f}% {'better' if better else 'worse'}")
    for key in sorted(set(b) - set(a)):
        s, t, k = key
        lines.append(f"{s:9s} {t:16s} {_meta_for(k)[0]:34s} {'-':>10s} {_meta_for(k)[2].format(b[key]):>10s}  (new)")
    return lines if len(lines) > len(warn) + 1 else warn + ["no differences"]


# --------------------------------------------------------------------------- html
CSS = """
:root{--bg:#f7f8f6;--fg:#1c2421;--muted:#5d6b64;--line:#dfe4df;--card:#fff;--head:#eef1ed;--best:#e1f0e6;--bestfg:#17623a;--bad:#a1322a}
@media (prefers-color-scheme: dark){:root:not([data-theme="light"]){--bg:#141a17;--fg:#e6ebe7;--muted:#9aa9a0;--line:#2a3530;--card:#1b231f;--head:#222c27;--best:#1f3a2b;--bestfg:#8fd8ad;--bad:#f08a80;color-scheme:dark}}
:root[data-theme="dark"]{--bg:#141a17;--fg:#e6ebe7;--muted:#9aa9a0;--line:#2a3530;--card:#1b231f;--head:#222c27;--best:#1f3a2b;--bestfg:#8fd8ad;--bad:#f08a80;color-scheme:dark}
body{background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,sans-serif;padding-block:24px;padding-left:max(16px,env(safe-area-inset-left,0px));padding-right:max(16px,env(safe-area-inset-right,0px))}
main{max-width:1000px;margin:0 auto}h1{font-size:1.6rem;margin:0 0 4px}h2{font-size:1.15rem;margin:28px 0 6px}
p.sub,p.note{color:var(--muted);margin:2px 0}p.note{font-size:.88rem}
.wrap{overflow-x:auto;border:1px solid var(--line);border-radius:6px;background:var(--card);margin-top:8px}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
th,td{padding:7px 12px;text-align:right;border-bottom:1px solid var(--line);white-space:nowrap}
th:first-child,td:first-child{text-align:left}thead th{background:var(--head);font-weight:600}
tr:last-child td{border-bottom:0}td.best{background:var(--best);color:var(--bestfg);font-weight:600}
td.fail{color:var(--bad);white-space:normal;text-align:left}
"""


def _table(suite: str, run: dict[str, Any]) -> str:
    rows = [(t, k, v) for s, t, k, v in flatten(run) if s == suite]
    if not rows:
        return "<p class='note'>No results.</p>"
    tools = list(dict.fromkeys(t for t, _, _ in rows))
    keys = list(dict.fromkeys(k for _, k, _ in rows))
    val = {(t, k): v for t, k, v in rows}
    head = "".join(f"<th>{html.escape(t)}</th>" for t in tools)
    body = []
    for k in keys:
        label, hib, fmt = _meta_for(k)
        present = {t: val[(t, k)] for t in tools if (t, k) in val}
        best = (max if hib else min)(present.values()) if len(present) > 1 else None
        cells = "".join(
            f"<td class='{'best' if best is not None and present.get(t) == best else ''}'>"
            f"{fmt.format(present[t]) if t in present else '&ndash;'}</td>" for t in tools)
        body.append(f"<tr><td>{html.escape(label)}</td>{cells}</tr>")
    failed = [(t, e.get("error") or "skipped") for t, e in run["suites"][suite]["tools"].items() if not e.get("ok")]
    fail_html = "".join(f"<p class='note'><b>{html.escape(t)}</b> did not run: {html.escape(str(err))[:240]}</p>"
                        for t, err in failed)
    return f"<div class='wrap'><table><thead><tr><th>metric</th>{head}</tr></thead><tbody>{''.join(body)}</tbody></table></div>{fail_html}"


def build_report(result_dir: Path, baseline: Optional[Path] = None) -> Path:
    run = load(result_dir)
    meta = run["meta"]
    m = meta.get("machine", {})
    parts = [f"<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
             f"<title>OmniScrape benchmark</title><style>{CSS}</style></head><body><main>",
             f"<h1>OmniScrape benchmark</h1><p class='sub'>Run {html.escape(str(meta.get('run_id', result_dir.name)))} "
             f"&middot; commit {html.escape(str(m.get('git_commit', '?')))}"
             f"{' (uncommitted changes)' if m.get('git_dirty') else ''} &middot; {html.escape(str(m.get('platform', '')))} "
             f"&middot; {m.get('cpu_count', '?')} CPUs &middot; {m.get('ram_gb', '?')} GB RAM</p>",
             "<p class='note'>Green cells mark the best value in a row. Each tool ran in its own isolated environment and process.</p>"]
    for suite, data in run["suites"].items():
        versions = ", ".join(f"{t} {e.get('version', '')}".strip() for t, e in data["tools"].items() if e.get("ok"))
        parts.append(f"<h2>{html.escape(SUITE_TITLES.get(suite, suite))}</h2><p class='sub'>{html.escape(versions)}</p>")
        parts.append(_table(suite, run))
        for note in data.get("notes", []):
            parts.append(f"<p class='note'>{html.escape(note)}</p>")
    if baseline:
        parts.append("<h2>Change since baseline</h2><div class='wrap'><pre style='margin:0;padding:12px;overflow-x:auto'>"
                     + html.escape("\n".join(compare(baseline, result_dir))) + "</pre></div>")
    parts.append("</main></body></html>")
    out = result_dir / "report.html"
    out.write_text("".join(parts), encoding="utf-8")
    return out
