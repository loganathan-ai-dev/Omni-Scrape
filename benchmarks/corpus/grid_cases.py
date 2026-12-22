"""Grid / listing corpus with exact ground truth: pages whose job is to look like real listing pages.

The older ``listing`` pages (``dev/`` and ``holdout/``) are clean card grids. Real listings are not clean: they carry
mega-menus, sponsored strips, filter sidebars and "most read" lists that repeat just like the real items, they use
tables instead of cards, and some mix real items with ads. These pages reproduce those shapes so that listing
detection can be measured, not guessed.

Written to ``corpus/data/grid/{dev,holdout}/`` (NOT ``dev/`` or ``holdout/``): the published ``parse`` suite reads every
page in those two folders, so new pages there would silently change published numbers. Own RNG streams are used for
the same reason; nothing here touches the existing generator or its output.

Splits (tune detectors on ``dev`` only, report ``holdout``):
  dev      navgrid (shop), ranktable (rank), newsgrid (news), linkwall (news, link-only cards)
  dev      also ``realish``: 22 pages written like real sites by an independent reviewer (realish_cases.py)
  holdout  tilegrid (shop), storylist (rank), cardrows (news, with sponsored cards mixed in), headlinelist,
           ldtrap (shop: a JSON-LD ItemList of 4 featured products beside the 24 real cards), + snapshots

Usage: python -m benchmarks.corpus.grid_cases [--seed 1337]      (snapshots: add --snapshots, needs network)
"""

import argparse
import json
import random
from typing import Any, Callable
from urllib.parse import urljoin

from benchmarks.common import CORPUS_DIR
from benchmarks.corpus.generate import BOILERPLATE_WORDS, CONTENT_WORDS, Gen, esc, make_product

GRID_DIR = CORPUS_DIR / "grid"
PREFIX = "gen_"          # generated files; snapshots (snap_*) are kept when regenerating


class Page:
    """Accumulates the page body and the boilerplate titles that must NOT be reported as items."""

    def __init__(self, g: Gen, url: str):
        self.g, self.url = g, url
        self.noise: list[str] = []

    def phrase(self, n: tuple[int, int] = (1, 3)) -> str:
        p = self.g.b_phrase(n)
        self.noise.append(p)
        return p

    def links(self, count: int, with_badge: bool = True, base: str = "/c/") -> str:
        out = []
        for _ in range(count):
            label = self.phrase()
            badge = f'<span class="badge">{esc(self.phrase((1, 1)))}</span>' if with_badge else ""
            out.append(f'<li><a href="{base}{self.g.hexid(5)}">{esc(label)}</a>{badge}</li>')
        return "".join(out)

    def footer(self, cols: int = 4) -> str:
        body = "".join(f"<div><h4>{esc(self.phrase((1, 2)))}</h4><ul>{self.links(self.g.rng.randint(5, 8), False, '/i/')}</ul></div>"
                       for _ in range(cols))
        return f"<footer>{body}<p>{esc(self.g.sentence(BOILERPLATE_WORDS))}</p></footer>"


def noise_urls(html: str, items: list[dict[str, Any]]) -> list[str]:
    """Every link on the page that is not an item's own url: what an extractor must not report as an item."""
    import lxml.html

    keep = {i["url"] for i in items if i.get("url")}
    found = {h.strip() for h in lxml.html.fromstring(html).xpath("//a/@href")}
    return sorted(h for h in found if h and not h.startswith(("#", "javascript:")) and h not in keep)


def doc(title: str, body: str, g: Gen) -> str:
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{esc(title)}</title>'
            f'<link rel="stylesheet" href="/static/{g.hexid(8)}.css"><script src="/static/{g.hexid(8)}.js" defer></script>'
            f"</head><body>{body}</body></html>")


def unique_title(g: Gen, seen: set[str], n: tuple[int, int] = (3, 7)) -> str:
    while True:
        t = g.phrase(CONTENT_WORDS, n)
        if t not in seen:
            seen.add(t)
            return t


