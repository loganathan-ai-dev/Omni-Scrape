"""CrawlCache against a real local site that counts what it sends."""

import hashlib
import threading
from collections import Counter
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from omniscrape.crawler import CrawlEngine, LinkExtractor, Request, Spider
from omniscrape.crawler.cache import CrawlCache


def page(title, *links):
    body = "".join(f'<a href="{href}">{href}</a>' for href in links)
    return f"<html><head><title>{title}</title></head><body><h1>{title}</h1><p>{'text ' * 50}</p>{body}</body></html>"


class Site:
    def __init__(self):
        self.pages = {"/": page("home", "/a", "/b", "/old", "/dated"), "/a": page("a", "/c"), "/b": page("b"),
                      "/c": page("c"), "/new": page("new"), "/dated": page("dated")}
        self.sent: Counter = Counter()          # (path, status) -> responses


@contextmanager
def served(site):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, body=b"", **headers):
            site.sent[self.path, status] += 1
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name.replace("_", "-"), value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/old":
                return self.reply(301, Location="/new")
            if self.path not in site.pages:
                return self.reply(404)
            body = site.pages[self.path].encode()
            if self.path == "/dated":
                stamp = "Mon, 01 Jan 2024 00:00:00 GMT"
                validator = {"Last_Modified": stamp}
                fresh = self.headers.get("If-Modified-Since") == stamp
            else:
                etag = f'"{hashlib.sha1(body).hexdigest()}"'
                validator = {"ETag": etag}
                fresh = self.headers.get("If-None-Match") == etag
            if fresh:
                return self.reply(304, **validator)
            self.reply(200, body, Content_Type="text/html; charset=utf-8", **validator)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


class Titles(Spider):
    name = "titles"

    def __init__(self, base, **options):
        self.start_urls = [base + "/"]
        self.unchanged = 0
        if options:
            self.sessions = {"s": options}
            self.default_session = "s"

    async def parse(self, response, selector):
        self.unchanged += response.unchanged
        yield {"url": response.url, "title": selector.css("title::text").get()}
        for url in LinkExtractor(same_domain=True).extract(selector, response.url):
            yield Request(url)


async def crawl(spider, cache):
    engine = CrawlEngine(spider, cache=cache)
    items = [item async for item in engine.stream()]
    return sorted(items, key=lambda i: i["url"]), engine.stats


async def test_a_second_crawl_of_an_unchanged_site_downloads_no_page(tmp_path):
    site = Site()
    with served(site) as base, CrawlCache(tmp_path / "crawl.cache") as cache:
        first, _ = await crawl(Titles(base), cache)
        assert {path for path, status in site.sent if status == 200} == {"/", "/a", "/b", "/c", "/new", "/dated"}
        site.sent.clear()
        spider = Titles(base)
        second, stats = await crawl(spider, cache)
        assert second == first and len(first) == 6
        assert [key for key in site.sent if key[1] == 200 and key[0] != "/robots.txt"] == []
        assert sum(n for (_, status), n in site.sent.items() if status == 304) == 6
        assert stats.unchanged == spider.unchanged == 6 and stats.pages == 6

        site.pages["/b"] = page("b changed")                    # only the changed page is downloaded again
        site.sent.clear()
        third, stats = await crawl(Titles(base), cache)
        assert [path for path, status in site.sent if status == 200 and path != "/robots.txt"] == ["/b"]
        assert stats.unchanged == 5 and "b changed" in {i["title"] for i in third}


async def test_replay_does_not_contact_the_pages_again(tmp_path):
    site = Site()
    with served(site) as base, CrawlCache(tmp_path / "crawl.cache", mode="replay") as cache:
        first, _ = await crawl(Titles(base), cache)
        site.sent.clear()
        second, stats = await crawl(Titles(base), cache)
        assert second == first and stats.cached == 6
        assert [path for path, _ in site.sent] == ["/robots.txt"]


async def test_one_visitor_never_sees_another_ones_pages(tmp_path):
    site = Site()
    with served(site) as base, CrawlCache(tmp_path / "crawl.cache", mode="replay") as cache:
        await crawl(Titles(base), cache)                                            # anonymous
        for options in ({"cookies": {"user": "a"}}, {"headers": {"Authorization": "Bearer b"}}):
            for _ in range(2):                                                      # neither served nor stored
                site.sent.clear()
                _, stats = await crawl(Titles(base, **options), cache)
                assert stats.cached == 0 and site.sent["/a", 200] == 1
        _, stats = await crawl(Titles(base, headers={"Accept-Language": "de"}), cache)   # another variant, cached apart
        assert stats.cached == 0
        _, stats = await crawl(Titles(base, headers={"Accept-Language": "de"}), cache)
        assert stats.cached == 6
        _, stats = await crawl(Titles(base), cache)
        assert stats.cached == 6
