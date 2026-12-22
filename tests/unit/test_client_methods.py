"""Request methods and bodies in ``OmniClient``: what is cached, what is retried, which tiers may send it, raw bytes."""

import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import omniscrape.client as client_module
from omniscrape.client import OmniClient
from omniscrape.exceptions import ConfigError, NetworkError
from omniscrape.fetchers.base import BaseFetcher
from omniscrape.fetchers.pool import ProxyPoolManager
from omniscrape.fetchers.registry import create_fetcher
from omniscrape.models import FetchResult
from tests.unit.proxy_helpers import SITE, Origin, Proxy, closed_port_line

SHELL = ('<html><head><script src="/a.js"></script></head><body><div id="root"></div>' + "<!-- pad -->" * 60 + "</body></html>")
RAW = b"\x89PNG\r\n\x00\xff raw bytes \xe9"


def closed_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Scripted(BaseFetcher):
    """Raises or answers as scripted (the last entry repeats) and records each call."""

    def __init__(self, *script):
        self.script, self.calls = list(script), []

    async def fetch(self, url, **kwargs):
        self.calls.append(kwargs)
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(item, Exception):
            raise item
        status, html, headers = item
        return FetchResult(url=url, status_code=status, html=html, headers=headers)

    async def close(self):
        pass


def scripted_client(*script, **options):
    client = OmniClient(retry_delay=0.0, **options)
    fetcher = client._fetchers["http"] = Scripted(*script)
    return client, fetcher


@pytest.fixture
def server():
    """Counts what arrives. ``/status/N`` answers N; ``/redirect-to-nowhere`` answers 307 to a closed port."""
    seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def _answer(self):
            self.rfile.read(int(self.headers.get("content-length") or 0))
            seen.append(f"{self.command} {self.path}")
            status, body, extra = 200, b"<html><body>ok</body></html>", {}
            if self.path.startswith("/status/"):
                status = int(self.path.rsplit("/", 1)[1])
                extra = {"Retry-After": "0"}
            elif self.path == "/redirect-to-nowhere":
                status, extra = 307, {"Location": f"http://127.0.0.1:{closed_port()}/x"}
            elif self.path == "/bytes":
                body, extra = RAW, {"Content-Type": "application/octet-stream"}
            elif self.path.split("?")[0] == "/etag":
                if self.headers.get("if-none-match") == '"v1"':
                    status, body = 304, b""
                extra = {"ETag": '"v1"'}
            elif self.path == "/drop":
                self.close_connection = True          # processed, then no answer
                return
            self.send_response(status)
            for name, value in extra.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        do_GET = do_POST = do_PUT = do_PATCH = do_HEAD = _answer

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    httpd.seen, httpd.base = seen, f"http://127.0.0.1:{httpd.server_address[1]}"
    yield httpd
    httpd.shutdown()
    httpd.server_close()


# ------------------------------------------------------------------ 1. the response cache
async def test_only_a_get_without_a_body_is_cached(server):
    async with OmniClient(cache_responses=True, retries=0) as client:
        url = f"{server.base}/etag"
        for options in ({"method": "POST", "data": {"q": "1"}}, {"method": "POST", "json": {"q": 2}}, {"method": "HEAD"},
                        {"data": "body on a get"}):
            await client.fetch(url, tier=1, **options)
            assert client._response_cache == {}
        assert (await client.fetch(url, tier=1)).status_code == 200
        assert list(client._response_cache) == [url]
        assert (await client.fetch(url, tier=1)).html.startswith("<html>")          # a 304, answered from the cache
        posted = await client.fetch(url, tier=1, method="POST", data={"q": "3"})
        assert posted.status_code == 200 and list(client._response_cache) == [url]


async def test_query_parameters_are_part_of_the_cache_key(server):
    async with OmniClient(cache_responses=True, retries=0) as client:
        url = f"{server.base}/etag"
        await client.fetch(url, tier=1, params={"page": "1"})
        await client.fetch(url, tier=1, params={"page": "2"})
        assert len(client._response_cache) == 2


# ------------------------------------------------------------------ 2. retries
@pytest.mark.parametrize("method,sent", [("GET", 3), ("PUT", 3), ("POST", 1), ("PATCH", 1)])
async def test_a_5xx_is_retried_only_for_idempotent_methods(server, method, sent):
    async with OmniClient(retries=2, retry_delay=0.0) as client:
        result = await client.fetch(f"{server.base}/status/503", tier=1, method=method, data="x" if method != "GET" else None)
    assert result.status_code == 503 and len(server.seen) == sent


async def test_a_post_is_retried_on_429_and_when_the_caller_asks(server):
    async with OmniClient(retries=2, retry_delay=0.0) as client:
        assert (await client.fetch(f"{server.base}/status/429", tier=1, method="POST")).status_code == 429
        assert len(server.seen) == 3
        server.seen.clear()
        await client.fetch(f"{server.base}/status/500", tier=1, method="POST", retry_non_idempotent=True)
        assert len(server.seen) == 3


