"""Listing suite: does zero-config listing extraction find the real items, and ONLY the real items?

Corpus: the clean card grids of the main corpus (truth derived from each page's own selectors with lxml, never from
OmniScrape's code), plus the ``grid`` corpus of messy real-world shapes (heavy navigation, sponsored strips, table
rows, ads mixed into the list). Tune on ``dev`` templates; ``holdout`` templates and toscrape snapshots are the report.
This is a self-benchmark for the generated templates and says so wherever it is quoted.

Metrics per page, macro-averaged per group: exact item count, item precision / recall / F1 (title match), link
accuracy, price accuracy (where the truth has prices) and the share of reported items that are page chrome.
"""

import re
import time
from collections import defaultdict
from statistics import mean, median
from typing import Any
from urllib.parse import urljoin

from benchmarks.common import load_corpus, norm_text, parse_price, read_text
from benchmarks.corpus.grid_cases import load_grid, noise_urls

TIMING_REPEATS = 3          # each page is timed this many times and the median is reported


def worker(adapter, params: dict[str, Any]) -> dict[str, Any]:
    docs = params["docs"]
    if docs:
        adapter.listings(read_text(docs[0]["html_path"]), docs[0]["url"])  # warmup
    out = []
    for d in docs:
        html = read_text(d["html_path"])
        times: list[float] = []
        items: list[dict[str, Any]] = []
        err = None
        try:
            for k in range(TIMING_REPEATS):
                t0 = time.perf_counter()
                got = adapter.listings(html, d["url"])
                times.append((time.perf_counter() - t0) * 1000)
                if k == 0:
                    items = got
        except Exception as exc:
            items, err = [], f"{type(exc).__name__}: {exc}"
        out.append({"id": d["id"], "items": items, "ms": median(times) if times else 0.0, "error": err})
    return {"results": out}


_TYPOGRAPHY = str.maketrans({"\u201c": '"', "\u201d": '"', "\u201e": '"', "\u2018": "'", "\u2019": "'",
                             "\u2026": "...", "\u2013": "-", "\u2014": "-"})


def _norm_title(value: Any) -> str:
    """norm_text plus typography: curly quotes, ellipsis and dashes read the same as their ASCII forms."""
    return norm_text(str(value or "").translate(_TYPOGRAPHY)).strip("\"' ")


def titles_match(truth: str, pred: str) -> bool:
    """Equal after normalisation, or one contains the other (>= 60% of its length), or the TRUTH is a truncated
    link text ("A Light in the ...") and the prediction is the full title: an extractor that does better than the
    page's visible text must not be penalised. A truncated PREDICTION is not forgiven."""
    a, b = _norm_title(truth), _norm_title(pred)
    if not a or not b:
        return False
    if a == b:
        return True
    if a.endswith("..."):
        stem = a[:-3].rstrip()
        if len(stem) >= 8 and b.startswith(stem):
            return True
    short, long = (a, b) if len(a) <= len(b) else (b, a)
    return short in long and len(short) >= 0.6 * len(long)


def _price(value: Any) -> float | None:
    """parse_price that survives "Rs. 1,195" (the dot of "Rs." is not a decimal separator)."""
    if value is None or isinstance(value, (int, float)):
        return parse_price(value)
    s = re.sub(r"[^\d.,]", "", str(value)).strip(".,")
    return parse_price(s) if s else None


def score_doc(truth_items: list[dict[str, Any]], pred: list[dict[str, Any]], page_url: str, noise: set[str],
              noise_urls: list[str] | set[str] | None = None, match: str = "title") -> dict[str, Any]:
    """Score one page. ``noise`` = normalised boilerplate titles, ``noise_urls`` = hrefs of everything that is not an
    item. ``match="title_or_text"`` also accepts the prediction's ``text`` field (pages whose item is a quote, not a
    heading: the visible text is the truth and a heading-less record has no better title)."""
    used: set[int] = set()
    bad_urls = {urljoin(page_url, u) for u in (noise_urls or ())}
    tp = url_ok = url_n = price_ok = price_n = 0

    def texts(p: dict[str, Any]) -> list[str]:
        out = [str(p.get("title", ""))]
        if match == "title_or_text":
            out.append(str(p.get("text", "")))
        return out

    for t in truth_items:
        hit = next((i for i, p in enumerate(pred) if i not in used and any(titles_match(t["title"], x) for x in texts(p))), None)
        if t.get("price") is not None:
            price_n += 1
        if t.get("url"):
            url_n += 1
        if hit is None:
            continue
        used.add(hit)
        tp += 1
        p = pred[hit]
        if t.get("url") and str(p.get("url", "")) == urljoin(page_url, t["url"]):
            url_ok += 1
        if t.get("price") is not None and p.get("price") is not None:
            got = _price(p["price"])
            if got is not None and abs(got - float(t["price"])) < 0.011:
                price_ok += 1
    n_truth, n_pred = len(truth_items), len(pred)
    precision = tp / n_pred if n_pred else 0.0
    recall = tp / n_truth if n_truth else 0.0
    f1 = 0.0 if precision + recall == 0 else 2 * precision * recall / (precision + recall)
    def is_chrome(i: int, p: dict[str, Any]) -> bool:
        if i in used:
            return False
        url = str(p.get("url") or "")
        return norm_text(p.get("title", "")) in noise or (bool(url) and urljoin(page_url, url) in bad_urls)

    chrome = (sum(1 for i, p in enumerate(pred) if is_chrome(i, p)) / n_pred) if (n_pred and (noise or bad_urls)) else None
    return {"exact": 1.0 if n_pred == n_truth else 0.0,
            "exact_items": 1.0 if tp == n_truth == n_pred else 0.0,      # right count AND every item the right one
            "precision": precision, "recall": recall, "f1": f1,
            "url_acc": url_ok / url_n if url_n else None, "price_acc": price_ok / price_n if price_n else None,
            "chrome": chrome, "tp": tp, "n_truth": n_truth, "n_pred": n_pred}


