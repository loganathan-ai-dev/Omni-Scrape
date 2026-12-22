"""Corpus for "does this page need JavaScript to show its content?" with exact ground truth.

Positives are the shapes real client-rendered sites send before JavaScript runs: data-in-a-script shells, empty app
roots with a long footer (so naive visible-text checks pass), framework data blobs, skeleton cards and loaders.
Negatives are the look-alikes that must NOT trigger a browser: server-rendered React/Next pages that also have an app
root and big bundles, tracker-heavy articles, tiny static pages and short marketing pages. Every static page of the
main corpus is an additional negative (added by the suite, not copied here).

No single signal separates the two classes: shells whose text lives in a plain ``<div>`` footer, SEO blocks or cookie
dialogs defeat "strip landmarks, count the text", while login forms, galleries, short product pages and 404s are small
and script-heavy without needing a browser. The local test site's own ``/js/{i}`` and ``/spa`` pages are included too.

Written to ``corpus/data/render/{dev,holdout}/`` (the older suites never read these folders). Tune on ``dev``, report
``holdout``. ``snap_quotesjs_00`` is the real quotes.toscrape.com/js/ page as served WITHOUT running its script.

Usage: python -m benchmarks.corpus.render_cases [--seed 1337] [--snapshots]
"""

import argparse
import json
import random
from typing import Any, Callable

from benchmarks.common import CORPUS_DIR
from benchmarks.corpus.generate import BOILERPLATE_WORDS, CONTENT_WORDS, Gen, esc

RENDER_DIR = CORPUS_DIR / "render"
PREFIX = "gen_"
PER_KIND = 3


def js_blob(g: Gen, kb: int) -> str:
    """Pseudo-minified JavaScript of about ``kb`` kilobytes (never executed, only has to look like a bundle)."""
    parts = []
    size = 0
    while size < kb * 1024:
        a, b, c = g.hexid(3), g.hexid(4), g.hexid(3)
        s = f"function {a}({b},{c}){{return {b}.{c}?{b}[{c}]:{g.rng.randint(0, 99999)}}}var {g.hexid(4)}={a}({g.hexid(3)},{g.hexid(3)});"
        parts.append(s)
        size += len(s)
    # The random draws above still happen for every kilobyte (so every other page keeps its content), but only the first
    # 2 KB are stored: the detectors look at what a script does, not at how large the bundle is, and 100 KB of padding per
    # page made this corpus a third of the repository.
    return "".join(parts)[:2048]


def footer(g: Gen, chars: int) -> str:
    links, size = [], 0
    while size < chars:
        label = g.b_phrase((1, 2))
        links.append(f'<a href="/{g.hexid(4)}">{esc(label)}</a>')
        size += len(label) + 2
    return f"<footer><p>{esc(g.sentence(BOILERPLATE_WORDS))}</p>{' '.join(links)}</footer>"


def page(g: Gen, title: str, body: str, scripts_kb: int = 40, head: str = "") -> str:
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{esc(title)}</title>{head}'
            f'<link rel="stylesheet" href="/static/{g.hexid(6)}.css"></head><body>{body}'
            f'<script>{js_blob(g, scripts_kb)}</script></body></html>')


def items_json(g: Gen, n: int) -> str:
    return json.dumps([{"id": i, "title": g.phrase(CONTENT_WORDS, (3, 6)), "price": round(g.rng.uniform(5, 500), 2),
                        "image": f"/img/{g.hexid(8)}.jpg"} for i in range(n)])


def paragraphs(g: Gen, chars: int) -> str:
    out, size = [], 0
    while size < chars:
        p = g.paragraph(CONTENT_WORDS)
        out.append(f"<p>{esc(p)}</p>")
        size += len(p)
    return "".join(out)


