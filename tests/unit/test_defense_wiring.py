"""Monitoring wired into the client, crawler and CLI: one event per logical fetch. A stub fetcher, no network."""

import asyncio
import json
from pathlib import Path

import pytest

import omniscrape
import omniscrape.client as client_module
from omniscrape import DefenseMonitor, MemoryDefenseStore, OmniClient
from omniscrape.crawler import CrawlEngine, Spider
from omniscrape.crawler.robots import RobotsCache
from omniscrape.crawler.sitemap import sitemap_urls
from omniscrape.exceptions import ConnectionTimeoutError, NetworkError, SSLHandshakeError
from omniscrape.fetchers.base import BaseFetcher
from omniscrape.fetchers.pool import ProxyPoolManager
from omniscrape.fetchers.registry import get_spec
from omniscrape.models import FetchResult
from omniscrape.observability.defense import reset_default_monitor

FULL = "<html><body>" + "<p>A sentence of ordinary page text.</p>" * 50 + "</body></html>"
SHELL = "<html><body><div id='root'></div><script src='/app.js'></script></body></html>"       # escalates inside fetch()
LIGHT = ("<html><body><h1>Welcome here</h1><p>Loading the catalogue now.</p>"                # re-rendered by scrape()
         "<script src='/app.js'></script></body></html>")


class Stub(BaseFetcher):
    calls: list = []           # (tier, url, proxy)
    done: list = []            # urls answered

    def __init__(self, tier=1):
        self.tier = tier

    async def fetch(self, url, proxy=None, **kwargs):
        Stub.calls.append((self.tier, url, proxy))
        if "down" in url:
            raise ConnectionTimeoutError("t")
        if "hang" in url and (self.tier == 2 or "light" not in url):
            await asyncio.Event().wait()
        status, html = 200, FULL
        if "deny" in url:
            status, html = 403, "Forbidden"
        elif "407" in url:
            status, html = 407, "proxy auth required"
        elif "flaky" in url and sum(1 for c in Stub.calls if c[1] == url) < 3:
            status, html = 503, "busy"
        elif self.tier == 1 and "shell" in url:
            html = SHELL
        elif self.tier == 1 and "light" in url:
            html = LIGHT
        elif url.endswith("robots.txt"):
            status, html = 404, ""
        Stub.done.append(url)
        return FetchResult(url=url, status_code=status, html=html, headers={"content-type": "text/html"}, fetcher_tier=self.tier)

    async def close(self):
        pass


@pytest.fixture(autouse=True)
def stubbed(monkeypatch):
    async def get_fetcher(self, ref):
        return Stub(get_spec(ref).tier or 1)

    monkeypatch.setattr(OmniClient, "get_fetcher", get_fetcher)      # robots.txt and the CLI included: no network
    for name in ("OMNISCRAPE_DEFENSE_MONITOR", "OMNISCRAPE_DEFENSE_DB", "OMNISCRAPE_DEFENSE_STORE"):
        monkeypatch.delenv(name, raising=False)
    Stub.calls, Stub.done = [], []
    reset_default_monitor()
    yield
    reset_default_monitor()


def client_and_monitor(**options):
    monitor = DefenseMonitor(MemoryDefenseStore(), log_events=False)
    options.setdefault("retries", 0)
    return OmniClient(monitor=monitor, **options), monitor


def seen(monitor):
    """(path, outcome, tier) of every fetch event, oldest first."""
    return [(e.outcome.value, e.tier) for e in reversed(monitor.events(limit=1000)["items"])]


def outcomes(monitor):
    return sorted(outcome for outcome, _ in seen(monitor))


async def until(condition):
    for _ in range(1000):
        if condition():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("never happened")


async def cancel(task):
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_one_event_per_logical_fetch():
    client, monitor = client_and_monitor()
    async with client:
        await client.fetch("https://a.example/")
        await client.fetch("https://a.example/deny")
        with pytest.raises(NetworkError):
            await client.fetch("https://a.example/down")
        await client.scrape("https://a.example/s")
        await client.scrape_many(["https://a.example/m1", "https://a.example/down"], return_exceptions=True)
        async for _ in client.iter_scrape(["https://a.example/i1"]):
            pass
        await client.fetch_many(["https://a.example/f1", "https://a.example/f2"])
    assert outcomes(monitor) == ["blocked", "network_error", "network_error"] + ["success"] * 6


