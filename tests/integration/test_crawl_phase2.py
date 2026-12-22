"""Crawler correctness end to end: the real HTTP (and browser) fetchers against a local two-host server."""

import asyncio
import gzip

import pytest
from aiohttp import web

from omniscrape.client import OmniClient
from omniscrape.crawler import CrawlEngine, Request, Spider
from omniscrape.crawler.sitemap import sitemap_urls

TEXT = f"<p>{'word ' * 60}</p>"
SPA = ("<!doctype html><html><head><title>App</title></head><body><div id='root'></div><script>"
       "document.getElementById('root').innerHTML='<h1>Rendered</h1>'+'<p>x y z</p>'.repeat(50)</script></body></html>")


@pytest.fixture
async def server():
    """Serves on every loopback name, so ``127.0.0.1`` and ``localhost`` are two sites for the crawler."""
    log: list[tuple[str, str, str, bytes]] = []          # (host, method, path, body)

    async def handle(request):
        log.append((request.url.host, request.method, request.path, await request.read()))
        name, port = request.path, request.url.port
        if name == "/redirect":
            raise web.HTTPFound(f"http://localhost:{port}/offsite")
        if name == "/packed":                            # a gzip file, not Content-Encoding, and no .gz in the name
            body = gzip.compress(f"<urlset><url><loc>http://127.0.0.1:{port}/é</loc></url></urlset>".encode())
            return web.Response(body=body, content_type="application/gzip")
        if name == "/list.txt":
            return web.Response(text=f"http://127.0.0.1:{port}/a\nhttp://127.0.0.1:{port}/b\n")
        if name == "/spa":
            return web.Response(text=SPA, content_type="text/html")
        return web.Response(text=f"<title>{name}</title><h1>café</h1>{TEXT}", content_type="text/html")

    app = web.Application()
    app.router.add_route("*", "/{path:.*}", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}", f"http://localhost:{port}", log
    await runner.cleanup()


def spider(urls, seen):
    class Walk(Spider):
        name = "phase2-it"
        start_urls = urls

        async def parse(self, response, selector):
            seen.append(response)
            yield {"url": response.url}

    return Walk()


async def test_the_second_site_is_crawled_while_the_first_one_is_delayed(server):
    a, b, log = server
    urls = [f"{a}/{i}" for i in range(8)] + [f"{b}/{i}" for i in range(8)]
    await asyncio.wait_for(CrawlEngine(spider(urls, []), concurrency=4, per_domain_concurrency=1, download_delay=0.25,
                                       obey_robots=False).run(), 60)
    hosts = [host for host, *_ in log]
    assert hosts.index("localhost") < [i for i, h in enumerate(hosts) if h == "127.0.0.1"][1]
    assert len(hosts) == 16


async def test_offsite_redirect_gzip_and_text_sitemaps_and_bodies(server):
    a, _, log = server
    seen: list = []

    class Api(Spider):
        name = "phase2-api"

        async def start_requests(self):
            yield Request(f"{a}/redirect")
            yield Request(f"{a}/api", data={"q": "shoes"})
            yield Request(f"{a}/api", json={"q": "hats"})

        async def parse(self, response, selector):
            seen.append(response.url)
            yield {}

    stats = await asyncio.wait_for(CrawlEngine(Api(), allowed_domains=["127.0.0.1"], obey_robots=False,
                                               concurrency=1).run(), 60)
    assert stats.filtered_offsite == 1 and seen == [f"{a}/api", f"{a}/api"]
    assert [(m, body) for _, m, path, body in log if path == "/api"] == [("POST", b"q=shoes"), ("POST", b'{"q":"hats"}')]

    async with OmniClient() as client:
        assert await sitemap_urls(client, f"{a}/packed") == [f"{a}/é"]
        assert await sitemap_urls(client, f"{a}/list.txt") == [f"{a}/a", f"{a}/b"]
        assert "café" in (await client.fetch(f"{a}/plain", tier=1)).html            # ordinary pages decode as before


@pytest.mark.browser
async def test_a_default_crawl_renders_javascript_in_a_real_browser(server):
    a, _, _ = server
    seen: list = []
    stats = await asyncio.wait_for(CrawlEngine(spider([f"{a}/spa"], seen), obey_robots=False).run(), 90)
    assert stats.browser_pages == 1 and seen[0].fetcher_tier == 2 and "Rendered" in seen[0].html
