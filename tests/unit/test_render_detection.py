"""Does the page need a browser? Escalation, the no-browser fallback and the auto-render safety net."""

import pytest

from omniscrape.classifier.detector import classify_result, needs_rendering
from omniscrape.classifier.strategies import EscalationStrategy
from omniscrape.client import OmniClient
from omniscrape.models import FetchResult, PageType


def doc(body: str, head: str = "", scripts: str = '<script src="/bundle.js"></script>') -> str:
    return f"<!DOCTYPE html><html><head><title>t</title>{head}</head><body>{body}{scripts}</body></html>"


def para(n: int) -> str:
    return "".join(f"<p>Paragraph {i} of server rendered text that a visitor can read without any script at all.</p>" for i in range(n))


BUNDLE = f"<script>{'function a(b){return b+1}' * 3000}</script>"
FOOTER = "<footer><p>Delivery in minutes.</p>" + " ".join(f'<a href="/f/{i}">Footer link {i} about delivery</a>' for i in range(18)) + "</footer>"

SHELLS = {
    "empty root + long footer": doc(f'<div id="root"></div>{FOOTER}'),
    "div footer, no landmark": doc('<div id="app"></div><div class="site-footer">' + "Legal and delivery text. " * 30 + "</div>"),
    "loader only": doc('<div id="root"><div class="spinner">Loading...</div></div>' + FOOTER),
    "next shell": doc('<div id="__next"></div>' + FOOTER, scripts='<script id="__NEXT_DATA__" type="application/json">{"props":{}}</script><script src="/_next/a.js"></script>'),
    "angular": doc("<app-root></app-root>" + FOOTER),
    "vue comment": doc('<div id="app"><!-- --></div><noscript>Please enable JavaScript</noscript>' + FOOTER),
    "single quotes + loading text": doc("<div id='app'>Loading</div>"),
    "script fills an empty container": doc('<h1>Items</h1><div id="items"></div>' + FOOTER, scripts="<script>var d=[1,2];document.getElementById('items').innerHTML=d.join();</script>"),
    "skeleton cards": doc("".join('<div class="skeleton-card"><div class="sk-line"></div></div>' for _ in range(8)), scripts="<script>fetch('/api')</script>"),
    "document.write of markup": doc("<h1>Quotes</h1>", scripts="<script>var d=[1];document.write(\"<div class='quote'>\" + d[0] + \"</div>\");</script>"),
    "empty body with a script": '<html><head><script src="/a.js"></script></head><body></body></html>',
}
COMPLETE = {
    "server rendered root": doc(f'<div id="root"><h1>Title</h1>{para(8)}</div>'),
    "login form under a root": doc('<div id="root"><form><label>Email<input name="e"></label><label>Password<input name="p"></label><button>Sign in</button></form></div>', scripts=BUNDLE),
    "gallery": doc("<main>" + "".join(f'<figure><img src="/i{i}.jpg"><figcaption>Photo {i}</figcaption></figure>' for i in range(12)) + "</main>", scripts=BUNDLE),
    "short product": doc('<div id="__next"><h1>Kettle</h1><span class="price">$25.00</span><p>Boils water quickly.</p></div>', scripts=BUNDLE),
    "404": doc('<div id="root"><h1>Page not found</h1><p>Try the home page.</p></div>', scripts=BUNDLE),
    "tiny static page, no script": "<html><head><title>Soon</title></head><body><h1>Coming soon</h1><p>Back shortly.</p></body></html>",
    "tracker-heavy article": doc(f"<article><h1>News</h1>{para(20)}</article>", scripts="".join(f'<script src="https://cdn.test/{i}.js" async></script>' for i in range(5)) + BUNDLE),
    "widget mount on a long server-rendered page": doc(f'<main>{para(60)}</main><div id="app"></div>'),
    "empty mount, no script": '<html><body><div id="root"></div>' + para(3) + "</body></html>",
    "ad document.write of a script tag": doc(f"<main>{para(4)}</main>", scripts="<script>document.write('<script src=\"//ads.test/a.js\"></' + 'script>');</script>"),
    "json-ld only": doc(f"<main>{para(5)}</main>", head='<script type="application/ld+json">{"@type":"Product"}</script>', scripts=""),
}