# ---------------------------------------------------------------------------------------- a batch that does not finish
async def test_a_failed_batch_still_records_the_pages_that_were_fetched():
    client, monitor = client_and_monitor()
    async with client:
        with pytest.raises(NetworkError):
            await client.scrape_many([f"https://a.example/{n}" for n in ("g1", "g2", "g3", "down")])
    assert outcomes(monitor) == ["network_error"] + ["success"] * 3


async def test_a_cancelled_batch_records_the_finished_pages():
    client, monitor = client_and_monitor()
    async with client:
        task = asyncio.create_task(client.scrape_many([f"https://a.example/{n}" for n in ("g1", "g2", "hang")]))
        await until(lambda: len(Stub.done) == 2)
        await cancel(task)
    assert outcomes(monitor) == ["success", "success"]


async def test_a_page_that_fails_to_convert_does_not_lose_the_rest(monkeypatch):
    build = client_module.build_scrape_result

    def breaks(result, url=None):
        if result.url.endswith("/m2"):
            raise ValueError("cannot convert")
        return build(result, url)

    monkeypatch.setattr(client_module, "build_scrape_result", breaks)
    client, monitor = client_and_monitor()
    async with client:
        with pytest.raises(ValueError):
            await client.scrape_many([f"https://a.example/m{n}" for n in (1, 2, 3, 4)])
    assert outcomes(monitor) == ["other_error"] + ["success"] * 3


async def test_cancelling_a_re_render_keeps_the_fetched_page():
    client, monitor = client_and_monitor()
    async with client:
        task = asyncio.create_task(client.scrape("https://a.example/light-hang"))
        await until(lambda: len(Stub.calls) == 2)
        await cancel(task)
    assert seen(monitor) == [("success", 1)]


async def test_stopping_iter_scrape_early_records_what_was_fetched():
    client, monitor = client_and_monitor()
    async with client:
        stream = client.iter_scrape([f"https://a.example/{n}" for n in ("g1", "g2", "hang")])
        async for _ in stream:
            await until(lambda: len(Stub.done) == 2)
            break
        await stream.aclose()
    assert outcomes(monitor) == ["success", "success"]


# ---------------------------------------------------------------------------------------- re-renders, retries, latency
@pytest.mark.parametrize("path, by_scrape", [("shell", False), ("light", True)])
async def test_a_re_rendered_page_is_one_event_of_the_browser_tier(monkeypatch, path, by_scrape):
    refetch, refetched = OmniClient._refetch_rendered, []

    async def spy(self, url, first, kwargs):
        refetched.append(url)
        return await refetch(self, url, first, kwargs)

    monkeypatch.setattr(OmniClient, "_refetch_rendered", spy)
    client, monitor = client_and_monitor()
    url = f"https://a.example/{path}"
    async with client:
        await client.scrape(url)
        await client.scrape_many([url], auto_render=True)
        async for _ in client.iter_scrape([url], auto_render=True):
            pass
    assert [tier for tier, _, _ in Stub.calls] == [1, 2] * 3
    assert seen(monitor) == [("success", 2)] * 3
    assert len(refetched) == (3 if by_scrape else 0)          # re-rendered inside fetch() or by the scrape path


async def test_retries_are_one_event():
    client, monitor = client_and_monitor(retries=2, retry_delay=0, proxy="http://u:p@10.0.0.9:1")  # proxy-example
    async with client:
        await client.fetch("https://a.example/flaky", tier=1)
    assert len(Stub.calls) == 3 and seen(monitor) == [("success", 1)]
    assert monitor.proxies()["items"][0]["requests_total"] == 3


async def test_waiting_for_a_request_permit_is_not_latency(monkeypatch):
    client, monitor = client_and_monitor(requests_per_minute=60)

    async def wait(domain):
        await asyncio.sleep(0.4)

    monkeypatch.setattr(client._rate_limiter, "acquire", wait)
    async with client:
        await client.fetch("https://a.example/", tier=1)
    assert monitor.events()["items"][0].latency_ms < 300