def selector_truth(truth: dict[str, Any], html: str, page_url: str) -> list[dict[str, Any]]:
    """Items of an older ``listing`` page, read with lxml from the corpus's own selectors."""
    import lxml.html

    root = lxml.html.fromstring(html)
    sel = truth["selectors"]
    titles = [" ".join(e.text_content().split()) for e in root.cssselect(sel["card_titles"])]
    links = [e.get("href") for e in root.cssselect(sel["card_links"])]
    prices = [_price(e.get("value") or e.text_content()) for e in root.cssselect(sel["card_prices"])]
    items = []
    for i, title in enumerate(titles):
        item: dict[str, Any] = {"title": title}
        if i < len(links) and links[i]:
            item["url"] = links[i]
        if i < len(prices) and prices[i] is not None:
            item["price"] = prices[i]
        items.append(item)
    return items


def quick_subset(docs: list[dict[str, Any]], key) -> list[dict[str, Any]]:
    """--quick: the first page of every ``key`` group, so no family, template or kind disappears from a quick run."""
    seen: set[Any] = set()
    out = []
    for d in docs:
        k = key(d)
        if k not in seen:
            seen.add(k)
            out.append(d)
    return out


def build_docs(quick: bool = False) -> list[dict[str, Any]]:
    docs: list[dict[str, Any]] = []
    for d in load_corpus(kind="listing"):
        t = d["truth"]
        html = read_text(d["html_path"])
        items = selector_truth(t, html, t["url"])
        docs.append({"id": d["id"], "split": d["split"], "html_path": d["html_path"], "url": t["url"],
                     "family": f"clean:{t['template']}", "items": items, "noise": [], "noise_urls": noise_urls(html, items),
                     "match": "title_or_text" if t["template"] == "toscrape_quotes" else "title"})
    for d in load_grid():
        t = d["truth"]
        docs.append({"id": d["id"], "split": d["split"], "html_path": d["html_path"], "url": t["url"],
                     "family": f"{t['family']}:{t['template']}", "items": t["items"], "noise": t.get("noise_titles", []),
                     "noise_urls": t.get("noise_urls", []), "match": t.get("match", "title")})
    return quick_subset(docs, lambda d: (d["split"], d["family"])) if quick else docs


def aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {"n": len(rows)}
    for k in ("exact", "exact_items", "precision", "recall", "f1", "url_acc", "price_acc", "chrome", "ms"):
        vals = [r[k] for r in rows if r.get(k) is not None]
        if vals:
            out[k] = round(mean(vals), 4)
    return out


def run(ctx) -> dict[str, Any]:
    docs = build_docs(ctx.quick)
    from benchmarks.runner import tool_summary

    tools: dict[str, Any] = {}
    for tool in ctx.tools_for("listing"):
        ctx.say(f"  listing: {tool}")
        res = ctx.run_worker(tool, "listing", {"docs": [{k: d[k] for k in ("id", "html_path", "url")} for d in docs]})
        entry = tool_summary(res)
        if res.get("ok"):
            by_id = {r["id"]: r for r in res["data"]["results"]}
            groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
            worst: list[tuple[float, str, int, int]] = []
            per_doc: list[dict[str, Any]] = []
            for d in docs:
                r = by_id[d["id"]]
                m = score_doc(d["items"], r["items"], d["url"], {norm_text(x) for x in d["noise"]},
                              d["noise_urls"], d["match"])
                m["ms"] = r["ms"]
                for g in ("all", d["split"], f"{d['split']}:{d['family'].split(':')[0]}", f"template:{d['family']}"):
                    groups[g].append(m)
                worst.append((m["f1"], d["id"], m["n_truth"], m["n_pred"]))
                per_doc.append({"id": d["id"], "split": d["split"], "family": d["family"],
                                **{k: (round(v, 4) if isinstance(v, float) else v) for k, v in m.items()
                                   if k in ("n_truth", "n_pred", "tp", "exact", "exact_items", "f1", "url_acc", "price_acc",
                                            "chrome", "ms")}})
            entry["groups"] = {g: aggregate(rows) for g, rows in sorted(groups.items())}
            entry["docs"] = per_doc          # per page: the acceptance bullets ("exact on 16 of 17", "<= 50 ms") read these
            entry["worst"] = [{"id": i, "f1": round(f, 3), "truth": nt, "pred": npd} for f, i, nt, npd in sorted(worst)[:8]]
            entry["errors"] = [r["error"] for r in res["data"]["results"] if r.get("error")][:5]
        tools[tool] = entry
    return {"suite": "listing", "params": {"docs": len(docs)},
            "notes": ["Self-benchmark: generated grid pages are written by this repository; toscrape snapshots and the "
                      "older card grids use each page's own markup as truth.",
                      "Item match = normalised title equality or containment (>= 60% of the longer title); curly quotes, "
                      "ellipses and dashes read as their ASCII forms; a truncated TRUTH title accepts the full title.",
                      "exact = right number of items; exact_items = right number AND every item the right one.",
                      "chrome = share of reported items that matched no real item and are navigation/footer/ad text or "
                      "link to a page's non-item links.",
                      "ms = median of 3 timings per page."],
            "tools": tools}

