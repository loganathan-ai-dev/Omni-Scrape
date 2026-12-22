"""A 200-page crawl through 10 local proxies, 3 of them dead, then one of the dead ones coming back."""

import asyncio

import pytest

from omniscrape.client import OmniClient
from omniscrape.crawler import CrawlEngine, LinkExtractor, Request, Spider
from omniscrape.fetchers.pool import ProxyPoolManager
from tests.unit.proxy_helpers import SITE, Origin, Proxy, closed_port_line

PAGES = 200


def make_spider():
    links = LinkExtractor(same_domain=True)

    class Pages(Spider):
        name = "proxy-crawl-test"
        start_urls = [f"{SITE}/page/0"]
        allowed_domains = ["site.test"]

        async def parse(self, response, selector):
            yield {"url": response.url, "status": response.status_code}
            for link in links.extract(selector, response.url):
                yield Request(link)

    return Pages()


@pytest.mark.parametrize("places", [(0, 1, 6), (0, 1, 2)], ids=["spread", "dead-first"])
async def test_200_pages_through_10_proxies_with_3_dead_are_all_delivered(places):
    origin = Origin(pages=PAGES)
    good = [Proxy(origin.port) for _ in range(7)]
    broken = Proxy(origin.port, mode="drop")           # this one comes back later
    lines = [p.line for p in good]
    for position, line in zip(places, (closed_port_line(), closed_port_line(), broken.line)):
        lines.insert(position, line)
    pool = ProxyPoolManager(lines, cooldown=2.0, max_cooldown=2.0)
    items: list[dict] = []
    try:
        async with OmniClient(proxy_pool=pool, retries=2, retry_delay=0.05) as client:
            async def collect(item):
                items.append(item)
                return item

            engine = CrawlEngine(make_spider(), client=client, concurrency=8, pipelines=[collect], obey_robots=False)
            stats = await engine.run()
            assert {i["url"] for i in items} == {f"{SITE}/page/{n}" for n in range(PAGES)}
            assert len(items) == PAGES and {i["status"] for i in items} == {200}
            assert stats.to_dict()
            assert broken.served == [] and not pool.is_healthy(broken.line)
            assert sum(len(p.served) for p in good) >= PAGES
            assert all(p.served for p in good)                  # the load is spread over every working proxy

            broken.mode = "ok"
            await asyncio.sleep(2.1)
            for n in range(30):
                assert (await client.fetch(f"{SITE}/page/{n}", tier=1)).status_code == 200
            assert pool.is_healthy(broken.line) and len(broken.served) >= 2
    finally:
        for proxy in [*good, broken]:
            proxy.close()
        origin.close()