# ---------------------------------------------------------------------------------------- on_challenge
@pytest.mark.parametrize("blocked_page", ["page", "robots", "sitemap"])
async def test_a_fetch_made_by_on_challenge_is_recorded(monkeypatch, blocked_page):
    async def told(event):
        await client.fetch("https://b.example/from-callback", tier=1)

    client, monitor = client_and_monitor(on_challenge=told)
    answer = Stub.fetch

    async def blocking(self, url, **kwargs):
        result = await answer(self, url, **kwargs)
        return result if "b.example" in url else result.model_copy(update={"status_code": 403, "html": "Forbidden"})

    monkeypatch.setattr(Stub, "fetch", blocking)
    async with client:
        if blocked_page == "page":
            await client.scrape("https://a.example/x")
        elif blocked_page == "robots":
            await RobotsCache(client).rules_for("https://a.example/x")
        else:
            await sitemap_urls(client, "https://a.example/sitemap.xml")
    domains = [e.domain for e in reversed(monitor.events()["items"])]
    assert domains == (["b.example", "a.example"] if blocked_page == "page" else ["b.example"])


# ---------------------------------------------------------------------------------------- proxies
async def test_a_407_through_a_pool_is_recorded_once_per_request():
    client, monitor = client_and_monitor(proxy_pool=ProxyPoolManager(["http://user:pw@10.0.0.1:8000"]))
    async with client:
        try:
            await client.fetch("http://a.example/407", tier=1)
        except NetworkError:          # a proxy's 407 may be raised as an error of the proxy
            pass
    items = monitor.proxies()["items"]
    assert [p["proxy_id"].startswith("10.0.0.1:8000") for p in items] == [True]
    assert items[0]["auth_failed_total"] == items[0]["requests_total"] == len(Stub.calls)
    assert len(seen(monitor)) == 1


async def test_two_credentials_on_one_gateway_stay_apart():
    pool = ProxyPoolManager(["http://one:pw@10.0.0.1:8000", "http://two:pw@10.0.0.1:8000"])
    client, monitor = client_and_monitor(proxy_pool=pool)
    async with client:
        await client.fetch("https://a.example/1", tier=1)
        await client.fetch("https://a.example/2", tier=1)
    ids = [p["proxy_id"] for p in monitor.proxies()["items"]]
    assert len(set(ids)) == 2 and all(i.startswith("10.0.0.1:8000") and "pw" not in i for i in ids), ids


async def test_an_explicit_proxy_with_a_one_word_host_is_recorded():
    client, monitor = client_and_monitor(proxy="squid:3128")
    async with client:
        await client.fetch("https://a.example/", tier=1)
        with pytest.raises(NetworkError):
            await client.fetch("https://a.example/down", tier=1, proxy="socks5://u:pw@10.0.0.2:1080")
    items = {p["proxy_id"]: p["timeout_total"] for p in monitor.proxies()["items"]}
    assert items == {"http://squid:3128": 0, "10.0.0.2:1080": 1}


# ---------------------------------------------------------------------------------------- crawler, off, CLI
async def test_crawl_records_pages_not_robots(monkeypatch, tmp_path):
    monkeypatch.setenv("OMNISCRAPE_DEFENSE_DB", str(tmp_path / "c.db"))

    class S(Spider):
        name = "s"
        start_urls = ["https://a.example/p1", "https://a.example/deny"]

        async def parse(self, response, selector):
            yield {"url": response.url}

    engine = CrawlEngine(S(), tier=1)
    await engine.run()
    monitor = engine.client.monitor
    assert monitor is not None and monitor.status()["totals"]["requests_total"] == 2
    progress = monitor.crawl_progress()["items"]
    assert progress[0].final and progress[0].counters["pages"] == 1 and progress[0].counters["blocked"] == 1


