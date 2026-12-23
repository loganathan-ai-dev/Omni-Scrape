"""Data moved through proxies: ``ProxyPoolManager.stats()["..."]["bytes"]`` and the ``max_bytes`` limit."""

import asyncio
import gzip
import sqlite3

import pytest

from omniscrape.client import OmniClient
from omniscrape.crawler import CrawlEngine, Request, Spider
from omniscrape.exceptions import ConfigError, NetworkError
from omniscrape.fetchers.meter import current_meter
from omniscrape.fetchers.pool import ProxyDataLimitError, ProxyPoolManager
from omniscrape.models import FetchResult

PAGE = gzip.compress(b"<html><body>" + b"<p>a paragraph of a page</p>" * 400 + b"</body></html>")


class Server:
    """A forwarding proxy that answers for the site itself and counts every byte on its sockets."""

    def __init__(self):
        self.received = self.sent = 0
        self.requests: list[str] = []
        self.flaky = 0                  # answer this many requests for /flaky with 503

    async def __aenter__(self):
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.proxy = f"http://user:pass@127.0.0.1:{self.port}"  # proxy-example
        return self

    async def __aexit__(self, *exc):
        self.server.close()

    @property
    def total(self):
        return self.received + self.sent

    async def _serve(self, reader, writer):
        try:
            while True:
                head = await reader.readuntil(b"\r\n\r\n")
                self.received += len(head)
                for line in head.split(b"\r\n"):
                    if line.lower().startswith(b"content-length:"):
                        self.received += len(await reader.readexactly(int(line.split(b":")[1])))
                url = head.split()[1].decode()
                self.requests.append(url)
                await self._answer(url.split("/", 3)[3], writer)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    async def _write(self, writer, data):
        writer.write(data)
        self.sent += len(data)
        await writer.drain()

    async def _answer(self, path, writer):
        if path == "redirect":
            body = b"moved " * 100
            await self._write(writer, b"HTTP/1.1 302 Found\r\nLocation: /page\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
        elif path == "cut":                                # half a body, then nothing
            await self._write(writer, b"HTTP/1.1 200 OK\r\nContent-Length: 9000\r\n\r\n" + b"x" * 4000)
            await asyncio.sleep(30)
        elif path == "flaky" and self.flaky:
            self.flaky -= 1
            await self._write(writer, b"HTTP/1.1 503 Busy\r\nContent-Length: 4\r\n\r\nbusy")
        else:
            await self._write(writer, b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Encoding: gzip\r\n"
                                      b"Content-Length: %d\r\n\r\n" % len(PAGE) + PAGE)


def only(pool):
    (stats,) = pool.stats().values()
    return stats


# ----------------------------------------------------------------- what is counted (curl against a real socket)
@pytest.mark.parametrize("path, options", [
    ("page", {}),
    ("redirect", {}),                                                  # both hops, the redirect's body included
    ("page", {"method": "POST", "data": {"field": "v" * 2000}}),
    ("redirect", {"method": "POST", "data": b"z" * 5000}),
])
async def test_the_bytes_are_those_on_the_wire(path, options):
    async with Server() as server:
        pool = ProxyPoolManager([server.proxy])
        async with OmniClient(proxy_pool=pool, retries=0) as client:
            result = await client.fetch(f"http://site.test/{path}", tier=1, **options)
        assert result.status_code == 200 and len(result.html) > len(PAGE) * 3       # compressed on the wire
        assert only(pool)["bytes"] == server.total == pool.bytes_used
        assert only(pool)["estimated_bytes"] == 0


async def test_retries_are_counted():
    async with Server() as server:
        server.flaky = 2
        pool = ProxyPoolManager([server.proxy])
        async with OmniClient(proxy_pool=pool, retries=2, retry_delay=0) as client:
            assert (await client.fetch("http://site.test/flaky", tier=1)).status_code == 200
        assert len(server.requests) == 3 and only(pool)["bytes"] == server.total


async def test_a_request_cut_off_half_way_is_counted():
    async with Server() as server:
        pool = ProxyPoolManager([server.proxy])
        async with OmniClient(proxy_pool=pool, retries=0) as client:
            with pytest.raises(NetworkError):
                await client.fetch("http://site.test/cut", tier=1, timeout=1)
        assert only(pool)["bytes"] == server.total > 4000 and only(pool)["fail"] == 1


async def test_a_proxy_that_is_not_in_the_pool_is_not_counted():
    async with Server() as server:
        pool = ProxyPoolManager(["http://127.0.0.1:9"], max_bytes=1)
        pool.record_bytes("http://127.0.0.1:9", 5)
        async with OmniClient(proxy_pool=pool, retries=0) as client:
            result = await client.fetch("http://site.test/page", tier=1, proxy=server.proxy)    # the caller's own
        assert result.status_code == 200 and pool.bytes_used == 5 and current_meter() is None


# ----------------------------------------------------------------- the limit
class Direct:
    """The site itself: anything it receives came without a proxy."""

    def __init__(self):
        self.hits = 0

    async def __aenter__(self):
        async def serve(reader, writer):
            self.hits += 1
            writer.close()

        self.server = await asyncio.start_server(serve, "127.0.0.1", 0)
        self.url = f"http://127.0.0.1:{self.server.sockets[0].getsockname()[1]}"
        return self

    async def __aexit__(self, *exc):
        self.server.close()


async def test_after_the_limit_nothing_is_sent_through_the_proxy_or_without_it():
    async with Server() as server, Direct() as site:
        pool = ProxyPoolManager([server.proxy], max_bytes=1000)
        async with OmniClient(proxy_pool=pool, retries=3, retry_delay=0) as client:
            assert (await client.fetch(site.url + "/page", tier=1)).status_code == 200     # passes the limit
            used = pool.bytes_used
            assert used >= 1000 and pool.limit_reached
            for tier in (1, None, 2):
                with pytest.raises(ProxyDataLimitError) as caught:
                    await client.fetch(site.url + "/page", tier=tier)
                assert isinstance(caught.value, ConfigError) and caught.value.retryable is False
                assert "pass" not in str(caught.value).replace("passes", "") and "1,000" in str(caught.value)
        assert (len(server.requests), site.hits, pool.bytes_used) == (1, 0, used)


async def test_no_retry_once_the_limit_is_used_up():
    async with Server() as server:
        server.flaky = 5
        pool = ProxyPoolManager([server.proxy], max_bytes=10)
        async with OmniClient(proxy_pool=pool, retries=3, retry_delay=0) as client:
            with pytest.raises(ProxyDataLimitError):
                await client.fetch("http://site.test/flaky", tier=1)
        assert len(server.requests) == 1
        assert only(pool)["success"] == 1 and only(pool)["fail"] == 0                  # not the proxy's fault


async def test_the_limit_is_for_the_whole_pool_and_get_proxy_refuses():
    pool = ProxyPoolManager(["http://127.0.0.1:1", "http://127.0.0.1:2"], max_bytes=100, max_per_proxy=1)
    pool.record_bytes("http://127.0.0.1:1", 60)
    pool.record_bytes("http://127.0.0.1:2", 20, estimated=19)
    assert pool.get_proxy() and not pool.limit_reached
    pool.record_bytes("http://127.0.0.1:2", 1)
    assert pool.bytes_used == 100 and pool.stats()["http://127.0.0.1:2"]["estimated_bytes"] == 19
    with pytest.raises(ProxyDataLimitError):
        pool.get_proxy()
    with pytest.raises(ProxyDataLimitError), pool.metered("http://127.0.0.1:1"):
        pass
    pool.remove_proxy("http://127.0.0.1:1")
    assert pool.bytes_used == 100                                   # paid data stays paid


@pytest.mark.parametrize("bad", [0, -5, 1.5, True, "1GB"])
def test_max_bytes_is_checked(bad):
    with pytest.raises(ConfigError):
        ProxyPoolManager([], max_bytes=bad)


# ----------------------------------------------------------------- the crawler
class Pages(Spider):
    name = "pages"
    start_urls = ["http://site.test/0"]
    concurrency = 3

    async def parse(self, response, selector):
        page = int(response.url.rsplit("/", 1)[1])
        for k in (2 * page + 1, 2 * page + 2):
            if k < 40:
                yield Request(f"http://site.test/{k}")


def states(path):
    conn = sqlite3.connect(path)
    try:
        counts = dict(conn.execute("SELECT state, COUNT(*) FROM requests GROUP BY state").fetchall())
    finally:
        conn.close()
    return counts


def pages_of(server, what=""):
    return [u for u in server.requests if not u.endswith((".txt", ".xml"))]


@pytest.mark.parametrize("robots", [False, True])
async def test_a_crawl_stops_cleanly_and_resumes(tmp_path, robots):
    path = str(tmp_path / "q.db")
    async with Server() as server:
        pool = ProxyPoolManager([server.proxy], max_bytes=5000)
        async with OmniClient(proxy_pool=pool, retries=1) as client:
            stats = await CrawlEngine(Pages(), client=client, obey_robots=robots, tier=1, queue_path=path).run()
        first = pages_of(server)
        assert stats.data_limit_reached and stats.to_dict()["data_limit_reached"] and stats.failed == 0
        per_page = pool.bytes_used / len(server.requests)
        assert len(first) <= 5000 / per_page + Pages.concurrency + 1              # no more than the pages under way
        counts = states(path)
        assert counts.get("failed") is None and counts["done"] == len(first) and counts["pending"] > 0

        server.requests.clear()
        async with OmniClient(proxy_pool=ProxyPoolManager([server.proxy]), retries=1) as client:
            stats = await CrawlEngine(Pages(), client=client, obey_robots=robots, tier=1, queue_path=path).run()
        assert not stats.data_limit_reached and states(path) == {"done": 40}
        assert sorted(first + pages_of(server)) == sorted(f"http://site.test/{i}" for i in range(40))


async def test_a_limit_already_used_up_marks_nothing_failed(tmp_path):
    """robots.txt of the site cannot be asked for any more: that is not "unreachable, crawl nothing"."""
    path = str(tmp_path / "q.db")
    pool = ProxyPoolManager(["http://127.0.0.1:1"], max_bytes=1)
    pool.record_bytes("http://127.0.0.1:1", 1)

    class Two(Pages):
        start_urls = ["http://site.test/1", "http://other.test/2"]

    async with OmniClient(proxy_pool=pool) as client:
        stats = await CrawlEngine(Two(), client=client, queue_path=path).run()
    assert stats.data_limit_reached and states(path) == {"pending": 2} and stats.robots_blocked == stats.failed == 0


async def test_interrupted_sitemap_seeding_is_done_again_on_resume(tmp_path):
    path = str(tmp_path / "q.db")
    pool = ProxyPoolManager(["http://127.0.0.1:1"], max_bytes=10)

    class Client:
        """Uses the limit up with the robots.txt request, so the sitemap cannot be read."""
        proxy_pool = pool

        def __init__(self, limited):
            self.limited, self.fetched = limited, []

        async def fetch(self, url, **kwargs):
            if self.limited:
                pool.check_limit()
                pool.record_bytes("http://127.0.0.1:1", 10)
            self.fetched.append(url)
            if url.endswith("robots.txt"):
                return FetchResult(url=url, status_code=404, html="")
            if url.endswith("sitemap.xml"):
                result = FetchResult(url=url, status_code=200, html="<urlset><url><loc>http://site.test/from-map</loc></url></urlset>")
                result._body = result.html.encode()
                return result
            return FetchResult(url=url, status_code=200, html="")

        async def close(self):
            pass

    class One(Spider):
        name = "one"
        start_urls = ["http://site.test/"]

    stats = await CrawlEngine(One(), client=Client(True), queue_path=path, start_from_sitemap=True).run()
    assert stats.data_limit_reached
    client = Client(False)
    await CrawlEngine(One(), client=client, queue_path=path, start_from_sitemap=True).run()
    assert "http://site.test/from-map" in client.fetched and states(path) == {"done": 2}


async def test_a_limit_met_while_rendering_leaves_the_page_pending(tmp_path):
    path = str(tmp_path / "q.db")

    class Client:
        async def fetch(self, url, tier=None, **kwargs):
            if tier == 2:
                raise ProxyDataLimitError("used up")
            shell = '<html><body><div id="root"></div><script src="/app.js"></script></body></html>'
            return FetchResult(url=url, status_code=200, html=shell)

        async def close(self):
            pass

    parsed = []

    class Shell(Spider):
        name = "shell"
        start_urls = ["http://site.test/"]

        async def parse(self, response, selector):
            parsed.append(response.url)
            if False:
                yield None

    stats = await CrawlEngine(Shell(), client=Client(), obey_robots=False, queue_path=path).run()
    assert parsed == [] and stats.data_limit_reached and states(path) == {"pending": 1} and stats.failed == 0


async def test_the_monitor_does_not_take_the_stop_for_a_failure_of_the_site():
    class Monitor:
        def __init__(self):
            self.seen = []

        def record_fetch(self, outcome, **kwargs):
            self.seen.append(outcome)

        def record_proxy(self, *args, **kwargs):
            pass

        def __getattr__(self, name):
            return lambda *a, **k: None

    pool = ProxyPoolManager(["http://127.0.0.1:1"], max_bytes=1)
    pool.record_bytes("http://127.0.0.1:1", 1)
    monitor = Monitor()
    async with OmniClient(proxy_pool=pool, monitor=monitor) as client:
        with pytest.raises(ProxyDataLimitError):
            await client.fetch("http://site.test/")
        with pytest.raises(ProxyDataLimitError):
            await client._one_event("http://site.test/", lambda: client.fetch("http://site.test/", tier=1))
    assert monitor.seen == []


# ----------------------------------------------------------------- httpx (an estimate)
async def test_httpx_reports_an_estimate():
    pytest.importorskip("httpx")
    async with Server() as server:
        pool = ProxyPoolManager([server.proxy])
        async with OmniClient(proxy_pool=pool, retries=0) as client:
            assert (await client.fetch("http://site.test/redirect", tier="httpx")).status_code == 200
        stats = only(pool)
        assert stats["estimated_bytes"] == stats["bytes"]
        assert 0.9 * server.total <= stats["bytes"] <= 1.1 * server.total