# ------------------------------------------------------------------------------------------------ shop (prices)
def navgrid(g: Gen, url: str, n: int, idx: int) -> tuple[str, dict[str, Any]]:
    """Amazon-like: mega-menu and filter sidebar repeat as much as the results do; a sponsored strip precedes them."""
    p = Page(g, url)
    items: list[dict[str, Any]] = []
    cards = ""
    for j in range(n):
        prod = make_product(g, idx * 1000 + j)
        href = f"/dp/{g.hexid(8)}"
        items.append({"title": prod["title"], "url": href, "price": prod["price"]})
        cards += (f'<div data-component-type="s-search-result" class="s-item"><a class="s-img" href="{href}"><img src="{prod["images"][0]}"></a>'
                  f'<h2><a href="{href}"><span>{esc(prod["title"])}</span></a></h2>'
                  f'<div class="s-rating"><span>{prod["rating"]} out of 5</span><span>({prod["review_count"]})</span></div>'
                  f'<span class="a-price">{esc(prod["price_text"])}</span></div>')
    mega = "".join(f'<div class="mega-col"><h4>{esc(p.phrase())}</h4><ul>{p.links(9)}</ul></div>' for _ in range(3))
    sponsored = "".join(f'<div class="sp-card"><a href="/sp/{g.hexid(5)}"><img src="/img/{g.hexid(6)}.jpg"><span>{esc(p.phrase())}</span></a></div>'
                        for _ in range(4))
    filters = "".join(f'<li><label><input type="checkbox"> {esc(p.phrase())}</label><span class="count">({g.rng.randint(1, 90)})</span></li>'
                      for _ in range(12))
    body = (f'<header id="nav-main"><a class="logo" href="/">{esc(p.phrase((1, 1)))}</a>'
            f'<form action="/s"><input name="k"><button>Go</button></form><ul class="nav-links">{p.links(10)}</ul>'
            f'<div class="mega">{mega}</div></header>'
            f'<div class="sp-strip">{sponsored}</div>'
            f'<aside class="filters"><h3>{esc(p.phrase())}</h3><ul>{filters}</ul></aside>'
            f'<main><div class="result-count">1-{n} of over 2,000 results</div><div class="results">{cards}</div></main>{p.footer()}')
    truth = {"type": "grid", "family": "shop", "template": "navgrid", "url": url, "n_items": n, "items": items,
             "has_price": True, "noise_titles": sorted(set(p.noise))}
    return doc(g.b_phrase(), body, g), truth


def tilegrid(g: Gen, url: str, n: int, idx: int) -> tuple[str, dict[str, Any]]:
    """Holdout shop grid: <ul>/<li> tiles with other markup, an inline category rail and a promo carousel."""
    p = Page(g, url)
    items: list[dict[str, Any]] = []
    tiles = ""
    for j in range(n):
        prod = make_product(g, idx * 1000 + j)
        href = f"/product/{g.hexid(7)}"
        items.append({"title": prod["title"], "url": href, "price": prod["price"]})
        tiles += (f'<li class="product-tile"><a href="{href}" class="tile-img"><img src="{prod["images"][0]}" alt=""></a>'
                  f'<div class="tile-info"><h3 class="tile-title"><a href="{href}">{esc(prod["title"])}</a></h3>'
                  f'<p class="tile-brand">{esc(prod["brand"])}</p><strong class="tile-price">{esc(prod["price_text"])}</strong></div></li>')
    rail = "".join(f'<li class="rail-item"><a href="/cat/{g.hexid(4)}"><img src="/img/{g.hexid(5)}.png"><span>{esc(p.phrase())}</span></a></li>'
                   for _ in range(14))
    promos = "".join(f'<div class="promo-slide"><h3>{esc(p.phrase((2, 3)))}</h3><a href="/promo/{g.hexid(4)}">{esc(p.phrase((1, 2)))}</a></div>'
                     for _ in range(5))
    body = (f'<div class="topbar"><nav><ul>{p.links(9, False)}</ul></nav></div>'
            f'<ul class="category-rail">{rail}</ul><div class="carousel">{promos}</div>'
            f'<section class="listing"><h1>{esc(p.phrase())}</h1><ul class="results">{tiles}</ul></section>'
            f'<div class="recently-viewed"><h3>{esc(p.phrase())}</h3>'
            + "".join(f'<div class="rv"><a href="/p/{g.hexid(5)}">{esc(p.phrase((2, 3)))}</a></div>' for _ in range(6))
            + f"</div>{p.footer(3)}")
    truth = {"type": "grid", "family": "shop", "template": "tilegrid", "url": url, "n_items": n, "items": items,
             "has_price": True, "noise_titles": sorted(set(p.noise))}
    return doc(g.b_phrase(), body, g), truth


