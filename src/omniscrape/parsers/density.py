"""Repeated-record detection: find the list of items on a listing, search or ranking page.

A record group is a set of sibling elements under one parent that look alike (same tag and the same stable classes),
or a repeating run of two or three differently shaped siblings that together make one record (Hacker News: a story
row, a subtext row and a spacer row). Candidates are scanned after the page chrome (navigation, header, footer,
aside, dialogs, hidden nodes) has been set aside, and are scored by how much each record looks like an item: a
heading, a price, an image, a link and some text. Short link-only records (menus, tag clouds, pagination) score near
zero; a record that holds several items of its own (a table row of cards) loses to the items inside it, because the
inner group has more records.

Scoring samples a handful of records per group, so the cost grows with the number of groups, not with the number of
cards; only the winning group is read in full (``omniscrape.extract.listings``).
"""

import re
from collections import defaultdict
from dataclasses import dataclass, field
from statistics import median
from typing import Any, Optional

import lxml.html
from lxml import etree

from omniscrape.parsers.classnames import JUNK_ROLES, LANDMARK_TAGS, is_fragile_class
from omniscrape.parsers.selector import Element

RECORD_TAGS = frozenset({"div", "li", "article", "section", "tr", "td", "a", "figure", "dt", "dd"})
_NOT_A_PARENT = frozenset({"head", "script", "style", "svg", "select", "datalist", "colgroup", "noscript", "template",
                           "textarea", "map", "picture", "video", "audio"})
_IGNORED_CHILD = frozenset({"script", "style", "noscript", "template", "link", "meta", "br", "hr", "wbr", "source",
                            "track", "param", "base", "input"})
_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
# header / footer inside a card are part of the card; at page level they are chrome
_IN_CARD = frozenset({"article", "li", "td", "dd", "figure"})

_STATE_TOKEN = re.compile(r"^(?:is|has)[-_]|--|__(?:active|selected|current|first|last)|"
                          r"^(?:first|last|odd|even|active|selected|current|featured|highlight|highlighted|hover|"
                          r"focus|open|closed|visible|clearfix|cf)$", re.I)
_DIGITS = re.compile(r"\d{3,}")
_PRICE_HINT = re.compile(r"[$€£¥₹]\s?\d|\d\s?(?:€|£|₹|USD|EUR|GBP|INR)\b|\bRs\.?\s?\d", re.I)
_WORDS = re.compile(r"[a-z0-9]+")
_CONTEXT_PARTS = frozenset({
    "nav", "navbar", "navigation", "menu", "menus", "breadcrumb", "breadcrumbs", "footer", "sidebar", "toolbar",
    "pagination", "pager", "paging", "filter", "filters", "facet", "facets", "social", "share", "sponsored", "sponsor",
    "advert", "adverts", "ad", "ads", "banner", "promo", "promos", "carousel", "slider", "related", "recommended",
    "recommendations", "trending", "popular", "newsletter", "cookie", "consent", "widget", "widgets", "topbar",
    "masthead", "mega", "megamenu", "mostread", "login", "signin", "signup",
})
MIN_ITEMNESS = 0.18         # a group whose sampled records average less than this is not a list of items
CONTEXT_PENALTY = 0.7        # a tie-breaker, not a veto: real list containers are named "filters-and-results"
SAMPLE = 6

_X_PARENTS = etree.XPath("descendant-or-self::*[count(*) >= $n]")
_SKIP_ROLES = frozenset(JUNK_ROLES) - {"search"}      # a results grid inside role="search" is still the list
_CHROME_TAGS = tuple(sorted(LANDMARK_TAGS | {"dialog"}))
_X_ATTRIBUTED = etree.XPath("descendant-or-self::*[@role or @hidden or @aria-hidden or @style]")


@dataclass
class RecordGroup:
    """Sibling records that look alike. Each record is a list of one to three adjacent sibling elements."""

    records: list[list[Any]]
    parents: list[Any]
    sig: str
    period: int = 1
    itemness: float = 0.0
    score: float = 0.0
    context: float = 1.0
    order: int = 0
    mergeable: bool = True

    @property
    def size(self) -> int:
        return len(self.records)

    @property
    def primary(self) -> list[Any]:
        """The first element of every record (the story row of a three-row record)."""
        return [r[0] for r in self.records]


