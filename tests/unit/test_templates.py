"""The ready-made spiders, run through the real engine against a fake client."""

import gzip
from datetime import date
from pathlib import Path

import pytest

from omniscrape.crawler import CrawlEngine
from omniscrape.crawler.templates import (
    FeedSpider,
    MarkdownSpider,
    Rule,
    RuleSpider,
    SitemapSpider,
    markdown_filename,
    parse_feed,
)
from omniscrape.exceptions import ConfigError
from omniscrape.models import FetchResult

SITE = "https://a.example"


def html(title, *links, body=""):
    anchors = "".join(f'<a href="{href}">{href}</a>' for href in links)
    return f"<html><head><title>{title}</title></head><body><nav>{anchors}</nav><h1>{title}</h1>{body}</body></html>"


class Client:
    def __init__(self, pages):
        self.pages = {(url if "://" in url else SITE + url): value for url, value in pages.items()}
        self.fetched: list[str] = []
        self.options: dict[str, dict] = {}

    async def fetch(self, url, **kwargs):
        self.fetched.append(url)
        self.options[url] = kwargs
        body = self.pages.get(url)
        if body is None:
            return FetchResult(url=url, status_code=404, html="")
        content_type = "text/html"
        if isinstance(body, tuple):
            body, content_type = body
        raw = body if isinstance(body, bytes) else body.encode()
        result = FetchResult(url=url, status_code=200, html=raw.decode("utf-8", "replace"),
                             headers={"content-type": content_type})
        if kwargs.get("keep_body"):
            result._body = raw
        return result

    async def close(self):
        pass


async def run(spider, pages, **kwargs):
    client = Client(pages)
    engine = CrawlEngine(spider, client=client, obey_robots=False, **kwargs)
    items = [item async for item in engine.stream()]
    return items, client, engine.stats


# ------------------------------------------------------------------ rules
class Shop(RuleSpider):
    start_urls = [SITE + "/"]
    rules = [Rule(allow=r"/category/"), Rule(allow=r"/product/", deny="/product/hidden", callback="parse_product")]

    def parse_start(self, response, selector):
        yield {"start": response.url}

    def parse_product(self, response, selector):
        return [{"product": selector.css("h1::text").get()}]


PAGES = {
    "/": html("home", "/category/a", "/about", "https://other.example/product/x"),
    "/category/a": html("cat", "/product/1", "/product/hidden", "/category/b"),
    "/category/b": html("cat b", "/product/2"),
    "/product/1": html("one", "/product/3"),
    "/product/2": html("two"),
    "/product/3": html("three"),
}


async def test_rules_follow_and_parse():
    items, client, stats = await run(Shop(), PAGES)
    assert sorted(i.get("product", i.get("start")) for i in items) == [SITE + "/", "one", "two"]
    # /about matches no rule, /product/hidden is denied, a product page is not followed, another site is out of scope
    assert sorted(u.removeprefix(SITE) for u in client.fetched) == ["/", "/category/a", "/category/b", "/product/1",
                                                                    "/product/2"]
    assert stats.filtered_offsite == 1


async def test_rules_as_arguments_follow_from_parsed_pages_and_priority():
    async def parse(response, selector):
        yield {"url": response.url}

    spider = RuleSpider(SITE + "/", rules=[Rule(allow="/product/", callback=parse, follow=True), Rule()])
    items, client, _ = await run(spider, PAGES)
    assert {i["url"].removeprefix(SITE) for i in items} == {"/product/1", "/product/2", "/product/3"}
    assert SITE + "/about" in client.fetched and spider.name == "rules-a.example"
    assert spider.allowed_domains == ["a.example", "www.a.example"]


def test_bad_templates_are_refused():
    for bad in (lambda: RuleSpider(SITE), lambda: RuleSpider(SITE, rules=[Rule(callback="nope")]),
                lambda: RuleSpider(rules=[Rule()]), lambda: MarkdownSpider("/relative"),
                lambda: SitemapSpider(SITE, since="last week")):
        with pytest.raises(ConfigError):
            bad()


