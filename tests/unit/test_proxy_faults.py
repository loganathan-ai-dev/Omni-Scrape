"""Who is to blame for a failed request, the proxy or the site; one POST is one POST; no wrong guess of a proxy line."""

import asyncio

import pytest

from omniscrape.client import OmniClient
from omniscrape.exceptions import ConfigError, NetworkError
from omniscrape.fetchers.base import BaseFetcher
from omniscrape.fetchers.pool import ProxyPoolManager
from omniscrape.fetchers.proxy import parse_proxy
from omniscrape.fetchers.registry import register_fetcher
from omniscrape.models import FetchResult
from tests.unit.proxy_helpers import SITE, Origin, Proxy, spellings

LINES = [f"192.0.2.{n}:8080" for n in range(1, 21)]
PAGE = "<html><body><p>" + "words of the page. " * 30 + "</p></body></html>"


class Scripted(BaseFetcher):
    """Answers with ``script(url)``: an exception to raise or ``(status, final_url)``. Remembers the proxies used."""

    tier = 1
    script = staticmethod(lambda url: (200, url))
    used: list = []

    async def fetch(self, url, *, proxy=None, **kwargs):
        type(self).used.append((url, proxy))
        answer = self.script(url)
        if isinstance(answer, Exception):
            raise answer
        return FetchResult(url=answer[1], status_code=answer[0], html=PAGE, fetcher_tier=1)

    async def close(self):
        pass


register_fetcher("scripted-proxy-faults", Scripted)


@pytest.fixture
def scripted():
    Scripted.used = []
    yield Scripted
    Scripted.script = staticmethod(lambda url: (200, url))


async def crawl_both(pool, dead, rounds=10):
    async with OmniClient(proxy_pool=pool, retries=2, retry_delay=0.0) as client:
        for _ in range(rounds):
            try:
                await client.fetch(dead, tier="scripted-proxy-faults")
            except NetworkError:
                pass
            assert (await client.fetch("https://live.test/", tier="scripted-proxy-faults")).status_code == 200


@pytest.mark.parametrize("message", ["curl: (7) CONNECT tunnel failed, response 502", "curl: (52) Empty reply from server"])
async def test_one_dead_site_does_not_rest_the_whole_pool(scripted, message):
    scripted.script = staticmethod(lambda url: NetworkError(message) if "dead" in url else (200, url))
    pool = ProxyPoolManager(LINES)
    await crawl_both(pool, "https://dead.test/")
    assert sum(not pool.is_healthy(line) for line in LINES) <= 2


async def test_a_407_sent_by_the_site_inside_the_tunnel_does_not_change_the_proxy(scripted):
    scripted.script = staticmethod(lambda url: (407, url))
    pool = ProxyPoolManager(LINES)
    async with OmniClient(proxy_pool=pool, retries=2, retry_delay=0.0) as client:
        assert (await client.fetch("https://site.test/", tier="scripted-proxy-faults")).status_code == 407
    assert len(scripted.used) == 1 and all(pool.is_healthy(line) for line in LINES)


@pytest.mark.parametrize("final, sent", [("https://site.test/form", 3), ("https://site.test/thanks", 1)])
async def test_a_post_answered_with_a_redirect_is_not_repeated_on_429(scripted, final, sent):
    scripted.script = staticmethod(lambda url: (429, final))
    async with OmniClient(retries=2, retry_delay=0.0) as client:
        await client.fetch("https://site.test/form", tier="scripted-proxy-faults", method="POST", data={"a": "1"})
    assert len(scripted.used) == sent


async def test_the_kept_body_of_a_407_holds_no_credentials():
    origin = Origin()
    proxy = Proxy(origin.port, mode="deny")
    try:
        async with OmniClient(proxy=proxy.line, retries=0) as client:
            result = await client.fetch(f"{SITE}/", tier=1, keep_body=True)
        assert result.status_code == 407
        assert not any(needle.encode() in result._body for needle in spellings())
    finally:
        proxy.close()
        origin.close()


async def test_requests_waiting_for_a_slot_leave_a_proxy_that_failed_meanwhile():
    origin = Origin()
    slow, *good = proxies = [Proxy(origin.port, delay=5), Proxy(origin.port, delay=0.02), Proxy(origin.port, delay=0.02)]
    pool = ProxyPoolManager([p.line for p in proxies], max_per_proxy=1)
    try:
        async with OmniClient(proxy_pool=pool, retries=2, retry_delay=0.0, timeout=0.5) as client:
            results = await asyncio.gather(*(client.fetch(f"{SITE}/", tier=1) for _ in range(20)))
        assert all(r.status_code == 200 for r in results)
        assert len(slow.requests) == 1 and all(len(p.requests) >= 5 for p in good)
    finally:
        for p in proxies:
            p.close()
        origin.close()


@pytest.mark.parametrize("line", [
    "gateway:8080:bob:ab@cd:1234", "http://gateway:8080:bob:p@ss:99", "bob:12345:192.0.2.1:8080", "192.0.2.1:8080@bob:12345",  # proxy-example
    "http://john.doe:1234:x@gateway.test:8080"])  # proxy-example
def test_a_line_with_two_readings_is_refused_not_guessed(line):
    with pytest.raises(ConfigError, match="two ways"):
        parse_proxy(line)


def test_an_at_sign_in_the_password_never_becomes_the_host():
    proxy = parse_proxy("http://gateway:8080:bob:p@ss")  # proxy-example
    assert (proxy.host, proxy.port, proxy.password) == ("gateway", 8080, "p@ss")
