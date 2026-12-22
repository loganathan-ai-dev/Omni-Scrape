"""Tier 1 through real local forwarding proxies (authenticating, dead, refusing, slow): ``OmniClient`` and the pool."""

import asyncio

import pytest

from omniscrape.client import OmniClient
from omniscrape.exceptions import ConfigError, NetworkError
from omniscrape.fetchers.pool import ProxyPoolManager
from omniscrape.fetchers.registry import create_fetcher
from tests.unit.proxy_helpers import SITE, Origin, Proxy, SocksProxy, closed_port_line


@pytest.fixture(scope="module")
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


@pytest.mark.parametrize("form", ["line", "url", "userinfo"])
async def test_an_authenticated_proxy_with_an_awkward_password_in_every_format(proxies, form):
    proxy = proxies()
    text = {"line": proxy.line, "url": proxy.url, "userinfo": proxy.url.removeprefix("http://")}[form]
    async with OmniClient(proxy=text, retries=0) as client:
        result = await client.fetch(f"{SITE}/", tier=1)
    assert result.status_code == 200 and "local origin site" in result.html and len(proxy.served) == 1


async def test_socks5h_with_the_same_awkward_password(origin):
    socks = SocksProxy(origin.port)
    try:
        line = f"socks5h://127.0.0.1:{socks.port}:{socks.user}:{socks.password}"
        async with OmniClient(proxy=line, retries=0) as client:
            result = await client.fetch(f"{SITE}/", tier=1)
    finally:
        socks.close()
    assert result.status_code == 200 and socks.hosts == ["site.test"]


async def test_a_dead_proxy_is_replaced_within_the_fetch_and_cools_down(proxies):
    good = proxies()
    pool = ProxyPoolManager([closed_port_line(), good.line])
    async with OmniClient(proxy_pool=pool, retries=2, retry_delay=0.01) as client:
        for i in range(4):
            assert (await client.fetch(f"{SITE}/page/{i}", tier=1)).status_code == 200
    assert [s["fail"] for s in pool.stats().values()] == [1, 0]      # tried once, then left alone
    assert len(good.served) == 4


async def test_a_407_proxy_counts_against_the_proxy_and_the_retry_takes_another(proxies):
    bad, good = proxies(mode="deny"), proxies()
    pool = ProxyPoolManager([bad.line, good.line])
    async with OmniClient(proxy_pool=pool, retries=1, retry_delay=0.01) as client:
        result = await client.fetch(f"{SITE}/", tier=1)
    assert result.status_code == 200 and len(bad.requests) == 1
    assert [s["fail"] for s in pool.stats().values()] == [1, 0]


async def test_a_407_with_nothing_else_to_try_is_returned_without_the_credentials(proxies):
    bad = proxies(mode="deny")
    pool = ProxyPoolManager([bad.line])
    async with OmniClient(proxy_pool=pool, retries=1, retry_delay=0.01) as client:
        result = await client.fetch(f"{SITE}/", tier=1)
    assert result.status_code == 407 and "auth required" in result.html
    assert bad.password not in result.html and len(bad.requests) == 2


@pytest.mark.parametrize("url", [f"{SITE}/", "https://site.test/"])
async def test_proxies_that_never_pass_the_request_on_do_not_use_up_the_retries(proxies, url):
    deny, good = proxies(mode="deny"), proxies()
    pool = ProxyPoolManager([closed_port_line(), deny.line, closed_port_line(), good.line])
    async with OmniClient(proxy_pool=pool, retries=0, timeout=10) as client:
        if url.startswith("https"):
            with pytest.raises(NetworkError):                  # the origin speaks no TLS: the tunnel opens, the handshake fails
                await client.fetch(url, tier=1)
        else:
            assert (await client.fetch(url, tier=1)).status_code == 200
    assert len(good.served) == 1 and len(deny.requests) == 1
    assert [s["fail"] for s in pool.stats().values()][:3] == [1, 1, 1]


async def test_the_free_replacements_are_bounded(proxies):
    good = proxies()
    pool = ProxyPoolManager([*(closed_port_line() for _ in range(5)), good.line])
    async with OmniClient(proxy_pool=pool, retries=0) as client:
        with pytest.raises(NetworkError):
            await client.fetch(f"{SITE}/", tier=1)
    assert sum(s["fail"] for s in pool.stats().values()) == 4 and good.served == []