# ------------------------------------------------------------------ sitemaps
def urlset(*entries):
    rows = "".join(f"<url><loc>{loc}</loc>{f'<lastmod>{mod}</lastmod>' if mod else ''}</url>" for loc, mod in entries)
    return f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{rows}</urlset>'


INDEX = (f'<sitemapindex><sitemap><loc>{SITE}/pages.xml.gz</loc></sitemap><sitemap><loc>{SITE}/news.xml</loc></sitemap>'
         '</sitemapindex>')
SITEMAPS = {
    "/sitemap.xml": (INDEX, "application/xml"),
    "/pages.xml.gz": (gzip.compress(urlset((SITE + "/p/new", "2026-05-02"), (SITE + "/p/old", "2025-01-01"),
                                           (SITE + "/p/undated", None), ("https://other.example/p/x", None)).encode()),
                      "application/gzip"),
    "/news.xml": (urlset((SITE + "/news/1", "2026-05-01T08:00:00Z")), "text/xml"),
    "/p/new": html("new"), "/p/old": html("old"), "/p/undated": html("undated"), "/news/1": html("news"),
}


async def test_sitemap_index_gzip_patterns_and_lastmod():
    spider = SitemapSpider(SITE + "/", allow="/p/", since=date(2026, 5, 1))
    items, client, stats = await run(spider, SITEMAPS, max_depth=1)
    assert sorted((i["title"], i["lastmod"]) for i in items) == [("new", "2026-05-02"), ("undated", None)]
    assert stats.filtered_offsite == 1 and SITE + "/news/1" not in client.fetched
    assert client.options[SITE + "/sitemap.xml"]["keep_body"] and "keep_body" not in client.options[SITE + "/p/new"]


async def test_sitemap_from_robots_txt_and_choice_of_child_sitemaps():
    pages = {**SITEMAPS, "/robots.txt": (f"User-agent: *\nSitemap: {SITE}/sitemap.xml\n", "text/plain")}
    spider = SitemapSpider(SITE + "/robots.txt", sitemap_allow="news")
    items, client, _ = await run(spider, pages)
    assert [i["title"] for i in items] == ["news"] and SITE + "/pages.xml.gz" not in client.fetched


async def test_sitemap_pages_go_to_an_overridden_parse_page():
    class Mine(SitemapSpider):
        allow = "/news/"

        async def parse_page(self, response, selector):
            yield {"h1": selector.css("h1::text").get()}

    items, _, _ = await run(Mine(SITE + "/news.xml"), SITEMAPS)
    assert items == [{"h1": "news"}]


def many_sitemaps(children=30, dead=(), nested=False):
    """An index of ``children`` sitemaps with five pages each; it lists itself too."""
    def index(*names):
        rows = "".join(f"<sitemap><loc>{SITE}/{n}</loc></sitemap>" for n in names)
        return (f"<sitemapindex>{rows}</sitemapindex>", "application/xml")

    names = [f"s{i}.xml" for i in range(children)]
    pages = {"/sitemap.xml": index(*names, "sitemap.xml")}
    for i, name in enumerate(names):
        if i not in dead:
            pages[f"/{name}"] = (urlset(*((f"{SITE}/p{i}-{n}", None) for n in range(5))), "application/xml")
        pages.update({f"/p{i}-{n}": html(f"{i}-{n}") for n in range(5)})
    if nested:                                              # the first child is itself an index
        pages["/s0.xml"] = index("inner0.xml", "inner1.xml")
        pages.update({f"/inner{i}.xml": (urlset((f"{SITE}/q{i}", None)), "application/xml") for i in range(2)})
        pages.update({f"/q{i}": html(f"q{i}") for i in range(2)})
    return pages


async def test_many_child_sitemaps_leave_room_for_pages():
    items, client, _ = await run(SitemapSpider(SITE + "/"), many_sitemaps(), max_pages=10)
    assert len(items) == 9 and len(client.fetched) == 12    # the root sitemap and 9 pages count, child sitemaps do not
    items, client, stats = await run(SitemapSpider(SITE + "/"), many_sitemaps())
    assert len(items) == 150 and len(client.fetched) == len(set(client.fetched)) == 181 and stats.duplicates == 0


