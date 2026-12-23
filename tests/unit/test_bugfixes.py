"""Regression tests for the bugs fixed before the 0.1.0 release."""

import asyncio
import logging

import pytest

from omniscrape.crawler.robots import WildcardMatcher
from omniscrape.observability.logging import get_logger
from omniscrape.parsers.selector import Selector
from omniscrape.parsers.tables import TableParser
from omniscrape.storage import DuckDBStorage, JSONLStorage

ROBOTS = """
User-agent: *
Disallow: /*?sessionid=
Disallow: /private/
Allow: /private/public.html
Disallow: /*.pdf$

User-agent: omniscrape
Disallow: /only-bot/
""".splitlines()


# ------------------------------------------------------------------ robots.txt wildcards
def test_robots_star_wildcard_blocks_query_pattern():
    m = WildcardMatcher(ROBOTS)
    assert not m.can_fetch("other", "https://a.test/page?sessionid=1")
    assert m.can_fetch("other", "https://a.test/page?q=1")


def test_robots_dollar_anchor_and_longest_match():
    m = WildcardMatcher(ROBOTS)
    assert not m.can_fetch("other", "https://a.test/doc.pdf")
    assert m.can_fetch("other", "https://a.test/doc.pdf?download=1")  # `$` anchors the end
    assert not m.can_fetch("other", "https://a.test/private/x")
    assert m.can_fetch("other", "https://a.test/private/public.html")  # longer Allow wins


def test_robots_specific_agent_group_beats_star_group():
    m = WildcardMatcher(ROBOTS)
    assert not m.can_fetch("omniscrape", "https://a.test/only-bot/x")
    assert m.can_fetch("omniscrape", "https://a.test/private/x")  # `*` rules do not apply to it


def test_robots_empty_disallow_allows_everything():
    assert WildcardMatcher(["User-agent: *", "Disallow:"]).can_fetch("x", "https://a.test/anything")


# ------------------------------------------------------------------ tables
def test_table_parser_does_not_return_header_as_data():
    html = ("<table><thead><tr><th>A</th><th>B</th></tr></thead>"
            "<tbody><tr><td>1</td><td>2</td></tr><tr><td>3</td><td>4</td></tr></tbody></table>")
    table = Selector(html).css("table")[0]
    assert TableParser.parse_table(table) == [{"A": "1", "B": "2"}, {"A": "3", "B": "4"}]


def test_table_parser_header_row_without_thead():
    html = "<table><tr><th>X</th><th>Y</th></tr><tr><td>1</td><td>2</td></tr></table>"
    assert TableParser.parse_table(Selector(html).css("table")[0]) == [{"X": "1", "Y": "2"}]


def test_table_parser_headerless_table_uses_first_row():
    html = "<table><tr><td>k</td><td>v</td></tr><tr><td>a</td><td>b</td></tr></table>"
    assert TableParser.parse_table(Selector(html).css("table")[0]) == [{"k": "a", "v": "b"}]


# ------------------------------------------------------------------ find_by_text / find_by_regex
def test_find_by_text_returns_innermost_elements_only():
    s = Selector("<html><body><div><p>Hello <b>world</b></p><p>Hello again</p></div></body></html>")
    assert [e.tag for e in s.find_by_text("world")] == ["b"]
    assert [e.tag for e in s.find_by_text("hello")] == ["p", "p"]  # not html/body/div


def test_find_by_regex_returns_innermost_elements_only():
    s = Selector("<html><body><div><span>Price: $10</span></div></body></html>")
    assert [e.tag for e in s.find_by_regex(r"\$\d+")] == ["span"]


# ------------------------------------------------------------------ selectolax root access
def test_selectolax_backend_root_level_element_api():
    pytest.importorskip("selectolax")
    s = Selector("<html><body><p>hi</p></body></html>", backend="selectolax")
    assert "hi" in s.text  # inherited Element API must work before .root was touched
    assert s.css("p").getall()


# ------------------------------------------------------------------ logging
def test_logger_writes_to_stderr_not_stdout(capsys):
    name = "omniscrape.test.stderr"
    logging.getLogger(name).handlers.clear()
    get_logger(name).warning("hello")
    out, err = capsys.readouterr()
    assert out == ""
    assert "hello" in err


# ------------------------------------------------------------------ storage
async def test_jsonl_is_durable_and_reusable_after_close(tmp_path):
    path = tmp_path / "out.jsonl"
    storage = JSONLStorage(str(path))
    await storage.write({"a": 1})
    assert path.read_text(encoding="utf-8").strip() == '{"a": 1}'  # visible before close/flush
    await storage.close()
    await storage.write({"b": 2})  # reusable after close
    await storage.close()
    assert len(path.read_text(encoding="utf-8").splitlines()) == 2


async def test_duckdb_accepts_records_with_new_keys(tmp_path):
    duckdb = pytest.importorskip("duckdb")
    storage = DuckDBStorage(str(tmp_path / "x.duckdb"))
    await storage.write({"a": 1})
    await storage.write({"a": 2, "b": [1, 2]})
    await storage.write({"c": 5.5})
    rows = storage._get_con().execute("SELECT a, b, c FROM scraped_data ORDER BY a NULLS LAST").fetchall()
    assert rows == [("1", None, None), ("2", "[1, 2]", None), (None, None, "5.5")]
    await storage.close()
    assert duckdb is not None


# ------------------------------------------------------------------ fetch_many
async def test_fetch_many_cancels_siblings_when_one_fails():
    from omniscrape import OmniClient
    from omniscrape.models import FetchResult

    cancelled = []

    class FakeClient(OmniClient):
        async def fetch(self, url, tier=None, **kwargs):
            if url.endswith("/bad"):
                raise RuntimeError("boom")
            try:
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                cancelled.append(url)
                raise
            return FetchResult(url=url, status_code=200, html="")

    client = FakeClient()
    with pytest.raises(RuntimeError):
        await client.fetch_many(["https://x.test/slow1", "https://x.test/bad", "https://x.test/slow2"])
    assert sorted(cancelled) == ["https://x.test/slow1", "https://x.test/slow2"]


async def test_fetch_many_return_exceptions_collects_errors():
    from omniscrape import OmniClient
    from omniscrape.models import FetchResult

    class FakeClient(OmniClient):
        async def fetch(self, url, tier=None, **kwargs):
            if url.endswith("/bad"):
                raise RuntimeError("boom")
            return FetchResult(url=url, status_code=200, html="ok")

    res = await FakeClient().fetch_many(["https://x.test/a", "https://x.test/bad"], return_exceptions=True)
    assert isinstance(res[1], RuntimeError) and res[0].html == "ok"


# ------------------------------------------------------------------ proxy pool strategies
def test_proxy_pool_sticky_keeps_one_proxy_per_domain():
    from omniscrape import ProxyPoolManager

    pool = ProxyPoolManager(["http://p1:1", "http://p2:2", "http://p3:3"], strategy="sticky")
    first = pool.get_proxy("a.test")
    assert all(pool.get_proxy("a.test") == first for _ in range(20))


def test_proxy_pool_sticky_moves_domain_off_an_unhealthy_proxy():
    from omniscrape import ProxyPoolManager

    pool = ProxyPoolManager(["http://p1:1", "http://p2:2"], strategy="sticky", min_samples=2)
    first = pool.get_proxy("a.test")
    for _ in range(4):
        pool.record_result(first, success=False)
    assert pool.get_proxy("a.test") != first


def test_proxy_pool_random_only_returns_known_healthy_proxies():
    from omniscrape import ProxyPoolManager

    proxies = ["http://p1:1", "http://p2:2", "http://p3:3"]
    pool = ProxyPoolManager(proxies, strategy="random", min_samples=1)
    for _ in range(3):
        pool.record_result(proxies[0], success=False)
    assert {pool.get_proxy() for _ in range(50)} <= set(proxies[1:])


def test_proxy_pool_empty_returns_none():
    from omniscrape import ProxyPoolManager

    assert ProxyPoolManager().get_proxy("a.test") is None


# ------------------------------------------------------------------ review round 2
def test_robots_percent_encoded_rules_match_decoded_and_encoded_urls():
    m = WildcardMatcher(["User-agent: *", "Disallow: /caf%C3%A9/", "Disallow: /search%3Fq"])
    assert not m.can_fetch("x", "https://a.test/caf%C3%A9/menu")
    assert not m.can_fetch("x", "https://a.test/café/menu")
    assert not m.can_fetch("x", "https://a.test/search%3Fq=1")
    assert m.can_fetch("x", "https://a.test/cafe/menu")


def test_robots_groups_for_the_same_agent_are_merged():
    m = WildcardMatcher(["User-agent: *", "Disallow: /a", "", "User-agent: *", "Disallow: /private"])
    assert not m.can_fetch("x", "https://a.test/a/1")
    assert not m.can_fetch("x", "https://a.test/private/x")


def test_robots_crawl_delay_comes_from_the_same_group_as_the_rules():
    m = WildcardMatcher([
        "User-agent: omni", "Crawl-delay: 1", "",
        "User-agent: omniscrape", "Crawl-delay: 10", "Disallow: /x", "",
        "User-agent: *", "Request-rate: 1/5",
    ])
    assert m.crawl_delay("omniscrape") == 10.0
    assert m.crawl_delay("someone-else") == 5.0


async def test_duckdb_keys_differing_only_in_case_share_a_column(tmp_path):
    pytest.importorskip("duckdb")
    storage = DuckDBStorage(str(tmp_path / "c.duckdb"))
    await storage.write({"Title": "a"})
    await storage.write({"title": "b", "x": 1})
    await storage.write_batch([{"X": 2, "TITLE": "c"}])
    rows = storage._get_con().execute('SELECT "Title", x FROM scraped_data').fetchall()
    assert rows == [("a", None), ("b", "1"), ("c", "2")]
    await storage.close()


async def test_iter_scrape_cancels_remaining_downloads_when_caller_stops_early():
    from omniscrape import OmniClient
    from omniscrape.models import FetchResult

    cancelled = []

    class FakeClient(OmniClient):
        async def fetch(self, url, tier=None, **kwargs):
            if not url.endswith("/fast"):
                try:
                    await asyncio.sleep(5)
                except asyncio.CancelledError:
                    cancelled.append(url)
                    raise
            return FetchResult(url=url, status_code=200, html="<title>t</title>")

    gen = FakeClient().iter_scrape(["https://x.test/fast", "https://x.test/slow1", "https://x.test/slow2"])
    async for url, _ in gen:
        assert url.endswith("/fast")
        break
    await gen.aclose()
    assert sorted(cancelled) == ["https://x.test/slow1", "https://x.test/slow2"]


def test_request_queue_persists_tier_across_resume(tmp_path):
    from omniscrape.crawler.queue import RequestQueue
    from omniscrape.crawler.spider import Request

    path = str(tmp_path / "q.db")
    q = RequestQueue(path)
    q.add(Request("https://a.test/js", tier=2))
    q.add(Request("https://a.test/api", tier="httpx"))
    q.add(Request("https://a.test/plain"))
    q.close()
    resumed = RequestQueue(path)
    tiers = {}
    while (item := resumed.pop()) is not None:
        tiers[item[1].url] = item[1].tier
    resumed.close()
    assert tiers == {"https://a.test/js": 2, "https://a.test/api": "httpx", "https://a.test/plain": None}


async def test_mcp_get_markdown_rejects_200_challenge_pages(monkeypatch):
    pytest.importorskip("fastmcp")
    from fastmcp.client import Client

    import omniscrape
    from omniscrape.mcp.server import build_server
    from omniscrape.models import DefenseSystem, FetchResult

    async def fake_fetch(url, **kwargs):
        return FetchResult(url=url, status_code=200, html="<html><body>Just a moment...</body></html>",
                           defense_detected=DefenseSystem.CLOUDFLARE)

    monkeypatch.setattr(omniscrape, "fetch", fake_fetch)
    async with Client(build_server()) as client:
        text = (await client.call_tool("get_markdown", {"url": "https://a.test/"})).content[0].text
    assert text.startswith("Error:") and "cloudflare" in text


# ------------------------------------------------------------------ review round 3 (pre-release code review)
def _ld(*items, body=""):
    import json as _json

    scripts = "".join(f'<script type="application/ld+json">{_json.dumps(i)}</script>' for i in items)
    return f"<html><head><title>T</title>{scripts}</head><body>{body}</body></html>"


def test_json_ld_references_do_not_duplicate_entities():
    from omniscrape import detect_content_type, extract_events, extract_jobs

    job_graph = {"@context": "https://schema.org", "@graph": [
        {"@type": "WebPage", "@id": "#page", "mainEntity": {"@id": "#job"}},
        {"@type": "JobPosting", "@id": "#job", "title": "Engineer", "hiringOrganization": {"name": "Acme"}}]}
    assert [j.title for j in extract_jobs(_ld(job_graph))] == ["Engineer"]
    assert detect_content_type(_ld(job_graph)) == "job"
    event_graph = {"@graph": [{"@type": "WebPage", "mainEntity": {"@id": "#ev"}},
                              {"@type": "Event", "@id": "#ev", "name": "Meetup", "startDate": "2026-12-01"}]}
    assert [e.title for e in extract_events(_ld(event_graph))] == ["Meetup"]
    assert detect_content_type(_ld(event_graph)) == "event"


def test_recipe_steps_keep_numbers_and_split_lines_and_lists():
    from omniscrape.extract.entities import _split_steps

    assert _split_steps("Preheat oven to 350. Mix flour and sugar. Bake 20 minutes.") == \
        ["Preheat oven to 350. Mix flour and sugar. Bake 20 minutes."]
    assert _split_steps("Preheat oven\nMix flour\nBake") == ["Preheat oven", "Mix flour", "Bake"]
    assert _split_steps("1. Preheat to 180C. 2. Mix flour. 3. Bake 20 minutes.") == \
        ["Preheat to 180C.", "Mix flour.", "Bake 20 minutes."]
    assert _split_steps("<ol><li>Chop onions</li><li>Fry 5 minutes</li></ol>") == ["Chop onions", "Fry 5 minutes"]


def test_card_grid_with_product_microdata_is_a_listing_without_a_product():
    from omniscrape import build_scrape_result
    from omniscrape.models import FetchResult

    cards = "".join(f'<div itemscope itemtype="https://schema.org/Product"><a href="/p/{i}" itemprop="url">'
                    f'<span itemprop="name">Item {i}</span></a><span itemprop="price">{i}.99</span></div>'
                    for i in range(24))
    res = build_scrape_result(FetchResult(url="https://shop.test/category/kettles", status_code=200,
                                          html=f"<html><body><h1>Kettles</h1>{cards}</body></html>"))
    assert res.content_type == "listing" and res.product is None


def test_article_markup_keeps_article_even_when_product_markup_exists():
    from omniscrape import build_scrape_result
    from omniscrape.models import FetchResult

    body = "<article><h1>Kettle review</h1><p>" + "We tested this kettle for a month. " * 30 + "</p></article>"
    html = _ld({"@type": "NewsArticle", "headline": "Kettle review", "author": {"name": "Asha"}},
               {"@type": "Product", "name": "Kettle", "review": {"@type": "Review", "reviewBody": "Good"}}, body=body)
    res = build_scrape_result(FetchResult(url="https://news.test/kettle-review", status_code=200, html=html))
    assert res.article is not None and res.product is not None


async def test_scrape_product_returns_raw_extraction_regardless_of_page_type(monkeypatch):
    import omniscrape
    from omniscrape.models import FetchResult

    related = "".join(f'<div class="card"><a href="/item/{i}"><img src="/i{i}.jpg"><h3>Other {i}</h3></a>'
                      f'<span class="price">${i + 10}.00</span></div>' for i in range(24))
    html = (f'<html><body><div class="pdp"><h1>Main Kettle</h1><span class="price">$49.99</span></div>'
            f'<div class="related">{related}</div></body></html>')

    async def fake_fetch(url, **kwargs):
        return FetchResult(url=url, status_code=200, html=html)

    monkeypatch.setattr(omniscrape, "fetch", fake_fetch)
    product = await omniscrape.scrape_product("https://shop.test/p/kettle")
    assert product is not None and product.title == "Main Kettle"


def test_organization_ignores_emails_inside_scripts_and_styles():
    from omniscrape import extract_organization

    html = ('<html><body><script>Sentry.init({dsn:"https://abc123def@o4501.ingest.sentry.io/45"})</script>'
            '<style>/* admin@styles.test */</style><p>Write to hello@shop.test</p></body></html>')
    assert extract_organization(html).emails == ["hello@shop.test"]


def test_find_next_page_ignores_generic_page_wrappers():
    from omniscrape import find_next_page

    assert find_next_page('<div class="page-content"><a href="/guide/install">Next steps</a></div>',
                          "https://docs.test/guide/start") is None
    wrapper = ('<div id="page"><ul class="menu"><li class="active"><a href="/">Home</a></li></ul>'
               '<table class="calendar"><tr><td><a href="/2026/05/03/">3</a></td></tr></table></div>')
    assert find_next_page(wrapper, "https://blog.test/") is None
    pager = '<ul class="page-numbers"><li><span class="current">1</span></li><li><a href="/page/2">2</a></li></ul>'
    assert find_next_page(pager, "https://blog.test/") == "https://blog.test/page/2"


def test_extract_listings_on_an_element_only_searches_inside_it():
    import lxml.html

    from omniscrape import extract_listings

    nav = "".join(f'<li><a href="/n/{i}"><img src="/n{i}.png">Nav {i}</a></li>' for i in range(12))
    results = "".join(f'<div class="hit"><a href="/r/{i}"><img src="/r{i}.jpg"><h3>Result {i}</h3></a>'
                      f'<span class="price">${i}.00</span></div>' for i in range(4))
    root = lxml.html.fromstring(f'<html><body><ul class="nav">{nav}</ul><div id="results">{results}</div></body></html>')
    items = extract_listings(root.get_element_by_id("results"), "https://s.test/")
    assert [i["title"] for i in items] == [f"Result {i}" for i in range(4)]


def test_parse_curl_ansi_c_quoting_from_browsers():
    from omniscrape import parse_curl

    req = parse_curl("curl 'https://x.test/api' --data-raw $'{\"a\":\"b!\",\"q\":\"it\\'s\"}' -H $'cookie: a=1!'")
    assert req["data"] == '{"a":"b!","q":"it\'s"}'
    assert req["headers"]["cookie"] == "a=1!"
    assert parse_curl("curl 'https://x.test/' --data-raw $'caf\\xc3\\xa9\\nline'")["data"] == "café\nline"


@pytest.mark.parametrize("command,url", [
    ("curl -sX POST https://x.com/api -d a=1", "https://x.com/api"),
    ("curl -sSLo page.html https://x.test/p", "https://x.test/p"),
    ("curl --retry-delay 2 https://x.test/a", "https://x.test/a"),
    ("curl -r 0-100 https://x.test/f", "https://x.test/f"),
])
def test_parse_curl_finds_the_real_url(command, url):
    from omniscrape import parse_curl

    assert parse_curl(command)["url"] == url
    if "-sX POST" in command:
        assert parse_curl(command)["method"] == "POST"


