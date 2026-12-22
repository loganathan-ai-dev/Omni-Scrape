"""defense_detect suite: does the tool recognise an anti-bot block, challenge or CAPTCHA, and ONLY those?

Positives: block, challenge, CAPTCHA and rate-limit responses (``corpus/defense_cases.py``: Cloudflare, DataDome,
PerimeterX, Kasada, AWS WAF, Akamai, Imperva and vendors the detector has no name for, on 200/202/403/405/429/503, some
of them header-only). Negatives: hard look-alikes from the same corpus (forms with a CAPTCHA widget, articles about
CAPTCHAs, ordinary pages with the vendor's script or CDN headers, a maintenance 503, a 404, a 202 API reply) AND every
static page of the main corpus, the grid corpus and the render corpus (served as plain 200 pages). Tune on ``dev``;
``holdout`` is written in other styles and wording and is the report. The defense pages are hand-written, so this is a
self-benchmark and says so wherever it is quoted.

The ``dev`` split also holds two sets of pages independent reviewers wrote like real vendor and site output: 57 in
``corpus/defense_realish.py`` (truth field ``source: realish``) and 54 in ``corpus/defense_realish2.py`` (``source: realish2``, from
the final whole-change review). They are part of ``dev`` and are also reported as the separate groups ``realish`` and
``realish2``. Pages a reviewer judged ambiguous (a default nginx 403, ModSecurity's deny, a Queue-it waiting room, ...) are not
in the corpus. Both sets tuned the detector, so they are dev data; ``holdout`` is the report.

Per split it reports: blocked precision and recall, vendor accuracy on the positives (also split into vendors the
detector already names and the ones it does not name yet, i.e. ``imperva`` and ``unknown``), kind accuracy when the
detector says why, and false positives per negative group (hard negatives, static corpus, static grid, render corpus).
The same numbers are also computed for ``strategies.is_blocked`` (``isb_*`` keys), the check escalation really uses:
it counts every 403 and 503 as blocked by design, so its false positives on the maintenance 503 are expected.

The detector is called through the adapter: ``diagnose_block`` when it exists (it also returns the kind and the evidence),
otherwise ``detect_defense``. Vendors the current code cannot name simply come out as misses.
"""

import time
from collections import defaultdict
from typing import Any

from benchmarks.common import load_corpus, read_text
from benchmarks.corpus.defense_cases import load_defense
from benchmarks.corpus.grid_cases import load_grid
from benchmarks.corpus.render_cases import load_render

NEGATIVE_GROUPS = ("hard_negative", "static_corpus", "static_grid", "render")
NAMED_BEFORE = frozenset({"cloudflare", "datadome", "akamai", "perimeterx", "kasada", "aws_waf"})
PLAIN_PAGE_HEADERS = {"content-type": "text/html; charset=utf-8"}


def worker(adapter, params: dict[str, Any]) -> dict[str, Any]:
    docs = params["docs"]
    if docs:
        d = docs[0]
        adapter.diagnose(d["status"], d["headers"], read_text(d["html_path"]))  # warmup
    out = []
    for d in docs:
        body = read_text(d["html_path"])
        t0 = time.perf_counter()
        try:
            r, err = adapter.diagnose(d["status"], d["headers"], body), None
        except Exception as exc:
            r, err = {"system": "none", "kind": None, "evidence": None, "is_blocked": None}, f"{type(exc).__name__}: {exc}"
        out.append({"id": d["id"], "system": r["system"], "kind": r.get("kind"), "evidence": r.get("evidence"),
                    "is_blocked": r.get("is_blocked"), "via": r.get("via"),
                    "ms": (time.perf_counter() - t0) * 1000, "error": err})
    return {"results": out}


def build_docs(quick: bool = False) -> list[dict[str, Any]]:
    docs: list[dict[str, Any]] = []
    for d in load_defense():
        t = d["truth"]
        docs.append({"id": d["id"], "split": d["split"], "html_path": d["html_path"], "status": t["status"],
                     "headers": t["headers"], "group": t["group"], "vendor": t["vendor"], "blocked": t["blocked"],
                     "system": t["system"], "kind": t["kind"], "source": t.get("source", "")})
    others = [("static_corpus", d, "static_corpus") for d in load_corpus()]
    others += [("static_grid", d, "static_grid") for d in load_grid()]
    others += [("render", d, "render") for d in load_render()]
    for group, d, _ in others:
        docs.append({"id": d["id"], "split": d["split"], "html_path": d["html_path"], "status": 200,
                     "headers": dict(PLAIN_PAGE_HEADERS), "group": group, "vendor": "none", "blocked": False,
                     "system": "none", "kind": "none", "source": ""})
    if not quick:
        return docs
    # quick = every defense case (the corpus is small and every false positive matters), plus every third static/grid/render page
    own = [d for d in docs if d["group"] in ("positive", "hard_negative")]
    rest = [d for d in docs if d["group"] not in ("positive", "hard_negative")]
    return own + rest[::3]


def _rate(num: int, den: int) -> float:
    return round(num / den, 4) if den else 0.0