@pytest.mark.parametrize("fetcher", [1, "httpx"])
async def test_a_post_that_may_have_been_processed_is_not_sent_again(server, fetcher):
    if fetcher == "httpx":
        pytest.importorskip("httpx")
    for path in ("/drop", "/redirect-to-nowhere"):
        server.seen.clear()
        async with OmniClient(retries=2, retry_delay=0.0) as client:
            with pytest.raises(NetworkError):
                await client.fetch(server.base + path, tier=fetcher, method="POST", data={"q": "1"}, timeout=10)
        assert server.seen == [f"POST {path}"]
    server.seen.clear()
    async with OmniClient(retries=1, retry_delay=0.0) as client:            # a GET is still retried after either
        with pytest.raises(NetworkError):
            await client.fetch(server.base + "/redirect-to-nowhere", tier=fetcher, timeout=10)
    assert len(server.seen) == 2


@pytest.mark.parametrize("fetcher", [1, "httpx"])
async def test_a_post_that_could_not_connect_is_retried(fetcher, caplog):
    if fetcher == "httpx":
        pytest.importorskip("httpx")
    async with OmniClient(retries=2, retry_delay=0.0) as client:
        with pytest.raises(NetworkError) as caught:
            await client.fetch(f"http://127.0.0.1:{closed_port()}/", tier=fetcher, method="POST", timeout=10)
    assert caught.value.retryable
    assert sum("Retry attempt" in r.getMessage() for r in caplog.records) in (0, 2)     # 0: the logger does not propagate


@pytest.mark.parametrize("error,calls", [
    (NetworkError("curl: (7) Failed to connect to 203.0.113.5:80: Could not connect to server"), 3),
    (NetworkError("curl: (7) CONNECT tunnel failed, response 502"), 3),
    (NetworkError("net::ERR_CONNECTION_REFUSED"), 3),
    (NetworkError("curl: (28) Operation timed out after 30000 ms with 0 bytes received"), 1),
    (NetworkError("curl: (56) Recv failure: Connection reset by peer"), 1),
])
async def test_which_transport_errors_let_a_post_go_again(error, calls):
    client, fetcher = scripted_client(error, retries=2)
    with pytest.raises(NetworkError):
        await client.fetch("https://shop.test/order", tier=1, method="POST")
    assert len(fetcher.calls) == calls and "retry_non_idempotent" not in fetcher.calls[0]


async def test_a_post_moves_to_another_proxy_when_the_first_never_passed_it_on():
    origin = Origin(pages=1)
    good = Proxy(origin.port)
    pool = ProxyPoolManager([closed_port_line(), good.line])
    try:
        async with OmniClient(proxy_pool=pool, retries=0) as client:
            result = await client.fetch(f"{SITE}/", tier=1, method="POST")
        assert result.status_code == 501 and len(good.served) == 1        # the local origin has no POST: it answered
    finally:
        good.close()
        origin.close()


# ------------------------------------------------------------------ 3. browser tiers
@pytest.mark.parametrize("tier", [2, 3])
@pytest.mark.parametrize("method", ["POST", "HEAD"])
async def test_the_browser_tiers_refuse_anything_but_get(tier, method):
    async with OmniClient(retries=2) as client:
        with pytest.raises(ConfigError, match="only do GET"):
            await client.fetch("https://shop.test/p", tier=tier, method=method)
        assert (await client.get_fetcher(tier))._browser is None          # refused before a browser was started
    with pytest.raises(ConfigError, match="only do GET"):
        await create_fetcher(tier).fetch("https://shop.test/p", method=method)


async def test_a_post_is_never_escalated_to_the_browser():
    client, fetcher = scripted_client((200, SHELL, {"content-type": "text/html"}), retries=0)
    browser = client._fetchers["browser"] = Scripted((200, "<html>rendered</html>", {}))
    result = await client.fetch("https://spa.test/", method="POST", data={"a": "1"})
    assert result.html == SHELL and browser.calls == []
    assert (await client.scrape("https://spa.test/", method="POST")).status_code == 200 and browser.calls == []
    assert (await client.fetch("https://spa.test/")).html == "<html>rendered</html>"        # a GET still is


def test_names_the_crawler_relies_on():
    client = OmniClient()
    assert callable(client._refetch_rendered) and client._rate_limiter is not None
    assert callable(client_module._browser_unavailable)


# ------------------------------------------------------------------ 4. raw bytes
@pytest.mark.parametrize("fetcher", [1, "httpx"])
async def test_keep_body_keeps_the_raw_bytes_only_when_asked(server, fetcher):
    if fetcher == "httpx":
        pytest.importorskip("httpx")
    async with OmniClient(retries=0) as client:
        kept = await client.fetch(f"{server.base}/bytes", tier=fetcher, keep_body=True)
        plain = await client.fetch(f"{server.base}/bytes", tier=fetcher)
    assert kept._body == RAW and getattr(plain, "_body", None) is None
    assert "_body" not in kept.model_dump() and "raw bytes" not in str(getattr(plain, "__dict__", {}).get("_body"))


async def test_keep_body_is_not_answered_from_a_cached_page_without_the_bytes(server):
    async with OmniClient(cache_responses=True, retries=0) as client:
        await client.fetch(f"{server.base}/etag", tier=1)
        kept = await client.fetch(f"{server.base}/etag", tier=1, keep_body=True)
        again = await client.fetch(f"{server.base}/etag", tier=1, keep_body=True)
    assert kept._body == again._body == b"<html><body>ok</body></html>"


async def test_other_fetchers_ignore_keep_body():
    client, fetcher = scripted_client((200, "<html>ok</html>", {}), retries=0)
    result = await client.fetch("https://shop.test/p", tier=1, keep_body=True)
    assert result.status_code == 200 and getattr(result, "_body", None) is None