async def test_fetch_curl_refuses_post_on_browser_tiers():
    from omniscrape import fetch_curl
    from omniscrape.exceptions import ConfigError

    with pytest.raises(ConfigError, match="tier=1"):
        await fetch_curl("curl https://x.test/search -d q=shoes", tier=2)


async def test_stream_raises_instead_of_hanging_on_unknown_default_session():
    from omniscrape.crawler import CrawlEngine, Spider
    from omniscrape.exceptions import ConfigError

    class Typo(Spider):
        name = "typo"
        start_urls = ["https://a.test/"]
        sessions = {"http": {"tier": 1}}
        default_session = "htp"

    async def consume():
        return [item async for item in CrawlEngine(Typo(), obey_robots=False).stream()]

    with pytest.raises(ConfigError, match="htp"):
        await asyncio.wait_for(consume(), timeout=10)


def test_benchmark_lock_lines_drop_the_project_itself():
    from benchmarks.envs import lock_lines

    frozen = "lxml==6.1.3\n-e file:///repo\nomni-scraper @ file:///repo\nomniscrape==0.1.0\nscrapling==0.5.1\n"
    assert lock_lines(frozen) == ["lxml==6.1.3", "scrapling==0.5.1"]


def test_scrape_result_title_is_whitespace_normalised():
    from omniscrape import build_scrape_result
    from omniscrape.models import FetchResult

    html = "<html><head><title>\n    Books |\n     Books to Scrape - Sandbox\n</title></head><body></body></html>"
    res = build_scrape_result(FetchResult(url="https://books.test/", status_code=200, html=html))
    assert res.title == "Books | Books to Scrape - Sandbox"


def test_extract_product_prefers_product_title_and_paybox_over_unit_price():
    from omniscrape.extract.product import extract_product

    html = """<!doctype html><html><head><title>Buy Ashwagandha | Shop</title></head><body>
    <h1>Potential Savings</h1>
    <div id="dp" class="product-detail">
      <div id="titleSection"><h1><span id="productTitle">Organic Ashwagandha 60 Caplets</span></h1></div>
      <div id="corePriceDisplay_desktop_feature_div">
        <span class="a-price a-text-price a-size-mini pricePerUnit"><span class="a-offscreen">₹3.33</span>/ count</span>
        <span class="a-price priceToPay"><span class="a-offscreen">₹1,899</span></span>
      </div>
      <span id="availability">In Stock</span>
    </div>
    </body></html>"""
    p = extract_product(html, "https://shop.example/dp/B0TEST0001")
    assert p is not None
    assert p.title == "Organic Ashwagandha 60 Caplets"
    assert p.price == 1899.0 and p.currency == "INR"


def test_detect_defense_reports_short_captcha_shell_without_solving():
    from omniscrape.classifier.detector import detect_defense
    from omniscrape.models import DefenseSystem

    html = "<html><title>Robot Check</title><body><form action='/errors/validateCaptcha'><p>Enter the characters you see below</p></form></body></html>"
    assert detect_defense(200, {}, html) == DefenseSystem.AWS_WAF


async def test_fast_fetcher_stateless_and_navigation_headers():
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from omniscrape import OmniClient
    from omniscrape.fetchers.http import FastFetcher

    class CookieEcho(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = json.dumps({k.lower(): v for k, v in self.headers.items()}).encode()
            self.send_response(200)
            self.send_header("Set-Cookie", "trk=abc; Path=/")
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), CookieEcho)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        fetcher = FastFetcher(stateless=True, navigation_headers=True)
        try:
            r1 = json.loads((await fetcher.fetch(f"{base}/1")).html)
            r2 = json.loads((await fetcher.fetch(f"{base}/2")).html)
            assert "cookie" not in r2
            assert r1.get("referer") == "https://www.google.com/"
            assert r1.get("sec-fetch-mode") == "navigate"
        finally:
            await fetcher.close()

        async with OmniClient(retries=0) as client:
            seen = []
            async for u, res in client.iter_fetch([f"{base}/a", f"{base}/b"], tier=1, concurrency=2):
                seen.append((u, res.status_code))
            assert len(seen) == 2 and all(sc == 200 for _, sc in seen)
    finally:
        srv.shutdown()


# ------------------------------------------------------------------ lazy images with a data: placeholder
def test_lazy_image_with_data_placeholder_src_uses_data_src():
    from omniscrape.content.markdown import html_to_markdown

    html = '<body><p><img src="data:image/gif;base64,R0l" data-src="/p.jpg" alt="Mug"></p></body>'
    assert "![Mug](https://s.com/p.jpg)" in html_to_markdown(html, "https://s.com/a")
    only_data = '<body><p>Hi</p><p><img src="data:image/gif;base64,R0l" alt="x"></p></body>'
    assert "![" not in html_to_markdown(only_data, "https://s.com/a")



# ------------------------------------------------------------------ CSS descendant rewrite keeps results identical
def test_css_descendant_rewrite_matches_the_original_translation_on_wide_and_deep_pages():
    from cssselect import HTMLTranslator

    from omniscrape.parsers.selector import Selector, css_to_xpath

    wide = "<html><body>" + "".join(
        f'<div class="row r{i % 3}"><span class="a">A{i}</span><p><b class="a">B{i}</b></p><i>x</i><i>y</i></div>'
        for i in range(300)) + "</body></html>"
    deep = "<html><body>" + "".join(f'<div class="l{i % 4}"><span>s{i}</span>' for i in range(60)) + "</div>" * 60 + "</body></html>"
    queries = [".row .a", "div span", "div > span", "div p b", ".row:nth-child(2) .a", "div :nth-child(2)",
               ".row:first-child span", "div span:nth-of-type(2)", "div.row:last-of-type .a", "div:not(.r1) .a", "div ~ div .a", "span + i",
               ".r0 i:only-child", "div:empty", ".row .a, p b", "body div div span", ".l1 .l2 span"]
    for html in (wide, deep):
        sel = Selector(html)
        root = sel.root                                   # the same tree, so elements are comparable
        translator = HTMLTranslator()
        for q in queries:
            expected = root.xpath(translator.css_to_xpath(q))
            got = [e._node for e in sel.css(q)]
            assert got == expected, q
    assert "descendant-or-self::*/" not in css_to_xpath("div span")


# ------------------------------------------------------------------ css rewrite must not touch string literals
def test_css_descendant_rewrite_leaves_attribute_values_alone():
    from omniscrape.parsers.selector import Selector

    html = ('<html><body><div title="a/descendant-or-self::*/b"><p>hit</p></div></body></html>')
    assert [e.text for e in Selector(html).css('div[title="a/descendant-or-self::*/b"] p')] == ["hit"]


# ------------------------------------------------------------------ generated-schema selector safety (LLM feature)
@pytest.mark.parametrize("q", [
    "//li/following-sibling::li",
    "//li[not(preceding-sibling::li[@class='zz'])]",
    "//li[a[1] or .//b]",                                  # a nested bracket used to hide the descendant search
    "//li[a[b[.//c]]]",
    "//a/preceding-sibling::*",
])
def test_expensive_xpath_is_rejected(q):
    from omniscrape.llm.schema_gen import check_selector

    assert check_selector(q, xpath=True) is not None


def test_label_adjacent_xpath_and_quoted_text_are_still_allowed():
    from omniscrape.llm.schema_gen import check_selector

    assert check_selector("//span[.='Price']/following-sibling::span[1]", xpath=True) is None
    assert check_selector("//a[@title='x//y' or @href='[1]']", xpath=True) is None


def test_css_structural_pseudo_classes_are_capped():
    from omniscrape.llm.schema_gen import check_selector

    assert check_selector("li:nth-child(odd)" * 1, xpath=False) is None
    assert check_selector("li:nth-child(odd):first-child:not(:last-child)", xpath=False) is not None
    assert check_selector(", ".join(["li:nth-child(odd)"] * 3), xpath=False) is not None


@pytest.mark.parametrize("spec", [
    {"selector": "h1", "type": "text", "regex": "(a|aa)+$"},          # ReDoS on page text
    {"selector": "h1", "type": "text", "default": "x"},
    {"selector": "h1", "type": "text", "required": True},
    {"selector": "h1", "type": "nonsense"},
    {"selector": "h1", "xpath": "//h1", "type": "text"},
    {"selector": "h1", "type": "text", "css": "h2"},
])
def test_loaded_generated_schemas_reject_unsupported_spec_keys(tmp_path, spec):
    import json as _json

    from omniscrape.exceptions import ConfigError
    from omniscrape.llm.schema_gen import GeneratedSchema

    path = tmp_path / "gen.json"
    path.write_text(_json.dumps({"format_version": 1, "selectors": {"title": spec}}), encoding="utf-8")
    with pytest.raises(ConfigError):
        GeneratedSchema.load(path)


def test_extract_listings_skips_navigation_and_does_not_glue_prices_to_model_numbers():
    """Regression: the largest cluster of look-alike nodes anywhere won, so a mega-menu beat the results, and card text
    was joined without spaces, so "K531" + "425,29 €" was read as 531425.29."""
    from omniscrape import extract_listings

    menu = "".join(f'<li><a href="/c/{i}">Category {i}</a><span>new</span></li>' for i in range(30))
    cards = "".join(f'<div class="rounded border"><a href="/p/{i}"><img src="/i{i}.jpg"></a><h3>Blender K53{i}</h3>'
                    f'<span class="font-semibold">425,29 €</span></div>' for i in range(5))
    items = extract_listings(f'<html><body><header><ul>{menu}</ul></header><div id="menu-2"><ul>{menu}</ul></div>{cards}</body></html>',
                             "https://s.test/")
    assert [i["title"] for i in items] == [f"Blender K53{i}" for i in range(5)]
    assert {i["price"] for i in items} == {425.29}


def test_extract_listings_reads_three_row_records_and_returns_every_row_story():
    """Regression: <tr> was never considered, so Hacker News-style pages returned nothing."""
    from omniscrape import extract_listings

    rows = "".join(f'<tr class="athing"><td class="title"><span class="titleline"><a href="https://e{i}.test/">Story {i} headline</a></span></td></tr>'
                   f'<tr><td class="subtext"><a href="item?id={i}">{i} comments</a></td></tr><tr class="spacer"></tr>' for i in range(12))
    assert len(extract_listings(f"<html><body><table>{rows}</table></body></html>", "https://n.test/")) == 12


# ----------------------------------------------------------------------------- Phase 3 review fixes: rendering
def test_render_detection_on_pages_written_like_real_framework_output():
    """Regression: the detector only knew its own vocabulary (root/app/__next mounts, 'skeleton-card'), so Blinkit-style
    shells with a long footer, SvelteKit/Ember/Gatsby/web-component/htmx/Alpine/jQuery pages were never rendered, and
    widget mounts on articles, year/map/captcha scripts and portal siblings were wrongly sent to a browser."""
    from benchmarks.corpus.render_realish import P
    from omniscrape.classifier.detector import needs_rendering

    wrong = [(name, needs_rendering(html).reason) for name, (expected, html) in P.items()
             if needs_rendering(html).needs_js != expected]
    assert not wrong


def test_the_detector_is_linear_on_script_heavy_pages():
    import time

    from omniscrape.classifier.detector import needs_rendering, visible_text_length

    calls = "".join(f"document.getElementById('w{i}').innerHTML='x';" for i in range(20000))
    page = f'<html><head><title>t</title></head><body><div id="root"><h1>Admin</h1><p>Sign in</p></div><script>{calls}</script></body></html>'
    start = time.perf_counter()
    needs_rendering(page)
    assert time.perf_counter() - start < 0.5                       # was 5 s on a 1 MB bundle
    start = time.perf_counter()
    visible_text_length("<script>x" * 40000 + "<div id=root " * 40000)
    assert time.perf_counter() - start < 0.5                       # was 14 s on unclosed scripts


def test_non_html_bodies_are_never_rendered_and_a_complete_tiny_page_stays_put():
    from omniscrape.classifier.detector import needs_rendering

    assert not needs_rendering('{"html":"<script>alert(1)</script>","ok":true}', "application/json").needs_js
    assert not needs_rendering('<html><head><script async src="https://t.test/gtag.js"></script></head><body><h1>Thanks!</h1>'
                               "<p>Your message was sent.</p></body></html>").needs_js


def _client_with_missing_browser(error):
    from omniscrape.client import OmniClient
    from omniscrape.models import FetchResult

    shell = ('<html><head><script src="/a.js"></script></head><body><div id="root"></div>' + "<!-- pad -->" * 60 + "</body></html>")

    class C(OmniClient):
        calls: list = []

        async def _fetch_once(self, ref, url, headers, proxy, timeout, domain, **kw):
            from omniscrape.fetchers.registry import get_spec

            tier = 2 if get_spec(ref).name == "browser" else (3 if get_spec(ref).name == "stealth" else 1)
            self.calls.append(tier)
            if tier == 1:
                return FetchResult(url=url, status_code=200, html=shell)
            raise error

    c = C(retries=0)
    c.calls = []
    return c


async def test_a_missing_browser_is_tried_once_per_client_and_warned_once_per_page():
    c = _client_with_missing_browser(ImportError("No module named 'playwright'"))
    first = await c.scrape("https://s.test/a")
    rest = [await c.scrape(f"https://s.test/{i}") for i in range(3)]
    assert c.calls.count(2) == 1 and c.calls.count(1) == 4                # one failed launch attempt, not four
    assert len(first.metadata["warnings"]) == 1 and all(len(r.metadata["warnings"]) == 1 for r in rest)


async def test_swallowed_browser_failures_leave_the_dead_letter_queue_and_breaker_alone(tmp_path):
    from omniscrape.resilience.circuit_breaker import CircuitBreaker
    from omniscrape.resilience.dead_letter import DeadLetterQueue

    c = _client_with_missing_browser(RuntimeError("Executable doesn't exist at /x/chrome"))
    c.dead_letter, c.circuit_breaker = DeadLetterQueue(str(tmp_path / "dl.db")), CircuitBreaker(failure_threshold=2)
    for i in range(6):
        res = await c.fetch(f"https://s.test/{i}")
        assert res.fetcher_tier == 1 and res.warnings
    assert c.dead_letter.list() == []


async def test_a_missing_stealth_extra_is_not_hidden_behind_a_browser_warning():
    from omniscrape.client import OmniClient
    from omniscrape.models import FetchResult

    class C(OmniClient):
        async def _fetch_once(self, ref, url, headers, proxy, timeout, domain, **kw):
            from omniscrape.fetchers.registry import get_spec

            if get_spec(ref).name == "stealth":
                raise ImportError("camoufox is not installed")
            return FetchResult(url=url, status_code=403, html="<html><body>Access denied by Cloudflare</body></html>",
                               headers={"server": "cloudflare"})

    with pytest.raises(ImportError):
        await C(retries=0).fetch("https://s.test/", tier=3)       # an explicit tier 3 (a blocked page no longer escalates to it)


async def test_the_playwright_driver_is_stopped_when_the_browser_cannot_launch(monkeypatch):
    import playwright.async_api as pw

    from omniscrape.fetchers.browser import DynamicFetcher

    stopped = []

    class Driver:
        class chromium:  # noqa: N801
            @staticmethod
            async def launch(**kw):
                raise RuntimeError("Executable doesn't exist")

        async def stop(self):
            stopped.append(1)

    class Starter:
        async def start(self):
            return Driver()

    monkeypatch.setattr(pw, "async_playwright", lambda: Starter())
    fetcher = DynamicFetcher()
    for _ in range(3):
        with pytest.raises(RuntimeError):
            await fetcher._launch()
    assert len(stopped) == 3 and fetcher._playwright is None


async def test_the_auto_render_safety_net_leaves_complete_light_pages_alone():
    from omniscrape.client import OmniClient
    from omniscrape.models import FetchResult

    pages = {
        "iframe": '<html><head><script src="/a.js"></script></head><body><iframe src="https://book.test/widget"></iframe></body></html>',
        "gallery": '<html><head><script src="/a.js"></script></head><body>' + "".join(f'<img src="/i{i}.jpg">' for i in range(5)) + "</body></html>",
        "form": '<html><head><script src="/a.js"></script></head><body><form action="/s"><input name="q"></form></body></html>',
        "json": '{"ok": true, "html": "<script>x</script>"}',
    }
    for name, html in pages.items():
        tiers = []

        class C(OmniClient):
            async def fetch(self, url, tier=None, **kw):
                tiers.append(tier)
                return FetchResult(url=url, status_code=200, html=html + " " * 600,
                                   headers={"content-type": "application/json" if name == "json" else "text/html"})

        await C(retries=0).scrape("https://s.test/")
        assert tiers == [None], name
    tiers.clear()
    await C(retries=0).scrape("https://s.test/", method="POST", data="x=1")
    assert tiers == [None]


async def test_a_page_action_that_raises_is_not_retried_and_is_not_a_network_error():
    from omniscrape.exceptions import NetworkError, PageActionError
    from omniscrape.fetchers.actions import run_playwright_fetch

    class Page:
        url = "https://s.test/"

        async def goto(self, *a, **k):
            return None

        async def wait_for_load_state(self, *a, **k):
            return None

        async def content(self):
            return "<html></html>"

        def on(self, *a):
            return None

        def remove_listener(self, *a):
            return None

        async def evaluate(self, *a, **k):
            return 0

    class Ctx:
        async def cookies(self, *a):
            return []

    runs = []

    async def boom(page):
        runs.append(1)
        raise RuntimeError("my bug")

    with pytest.raises(PageActionError) as info:
        await run_playwright_fetch(Ctx(), Page(), "https://s.test/", page_action=boom, settle_ms=0, max_settle_ms=0)
    assert runs == [1] and not isinstance(info.value, NetworkError) and "my bug" in str(info.value)


async def test_mcp_get_markdown_and_the_cli_summary_show_the_missing_browser_warning(monkeypatch):
    from fastmcp import Client

    import omniscrape
    from omniscrape.cli.main import _summary_table
    from omniscrape.mcp.server import build_server
    from omniscrape.models import FetchResult

    shell = ('<html><head><script src="/a.js"></script></head><body><div id="root"></div>' + "<!-- pad -->" * 60 + "</body></html>")

    async def fake_fetch(url, **kw):
        return FetchResult(url=url, status_code=200, html=shell, warnings=["no browser: pip install omni-scraper[browser]"])

    monkeypatch.setattr(omniscrape, "fetch", fake_fetch)
    async with Client(build_server()) as client:
        text = (await client.call_tool("get_markdown", {"url": "https://s.test/"})).content[0].text
    assert text.startswith("Warning: no browser")
    result = omniscrape.build_scrape_result(await fake_fetch("https://s.test/"))
    cells = [c for col in _summary_table(result).columns for c in col._cells]
    assert any("no browser" in str(c) for c in cells)