# ------------------------------------------------------------------------------------------------ rank (tables / lists)
def ranktable(g: Gen, url: str, n: int, idx: int) -> tuple[str, dict[str, Any]]:
    """Hacker-News-like: one story is THREE table rows (record, subtext, spacer); nothing is a div or a card."""
    p = Page(g, url)
    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    rows = ""
    for j in range(n):
        title = unique_title(g, seen)
        href = f"https://{g.hexid(6)}.example.org/{g.hexid(8)}"
        items.append({"title": title, "url": href})
        sid = 40000000 + idx * 1000 + j
        rows += (f'<tr class="athing" id="{sid}"><td align="right" valign="top" class="title"><span class="rank">{j + 1}.</span></td>'
                 f'<td valign="top" class="votelinks"><center><a id="up_{sid}" href="vote?id={sid}"><div class="votearrow"></div></a></center></td>'
                 f'<td class="title"><span class="titleline"><a href="{href}">{esc(title)}</a>'
                 f'<span class="sitebit comhead"> (<a href="from?site=x"><span class="sitestr">{g.hexid(5)}.example.org</span></a>)</span></span></td></tr>'
                 f'<tr><td colspan="2"></td><td class="subtext"><span class="subline"><span class="score">{g.rng.randint(5, 900)} points</span> by '
                 f'<a href="user?id={g.hexid(5)}" class="hnuser">{g.hexid(6)}</a> <span class="age"><a href="item?id={sid}">{g.rng.randint(1, 20)} hours ago</a></span>'
                 f' | <a href="hide?id={sid}">hide</a> | <a href="item?id={sid}">{g.rng.randint(0, 400)}&nbsp;comments</a></span></td></tr>'
                 f'<tr class="spacer" style="height:5px"></tr>')
    top = " | ".join(f'<a href="/{g.hexid(4)}">{esc(p.phrase((1, 1)))}</a>' for _ in range(7))
    bottom = " | ".join(f'<a href="/{g.hexid(4)}">{esc(p.phrase((1, 2)))}</a>' for _ in range(9))
    body = (f'<center><table id="hnmain" border="0" cellpadding="0" cellspacing="0" width="85%" bgcolor="#f6f6ef">'
            f'<tr><td bgcolor="#ff6600"><table border="0" width="100%"><tr><td><b class="hnname">{esc(p.phrase((1, 1)))}</b> '
            f'<span class="pagetop">{top}</span></td><td align="right"><a href="/login">{esc(p.phrase((1, 1)))}</a></td></tr></table></td></tr>'
            f'<tr id="pagespace" style="height:10px"></tr><tr><td><table border="0" class="itemlist">{rows}'
            f'<tr class="morespace" style="height:10px"></tr><tr><td colspan="2"></td><td class="title"><a href="?p=2" class="morelink">More</a></td></tr></table></td></tr>'
            f'<tr><td><center><span class="yclinks">{bottom}</span></center></td></tr></table></center>')
    truth = {"type": "grid", "family": "rank", "template": "ranktable", "url": url, "n_items": n, "items": items,
             "has_price": False, "noise_titles": sorted(set(p.noise))}
    return doc(g.b_phrase(), body, g), truth