async def test_dead_and_nested_child_sitemaps_do_not_cut_the_list():
    items, _, _ = await run(SitemapSpider(SITE + "/"), many_sitemaps(12, dead={0, 3, 5, 11}))
    assert len(items) == 8 * 5
    items, _, _ = await run(SitemapSpider(SITE + "/"), many_sitemaps(6, nested=True))
    assert len(items) == 5 * 5 + 2
    items, _, _ = await run(SitemapSpider(SITE + "/"), many_sitemaps(12, dead={3, 4, 5}))
    assert len(items) == 9 * 5


async def test_repeated_dead_and_www_child_sitemaps_do_not_cut_the_list():
    def site(*children):
        rows = "".join(f"<sitemap><loc>{url}</loc></sitemap>" for url in children)
        pages = {"/sitemap.xml": (f"<sitemapindex>{rows}</sitemapindex>", "application/xml")}
        for i in range(5):
            pages[f"/s{i}.xml"] = (urlset((f"{SITE}/p{i}", None)), "application/xml")
            pages[f"/p{i}"] = html(str(i))
        return pages

    s = [f"{SITE}/s{i}.xml" for i in range(5)]
    for children in ([s[0], s[0], s[0], *s[1:]], [f"{SITE}/sitemap.xml", f"{SITE}/gone1.xml", f"{SITE}/gone2.xml", *s]):
        items, _, _ = await run(SitemapSpider(SITE + "/"), site(*children))
        assert len(items) == 5

    www = {url.replace(SITE, "https://www.a.example") if url == "/sitemap.xml" else url: page for url, page in site(*s).items()}
    www["https://www.a.example/sitemap.xml"] = www.pop("/sitemap.xml")
    items, _, _ = await run(SitemapSpider("https://www.a.example/sitemap.xml"), www)
    assert len(items) == 5


async def test_child_sitemaps_elsewhere_are_passed_over():
    pages = many_sitemaps(3)
    pages["/sitemap.xml"] = (pages["/sitemap.xml"][0].replace("<sitemapindex>", "<sitemapindex>" + "".join(
        f"<sitemap><loc>https://cdn.example/{i}.xml</loc></sitemap>" for i in range(3))), "application/xml")
    items, _, _ = await run(SitemapSpider(SITE + "/"), pages)
    assert len(items) == 15


async def test_a_sitemap_crawl_with_a_queue_file_resumes(tmp_path):
    seen = []
    for turn in range(6):
        items, _, _ = await run(SitemapSpider(SITE + "/"), many_sitemaps(8), max_pages=12, queue_path=str(tmp_path / "q.db"))
        seen += [i["url"] for i in items]
    assert len(seen) == len(set(seen)) == 40


BOMB = ('<?xml version="1.0"?><!-- <!DOCTYPE x> --><!DOCTYPE b [<!ENTITY a "aaaaaaaaaa"><!ENTITY c "&a;&a;&a;&a;&a;&a;">'
        '<!ENTITY xxe SYSTEM "file:///etc/passwd">]>')


async def test_a_sitemap_with_a_dtd_is_not_read():
    bomb = BOMB + f'<urlset a="&c;"><url><loc>{SITE}/p/new&xxe;</loc></url></urlset>'
    items, client, _ = await run(SitemapSpider(SITE + "/s.xml"), {"/s.xml": (bomb, "application/xml")})
    assert items == [] and client.fetched == [SITE + "/s.xml"]


# ------------------------------------------------------------------ feeds
RSS = """<?xml version="1.0" encoding="ISO-8859-1"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:content="http://purl.org/rss/1.0/modules/content/"
     xmlns:media="http://search.yahoo.com/mrss/" xmlns:atom="http://www.w3.org/2005/Atom">
<channel><title>Feed</title><link>https://a.example/</link>
<item><title>Caf\xe9 opens</title><link>/posts/1</link><guid isPermaLink="false">id-1</guid>
  <pubDate>Tue, 05 May 2026 10:00:00 GMT</pubDate><dc:creator>Ann</dc:creator><category>news</category>
  <description><![CDATA[<b>short</b>]]></description><content:encoded><![CDATA[<p>long</p>]]></content:encoded>
  <media:content url="https://a.example/i.jpg"/><atom:link rel="self" href="https://a.example/self"/></item>
<item><title>Second</title><guid>https://b.example/posts/2</guid></item>
<item><title>Bad</title><link>javascript:alert(1)</link></item>
</channel></rss>""".encode("latin-1")