def test_schema_generation_does_not_call_a_contact_page_with_a_map_an_empty_shell():
    from omniscrape.classifier.detector import looks_like_spa, visible_text_length

    page = ('<html><head><title>Contact</title><script src="https://maps.test/api.js"></script></head><body><h1>Find us</h1>'
            '<p>12 Harbour Road, Bristol.</p><div id="map"></div><script>var m=document.getElementById("map");'
            'new google.maps.Map(m,{zoom:4});</script><!-- ' + "x" * 600 + ' --></body></html>')
    assert visible_text_length(page) < 200 and not looks_like_spa(page)


# ----------------------------------------------------------------------------- Phase 5: scrape() on pages of hundreds of cards
def _card_grid_page(n: int, markup: str = "") -> str:
    cards = "".join(f'<div class="card"><a href="/p/{i}"><img src="/i{i}.jpg"></a><h3>Grid product {i:03d} name</h3>'
                    f'<span class="price">${i + 5}.00</span></div>' for i in range(n))
    return f"<html><head><title>Shop</title>{markup}</head><body><main><div class=\"grid\">{cards}</div></main></body></html>"


def test_the_repeated_block_check_counts_siblings_once_per_parent_and_gives_the_same_answer():
    """Regression: every price candidate re-counted the siblings of its ancestors (a million genexpr calls on an
    800-card page: seconds in build_scrape_result)."""
    import lxml.html

    from omniscrape.extract.product import _in_repeated_block

    root = lxml.html.fromstring(_card_grid_page(30))
    spans = root.xpath("//span[@class='price']")
    cache: dict = {}
    assert all(_in_repeated_block(s, cache=cache) == _in_repeated_block(s) is True for s in spans)
    filled = len(cache)
    assert filled <= 35                                      # one entry per parent element (30 cards, the grid, main, ...)
    assert all(_in_repeated_block(s, cache=cache) for s in spans) and len(cache) == filled   # a second pass scans nothing new
    lone = lxml.html.fromstring('<html><body><div class="pdp"><h1>Kettle</h1><span class="price">$9</span></div></body></html>')
    assert _in_repeated_block(lone.xpath("//span")[0], cache={}) is False


def test_a_markup_free_card_grid_skips_the_product_and_article_guesses_but_keeps_its_results(monkeypatch):
    from omniscrape.client import build_scrape_result
    from omniscrape.extract import product as product_module
    from omniscrape.models import FetchResult

    def boom(self):
        raise AssertionError("the DOM product guess must not run on a card grid")

    monkeypatch.setattr(product_module.ProductExtractor, "heuristics", boom)
    page = build_scrape_result(FetchResult(url="https://s.test/", status_code=200, html=_card_grid_page(24)))
    assert page.content_type == "listing" and page.product is None and page.article is None
    assert page.metadata["fit_method"] == "listing" and "Grid product 023 name" in page.fit_markdown


def test_a_single_product_page_still_runs_the_product_guess():
    from omniscrape.client import build_scrape_result
    from omniscrape.models import FetchResult

    pdp = ('<html><head><title>Kettle</title></head><body><div class="pdp"><h1>Steel Kettle X100</h1><span class="price">$39.00</span>'
           "<p>Boils a litre in ninety seconds.</p></div></body></html>")
    page = build_scrape_result(FetchResult(url="https://s.test/p", status_code=200, html=pdp))
    assert page.product is not None and page.product.price == 39.0


def _related_cards(n: int = 10) -> str:
    return "".join(f'<div class="rel"><a href="/r/{i}"><img src="/r{i}.jpg"></a><h4><a href="/r/{i}">Related desk item {i}</a></h4>'
                   f'<span class="price">${i + 10}.00</span></div>' for i in range(n))


_PRODUCT_BLOCK = ('<div class="pdp"><h1>Walnut Desk Organiser</h1><span class="price">$49.99</span><p>SKU: WDO-001</p>'
                  "<p>Brand: Oakline</p><p>Solid walnut, five compartments.</p></div>")


@pytest.mark.parametrize("head", [
    '<meta property="og:type" content="product"><meta property="og:title" content="Walnut Desk Organiser">',
    '<script type="application/ld+json">{"@context":"https://schema.org","@type":"ProductGroup","name":"Walnut Desk Organiser"}</script>'])
def test_a_product_page_marked_up_without_a_product_item_keeps_its_dom_price_next_to_a_related_grid(head):
    """Regression: with 8+ related cards the product guess was skipped, but a page typed "product" by og:type or a
    ProductGroup keeps its product, so it lost the DOM price, SKU and brand."""
    from omniscrape.client import build_scrape_result
    from omniscrape.models import FetchResult

    html = f"<html><head><title>Organiser</title>{head}</head><body>{_PRODUCT_BLOCK}<section>{_related_cards()}</section></body></html>"
    page = build_scrape_result(FetchResult(url="https://s.test/p", status_code=200, html=html))
    assert page.content_type == "product" and page.product is not None
    assert page.product.price == 49.99 and page.product.sku == "WDO-001" and page.product.brand == "Oakline"


def test_semantic_extract_product_does_not_cache_a_result_made_without_the_dom_guess():
    from omniscrape.parsers.semantic import SemanticExtractor

    html = f"<html><head><title>Organiser</title></head><body>{_PRODUCT_BLOCK}</body></html>"
    sem = SemanticExtractor(html, url="https://s.test/p")
    assert sem.extract_product(dom_fallback=False) is None
    assert sem.extract_product().price == 49.99          # the later full call still runs the DOM guess


def test_shared_scans_give_the_same_answers_as_private_ones():
    import lxml.html

    from omniscrape.extract.entities import detect_content_type
    from omniscrape.extract.listings import extract_listings
    from omniscrape.parsers.density import DensityAnalyzer

    html = f"<html><body><h1>Shop</h1>{_related_cards(12)}</body></html>"
    root = lxml.html.fromstring(html)
    groups = DensityAnalyzer(root=root).detect_record_groups()
    assert extract_listings(root, "https://s.test/", groups=groups) == extract_listings(root, "https://s.test/")
    assert detect_content_type(root, "https://s.test/", cards=12) == detect_content_type(root, "https://s.test/") == "listing"


def test_a_recipe_or_event_with_a_related_grid_keeps_what_it_is():
    import json

    from omniscrape.client import build_scrape_result
    from omniscrape.models import FetchResult

    recipe = {"@context": "https://schema.org", "@type": "Recipe", "name": "Lemon Cake", "recipeIngredient": ["flour", "lemon"],
              "recipeInstructions": [{"@type": "HowToStep", "text": "Bake it."}]}
    html = (f'<html><head><title>Lemon Cake</title><script type="application/ld+json">{json.dumps(recipe)}</script></head>'
            f"<body><h1>Lemon Cake</h1><p>Mix flour and lemon, then bake for forty minutes until golden.</p>{_related_cards()}</body></html>")
    page = build_scrape_result(FetchResult(url="https://s.test/r", status_code=200, html=html))
    assert page.content_type == "recipe" and page.entities.recipe is not None


def test_the_lazy_and_the_eager_fit_choice_agree_and_an_intro_inside_the_grid_is_not_printed_twice():
    import lxml.html

    from omniscrape.client import _choose_fit
    from omniscrape.content.markdown import fit_markdown
    from omniscrape.content.page import page_markdown
    from omniscrape.parsers.density import DensityAnalyzer

    sentence = "Welcome to the winter collection, chosen by hand for people who read the label. " * 6
    intro = f"<p>{sentence}</p>"
    html = f'<html><head><title>Shop</title></head><body><div class="grid">{intro}{_related_cards(12)}</div></body></html>'
    root = lxml.html.fromstring(html)
    groups = DensityAnalyzer(root=root).detect_record_groups()
    page_md = page_markdown(root, "https://s.test/")
    main_md = fit_markdown(root, "https://s.test/")
    eager = _choose_fit(root, "https://s.test/", "Shop", main_md, page_md, "listing", groups)
    lazy = _choose_fit(root, "https://s.test/", "Shop", lambda: main_md, page_md, "listing", groups)
    assert eager[1] in ("listing", "main+listing") and lazy[1] == "listing" and lazy[0].count(sentence.strip()) <= 1
    assert eager[0].count("Related desk item 5") == 1 and lazy[0].count("Related desk item 5") == 1


def test_the_repeated_block_cache_matches_the_uncached_count_on_a_messy_dom():
    import lxml.html

    from omniscrape.extract.product import _in_repeated_block

    html = ('<html><body><div class="a"><!-- c --><div class=""><span class="p">1</span></div><div><span class="p">2</span></div>'
            '<div class=""><span class="p">3</span></div><div><span class="p">4</span></div><?pi x?><div class="b"><span class="p">5</span></div></div></body></html>')
    root = lxml.html.fromstring(html)
    cache: dict = {}
    assert [_in_repeated_block(s) for s in root.iter("span")] == [_in_repeated_block(s, cache=cache) for s in root.iter("span")]


# ----------------------------------------------------------------------------- final review: article vs related cards, footer-only fit, no-content responses
from omniscrape.client import build_scrape_result  # noqa: E402
from omniscrape.extract.entities import detect_content_type  # noqa: E402
from omniscrape.models import FetchResult  # noqa: E402

_PROSE_WORDS = "river harbor lantern summit meadow copper violet falcon garden signal thistle orbit cedar beacon".split()


def _prose_text(chars: int) -> str:
    out, i = [], 0
    while sum(len(p) for p in out) < chars:
        out.append(" ".join(_PROSE_WORDS[(i + k) % len(_PROSE_WORDS)] for k in range(60)).capitalize() + ".")
        i += 7
    return "".join(f"<p>{p}</p>" for p in out)


def _news_cards(n: int, price: bool = False) -> str:
    return '<div class="grid">' + "".join(
        f'<div class="card"><a href="/item/{i}"><img src="/img/{i}.jpg" alt=""><h3>Related story number {i} here</h3></a>'
        + (f'<span class="price">${10 + i}.99</span>' if price else "") + "</div>" for i in range(n)) + "</div>"


def _news_page(body: str) -> str:
    nav = "<header><nav>" + " ".join(f'<a href="/s/{i}">Section {i}</a>' for i in range(8)) + "</nav></header>"
    return f"<html><head><title>T</title></head><body>{nav}{body}<footer><p>Footer</p></footer></body></html>"


def test_markup_free_article_with_related_cards_stays_an_article():
    html = _news_page(f"<div class='story'><h1>A long story</h1>{_prose_text(3000)}</div><h2>Related</h2>{_news_cards(10)}")
    r = build_scrape_result(FetchResult(url="https://news.test/story", status_code=200, html=html))
    assert r.content_type == "article" and r.article is not None
    assert r.metadata["fit_method"] == "main" and "A long story" in r.fit_markdown
    assert detect_content_type(html, "https://news.test/story") == "article"


def test_review_article_with_priced_picks_is_an_article_not_a_product():
    html = _news_page(f"<div class='review'><h1>Best lamps</h1>{_prose_text(4000)}</div><h2>Shop the picks</h2>{_news_cards(8, price=True)}")
    r = build_scrape_result(FetchResult(url="https://news.test/review", status_code=200, html=html))
    assert r.content_type == "article" and r.product is None


def test_category_intro_above_a_priced_grid_stays_a_listing():
    for intro, n in ((2200, 9), (2500, 24), (5000, 24)):
        html = _news_page(f"<h1>Desks</h1>{_prose_text(intro)}{_news_cards(n, price=True)}")
        r = build_scrape_result(FetchResult(url="https://shop.test/desks", status_code=200, html=html))
        assert r.content_type == "listing", (intro, n)


def test_fit_markdown_is_not_the_footer_when_main_content_keeps_chrome():
    # the local site's /shell-footer page once rendered: extract_main keeps the footer and drops the product list
    items = "".join(f'<li class="product">Rendered product {i}</li>' for i in range(1, 5))
    links = " ".join(f'<a href="/f/{i}">Footer link number {i} about delivery and returns</a>' for i in range(14))
    html = (f'<html><head><title>Grocer</title></head><body><div id="root"><h1>Fresh today</h1><ul>{items}</ul></div>'
            f"<footer><p>Delivery in minutes, every day of the week.</p>{links}</footer></body></html>")
    r = build_scrape_result(FetchResult(url="https://grocer.test/", status_code=200, html=html))
    assert "Rendered product 1" in r.fit_markdown and "Footer link" not in r.fit_markdown
    assert r.metadata["fit_method"] == "page"


def test_no_content_and_empty_non_html_responses_are_not_sent_to_a_browser():
    from omniscrape.classifier.strategies import EscalationStrategy

    def tier(status, ctype, body):
        headers = {"content-type": ctype} if ctype else {}
        return EscalationStrategy.next_tier(FetchResult(url="https://api.test/x", status_code=status, html=body,
                                                        headers=headers, fetcher_tier=1))
    assert tier(204, None, "") is None and tier(205, "text/html", "") is None
    assert tier(200, "application/json", "") is None and tier(201, "text/plain", "") is None
    assert tier(200, "text/html", "") == 2          # an empty HTML page still is a shell, as in 0.2.0


# ------------------------------------------------------------------ Phase B: detection with reasons
def test_kasada_marker_does_not_match_tooltips_or_relationships_scripts():
    from omniscrape.classifier.detector import detect_defense
    from omniscrape.models import DefenseSystem

    for name in ("tooltips.js", "relationships.js"):
        shell = f'<html><head><title>App</title></head><body><div id="root"></div><script src="/static/{name}"></script></body></html>'
        assert detect_defense(200, {}, shell) == DefenseSystem.NONE, name
        assert detect_defense(429, {}, shell) == DefenseSystem.NONE, name
    boot = '<html><body><script>window.KPSDK={};</script><script src="/ips.js?KP_UIDz=1"></script></body></html>'
    assert detect_defense(429, {}, boot) == DefenseSystem.KASADA


def test_a_cdn_header_alone_no_longer_flags_a_401_or_a_503():
    from omniscrape.classifier.detector import detect_defense
    from omniscrape.models import DefenseSystem

    cf = {"server": "cloudflare", "cf-ray": "8a3f-LHR"}
    maintenance = "<html><head><title>Back soon</title></head><body><h1>Scheduled maintenance</h1><p>We return at 06:00.</p></body></html>"
    assert detect_defense(503, cf, maintenance) == DefenseSystem.NONE
    assert detect_defense(401, {**cf, "content-type": "application/json"}, '{"error":"unauthorized"}') == DefenseSystem.NONE
    assert detect_defense(503, {"server": "AkamaiGHost"}, maintenance) == DefenseSystem.NONE
    assert detect_defense(403, cf, maintenance) == DefenseSystem.CLOUDFLARE


def test_challenge_headers_are_trusted_on_any_status():
    from omniscrape.classifier.detector import detect_defense
    from omniscrape.models import DefenseSystem

    assert detect_defense(202, {"X-Amzn-Waf-Action": "challenge"}, "") == DefenseSystem.AWS_WAF
    assert detect_defense(200, {"cf-mitigated": "challenge"}, "<html><body>Please wait.</body></html>") == DefenseSystem.CLOUDFLARE


async def test_a_503_block_page_from_an_unnamed_system_is_not_retried_but_a_bare_503_is():
    from omniscrape.client import OmniClient
    from omniscrape.models import DefenseSystem
    from tests.unit.test_client_and_fetch import ScriptedFetcher, install

    denied = "<html><head><title>Access denied</title></head><body><h1>Access denied</h1><p>Your IP has been blocked.</p></body></html>"
    client = OmniClient(retries=2, retry_delay=0.001)
    t1 = ScriptedFetcher([(503, denied, {"server": "nginx"})])
    install(client, t1=t1)
    res = await client.fetch("https://shop.test/a")
    assert len(t1.calls) == 1 and res.defense_detected == DefenseSystem.UNKNOWN and res.status_code == 503
    client = OmniClient(retries=2, retry_delay=0.001)
    t1 = ScriptedFetcher([(503, "", {})])
    install(client, t1=t1)
    await client.fetch("https://shop.test/a")
    assert len(t1.calls) == 3


async def test_on_challenge_callback_errors_never_propagate_and_it_runs_once_per_fetch():
    from omniscrape.client import OmniClient
    from tests.unit.test_client_and_fetch import ScriptedFetcher, install

    calls: list[int] = []

    def bad(event):
        calls.append(event.status_code)
        raise RuntimeError("boom")

    client = OmniClient(retries=0, on_challenge=bad)
    install(client, t1=ScriptedFetcher([(403, "<html><title>Access Denied</title><h1>Access Denied</h1></html>", {})]))
    res = await client.fetch("https://shop.test/a")
    assert res.status_code == 403 and calls == [403]


# ------------------------------------------------------------------ Review B fixes: block detection must not read data or ordinary pages
_JSON, _TEXT, _HTMLCT = {"content-type": "application/json"}, {"content-type": "text/plain"}, {"content-type": "text/html"}


def _page(title: str, body: str = "", head: str = "") -> str:
    return f"<!DOCTYPE html><html><head><meta charset=utf-8><title>{title}</title>{head}</head><body>{body}</body></html>"


def _system(status: int, headers: dict, body: str) -> str:
    from omniscrape.classifier.detector import diagnose_block

    return diagnose_block(status, headers, body).system.value


def _realish(name: str) -> dict:
    from benchmarks.corpus.defense_realish import CASES

    return next(c for c in CASES if c["name"] == name)


TINY_NOT_BLOCKS = [
    (200, _TEXT, "User-agent: *\nDisallow: /blocked/\nDisallow: /admin/\n"),
    (200, _JSON, '{"id":42,"name":"Ada","blocked":false}'),
    (200, _JSON, '{"ok":true,"captcha":null,"next":"/home"}'),
    (200, _JSON, '{"settings":{"captcha_enabled":true,"recaptcha_site_key":"6Lc"}}'),
    (200, _JSON, '{"status":"verified","message":"Thanks for verifying you are not a robot"}'),
    (200, _HTMLCT, "<p>Comment blocked as spam.</p>"),
    (200, _TEXT, "OK"),
    (200, _JSON, '{"error":null,"automated_requests":12}'),
    (404, _JSON, '{"error":"not found","hint":"Unusual traffic? see docs"}'),
    (200, _HTMLCT, "<html><body><h2>Security check passed</h2></body></html>"),
    (200, _JSON, '{"features":["bot detection","captcha"],"plan":"pro"}'),
    (200, _TEXT, "# humans.txt\nTEAM: Ada\nSite: verify human-made content"),
    (200, _HTMLCT, "<html><head><title>Blocked users</title></head><body><ul><li>none</li></ul></body></html>"),
    (403, _JSON, '{"error":"access denied","reason":"missing scope repo:write"}'),
]


@pytest.mark.parametrize("status,headers,body", TINY_NOT_BLOCKS)
def test_data_bodies_and_tiny_pages_that_mention_block_words_are_not_blocks(status, headers, body):
    assert _system(status, headers, body) == "none"
    assert _system(status, {}, body) == "none"          # the same without a content type (non-HTML bodies do not start with "<")