def storylist(g: Gen, url: str, n: int, idx: int) -> tuple[str, dict[str, Any]]:
    """Holdout rank list: <ol>/<li> with several nested divs per story and a tag/domain line."""
    p = Page(g, url)
    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    lis = ""
    for j in range(n):
        title = unique_title(g, seen)
        href = f"https://{g.hexid(5)}.example.net/{g.hexid(6)}"
        items.append({"title": title, "url": href})
        lis += (f'<li id="story_{g.hexid(6)}" class="story"><div class="story_liner"><div class="voters"><a class="upvoter" href="/up/{g.hexid(4)}"></a>'
                f'<div class="score">{g.rng.randint(1, 120)}</div></div><div class="details"><span class="link"><a class="u-url" href="{href}">{esc(title)}</a></span>'
                f'<span class="tags"><a class="tag" href="/t/{g.hexid(3)}">{esc(g.rng.choice(CONTENT_WORDS))}</a></span>'
                f'<span class="domain">{g.hexid(5)}.example.net</span><div class="byline"><a href="/u/{g.hexid(5)}">{g.hexid(6)}</a> '
                f'{g.rng.randint(1, 23)} hours ago | <a href="/s/{g.hexid(5)}">{g.rng.randint(0, 90)} comments</a></div></div></div></li>')
    body = (f'<header><a class="brand" href="/">{esc(p.phrase((1, 1)))}</a><nav><ul class="menu">{p.links(8, False)}</ul></nav></header>'
            f'<div id="inside"><ol class="stories list">{lis}</ol><div class="pager"><a href="?page=2">{esc(p.phrase((1, 1)))}</a></div></div>'
            f'<footer><ul>{p.links(9, False)}</ul></footer>')
    truth = {"type": "grid", "family": "rank", "template": "storylist", "url": url, "n_items": n, "items": items,
             "has_price": False, "noise_titles": sorted(set(p.noise))}
    return doc(g.b_phrase(), body, g), truth


# ------------------------------------------------------------------------------------------------ news (cards, no prices)
def newsgrid(g: Gen, url: str, n: int, idx: int) -> tuple[str, dict[str, Any]]:
    """BBC-like: short card text, high link density, a 'most read' ordered list and a big mega-menu."""
    p = Page(g, url)
    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    cards = ""
    for j in range(n):
        title = unique_title(g, seen, (4, 9))
        href = f"/news/{g.hexid(8)}"
        items.append({"title": title, "url": href})
        cards += (f'<div data-testid="card" class="promo"><a class="promo-link" href="{href}"><div class="promo-img"><img src="/img/{g.hexid(6)}.jpg"></div>'
                  f'<h3 class="promo-heading">{esc(title)}</h3></a><p class="promo-summary">{esc(g.sentence(CONTENT_WORDS, (10, 18)))}</p>'
                  f'<span class="promo-meta"><time>{g.rng.randint(1, 23)} hrs ago</time><span class="promo-tag">{esc(g.rng.choice(CONTENT_WORDS).title())}</span></span></div>')
    mega = "".join(f'<div class="menu-col"><h4>{esc(p.phrase())}</h4><ul>{p.links(8)}</ul></div>' for _ in range(4))
    most_read = "".join(f'<li><a href="/m/{g.hexid(5)}"><span class="num">{k + 1}</span><span>{esc(p.phrase((3, 6)))}</span></a></li>' for k in range(10))
    body = (f'<header><a class="logo" href="/">{esc(p.phrase((1, 1)))}</a><nav><ul class="primary">{p.links(12)}</ul><div class="mega-menu">{mega}</div></nav></header>'
            f'<main><h1>{esc(p.phrase())}</h1><div class="gs-grid">{cards}</div></main>'
            f'<aside class="most-read"><h2>{esc(p.phrase())}</h2><ol>{most_read}</ol></aside>{p.footer()}')
    truth = {"type": "grid", "family": "news", "template": "newsgrid", "url": url, "n_items": n, "items": items,
             "has_price": False, "noise_titles": sorted(set(p.noise))}
    return doc(g.b_phrase(), body, g), truth