ATOM = """<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom" xml:base="https://a.example/blog/">
<entry><title type="html">A &amp;amp; B</title><id>urn:1</id><updated>2026-05-02T00:00:00Z</updated>
  <link rel="edit" href="edit/1"/><link href="one"/><author><name>Bo</name><email>x@y</email></author>
  <category term="tech"/><content type="xhtml"><div xmlns="http://www.w3.org/1999/xhtml"><p>Body</p></div></content></entry>
</feed>"""


def test_rss_and_atom_fields():
    first, second, bad = parse_feed(RSS, SITE + "/feed")
    assert first == {"feed": SITE + "/feed", "title": "Café opens", "link": SITE + "/posts/1", "id": "id-1",
                     "published": "Tue, 05 May 2026 10:00:00 GMT", "updated": None, "author": "Ann", "summary": "<b>short</b>",
                     "content": "<p>long</p>", "tags": ["news"]}
    assert second["link"] == "https://b.example/posts/2" and bad["link"] is None
    (atom,) = parse_feed(ATOM, SITE + "/atom")
    assert (atom["title"], atom["link"], atom["author"], atom["tags"]) == ("A &amp; B", SITE + "/blog/one", "Bo", ["tech"])
    assert "Body</" in atom["content"] and atom["updated"] == "2026-05-02T00:00:00Z"


def test_a_feed_of_unclosed_cdata_sections_is_read_quickly():
    import time

    started = time.perf_counter()
    parse_feed(b"<rss><channel><item><title>" + b"<![CDATA[x" * 40_000)        # quadratic before: about 40 s
    assert time.perf_counter() - started < 5


def test_bare_ampersands_and_the_old_rss2_namespace():
    feed = ('<rss version="2.0" xmlns="http://backend.userland.com/rss2"><channel><item><title>A & B &amp; &#38; C</title>'
            '<link>https://a.example/?x=1&y=2</link><description><![CDATA[R&D <b>&</b>]]></description></item></channel></rss>')
    for data in (feed, feed.encode()):
        (entry,) = parse_feed(data)
        assert (entry["title"], entry["link"], entry["summary"]) == ("A & B & & C", "https://a.example/?x=1&y=2",
                                                                     "R&D <b>&</b>")


def test_rdf_feed():
    rdf = ('<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns="http://purl.org/rss/1.0/">'
           '<item rdf:about="https://a.example/x"><title>X</title><link>https://a.example/x</link></item></rdf:RDF>')
    assert [(e["title"], e["id"]) for e in parse_feed(rdf)] == [("X", "https://a.example/x")]


@pytest.mark.parametrize("data", [
    BOMB + "<rss><channel><item><title>&c;&xxe;</title></item></channel></rss>",
    (BOMB + "<rss/>").encode(), (BOMB + "<rss/>").encode("utf-16"), b"\xef\xbb\xbf" + (BOMB + "<rss/>").encode(),
    '<!DOCTYPE rss SYSTEM "a>b[" [<!ENTITY a "x">]><rss/>',
])
def test_feeds_with_entities_are_refused(data):
    with pytest.raises(ValueError):
        parse_feed(data)


def test_an_external_dtd_reference_and_junk_are_harmless():
    feed = ('<!DOCTYPE rss SYSTEM "http://a.example/rss.dtd"><rss><channel><item><title>ok</title></item></channel></rss>')
    assert parse_feed(feed)[0]["title"] == "ok"
    assert parse_feed("") == [] and parse_feed("<html><body>no feed</body></html>") == [] and parse_feed(b"\x00\x01") == []