async def test_a_json_200_saying_blocked_false_is_no_breaker_failure_and_no_anti_bot_page():
    from omniscrape.classifier.detector import classify_result
    from omniscrape.client import OmniClient
    from omniscrape.models import FetchResult, PageType
    from omniscrape.resilience.circuit_breaker import CircuitBreaker
    from tests.unit.test_client_and_fetch import ScriptedFetcher, install

    body = '{"id":42,"name":"Ada","blocked":false,"captcha":"off"}'
    breaker = CircuitBreaker(failure_threshold=1, recovery_timeout=60)
    client = OmniClient(retries=0, circuit_breaker=breaker)
    install(client, t1=ScriptedFetcher([(200, body, _JSON)]))
    for _ in range(3):
        await client.fetch("https://api.test/user/42")          # a failure would open the breaker (threshold 1) and raise on the next call
    assert classify_result(FetchResult(url="u", status_code=200, headers=_JSON, html=body)).page_type != PageType.ANTI_BOT


@pytest.mark.parametrize("status", [404, 410, 451, 500, 502, 504])
def test_an_error_page_off_the_block_statuses_is_that_error_whatever_it_says(status):
    assert _system(status, _HTMLCT, _page("Access denied", "<h1>Access denied</h1><p>Your request was blocked.</p>")) == "none"


def test_ordinary_pages_with_challenge_like_headings_are_not_blocks():
    cf = {"server": "cloudflare", "cf-ray": "8f3c2a1b9d4e7f60-FRA", **_HTMLCT}
    age_gate = _page("Age check", "<h1>Please verify you are 21 years of age</h1><form><button>Enter</button></form>")
    assert _system(200, cf, age_gate) == "none"
    help_page = _page("Why am I asked to verify that I'm not a robot?", "<h1>Why am I asked to verify that I'm not a robot?</h1>" + "<p>Some sites check visitors.</p>")
    assert _system(200, _HTMLCT, help_page) == "none"
    assert _system(200, _HTMLCT, _page("Popup blocked", "<p>Allow pop-ups for this site.</p>")) == "none"
    assert _system(200, _HTMLCT, _page("Blocked users", "<ul><li>nobody</li></ul>")) == "none"
    assert _system(200, _HTMLCT, _page("How to unblock a number", "<h1>How do I get unblocked?</h1><p>Open settings.</p>")) == "none"


def test_verify_you_are_human_on_a_short_200_and_a_bare_blocked_heading_on_a_deny_status_are_still_found():
    assert _system(200, _HTMLCT, _page("Verify you are human", "<h1>Verify you are human</h1><button>Continue</button>")) == "unknown"
    assert _system(403, _HTMLCT, _page("Blocked", "<h1>Blocked</h1><p>Your address cannot use this service.</p>")) == "unknown"
    assert _system(200, {"server": "cloudflare", **_HTMLCT}, _page("Verify you are human", "<h1>Verify you are human</h1>")) == "unknown"   # a 200 gate is not Cloudflare's


def test_a_cdn_is_named_only_on_a_deny_status():
    from omniscrape.classifier.detector import diagnose_block

    body = _page("Request rejected", "<h1>Request rejected</h1><p>The request was rejected.</p>")
    assert diagnose_block(403, {"server": "cloudflare", **_HTMLCT}, body).system.value == "cloudflare"
    assert diagnose_block(200, {"server": "cloudflare", **_HTMLCT}, body).system.value == "unknown"


def test_the_human_tag_challenge_text_is_read_from_visible_text_not_from_scripts_or_links():
    from omniscrape.classifier.strategies import EscalationStrategy
    from omniscrape.models import FetchResult

    case = _realish("neg_px_spa_humans_txt_200")
    assert _system(case["status"], case["headers"], case["body"]) == "none"
    res = FetchResult(url="https://x.test/", status_code=200, headers=case["headers"], html=case["body"], fetcher_tier=1)
    assert EscalationStrategy.next_tier(res) == 2          # an app shell: render it, do not stop


@pytest.mark.parametrize("name", ["neg_cf_jsd_spa_shell_200", "neg_cf_jsd_short_page_200", "neg_kasada_sdk_spa_200"])
def test_vendor_sdks_on_normal_pages_are_not_blocks(name):
    from omniscrape.classifier.detector import diagnose_block
    from omniscrape.classifier.strategies import EscalationStrategy
    from omniscrape.models import FetchResult

    case = _realish(name)
    info = diagnose_block(case["status"], case["headers"], case["body"])
    assert not info.blocked, info
    res = FetchResult(url="https://x.test/", status_code=200, headers=case["headers"], html=case["body"], defense_detected=info.system, fetcher_tier=1)
    assert EscalationStrategy.next_tier(res) == (None if name == "neg_cf_jsd_short_page_200" else 2)


def test_the_aws_waf_integration_sdk_on_an_app_shell_is_not_a_block_but_its_challenge_page_is():
    from omniscrape.classifier.strategies import EscalationStrategy
    from omniscrape.models import FetchResult

    sdk = ('<script type="text/javascript" src="https://ab12.eu-west-1.sdk.awswaf.com/ab12/9f8e/challenge.js" defer></script>'
           '<script>window.addEventListener("load",()=>{window.api=(u,o)=>AwsWafIntegration.fetch(u,o)});</script>')
    head = ('<meta name="viewport" content="width=device-width, initial-scale=1"><link rel="stylesheet" href="/assets/app.71c2.css">'
            '<link rel="modulepreload" href="/assets/vendor.3ac1.js"><script type="module" src="/assets/app.71c2.js"></script>')
    shell = _page("Checkout · Example Shop", '<div id="root"></div>', head + sdk)
    headers = {"server": "CloudFront", **_HTMLCT}
    assert _system(200, headers, shell) == "none"
    res = FetchResult(url="https://x.test/", status_code=200, headers=headers, html=shell, fetcher_tier=1)
    assert EscalationStrategy.next_tier(res) == 2
    challenge = _page("Verifying", '<div id="challenge-container"></div><script>window.gokuProps={"key":"AQID"};</script>' + sdk)
    assert _system(405, _HTMLCT, challenge) == "aws_waf"            # on a block status the SDK script counts
    assert _system(200, _HTMLCT, challenge) == "aws_waf"            # and gokuProps marks a small challenge page on any status


def test_kasada_sdk_on_a_200_is_not_a_block_but_ips_js_is():
    pjs = '<script src="/149e9513-01fa-4fb0-aad4-566afd725d1b/2d206a39-8ed7-437e-a3be-862e0f06eea3/p.js" async></script>'
    ips = '<script src="/7a1b2c3d-4e5f-6071-8293-a4b5c6d7e8f9/0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0/ips.js?x=1" async></script>'
    sdk = "<script>window.KPSDK={};</script>"
    assert _system(200, _HTMLCT, "<html><body>" + sdk + pjs + "</body></html>") == "none"
    assert _system(429, _HTMLCT, "<html><body>" + sdk + ips + "</body></html>") == "kasada"
    assert _system(200, _HTMLCT, "<html><body>" + sdk + ips + "</body></html>") == "kasada"
    assert _system(429, _HTMLCT, "<html><body>" + sdk + pjs + "</body></html>") == "kasada"


def test_cloudflare_fronted_api_429_is_a_rate_limit_and_the_text_1015_error_is_named():
    from omniscrape.classifier.detector import diagnose_block

    cf = {"server": "cloudflare", "cf-ray": "8f3c-FRA", "retry-after": "20", **_JSON}
    assert diagnose_block(429, cf, '{"error":"rate_limit_exceeded"}').system.value == "none"
    info = diagnose_block(429, {"server": "cloudflare", "content-type": "text/plain"}, "error code: 1015")
    assert (info.system.value, info.kind) == ("cloudflare", "rate_limit")
    assert diagnose_block(403, {"content-type": "text/plain"}, "error code: 1020").system.value == "cloudflare"


async def test_a_cloudflare_fronted_api_429_is_retried_but_never_escalated_nor_reported():
    from omniscrape.client import OmniClient
    from tests.unit.test_client_and_fetch import ScriptedFetcher, install

    events: list = []
    headers = {"server": "cloudflare", "cf-ray": "8f3c-FRA", "retry-after": "0", **_JSON}
    client = OmniClient(retries=2, retry_delay=0.001, allow_stealth=True, on_challenge=events.append)
    t1 = ScriptedFetcher([(429, '{"error":"rate_limit_exceeded"}', headers)])
    t3 = ScriptedFetcher([(200, "<html></html>", {})], tier=3)
    install(client, t1=t1, t3=t3)
    res = await client.fetch("https://api.test/v1/items")
    assert res.status_code == 429 and len(t1.calls) == 3 and len(t3.calls) == 0 and events == []


# ------------------------------------------------------------------ Review B fixes: a recognised 429 challenge is not retried
async def test_a_kasada_429_challenge_is_not_retried_and_a_plain_429_still_is():
    from omniscrape.client import OmniClient
    from tests.unit.test_client_and_fetch import ScriptedFetcher, install

    case = _realish("kasada_429_ipsjs")
    client = OmniClient(retries=2, retry_delay=0.001)
    t1 = ScriptedFetcher([(429, case["body"], case["headers"])])
    install(client, t1=t1)
    res = await client.fetch("https://shop.test/a")
    assert len(t1.calls) == 1 and res.defense_detected.value == "kasada"

    client = OmniClient(retries=2, retry_delay=0.001, allow_stealth=True)       # deprecated no-op: no tier-3 request any more
    t1 = ScriptedFetcher([(429, case["body"], case["headers"])])
    t3 = ScriptedFetcher([(429, case["body"], case["headers"])], tier=3)
    install(client, t1=t1, t3=t3)
    await client.fetch("https://shop.test/a")
    assert len(t1.calls) == 1 and len(t3.calls) == 0

    client = OmniClient(retries=2, retry_delay=0.001)
    t1 = ScriptedFetcher([(429, "<html><body>Too many requests</body></html>", {"retry-after": "0"})])
    install(client, t1=t1)
    await client.fetch("https://shop.test/a")
    assert len(t1.calls) == 3


async def test_an_hcaptcha_gate_on_a_429_is_not_retried_but_a_cloudflare_1015_page_is():
    from omniscrape.client import OmniClient
    from tests.unit.test_client_and_fetch import ScriptedFetcher, install

    gate = ('<html><head><title>Verify you are human</title><script src="https://js.hcaptcha.com/1/api.js"></script></head>'
            '<body><div class="h-captcha" data-sitekey="k"></div></body></html>')
    client = OmniClient(retries=2, retry_delay=0.001)
    t1 = ScriptedFetcher([(429, gate, _HTMLCT)])
    install(client, t1=t1)
    await client.fetch("https://shop.test/a")
    assert len(t1.calls) == 1
    cf = _realish("cf_1015_rate_limited_429")
    client = OmniClient(retries=2, retry_delay=0.001)
    t1 = ScriptedFetcher([(429, cf["body"], {**cf["headers"], "retry-after": "0"})])
    install(client, t1=t1)
    await client.fetch("https://shop.test/a")
    assert len(t1.calls) == 3


# ------------------------------------------------------------------ Review B fixes: bounded work on hostile input
def test_hostile_documents_are_diagnosed_in_linear_time_and_never_raise():
    import time

    from omniscrape.classifier.detector import diagnose_block

    html = {"content-type": "text/html"}
    docs = ["<title>" * 3000, "<h1>" * 5000, "awswaf.com/" * 2000, "<" * 1_000_000, "<title>" + "Access " * 150_000 + "</title>",
            bytes(range(256)).decode("latin-1") * 4000, "<script>" * 2800, "<h1 " * 5000]
    for status in (200, 403):
        for body in docs:
            best = 1e9
            for _ in range(3):
                t0 = time.perf_counter()
                diagnose_block(status, html, body)
                best = min(best, time.perf_counter() - t0)
            assert best < 0.05, (status, body[:20], best)
    assert diagnose_block(200, html, None).system.value == "none"            # type: ignore[arg-type]
    assert diagnose_block(403, None, "<title>Access denied</title>").blocked   # type: ignore[arg-type]
    assert diagnose_block(403, {"server": None, "cf-ray": 123, b"x": b"y"}, "<p>x</p>").system.value == "cloudflare"   # type: ignore[dict-item]


# ------------------------------------------------------------------ Review B fixes: on_challenge
async def test_a_bare_503_fires_no_challenge_event_after_retries_but_a_bare_403_does(monkeypatch):
    from omniscrape.client import OmniClient
    from omniscrape.models import DefenseSystem
    from tests.unit.test_client_and_fetch import ScriptedFetcher, install

    async def no_sleep(seconds):         # the 503's Retry-After (60 s) is honoured now: do not really wait
        return None

    from types import SimpleNamespace

    import omniscrape.resilience.retry as retry_mod


    monkeypatch.setattr(retry_mod, "asyncio", SimpleNamespace(sleep=no_sleep))     # only the retry loop's sleep
    events: list = []
    client = OmniClient(retries=2, retry_delay=0.001, on_challenge=events.append)
    t1 = ScriptedFetcher([(503, "<html><body>Back soon.</body></html>", {"retry-after": "60"})])
    install(client, t1=t1)
    res = await client.fetch("https://shop.test/a")
    assert res.status_code == 503 and len(t1.calls) == 3 and events == []

    client = OmniClient(retries=0, on_challenge=events.append)
    install(client, t1=ScriptedFetcher([(403, "<html><body>no</body></html>", {})]))
    await client.fetch("https://shop.test/b")
    assert len(events) == 1 and events[0].status_code == 403
    assert (events[0].block.system, events[0].block.kind) == (DefenseSystem.NONE, "block") and events[0].block.evidence

    events.clear()                                  # a 503 that is recognised as a block is reported
    client = OmniClient(retries=0, on_challenge=events.append)
    install(client, t1=ScriptedFetcher([(503, _page("Access denied", "<h1>Access denied</h1><p>Your IP has been blocked.</p>"), _HTMLCT)]))
    await client.fetch("https://shop.test/c")
    assert len(events) == 1 and events[0].block.system == DefenseSystem.UNKNOWN


async def test_a_fetch_made_inside_the_callback_does_not_notify_again():
    from omniscrape.client import OmniClient
    from tests.unit.test_client_and_fetch import ScriptedFetcher, install

    events: list = []

    async def callback(event):
        events.append(event.url)
        await client.fetch("https://shop.test/again")          # a callback that re-fetches a blocked URL must not recurse

    client = OmniClient(retries=0, on_challenge=callback)
    install(client, t1=ScriptedFetcher([(403, "<html><body>no</body></html>", {})]))
    await client.fetch("https://shop.test/a")
    assert events == ["https://shop.test/a"]
    await client.fetch("https://shop.test/b")          # and the guard is released afterwards
    assert events == ["https://shop.test/a", "https://shop.test/b"]


# ------------------------------------------------------------------ Review B nice-to-haves
@pytest.mark.parametrize("name", ["wordfence_firewall_403", "wordfence_rate_limit_503", "google_sorry_429", "reddit_network_security_403",
                                  "aliyun_waf_405_zh", "ddos_guard_ru_403", "cloudfront_waf_block_403"])
def test_generic_block_pages_in_other_wording_are_found(name):
    case = _realish(name)
    assert _system(case["status"], case["headers"], case["body"]) != "none"


def test_cloudfront_request_blocked_is_aws_waf_and_non_html_cdn_403s_are_not_attributed():
    case = _realish("cloudfront_waf_block_403")
    assert _system(case["status"], case["headers"], case["body"]) == "aws_waf"
    cf = {"server": "cloudflare", "cf-ray": "8f3c-FRA"}
    assert _system(403, {**cf, **_JSON}, '{"error":"forbidden"}') == "none"
    assert _system(403, {**cf, "content-type": "text/html"}, "<html><body>x</body></html>") == "cloudflare"
    assert _system(403, cf, "") == "cloudflare"                      # no content type: nothing says it is data


def test_the_datadome_header_alone_counts_only_on_403_405_and_429():
    headers = {"x-datadome": "protected", "x-dd-b": "1", **_HTMLCT}
    body = "<html><body>x</body></html>"
    for status in (403, 405, 429):
        assert _system(status, headers, body) == "datadome"
    for status in (200, 401, 503):
        assert _system(status, headers, body) == "none"
    assert _system(503, headers, '<script src="https://js.datadome.co/tags.js"></script>') == "datadome"      # a body marker still counts


def test_evidence_never_holds_page_text():
    from omniscrape.classifier.detector import diagnose_block

    secret = "order-7781-for-jane.doe@example.com"
    for status, body in ((403, _page("Access denied", f"<h1>Access denied</h1><p>{secret}</p>")),
                         (200, _page("Verify you are human", f"<p>{secret}</p>")),
                         (403, f"<p>Your request has been blocked. {secret}</p>")):
        info = diagnose_block(status, _HTMLCT, body)
        assert info.blocked and secret not in info.evidence and secret not in (info.reason or "") and len(info.evidence) < 120


# ------------------------------------------------------------------ Phase C: one browser identity, state kept across tiers
@pytest.mark.parametrize("platform,token", [("win32", "Windows NT 10.0; Win64; x64"), ("linux", "X11; Linux x86_64"),
                                            ("darwin", "Macintosh; Intel Mac OS X 10_15_7"), ("freebsd14", "X11; Linux x86_64")])
def test_browser_user_agent_is_chromes_reduced_format_with_the_hosts_os_token(platform, token):
    """Runs on any host (the platform is a parameter), so the Linux and macOS strings are checked even from Windows; the
    end-to-end Linux/macOS /whoami checks need those hosts and have not been run here."""
    from omniscrape.fetchers.base import browser_user_agent

    assert browser_user_agent("160.0.8195.19", platform) == (
        f"Mozilla/5.0 ({token}) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/160.0.0.0 Safari/537.36")


def test_browser_user_agent_defaults_to_sys_platform_and_rejects_non_versions(monkeypatch):
    import sys

    from omniscrape.fetchers.base import browser_user_agent, derived_user_agent

    monkeypatch.setattr(sys, "platform", "linux")
    assert "X11; Linux x86_64" in browser_user_agent("131.0.1.2") and "Chrome/131.0.0.0" in browser_user_agent("131.0.1.2")
    monkeypatch.setattr(sys, "platform", "darwin")
    assert "Intel Mac OS X 10_15_7" in browser_user_agent("131")
    with pytest.raises(ValueError):
        browser_user_agent("Lightpanda")
    assert derived_user_agent("") is None and derived_user_agent(None) is None and derived_user_agent("Lightpanda") is None
    assert derived_user_agent("160.0.8195.19") is not None


