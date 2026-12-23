"""Pool health: cool-down, the single trial, latency choice, per-proxy limit, masked stats. A fake clock, no network."""

import asyncio
import pickle
import threading
from collections import Counter

import pytest

from omniscrape.exceptions import ConfigError
from omniscrape.fetchers.base import LeasedCache
from omniscrape.fetchers.pool import ProxyPoolManager
from omniscrape.fetchers.proxy import proxy_id

A, B, C = "http://a.test:1", "http://b.test:2", "http://c.test:3"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def pool(proxies=(A, B, C), **options):
    clock = Clock()
    return ProxyPoolManager(list(proxies), clock=clock, **options), clock


def picks(manager, n=6, **kwargs):
    return [manager.get_proxy(**kwargs) for _ in range(n)]


def test_a_failed_proxy_cools_down_then_gets_exactly_one_trial_and_returns_on_success():
    manager, clock = pool(cooldown=10)
    manager.record_result(A, False)
    assert not manager.is_healthy(A) and A not in picks(manager)
    clock.now += 9.9
    assert A not in picks(manager)
    clock.now += 0.2
    first = picks(manager, 7)
    assert first.count(A) == 1 and first[0] == A               # one trial, and no more while it is out
    assert not manager.is_healthy(A)
    manager.record_result(A, True)
    assert manager.is_healthy(A) and Counter(picks(manager, 9)) == {A: 3, B: 3, C: 3}


def test_cooldown_doubles_after_each_failed_trial_and_is_capped():
    manager, clock = pool(cooldown=10, max_cooldown=35)
    manager.record_result(A, False)
    for wait in (10, 20, 35, 35):
        clock.now += wait - 0.1
        assert A not in picks(manager)
        clock.now += 0.2
        assert A in picks(manager)                             # the trial
        manager.record_result(A, False)


def test_failures_of_requests_sent_before_the_cooldown_do_not_extend_it():
    manager, clock = pool(cooldown=10)
    for _ in range(8):                                         # eight concurrent requests all fail
        manager.record_result(A, False)
    assert manager.stats()[A] == {"success": 0, "fail": 8, "bytes": 0, "estimated_bytes": 0}
    clock.now += 10.1
    assert A in picks(manager)


def test_a_flaky_proxy_keeps_its_backoff_until_it_is_mostly_succeeding_again():
    manager, clock = pool(cooldown=10, min_samples=3, max_fail_ratio=0.5)
    for _ in range(2):                                         # fail, trial fails
        manager.record_result(A, False)
        clock.now += 1000
        picks(manager)
    manager.record_result(A, True)                             # recovered: 2 of 3 recent results are failures
    assert manager.is_healthy(A)
    manager.record_result(A, False)
    clock.now += 39
    assert A not in picks(manager)                             # third failure waits 40 s, not 10
    clock.now += 2
    assert A in picks(manager)
    for _ in range(6):
        manager.record_result(A, True)
    manager.record_result(A, False)
    clock.now += 11
    assert A in picks(manager)                                 # mostly good again: back to 10 s


def test_when_every_proxy_is_resting_the_soonest_one_is_used_never_none():
    manager, clock = pool(cooldown=10)
    for proxy in (B, A, C):
        manager.record_result(proxy, False)
        clock.now += 1
    assert picks(manager, 3) == [B, A, C]                      # soonest first, each as its own trial
    assert all(p in (A, B, C) for p in picks(manager, 6))      # all trials out: still a proxy, never a direct request
    assert manager.get_proxy(exclude=[A, B, C]) in (A, B, C)


def test_an_abandoned_or_silent_trial_can_be_sent_again():
    manager, clock = pool(cooldown=10, trial_timeout=30)
    manager.record_result(A, False)
    clock.now += 11
    assert manager.get_proxy() == A
    assert A not in picks(manager)
    manager.abandon(A)
    assert manager.get_proxy() == A
    clock.now += 31                                            # never reported at all
    assert manager.get_proxy() == A


def test_a_retry_prefers_a_proxy_that_has_delivered_over_an_untried_one():
    manager, _ = pool()
    manager.record_result(C, True)
    assert manager.get_proxy(exclude=[A]) == C
    assert manager.get_proxy(exclude=[C]) in (A, B)


def test_retries_rotate_through_proven_proxies_without_taking_anyones_turn():
    manager, _ = pool([A, B, C, "http://d.test:4"])
    manager.record_result(C, True)
    manager.record_result("http://d.test:4", True)
    assert manager.get_proxy() == A
    assert [manager.get_proxy(exclude=[A]) for _ in range(3)] == [C, "http://d.test:4", C]
    assert manager.get_proxy() == B                            # the rotation is where it was


def test_a_retry_does_not_spend_the_trial():
    manager, clock = pool(cooldown=10)
    manager.record_result(A, False)
    clock.now += 11
    assert manager.get_proxy(exclude=[B]) != A
    assert manager.get_proxy() == A


def test_latency_strategy_favours_the_fast_proxy_and_still_measures_the_unknown_one():
    manager, _ = pool(strategy="latency")
    manager.record_result(A, True, latency_ms=20)
    manager.record_result(B, True, latency_ms=2000)
    counts = Counter(picks(manager, 600))
    assert counts[A] > 200 and counts[C] > 200 and counts[B] < 30


def test_latency_strategy_skips_resting_proxies_in_a_large_pool():
    proxies = [f"http://p{i}.test:80" for i in range(1000)]
    manager, _ = pool(proxies, strategy="latency")
    for proxy in proxies[:990]:
        manager.record_result(proxy, False)
    assert set(picks(manager, 100)) <= set(proxies[990:])