@dataclass
class _Stats:
    text_len: int = 0
    link_chars: int = 0
    links: int = 0
    images: int = 0
    heading: bool = False
    price: bool = False
    tags: set[str] = field(default_factory=set)


def _volatile(token: str) -> bool:
    return bool(_STATE_TOKEN.search(token) or _DIGITS.search(token))


class DensityAnalyzer:
    """Identifies primary article body or repeated product card grids via layout heuristics."""

    def __init__(self, html: str = "", root=None):
        if root is not None:  # reuse an already-parsed tree instead of serialising and re-parsing it
            self.root = root
            return
        try:
            parser = lxml.html.HTMLParser(encoding="utf-8")
            if isinstance(html, str):
                self.root = lxml.html.fromstring(html.encode("utf-8"), parser=parser)
            else:
                self.root = lxml.html.fromstring(html, parser=parser)
        except Exception:
            self.root = lxml.html.fromstring("<html><body></body></html>")

    def detect_repeated_cards(self, min_repetition: int = 3) -> list[Element]:
        """The items of the page's main list (the first element of each record), best group only."""
        groups = self.detect_record_groups(min_repetition)
        return [Element(el) for el in groups[0].primary] if groups else []

    def detect_record_groups(self, min_repetition: int = 3) -> list[RecordGroup]:
        """All plausible record groups of the page, best first (empty when nothing looks like a list of items)."""
        return find_record_groups(self.root, min_repetition)


# --------------------------------------------------------------------------------------------- scanning
def find_record_groups(root: Any, min_repetition: int = 3) -> list[RecordGroup]:
    skipped = set(root.iter(*_CHROME_TAGS))
    for el in [e for e in skipped if e.tag in ("header", "footer")]:
        if any(a.tag in _IN_CARD for a in el.iterancestors()):
            skipped.discard(el)
    for el in _X_ATTRIBUTED(root):
        if ((el.get("role") or "").lower() in _SKIP_ROLES or el.get("hidden") is not None
                or (el.get("aria-hidden") or "").lower() == "true"
                or "display:none" in (el.get("style") or "").replace(" ", "").lower()):
            skipped.add(el)
    skipped.discard(root)               # asking about an element (an aside, a nav) means looking inside it
    usable: dict[Any, bool] = {}

    def is_usable(el: Any) -> bool:
        stack = []
        cur = el
        while cur is not None and cur not in usable:
            stack.append(cur)
            if cur is root:
                break
            cur = cur.getparent()
        ok = usable.get(cur, True) if cur is not None and cur in usable else True
        for node in reversed(stack):
            ok = ok and node not in skipped and node.tag not in _NOT_A_PARENT
            usable[node] = ok
        return usable[el]

    sig_cache: dict[tuple[str, Optional[str], bool], str] = {}
    groups: list[RecordGroup] = []
    for parent in _X_PARENTS(root, n=min_repetition):
        children = [c for c in parent if isinstance(c.tag, str) and c.tag not in _IGNORED_CHILD]
        m = len(children)
        if m < min_repetition:
            continue
        # a group needs some tag that repeats min_repetition times, or (for 2-3 row records) 2 * min_repetition children
        if m < 2 * min_repetition and len({c.tag for c in children}) > m - min_repetition + 1:
            continue
        if not is_usable(parent):
            continue
        groups.extend(_groups_of(parent, children, min_repetition, sig_cache))
    groups = _merge_sibling_parents(groups, sig_cache)
    for order, g in enumerate(groups):
        g.order = order
    scored = [g for g in (_score(g) for g in groups) if g is not None]
    scored.sort(key=lambda g: (-g.score, g.order))
    return scored


def _sig(el: Any, cache: dict[tuple[str, Optional[str], bool], str], loose: bool = False) -> str:
    cls = el.get("class")
    key = (el.tag, cls, loose)
    hit = cache.get(key)
    if hit is None:
        toks = sorted({t for t in (cls or "").split()
                       if not _volatile(t) and not (loose and is_fragile_class(t))})
        hit = el.tag + ("." + ".".join(toks) if toks else "")
        cache[key] = hit
    return hit


