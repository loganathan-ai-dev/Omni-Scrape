"""Tier 2 through real local authenticating proxies, the cap on per-proxy browser contexts, and no password in the
errors a browser produces. All credentials are made up."""

import traceback

import pytest

from omniscrape.client import OmniClient
from omniscrape.exceptions import ConfigError, NetworkError
from omniscrape.fetchers.browser import DynamicFetcher
from omniscrape.fetchers.pool import ProxyPoolManager
from tests.unit.proxy_helpers import SITE, Origin, Proxy, closed_port_line, spellings

pytest.importorskip("playwright")
pytestmark = pytest.mark.browser


@pytest.fixture
def origin():
    server = Origin()
    yield server
    server.close()


@pytest.fixture
def proxies(origin):
    made: list[Proxy] = []

    def make(**options):
        made.append(Proxy(origin.port, **options))
        return made[-1]

    yield make
    for proxy in made:
        proxy.close()


async def test_the_browser_authenticates_with_an_awkward_password(proxies):
    proxy = proxies()
    fetcher = DynamicFetcher()
    try:
        result = await fetcher.fetch(f"{SITE}/", proxy=proxy.line)
    finally:
        await fetcher.close()
    assert result.status_code == 200 and "local origin site" in result.html
    assert any(r.startswith("GET http://site.test/") for r in proxy.served)


async def test_shared_contexts_are_capped_and_the_least_recently_used_is_closed(proxies):
    made = [proxies() for _ in range(4)]
    fetcher = DynamicFetcher(isolate=False, max_contexts=2)
    try:
        for proxy in [made[0], made[1], made[0], made[2], made[3]]:
            assert (await fetcher.fetch(f"{SITE}/", proxy=proxy.line)).status_code == 200
            assert len(fetcher._contexts) <= 2 and len(fetcher._browser.contexts) <= 2
        kept = [key[0].port for key in fetcher._contexts]
        assert kept == [made[2].port, made[3].port]
        results = await __import__("asyncio").gather(*(fetcher.fetch(f"{SITE}/", proxy=p.line) for p in made))
        assert {r.status_code for r in results} == {200}            # none was closed while in use
        assert len(fetcher._contexts) == 2 and len(fetcher._browser.contexts) == 2
    finally:
        await fetcher.close()


async def test_browser_errors_and_a_dead_proxy_do_not_show_the_password(proxies, capfd):
    good, deny = proxies(), proxies(mode="deny")
    texts: list[str] = []
    pool = ProxyPoolManager([closed_port_line(), good.line])
    async with OmniClient(proxy_pool=pool, retries=1, retry_delay=0.01) as client:
        result = await client.fetch(f"{SITE}/", tier=2)            # dead first, then the good one
        assert result.status_code == 200
        texts += [repr(result), result.model_dump_json(), str(pool.stats()), repr(pool)]
    assert [s["fail"] for s in pool.stats().values()] == [1, 0]
    for line in (closed_port_line(), deny.line, f"socks5://tester:{spellings()[1]}@127.0.0.1:{good.port}"):
        async with OmniClient(proxy=line, retries=0) as client:
            try:
                result = await client.fetch(f"{SITE}/", tier=2)
                texts += [repr(result), result.model_dump_json()]
                assert result.status_code == 407
            except (NetworkError, ConfigError) as exc:
                texts.append("".join(traceback.format_exception(exc)))
                pending = [exc]
                while pending:
                    item = pending.pop()
                    if item is not None:
                        texts += [str(item), repr(item), repr(getattr(item, "__dict__", {}))]
                        pending += [item.__cause__, item.__context__]
    assert any("cannot authenticate to a SOCKS proxy" in t for t in texts)
    texts += list(capfd.readouterr())
    blob = "\n".join(texts)
    for needle in spellings():
        assert needle not in blob
