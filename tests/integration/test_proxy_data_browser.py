"""Data of browser fetches through a proxy (tiers 2 and 3): an estimate from Playwright's request sizes."""

import pytest

from omniscrape.client import OmniClient
from omniscrape.fetchers.pool import ProxyDataLimitError, ProxyPoolManager
from tests.unit.test_proxy_data import Server

pytest.importorskip("playwright")
pytestmark = pytest.mark.browser

SCRIPT = b"var filler = '" + b"s" * 30_000 + b"'; fetch('/data.json').then(r => r.text()).then(t => document.title = t);"
DATA = b"d" * 20_000


class Site(Server):
    async def _answer(self, path, writer):
        kind, body = {"app.js": (b"application/javascript", SCRIPT), "data.json": (b"application/json", DATA),
                      "": (b"text/html", b"<html><body><p>a page</p><script src='/app.js'></script></body></html>")
                      }.get(path, (b"text/plain", b""))
        await self._write(writer, b"HTTP/1.1 200 OK\r\nContent-Type: %s\r\nContent-Length: %d\r\n\r\n" % (kind, len(body))
                          + body)


@pytest.mark.parametrize("tier", [2, 3])
async def test_every_request_of_the_page_is_estimated_and_the_limit_holds(tier):
    async with Site() as site:
        pool = ProxyPoolManager([site.proxy], max_bytes=40_000)
        async with OmniClient(proxy_pool=pool, retries=0) as client:
            result = await client.fetch("http://site.test/", tier=tier, wait_until="networkidle")
            assert result.status_code == 200
            (stats,) = pool.stats().values()
            print(f"tier {tier}: estimated {stats['bytes']} of {site.total} bytes, {len(site.requests)} requests")
            assert stats["bytes"] == stats["estimated_bytes"]
            assert len(SCRIPT) + len(DATA) < stats["bytes"] and 0.9 * site.total <= stats["bytes"] <= 1.1 * site.total
            sent = len(site.requests)
            with pytest.raises(ProxyDataLimitError):
                await client.fetch("http://site.test/", tier=tier)
            assert len(site.requests) == sent