def cardrows(g: Gen, url: str, n: int, idx: int) -> tuple[str, dict[str, Any]]:
    """Holdout news list: <li> cards with a sponsored card every few items; sponsored cards are NOT items."""
    p = Page(g, url)
    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    lis = ""
    for j in range(n):
        if j and j % 6 == 0:
            ad = p.phrase((3, 5))
            lis += (f'<li class="card card--sponsored"><article><span class="label">Sponsored</span><h2><a href="https://ads.example.com/{g.hexid(6)}">{esc(ad)}</a></h2>'
                    f'<p>{esc(g.sentence(BOILERPLATE_WORDS))}</p></article></li>')
        title = unique_title(g, seen, (4, 9))
        href = f"/story/{g.hexid(8)}"
        items.append({"title": title, "url": href})
        lis += (f'<li class="card"><article><a class="thumb" href="{href}"><img src="/img/{g.hexid(6)}.jpg"></a><div class="body"><h2><a href="{href}">{esc(title)}</a></h2>'
                f'<p>{esc(g.sentence(CONTENT_WORDS, (10, 18)))}</p><div class="foot"><span>{esc(g.rng.choice(CONTENT_WORDS).title())}</span>'
                f'<time>{g.rng.randint(1, 23)}h</time></div></div></article></li>')
    body = (f'<div class="masthead"><a href="/">{esc(p.phrase((1, 1)))}</a><ul class="sections">{p.links(11, False)}</ul></div>'
            f'<section class="latest"><h1>{esc(p.phrase())}</h1><ul class="cards">{lis}</ul></section>'
            f'<div class="newsletter"><h3>{esc(p.phrase())}</h3><form><input type="email"><button>{esc(p.phrase((1, 1)))}</button></form></div>{p.footer(3)}')
    truth = {"type": "grid", "family": "news", "template": "cardrows", "url": url, "n_items": n, "items": items,
             "has_price": False, "noise_titles": sorted(set(p.noise))}
    return doc(g.b_phrase(), body, g), truth


def linkwall(g: Gen, url: str, n: int, idx: int) -> tuple[str, dict[str, Any]]:
    """BBC-front-page-like: every card is ONE link around an image, a heading and a timestamp (no summary text), so
    the whole card is link text; three other card modules (promos, most read) compete with the main one."""
    p = Page(g, url)
    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    cards = ""
    for j in range(n):
        title = unique_title(g, seen, (4, 9))
        href = f"/news/{g.hexid(8)}"
        items.append({"title": title, "url": href})
        cards += (f'<a class="lw-card" href="{href}"><img src="/img/{g.hexid(6)}.jpg" alt=""><h3>{esc(title)}</h3>'
                  f'<span class="lw-meta">{g.rng.randint(1, 23)} hrs ago</span></a>')
    promos = "".join(f'<a class="lw-promo" href="/p/{g.hexid(5)}"><img src="/img/{g.hexid(6)}.jpg"><h3>{esc(p.phrase((3, 6)))}</h3></a>' for _ in range(4))
    most_read = "".join(f'<li><a href="/m/{g.hexid(5)}"><b>{k + 1}</b> {esc(p.phrase((3, 6)))}</a></li>' for k in range(10))
    body = (f'<header><a class="logo" href="/">{esc(p.phrase((1, 1)))}</a><nav><ul>{p.links(14)}</ul></nav></header>'
            f'<main><div class="lw-top">{promos}</div><h1>{esc(p.phrase())}</h1><div class="lw-cards">{cards}</div></main>'
            f'<aside><h2>{esc(p.phrase())}</h2><ol>{most_read}</ol></aside>{p.footer()}')
    truth = {"type": "grid", "family": "news", "template": "linkwall", "url": url, "n_items": n, "items": items,
             "has_price": False, "noise_titles": sorted(set(p.noise))}
    return doc(g.b_phrase(), body, g), truth