def _groups_of(parent: Any, children: list[Any], min_rep: int, cache: dict) -> list[RecordGroup]:
    # A repeating run of 2-3 differently shaped siblings is one record (story row + subtext row + spacer).
    period = _periodic(children, min_rep, cache)
    if period is not None:
        kind, start, p, reps, end = period
        if kind == "zebra":              # alternating classes on same-shaped rows: one list, not two half lists
            rows = [[c] for c in children[start:end] if c.tag in RECORD_TAGS]
            return [RecordGroup(rows, [parent], "zebra", 1, mergeable=False)]
        records = [children[start + j * p: start + (j + 1) * p] for j in range(reps)]
        return [RecordGroup(records, [parent], "|".join(_sig(c, cache) for c in children[start:start + p]), p)]
    out: list[RecordGroup] = []
    by_sig: dict[str, list[Any]] = defaultdict(list)
    for c in children:
        if c.tag in RECORD_TAGS and not _is_header_row(c):
            by_sig[_sig(c, cache)].append(c)
    for sig, members in by_sig.items():
        if len(members) >= min_rep:
            out.append(RecordGroup([[m] for m in members], [parent], sig))
    # generated class names that differ per style variant (css-1abc / css-9xyz) split one list in two: also try
    # the signature without them, but only where that can join several strict groups
    if len(by_sig) > 1:
        loose: dict[str, list[Any]] = defaultdict(list)
        for c in children:
            if c.tag in RECORD_TAGS and not _is_header_row(c):
                loose[_sig(c, cache, True)].append(c)
        strict_max = {sig: len(m) for sig, m in by_sig.items()}
        for sig, members in loose.items():
            if len(members) >= min_rep and len(members) > max(
                    (strict_max.get(s, 0) for s in {_sig(m, cache) for m in members}), default=0):
                out.append(RecordGroup([[m] for m in members], [parent], sig + "~"))
    return out


_BACKMATTER = frozenset({"see also", "references", "external links", "further reading", "notes", "sources", "footnotes"})


def _is_backmatter(el: Any) -> bool:
    """A list under a "See also" / "References" heading is not part of the list above it (Wikipedia "List of ...")."""
    prev = el.getprevious()
    while prev is not None and not isinstance(prev.tag, str):
        prev = prev.getprevious()
    return prev is not None and prev.tag in _HEADINGS and " ".join(prev.text_content().split()).lower() in _BACKMATTER


def _is_header_row(el: Any) -> bool:
    """A table row made only of header cells names the columns; it is not a record."""
    return el.tag == "tr" and len(el) > 0 and all(c.tag == "th" for c in el if isinstance(c.tag, str))


def _structure(el: Any) -> str:
    return el.tag + "|" + "-".join(g.tag for g in el if isinstance(g.tag, str))[:40]


def _periodic(children: list[Any], min_rep: int, cache: dict) -> Optional[tuple[str, int, int, int, int]]:
    """("rows" | "zebra", start, period, repetitions, end) when most children repeat in runs of 2 or 3 shapes.

    "rows": the shapes differ and together make one record (story, subtext, spacer). "zebra": the shapes differ only in
    their classes (row-a / row-b), so each child is a record of its own. Look-alike cards followed by an ad slot, or two
    titled cards in a period, are neither: they are ordinary records."""
    m = len(children)
    if m < 2 * min_rep:
        return None
    shapes = [_sig(c, cache) + "|" + "-".join(g.tag for g in c if isinstance(g.tag, str))[:40] for c in children]
    best: Optional[tuple[int, int, int, int]] = None
    for p in (2, 3):
        if m < p * min_rep:
            continue
        run_start = 0
        for i in range(p, m + 1):
            if i < m and shapes[i] == shapes[i - p]:
                continue
            start, end = run_start, i          # shapes[start:end] repeats with period p
            reps = (end - start) // p
            if reps >= min_rep and (end - start) >= 0.7 * m and len(set(shapes[start:start + p])) >= 2:
                if best is None or reps * p > best[2] * best[1]:
                    best = (start, p, reps, end)
            run_start = i - p + 1
    if best is None:
        return None
    start, p, reps, end = best
    members = children[start:start + p]
    if len({_structure(c) for c in members}) == 1:
        return "zebra", start, p, reps, end
    titled = sum(1 for c in members if next(c.iter(*_HEADINGS), None) is not None)
    if len(set(shapes[start:start + p])) < p or titled >= 2:
        return None
    return "rows", start, p, reps, end


