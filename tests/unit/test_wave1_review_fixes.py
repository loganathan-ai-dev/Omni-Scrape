"""Regression tests for what the reviews of the proxy, client and lazy-import work found."""

import subprocess
import sys
import time

import pytest

from omniscrape.classifier.detector import needs_rendering
from omniscrape.client import OmniClient
from omniscrape.exceptions import ConfigError, NetworkError, SSLHandshakeError
from omniscrape.fetchers.pool import ProxyPoolManager
from omniscrape.fetchers.proxy import parse_proxy
from omniscrape.models import FetchResult

PROXIES = [f"http://10.0.0.{n}:8080" for n in range(1, 21)]


class Script:
    """A tier-1 fetcher that answers from ``reply(url, proxy)`` and records what it was asked."""

    tier = 1

    def __init__(self, reply):
        self.reply, self.calls = reply, []

    async def fetch(self, url, *, method="GET", proxy=None, **kw):
        self.calls.append((method, url, str(proxy)))
        answer = self.reply(url, proxy)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def close(self):
        pass


def page(url, status=200, **private):
    result = FetchResult(url=url, status_code=status, html="<html><body><h1>Hi</h1><p>words words</p></body></html>",
                         headers={"content-type": "text/html"}, latency_ms=5.0)
    for name, value in private.items():
        setattr(result, name, value)
    return result


def client(reply, pool=None, **kw):
    made = OmniClient(proxy_pool=pool, retries=kw.pop("retries", 2), retry_delay=0.0, **kw)
    script = Script(reply)

    async def get_fetcher(ref):
        return script

    made.get_fetcher = get_fetcher
    return made, script


@pytest.mark.parametrize("error", [NetworkError("Tier 1 network error: Connection was reset"),
                                   SSLHandshakeError("Tier 1 TLS failure: certificate has expired")])
async def test_a_dead_site_does_not_rest_the_whole_pool(error):
    pool = ProxyPoolManager(PROXIES)
    c, _ = client(lambda url, proxy: error if "dead" in url else page(url), pool)
    for _ in range(10):
        with pytest.raises(NetworkError):
            await c.fetch("https://dead.test/", tier=1)
    assert sum(not pool.is_healthy(p) for p in PROXIES) <= 2
    assert (await c.fetch("https://fine.test/", tier=1)).status_code == 200
    await c.close()


async def test_a_407_sent_by_the_site_through_a_tunnel_does_not_change_the_proxy():
    pool = ProxyPoolManager(PROXIES)
    c, script = client(lambda url, proxy: page(url, 407), pool)
    assert (await c.fetch("https://site.test/", tier=1)).status_code == 407
    assert len({proxy for _, _, proxy in script.calls}) == 1 and all(pool.is_healthy(p) for p in PROXIES)
    await c.close()


async def test_a_407_from_the_proxy_itself_is_still_tried_on_another_proxy():
    bad = PROXIES[0]
    pool = ProxyPoolManager(PROXIES[:3])
    c, script = client(lambda url, proxy: page(url, 407 if str(proxy) == bad else 200), pool)
    assert (await c.fetch("http://site.test/", tier=1)).status_code == 200
    assert not pool.is_healthy(bad) and len(script.calls) == 2
    await c.close()


@pytest.mark.parametrize("final", ["https://site.test/thanks", "https://site.test/form"])
async def test_a_post_answered_with_a_redirect_is_not_sent_again_after_a_429(final):
    c, script = client(lambda url, proxy: page(final, 429, _redirected=True))
    assert (await c.fetch("https://site.test/form", tier=1, method="POST", data={"a": "1"})).status_code == 429
    assert len(script.calls) == 1
    await c.close()


async def test_a_plain_429_still_repeats_a_post():
    c, script = client(lambda url, proxy: page(url, 429))
    await c.fetch("https://site.test/form", tier=1, method="POST", data={"a": "1"})
    assert len(script.calls) == 3
    await c.close()


@pytest.mark.parametrize("line", ["proxy1:8080:user:ab@cd:1234", "user:12345:1.2.3.4:8080", "user.x:12345:gw.test:8080", "1.2.3.4:8080@user:12345"])
def test_a_line_that_could_name_part_of_a_password_as_the_host_is_refused(line):
    with pytest.raises(ConfigError) as caught:
        parse_proxy(line)
    assert not any(part in str(caught.value) for part in ("ab@cd", "12345", "1234"))


@pytest.mark.parametrize("line, host", [("203.0.113.5:8080:user:p@ss:word", "203.0.113.5:8080"), ("gw.test:8080:user:pw1", "gw.test:8080"),
                                        ("user:pw@gw.test:8080", "gw.test:8080"), ("proxy1:8080:user:p@ss", "proxy1:8080")])
def test_the_usual_formats_are_still_read(line, host):
    assert host in str(parse_proxy(line))


def test_repeated_script_tags_do_not_slow_render_detection_down():
    started = time.perf_counter()
    needs_rendering("<html><body>" + "<script " * 60_000 + "</body></html>")
    assert time.perf_counter() - started < 2.0            # 480 KB took over 10 s when it was quadratic


@pytest.mark.parametrize("code", [
    "from omniscrape.parsers import Selector; import omniscrape; omniscrape.models.Product",
    "import omniscrape.classifier, omniscrape; omniscrape.fetchers.pool",
    "from omniscrape.content import *; import omniscrape.parsers as p; p.selector.Selector",
])
def test_submodules_stay_reachable_after_a_lazy_import(code):
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)


def test_a_patched_detector_does_not_stick_to_the_package(monkeypatch):
    import omniscrape.classifier as package
    from omniscrape.classifier import detector

    real = detector.PageClassifier
    with monkeypatch.context() as patch:
        patch.setattr(detector, "PageClassifier", "patched")
        assert package.PageClassifier == "patched"
    assert package.PageClassifier is real