# ------------------------------------------------------------------------------------------------ positives
def inline_data_shell(g: Gen) -> str:
    body = (f'<div class="container"><h1>{esc(g.phrase(CONTENT_WORDS, (2, 3)))}</h1><div id="items"></div></div>'
            f"{footer(g, 90)}<script>var data = {items_json(g, 10)};"
            "for (var i in data) { document.getElementById('items').innerHTML += '<div>' + data[i].title + '</div>'; }</script>")
    return page(g, "Items", body, 6)


def app_shell_footer(g: Gen) -> str:
    return page(g, "Search", f'<div id="app"></div>{footer(g, g.rng.randint(450, 900))}', g.rng.randint(60, 140),
                f'<meta name="theme-color" content="#fff">')


def next_data_shell(g: Gen) -> str:
    blob = json.dumps({"props": {"pageProps": {"items": json.loads(items_json(g, 24))}}, "page": "/", "buildId": g.hexid(12)})
    body = (f'<div id="__next"></div>{footer(g, 140)}<script id="__NEXT_DATA__" type="application/json">{blob}</script>'
            f'<script src="/_next/static/{g.hexid(8)}.js" defer></script>')
    return page(g, "Home", body, 50)


def skeleton_shell(g: Gen) -> str:
    cards = "".join('<div class="skeleton-card"><div class="sk-img"></div><div class="sk-line"></div><div class="sk-line short"></div></div>'
                    for _ in range(12))
    nav = " ".join(f'<a href="/{g.hexid(3)}">{esc(g.b_phrase((1, 1)))}</a>' for _ in range(6))
    body = f'<header>{nav}</header><div class="list">{cards}</div><script>fetch("/api/items?page=1").then(r => r.json()).then(render);</script>'
    return page(g, "Browse", body, 30)


def nuxt_shell(g: Gen) -> str:
    body = (f'<div id="__nuxt"><div class="nuxt-loading-indicator"></div></div>{footer(g, 200)}'
            f"<script>window.__NUXT__={{data:{items_json(g, 16)},state:{{}},serverRendered:false}}</script>")
    return page(g, "Store", body, 45)


def angular_shell(g: Gen) -> str:
    body = ('<app-root></app-root><noscript>Please enable JavaScript to continue using this application.</noscript>'
            f'<script src="/runtime.{g.hexid(8)}.js" type="module"></script><script src="/main.{g.hexid(8)}.js" type="module"></script>'
            f"{footer(g, 110)}")
    return page(g, "App", body, 20)


def vue_shell(g: Gen) -> str:
    body = ('<div id="app"><!-- --></div><noscript><strong>We\'re sorry but this app doesn\'t work properly without JavaScript '
            f'enabled. Please enable it to continue.</strong></noscript>{footer(g, 300)}')
    return page(g, "Vue App", body, 35)


def react_loader_footer(g: Gen) -> str:
    body = f'<div id="root"><div class="spinner">Loading...</div></div>{footer(g, g.rng.randint(380, 700))}'
    return page(g, "Dashboard", body, g.rng.randint(80, 160))


def div_footer_shell(g: Gen) -> str:
    """The long text is a plain ``<div class="site-footer">``: no landmark tag for a detector to discount."""
    links, size = [], 0
    target = g.rng.randint(600, 900)
    while size < target:
        label = g.b_phrase((1, 2))
        links.append(f'<a href="/{g.hexid(4)}">{esc(label)}</a>')
        size += len(label) + 2
    foot = f'<div class="site-footer"><p>{esc(g.sentence(BOILERPLATE_WORDS))}</p>{" ".join(links)}</div>'
    return page(g, "Shop", f'<div id="root"></div>{foot}', g.rng.randint(70, 150))


def seo_text_shell(g: Gen) -> str:
    """An empty app mount, a crawler-facing text block of 300-500 characters, and the data as a JSON state blob."""
    seo = f'<div class="seo-block"><h2>{esc(g.phrase(CONTENT_WORDS, (2, 4)))}</h2>{paragraphs(g, 300)}</div>'
    state = f'<script type="application/json" id="initial-state">{items_json(g, 12)}</script>'
    return page(g, "Catalog", f'<div id="app"></div>{seo}{state}', 55)