def _merge_sibling_parents(groups: list[RecordGroup], cache: dict) -> list[RecordGroup]:
    """Rows of cards (table rows of cells, Bootstrap rows of columns) are one list: join the groups of sibling parents
    with the same shape, and pick up the short last row that was too small to be a group on its own."""
    buckets: dict[tuple[Any, str, str], list[RecordGroup]] = defaultdict(list)
    rest = []
    for g in groups:
        parent = g.parents[0]
        grand = parent.getparent()
        if g.period == 1 and g.mergeable and grand is not None:
            buckets[(grand, _sig(parent, cache), g.sig)].append(g)
        else:
            rest.append(g)
    merged: list[RecordGroup] = []
    for (grand, psig, sig), gs in buckets.items():
        if len(gs) < 2:
            merged.extend(gs)
            continue
        loose = sig.endswith("~")                      # the group was joined across generated class names
        want = sig[:-1] if loose else sig
        parents: list[Any] = []
        records: list[list[Any]] = []
        for sibling in grand:
            if isinstance(sibling.tag, str) and _sig(sibling, cache) == psig and not _is_backmatter(sibling):
                parents.append(sibling)
                records.extend([c] for c in sibling if isinstance(c.tag, str) and c.tag not in _IGNORED_CHILD
                               and not _is_header_row(c) and _sig(c, cache, loose) == want)
        merged.append(RecordGroup(records, parents, sig))
    return rest + merged


# --------------------------------------------------------------------------------------------- scoring
def _record_stats(record: list[Any]) -> _Stats:
    st = _Stats()
    parts: list[str] = []
    for top in record:
        for el in top.iter():
            tag = el.tag
            if not isinstance(tag, str):
                continue
            st.tags.add(tag)
            if tag in _HEADINGS:
                st.heading = True
            elif tag == "a":
                if el.get("href"):
                    st.links += 1
                    st.link_chars += len("".join(el.itertext()).strip())
            elif tag == "img":
                st.images += 1
        parts.append(" ".join(t for t in top.itertext() if t.strip()))
    text = " ".join(parts)
    st.text_len = len(" ".join(text.split()))
    st.price = bool(_PRICE_HINT.search(text))
    return st


def _itemness(st: _Stats) -> float:
    s = 0.0
    if st.heading:
        s += 0.3
    if st.price:
        s += 0.3
    if st.images:
        s += 0.12
    if st.links:
        s += 0.12
    if st.text_len >= 30:
        s += 0.16
    elif st.text_len >= 15:
        s += 0.08
    elif st.text_len < 8:
        s -= 0.1
    if st.text_len and st.link_chars >= 0.9 * st.text_len and st.text_len < 25 and not st.images:
        s *= 0.5                                 # a short label that is only a link: menu, tag, page number
    return min(1.0, max(0.03, s))


def _context_factor(group: RecordGroup) -> float:
    el = group.parents[0]
    for _ in range(3):
        if el is None:
            break
        hint = f"{el.get('class') or ''} {el.get('id') or ''}".lower()
        if hint.strip() and any(part in _CONTEXT_PARTS for part in _WORDS.findall(hint)):
            return CONTEXT_PENALTY
        el = el.getparent()
    return 1.0


def _score(group: RecordGroup) -> Optional[RecordGroup]:
    n = group.size
    if n == 0:
        return None
    step = max(1, n // SAMPLE)
    sample = group.records[::step][:SAMPLE]
    stats = [_record_stats(r) for r in sample]
    mean = median(_itemness(s) for s in stats)       # a header row or one odd record must not sink the list
    first = group.records[0][0].tag
    if first in ("td", "th") and mean < 0.5:        # cells of a data table are not cards; the rows are the items
        return None
    if mean < MIN_ITEMNESS:
        return None
    shapes = [s.tags for s in stats]
    base = shapes[0]
    similarity = sum(len(base & t) / max(1, len(base | t)) for t in shapes[1:]) / max(1, len(shapes) - 1) if len(shapes) > 1 else 1.0
    group.itemness = mean * (1.0 if similarity >= 0.5 else 0.5)
    group.context = _context_factor(group)
    group.score = n * group.itemness ** 2 * group.context   # item-likeness counts twice: 30 menu links lose to 5 cards
    return group