async def test_off_means_off(monkeypatch, tmp_path):
    monkeypatch.setenv("OMNISCRAPE_DEFENSE_MONITOR", "0")
    monkeypatch.setenv("OMNISCRAPE_DEFENSE_DB", str(tmp_path / "off.db"))       # "0" wins over a configured database
    async with OmniClient() as client:
        assert client.monitor is None
        assert (await client.fetch("https://a.example/", tier=1)).ok
    assert not (tmp_path / "off.db").exists()
    assert omniscrape.RecoveryAdvisor().recommend("success", "a.example").primary.value == "proceed"


def test_cli_advice_and_db(tmp_path, monkeypatch):
    from click.testing import CliRunner

    from omniscrape.cli import main as cli_main
    from omniscrape.observability.defense import SQLiteDefenseStore

    catalog = tmp_path / "cat.json"
    catalog.write_text(json.dumps({"version": 1, "domains": {"a.example": {"site_owner": {"contact_url": "https://a.example/c"}}}}))
    monkeypatch.setenv("OMNISCRAPE_RECOVERY_CATALOG", str(catalog))
    schema = tmp_path / "schema.json"
    schema.write_text('{"text": "p"}')
    ran = CliRunner().invoke(cli_main.cli, ["extract", "https://a.example/deny", "--schema", str(schema)])
    assert "recommended: contact_site_owner" in ran.stderr and "https://a.example/c" in ran.stderr, ran.output

    # --db sets these in the CLI's process; monkeypatch puts them back afterwards
    monkeypatch.setenv("OMNISCRAPE_DEFENSE_MONITOR", "0")
    monkeypatch.setenv("OMNISCRAPE_DEFENSE_DB", "")
    monkeypatch.setenv("OMNISCRAPE_DEFENSE_STORE", "")
    db = tmp_path / "cli.db"
    crawled = CliRunner().invoke(cli_main.cli, ["crawl", "https://a.example/p", "--db", str(db), "--max-pages", "2",
                                                "-o", str(tmp_path / "items.jsonl")])
    assert crawled.exit_code == 0 and db.exists(), crawled.output
    reset_default_monitor()
    store = SQLiteDefenseStore(db)
    assert store.status_summary()["totals"]["requests_total"] == 1 and store.crawl_progress()["total"] >= 1
    store.close()

    async def fake_scrape(url, **kwargs):
        return client_module.build_scrape_result(FetchResult(url=url, status_code=403, html="Forbidden"), url)

    monkeypatch.setattr(omniscrape, "scrape", fake_scrape)
    got = CliRunner().invoke(cli_main.cli, ["get", "https://a.example/deny", "-f", "html"])
    assert got.stdout.strip() == "Forbidden" and "recommended: contact_site_owner" in got.stderr


async def test_a_407_sent_by_the_site_inside_a_tunnel_is_not_the_proxys_fault():
    client, monitor = client_and_monitor(proxy_pool=ProxyPoolManager(["http://user:pw@10.0.0.1:8000"]))
    async with client:
        await client.fetch("https://a.example/407", tier=1)
    item = monitor.proxies()["items"][0]
    assert (item["auth_failed_total"], item["requests_total"]) == (0, 1)


# ---------------------------------------------------------------------------------------- one event per crawled page
class Pages(Spider):
    name = "pages"

    def __init__(self, *paths):
        self.start_urls = [f"https://a.example/{path}" for path in paths]

    async def parse(self, response, selector):
        yield {"url": response.url}


async def crawled(*paths, **options):
    client, monitor = client_and_monitor()
    engine = CrawlEngine(Pages(*paths), client=client, obey_robots=False, concurrency=1, block_pause_s=0, **options)
    stats = await engine.run()
    return stats, monitor, engine


async def test_a_crawled_page_that_needs_a_browser_is_one_event():
    stats, monitor, _ = await crawled("shell")
    assert [tier for tier, _, _ in Stub.calls] == [1, 2] and stats.pages == 1
    assert seen(monitor) == [("success", 2)]
    assert monitor.crawl_progress()["items"][0].counters["browser_pages"] == 1