def consent_shell(g: Gen) -> str:
    """A cookie dialog (250+ characters, in a div) is all the text there is before the app mounts."""
    chars = 0
    text = ""
    while chars < 260:
        s = g.sentence(BOILERPLATE_WORDS)
        text += s + " "
        chars += len(s)
    dialog = (f'<div role="dialog" class="cookie-consent"><h2>{esc(g.b_phrase((1, 2)))}</h2><p>{esc(text.strip())}</p>'
              f'<button>{esc(g.b_phrase((1, 1)))}</button></div>')
    return page(g, "Welcome", f'<div id="root"></div>{dialog}', g.rng.randint(80, 140))


def local_js(g: Gen, k: int) -> str:
    """The local test site's ``/js/{i}`` page, byte for byte."""
    from benchmarks.site.pages import js_page_html

    return js_page_html(str(k))


def local_spa(g: Gen) -> str:
    """The local test site's ``/spa`` page, byte for byte."""
    from benchmarks.site.pages import SPA_HTML

    return SPA_HTML


def local_quotes_js(g: Gen) -> str:
    """The local test site's ``/quotes-js`` page (document.write of a data blob), byte for byte."""
    from benchmarks.site.pages import quotes_js_html

    return quotes_js_html()


def local_shell_footer(g: Gen) -> str:
    """The local test site's ``/shell-footer`` page (empty root, long footer, script renders the products)."""
    from benchmarks.site.pages import shell_footer_html

    return shell_footer_html()


local_quotes_js.pages = 1    # type: ignore[attr-defined]
local_shell_footer.pages = 1  # type: ignore[attr-defined]
local_js.indexed = True      # type: ignore[attr-defined]  # the page number is the instance number
local_spa.pages = 1          # type: ignore[attr-defined]  # one fixed page, not three copies


# ------------------------------------------------------------------------------------------------ negatives
def login_page(g: Gen) -> str:
    """A complete, filled login form (about 80 visible characters) under an app root with a large bundle."""
    body = (f'<div id="root"><form class="login" action="/session" method="post"><h1>Sign in</h1>'
            f'<label>Email<input name="email" type="email"></label><label>Password<input name="pw" type="password"></label>'
            f'<button type="submit">{esc(g.b_phrase((1, 1)))}</button><a href="/reset">Forgot password?</a></form></div>')
    return page(g, "Sign in", body, 100)


def media_gallery(g: Gen) -> str:
    figs = "".join(f'<figure><img src="/img/{g.hexid(8)}.jpg" alt=""><figcaption>{esc(g.phrase(CONTENT_WORDS, (2, 2)))}</figcaption></figure>'
                   for _ in range(12))
    return page(g, "Gallery", f'<main><div class="gallery">{figs}</div></main>', 60)


def ssr_product_short(g: Gen) -> str:
    blob = json.dumps({"props": {"pageProps": {"product": json.loads(items_json(g, 1))[0]}}, "buildId": g.hexid(12)})
    body = (f'<div id="__next"><div class="pdp"><h1>{esc(g.phrase(CONTENT_WORDS, (2, 3)))}</h1>'
            f'<span class="price">${g.rng.randint(5, 400)}.99</span><p>{esc(g.sentence(CONTENT_WORDS, (6, 9)))}</p></div></div>'
            f'<script id="__NEXT_DATA__" type="application/json">{blob}</script>')
    return page(g, "Product", body, 90)


def error_404(g: Gen) -> str:
    body = (f'<div id="root"><div class="error"><h1>Page not found</h1><p>{esc(g.sentence(CONTENT_WORDS, (6, 9)))}</p>'
            f'<a href="/">Back to home</a></div></div>')
    return page(g, "Not found", body, 80)