def headlinelist(g: Gen, url: str, n: int, idx: int) -> tuple[str, dict[str, Any]]:
    """Holdout: a list of headline links (<li><a><span>title</span></a><time>) beside several other link lists."""
    p = Page(g, url)
    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    lis = ""
    for j in range(n):
        title = unique_title(g, seen, (5, 11))
        href = f"/a/{g.hexid(8)}"
        items.append({"title": title, "url": href})
        lis += f'<li><a href="{href}"><span class="hl">{esc(title)}</span></a><time>{g.rng.randint(1, 59)}m</time></li>'
    side = "".join(f'<div class="rail"><h3>{esc(p.phrase())}</h3><ul>{p.links(7)}</ul></div>' for _ in range(3))
    body = (f'<div class="bar"><ul class="tabs">{p.links(9, False)}</ul></div><div class="layout"><ul class="headlines">{lis}</ul>'
            f'<div class="rails">{side}</div></div>{p.footer(3)}')
    truth = {"type": "grid", "family": "news", "template": "headlinelist", "url": url, "n_items": n, "items": items,
             "has_price": False, "noise_titles": sorted(set(p.noise))}
    return doc(g.b_phrase(), body, g), truth


def ldtrap(g: Gen, url: str, n: int, idx: int) -> tuple[str, dict[str, Any]]:
    """Holdout shop grid whose JSON-LD is a trap: an ItemList of only 4 'featured' products (not shown as cards) and a
    BreadcrumbList. The real results are the DOM cards. Structured data is the right first source only when it is the
    page's list; here an extractor that trusts any ItemList of 3+ items returns 4 wrong items."""
    p = Page(g, url)
    items: list[dict[str, Any]] = []
    cards = ""
    for j in range(n):
        prod = make_product(g, idx * 1000 + j)
        href = f"/item/{g.hexid(7)}"
        items.append({"title": prod["title"], "url": href, "price": prod["price"]})
        cards += (f'<article class="prod"><a class="prod-img" href="{href}"><img src="{prod["images"][0]}" alt=""></a>'
                  f'<h3 class="prod-name"><a href="{href}">{esc(prod["title"])}</a></h3>'
                  f'<span class="prod-price">{esc(prod["price_text"])}</span></article>')
    featured = [make_product(g, 90000 + idx * 10 + k) for k in range(4)]
    item_list = {"@context": "https://schema.org", "@type": "ItemList", "name": "Featured",
                 "itemListElement": [{"@type": "ListItem", "position": k + 1,
                                      "item": {"@type": "Product", "name": f["title"], "url": f"/featured/{g.hexid(6)}",
                                               "offers": {"@type": "Offer", "price": f["price"], "priceCurrency": "USD"}}}
                                     for k, f in enumerate(featured)]}
    crumbs = {"@context": "https://schema.org", "@type": "BreadcrumbList",
              "itemListElement": [{"@type": "ListItem", "position": k + 1, "name": p.phrase((1, 2)),
                                   "item": f"/b/{g.hexid(4)}"} for k in range(3)]}
    body = (f'<script type="application/ld+json">{json.dumps(item_list)}</script>'
            f'<script type="application/ld+json">{json.dumps(crumbs)}</script>'
            f'<header><a class="logo" href="/">{esc(p.phrase((1, 1)))}</a><nav><ul>{p.links(8, False)}</ul></nav></header>'
            f'<main><h1>{esc(p.phrase())}</h1><div class="grid">{cards}</div></main>{p.footer(3)}')
    truth = {"type": "grid", "family": "shop", "template": "ldtrap", "url": url, "n_items": n, "items": items,
             "has_price": True, "noise_titles": sorted(set(p.noise))}
    return doc(g.b_phrase(), body, g), truth


# dev templates are tuned against; holdout templates only report. Pages per template: two sizes each.
PLAN: dict[str, list[tuple[str, Callable[..., tuple[str, dict[str, Any]]], list[int]]]] = {
    "dev": [("navgrid", navgrid, [24, 60]), ("ranktable", ranktable, [30, 45]), ("newsgrid", newsgrid, [24, 40]),
            ("linkwall", linkwall, [30, 48])],
    "holdout": [("tilegrid", tilegrid, [24, 60]), ("storylist", storylist, [25, 40]), ("cardrows", cardrows, [30, 48]),
               ("headlinelist", headlinelist, [40, 60]), ("ldtrap", ldtrap, [24, 36])],
}