async def test_a_crawled_page_blocked_or_broken_in_the_browser_is_one_event(monkeypatch):
    answer = Stub.fetch

    async def fetch(self, url, **kwargs):
        result = await answer(self, url, **kwargs)
        if self.tier == 1:
            return result
        if "broken" in url:
            raise NetworkError("the browser died")
        return result.model_copy(update={"status_code": 403, "html": "Forbidden"})

    monkeypatch.setattr(Stub, "fetch", fetch)
    _, monitor, _ = await crawled("shell-refused")
    assert seen(monitor) == [("blocked", 2)]
    stats, monitor, _ = await crawled("shell-broken")
    assert len(seen(monitor)) == 1 and stats.pages + stats.failed == 1


async def test_two_crawls_of_one_client_are_two_runs():
    client, monitor = client_and_monitor()
    for _ in range(2):
        await CrawlEngine(Pages("p"), client=client, obey_robots=False, tier=1).run()
    assert monitor.crawl_progress()["total"] == 2


# ---------------------------------------------------------------------------------------- whose fault, and never in the way
@pytest.mark.parametrize("url, proxy, message, blamed", [
    ("https://a.example/", "http://u:p@10.0.0.9:80", "Tier 1 TLS failure: certificate expired", None),  # proxy-example
    ("https://a.example/", "http://u:p@10.0.0.9:80", "httpx: 407 Proxy Authentication Required", "auth_failed_total"),  # proxy-example
])
async def test_an_explicit_proxy_is_judged_fairly(monkeypatch, url, proxy, message, blamed):
    async def fetch(self, url, **kwargs):
        raise SSLHandshakeError(message) if "TLS" in message else NetworkError(message)

    monkeypatch.setattr(Stub, "fetch", fetch)
    client, monitor = client_and_monitor(proxy=proxy)
    async with client:
        with pytest.raises(NetworkError):
            await client.fetch(url, tier=1)
    assert [p[blamed] for p in monitor.proxies()["items"]] == ([1] if blamed else [])


async def test_monitoring_never_replaces_the_error_of_a_bad_address():
    state = {"cookies": [{"name": "a", "value": "b", "domain": "a.example", "path": "/"}], "origins": []}
    raised = []
    for watched in (True, False):
        client, _ = client_and_monitor(state=state)
        if not watched:
            client.monitor = None
        async with client:
            try:
                await client.fetch("http://[bad", tier=1)
                raised.append(None)
            except Exception as exc:
                raised.append((type(exc), str(exc)))
    assert raised[0] == raised[1]


def test_switched_off_loads_no_monitoring_code(tmp_path):
    import os
    import subprocess
    import sys

    code = ("import sys\nfrom omniscrape import OmniClient\nOmniClient()\n"
            "print([m for m in sys.modules if m.startswith('omniscrape.observability.defense')])")
    env = {**os.environ, "OMNISCRAPE_DEFENSE_MONITOR": "0", "OMNISCRAPE_DEFENSE_DB": str(tmp_path / "x.db")}
    source = str(Path(omniscrape.__file__).parents[1])
    env["PYTHONPATH"] = source
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=60)
    assert done.stdout.strip() == "[]", done.stderr


def test_get_with_a_saved_session_reports_a_redirect_to_the_login_page(tmp_path, monkeypatch):
    from click.testing import CliRunner

    from omniscrape.cli import main as cli_main

    login = "<html><head><title>Log in</title></head><body><form action='/login'><input type=password name=p></form></body></html>"

    async def fetch(self, url, **kwargs):
        return FetchResult(url="https://a.example/login", status_code=200, html=login,
                           headers={"content-type": "text/html"}, fetcher_tier=1)

    monkeypatch.setattr(Stub, "fetch", fetch)
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"cookies": [{"name": "a", "value": "b", "domain": "a.example", "path": "/", "expires": -1,
                                              "httpOnly": False, "secure": False, "sameSite": "Lax"}], "origins": []}))
    command = ["get", "https://a.example/account", "-f", "json", "--tier", "1"]
    with_state = CliRunner().invoke(cli_main.cli, [*command, "--state", str(state)])
    without = CliRunner().invoke(cli_main.cli, command)
    assert "recommended:" in with_state.stderr, with_state.output
    assert "recommended:" not in without.stderr
    assert json.loads(with_state.stdout)["url"] == "https://a.example/account"