def ssr_next(g: Gen) -> str:
    links = "".join(f'<li><a href="/p/{g.hexid(5)}">{esc(g.phrase(CONTENT_WORDS, (2, 4)))}</a></li>' for _ in range(12))
    blob = json.dumps({"props": {"pageProps": {"items": json.loads(items_json(g, 8))}}, "buildId": g.hexid(12)})
    body = (f'<div id="__next"><div><h1>{esc(g.phrase(CONTENT_WORDS, (2, 4)))}</h1>{paragraphs(g, 700)}<ul>{links}</ul></div></div>'
            f'<script id="__NEXT_DATA__" type="application/json">{blob}</script>')
    return page(g, "Server rendered", body, 70)


def analytics_article(g: Gen) -> str:
    body = f'<article><h1>{esc(g.phrase(CONTENT_WORDS, (3, 6)))}</h1>{paragraphs(g, 1800)}</article>'
    scripts = "".join(f'<script src="https://cdn.example.com/{g.hexid(6)}.js" async></script>' for _ in range(5))
    return page(g, "Article", body + scripts, 90)


def tiny_static(g: Gen) -> str:
    return (f"<html><head><title>{esc(g.b_phrase((1, 2)))}</title></head><body><h1>Coming soon</h1>"
            f"<p>{esc(g.sentence(CONTENT_WORDS, (6, 10)))}</p></body></html>")


def short_landing(g: Gen) -> str:
    feats = "".join(f"<li><h3>{esc(g.phrase(CONTENT_WORDS, (1, 2)))}</h3><p>{esc(g.sentence(CONTENT_WORDS, (6, 9)))}</p></li>" for _ in range(3))
    body = (f'<main><section class="hero"><h1>{esc(g.phrase(CONTENT_WORDS, (2, 4)))}</h1><p>{esc(g.sentence(CONTENT_WORDS, (12, 18)))}</p>'
            f'<a class="cta" href="/signup">{esc(g.b_phrase((1, 1)))}</a></section><ul class="features">{feats}</ul></main>{footer(g, 220)}')
    return page(g, "Welcome", body, 8)


def react_root_filled(g: Gen) -> str:
    body = (f'<div id="root"><div class="app"><header><nav>{" ".join(esc(g.b_phrase((1, 1))) for _ in range(5))}</nav></header>'
            f'<main><h1>{esc(g.phrase(CONTENT_WORDS, (2, 4)))}</h1>{paragraphs(g, 650)}</main></div></div>')
    return page(g, "Prerendered", body, 120)


def dashboard_table(g: Gen) -> str:
    rows = "".join(f"<tr><td>{esc(g.phrase(CONTENT_WORDS, (1, 2)))}</td><td>{g.rng.randint(1, 9999)}</td><td>{g.rng.randint(1, 99)}%</td></tr>"
                   for _ in range(40))
    body = f'<div id="app"><table><thead><tr><th>Name</th><th>Count</th><th>Rate</th></tr></thead><tbody>{rows}</tbody></table></div>'
    return page(g, "Report", body, 60)


PLAN: dict[str, dict[str, tuple[bool, Callable[..., str]]]] = {
    "dev": {
        "inline_data_shell": (True, inline_data_shell), "app_shell_footer": (True, app_shell_footer),
        "next_data_shell": (True, next_data_shell), "skeleton_shell": (True, skeleton_shell),
        "ssr_next": (False, ssr_next), "analytics_article": (False, analytics_article), "tiny_static": (False, tiny_static),
        "div_footer_shell": (True, div_footer_shell), "consent_shell": (True, consent_shell),
        "login_page": (False, login_page), "media_gallery": (False, media_gallery),
    },
    "holdout": {
        "nuxt_shell": (True, nuxt_shell), "angular_shell": (True, angular_shell), "vue_shell": (True, vue_shell),
        "react_loader_footer": (True, react_loader_footer),
        "short_landing": (False, short_landing), "react_root_filled": (False, react_root_filled),
        "dashboard_table": (False, dashboard_table),
        "seo_text_shell": (True, seo_text_shell), "local_js": (True, local_js), "local_spa": (True, local_spa),
        "local_quotes_js": (True, local_quotes_js), "local_shell_footer": (True, local_shell_footer),
        "ssr_product_short": (False, ssr_product_short), "error_404": (False, error_404),
    },
}