@pytest.mark.parametrize("strategy", ["round_robin", "random", "sticky", "latency"])
def test_every_strategy_brings_a_recovered_proxy_back(strategy):
    manager, clock = pool(strategy=strategy, cooldown=10)
    manager.record_result(A, False)
    clock.now += 11
    assert manager.get_proxy("new.test") == A


async def test_per_proxy_limit_makes_the_next_request_wait():
    manager = ProxyPoolManager([A], max_per_proxy=2)
    order = []

    async def use(name, hold):
        await manager.acquire(A)
        order.append(f"start {name}")
        await hold.wait()
        order.append(f"end {name}")
        manager.release(A)

    events = [asyncio.Event() for _ in range(3)]
    tasks = [asyncio.create_task(use(i, e)) for i, e in enumerate(events)]
    await asyncio.sleep(0.05)
    assert order == ["start 0", "start 1"] and manager.is_saturated(A)
    events[0].set()
    await asyncio.sleep(0.05)
    assert order[2:] == ["end 0", "start 2"]
    for event in events:
        event.set()
    await asyncio.gather(*tasks)
    assert not manager.is_saturated(A)


async def test_a_cancelled_waiter_does_not_keep_a_slot():
    manager = ProxyPoolManager([A], max_per_proxy=1)
    await manager.acquire(A)
    waiting = asyncio.create_task(manager.acquire(A))
    await asyncio.sleep(0.02)
    waiting.cancel()
    manager.release(A)
    await asyncio.wait_for(manager.acquire(A), 1)


def test_limit_prefers_a_proxy_with_a_free_slot():
    async def run():
        manager = ProxyPoolManager([A, B], strategy="random", max_per_proxy=1)
        await manager.acquire(A)
        assert set(picks(manager, 30)) == {B}

    asyncio.run(run())
    with pytest.raises(ConfigError):
        ProxyPoolManager([A], max_per_proxy=0)


def test_stats_keys_are_credential_free_ids_stable_and_unique():
    proxies = ["203.0.113.5:8080:session-one:pw-aaaa", "203.0.113.5:8080:session-two:pw-bbbb", "203.0.113.5:8081"]
    manager, _ = pool(proxies)
    keys = list(manager.stats())
    assert keys == ["203.0.113.5:8080", "203.0.113.5:8080#2", "203.0.113.5:8081"]
    assert [proxy_id(p, manager) for p in manager.proxies] == keys
    assert proxy_id(manager.proxies[1]) == "203.0.113.5:8080"                 # without a pool there is nothing to number
    manager.record_result("session-two:pw-bbbb@203.0.113.5:8080", False)      # any spelling finds the member
    assert manager.stats()[keys[1]] == {"success": 0, "fail": 1, "bytes": 0, "estimated_bytes": 0}
    assert manager.stats()["http://203.0.113.5:8081"] == {"success": 0, "fail": 0, "bytes": 0, "estimated_bytes": 0}     # [] takes an unambiguous proxy URL
    with pytest.raises(KeyError) as caught:
        manager.stats()["session-one:pw-aaaa@203.0.113.5:8080"]                        # two entries there: ambiguous
    assert "pw-" not in str(caught.value)
    assert "pw-" not in repr(manager) + repr(manager.proxies) + str(manager.stats())
    assert pickle.loads(pickle.dumps(manager.stats())) == dict(manager.stats())


@pytest.mark.parametrize("text,expected", [
    ("socks5://bob:pw123@[2001:db8::1]:1080", "[2001:db8::1]:1080"),
    ("proxy.example.com:3128:bob:pw123", "proxy.example.com:3128"),
    ("http://proxyhost", "proxyhost:1080"),
    ("https://proxyhost", "proxyhost:443"),
])
def test_proxy_id_is_host_and_port_only(text, expected):
    assert proxy_id(text) == expected


def test_membership_and_results_for_strangers():
    manager, _ = pool()
    manager.record_result("http://stranger.test:9", False)
    manager.record_result("not a proxy", True)
    manager.add_proxy("a.test:1")                                             # the same proxy, another spelling
    assert manager.proxies == [A, B, C]
    manager.remove_proxy("a.test:1")
    assert manager.proxies == [B, C] and A not in picks(manager) and list(manager.stats()) == ["b.test:2", "c.test:3"]


def test_concurrent_use_from_threads_keeps_the_counts():
    manager = ProxyPoolManager([f"http://p{i}.test:80" for i in range(50)], cooldown=0.001)

    def work():
        for i in range(500):
            proxy = manager.get_proxy("x.test")
            manager.record_result(proxy, i % 7 != 0, latency_ms=5)

    threads = [threading.Thread(target=work) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(s["success"] + s["fail"] for s in manager.stats().values()) == 4000


class Thing:
    def __init__(self, key, closed):
        self.key, self.closed = key, closed


async def test_leased_cache_closes_the_least_recently_used_and_never_one_in_use():
    closed = []

    async def close(thing):
        closed.append(thing.key)

    items: dict = {}
    cache = LeasedCache(items, 2, close)

    async def lease(key):
        async def create():
            await asyncio.sleep(0)
            return Thing(key, False)

        return await cache.lease(key, create)

    a = await lease("a")
    b = await lease("b")
    c = await lease("c")
    assert closed == [] and len(items) == 3                    # all in use: over the cap rather than closing one
    await cache.release(b)
    assert closed == ["b"] and list(items) == ["a", "c"]
    await cache.release(a)
    await cache.release(c)
    await cache.release(await lease("a"))                      # "a" is now the most recently used
    await cache.release(await lease("d"))
    assert closed == ["b", "c"] and list(items) == ["a", "d"]
    one, two = await asyncio.gather(lease("e"), lease("e"))
    assert one is two                                          # concurrent fetches of one key share one object
    with pytest.raises(ConfigError):
        LeasedCache({}, 0, close)
