"""Link graphs and verdicts of the crawl lab (stdlib only).

The lab server (``site/lab.py``) records every request it serves; the functions here turn that log into the scores. Nothing
a tool says about itself is trusted: a page counts when the server served it. One request is a dict::

    {"t0": received, "t1": answered, "site": 0, "path": "/p/1", "status": 200, "via": "proxy id or None"}

``t0`` / ``t1`` are seconds on the server's monotonic clock. Paths starting with ``/__`` are never logged.
"""

import random
from collections import Counter
from typing import Any, Iterable, Optional

Graph = dict[str, list[str]]

IGNORED = ("/robots.txt", "/favicon.ico", "/sitemap.xml")


def content(log: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The requests for pages, in the order the server received them."""
    return sorted((r for r in log if r["path"] not in IGNORED), key=lambda r: r["t0"])


# ----------------------------------------------------------------- link graphs
def tree_graph(n: int) -> Graph:
    """``/`` and ``/p/0`` .. ``/p/{n-1}``, all reachable from ``/``, several breadth-first levels deep."""
    links: Graph = {"/": [f"/p/{i}" for i in range(min(3, n))]}
    for i in range(n):
        targets = [j for j in (2 * i + 3, 2 * i + 4, i + 1) if j < n and j != i]
        links[f"/p/{i}"] = [f"/p/{j}" for j in targets] + ["/"]
    return links


def chain_graph(n: int, reach: int = 4) -> Graph:
    """Pagination-like: each page links to the next ``reach`` pages, so a crawl keeps discovering it a few at a time."""
    links: Graph = {"/": [f"/p/{i}" for i in range(min(reach, n))]}
    for i in range(n):
        links[f"/p/{i}"] = [f"/p/{j}" for j in range(i + 1, min(n, i + 1 + reach))] + ["/"]
    return links


def listing_graph(n: int) -> Graph:
    """One listing page that links to everything: the whole site is queued as soon as ``/`` has answered."""
    links: Graph = {"/": [f"/p/{i}" for i in range(n)]}
    links.update({f"/p/{i}": ["/"] for i in range(n)})
    return links


FOCUS_SECTIONS = ("cooking", "travel", "finance", "garden", "sports", "music", "movies", "solar", "history", "autos")
FOCUS_KEYWORDS = ("solar", "panel")


def focus_graph(seed: int = 5, groups: int = 5, leaves: int = 8) -> tuple[Graph, set[str]]:
    """Ten sections of hubs and articles; one section is about solar panels. Returns ``(links, relevant paths)``.

    Most relevant articles have the topic in their address, a quarter are opaque (``/p/article-N``), and a few irrelevant
    articles use a keyword (``/p/solar-eclipse-N``), so a scorer that reads addresses is helped but not handed the answer.
    Link order is shuffled with a seeded generator, so no tool is favoured by the order of the pages."""
    rng = random.Random(seed)
    links: Graph = {}
    relevant: set[str] = set()
    number = 0
    top: list[str] = []
    for section in FOCUS_SECTIONS:
        hub = f"/topic/{section}"
        top.append(hub)
        links[hub] = []
        for g in range(groups):
            group = f"/topic/{section}-guides-{g}"
            links[hub].append(group)
            links[group] = []
            if section == "solar":
                relevant.add(group)
            for k in range(leaves):
                number += 1
                if section == "solar":
                    leaf = f"/p/article-{number}" if k % 4 == 3 else f"/p/solar-panel-{number}"
                    relevant.add(leaf)
                elif section == "history" and k == 0:
                    leaf = f"/p/solar-eclipse-{number}"       # keyword bait: not about solar panels
                elif k % 2:
                    leaf = f"/p/article-{number}"
                else:
                    leaf = f"/p/{section}-note-{number}"
                links[group].append(leaf)
                links[leaf] = ["/"]
            rng.shuffle(links[group])
    links["/"] = top
    for path in links:
        if path != "/" and "/" not in links[path]:
            links[path] = links[path] + ["/"]
    return links, relevant


# ----------------------------------------------------------------- verdicts
def _first_answered(log: list[dict[str, Any]], site: int, paths: set[str]) -> dict[str, float]:
    done: dict[str, float] = {}
    for r in content(log):
        if r["site"] == site and r["status"] == 200 and r["path"] in paths:
            done.setdefault(r["path"], r["t1"])
    return done


def multi_metrics(log: list[dict[str, Any]], expected: list[set[str]], slow: int) -> dict[str, Any]:
    """Several sites, one slow: total time, time until every fast site was finished, and coverage."""
    requests = content(log)
    if not requests:
        return {"coverage": 0.0, "total_s": None, "fast_done_s": None, "duplicate_requests": 0, "requests": 0}
    start = requests[0]["t0"]
    done = [_first_answered(requests, i, paths) for i, paths in enumerate(expected)]
    wanted = sum(len(p) for p in expected)
    fetched = sum(len(d) for d in done)
    complete = [len(done[i]) == len(expected[i]) for i in range(len(expected))]
    fast = [i for i in range(len(expected)) if i != slow]
    hits = Counter((r["site"], r["path"]) for r in requests if r["status"] == 200)
    slow_answered = sorted(done[slow].values())
    fast_done = max((max(done[i].values()) for i in fast if done[i]), default=None)
    return {
        "coverage": round(fetched / wanted, 4),
        "total_s": round(max(max(d.values()) for d in done if d) - start, 3) if fetched else None,
        "fast_done_s": round(fast_done - start, 3) if fast_done is not None and all(complete[i] for i in fast) else None,
        # order of requests: how much of the slow site was already fetched when the last fast page arrived
        "slow_share_when_fast_done": (round(sum(1 for t in slow_answered if t <= fast_done) / len(expected[slow]), 3)
                                      if fast_done is not None else None),
        "duplicate_requests": sum(c - 1 for c in hits.values()),
        "requests": len(requests),
    }


def js_metrics(log: list[dict[str, Any]], tokens: dict[str, str], leaves: set[str],
               pages: list[dict[str, Any]]) -> dict[str, Any]:
    """JavaScript-only content: ``tokens`` = JS page path -> a text that exists only after the script ran (checked in what
    the tool returned for that page); ``leaves`` = pages only a script links to (checked in the server log)."""
    returned: dict[str, str] = {}
    for page in pages:
        url = str(page.get("url", ""))
        path = "/" + url.split("://", 1)[-1].partition("/")[2].split("?")[0].split("#")[0]
        returned[path] = returned.get(path, "") + str(page.get("html") or "")
    found_text = sum(1 for path, token in tokens.items() if token in returned.get(path, ""))
    fetched = {r["path"] for r in content(log) if r["status"] == 200}
    found_leaves = len(leaves & fetched)
    wanted = len(tokens) + len(leaves)
    return {"js_text_found": round(found_text / len(tokens), 4) if tokens else 0.0,
            "js_links_found": round(found_leaves / len(leaves), 4) if leaves else 0.0,
            "js_content_found": round((found_text + found_leaves) / wanted, 4) if wanted else 0.0,
            "requests": len(content(log))}


def resume_metrics(log: list[dict[str, Any]], expected: set[str]) -> dict[str, Any]:
    """A crawl killed half-way and started again: pages never fetched, and pages fetched more than once."""
    hits = Counter(r["path"] for r in content(log) if r["status"] == 200)
    return {"lost_pages": len(expected - set(hits)),
            "repeated_pages": sum(c - 1 for p, c in hits.items() if p in expected),
            "coverage": round(len(expected & set(hits)) / len(expected), 4) if expected else 0.0,
            "requests": len(content(log))}


def focus_metrics(log: list[dict[str, Any]], relevant: set[str], goal: int, budget: int) -> dict[str, Any]:
    """Pages fetched (distinct, in server order) until ``goal`` relevant ones were served, and how many of the goal had
    been found within the first ``budget`` pages."""
    seen: list[str] = []
    known: set[str] = set()
    for r in content(log):
        if r["status"] == 200 and r["path"] not in known:
            known.add(r["path"])
            seen.append(r["path"])
    found = 0
    pages_to_goal: Optional[int] = None
    for i, path in enumerate(seen, 1):
        if path in relevant:
            found += 1
            if found == goal:
                pages_to_goal = i
                break
    in_budget = sum(1 for p in seen[:budget] if p in relevant)
    return {"pages_to_goal": pages_to_goal, "found_in_budget": round(min(goal, in_budget) / goal, 4),
            "relevant_fetched": len(relevant & known), "pages_fetched": len(seen), "requests": len(content(log))}


def proxy_metrics(log: list[dict[str, Any]], expected: set[str], returned: set[str]) -> dict[str, Any]:
    """Pages delivered through forwarding proxies: served to a live proxy by the site AND handed back by the tool.
    ``direct_requests`` counts requests that reached the site without going through a proxy (a leak of the real address)."""
    requests = content(log)
    via_proxy = {r["path"] for r in requests if r["status"] == 200 and r.get("via") is not None}
    delivered = expected & via_proxy & returned
    span = None
    if requests:
        answered = [r["t1"] for r in requests if r["status"] == 200]
        span = round(max(answered) - requests[0]["t0"], 3) if answered else None
    return {"delivered_share": round(len(delivered) / len(expected), 4) if expected else 0.0,
            "delivered": len(delivered), "wanted": len(expected),
            "direct_requests": sum(1 for r in requests if r.get("via") is None),
            "proxies_used": len({r["via"] for r in requests if r.get("via") is not None}),
            "seconds_server": span, "requests": len(requests)}


def steady_rate(arrivals: list[float], warmup: float = 0.1, tail: float = 0.05) -> Optional[float]:
    """Requests per second between the ``warmup`` share and the ``1 - tail`` share of a crawl's requests, from the server's
    clock: interpreter start, imports, browser launch and the last retries are all outside the window."""
    if len(arrivals) < 50:
        return None
    times = sorted(arrivals)
    lo, hi = int(len(times) * warmup), int(len(times) * (1 - tail)) - 1
    span = times[hi] - times[lo]
    return round((hi - lo) / span, 2) if span > 0 else None