def generate(seed: int = 1337) -> dict[str, int]:
    counts: dict[str, int] = {}
    for si, (split, kinds) in enumerate(PLAN.items()):
        out = RENDER_DIR / split
        out.mkdir(parents=True, exist_ok=True)
        for old in out.glob(f"{PREFIX}*"):
            old.unlink()
        n_docs = 0
        for ki, (kind, (needs_js, fn)) in enumerate(kinds.items()):
            for k in range(getattr(fn, "pages", PER_KIND)):
                g = Gen(random.Random(seed * 7000 + si * 500 + ki * 20 + k))
                doc_id = f"{PREFIX}{kind}_{k:02d}"
                html = fn(g, k) if getattr(fn, "indexed", False) else fn(g)
                (out / f"{doc_id}.html").write_text(html, encoding="utf-8")
                truth = {"type": "render", "kind": kind, "needs_js": needs_js, "split": split,
                         "url": f"https://{kind.replace('_', '-')}.bench.local/{doc_id}"}
                (out / f"{doc_id}.json").write_text(json.dumps(truth, indent=1), encoding="utf-8")
                n_docs += 1
        if split == "dev":
            n_docs += _generate_realish(out)
        counts[split] = n_docs
    return counts


def _generate_realish(out: Any) -> int:
    from benchmarks.corpus.render_realish import P

    for name, (needs_js, html) in P.items():
        doc_id = f"{PREFIX}realish_{name}"
        truth = {"type": "render", "kind": "realish", "needs_js": needs_js, "split": "dev",
                 "url": f"https://{name.replace('_', '-')}.bench.local/{doc_id}"}
        (out / f"{doc_id}.html").write_text(html, encoding="utf-8")
        (out / f"{doc_id}.json").write_text(json.dumps(truth, indent=1), encoding="utf-8")
    return len(P)


def snapshot_quotes_js() -> int:
    """The real JS demo page of quotes.toscrape.com, exactly as a non-rendering client receives it."""
    from benchmarks.corpus.snapshot_real import get

    html = get("https://quotes.toscrape.com/js/")
    if not html:
        return 0
    out = RENDER_DIR / "holdout"
    out.mkdir(parents=True, exist_ok=True)
    (out / "snap_quotesjs_00.html").write_text(html, encoding="utf-8")
    (out / "snap_quotesjs_00.json").write_text(json.dumps({
        "type": "render", "kind": "toscrape_quotes_js", "needs_js": True, "split": "holdout",
        "url": "https://quotes.toscrape.com/js/"}, indent=1), encoding="utf-8")
    return 1


def load_render(split: str | None = None) -> list[dict[str, Any]]:
    docs = []
    for sp in ([split] if split else ["dev", "holdout"]):
        folder = RENDER_DIR / sp
        if not folder.exists():
            continue
        for truth_path in sorted(folder.glob("*.json")):
            docs.append({"id": truth_path.stem, "split": sp, "html_path": str(truth_path.with_suffix(".html")),
                         "truth": json.loads(truth_path.read_text(encoding="utf-8"))})
    return docs


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--seed", type=int, default=1337)
    ap.add_argument("--snapshots", action="store_true", help="also fetch the quotes.toscrape.com/js/ shell (network)")
    args = ap.parse_args()
    print("generated:", generate(args.seed))
    if args.snapshots:
        print("snapshots:", snapshot_quotes_js())


if __name__ == "__main__":
    main()
