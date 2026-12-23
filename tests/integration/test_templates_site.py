"""The ready-made spiders over real HTTP: a gzip sitemap, a Latin-1 feed, robots.txt."""

import gzip
import threading
import zlib
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from omniscrape.crawler import CrawlEngine
from omniscrape.crawler.cache import CrawlCache
from omniscrape.crawler.templates import FeedSpider, MarkdownSpider, SitemapSpider


def html(title, *links):
    anchors = "".join(f'<a href="{href}">{href}</a>' for href in links)
    return f"<html><head><title>{title}</title></head><body><h1>{title}</h1><p>Some text.</p>{anchors}</body></html>"


@contextmanager
def site():
    hits: list[str] = []
    statuses: list[tuple[str, int]] = []
    pages: dict[str, tuple[bytes, str]] = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            hits.append(self.path)
            body, content_type = pages.get(self.path, (b"", "text/html"))
            etag = f'"{zlib.crc32(body)}"'
            status = 404 if self.path not in pages else 304 if self.headers.get("If-None-Match") == etag else 200
            body = body if status == 200 else b""
            statuses.append((self.path, status))
            self.send_response(status)
            self.send_header("ETag", etag)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    urls = "".join(f"<url><loc>{base}{p}</loc></url>" for p in ("/a", "/b", "/private/c"))
    sitemap = f'<?xml version="1.0" encoding="UTF-8"?><urlset>{urls}</urlset>'.encode()
    feed = (f'<?xml version="1.0" encoding="ISO-8859-1"?><rss version="2.0"><channel><item><title>Caf\xe9</title>'
            f'<link>{base}/a</link></item><item><title>Hidden</title><link>{base}/private/c</link></item></channel></rss>')
    pages.update({
        "/robots.txt": (f"User-agent: *\nDisallow: /private/\nSitemap: {base}/map.xml.gz\n".encode(), "text/plain"),
        "/map.xml.gz": (gzip.compress(sitemap), "application/gzip"),
        "/feed": (feed.encode("latin-1"), "application/rss+xml"),
        "/a": (html("a", "/b", "/private/c").encode(), "text/html; charset=utf-8"),
        "/b": (html("b").encode(), "text/html; charset=utf-8"),
        "/private/c": (html("c").encode(), "text/html"),
    })
    try:
        yield base, hits, statuses
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


async def run(spider, cache=None):
    engine = CrawlEngine(spider, cache=cache)
    return [item async for item in engine.stream()], engine.stats


async def test_sitemap_spider_reads_gzip_from_robots_txt_and_obeys_it():
    with site() as (base, hits, _):
        items, stats = await run(SitemapSpider(base + "/robots.txt"))
        assert sorted(i["title"] for i in items) == ["a", "b"]
        assert stats.robots_blocked == 1 and "/private/c" not in hits


async def test_feed_spider_reads_the_declared_encoding_and_obeys_robots():
    with site() as (base, hits, _):
        items, stats = await run(FeedSpider(base + "/feed", follow_entries=True))
        assert [i["title"] for i in items] == ["Café"] and "Some text." in items[0]["markdown"]
        assert stats.robots_blocked == 1 and "/private/c" not in hits


async def test_markdown_spider_writes_one_file_per_allowed_page(tmp_path):
    with site() as (base, hits, _):
        items, _ = await run(MarkdownSpider(base + "/a", output_dir=tmp_path))
        assert sorted(i["title"] for i in items) == ["a", "b"] and len(list(tmp_path.glob("*.md"))) == 2
        assert "/private/c" not in hits


async def test_a_cached_sitemap_crawl_downloads_nothing_the_second_time(tmp_path):
    with site() as (base, _, statuses), CrawlCache(tmp_path / "c.db") as cache:
        first, _ = await run(SitemapSpider(base + "/map.xml.gz"), cache)
        statuses.clear()
        second, stats = await run(SitemapSpider(base + "/map.xml.gz"), cache)
        assert second == first and len(first) == 2 and stats.unchanged == 3             # the sitemap and its two pages
        assert [path for path, status in statuses if status == 200 and path != "/robots.txt"] == []