class _PlaywrightSpy:
    """A stand-in Playwright driver for DynamicFetcher: records launches, contexts and the persistent-context call. Its
    browsers answer ``Browser.getVersion`` over a browser CDP session like Chromium does (``native_ua`` overrides the answer;
    ``gate`` blocks that answer until the event is set, to hold a launch open)."""

    def __init__(self, version="160.0.8195.19", fail_channel=None, native_ua=None, gate=None):
        self.launches, self.contexts, self.persistent, self.cdp = [], [], [], []
        self.closed_browsers, self.stopped = 0, 0
        self.version, self.fail_channel, self.native_ua, self.gate = version, fail_channel, native_ua, gate
        spy = self

        class Context:
            async def close(self):
                return None

            async def route(self, *a, **k):
                return None

        class Session:
            def __init__(self, native):
                self.native = native

            async def send(self, method):
                assert method == "Browser.getVersion"
                if spy.gate is not None:
                    await spy.gate.wait()
                return {"userAgent": self.native}

            async def detach(self):
                return None

        class Browser:
            def __init__(self, headless=True):
                self.version = spy.version
                token = "HeadlessChrome" if headless else "Chrome"
                self.native = spy.native_ua or (
                    f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) {token}/{spy.version} Safari/537.36")

            async def new_browser_cdp_session(self):
                return Session(self.native)

            async def new_context(self, **kw):
                spy.contexts.append(kw)
                return Context()

            async def close(self):
                spy.closed_browsers += 1

        class Chromium:
            @staticmethod
            async def launch(**kw):
                spy.launches.append(kw)
                if spy.fail_channel and kw.get("channel") == "chromium":
                    raise RuntimeError(spy.fail_channel)
                return Browser(kw.get("headless", True))

            @staticmethod
            async def launch_persistent_context(path, **kw):
                spy.persistent.append((path, kw))
                return Context()

            @staticmethod
            async def connect_over_cdp(url):
                spy.cdp.append(url)
                return Browser()

        self.chromium = Chromium()

    async def stop(self):
        self.stopped += 1


_MISSING_BUILD = "BrowserType.launch: Executable doesn't exist at /x/chromium-1200/chrome"


def _spy_playwright(monkeypatch, *, new_headless=True, **kw):
    import playwright.async_api as pw

    import omniscrape.fetchers.base as base

    spy = _PlaywrightSpy(**kw)

    class Starter:
        async def start(self):
            return spy

    monkeypatch.setattr(pw, "async_playwright", lambda: Starter())
    monkeypatch.setattr(base, "playwright_supports_new_headless", lambda: new_headless)
    return spy


async def test_tier2_sends_a_user_agent_derived_from_the_browser_it_launched_not_a_fixed_chrome_124(monkeypatch):
    from omniscrape.fetchers.base import DEFAULT_USER_AGENT, browser_user_agent
    from omniscrape.fetchers.browser import DynamicFetcher

    spy = _spy_playwright(monkeypatch, version="171.0.9000.4")
    fetcher = DynamicFetcher()
    await fetcher._init_browser()
    await fetcher._new_context(None, None)
    ua = spy.contexts[0]["user_agent"]
    assert ua == browser_user_agent("171.0.9000.4") and "Chrome/171.0.0.0" in ua and ua != DEFAULT_USER_AGENT
    assert fetcher.user_agent is None
    assert DEFAULT_USER_AGENT.endswith("Chrome/124.0.0.0 Safari/537.36")          # still importable, no longer sent


async def test_tier2_explicit_user_agent_is_sent_as_given(monkeypatch):
    from omniscrape.fetchers.browser import DynamicFetcher

    spy = _spy_playwright(monkeypatch)
    fetcher = DynamicFetcher(user_agent="MyCrawler/2.0 (+https://me.test)")
    await fetcher._init_browser()
    await fetcher._new_context(None, None)
    assert spy.contexts[0]["user_agent"] == "MyCrawler/2.0 (+https://me.test)"


@pytest.mark.parametrize("kw,supported,channel", [
    ({}, True, None),                                                        # the default: the headless shell (fast, light)
    ({"new_headless": False}, True, None),
    ({"new_headless": True}, True, "chromium"),                              # opt in: client hints without a HeadlessChrome brand
    ({"new_headless": True, "headless": False}, True, None),                 # headed is headed
    ({"new_headless": True, "executable_path": "/opt/chrome/chrome"}, True, None),   # an explicit executable is used as given
    ({"new_headless": True}, False, None),                                   # Playwright < 1.49 has no such channel
])
async def test_tier2_runs_the_headless_shell_unless_new_headless_is_asked_for(monkeypatch, kw, supported, channel):
    from omniscrape.fetchers.browser import DynamicFetcher

    spy = _spy_playwright(monkeypatch, new_headless=supported)
    await DynamicFetcher(**kw)._init_browser()
    assert spy.launches[0].get("channel") == channel and len(spy.launches) == 1


async def test_tier2_new_headless_falls_back_to_the_shell_with_a_log_line_when_the_build_is_missing(monkeypatch, caplog):
    from omniscrape.fetchers.base import browser_user_agent
    from omniscrape.fetchers.browser import DynamicFetcher

    spy = _spy_playwright(monkeypatch, fail_channel=_MISSING_BUILD)
    fetcher = DynamicFetcher(new_headless=True)
    await fetcher._init_browser()
    assert [kw.get("channel") for kw in spy.launches] == ["chromium", None]
    await fetcher._new_context(None, None)
    assert spy.contexts[0]["user_agent"] == browser_user_agent("160.0.8195.19") and "screen" not in spy.contexts[0]
    assert "new headless is not available" in caplog.text        # the library logger writes to stderr (never stdout)


async def test_a_launch_failure_that_is_not_a_missing_build_is_raised_not_retried_as_the_shell(monkeypatch):
    from omniscrape.fetchers.browser import DynamicFetcher

    spy = _spy_playwright(monkeypatch, fail_channel="BrowserType.launch: Failed to create a ProcessSingleton for your profile directory")
    fetcher = DynamicFetcher(new_headless=True)
    with pytest.raises(RuntimeError, match="ProcessSingleton"):
        await fetcher._init_browser()
    assert [kw.get("channel") for kw in spy.launches] == ["chromium"] and spy.stopped == 1 and fetcher._browser is None


async def test_the_missing_new_headless_note_is_logged_once_on_old_playwright(monkeypatch, caplog):
    import omniscrape.fetchers.base as base
    from omniscrape.fetchers.browser import DynamicFetcher

    monkeypatch.setattr(base, "_NOTED", set())
    _spy_playwright(monkeypatch, new_headless=False)
    for _ in range(2):
        await DynamicFetcher(new_headless=True)._init_browser()
    assert caplog.text.count("needs Playwright >= 1.49") == 1


async def test_tier2_new_headless_contexts_get_a_desktop_sized_screen(monkeypatch):
    from omniscrape.fetchers.browser import DynamicFetcher

    spy = _spy_playwright(monkeypatch)
    fetcher = DynamicFetcher(new_headless=True, viewport={"width": 1366, "height": 900})
    await fetcher._init_browser()
    await fetcher._new_context(None, None)
    assert spy.contexts[0]["screen"] == {"width": 1920, "height": 1080}
    shell = DynamicFetcher()
    await shell._init_browser()
    await shell._new_context(None, None)
    assert "screen" not in spy.contexts[1]


async def test_tier2_headed_passes_no_user_agent_and_new_headless_does_not_matter(monkeypatch):
    from omniscrape.fetchers.browser import DynamicFetcher

    spy = _spy_playwright(monkeypatch)
    for kw in ({"headless": False}, {"headless": False, "new_headless": True}):
        fetcher = DynamicFetcher(**kw)
        await fetcher._init_browser()
        await fetcher._new_context(None, None)
    assert all("user_agent" not in c for c in spy.contexts) and len(spy.contexts) == 2        # a headed browser reports a clean agent


async def test_tier2_persistent_profile_reads_the_version_from_a_throwaway_launch(monkeypatch, tmp_path):
    from omniscrape.fetchers.base import browser_user_agent
    from omniscrape.fetchers.browser import DynamicFetcher

    spy = _spy_playwright(monkeypatch, version="158.0.1.1")
    fetcher = DynamicFetcher(user_data_dir=str(tmp_path / "profile"))
    await fetcher._init_browser()
    assert len(spy.launches) == 1 and spy.launches[0]["headless"] is True            # the probe
    path, kw = spy.persistent[0]
    assert kw["user_agent"] == browser_user_agent("158.0.1.1") and kw["channel"] is None
    spy2 = _spy_playwright(monkeypatch)
    fixed = DynamicFetcher(user_data_dir=str(tmp_path / "p2"), user_agent="Fixed/1")
    await fixed._init_browser()
    assert spy2.launches == [] and spy2.persistent[0][1]["user_agent"] == "Fixed/1"      # nothing to derive, nothing to probe
    spy3 = _spy_playwright(monkeypatch)
    headed = DynamicFetcher(user_data_dir=str(tmp_path / "p3"), headless=False)
    await headed._init_browser()
    assert spy3.launches == [] and "user_agent" not in spy3.persistent[0][1]            # headed: no probe, no override
    spy4 = _spy_playwright(monkeypatch)
    await DynamicFetcher(user_data_dir=str(tmp_path / "p4"), new_headless=True)._init_browser()
    assert spy4.persistent[0][1]["channel"] == "chromium"


_LINUX_REMOTE = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) HeadlessChrome/131.0.6778.33 Safari/537.36"


async def test_tier2_over_cdp_uses_the_remote_browsers_own_agent_so_the_os_comes_from_the_remote_machine(monkeypatch):
    from omniscrape.fetchers.browser import DynamicFetcher

    spy = _spy_playwright(monkeypatch, native_ua=_LINUX_REMOTE)         # a Linux remote, whatever this host is
    fetcher = DynamicFetcher(cdp_url="http://127.0.0.1:9222")
    await fetcher._init_browser()
    await fetcher._new_context(None, None)
    assert spy.contexts[0]["user_agent"] == ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
                                             "Chrome/131.0.0.0 Safari/537.36")
    assert spy.launches == []                                              # nothing was launched to find that out


@pytest.mark.parametrize("native", [
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",   # headed remote: clean already
    "Lightpanda/1.0",                                                                                          # not Chrome at all
])
async def test_tier2_over_cdp_leaves_a_remote_agent_alone_when_it_does_not_say_headless(monkeypatch, native):
    from omniscrape.fetchers.browser import DynamicFetcher

    spy = _spy_playwright(monkeypatch, native_ua=native)
    fetcher = DynamicFetcher(cdp_url="http://127.0.0.1:9222")
    await fetcher._init_browser()
    await fetcher._new_context(None, None)
    assert "user_agent" not in spy.contexts[0]


async def test_tier2_over_cdp_without_cdp_sessions_leaves_the_agent_alone(monkeypatch):
    """A browser that cannot answer Browser.getVersion nor open a throwaway page (the Lightpanda case, not verified here)."""
    from omniscrape.fetchers.browser import DynamicFetcher

    spy = _spy_playwright(monkeypatch, version="Lightpanda/1.0")
    fetcher = DynamicFetcher(cdp_url="http://127.0.0.1:9222")
    await fetcher._init_browser()
    fetcher._browser.new_browser_cdp_session = None          # not supported
    fetcher._effective_user_agent = None
    from omniscrape.fetchers.base import user_agent_override

    async def no_context(**kw):
        raise RuntimeError("unsupported")

    fetcher._browser.new_context = no_context
    assert await user_agent_override(fetcher._browser, local=False, headless=True) is None
    assert spy.cdp


# -- the launch is published only when complete: no half-built browser for a concurrent or a cancelled caller
async def test_a_second_fetch_during_the_user_agent_probe_gets_the_same_derived_agent(monkeypatch):
    import asyncio

    from omniscrape.fetchers.base import browser_user_agent
    from omniscrape.fetchers.browser import DynamicFetcher

    gate = asyncio.Event()
    spy = _spy_playwright(monkeypatch, gate=gate)
    fetcher = DynamicFetcher()
    first = asyncio.create_task(fetcher._init_browser())
    await asyncio.sleep(0.05)                       # the launch is parked inside the user agent probe
    assert fetcher._browser is None                 # ... and nothing is published yet
    second = asyncio.create_task(fetcher._init_browser())
    await asyncio.sleep(0.05)
    assert not second.done()
    gate.set()
    await asyncio.gather(first, second)
    for _ in range(2):
        await fetcher._new_context(None, None)
    assert [c["user_agent"] for c in spy.contexts] == [browser_user_agent("160.0.8195.19")] * 2 and len(spy.launches) == 1


async def test_cancelling_the_launch_mid_probe_leaves_no_browser_and_the_next_call_launches_again(monkeypatch):
    import asyncio

    from omniscrape.fetchers.browser import DynamicFetcher

    gate = asyncio.Event()
    spy = _spy_playwright(monkeypatch, gate=gate)
    fetcher = DynamicFetcher()
    task = asyncio.create_task(fetcher._init_browser())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert fetcher._browser is None and fetcher._persistent is None and fetcher._playwright is None
    assert spy.closed_browsers == 1 and spy.stopped == 1                       # the half-launched browser and the driver are closed
    gate.set()
    await fetcher._init_browser()
    assert fetcher._browser is not None and len(spy.launches) == 2 and fetcher._effective_user_agent


async def test_cancelling_a_persistent_launch_mid_blocking_install_leaves_nothing_published(monkeypatch, tmp_path):
    import asyncio

    from omniscrape.fetchers.browser import DynamicFetcher

    spy = _spy_playwright(monkeypatch)
    release = asyncio.Event()
    original = spy.chromium.launch_persistent_context

    async def slow_persistent(path, **kw):
        context = await original(path, **kw)

        async def route(*a, **k):
            await release.wait()                    # ``_install_blocking`` parks here

        context.route = route
        return context

    spy.chromium.launch_persistent_context = slow_persistent
    fetcher = DynamicFetcher(user_data_dir=str(tmp_path / "profile"))
    task = asyncio.create_task(fetcher._init_browser())
    await asyncio.sleep(0.05)
    assert fetcher._persistent is None              # not visible before _install_blocking finished
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert fetcher._persistent is None and fetcher._browser is None and fetcher._playwright is None
    release.set()
    await fetcher._init_browser()
    assert fetcher._persistent is not None


async def test_close_stops_the_driver_even_when_closing_the_browser_fails(monkeypatch):
    from omniscrape.fetchers.browser import DynamicFetcher

    spy = _spy_playwright(monkeypatch)
    fetcher = DynamicFetcher()
    await fetcher._init_browser()

    async def boom():
        raise RuntimeError("browser already gone")

    fetcher._browser.close = boom
    with pytest.raises(RuntimeError, match="already gone"):
        await fetcher.close()
    assert spy.stopped == 1 and fetcher._playwright is None and fetcher._browser is None


# -- cookies, proxy and identity across an escalation
def _spy_fetcher(tier, responder, calls):
    from omniscrape.fetchers.base import BaseFetcher

    class Spy(BaseFetcher):
        async def fetch(self, url, **kw):
            calls.append({"tier": tier, "url": url, **kw})
            return responder(tier, url, kw)

        async def close(self):
            return None

    Spy.tier = tier
    return Spy()


_SHELL = ('<html><head><script src="/a.js"></script></head><body><div id="root"></div>' + "<!-- pad -->" * 60 + "</body></html>")


def _escalating_client(calls, *, cookies_t1=None, final_url_t1=None, **client_kw):
    from omniscrape.client import OmniClient
    from omniscrape.models import FetchResult

    def respond(tier, url, kw):
        if tier == 1:
            return FetchResult(url=final_url_t1 or url, status_code=200, html=_SHELL, cookies=dict(cookies_t1 or {}), fetcher_tier=1)
        return FetchResult(url=url, status_code=200, html="<html><body><h1>Rendered</h1>" + "<p>text</p>" * 40 + "</body></html>",
                           cookies={"tier2": "set"}, fetcher_tier=2)

    client = OmniClient(retries=0, **client_kw)
    client._fetchers["http"] = _spy_fetcher(1, respond, calls)
    client._fetchers["browser"] = _spy_fetcher(2, respond, calls)
    return client


def test_spy_fetchers_are_registered_under_the_tier_names():
    from omniscrape.fetchers.registry import get_spec

    assert get_spec(1).name == "http" and get_spec(2).name == "browser" and get_spec(3).name == "stealth"


async def test_a_cookie_set_by_the_tier1_response_reaches_the_tier2_request():
    calls = []
    client = _escalating_client(calls, cookies_t1={"session": "abc", "cf": "1"})
    res = await client.fetch("https://shop.test/p")
    assert res.fetcher_tier == 2 and [c["tier"] for c in calls] == [1, 2]
    assert calls[0].get("cookies") is None and calls[1]["cookies"] == {"session": "abc", "cf": "1"}


async def test_caller_cookies_win_over_carried_ones_on_a_name_clash():
    calls = []
    client = _escalating_client(calls, cookies_t1={"session": "from-tier-1", "cf": "1"})
    await client.fetch("https://shop.test/p", cookies={"session": "mine", "extra": "x"})
    assert calls[0]["cookies"] == {"session": "mine", "extra": "x"}
    assert calls[1]["cookies"] == {"session": "mine", "cf": "1", "extra": "x"}


async def test_a_cross_host_redirect_carries_no_cookies_to_the_next_tier():
    calls = []
    client = _escalating_client(calls, cookies_t1={"login": "other-site"}, final_url_t1="https://sso.other.test/landing")
    await client.fetch("https://shop.test/p", cookies={"mine": "1"})
    assert calls[1]["cookies"] == {"mine": "1"}                                  # only what the caller passed
    calls.clear()
    client = _escalating_client(calls, cookies_t1={"login": "other-site"}, final_url_t1="https://sso.other.test/landing")
    await client.fetch("https://shop.test/p")
    assert "cookies" not in calls[1] or not calls[1]["cookies"]


async def test_a_redirect_within_the_same_host_still_carries_cookies():
    calls = []
    client = _escalating_client(calls, cookies_t1={"s": "1"}, final_url_t1="https://SHOP.test/landing?x=1")
    await client.fetch("https://shop.test/p")
    assert calls[1]["cookies"] == {"s": "1"}


async def test_escalation_never_carries_the_user_agent_or_headers_between_tiers():
    calls = []
    client = _escalating_client(calls, cookies_t1={"s": "1"}, headers={"X-Client": "yes"})
    await client.fetch("https://shop.test/p", headers={"User-Agent": "Caller/1"})
    # the caller's own headers go to every tier as asked, but nothing from the tier-1 response (headers, agent) is added
    for call in calls:
        assert call["headers"] == {"X-Client": "yes", "User-Agent": "Caller/1"}
    assert "user_agent" not in calls[1] and "impersonate" not in calls[1]


async def test_an_explicit_tier_carries_nothing():
    calls = []
    client = _escalating_client(calls, cookies_t1={"s": "1"})
    res = await client.fetch("https://shop.test/p", tier=1)
    assert res.fetcher_tier == 1 and len(calls) == 1 and calls[0].get("cookies") is None
    calls.clear()
    await client.fetch("https://shop.test/p", tier=2)
    assert len(calls) == 1 and calls[0].get("cookies") is None


async def test_one_proxy_serves_every_tier_of_an_escalation_with_a_round_robin_pool():
    from omniscrape.fetchers.pool import ProxyPoolManager

    calls = []
    pool = ProxyPoolManager(["http://p1:1", "http://p2:2", "http://p3:3"])
    client = _escalating_client(calls, proxy_pool=pool)
    res = await client.fetch("https://shop.test/p")
    assert res.fetcher_tier == 2 and [c["tier"] for c in calls] == [1, 2]
    assert calls[0]["proxy"] == calls[1]["proxy"] == "http://p1:1"
    await client.fetch("https://shop.test/q")                                  # the next fetch() moves on to the next proxy
    assert calls[2]["proxy"] == calls[3]["proxy"] == "http://p2:2"
    assert pool.stats()["http://p1:1"]["success"] == 2