def score(rows: list[dict[str, Any]], key_blocked: str = "blocked_pred") -> dict[str, Any]:
    """Metrics of one set of rows (each row holds the truth and the prediction)."""
    pos = [r for r in rows if r["blocked"]]
    neg = [r for r in rows if not r["blocked"]]
    tp = sum(1 for r in pos if r[key_blocked])
    fp = sum(1 for r in neg if r[key_blocked])
    out: dict[str, Any] = {"n": len(rows), "n_pos": len(pos), "n_neg": len(neg), "tp": tp, "fn": len(pos) - tp, "fp": fp,
                           "tn": len(neg) - fp}
    if pos:
        out["recall"] = _rate(tp, len(pos))
    if tp + fp:
        out["precision"] = _rate(tp, tp + fp)
    if key_blocked == "blocked_pred":
        named = [r for r in pos if r["system"] in NAMED_BEFORE]
        new = [r for r in pos if r["system"] not in NAMED_BEFORE]
        out["vendor_accuracy"] = _rate(sum(1 for r in pos if r["system_pred"] == r["system"]), len(pos))
        out["vendor_accuracy_named"] = _rate(sum(1 for r in named if r["system_pred"] == r["system"]), len(named))
        out["vendor_accuracy_unnamed"] = _rate(sum(1 for r in new if r["system_pred"] == r["system"]), len(new))
        with_kind = [r for r in pos if r["kind_pred"]]
        if with_kind:
            out["kind_accuracy"] = _rate(sum(1 for r in with_kind if r["kind_pred"] == r["kind"]), len(pos))
        for g in NEGATIVE_GROUPS:
            members = [r for r in neg if r["group"] == g]
            if members:
                out[f"n_{g}"] = len(members)
                out[f"fp_{g}"] = sum(1 for r in members if r[key_blocked])
    else:
        for g in NEGATIVE_GROUPS:
            members = [r for r in neg if r["group"] == g]
            if members:
                out[f"fp_{g}"] = sum(1 for r in members if r[key_blocked])
    return out


def run(ctx) -> dict[str, Any]:
    docs = build_docs(ctx.quick)
    from benchmarks.runner import tool_summary

    tools: dict[str, Any] = {}
    for tool in ctx.tools_for("defense_detect"):
        ctx.say(f"  defense_detect: {tool}")
        res = ctx.run_worker(tool, "defense_detect", {"docs": [{k: d[k] for k in ("id", "html_path", "status", "headers")} for d in docs]})
        entry = tool_summary(res)
        if res.get("ok"):
            by_id = {r["id"]: r for r in res["data"]["results"]}
            rows = []
            for d in docs:
                r = by_id[d["id"]]
                rows.append({**d, "system_pred": r["system"], "kind_pred": r["kind"], "evidence": r["evidence"],
                             "blocked_pred": r["system"] != "none", "isb_pred": bool(r["is_blocked"]),
                             "isb_known": r["is_blocked"] is not None})
            groups: dict[str, Any] = {}
            for name, subset in (("all", rows), ("dev", [r for r in rows if r["split"] == "dev"]),
                                 ("holdout", [r for r in rows if r["split"] == "holdout"]),
                                 ("realish", [r for r in rows if r["source"] == "realish"]),
                                 ("realish2", [r for r in rows if r["source"] == "realish2"])):
                groups[name] = score(subset)
                if all(r["isb_known"] for r in subset):
                    for k, v in score(subset, "isb_pred").items():
                        if k in ("recall", "precision") or k.startswith("fp_"):
                            groups[name][f"isb_{k}"] = v
            by_vendor: dict[str, dict[str, int]] = defaultdict(lambda: {"n": 0, "found": 0, "named": 0})
            for r in rows:
                if r["blocked"]:
                    v = by_vendor[f"{r['split']}:{r['vendor']}"]
                    v["n"] += 1
                    v["found"] += int(r["blocked_pred"])
                    v["named"] += int(r["system_pred"] == r["system"])
            wrong = [{"id": r["id"], "split": r["split"], "group": r["group"], "status": r["status"], "expected": r["system"],
                      "expected_kind": r["kind"], "predicted": r["system_pred"], "predicted_kind": r["kind_pred"],
                      "evidence": r["evidence"]}
                     for r in rows if r["blocked_pred"] != r["blocked"] or (r["blocked"] and r["system_pred"] != r["system"])]
            entry["groups"] = groups
            entry["by_vendor"] = dict(sorted(by_vendor.items()))
            entry["wrong"] = wrong[:150]
            entry["detector"] = next((r["via"] for r in res["data"]["results"] if r.get("via")), None)
            entry["ms_per_page"] = round(sum(r["ms"] for r in res["data"]["results"]) / max(1, len(docs)), 4)
            entry["errors"] = [r["error"] for r in res["data"]["results"] if r.get("error")][:5]
        tools[tool] = entry
    return {"suite": "defense_detect", "params": {"docs": len(docs)},
            "notes": ["Self-benchmark: the block, challenge and look-alike pages are hand-written; the static, grid and render "
                      "corpus pages are served as plain 200 responses and count as negatives.",
                      "Vendors the detector has no name for yet (imperva, unknown) count as misses in vendor_accuracy.",
                      "isb_* is strategies.is_blocked, which treats every 403/503 as blocked by design."],
            "tools": tools}