@pytest.mark.parametrize("name", sorted(SHELLS))
def test_client_rendered_shells_need_a_browser(name):
    decision = needs_rendering(SHELLS[name])
    assert decision.needs_js and decision.reason, name


@pytest.mark.parametrize("name", sorted(COMPLETE))
def test_complete_pages_never_need_a_browser_however_script_heavy_they_are(name):
    assert not needs_rendering(COMPLETE[name]).needs_js, name


def test_empty_responses_and_the_looks_like_spa_wrapper():
    from omniscrape.classifier.detector import looks_like_spa

    assert needs_rendering("").needs_js and looks_like_spa("") and looks_like_spa(SHELLS["loader only"])
    assert not looks_like_spa(COMPLETE["gallery"]) and bool(needs_rendering(SHELLS["angular"]))


def fetched(html: str, status: int = 200, tier: int = 1) -> FetchResult:
    return FetchResult(url="https://s.test/", status_code=status, html=html, fetcher_tier=tier)


def test_any_2xx_shell_escalates_but_errors_and_challenges_do_not():
    shell = SHELLS["empty root + long footer"]
    assert EscalationStrategy.next_tier(fetched(shell, 200)) == 2
    assert EscalationStrategy.next_tier(fetched(shell, 201)) == 2
    assert EscalationStrategy.next_tier(fetched(shell, 404)) is None
    assert EscalationStrategy.next_tier(fetched(shell, 200, tier=2)) is None
    assert EscalationStrategy.next_tier(fetched(COMPLETE["login form under a root"])) is None
    challenge = "<html><head><title>Just a moment...</title></head><body><script src='/cdn-cgi/challenge-platform/x.js'></script></body></html>"
    assert EscalationStrategy.next_tier(fetched(challenge, 200)) is None     # a challenge is reported, never "rendered"
    assert classify_result(fetched(shell)).page_type == PageType.DYNAMIC_SPA


class FakeClient(OmniClient):
    """OmniClient whose tiers are scripted: tier 1 returns the shell, tier 2 raises or returns the rendered page."""

    def __init__(self, shell: str, rendered: "str | Exception", **kw):
        super().__init__(retries=0, **kw)
        self.shell, self.rendered, self.calls = shell, rendered, []

    async def _fetch_once(self, ref, url, headers, proxy, timeout, domain, **kwargs):
        from omniscrape.fetchers.registry import get_spec

        tier = 2 if get_spec(ref).name == "browser" else 1
        self.calls.append(tier)
        if tier == 1:
            return fetched(self.shell)
        if isinstance(self.rendered, Exception):
            raise self.rendered
        return fetched(self.rendered, tier=2)


RENDERED = doc("<h1>Rendered</h1><ul>" + "".join(f"<li>Rendered product {i} with a long enough name</li>" for i in range(10)) + "</ul>", scripts="")


async def test_a_shell_is_rendered_by_the_browser_tier_automatically():
    async with FakeClient(SHELLS["empty root + long footer"], RENDERED) as client:
        res = await client.fetch("https://s.test/")
    assert client.calls == [1, 2] and res.fetcher_tier == 2 and "Rendered product 3" in res.html


@pytest.mark.parametrize("error", [ImportError("No module named 'playwright'"), RuntimeError("Executable doesn't exist at /x/chrome")])
async def test_without_a_browser_the_unrendered_page_is_returned_with_a_warning(error):
    async with FakeClient(SHELLS["empty root + long footer"], error) as client:
        res = await client.fetch("https://s.test/")
        scraped = await client.scrape("https://s.test/")
    assert res.fetcher_tier == 1 and "omni-scraper[browser]" in res.warnings[0]
    assert "omni-scraper[browser]" in scraped.metadata["warnings"][0]
    async with FakeClient(SHELLS["empty root + long footer"], error) as client:
        with pytest.raises(type(error)):
            await client.fetch("https://s.test/", tier=2)                     # a forced tier still fails loudly


async def test_other_errors_from_the_browser_tier_still_propagate():
    async with FakeClient(SHELLS["empty root + long footer"], ValueError("boom")) as client:
        with pytest.raises(ValueError):
            await client.fetch("https://s.test/")