def generate(seed: int = 1337) -> dict[str, int]:
    counts: dict[str, int] = {}
    for si, (split, plan) in enumerate(PLAN.items()):
        out = GRID_DIR / split
        out.mkdir(parents=True, exist_ok=True)
        for old in out.glob(f"{PREFIX}*"):
            old.unlink()
        n_docs = 0
        for ti, (name, fn, sizes) in enumerate(plan):
            for k, n in enumerate(sizes):
                g = Gen(random.Random(seed * 1000 + si * 100 + ti * 10 + k))   # one stream per page: pages are independent
                doc_id = f"{PREFIX}{name}_{k:02d}"
                url = f"https://{name}.bench.local/{doc_id}"
                html, truth = fn(g, url, n, k)
                truth["split"] = split
                truth["noise_urls"] = noise_urls(html, truth["items"])
                (out / f"{doc_id}.html").write_text(html, encoding="utf-8")
                (out / f"{doc_id}.json").write_text(json.dumps(truth, indent=1), encoding="utf-8")
                n_docs += 1
        if split == "dev":
            n_docs += _generate_realish(out)
        counts[split] = n_docs
    return counts


def _generate_realish(out: Any) -> int:
    from benchmarks.corpus.realish_cases import ALL

    for build in ALL:
        name, html, titles = build()
        items = [{"title": t} for t in titles]
        doc_id = f"{PREFIX}realish_{name}"
        truth = {"type": "grid", "family": "realish", "template": name, "url": f"https://{name}.bench.local/{doc_id}",
                 "n_items": len(items), "items": items, "has_price": False, "noise_titles": [], "split": "dev",
                 "noise_urls": noise_urls(html, items)}
        (out / f"{doc_id}.html").write_text(html, encoding="utf-8")
        (out / f"{doc_id}.json").write_text(json.dumps(truth, indent=1), encoding="utf-8")
    return len(ALL)


def snapshot_quotes() -> int:
    """Real, scraping-friendly sandbox pages (quotes.toscrape.com). Truth comes from the site's own markup."""
    import lxml.html

    from benchmarks.corpus.snapshot_real import get

    out = GRID_DIR / "holdout"
    out.mkdir(parents=True, exist_ok=True)
    done = 0
    for k, path in enumerate(["/", "/page/3/"]):   # page 2 is already in the main corpus
        url = urljoin("https://quotes.toscrape.com", path)
        html = get(url)
        if not html:
            continue
        root = lxml.html.fromstring(html)
        items = [{"title": " ".join(q.cssselect("span.text")[0].text_content().split())} for q in root.cssselect("div.quote")]
        truth = {"type": "grid", "family": "quotes", "template": "toscrape_quotes", "url": url, "n_items": len(items),
                 "items": items, "has_price": False, "noise_titles": [], "split": "holdout",
                 "match": "title_or_text",          # the item IS the quote text; a heading-less record has no better title
                 "noise_urls": noise_urls(html, [])}
        (out / f"snap_quotes_{k:02d}.html").write_text(html, encoding="utf-8")
        (out / f"snap_quotes_{k:02d}.json").write_text(json.dumps(truth, indent=1), encoding="utf-8")
        done += 1
    return done


def load_grid(split: str | None = None) -> list[dict[str, Any]]:
    """[{"id", "split", "html_path", "truth"}] for the grid corpus."""
    docs = []
    for sp in ([split] if split else ["dev", "holdout"]):
        folder = GRID_DIR / sp
        if not folder.exists():
            continue
        for truth_path in sorted(folder.glob("*.json")):
            docs.append({"id": truth_path.stem, "split": sp, "html_path": str(truth_path.with_suffix(".html")),
                         "truth": json.loads(truth_path.read_text(encoding="utf-8"))})
    return docs


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--seed", type=int, default=1337)
    ap.add_argument("--snapshots", action="store_true", help="also fetch the toscrape sandbox pages (network)")
    args = ap.parse_args()
    print("generated:", generate(args.seed))
    if args.snapshots:
        print("snapshots:", snapshot_quotes())


if __name__ == "__main__":
    main()