async def test_explicit_proxy_and_the_client_proxy_are_used_on_every_tier():
    from omniscrape.fetchers.pool import ProxyPoolManager

    calls = []
    client = _escalating_client(calls, proxy="http://own:1", proxy_pool=ProxyPoolManager(["http://p1:1"]))
    await client.fetch("https://shop.test/p")
    assert {c["proxy"] for c in calls} == {"http://own:1"}
    calls.clear()
    await client.fetch("https://shop.test/p", proxy="http://explicit:9")
    assert {c["proxy"] for c in calls} == {"http://explicit:9"}


async def test_a_network_error_on_the_pinned_proxy_still_rotates_on_retry_and_records_the_failure():
    from omniscrape.client import OmniClient
    from omniscrape.exceptions import NetworkError
    from omniscrape.fetchers.pool import ProxyPoolManager
    from omniscrape.models import FetchResult

    calls = []

    def respond(tier, url, kw):
        if kw["proxy"] == "http://p1:1":
            raise NetworkError("proxy refused")
        return FetchResult(url=url, status_code=200, html="<html><body>" + "<p>ok</p>" * 50 + "</body></html>", fetcher_tier=1)

    pool = ProxyPoolManager(["http://p1:1", "http://p2:2", "http://p3:3"])
    client = OmniClient(retries=1, retry_delay=0.0, proxy_pool=pool)
    client._fetchers["http"] = _spy_fetcher(1, respond, calls)
    res = await client.fetch("https://shop.test/p")
    assert res.status_code == 200 and [c["proxy"] for c in calls] == ["http://p1:1", "http://p2:2"]
    assert pool.stats()["http://p1:1"]["fail"] == 1 and pool.stats()["http://p2:2"]["success"] == 1


async def test_a_single_tier_fetch_consumes_exactly_one_round_robin_slot():
    """The proxy is chosen once per fetch(): a single tier-1 call must consume exactly one round-robin slot."""
    from omniscrape.client import OmniClient
    from omniscrape.fetchers.pool import ProxyPoolManager
    from omniscrape.models import FetchResult

    calls = []
    client = OmniClient(retries=0, proxy_pool=ProxyPoolManager(["http://p1:1", "http://p2:2"]))
    client._fetchers["http"] = _spy_fetcher(1, lambda t, u, kw: FetchResult(url=u, status_code=200, html="<p>x</p>" * 50), calls)
    for _ in range(3):
        await client.fetch("https://shop.test/p")
    assert [c["proxy"] for c in calls] == ["http://p1:1", "http://p2:2", "http://p1:1"]


async def test_navigation_headers_follow_the_impersonated_profile():
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from omniscrape.fetchers.http import FastFetcher

    class Echo(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = json.dumps(list(self.headers.items())).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Echo)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}/"

    async def sent(profile, nav=True):
        fetcher = FastFetcher(impersonate=profile, navigation_headers=nav)
        try:
            return {k.lower(): v for k, v in json.loads((await fetcher.fetch(base)).html)}
        finally:
            await fetcher.close()

    try:
        safari = await sent("safari")
        assert "sec-fetch-user" not in safari and "upgrade-insecure-requests" not in safari
        assert safari["referer"] == "https://www.google.com/" and safari["sec-fetch-site"] == "cross-site"
        assert safari["sec-fetch-dest"] == "document" and safari["sec-fetch-mode"] == "navigate"
        chrome = await sent("chrome")
        assert chrome["sec-fetch-user"] == "?1" and chrome["upgrade-insecure-requests"] == "1"
        assert chrome["sec-fetch-site"] == "cross-site" and chrome["referer"] == "https://www.google.com/"
        assert chrome["sec-fetch-dest"] == "document" and chrome["sec-fetch-mode"] == "navigate" and "sec-ch-ua" in chrome
        firefox = await sent("firefox")
        assert firefox["sec-fetch-user"] == "?1" and firefox["upgrade-insecure-requests"] == "1" and firefox["sec-fetch-site"] == "cross-site"
        assert "sec-fetch-user" not in await sent("safari", nav=False)
    finally:
        srv.shutdown()


def test_navigation_headers_for_keeps_the_profiles_own_header_spelling():
    from omniscrape.fetchers.http import NAVIGATION_HEADERS, navigation_headers_for

    assert NAVIGATION_HEADERS["Sec-Fetch-User"] == "?1"                                       # still importable, unchanged
    chrome = navigation_headers_for("chrome131")
    assert chrome == {"Accept-Language": "en-US,en;q=0.9", "Referer": "https://www.google.com/",
                      **{k: v for k, v in NAVIGATION_HEADERS.items() if k not in ("Accept-Language", "Referer")}}
    assert set(navigation_headers_for("safari18_0")) == {"Accept-Language", "Referer", "sec-fetch-dest", "sec-fetch-mode", "sec-fetch-site"}
    assert set(navigation_headers_for("safari184_ios")) == set(navigation_headers_for("safari260"))               # lowercase from Safari 18
    assert set(navigation_headers_for("safari17_0")) == {"Accept-Language", "Referer", "Sec-Fetch-Dest", "Sec-Fetch-Mode", "Sec-Fetch-Site"}
    assert set(navigation_headers_for("safari172_ios")) == set(navigation_headers_for("safari170"))               # Safari 17: capitalised
    assert navigation_headers_for("safari15_5") == navigation_headers_for("safari153") == {
        "Accept-Language": "en-US,en;q=0.9", "Referer": "https://www.google.com/"}                               # Safari 15: no Sec-Fetch-*
    assert set(navigation_headers_for("safari_ios")) == set(navigation_headers_for("safari"))
    assert navigation_headers_for("edge") == chrome == navigation_headers_for("chrome_android") == navigation_headers_for("firefox")
    assert set(navigation_headers_for("tor145")) == {"Accept-Language", "Referer"}              # unknown profile: Referer only


# -- structured cookies: scope, deletion, and what reaches the browser tier
def test_set_cookie_lines_give_each_cookie_its_real_scope_and_drop_the_deleted_ones():
    from omniscrape.fetchers.cookies import parse_set_cookies

    lines = ["sess=abc; Path=/; HttpOnly", "gone=; Max-Age=0; Path=/", "old=x; Expires=Wed, 21 Oct 2015 07:28:00 GMT; Path=/",
             "neg=1; Max-Age=-5", "tok=t; Secure; SameSite=Lax", "keep=1; Max-Age=3600; Path=/shop",
             "dom=1; Domain=.shop.test; Path=/", "other=1; Domain=evil.test"]
    jar, deleted = parse_set_cookies(lines, "https://www.shop.test/a/b/page", now=1_800_000_000.0)
    by_name = {c["name"]: c for c in jar}
    assert set(by_name) == {"sess", "tok", "keep", "dom"} and deleted == {"gone", "old", "neg"}      # evil.test does not cover the host
    assert by_name["sess"] == {"name": "sess", "value": "abc", "domain": "www.shop.test", "path": "/", "expires": -1.0,
                               "httpOnly": True, "secure": False}
    assert by_name["tok"]["path"] == "/a/b" and by_name["tok"]["secure"] is True and by_name["tok"]["sameSite"] == "Lax"   # RFC default-path
    assert by_name["keep"]["path"] == "/shop" and by_name["keep"]["expires"] == 1_800_003_600.0
    assert by_name["dom"]["domain"] == ".shop.test"


def test_a_later_set_cookie_line_replaces_or_deletes_an_earlier_one_of_the_same_name_and_scope():
    from omniscrape.fetchers.cookies import parse_set_cookies

    jar, deleted = parse_set_cookies(["a=1; Path=/", "a=2; Path=/", "b=1; Path=/", "b=; Max-Age=0; Path=/", "c=; Max-Age=0; Path=/", "c=9; Path=/"],
                                     "https://s.test/")
    assert [(c["name"], c["value"]) for c in jar] == [("a", "2"), ("c", "9")] and deleted == {"b"}


async def test_tier1_reports_the_cookies_of_the_final_response_without_the_deleted_ones_and_with_their_scope():
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from omniscrape.fetchers.http import FastFetcher

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):  # noqa: N802
            self.send_response(200)
            for line in ("sess=abc; Path=/; HttpOnly", "gone=; Max-Age=0; Path=/", "old=x; Expires=Wed, 21 Oct 2015 07:28:00 GMT; Path=/"):
                self.send_header("Set-Cookie", line)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    fetcher = FastFetcher(stateless=True)
    try:
        res = await fetcher.fetch(f"http://127.0.0.1:{srv.server_address[1]}/a/b/page")
    finally:
        await fetcher.close()
        srv.shutdown()
    assert res.cookies == {"sess": "abc"}                                  # a deleted cookie is not reported (nor carried)
    assert [(c["name"], c["path"], c["httpOnly"]) for c in res._cookie_jar] == [("sess", "/", True)]
    assert "_cookie_jar" not in res.model_dump()                           # private: the public model is unchanged


async def test_the_structured_jar_of_the_previous_tier_reaches_the_next_one_and_caller_cookies_are_not_duplicated():
    from omniscrape.models import FetchResult

    jar = [{"name": "sess", "value": "abc", "domain": "shop.test", "path": "/", "expires": -1.0, "httpOnly": True, "secure": True},
           {"name": "pref", "value": "x", "domain": "shop.test", "path": "/", "expires": -1.0, "httpOnly": False, "secure": False}]
    calls = []

    def respond(tier, url, kw):
        if tier == 1:
            res = FetchResult(url=url, status_code=200, html=_SHELL, cookies={"sess": "abc", "pref": "x"}, fetcher_tier=1)
            res._cookie_jar = jar
            return res
        return FetchResult(url=url, status_code=200, html="<html><body><h1>Rendered</h1>" + "<p>text</p>" * 40 + "</body></html>", fetcher_tier=2)

    from omniscrape.client import OmniClient

    client = OmniClient(retries=0)
    client._fetchers["http"] = _spy_fetcher(1, respond, calls)
    client._fetchers["browser"] = _spy_fetcher(2, respond, calls)
    await client.fetch("https://shop.test/p", cookies={"pref": "mine"})
    assert calls[1]["cookies"] == {"sess": "abc", "pref": "mine"}
    assert [c["name"] for c in calls[1]["session_cookies"]] == ["sess"]            # the caller's own "pref" is not also carried
    assert calls[1]["session_cookies"][0]["httpOnly"] is True and calls[1]["session_cookies"][0]["path"] == "/"


async def test_without_a_jar_the_carried_cookies_follow_the_final_url_scheme_and_host():
    calls = []
    client = _escalating_client(calls, cookies_t1={"s": "1"}, final_url_t1="https://shop.test/landing/deep")
    await client.fetch("http://shop.test/p")                  # an http -> https redirect: the cookie is scoped to https://shop.test/
    assert calls[1]["session_cookies"] == [{"name": "s", "value": "1", "url": "https://shop.test/"}]


def test_browser_cookies_use_the_jar_and_a_root_url_for_plain_cookies():
    from omniscrape.fetchers.cookies import browser_cookies

    jar = [{"name": "sess", "value": "abc", "domain": "shop.test", "path": "/", "httpOnly": True}]
    out = browser_cookies({"sess": "abc", "mine": "1"}, jar, "https://shop.test/a/b/page?x=1")
    assert out == [jar[0], {"name": "mine", "value": "1", "url": "https://shop.test/"}]       # path "/" (not "/a/b/"), jar not repeated
    assert browser_cookies(None, None, "https://shop.test/") == []


# -- scrape(): the auto-render re-fetch is part of the same visit
async def test_the_scrape_auto_render_refetch_carries_the_cookies_and_the_proxy_of_the_first_fetch():
    from omniscrape.client import OmniClient
    from omniscrape.fetchers.pool import ProxyPoolManager
    from omniscrape.models import FetchResult

    calls = []
    rendered = "<html><body><h1>Rendered</h1>" + "<p>Rendered product paragraph with enough words to count.</p>" * 20 + "</body></html>"

    def respond(tier, url, kw):
        if tier == 1:
            return FetchResult(url=url, status_code=200, html=_SHELL, cookies={"s": "1"}, fetcher_tier=1)
        return FetchResult(url=url, status_code=200, html=rendered, fetcher_tier=2)

    pool = ProxyPoolManager(["http://p1:1", "http://p2:2", "http://p3:3"])
    client = OmniClient(retries=0, proxy_pool=pool)
    client._fetchers["http"] = _spy_fetcher(1, respond, calls)
    client._fetchers["browser"] = _spy_fetcher(2, respond, calls)
    # make tier 1 look like a page the escalation detector accepts, so only scrape()'s own re-render decides
    from omniscrape.classifier.strategies import EscalationStrategy

    client_next = EscalationStrategy.next_tier
    EscalationStrategy.next_tier = staticmethod(lambda result, allow_stealth=False: None)
    try:
        res = await client.scrape("https://shop.test/p")
    finally:
        EscalationStrategy.next_tier = client_next
    assert [c["tier"] for c in calls] == [1, 2] and res.fetcher_tier == 2
    assert calls[1]["cookies"] == {"s": "1"} and calls[1]["proxy"] == calls[0]["proxy"] == "http://p1:1"
    await client.fetch("https://shop.test/q", tier=1)                       # the pool moves on for the next visit
    assert calls[-1]["proxy"] == "http://p2:2"


async def test_the_scrape_refetch_uses_an_explicit_proxy_over_the_one_the_first_fetch_used():
    from omniscrape.client import OmniClient
    from omniscrape.models import FetchResult

    calls = []
    rendered = "<html><body><h1>Rendered</h1>" + "<p>Rendered product paragraph with enough words to count.</p>" * 20 + "</body></html>"

    def respond(tier, url, kw):
        return (FetchResult(url=url, status_code=200, html=_SHELL, fetcher_tier=1) if tier == 1
                else FetchResult(url=url, status_code=200, html=rendered, fetcher_tier=2))

    client = OmniClient(retries=0, proxy="http://client:1")
    client._fetchers["http"] = _spy_fetcher(1, respond, calls)
    client._fetchers["browser"] = _spy_fetcher(2, respond, calls)
    from omniscrape.classifier.strategies import EscalationStrategy

    saved = EscalationStrategy.next_tier
    EscalationStrategy.next_tier = staticmethod(lambda result, allow_stealth=False: None)
    try:
        await client.scrape("https://shop.test/p", proxy="http://explicit:9")
    finally:
        EscalationStrategy.next_tier = saved
    assert [c["proxy"] for c in calls] == ["http://explicit:9", "http://explicit:9"]


async def test_on_challenge_fires_once_for_a_scrape_whose_refetch_is_blocked():
    from omniscrape.client import OmniClient
    from omniscrape.models import FetchResult

    events, calls = [], []
    blocked = "<html><head><title>Access denied</title></head><body><h1>Access denied</h1><p>Request blocked.</p></body></html>"

    def respond(tier, url, kw):
        if tier == 1:
            return FetchResult(url=url, status_code=200, html=_SHELL, fetcher_tier=1)
        return FetchResult(url=url, status_code=403, html=blocked, fetcher_tier=2)

    client = OmniClient(retries=0, on_challenge=events.append)
    client._fetchers["http"] = _spy_fetcher(1, respond, calls)
    client._fetchers["browser"] = _spy_fetcher(2, respond, calls)
    from omniscrape.classifier.strategies import EscalationStrategy

    saved = EscalationStrategy.next_tier
    EscalationStrategy.next_tier = staticmethod(lambda result, allow_stealth=False: None)
    try:
        await client.scrape("https://shop.test/p")
    finally:
        EscalationStrategy.next_tier = saved
    assert [c["tier"] for c in calls] == [1, 2] and len(events) == 1 and events[0].tier == 2


# -- Phase D: sessions, tracker blocking, persistent stealth profile
async def test_block_resources_still_aborts_images_media_and_fonts_and_lets_the_rest_through_to_other_routes():
    """The shared route filter (resources + trackers) keeps the old behaviour and now falls through (``fallback``) rather than
    sending straight to the network, so a route registered earlier on the same context still sees the request."""
    from omniscrape.fetchers.browser import install_request_filter

    installed = []

    class Context:
        async def route(self, pattern, handler):
            installed.append((pattern, handler))

    class Frame:
        parent_frame = None

    class Request:
        def __init__(self, resource_type):
            self.resource_type, self.url, self.frame = resource_type, "https://shop.test/x", Frame()

        def is_navigation_request(self):
            return False

    class Route:
        def __init__(self, request):
            self.request, self.outcome = request, None

        async def abort(self):
            self.outcome = "abort"

        async def fallback(self):
            self.outcome = "fallback"

    await install_request_filter(Context(), block_resources=True, block_trackers=False)
    assert installed[0][0] == "**/*"
    outcomes = {}
    for kind in ("image", "media", "font", "script", "document", "xhr"):
        route = Route(Request(kind))
        await installed[0][1](route)
        outcomes[kind] = route.outcome
    assert outcomes == {"image": "abort", "media": "abort", "font": "abort", "script": "fallback", "document": "fallback", "xhr": "fallback"}


async def test_a_persistent_tier2_launch_without_a_state_adds_no_cookies(monkeypatch, tmp_path):
    from omniscrape.fetchers.browser import DynamicFetcher

    spy = _spy_playwright(monkeypatch)
    calls = []

    async def add_cookies(cookies):
        calls.append(cookies)

    original = spy.chromium.launch_persistent_context

    async def launch(path, **kw):
        context = await original(path, **kw)
        context.add_cookies = add_cookies
        return context

    spy.chromium.launch_persistent_context = launch
    await DynamicFetcher(user_data_dir=str(tmp_path / "p"))._init_browser()
    assert calls == []


async def test_the_http_tier_cookie_arguments_are_untouched_when_the_client_has_no_state():
    """Nothing is computed per fetch without ``OmniClient(state=...)``: the cookies argument reaches the fetcher exactly as given."""
    from omniscrape.client import OmniClient

    calls = []
    client = OmniClient(retries=0)
    client._fetchers["http"] = _spy_fetcher(1, lambda tier, url, kw: __import__("omniscrape.models", fromlist=["FetchResult"]).FetchResult(
        url=url, status_code=200, html="<html><body>ok</body></html>", fetcher_tier=1), calls)
    await client.fetch("https://shop.test/", tier=1)
    await client.fetch("https://shop.test/", tier=1, cookies={"a": "1"})
    assert "cookies" not in calls[0] and calls[1]["cookies"] == {"a": "1"}


# ------------------------------------------------------------------ Phase D review fixes
def _state_cookie(name="acct", value="V", domain="shop.test", path="/", secure=False, expires=-1):
    return {"name": name, "value": value, "domain": domain, "path": path, "expires": expires, "httpOnly": True,
            "secure": secure, "sameSite": "Lax"}


def _curl_lines(jar, url):
    import urllib.request

    return [m.to_curl_format() for m in jar.get_cookies_for_curl(urllib.request.Request(url))]