async def test_a_403_through_a_proxy_is_the_sites_answer_and_keeps_the_proxy(proxies):
    first, second = proxies(), proxies()
    pool = ProxyPoolManager([first.line, second.line], strategy="sticky")
    async with OmniClient(proxy_pool=pool, retries=2, retry_delay=0.01) as client:
        results = [await client.fetch(f"{SITE}/forbidden", tier=1) for _ in range(4)]
    assert {r.status_code for r in results} == {403}
    assert sorted([len(first.served), len(second.served)]) == [0, 4]
    assert all(s["fail"] == 0 for s in pool.stats().values())


async def test_a_slow_proxy_times_out_and_another_one_delivers(proxies):
    slow, good = proxies(delay=3.0), proxies()
    pool = ProxyPoolManager([slow.line, good.line])
    async with OmniClient(proxy_pool=pool, retries=1, retry_delay=0.01, timeout=1.0) as client:
        assert (await client.fetch(f"{SITE}/", tier=1)).status_code == 200
    assert [s["fail"] for s in pool.stats().values()] == [1, 0]


async def test_a_proxy_whose_name_does_not_resolve_is_retried_on_another(proxies):
    good = proxies()
    pool = ProxyPoolManager(["no-such-proxy.invalid:8080", good.line])
    async with OmniClient(proxy_pool=pool, retries=1, retry_delay=0.01) as client:
        assert (await client.fetch(f"{SITE}/", tier=1)).status_code == 200


async def test_a_recovered_proxy_returns_to_rotation(proxies):
    flaky, good = proxies(mode="drop"), proxies()
    pool = ProxyPoolManager([flaky.line, good.line], cooldown=0.3)
    async with OmniClient(proxy_pool=pool, retries=2, retry_delay=0.01) as client:
        for i in range(3):
            assert (await client.fetch(f"{SITE}/page/{i}", tier=1)).status_code == 200
        assert not pool.is_healthy(flaky.line) and flaky.served == []
        flaky.mode = "ok"
        await asyncio.sleep(0.4)
        for i in range(6):
            assert (await client.fetch(f"{SITE}/page/{i}", tier=1)).status_code == 200
    assert pool.is_healthy(flaky.line) and len(flaky.served) >= 3


async def test_per_proxy_limit_holds_across_concurrent_fetches(proxies):
    first, second = proxies(delay=0.1), proxies(delay=0.1)
    pool = ProxyPoolManager([first.line, second.line], strategy="sticky", max_per_proxy=2)
    async with OmniClient(proxy_pool=pool, retries=0) as client:
        results = await client.fetch_many([f"{SITE}/page/{i}" for i in range(10)], concurrency=10,
                                          per_domain_concurrency=10, tier=1)
    assert {r.status_code for r in results} == {200}
    assert first.peak <= 2 and second.peak <= 2


async def test_cancelling_a_fetch_frees_the_slot_and_the_trial(proxies):
    slow = proxies(delay=2.0)
    pool = ProxyPoolManager([slow.line], cooldown=0, max_per_proxy=1)
    pool.record_result(slow.line, False)                       # the next request is its trial
    async with OmniClient(proxy_pool=pool, retries=0) as client:
        task = asyncio.create_task(client.fetch(f"{SITE}/", tier=1))
        await asyncio.sleep(0.3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert not pool.is_saturated(slow.line) and not pool._states[pool.proxies[0]].trial


async def test_httpx_fetcher_keeps_a_bounded_number_of_proxy_clients(proxies):
    pytest.importorskip("httpx")
    made = [proxies() for _ in range(4)]
    fetcher = create_fetcher("httpx", max_clients=2, http2=False)
    try:
        for proxy in [*made, made[0]]:
            assert (await fetcher.fetch(f"{SITE}/", proxy=proxy.line)).status_code == 200
            assert len(fetcher._clients) <= 2
    finally:
        await fetcher.close()


async def test_bad_proxy_input_is_refused_before_anything_is_sent():
    with pytest.raises(ConfigError):
        OmniClient(proxy="203.0.113.5:8080:bob")
    async with OmniClient() as client:
        with pytest.raises(ConfigError):
            await client.fetch(f"{SITE}/", tier=1, proxy="nonsense")


async def test_every_proxy_dead_is_an_error_not_a_direct_request(origin):
    pool = ProxyPoolManager([closed_port_line(), closed_port_line()])
    async with OmniClient(proxy_pool=pool, retries=2, retry_delay=0.01) as client:
        for _ in range(2):
            with pytest.raises(NetworkError):
                await client.fetch(f"http://127.0.0.1:{origin.port}/", tier=1)      # reachable without a proxy