async def test_feed_spider_entries():
    pages = {"/feed": (RSS, "application/rss+xml"), "/atom": (ATOM, "application/atom+xml; charset=utf-8")}
    items, client, _ = await run(FeedSpider([SITE + "/feed", SITE + "/atom"]), pages)
    assert sorted(i["title"] for i in items) == ["A &amp; B", "Bad", "Café opens", "Second"]
    assert len(client.fetched) == 2


async def test_feed_spider_opens_entries_and_keeps_scope():
    pages = {"/feed": (RSS, "application/rss+xml"), "/posts/1": html("post", body="<p>text</p>"),
             "https://b.example/posts/2": html("elsewhere")}
    items, client, _ = await run(FeedSpider(SITE + "/feed", follow_entries=True), pages)
    opened = {i["title"]: i.get("markdown") for i in items}
    assert "text" in opened["Café opens"] and "elsewhere" in opened["Second"] and opened["Bad"] is None

    items, client, stats = await run(FeedSpider(SITE + "/feed", follow_entries=True, allowed_domains=["a.example"]), pages)
    assert stats.filtered_offsite == 1 and "https://b.example/posts/2" not in client.fetched
    items, client, _ = await run(FeedSpider(SITE + "/feed", follow_entries=True, deny="b.example", allow="/posts/"), pages)
    assert [i["title"] for i in items] == ["Café opens"]


# ------------------------------------------------------------------ Markdown
DOCS = {
    "/": html("Home", "/Guide", "/guide", "/con", "/a.pdf?x=1", "/data", "https://other.example/", body="<p>Welcome</p>"),
    "/Guide": html("Upper"), "/guide": html("Lower"), "/con": html('Say "hi": now'),
    "/a.pdf?x=1": html("query"), "/data": ('{"a": 1}', "application/json"),
}


async def test_site_to_markdown_files(tmp_path):
    out = tmp_path / "md"
    items, client, _ = await run(MarkdownSpider(SITE + "/", output_dir=out), DOCS)
    assert sorted(i["title"] for i in items) == ["Home", "Lower", 'Say "hi": now', "Upper", "query"]
    files = sorted(p.name for p in out.iterdir())
    assert len(files) == 5 and len({f.lower() for f in files}) == 5 and all(f.endswith(".md") for f in files)
    home = next(Path(i["file"]) for i in items if i["title"] == "Home").read_text(encoding="utf-8")
    assert home.startswith('---\nurl: "https://a.example/"\ntitle: "Home"\n---\n\n') and "Welcome" in home
    assert "](/Guide" not in home and "[/Guide]" not in home          # navigation is left out

    await run(MarkdownSpider(SITE + "/", output_dir=out), DOCS)
    assert sorted(p.name for p in out.iterdir()) == files             # a second crawl overwrites its own files only


async def test_site_to_markdown_records_and_patterns():
    items, _, _ = await run(MarkdownSpider(SITE + "/", deny=["[Gg]uide", "a.pdf"], main_content=True), DOCS)
    assert sorted(i["title"] for i in items) == ["Home", 'Say "hi": now'] and all("markdown" in i for i in items)


@pytest.mark.parametrize("path", [
    "/../../etc/passwd", "/..%2f..%2fwindows%5csystem32", "/%2e%2e/%2e%2e", "/CON", "/con.txt", "/nul.", "/a:b|c?d*e<f>",
    "/" + "x" * 400, "/" + "%E6%97%A5" * 100, "/?q=../..", "/trailing. ", "/%00%1f",
])
def test_file_names_are_safe(tmp_path, path):
    name = markdown_filename(SITE + path)
    stem = name[:-3]
    assert name.endswith(".md") and len(name.encode()) <= 100 and "." not in stem
    assert not any(c in name for c in '/\\:*?"<>|') and not any(ord(c) < 32 for c in name)
    (tmp_path / name).write_text("x")
    assert [p.name for p in tmp_path.iterdir()] == [name]


def test_file_names_differ_for_pages_that_differ_only_in_case():
    assert markdown_filename(SITE + "/A").lower() != markdown_filename(SITE + "/a").lower()