def test_tier1_state_cookies_keep_host_only_path_and_secure_in_the_curl_jar():
    """A plain name->value dict made libcurl treat every cookie as host-only, path "/", not Secure, and re-send it on every
    same-host redirect hop (a Secure cookie in cleartext, a /account cookie to /other). The jar keeps the real scope."""
    from omniscrape.fetchers.http import request_cookie_jar

    jar = request_cookie_jar("https://shop.test/account/x", None, [
        _state_cookie("acct", "S", path="/account", secure=True),        # host-only, path-scoped, Secure
        _state_cookie("dom", "D", domain=".shop.test"),                   # a domain cookie
    ])
    lines = _curl_lines(jar, "https://shop.test/account/x")
    assert "shop.test\tFALSE\t/account\tTRUE\t0\tacct\tS" in lines
    assert ".shop.test\tTRUE\t/\tFALSE\t0\tdom\tD" in lines
    # (libcurl applies those scopes per redirect hop: see the redirect tests in tests/integration/test_sessions.py)


def test_tier1_caller_cookies_are_host_only_for_the_request_host_and_win_a_name_clash():
    from omniscrape.fetchers.http import request_cookie_jar

    jar = request_cookie_jar("https://shop.test/a", {"sid": "CALLER", "mine": "M"}, [
        _state_cookie("sid", "STATE"), _state_cookie("pin", "560001")])
    lines = _curl_lines(jar, "https://shop.test/a")
    assert "shop.test\tFALSE\t/\tFALSE\t0\tsid\tCALLER" in lines and "shop.test\tFALSE\t/\tFALSE\t0\tmine\tM" in lines
    assert "shop.test\tFALSE\t/\tFALSE\t0\tpin\t560001" in lines
    assert not any("\tsid\tSTATE" in line for line in lines) and len([line for line in lines if "\tsid\t" in line]) == 1


def test_tier1_cookies_reach_a_dotless_host_such_as_localhost():
    """curl_cffi maps a dict cookie's host to ``localhost.local``: a cookie for ``localhost`` was never sent."""
    from omniscrape.fetchers.http import request_cookie_jar

    jar = request_cookie_jar("http://localhost:8000/x", {"mine": "M"}, [_state_cookie("lh", "L", domain="localhost")])
    lines = _curl_lines(jar, "http://localhost:8000/x")
    assert "localhost\tFALSE\t/\tFALSE\t0\tlh\tL" in lines and "localhost\tFALSE\t/\tFALSE\t0\tmine\tM" in lines


def test_the_request_jar_is_empty_without_cookies_and_ignores_malformed_entries():
    from omniscrape.fetchers.http import request_cookie_jar

    assert _curl_lines(request_cookie_jar("https://shop.test/", None, None), "https://shop.test/") == []
    jar = request_cookie_jar("https://shop.test/", None, [{"name": 5, "value": "x", "domain": "shop.test"},
                                                          {"name": "n", "value": 3, "domain": "shop.test"}, _state_cookie()])
    assert [line.split("\t")[5] for line in _curl_lines(jar, "https://shop.test/")] == ["acct"]


def test_matching_state_cookies_returns_whole_cookies_and_cookies_for_url_agrees_with_it():
    from omniscrape.fetchers.state import cookies_for_url, matching_state_cookies

    jar = [_state_cookie("a", "1", path="/"), _state_cookie("a", "2", path="/shop"), _state_cookie("tls", "3", secure=True),
           _state_cookie("elsewhere", "4", domain="other.test")]
    picked = matching_state_cookies(jar, "http://shop.test/shop/x")
    assert [(c["name"], c["value"], c["path"]) for c in picked] == [("a", "1", "/"), ("a", "2", "/shop")]
    assert picked[1]["secure"] is False and picked[1]["domain"] == "shop.test"          # the cookie dict, flags intact
    assert cookies_for_url(jar, "http://shop.test/shop/x") == {"a": "2"}
    assert [c["name"] for c in matching_state_cookies(jar, "https://shop.test/")] == ["a", "tls"]


def test_a_bare_suffix_domain_cookie_is_never_matched():
    from omniscrape.fetchers.state import cookies_for_url

    assert cookies_for_url([_state_cookie(domain=".com")], "https://a.example.com/") == {}


def test_write_state_file_is_atomic_and_leaves_no_temporary_file(tmp_path):
    import json
    import os

    from omniscrape.fetchers.state import write_state_file

    target = write_state_file(tmp_path / "state.json", {"cookies": [], "origins": []})
    assert json.loads(target.read_text(encoding="utf-8")) == {"cookies": [], "origins": []}
    assert sorted(p.name for p in tmp_path.iterdir()) == ["state.json"]
    if os.name != "nt":
        assert (target.stat().st_mode & 0o777) == 0o600


def test_a_failed_write_keeps_the_old_state_and_removes_its_temporary_file(tmp_path, monkeypatch):
    import json
    import os

    from omniscrape.exceptions import ConfigError  # noqa: F401
    from omniscrape.fetchers import state as state_module

    target = tmp_path / "state.json"
    old = {"cookies": [_state_cookie("keep", "OLD")], "origins": []}
    state_module.write_state_file(target, old)

    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        state_module.write_state_file(target, {"cookies": [], "origins": []})
    assert json.loads(target.read_text(encoding="utf-8")) == old
    assert sorted(p.name for p in tmp_path.iterdir()) == ["state.json"]