class SafetyNetClient(OmniClient):
    """Tier 1 returns a page the detector accepts but that builds to nothing; tier 2 returns real content."""

    def __init__(self, **kw):
        super().__init__(retries=0, **kw)
        self.tiers = []

    async def _fetch_chain(self, url, tier, **kwargs):      # fetch() and the auto-render re-fetch both go through the chain
        self.tiers.append(tier)
        if tier == 2:
            return fetched(RENDERED, tier=2)
        return fetched(doc("<div class='x'>.</div>" + "<!-- app -->" * 5, scripts='<script src="/a.js"></script>') + " " * 600)


async def test_scrape_rerenders_a_page_that_built_to_nothing_but_scrape_many_and_explicit_tiers_do_not():
    client = SafetyNetClient()
    res = await client.scrape("https://s.test/")
    assert client.tiers == [None, 2] and "Rendered product 3" in res.fit_markdown
    client = SafetyNetClient()
    await client.scrape("https://s.test/", tier=1)
    await client.scrape("https://s.test/", auto_render=False)
    await client.scrape_many(["https://s.test/a", "https://s.test/b"])
    assert 2 not in client.tiers
    client = SafetyNetClient()
    out = await client.scrape_many(["https://s.test/a"], auto_render=True)
    assert 2 in client.tiers and "Rendered product" in out[0].fit_markdown


async def test_scrape_does_not_launch_a_browser_for_a_real_article():
    class Article(SafetyNetClient):
        async def fetch(self, url, tier=None, **kwargs):
            self.tiers.append(tier)
            return fetched(doc(f"<article><h1>News</h1>{para(12)}</article>"))

    client = Article()
    await client.scrape("https://s.test/")
    assert client.tiers == [None]


# ------------------------------------------------------------------ every signal, each decided by its own rule
PAD = '<link rel="preconnect" href="https://fonts.gstatic.com"><meta property="og:type" content="website">' * 8
INTRO = "<h1>Our shop</h1><p>Welcome to our shop, browse the full range below and enjoy free delivery.</p>"


def signal_page(body: str, scripts: str = '<script src="/bundle.js"></script>') -> str:
    return doc(INTRO + body, head=PAD, scripts=scripts)


SIGNALS = {
    "empty mount": (signal_page('<div id="app"></div>'), "empty mount"),
    "custom element": (signal_page("<shop-app></shop-app>"), "empty mount"),
    "main without id": (signal_page("<main></main>").replace(INTRO, ""), "nothing to read"),
    "skeletons": (signal_page("".join('<div class="MuiSkeleton-root"></div>' for _ in range(8))), "skeleton"),
    "data-bound template": (signal_page('<ul><li v-for="p in products">{{ p.name }}</li></ul>'), "data-bound"),
    "document.write": (signal_page("", scripts="<script>var d=[1];document.write(\"<div class='row'>\" + d[0] + \"</div>\");</script>"), "document.write"),
    "script fills a named container": (signal_page('<div id="items"></div>', scripts="<script>var d=[1,2];for(var i in d){document.getElementById('items').innerHTML+=d[i];}</script>"), "script fills the empty #items"),
    "fetch into a container": (signal_page('<ul class="store-list"></ul>', scripts='<script>$.getJSON("/s.json",function(d){$(".store-list").append("<li>"+d+"</li>")})</script>'), "fetches data"),
    "state blob": (doc("<p>Loading</p>", head=PAD, scripts="<script>window.__INITIAL_STATE__ = {};</script>"), "state blob"),
}


@pytest.mark.parametrize("name", sorted(SIGNALS))
def test_each_signal_fires_on_its_own(name):
    html, reason = SIGNALS[name]
    assert len(html) > 600
    decision = needs_rendering(html)
    assert decision.needs_js and reason in decision.reason, (name, decision)


def test_a_widget_mount_on_an_article_or_next_to_a_filled_mount_is_not_a_shell():
    article = signal_page("<article>" + para(10) + '</article><section class="comments"><div id="app"></div></section>')
    assert not needs_rendering(article).needs_js
    portal = signal_page('<div id="root"><main>' + para(3) + '</main></div><div id="app"></div>')
    assert not needs_rendering(portal).needs_js
    year = signal_page('<p>© <span id="year"></span> Tea Co</p>', scripts='<script>document.getElementById("year").innerHTML=new Date().getFullYear()</script>')
    assert not needs_rendering(year).needs_js