def test_write_state_file_refuses_to_overwrite_a_file_that_is_not_a_state(tmp_path):
    from omniscrape.exceptions import ConfigError
    from omniscrape.fetchers.state import write_state_file

    precious = tmp_path / "pyproject.toml"
    precious.write_text("[project]\nname = 'x'\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="not a session state"):
        write_state_file(precious, {"cookies": [], "origins": []})
    assert precious.read_text(encoding="utf-8").startswith("[project]")
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    with pytest.raises(ConfigError, match="not a session state"):
        write_state_file(broken, {"cookies": [], "origins": []})
    (tmp_path / "empty.json").write_text("", encoding="utf-8")
    write_state_file(tmp_path / "empty.json", {"cookies": [], "origins": []})              # an empty file is fine


def test_replacing_an_earlier_state_is_allowed_and_said_on_stderr(tmp_path, caplog):
    from omniscrape.fetchers.state import load_storage_state, write_state_file

    target = tmp_path / "state.json"
    write_state_file(target, {"cookies": [_state_cookie("a", "OLD")], "origins": []})
    caplog.clear()
    write_state_file(target, {"cookies": [_state_cookie("b", "NEW")], "origins": []})
    assert [c["name"] for c in load_storage_state(target)["cookies"]] == ["b"]
    assert "replacing the earlier session state" in caplog.text and "OLD" not in caplog.text and "NEW" not in caplog.text


def test_state_target_checks_refuse_a_directory_a_symlink_and_an_unwritable_folder(tmp_path, monkeypatch):
    import os

    from omniscrape.exceptions import ConfigError
    from omniscrape.fetchers import state as state_module

    with pytest.raises(ConfigError, match="is a directory"):
        state_module.check_state_target(tmp_path)
    real = tmp_path / "real.json"
    real.write_text("{}", encoding="utf-8")
    link = tmp_path / "link.json"
    try:
        os.symlink(real, link)
    except (OSError, NotImplementedError, AttributeError):
        monkeypatch.setattr(type(link), "is_symlink", lambda self: self.name == "link.json")
    with pytest.raises(ConfigError, match="symbolic link"):
        state_module.check_state_target(link)
    assert real.read_text(encoding="utf-8") == "{}"

    def denied(*a, **kw):
        raise PermissionError("no")

    monkeypatch.setattr(state_module.tempfile, "mkstemp", denied)
    with pytest.raises(ConfigError, match="cannot write to"):
        state_module.check_state_target(tmp_path / "x.json")


def test_check_state_target_reports_whether_it_replaces_a_state(tmp_path):
    from omniscrape.fetchers.state import check_state_target, write_state_file

    target, replaces = check_state_target(tmp_path / "new" / "state.json")
    assert replaces is False and target.parent.is_dir() and not target.exists()
    write_state_file(target, {"cookies": [], "origins": []})
    assert check_state_target(target)[1] is True


def test_is_blocked_trusts_a_built_in_fetchers_diagnosis_and_rechecks_a_hand_built_result(monkeypatch):
    from omniscrape.classifier import strategies
    from omniscrape.classifier.detector import FetchedVerdict, seal_fetched
    from omniscrape.models import DefenseSystem, FetchResult

    calls = []
    real = strategies.detect_defense
    monkeypatch.setattr(strategies, "detect_defense", lambda *a: calls.append(1) or real(*a))
    html = "<html><head><title>Just a moment...</title></head><body><div id='cf-challenge-running'>challenge-platform</div></body></html>"
    # a built-in fetcher already ran diagnose_block on this exact response: a clean verdict is not computed again
    diagnosed = FetchResult(url="https://a.test/", status_code=200, html="<html><body>" + "text " * 200 + "</body></html>")
    seal_fetched(diagnosed, FetchedVerdict(DefenseSystem.NONE, None, None, None))      # what the built-in fetchers do for a clean page
    assert strategies.is_blocked(diagnosed) is False and calls == []
    # a result made by hand (a custom fetcher, a test) gets the full check
    by_hand = FetchResult(url="https://a.test/", status_code=200, html=html)
    assert strategies.is_blocked(by_hand) is True and calls == [1]
    # the status rules and a recorded detection do not depend on the flag
    blocked = FetchResult(url="https://a.test/", status_code=403, html="")
    blocked._diagnosed = True
    assert strategies.is_blocked(blocked) is True


def test_is_blocked_reassesses_a_diagnosed_result_that_was_changed_after_the_diagnosis():
    """The ``_diagnosed`` flag alone is not trusted: like ``is_clean_success``, ``is_blocked`` also needs the fetcher's clean token,
    so a copy mutated after the diagnosis (new headers, status or body) is assessed again."""
    from omniscrape.classifier import strategies
    from omniscrape.classifier.detector import FetchedVerdict, seal_fetched
    from omniscrape.models import DefenseSystem, FetchResult

    clean = FetchResult(url="https://a.test/", status_code=200, html="<html><body>" + "text " * 200 + "</body></html>",
                        headers={"content-type": "text/html"})
    seal_fetched(clean, FetchedVerdict(DefenseSystem.NONE, None, None, None))
    assert strategies.is_clean_success(clean) and strategies.is_blocked(clean) is False
    # the same diagnosed page with a challenge header added afterwards is a block, not a trusted clean page
    challenged = clean.model_copy(update={"headers": {**clean.headers, "cf-mitigated": "challenge"}})
    assert challenged._diagnosed is True
    assert strategies.is_clean_success(challenged) is False
    assert strategies.is_blocked(challenged) is True
    # a new body, too
    swapped = clean.model_copy(update={"html": "<html><head><title>Just a moment...</title></head><body><div id='cf-challenge-running'>"
                                                 "challenge-platform</div></body></html>"})
    assert strategies.is_blocked(swapped) is True
    # a flag set by hand, with no token from a fetcher, is not trusted either
    by_hand = FetchResult(url="https://a.test/", status_code=200, html="<html><body>Access denied</body></html>",
                          headers={"cf-mitigated": "challenge"})
    by_hand._diagnosed = True
    assert strategies.is_blocked(by_hand) is True


def test_the_built_in_fetchers_mark_their_results_as_diagnosed():
    import inspect

    from omniscrape.classifier import detector
    from omniscrape.fetchers import browser, http, httpx_fetcher, stealth

    for module in (http, httpx_fetcher, browser, stealth):
        assert "seal_fetched(result, verdict)" in inspect.getsource(module), module.__name__
    assert "result._diagnosed = True" in inspect.getsource(detector.seal_fetched)


def test_diagnosed_is_private_and_not_serialised():
    from omniscrape.models import FetchResult

    result = FetchResult(url="https://a.test/", status_code=200, html="x")
    result._diagnosed = True
    assert "_diagnosed" not in result.model_dump() and "_diagnosed" not in result.model_dump_json()
    assert result.model_copy()._diagnosed is True


def test_the_vt_prefix_probe_never_changes_a_verdict(monkeypatch):
    """``vt_below`` reads only the first KB of a small page when that already holds enough text; for pages whose text is near
    the thresholds the verdict must be the one a full read gives (probe disabled by making it longer than any page)."""
    from omniscrape.classifier import detector
    from omniscrape.classifier.detector import diagnose_block

    css = "<style>" + "x{color:red}" * 60 + "</style>"                  # 720 characters that are not visible text
    pages = []
    for lead in ("", css, css * 2):                                      # where the visible text starts: before / after the probe
        for words in (0, 3, 20, 29, 30, 60, 300):
            for phrase in ("", "access denied. ", "please verify you are a human. ", "welcome back. "):
                body = f"<p>{phrase}{'word ' * words}</p>" if (phrase or words) else ""
                pages.append(f"<html><head><title>Page</title>{lead}</head><body>{body}</body></html>")
    for status in (200, 403, 429, 503):
        for page in pages:
            probed = diagnose_block(status, {"content-type": "text/html"}, page)
            monkeypatch.setattr(detector, "_PREFIX_PROBE", 10**9)
            full = diagnose_block(status, {"content-type": "text/html"}, page)
            monkeypatch.setattr(detector, "_PREFIX_PROBE", 1200)
            assert (probed.system, probed.kind) == (full.system, full.kind), (status, page[:200])
    # the rule still fires on a tiny page whose only text is the denial, with the probe on
    tiny = "<html><head><title>Page</title></head><body><p>access denied. you do not have permission</p></body></html>"
    assert diagnose_block(200, {"content-type": "text/html"}, tiny).system.value != "none"


async def test_two_fetchers_cannot_share_one_profile_folder_in_a_process(tmp_path):
    from omniscrape.exceptions import ConfigError
    from omniscrape.fetchers.base import claim_profile, release_profile

    first, second = object(), object()
    key = claim_profile(tmp_path / "p", first)
    assert claim_profile(str(tmp_path / "p"), first) == key                        # the same owner may re-claim
    with pytest.raises(ConfigError, match=r"user_data_dir .* already open in another fetcher"):
        claim_profile(tmp_path / "p" / ".." / "p", second)                         # a different spelling of the same folder
    assert claim_profile(tmp_path / "other", second)
    release_profile(key, second)                                                    # not the holder: a no-op
    with pytest.raises(ConfigError):
        claim_profile(tmp_path / "p", second)
    release_profile(key, first)
    claim_profile(tmp_path / "p", second)                                           # released: free again
    release_profile(None, first)


def test_a_launch_that_fails_like_a_held_profile_names_user_data_dir():
    from omniscrape.exceptions import ConfigError
    from omniscrape.fetchers.base import profile_launch_error

    class TargetClosedError(Exception):
        pass

    for exc in (TargetClosedError("Target page, context or browser has been closed"),
                RuntimeError("BrowserType.launch_persistent_context: Target page, context or browser has been closed"),
                RuntimeError("Failed to create a ProcessSingleton for your profile directory")):
        error = profile_launch_error("C:/profiles/main", exc)
        assert isinstance(error, ConfigError) and "user_data_dir" in str(error) and "in use by another browser" in str(error)
    assert profile_launch_error("C:/profiles/main", RuntimeError("Executable doesn't exist at /x")) is None
    assert profile_launch_error("C:/profiles/main", TimeoutError("timed out")) is None


# -- final review: scrape() must not re-fetch a blocked page with the browser tier
_CF_200_INTERSTITIAL = (
    '<!DOCTYPE html><html lang="en-US"><head><title>Just a moment...</title><meta http-equiv="refresh" content="360"></head>'
    '<body><noscript>Enable JavaScript and cookies to continue</noscript>'
    '<script>(function(){window._cf_chl_opt={cvId:"3",cZone:"shop.test"};var a=document.createElement("script");'
    'a.src="/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1?ray=8f3c2a1b";document.head.appendChild(a);})();</script></body></html>')


async def test_scrape_does_not_refetch_a_blocked_200_page_with_the_browser_tier():
    from omniscrape.classifier.detector import diagnose_block
    from omniscrape.client import OmniClient
    from omniscrape.models import FetchResult

    calls = []
    headers = {"content-type": "text/html", "server": "cloudflare", "cf-ray": "8f3c2a1b-FRA"}

    def respond(tier, url, kw):
        info = diagnose_block(200, headers, _CF_200_INTERSTITIAL)
        assert info.blocked
        return FetchResult(url=url, status_code=200, headers=headers, html=_CF_200_INTERSTITIAL, fetcher_tier=1,
                           defense_detected=info.system, block_reason=info.reason)

    client = OmniClient(retries=0)
    client._fetchers["http"] = _spy_fetcher(1, respond, calls)
    client._fetchers["browser"] = _spy_fetcher(2, respond, calls)
    res = await client.scrape("https://shop.test/p")
    assert [c["tier"] for c in calls] == [1]              # no second request, and none from the browser tier
    assert res.metadata["block_reason"]


async def test_scrape_still_refetches_a_plain_client_rendered_shell_with_the_browser_tier():
    from omniscrape.client import OmniClient
    from omniscrape.models import FetchResult

    calls = []
    rendered = "<html><body><h1>Rendered</h1>" + "<p>Rendered product paragraph with enough words to count.</p>" * 20 + "</body></html>"

    def respond(tier, url, kw):
        html = _SHELL if tier == 1 else rendered
        return FetchResult(url=url, status_code=200, html=html, fetcher_tier=tier)

    client = OmniClient(retries=0)
    client._fetchers["http"] = _spy_fetcher(1, respond, calls)
    client._fetchers["browser"] = _spy_fetcher(2, respond, calls)
    res = await client.scrape("https://shop.test/p")
    assert [c["tier"] for c in calls] == [1, 2] and res.fetcher_tier == 2


# -- final review: a persistent profile keeps its own cookies and never silently drops a proxy
def _persistent_fetch_harness(monkeypatch, held):
    """A fake Playwright whose persistent context already holds ``held`` cookies; ``run_playwright_fetch`` is stubbed."""
    from tests.unit import test_sessions as ts

    spy = ts.fake_playwright(monkeypatch)

    class Page:
        def is_closed(self):
            return False

        async def close(self):
            return None

        async def set_extra_http_headers(self, headers):
            return None

    async def new_page(self):
        return Page()

    monkeypatch.setattr(ts.FakeContext, "new_page", new_page, raising=False)       # fresh contexts need a page too

    class Context(ts.FakeContext):
        async def cookies(self):
            return list(held)

    async def launch_persistent_context(path, **kw):
        spy.persistent.append((path, kw))
        return Context(spy, persistent=True)

    spy.chromium.launch_persistent_context = launch_persistent_context

    async def fake_run(context, page, url, **kw):
        return {"status_code": 200, "headers": {"content-type": "text/html"}, "html": "<p>ok</p>", "url": url, "cookies": {},
                "cookie_jar": [], "screenshot": None, "pdf": None, "network": [], "actions_log": [], "action_results": []}

    import omniscrape.fetchers.browser as browser_mod
    import omniscrape.fetchers.stealth as stealth_mod

    monkeypatch.setattr(browser_mod, "run_playwright_fetch", fake_run)
    monkeypatch.setattr(stealth_mod, "run_playwright_fetch", fake_run)
    return spy


def _carried(name, value):
    return {"name": name, "value": value, "domain": "shop.test", "path": "/", "httpOnly": True, "secure": False, "sameSite": "Lax"}


@pytest.mark.parametrize("which", ["browser", "stealth"])
async def test_carried_cookies_only_seed_a_persistent_profile_and_never_overwrite_it(monkeypatch, tmp_path, which):
    from omniscrape.fetchers import stealth
    from omniscrape.fetchers.browser import DynamicFetcher

    monkeypatch.setattr(stealth, "_have", lambda name: False)
    held = [{"name": "datadome", "value": "GOOD", "domain": "shop.test", "path": "/", "expires": -1, "httpOnly": True,
             "secure": False, "sameSite": "Lax"}]
    spy = _persistent_fetch_harness(monkeypatch, held)
    fetcher = (DynamicFetcher(user_data_dir=str(tmp_path / "p")) if which == "browser"
               else stealth.StealthFetcher(engine="chromium", user_data_dir=tmp_path / "p"))
    carried = [_carried("datadome", "dd1"), _carried("sid", "s1")]
    try:
        await fetcher.fetch("https://shop.test/p", cookies={"datadome": "dd1", "sid": "s1", "mine": "m"}, session_cookies=carried)
    finally:
        await fetcher.close()
    added = {c["name"]: c["value"] for batch in spy.added for c in batch}
    assert "datadome" not in added                                   # the profile's newer copy stays
    assert added == {"sid": "s1", "mine": "m"}                       # a name the profile lacks is seeded; the caller's own cookie goes in


async def test_a_caller_cookie_still_wins_over_the_profile_but_only_for_the_name_they_passed(monkeypatch, tmp_path):
    from omniscrape.fetchers.browser import DynamicFetcher

    held = [{"name": "datadome", "value": "GOOD", "domain": "shop.test", "path": "/", "expires": -1, "httpOnly": True,
             "secure": False, "sameSite": "Lax"}]
    spy = _persistent_fetch_harness(monkeypatch, held)
    fetcher = DynamicFetcher(user_data_dir=str(tmp_path / "p"))
    try:
        await fetcher.fetch("https://shop.test/p", cookies={"datadome": "explicit"})
    finally:
        await fetcher.close()
    assert [c["value"] for batch in spy.added for c in batch if c["name"] == "datadome"] == ["explicit"]


async def test_a_fresh_context_still_receives_every_carried_cookie(monkeypatch):
    from omniscrape.fetchers.browser import DynamicFetcher

    spy = _persistent_fetch_harness(monkeypatch, [])
    fetcher = DynamicFetcher()
    try:
        await fetcher.fetch("https://shop.test/p", cookies={"datadome": "dd1"}, session_cookies=[_carried("datadome", "dd1")])
    finally:
        await fetcher.close()
    assert [(c["name"], c["value"]) for batch in spy.added for c in batch] == [("datadome", "dd1")]


@pytest.mark.parametrize("which", ["browser", "stealth"])
async def test_a_per_request_proxy_on_a_persistent_profile_is_an_error_not_a_silent_drop(monkeypatch, tmp_path, which):
    from omniscrape.exceptions import ConfigError
    from omniscrape.fetchers import stealth
    from omniscrape.fetchers.browser import DynamicFetcher

    monkeypatch.setattr(stealth, "_have", lambda name: False)
    spy = _persistent_fetch_harness(monkeypatch, [])
    fetcher = (DynamicFetcher(user_data_dir=str(tmp_path / "p")) if which == "browser"
               else stealth.StealthFetcher(engine="chromium", user_data_dir=tmp_path / "p"))
    try:
        with pytest.raises(ConfigError, match=r"persistent profile .* per-request proxy"):
            await fetcher.fetch("https://shop.test/p", proxy="http://p1:1")
        assert spy.persistent == []                                  # refused before a browser opened
        res = await fetcher.fetch("https://shop.test/p")             # no proxy: fine
        assert res.status_code == 200
    finally:
        await fetcher.close()


# -- final review: the module-level functions accept on_challenge instead of dropping it
@pytest.mark.parametrize("name", ["fetch", "scrape", "fetch_many", "scrape_many"])
async def test_module_level_functions_pass_on_challenge_to_the_client(monkeypatch, name):
    import omniscrape
    from omniscrape.fetchers.http import FastFetcher
    from omniscrape.models import FetchResult

    async def blocked(self, url, **kw):
        return FetchResult(url=url, status_code=403, headers={"content-type": "text/html"}, html="<html><body>nope</body></html>", fetcher_tier=1)

    monkeypatch.setattr(FastFetcher, "fetch", blocked)
    events = []
    target = getattr(omniscrape, name)
    arg = ["https://shop.test/a"] if name.endswith("_many") else "https://shop.test/a"
    await target(arg, retries=0, on_challenge=events.append)
    assert len(events) == 1 and events[0].status_code == 403 and events[0].url == "https://shop.test/a"


# -- final review: heading rules on 2xx pages, tiny SPA shells, and the cheap recall gains
def _realish2(name: str) -> dict:
    from benchmarks.corpus.defense_realish2 import CASES

    return next(c for c in CASES if c["name"] == name)


@pytest.mark.parametrize("name", ["teaser_are_you_a_robot_200", "paywall_access_restricted_200", "captcha_settings_admin_200",
                                  "security_check_passed_200"])
def test_a_200_page_whose_heading_only_mentions_a_denial_phrase_is_not_a_block(name):
    from omniscrape.classifier.detector import diagnose_block

    case = _realish2(name)
    assert diagnose_block(case["status"], case["headers"], case["body"]).blocked is False


def test_the_same_heading_words_still_block_on_a_deny_status_or_as_a_short_200_page():
    from omniscrape.classifier.detector import diagnose_block
    from omniscrape.models import DefenseSystem

    html = '<html><head><title>{0}</title></head><body><h1>{0}</h1><p>Your request could not be processed.</p></body></html>'
    restricted = diagnose_block(403, {"content-type": "text/html"}, html.format("Access restricted"))
    assert restricted.blocked and restricted.system == DefenseSystem.UNKNOWN
    short = diagnose_block(200, {"content-type": "text/html"}, html.format("Verify you are human"))
    assert short.blocked and short.system == DefenseSystem.UNKNOWN
    # off a deny status a heading that buries the phrase in a headline, or a weak word, proves nothing
    long = html.format("Are you a robot? Inside the quiet arms race between scrapers and the sites that fear them")
    assert not diagnose_block(200, {"content-type": "text/html"}, long).blocked
    assert not diagnose_block(200, {"content-type": "text/html"}, html.format("CAPTCHA settings")).blocked
    # a site suffix after " | " / " - " is not part of the headline
    assert diagnose_block(200, {"content-type": "text/html"}, html.format("Access denied | Example Shop")).blocked


def test_a_perimeterx_tag_on_a_challenge_like_page_counts_only_on_a_2xx_status():
    from omniscrape.classifier.detector import diagnose_block

    page = "<html><body><script>window._pxAppId='PXa1B2c3D4';</script><p>Verifying you are human</p></body></html>"
    assert diagnose_block(200, {"content-type": "text/html"}, page).blocked
    assert not diagnose_block(301, {"content-type": "text/html", "location": "/next"}, page).blocked


_VITE_SHELL = ('<!doctype html><html lang="en"><head><meta charset="UTF-8" /><link rel="icon" type="image/svg+xml" href="/favicon.svg" />'
               '<meta name="viewport" content="width=device-width, initial-scale=1.0" /><title>Acme Analytics - Sign in</title>'
               '<script type="module" crossorigin src="/assets/index-4f8a2c1d.js"></script>'
               '<link rel="stylesheet" crossorigin href="/assets/index-9b1e.css"></head><body><div id="root"></div></body></html>')


def test_a_tiny_spa_shell_is_rendered_and_a_tiny_static_page_with_a_script_is_not():
    from omniscrape.classifier.detector import needs_rendering

    assert len(_VITE_SHELL) < 500 and needs_rendering(_VITE_SHELL).needs_js
    cra = ('<!doctype html><html><head><meta charset="utf-8"><title>React App</title><script defer src="/static/js/main.4f1c.js"></script>'
           '</head><body><noscript>You need to enable JavaScript to run this app.</noscript><div id="root"></div></body></html>')
    assert needs_rendering(cra).needs_js
    angular = ('<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Fleet Tracker Console</title><base href="/">'
               '<link rel="stylesheet" href="styles.3ff6.css"></head><body><app-root></app-root><script src="main.8c1d.js" type="module"></script></body></html>')
    assert needs_rendering(angular).needs_js
    hello = "<!doctype html><html><head><title>Welcome</title></head><body><h1>Hello world</h1><p>We sell honey.</p><script>console.log(1)</script></body></html>"
    assert not needs_rendering(hello).needs_js
    assert not needs_rendering("<html><body><p>All systems operational.</p></body></html>").needs_js     # no script: unchanged


def test_smartcaptcha_ne_robot_sucuri_radware_and_status_999_are_recognised():
    from omniscrape.classifier.detector import diagnose_block
    from omniscrape.classifier.strategies import is_blocked
    from omniscrape.models import DefenseSystem, FetchResult

    for name in ("yandex_smartcaptcha_ru_200", "sucuri_js_challenge_200", "radware_shieldsquare_captcha_200", "linkedin_999"):
        case = _realish2(name)
        info = diagnose_block(case["status"], case["headers"], case["body"])
        assert info.blocked and info.system == DefenseSystem.UNKNOWN, name
    li = _realish2("linkedin_999")
    assert is_blocked(FetchResult(url="https://www.linkedin.com/in/x", status_code=999, headers=li["headers"], html=li["body"]))
    # Sucuri's marker quoted in running text, and a Radware / ShieldSquare sensor on an ordinary page, are not challenges
    quoted = "<html><body>" + "<p>Notes on the sucuri_cloudproxy_js challenge and how it works. </p>" * 60 + "</body></html>"
    assert not diagnose_block(200, {"content-type": "text/html"}, quoted).blocked
    sensor = ('<html><head><title>Fares</title><script src="https://cdn.perfdrive.com/aperture/app.js"></script></head><body><h1>Fares</h1>'
              "<p>Compare fares.</p></body></html>")
    assert not diagnose_block(200, {"content-type": "text/html"}, sensor).blocked


def test_a_tiny_200_status_embed_that_describes_unusual_traffic_is_not_a_block_but_a_tiny_denial_still_is():
    from omniscrape.classifier.detector import diagnose_block

    case = _realish2("status_embed_tiny_200")
    assert not diagnose_block(case["status"], case["headers"], case["body"]).blocked
    tiny = "<html><body><div>Notice 403 request blocked. We are unable to complete your request.</div></body></html>"
    assert diagnose_block(200, {"content-type": "text/html"}, tiny).blocked
    # on a deny status the descriptive phrases still count
    sorry = "<html><body><p>Our systems have detected unusual traffic from your computer network.</p></body></html>"
    assert diagnose_block(429, {"content-type": "text/html"}, sorry).blocked


# -- Part 2, Phase 2: retry guard, proxy pinning, no block-triggered stealth escalation, blocked pages in the crawler
async def test_a_custom_fetchers_challenge_429_and_503_are_never_retried_but_a_plain_503_is(monkeypatch):
    from omniscrape.client import OmniClient
    from omniscrape.models import FetchResult

    waited = []

    async def fake_sleep(seconds):
        waited.append(seconds)

    from types import SimpleNamespace

    import omniscrape.resilience.retry as retry_mod


    monkeypatch.setattr(retry_mod, "asyncio", SimpleNamespace(sleep=fake_sleep))     # only the retry loop's sleep
    cf = {"cf-mitigated": "challenge", "server": "cloudflare"}
    for status, headers in ((429, cf), (503, cf)):
        calls = []
        client = OmniClient(retries=2, retry_delay=0.001)
        client._fetchers["http"] = _spy_fetcher(1, lambda t, u, kw, s=status, h=headers: FetchResult(url=u, status_code=s, html="", headers=h), calls)
        res = await client.fetch("https://shop.test/a")
        assert len(calls) == 1 and res.status_code == status and res.defense_detected.value == "none"   # the custom fetcher named nothing
    assert waited == []
    calls = []
    client = OmniClient(retries=2, retry_delay=0.001)
    client._fetchers["http"] = _spy_fetcher(1, lambda t, u, kw: FetchResult(url=u, status_code=503, html="down", headers={"Retry-After": "4"}), calls)
    await client.fetch("https://shop.test/a")
    assert len(calls) == 3 and waited == [4.0, 4.0]                      # a plain 503 is retried and its Retry-After honoured


async def test_http_429_and_503_retries_keep_the_proxy_and_only_a_network_error_takes_a_new_one(monkeypatch):
    from omniscrape.client import OmniClient
    from omniscrape.exceptions import NetworkError
    from omniscrape.fetchers.pool import ProxyPoolManager
    from omniscrape.models import FetchResult

    async def no_sleep(seconds):
        return None

    from types import SimpleNamespace

    import omniscrape.resilience.retry as retry_mod


    monkeypatch.setattr(retry_mod, "asyncio", SimpleNamespace(sleep=no_sleep))     # only the retry loop's sleep
    calls = []
    script = [NetworkError("proxy dead"), 429, 503, 200]

    def respond(tier, url, kw):
        step = script.pop(0)
        if isinstance(step, Exception):
            raise step
        return FetchResult(url=url, status_code=step, html="<html><body>" + "<p>ok</p>" * 50 + "</body></html>")

    client = OmniClient(retries=3, retry_delay=0.0, proxy_pool=ProxyPoolManager(["http://p1:1", "http://p2:2", "http://p3:3"]))
    client._fetchers["http"] = _spy_fetcher(1, respond, calls)
    res = await client.fetch("https://shop.test/p")
    assert res.status_code == 200 and [c["proxy"] for c in calls] == ["http://p1:1", "http://p2:2", "http://p2:2", "http://p2:2"]


async def test_allow_stealth_true_never_causes_a_tier_3_request_for_a_blocked_page():
    from omniscrape.client import OmniClient
    from omniscrape.models import FetchResult

    calls = []

    def respond(tier, url, kw):
        status = 403 if tier == 1 else 200
        return FetchResult(url=url, status_code=status, html="<html><body>Access denied</body></html>", headers={"x-datadome": "protected"} if tier == 1 else {},
                           fetcher_tier=tier)

    client = OmniClient(retries=0, allow_stealth=True)
    client._fetchers["http"] = _spy_fetcher(1, respond, calls)
    client._fetchers["stealth"] = _spy_fetcher(3, respond, calls)
    res = await client.fetch("https://shop.test/p", allow_stealth=True)
    assert [c["tier"] for c in calls] == [1] and res.status_code == 403


async def test_crawl_stats_count_blocked_pages_and_a_blocked_200_skips_the_spider_and_its_links():
    from omniscrape.client import OmniClient
    from omniscrape.crawler import CrawlEngine, Request, Spider
    from omniscrape.models import FetchResult

    calls, parsed = [], []

    def respond(tier, url, kw):
        return FetchResult(url=url, status_code=200, html='<html><body><a href="/next">next</a></body></html>',
                           headers={"cf-mitigated": "challenge"}, fetcher_tier=1)

    class Spy(Spider):
        name = "blocked-200"
        start_urls = ["https://shop.test/start"]

        async def parse(self, response, selector):
            parsed.append(response.url)
            yield Request("https://shop.test/next")

    client = OmniClient(retries=0)
    client._fetchers["http"] = _spy_fetcher(1, respond, calls)
    engine = CrawlEngine(Spy(), client=client, obey_robots=False, concurrency=1, block_pause_s=0,
                         on_blocked=lambda req, res: [{"url": res.url, "error": "blocked"}])
    items = [item async for item in engine.stream()]
    assert items == [{"url": "https://shop.test/start", "error": "blocked"}] and parsed == [] and len(calls) == 1
    assert engine.stats.blocked == 1 and engine.stats.pages == 0 and engine.stats.to_dict()["blocked"] == 1


def test_logs_never_show_a_login_that_is_part_of_an_address(caplog):
    from omniscrape.observability.logging import JSONFormatter, get_logger

    logger = get_logger("omniscrape.test_credentials")
    try:
        raise ValueError("bad https://ann:s3cr3t@a.example/x")
    except ValueError:
        logger.exception("Access restricted for %s", "https://ann:s3cr3t@a.example/x?mail=b@c.example",
                         extra={"extra": {"url": "http://ann:p@s3cr3t@a.example"}})
    record = caplog.records[-1]
    shown = JSONFormatter().format(record)
    assert "s3cr3t" not in shown and "s3cr3t" not in record.getMessage() and "ann" not in shown
    assert record.getMessage() == "Access restricted for https://***@a.example/x?mail=b@c.example"


def test_schema_org_online_only_availability_is_in_stock():
    from omniscrape.extract.product import extract_product

    page = ('<html><head><script type="application/ld+json">{"@type": "Product", "name": "Lamp", "offers": '
            '{"price": "10", "priceCurrency": "EUR", "availability": "https://schema.org/OnlineOnly"}}</script></head></html>')
    product = extract_product(page, "https://shop.test/lamp", dom_fallback=False)
    assert product.availability == "InStock" and product.in_stock


async def test_releasing_the_page_of_an_isolated_context_leaves_no_idle_pool_entry():
    from omniscrape.fetchers.browser import DynamicFetcher

    class Page:
        def is_closed(self):
            return False

        async def close(self):
            return None

    fetcher = DynamicFetcher()
    for _ in range(3):
        await fetcher._release_page(object(), Page(), True)
    assert fetcher._idle_pages == {} and fetcher._page_uses == {}
    shared, page = object(), Page()
    await fetcher._release_page(shared, page, False)
    assert fetcher._idle_pages == {id(shared): [page]}


async def test_generate_schema_names_the_number_of_sample_pages_it_needs():
    from pydantic import BaseModel

    from omniscrape.exceptions import ConfigError
    from omniscrape.llm.schema_gen import generate_schema

    class Item(BaseModel):
        title: str

    with pytest.raises(ConfigError, match="at least 3 sample pages"):
        await generate_schema(["<p>a</p>", "<p>b</p>"], Item, min_pages=3)
    with pytest.raises(ConfigError, match="at least 2 sample pages"):
        await generate_schema(["<p>a</p>"], Item, min_pages=1)


def test_no_logger_stands_above_another_one():
    """Every logger of ``get_logger`` has its own stderr handler and passes records up: one with a parent among them logs twice
    (``omniscrape.classifier`` did that to ``omniscrape.classifier.strategies``)."""
    import re
    from pathlib import Path

    source = Path(__file__).resolve().parents[2] / "src" / "omniscrape"
    names = {name for file in source.rglob("*.py")
             for name in re.findall(r'get_logger\("([\w.]+)"\)', file.read_text(encoding="utf-8"))}
    assert len(names) > 10
    assert not [(a, b) for a in names for b in names if b.startswith(a + ".")]
