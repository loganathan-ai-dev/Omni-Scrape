"""Phase 2 of the bot-defense work: the retry guard, proxy pinning, no block-triggered stealth escalation, per-domain request
limits, block-aware crawling and the circuit breaker. Everything is offline: scripted fetchers, a fake clock, sleeps replaced."""

import asyncio
import json
import logging
import time

import pytest
from click.testing import CliRunner

from omniscrape.classifier import strategies
from omniscrape.classifier.detector import FetchedVerdict, seal_fetched
from omniscrape.classifier.strategies import EscalationStrategy, detected_block
from omniscrape.cli.main import cli
from omniscrape.client import OmniClient, _is_plain_rate_limit
from omniscrape.crawler import CrawlEngine, Request, Spider
from omniscrape.crawler.throttle import DomainRateLimiter
from omniscrape.exceptions import CircuitBreakerOpenError, ConfigError, NetworkError, RateLimitError, ServerError
from omniscrape.fetchers.base import BaseFetcher
from omniscrape.fetchers.pool import ProxyPoolManager
from omniscrape.models import DefenseSystem, FetchResult, PageClassification, PageType
from omniscrape.resilience.circuit_breaker import CircuitBreaker
from omniscrape.resilience.retry import with_retry
from tests.unit.test_client_and_fetch import CONTENT_HTML, ScriptedFetcher, install

HTML = {"content-type": "text/html; charset=utf-8"}
CF_CHALLENGE = {"cf-mitigated": "challenge", "server": "cloudflare"}
KASADA_429 = ('<html><body><script>window.KPSDK={};</script><script src="/7a1b2c3d-4e5f-6071-8293-a4b5c6d7e8f9/'
              '0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0/ips.js?x=1" async></script></body></html>')
PLAIN_429 = "<html><head><title>429</title></head><body><h1>Too Many Requests</h1></body></html>"
SHELL = ('<html><head><script src="/a.js"></script></head><body><div id="root"></div>' + "<!-- pad -->" * 60 + "</body></html>")
RENDERED = "<html><body><h1>Rendered</h1>" + "<p>Rendered product paragraph with enough words to count.</p>" * 20 + "</body></html>"


@pytest.fixture
def waits(monkeypatch):
    """The retry loop's sleep replaced by a recorder: the seconds each retry would have waited."""
    recorded: list[float] = []

    async def fake_sleep(seconds):
        recorded.append(round(seconds, 3))

    from types import SimpleNamespace

    import omniscrape.resilience.retry as retry_mod

    monkeypatch.setattr(retry_mod, "asyncio", SimpleNamespace(sleep=fake_sleep))     # only the retry loop's sleep
    return recorded


class CustomFetcher(BaseFetcher):
    """A third-party fetcher: it never fills ``defense_detected`` (it stays ``NONE``) and is not a diagnosed built-in."""

    tier = 1

    def __init__(self, script, tier=1, calls=None):
        self.script, self.tier = list(script), tier
        self.calls = calls if calls is not None else []

    async def fetch(self, url, **kwargs):
        self.calls.append({"url": url, "tier": self.tier, **kwargs})
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(item, Exception):
            raise item
        status, html, headers = item
        return FetchResult(url=url, status_code=status, html=html, headers=headers, fetcher_tier=self.tier)

    async def close(self):
        return None


def make_client(**kw) -> OmniClient:
    kw.setdefault("retries", 2)
    kw.setdefault("retry_delay", 1.0)
    return OmniClient(**kw)


# ------------------------------------------------------------------------------------------------ 4.1 the retry guard
@pytest.mark.parametrize("status,headers,body", [
    (429, HTML, KASADA_429),                    # Kasada's ips.js served with a 429
    (503, CF_CHALLENGE, ""),                    # a Cloudflare challenge served with a 503
    (429, {**HTML, "x-datadome": "protected"}, '<iframe src="https://geo.captcha-delivery.com/captcha/?cid=1"></iframe>'),
])
async def test_a_recognised_challenge_is_never_retried_even_from_a_custom_fetcher(status, headers, body, waits):
    fetcher = CustomFetcher([(status, body, headers)])
    assert FetchResult(url="u", status_code=status, html=body, headers=headers).defense_detected == DefenseSystem.NONE
    client = make_client()
    install(client, t1=fetcher)
    res = await client.fetch("https://shop.test/a")
    assert len(fetcher.calls) == 1 and res.status_code == status and waits == []


async def test_the_floor_also_covers_a_challenge_served_with_a_200_and_a_challenge_reported_only_by_defense_detected(waits):
    client = make_client()
    fetcher = CustomFetcher([(200, "<html><body>ok</body></html>", CF_CHALLENGE)])
    install(client, t1=fetcher)
    assert (await client.fetch("https://shop.test/a")).status_code == 200 and len(fetcher.calls) == 1
    # a built-in style result that names a defense the rules cannot see (the fetcher said so): still a block, still not retried
    scripted = ScriptedFetcher([(503, "<html>nope</html>", {})])
    original = scripted.fetch

    async def reports_akamai(url, **kw):
        return (await original(url, **kw)).model_copy(update={"defense_detected": DefenseSystem.AKAMAI})

    scripted.fetch = reports_akamai
    client = make_client()
    install(client, t1=scripted)
    await client.fetch("https://shop.test/b")
    assert len(scripted.calls) == 1 and waits == []


async def test_a_plain_429_is_retried_with_the_retry_after_it_sent(waits):
    fetcher = CustomFetcher([(429, PLAIN_429, {**HTML, "Retry-After": "7"})])
    client = make_client()
    install(client, t1=fetcher)
    res = await client.fetch("https://shop.test/a")
    assert len(fetcher.calls) == 3 and res.status_code == 429
    assert waits == [7.0, 7.0]


async def test_retry_after_is_capped_at_60_seconds_and_an_http_date_is_read(waits):
    client = make_client(retries=1)
    install(client, t1=CustomFetcher([(429, PLAIN_429, {"retry-after": "3600"})]))
    await client.fetch("https://shop.test/a")
    assert waits == [60.0]
    waits.clear()
    client = make_client(retries=1)
    install(client, t1=CustomFetcher([(429, PLAIN_429, {"retry-after": "Wed, 21 Oct 2015 07:28:00 GMT"})]))   # a date in the past: no wait
    await client.fetch("https://shop.test/a")
    assert len(waits) == 1 and waits[0] <= 1.2


@pytest.mark.parametrize("status", [500, 502, 503, 504])
async def test_a_plain_5xx_is_retried_with_exponential_backoff(status, waits):
    fetcher = CustomFetcher([(status, "<html><body>try later</body></html>", {})])
    client = make_client()
    install(client, t1=fetcher)
    res = await client.fetch("https://shop.test/a")
    assert len(fetcher.calls) == 3 and res.status_code == status
    assert 0.8 <= waits[0] <= 1.2 and 1.6 <= waits[1] <= 2.4            # 1 s then 2 s, with jitter


async def test_a_5xx_honours_retry_after_too(waits):
    fetcher = CustomFetcher([(503, "<html><body>maintenance</body></html>", {"retry-after": "5"})])
    client = make_client()
    install(client, t1=fetcher)
    await client.fetch("https://shop.test/a")
    assert len(fetcher.calls) == 3 and waits == [5.0, 5.0]


async def test_a_cloudflare_1015_page_is_retried_and_a_vendor_rate_limit_is_not_a_block_for_the_guard(waits):
    headers = {"server": "cloudflare", "content-type": "text/plain", "retry-after": "30"}
    fetcher = CustomFetcher([(429, "error code: 1015", headers)])
    client = make_client()
    install(client, t1=fetcher)
    await client.fetch("https://shop.test/a")
    assert len(fetcher.calls) == 3 and waits == [30.0, 30.0]


@pytest.mark.parametrize("status,body", [
    (403, "<html><body>no</body></html>"),
    (999, "<html><body>no</body></html>"),
    (401, "<html><body>log in</body></html>"),
    (404, "<html><body>gone</body></html>"),
])
async def test_a_bare_403_999_401_or_404_is_not_retried(status, body, waits):
    fetcher = CustomFetcher([(status, body, HTML)])
    client = make_client()
    install(client, t1=fetcher)
    res = await client.fetch("https://shop.test/a")
    assert len(fetcher.calls) == 1 and res.status_code == status and waits == []


def test_server_error_carries_retry_after_and_stays_compatible():
    assert ServerError("m").retry_after is None and ServerError("m", status_code=502).status_code == 502
    err = ServerError("m", 503, retry_after=4.0)
    assert (err.status_code, err.retry_after) == (503, 4.0)
    assert ServerError("m", 500, {"k": 1}).details == {"k": 1}            # the old positional ``details`` still works
    assert RateLimitError("m", retry_after=3).retry_after == 3


async def test_with_retry_honours_a_server_error_retry_after(waits):
    attempts = []

    async def op():
        attempts.append(1)
        if len(attempts) == 1:
            raise ServerError("busy", 503, retry_after=4)
        return "ok"

    assert await with_retry(op, max_retries=2, initial_delay=0.001) == "ok" and waits == [4.0]


def test_is_plain_rate_limit_delegates_to_the_assessment():
    plain = FetchResult(url="u", status_code=429, html=PLAIN_429, headers=HTML)
    kasada = FetchResult(url="u", status_code=429, html=KASADA_429, headers=HTML)
    cf1015 = FetchResult(url="u", status_code=429, html="error code: 1015", headers={"server": "cloudflare", "content-type": "text/plain"})
    assert _is_plain_rate_limit(plain) and _is_plain_rate_limit(cf1015) and not _is_plain_rate_limit(kasada)


async def test_the_clean_success_path_skips_the_assessment(monkeypatch):
    import omniscrape.client as client_module

    calls = []
    real = client_module.assess_result
    monkeypatch.setattr(client_module, "assess_result", lambda res: calls.append(1) or real(res))

    class Diagnosing(CustomFetcher):
        async def fetch(self, url, **kw):
            res = await super().fetch(url, **kw)
            seal_fetched(res, FetchedVerdict(DefenseSystem.NONE, None, None, None))   # what the built-in fetchers do for a clean page
            return res

    client = make_client(retries=0)
    install(client, t1=Diagnosing([(200, CONTENT_HTML, HTML)]))
    await client.fetch("https://shop.test/a")
    assert calls == []
    install(client, t1=CustomFetcher([(200, CONTENT_HTML, HTML)]))            # a custom fetcher's result is assessed
    await client.fetch("https://shop.test/b")
    assert calls == [1]


# ------------------------------------------------------------------------------------------------ 4.2 proxy pinning
def _calls_proxies(fetcher):
    return [c["proxy"] for c in fetcher.calls]


@pytest.mark.parametrize("status,headers", [(429, {"retry-after": "0"}), (503, {}), (502, {})])
async def test_the_same_proxy_serves_every_retry_after_an_http_429_or_5xx(status, headers, waits):
    pool = ProxyPoolManager(["http://p1:1", "http://p2:2", "http://p3:3"])
    fetcher = CustomFetcher([(status, "<html><body>slow down</body></html>", headers), (status, "<html><body>slow down</body></html>", headers),
                             (200, CONTENT_HTML, HTML)])
    client = make_client(proxy_pool=pool)
    install(client, t1=fetcher)
    res = await client.fetch("https://shop.test/a")
    assert res.status_code == 200 and _calls_proxies(fetcher) == ["http://p1:1"] * 3
    await client.fetch("https://shop.test/b")                              # the next fetch() draws from the pool again
    assert _calls_proxies(fetcher)[-1] != "http://p1:1"


async def test_a_new_proxy_is_taken_only_after_a_network_error_and_then_kept(waits):
    pool = ProxyPoolManager(["http://p1:1", "http://p2:2", "http://p3:3"])
    fetcher = CustomFetcher([NetworkError("proxy refused"), (503, "<html><body>busy</body></html>", {"retry-after": "0"}),
                             (503, "<html><body>busy</body></html>", {"retry-after": "0"}), (200, CONTENT_HTML, HTML)])
    client = make_client(proxy_pool=pool, retries=3)
    install(client, t1=fetcher)
    res = await client.fetch("https://shop.test/a")
    assert res.status_code == 200
    assert _calls_proxies(fetcher) == ["http://p1:1", "http://p2:2", "http://p2:2", "http://p2:2"]      # p3 never used: only the network error rotated
    assert pool.stats()["http://p1:1"]["fail"] == 1


async def test_an_explicit_proxy_is_never_replaced_even_after_a_network_error(waits):
    fetcher = CustomFetcher([NetworkError("down"), (200, CONTENT_HTML, HTML)])
    client = make_client(proxy="http://own:1", proxy_pool=ProxyPoolManager(["http://p1:1", "http://p2:2"]))
    install(client, t1=fetcher)
    await client.fetch("https://shop.test/a")
    assert _calls_proxies(fetcher) == ["http://own:1", "http://own:1"]


async def test_one_proxy_serves_http_retries_and_the_escalation_to_the_next_tier(waits):
    pool = ProxyPoolManager(["http://p1:1", "http://p2:2", "http://p3:3"])
    t1 = CustomFetcher([(503, "<html><body>busy</body></html>", {"retry-after": "0"}), (200, SHELL, HTML)])
    t2 = CustomFetcher([(200, RENDERED, HTML)], tier=2)
    client = make_client(proxy_pool=pool)
    install(client, t1=t1, t2=t2)
    res = await client.fetch("https://shop.test/a")
    assert res.fetcher_tier == 2
    assert _calls_proxies(t1) == ["http://p1:1", "http://p1:1"] and _calls_proxies(t2) == ["http://p1:1"]


async def test_the_scrape_auto_render_refetch_reuses_the_proxy_of_a_retried_first_fetch(waits, monkeypatch):
    monkeypatch.setattr(EscalationStrategy, "next_tier", staticmethod(lambda result, allow_stealth=False: None))   # only scrape() renders
    pool = ProxyPoolManager(["http://p1:1", "http://p2:2"])
    t1 = CustomFetcher([(429, PLAIN_429, {"retry-after": "0"}), (200, SHELL, HTML)])
    t2 = CustomFetcher([(200, RENDERED, HTML)], tier=2)
    client = make_client(proxy_pool=pool)
    install(client, t1=t1, t2=t2)
    res = await client.scrape("https://shop.test/a")
    assert res.fetcher_tier == 2
    assert _calls_proxies(t1) == ["http://p1:1"] * 2 and _calls_proxies(t2) == ["http://p1:1"]


# ------------------------------------------------------------------------------------------------ 4.3 no stealth escalation
BLOCKS = [
    (403, '<iframe src="https://geo.captcha-delivery.com/captcha/?cid=1"></iframe>', {"x-datadome": "protected"}),
    (200, "<html><body>ok</body></html>", CF_CHALLENGE),
    (403, "<html><body>no</body></html>", {}),
    (503, "<html><body>x</body></html>", CF_CHALLENGE),
]


@pytest.mark.parametrize("status,body,headers", BLOCKS)
async def test_no_tier_3_request_is_made_for_a_blocked_page_even_with_allow_stealth(status, body, headers, waits):
    for client in (make_client(allow_stealth=True), make_client()):
        t1 = ScriptedFetcher([(status, body, headers)])
        t3 = ScriptedFetcher([(200, CONTENT_HTML, {})], tier=3)
        install(client, t1=t1, t3=t3)
        res = await client.fetch("https://shop.test/a", allow_stealth=True)
        assert res.fetcher_tier == 1 and res.status_code == status and len(t3.calls) == 0
        assert (await client.scrape("https://shop.test/b", allow_stealth=True)).fetcher_tier == 1 and len(t3.calls) == 0
    explicit = make_client()
    t3 = ScriptedFetcher([(200, CONTENT_HTML, {})], tier=3)
    install(explicit, t1=ScriptedFetcher([(status, body, headers)]), t3=t3)
    assert (await explicit.fetch("https://shop.test/a", tier=3)).fetcher_tier == 3 and len(t3.calls) == 1      # an explicit tier 3 works


def test_the_escalation_strategy_never_picks_the_stealth_tier_but_still_renders_javascript():
    blocked = FetchResult(url="u", status_code=403, html="<html>no</html>", fetcher_tier=1)
    challenge = FetchResult(url="u", status_code=200, html="<html>ok</html>", headers=CF_CHALLENGE, fetcher_tier=1,
                            defense_detected=DefenseSystem.CLOUDFLARE)
    for result in (blocked, challenge):
        for flag in (False, True):
            assert EscalationStrategy.next_tier(result, allow_stealth=flag) is None
            assert EscalationStrategy.should_escalate(result, allow_stealth=flag) is None
    spa = FetchResult(url="u", status_code=200, html=SHELL, fetcher_tier=1)
    assert EscalationStrategy.next_tier(spa) == 2 and EscalationStrategy.should_escalate(spa, allow_stealth=True) == "DynamicFetcher"
    anti_bot = PageClassification(url="https://x.test/", page_type=PageType.ANTI_BOT)
    assert EscalationStrategy.initial_tier(anti_bot, allow_stealth=True) == 1 and EscalationStrategy.initial_tier(anti_bot) == 1
    assert EscalationStrategy.initial_tier(PageClassification(url="https://x.test/", page_type=PageType.DYNAMIC_SPA)) == 2


def test_allow_stealth_true_logs_one_deprecation_line_per_process(caplog, capsys, monkeypatch):
    monkeypatch.setattr(strategies, "_warned_allow_stealth", False)
    with caplog.at_level(logging.WARNING, logger="omniscrape.classifier.strategies"):
        OmniClient(allow_stealth=True)
        OmniClient(allow_stealth=True)
        EscalationStrategy.next_tier(FetchResult(url="u", status_code=200, html=CONTENT_HTML), allow_stealth=True)
        OmniClient(allow_stealth=False)
    lines = [r.getMessage() for r in caplog.records if "allow_stealth is deprecated" in r.getMessage()]
    assert len(lines) == 1 and "tier=3" in lines[0] and "allow_stealth=True" not in lines[0]
    assert capsys.readouterr().out == ""


def test_the_block_log_no_longer_tells_people_to_pass_allow_stealth(caplog):
    blocked = FetchResult(url="https://x.test/", status_code=403, html="<html>no</html>", fetcher_tier=1)
    with caplog.at_level(logging.INFO, logger="omniscrape.classifier.strategies"):
        EscalationStrategy.next_tier(blocked)
    assert "Access restricted" in caplog.text and "allow_stealth" not in caplog.text


def _install_cli_fetchers(monkeypatch, t1, t3):
    import omniscrape.client as client_module

    monkeypatch.setattr(client_module, "create_fetcher", lambda name, **options: {"http": t1, "stealth": t3}[name])


def test_the_deprecated_stealth_flag_prints_a_note_on_stderr_and_makes_no_tier_3_request(monkeypatch):
    t1 = ScriptedFetcher([(403, "<html><body>no</body></html>", {})])
    t3 = ScriptedFetcher([(200, CONTENT_HTML, {})], tier=3)
    _install_cli_fetchers(monkeypatch, t1, t3)
    try:
        runner = CliRunner(mix_stderr=False)
    except TypeError:
        runner = CliRunner()
    result = runner.invoke(cli, ["get", "https://shop.test/a", "--stealth", "-f", "json", "--timeout", "5"])
    assert len(t3.calls) == 0 and len(t1.calls) >= 1
    assert "--stealth is deprecated" in result.stderr and "--tier 3" in result.stderr
    assert "deprecated" not in result.stdout
    json.loads(result.stdout)                       # stdout stays one clean JSON document


def test_the_cli_help_documents_the_deprecation_and_the_new_crawl_flags():
    runner = CliRunner()
    assert "Deprecated" in runner.invoke(cli, ["get", "--help"]).output
    crawl_help = runner.invoke(cli, ["crawl", "--help"]).output
    assert "--requests-per-minute" in crawl_help and "--block-pause" in crawl_help
    assert runner.invoke(cli, ["crawl", "https://x.test/", "--requests-per-minute", "0"]).exit_code == 2
    assert runner.invoke(cli, ["crawl", "https://x.test/", "--block-pause", "61"]).exit_code == 2


def test_the_crawl_command_passes_the_new_flags_to_the_engine(monkeypatch, tmp_path):
    import omniscrape.crawler as crawler_module

    seen = {}

    class FakeEngine:
        def __init__(self, spider, **kw):
            seen.update(kw)

        async def run(self):
            from omniscrape.crawler.engine import CrawlStats

            return CrawlStats()

    monkeypatch.setattr(crawler_module, "CrawlEngine", FakeEngine)
    result = CliRunner().invoke(cli, ["crawl", "https://x.test/", "--requests-per-minute", "12", "--block-pause", "5",
                                      "-o", str(tmp_path / "out.jsonl")])
    assert result.exit_code == 0, result.output
    assert seen["requests_per_minute"] == 12 and seen["block_pause_s"] == 5.0
    seen.clear()
    CliRunner().invoke(cli, ["crawl", "https://x.test/", "-o", str(tmp_path / "out2.jsonl")])
    assert seen["requests_per_minute"] is None and seen["block_pause_s"] == 30.0


def test_the_mcp_blocked_message_recommends_a_legitimate_action_and_never_allow_stealth():
    from omniscrape.mcp.server import _blocked_message

    challenge = FetchResult(url="https://x.test/", status_code=403, html="", headers=CF_CHALLENGE, fetcher_tier=1,
                            defense_detected=DefenseSystem.CLOUDFLARE, block_reason="cloudflare challenge: cf-mitigated")
    message = _blocked_message(challenge, "https://x.test/")
    assert message and message.startswith("Error: https://x.test/ returned HTTP 403 (anti-bot: cloudflare).")
    assert "Reason: cloudflare challenge: cf-mitigated." in message
    assert "Recommended: use_recorded_session (alternatives: use_official_api, contact_site_owner, use_licensed_provider)." in message
    assert "allow_stealth" not in message and "Retry with" not in message
    assert _blocked_message(challenge, "https://x.test/", stealth_hint=False) == message          # the parameter is ignored
    bare = FetchResult(url="https://x.test/", status_code=403, html="<html>no</html>", fetcher_tier=1)
    assert "Recommended: contact_site_owner" in (_blocked_message(bare, "https://x.test/") or "")
    assert _blocked_message(FetchResult(url="u", status_code=200, html=CONTENT_HTML), "u") is None


# ------------------------------------------------------------------------------------------------ 4.4 per-domain request limits
class FakeClock:
    def __init__(self):
        self.t = 1000.0
        self.slept: list[float] = []

    def now(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.slept.append(round(seconds, 3))
        self.t += seconds
        await asyncio.sleep(0)


def limiter(rpm, clock=None) -> tuple[DomainRateLimiter, FakeClock]:
    clock = clock or FakeClock()
    return DomainRateLimiter(rpm, clock=clock.now, sleep=clock.sleep), clock


async def test_the_limiter_lets_n_requests_through_then_waits_for_the_oldest_to_age_out():
    lim, clock = limiter(2)
    await lim.acquire("shop.test")
    clock.t += 10
    await lim.acquire("shop.test")
    assert clock.slept == []
    await lim.acquire("shop.test")                       # the window holds two starts (t=0 and t=10): wait until t=0 is 60 s old
    assert clock.slept == [50.0] and clock.t == 1060.0
    await lim.acquire("shop.test")                       # now t=10 is the oldest (its 60 s end at 1070)
    assert clock.slept == [50.0, 10.0]


async def test_the_limiter_window_slides_and_old_starts_are_forgotten():
    lim, clock = limiter(1)
    await lim.acquire("a.test")
    clock.t += 61
    await lim.acquire("a.test")
    assert clock.slept == []


async def test_the_limiter_is_per_domain_and_normalises_hostnames():
    lim, clock = limiter(1)
    await lim.acquire("a.test")
    await lim.acquire("b.test")                          # another domain: not delayed
    assert clock.slept == []
    await lim.acquire("A.TEST:8443")                     # the same host as a.test (case, port)
    await lim.acquire("https://a.test/path?q=1")         # and a URL
    assert clock.slept == [60.0, 60.0]


async def test_the_limiter_serves_waiters_first_in_first_out():
    lim, clock = limiter(1)
    order: list[int] = []

    async def worker(i):
        await lim.acquire("a.test")
        order.append(i)

    await asyncio.gather(*(worker(i) for i in range(4)))
    assert order == [0, 1, 2, 3] and clock.slept == [60.0, 60.0, 60.0]


@pytest.mark.parametrize("bad", [0, -1, 1.5, "5", True, float("nan")])
def test_the_limiter_rejects_a_value_that_is_not_an_integer_of_at_least_1(bad):
    with pytest.raises(ConfigError):
        DomainRateLimiter(bad)
    with pytest.raises(ConfigError):
        OmniClient(requests_per_minute=bad)


async def test_no_limit_is_a_no_op():
    lim, clock = limiter(None)
    assert not lim.enabled
    for _ in range(500):
        await lim.acquire("a.test")
    assert clock.slept == []
    assert DomainRateLimiter(1).enabled and OmniClient().requests_per_minute is None


class SpyLimiter(DomainRateLimiter):
    def __init__(self, rpm, clock):
        super().__init__(rpm, clock=clock.now, sleep=clock.sleep)
        self.acquired: list[str] = []

    async def acquire(self, domain):
        self.acquired.append(domain)
        await super().acquire(domain)


def limited_client(rpm=2, **kw):
    clock = FakeClock()
    client = make_client(requests_per_minute=rpm, **kw)
    spy = SpyLimiter(rpm, clock)
    client._rate_limiter = spy
    return client, spy, clock


async def test_a_logical_fetch_takes_one_permit_however_many_retries_and_tiers_it_makes(waits):
    client, spy, clock = limited_client(5)
    t1 = CustomFetcher([(429, PLAIN_429, {"retry-after": "0"}), (503, "<html>busy</html>", {}), (200, SHELL, HTML)])
    t2 = CustomFetcher([(200, RENDERED, HTML)], tier=2)
    install(client, t1=t1, t2=t2)
    res = await client.fetch("https://shop.test/a")
    assert res.fetcher_tier == 2 and len(t1.calls) == 3 and len(t2.calls) == 1
    assert spy.acquired == ["shop.test"]


async def test_the_scrape_auto_render_refetch_shares_the_permit_of_its_fetch(monkeypatch):
    monkeypatch.setattr(EscalationStrategy, "next_tier", staticmethod(lambda result, allow_stealth=False: None))
    client, spy, clock = limited_client(5)
    t1, t2 = CustomFetcher([(200, SHELL, HTML)]), CustomFetcher([(200, RENDERED, HTML)], tier=2)
    install(client, t1=t1, t2=t2)
    res = await client.scrape("https://shop.test/a")
    assert res.fetcher_tier == 2 and len(t2.calls) == 1 and spy.acquired == ["shop.test"]


async def test_fetch_many_scrape_many_and_iter_fetch_are_paced_per_domain():
    client, spy, clock = limited_client(2)
    install(client, t1=CustomFetcher([(200, CONTENT_HTML, HTML)]))
    urls = [f"https://shop.test/{i}" for i in range(3)] + ["https://other.test/x"]
    await client.fetch_many(urls, concurrency=1)
    assert sorted(spy.acquired) == sorted(["shop.test"] * 3 + ["other.test"])
    assert clock.slept == [60.0]                         # only the third shop.test request waited; other.test did not
    clock.slept.clear()
    spy.acquired.clear()
    await client.scrape_many(["https://third.test/1", "https://third.test/2", "https://third.test/3"], concurrency=1)
    assert clock.slept == [60.0] and spy.acquired == ["third.test"] * 3
    got = [u async for u, _ in client.iter_fetch(["https://fourth.test/1"])]
    assert got == ["https://fourth.test/1"] and spy.acquired[-1] == "fourth.test"


async def test_robots_and_sitemap_fetches_go_through_the_limiter():
    from omniscrape.crawler.robots import RobotsCache
    from omniscrape.crawler.sitemap import sitemap_urls

    client, spy, clock = limited_client(10)
    install(client, t1=CustomFetcher([(200, "User-agent: *\nDisallow:\n", {"content-type": "text/plain"})]))
    await RobotsCache(client, "omniscrape").rules_for("https://shop.test/page")
    await sitemap_urls(client, "https://shop.test/sitemap.xml", limit=5)
    assert spy.acquired == ["shop.test", "shop.test"]


async def test_the_limited_client_does_not_limit_when_unset():
    client = make_client()
    install(client, t1=CustomFetcher([(200, CONTENT_HTML, HTML)]))
    assert not client._rate_limiter.enabled
    await client.fetch_many([f"https://shop.test/{i}" for i in range(5)])


async def test_a_crawl_engine_passes_requests_per_minute_to_its_own_client_only(monkeypatch):
    import omniscrape.client as client_module

    monkeypatch.setattr(client_module, "create_fetcher", lambda name, **options: ScriptedFetcher([(200, CONTENT_HTML, HTML)]))

    class One(Spider):
        name = "rpm"
        start_urls = ["https://shop.test/"]

        async def parse(self, response, selector):
            yield {"ok": 1}

    engine = CrawlEngine(One(), obey_robots=False, requests_per_minute=7, concurrency=1)
    await engine.run()
    assert engine.client.requests_per_minute == 7 and engine.client._rate_limiter.requests_per_minute == 7
    injected = OmniClient(retries=0)
    engine = CrawlEngine(One(), client=injected, obey_robots=False, requests_per_minute=7, concurrency=1)
    await engine.run()
    assert engine.client is injected and injected.requests_per_minute is None            # the caller's client is the caller's business
    with pytest.raises(ConfigError):
        CrawlEngine(One(), requests_per_minute=0)


async def test_the_limiter_and_the_crawl_delay_waits_do_not_add_up():
    """Whichever wait is longer wins: the limiter measures from the earlier request starts, so the throttle's delay counts."""
    import time

    from omniscrape.crawler.throttle import DomainThrottle

    lim = DomainRateLimiter(1)
    lim.WINDOW_S = 1.0                                   # a 1 s window instead of 60 s, on this instance
    throttle = DomainThrottle(per_domain_concurrency=1, download_delay=0.9)

    async def one():
        await throttle.acquire("a.test")
        try:
            await lim.acquire("a.test")
        finally:
            throttle.release("a.test")

    t0 = time.monotonic()
    await one()
    await one()
    assert 0.95 <= time.monotonic() - t0 < 1.75          # about 1 s (the longer), not 1.9 s (the sum); wide for slow CI machines


# ------------------------------------------------------------------------------------------------ 4.5 block-aware crawling
def result_of(status, body="<html><body>x</body></html>", headers=None, **kw):
    return FetchResult(url="https://x.test/", status_code=status, html=body, headers=headers or {}, **kw)


@pytest.mark.parametrize("status,body,headers,expected", [
    (429, PLAIN_429, HTML, False),                                         # a plain 429
    (503, "<html><body>maintenance</body></html>", HTML, False),           # a bare 503
    (403, "<html><body>no</body></html>", HTML, True),                     # a bare 403
    (999, "<html><body>no</body></html>", HTML, True),
    (200, "<html><body>ok</body></html>", CF_CHALLENGE, True),             # a recognised challenge served with a 200
    (429, "error code: 1015", {"server": "cloudflare", "content-type": "text/plain"}, False),     # a vendor's rate limit page
    (200, CONTENT_HTML, HTML, False),
    (401, "<html><body>log in</body></html>", HTML, False),
    (404, "<html><body>gone</body></html>", HTML, False),
    (429, KASADA_429, HTML, True),                                         # a recognised challenge on a 429
])
def test_detected_block_follows_the_assessment_but_excludes_rate_limits(status, body, headers, expected):
    assert detected_block(result_of(status, body, headers)) is expected


def test_detected_block_skips_the_assessment_for_a_diagnosed_clean_page(monkeypatch):
    monkeypatch.setattr(strategies, "assess_result", lambda r: (_ for _ in ()).throw(AssertionError("assessed")))
    res = result_of(200, CONTENT_HTML, HTML)
    seal_fetched(res, FetchedVerdict(DefenseSystem.NONE, None, None, None))
    assert detected_block(res) is False


@pytest.mark.parametrize("bad", [-1, 61, 60.5, True, "30", None, float("nan"), float("inf")])
def test_block_pause_s_is_validated(bad):
    class One(Spider):
        name = "bp"

    with pytest.raises(ConfigError, match="block_pause_s"):
        CrawlEngine(One(), block_pause_s=bad)


def test_block_pause_s_accepts_zero_the_default_and_the_maximum():
    class One(Spider):
        name = "bp"

    assert CrawlEngine(One()).block_pause_s == 30.0
    assert CrawlEngine(One(), block_pause_s=0).block_pause_s == 0.0
    assert CrawlEngine(One(), block_pause_s=60).block_pause_s == 60.0 and CrawlEngine(One(), block_pause_s=1.5).block_pause_s == 1.5


class Quiet(Spider):
    name = "quiet"
    start_urls = ["https://shop.test/start"]

    def __init__(self):
        self.parsed: list[str] = []

    async def parse(self, response, selector):
        self.parsed.append(response.url)
        yield {"parsed": response.url}


class Recorder(Spider):
    name = "rec"
    start_urls = ["https://shop.test/start"]

    def __init__(self):
        self.parsed: list[str] = []

    async def parse(self, response, selector):
        self.parsed.append(response.url)
        yield {"parsed": response.url}
        yield Request("https://shop.test/next")


BLOCKED_PAGE_LINKS = '<html><body><a href="/next">next</a><a href="/other">other</a></body></html>'


def crawl_engine(script, spider=None, **kw):
    spider = spider or Recorder()
    client = OmniClient(retries=0)
    fetcher = ScriptedFetcher(script)
    install(client, t1=fetcher)
    engine = CrawlEngine(spider, client=client, obey_robots=False, concurrency=1, **kw)
    events: list[tuple] = []
    pause, release = engine.throttle.pause, engine.throttle.release
    engine.throttle.pause = lambda domain, seconds: (events.append(("pause", domain, seconds)), pause(domain, seconds))[1]
    engine.throttle.release = lambda *a, **k: (events.append(("release", a[0])), release(*a, **k))[1]
    return engine, spider, fetcher, events


async def test_a_blocked_200_is_not_parsed_counted_as_a_page_or_followed_and_its_domain_is_paused_before_release():
    engine, spider, fetcher, events = crawl_engine([(200, BLOCKED_PAGE_LINKS, CF_CHALLENGE)])
    stats = await engine.run()
    assert spider.parsed == [] and stats.pages == 0 and stats.items == 0
    assert stats.blocked == 1 and stats.failed == 0 and stats.status_counts[200] == 1
    assert len(fetcher.calls) == 1                                            # the page's links were not scheduled
    assert events == [("pause", "shop.test", 30.0), ("release", "shop.test")]   # paused before the slot was released
    assert stats.to_dict()["blocked"] == 1


async def test_on_blocked_output_is_emitted_for_a_blocked_200_sync_async_and_async_generator():
    seen = []

    def sync_cb(request, result):
        seen.append(("sync", request.url, result.status_code))
        return [{"blocked": request.url}]

    async def async_cb(request, result):
        return [{"blocked": request.url}]

    async def gen_cb(request, result):
        yield {"blocked": request.url}
        yield {"again": 1}

    for callback, expected_items in ((sync_cb, 1), (async_cb, 1), (gen_cb, 2)):
        engine, spider, fetcher, _ = crawl_engine([(200, BLOCKED_PAGE_LINKS, CF_CHALLENGE)], on_blocked=callback)
        items = [item async for item in engine.stream()]
        assert len([i for i in items if "blocked" in i or "again" in i]) == expected_items
        assert spider.parsed == [] and engine.stats.pages == 0 and engine.stats.blocked == 1
        assert engine.stats.items == expected_items
    assert seen == [("sync", "https://shop.test/start", 200)]


async def test_a_request_yielded_by_on_blocked_is_scheduled_like_a_callbacks_request():
    engine, spider, fetcher, _ = crawl_engine([(200, BLOCKED_PAGE_LINKS, CF_CHALLENGE), (200, CONTENT_HTML, HTML)], Quiet(),
                                              on_blocked=lambda req, res: [Request("https://shop.test/after")], block_pause_s=0)
    stats = await engine.run()
    assert [c["url"] for c in fetcher.calls] == ["https://shop.test/start", "https://shop.test/after"]
    assert stats.blocked == 1 and stats.pages == 1 and spider.parsed == ["https://shop.test/after"]


async def test_block_pause_s_zero_disables_the_pause_but_still_counts_the_block():
    engine, spider, fetcher, events = crawl_engine([(200, BLOCKED_PAGE_LINKS, CF_CHALLENGE)], block_pause_s=0)
    stats = await engine.run()
    assert stats.blocked == 1 and [e[0] for e in events] == ["release"]


async def test_a_blocked_non_2xx_counts_as_blocked_and_failed_pauses_and_is_not_parsed_or_reported():
    reported = []
    engine, spider, fetcher, events = crawl_engine([(403, "<html><body>no</body></html>", {})], on_blocked=lambda r, s: reported.append(1))
    stats = await engine.run()
    assert stats.blocked == 1 and stats.failed == 1 and stats.pages == 0 and spider.parsed == [] and reported == []
    assert events == [("pause", "shop.test", 30.0), ("release", "shop.test")]


@pytest.mark.parametrize("retry_after,expected", [("45", 45.0), ("10", 30.0)])
async def test_the_longer_of_retry_after_and_the_block_pause_wins(retry_after, expected):
    engine, spider, fetcher, events = crawl_engine([(503, "<html><body>x</body></html>", {**CF_CHALLENGE, "retry-after": retry_after})])
    stats = await engine.run()
    assert stats.blocked == 1 and events[0] == ("pause", "shop.test", expected) and sum(e[0] == "pause" for e in events) == 1


async def test_the_pause_never_exceeds_60_seconds_whatever_retry_after_says():
    engine, spider, fetcher, events = crawl_engine([(503, "<html><body>x</body></html>", {**CF_CHALLENGE, "retry-after": "3600"})])
    await engine.run()
    left = engine.throttle._paused_until["shop.test"] - time.monotonic()
    assert 0 < left <= 60.0 + 1e-6           # (now + 60) - now can round to just above 60 when the clock has not ticked (Windows)


async def test_a_plain_429_or_503_pauses_by_retry_after_but_is_not_a_block():
    for status in (429, 503):
        engine, spider, fetcher, events = crawl_engine([(status, PLAIN_429, {"retry-after": "12"})])
        stats = await engine.run()
        assert stats.blocked == 0 and stats.failed == 1 and ("pause", "shop.test", 12.0) in events


async def test_a_vendor_rate_limit_page_is_paced_by_retry_after_not_counted_as_a_block():
    engine, spider, fetcher, events = crawl_engine(
        [(429, "error code: 1015", {"server": "cloudflare", "content-type": "text/plain", "retry-after": "9"})])
    stats = await engine.run()
    assert stats.blocked == 0 and ("pause", "shop.test", 9.0) in events


async def test_an_ordinary_page_is_parsed_counted_and_never_paused():
    engine, spider, fetcher, events = crawl_engine([(200, CONTENT_HTML, HTML)])
    stats = await engine.run()
    assert spider.parsed[0] == "https://shop.test/start"
    assert stats.blocked == 0 and stats.pages >= 1 and not any(e[0] == "pause" for e in events)


async def test_crawl_stats_to_dict_includes_blocked_and_keeps_the_existing_keys():
    from omniscrape.crawler.engine import CrawlStats

    data = CrawlStats(blocked=3).to_dict()
    assert data["blocked"] == 3
    for key in ("pages", "items", "failed", "dropped_items", "robots_blocked", "filtered_offsite", "filtered_depth",
                "filtered_budget", "duplicates", "invalid_requests", "status_counts", "elapsed_s", "pages_per_sec"):
        assert key in data
    assert CrawlStats().blocked == 0


# ------------------------------------------------------------------------------------------------ 4.6 circuit breaker, timeouts
async def test_recognised_blocks_count_as_breaker_failures_and_a_plain_success_resets(waits):
    breaker = CircuitBreaker(failure_threshold=2, recovery_timeout=60)
    client = make_client(retries=0, circuit_breaker=breaker)
    install(client, t1=CustomFetcher([(200, "<html><body>ok</body></html>", CF_CHALLENGE)]))      # a challenge with a 200, custom fetcher
    await client.fetch("https://shop.test/a")
    await client.fetch("https://shop.test/b")
    with pytest.raises(CircuitBreakerOpenError):
        await client.fetch("https://shop.test/c")
    breaker = CircuitBreaker(failure_threshold=2, recovery_timeout=60)
    client = make_client(retries=0, circuit_breaker=breaker)
    fetcher = CustomFetcher([(403, "<html>no</html>", {}), (200, CONTENT_HTML, HTML), (403, "<html>no</html>", {}), (200, CONTENT_HTML, HTML)])
    install(client, t1=fetcher)
    for i in range(4):
        await client.fetch(f"https://shop.test/{i}")            # failure, success (reset), failure, success: never two in a row
    assert len(fetcher.calls) == 4
    assert OmniClient().circuit_breaker is None                  # the library default is unchanged


async def test_a_404_is_no_breaker_failure():
    breaker = CircuitBreaker(failure_threshold=1, recovery_timeout=60)
    client = make_client(retries=0, circuit_breaker=breaker)
    install(client, t1=CustomFetcher([(404, "<html><body>gone</body></html>", HTML)]))
    for i in range(3):
        await client.fetch(f"https://shop.test/{i}")


@pytest.mark.parametrize("bad", [0, -1, -0.5])
async def test_a_non_positive_timeout_is_a_config_error(bad):
    with pytest.raises(ConfigError, match="timeout"):
        OmniClient(timeout=bad)
    client = make_client()
    install(client, t1=CustomFetcher([(200, CONTENT_HTML, HTML)]))
    with pytest.raises(ConfigError, match="timeout"):
        await client.fetch("https://shop.test/a", timeout=bad)


# ------------------------------------------------------------------------------------------------ batch 1 review fixes
PROXIES = ["http://p1:1", "http://p2:1", "http://p3:1"]
CF_200 = (200, "<html><body>ok</body></html>", CF_CHALLENGE)


@pytest.mark.parametrize("strategy", ["sticky", "round_robin"])
@pytest.mark.parametrize("status,body,headers", [
    (403, "<html><body>Access denied</body></html>", HTML),
    (429, PLAIN_429, {**HTML, "retry-after": "0"}),
    CF_200,                                                    # a Cloudflare challenge served with a 200
])
async def test_proxy_health_never_follows_what_the_site_answered(strategy, status, body, headers, waits):
    """A block or a rate limit is the site's answer, not a proxy failure: health must not steer the next fetch to another IP."""
    pool = ProxyPoolManager(PROXIES, strategy=strategy)
    client = make_client(retries=0, proxy_pool=pool)
    fetcher = CustomFetcher([(status, body, headers)])
    install(client, t1=fetcher)
    for i in range(12):
        await client.fetch(f"https://blocked.test/{i}")
    used = [c["proxy"] for c in fetcher.calls]
    if strategy == "sticky":
        assert len(set(used)) == 1                             # one proxy for the domain throughout
    else:
        assert used == [PROXIES[i % 3] for i in range(12)]    # plain rotation across fetches, undisturbed by the answers
    assert all(stats["fail"] == 0 for stats in pool.stats().values())
    assert sum(stats["success"] for stats in pool.stats().values()) == 12


async def test_a_network_error_still_records_a_proxy_failure_and_a_407_is_the_proxys_own_fault():
    pool = ProxyPoolManager(PROXIES)
    client = make_client(retries=0, proxy_pool=pool)
    install(client, t1=CustomFetcher([NetworkError("proxy refused")]))
    with pytest.raises(NetworkError):
        await client.fetch("https://shop.test/a")
    assert pool.stats()[PROXIES[0]] == {"success": 0, "fail": 1}
    pool = ProxyPoolManager(PROXIES)
    client = make_client(retries=0, proxy_pool=pool)
    install(client, t1=CustomFetcher([(407, "<html>proxy auth required</html>", HTML)]))
    await client.fetch("http://shop.test/a")
    assert pool.stats()[PROXIES[0]] == {"success": 0, "fail": 1}


async def test_after_a_network_error_the_retry_prefers_a_proxy_that_has_not_failed(waits):
    pool = ProxyPoolManager(PROXIES, strategy="sticky")        # a sticky pool would hand the failed proxy back (1 failure < min_samples)
    client = make_client(retries=2, retry_delay=0.0, proxy_pool=pool)
    fetcher = CustomFetcher([NetworkError("dead"), NetworkError("dead"), (200, CONTENT_HTML, HTML)])
    install(client, t1=fetcher)
    res = await client.fetch("https://shop.test/a")
    used = [c["proxy"] for c in fetcher.calls]
    assert res.status_code == 200 and len(used) == 3 and len(set(used)) == 3


async def test_an_open_breaker_refuses_before_a_permit_is_taken_or_a_wait_begins():
    breaker = CircuitBreaker(failure_threshold=1, recovery_timeout=600)
    client, spy, clock = limited_client(1, circuit_breaker=breaker, retries=0)
    install(client, t1=CustomFetcher([(200, CONTENT_HTML, HTML)]))
    breaker.record_failure("shop.test")
    with pytest.raises(CircuitBreakerOpenError):
        await client.fetch("https://shop.test/a")
    assert spy.acquired == [] and clock.slept == []
    # the same with a spent permit: the refusal must not queue for the next one (60 s of fake time)
    breaker.record_success("shop.test")
    await client.fetch("https://shop.test/a")
    breaker.record_failure("shop.test")
    with pytest.raises(CircuitBreakerOpenError):
        await client.fetch("https://shop.test/b")
    assert spy.acquired == ["shop.test"] and clock.slept == []


@pytest.mark.parametrize("value,expected", [("nan", None), ("NaN", None), ("inf", None), ("-inf", None), ("-5", None), ("", None), (None, None),
                                            ("0", 0.0), ("7", 7.0), ("1.5", 1.5)])
def test_retry_after_seconds_ignores_values_that_are_not_finite_or_are_negative(value, expected):
    from omniscrape.client import _retry_after_seconds

    assert _retry_after_seconds(value) == expected


async def test_a_blocked_503_with_a_nan_retry_after_still_pauses_the_block_pause():
    engine, spider, fetcher, events = crawl_engine([(503, "<html><body>x</body></html>", {**CF_CHALLENGE, "retry-after": "nan"})])
    stats = await engine.run()
    assert stats.blocked == 1 and events[0] == ("pause", "shop.test", 30.0)


@pytest.mark.parametrize("reported_ms", [1.0, 0.0])            # a fetcher that reports its latency, and one that reports none
async def test_autothrottle_follows_the_fetch_latency_not_the_wait_for_a_request_permit(reported_ms):
    from omniscrape.crawler.throttle import DomainThrottle

    class Fast(CustomFetcher):
        async def fetch(self, url, **kwargs):
            res = await super().fetch(url, **kwargs)
            return res.model_copy(update={"latency_ms": reported_ms})

    class Three(Spider):
        name = "three"
        start_urls = ["https://shop.test/1"]

        async def parse(self, response, selector):
            yield {"u": response.url}
            if response.url.endswith("/1"):
                yield Request("https://shop.test/2")
                yield Request("https://shop.test/3")

    client = OmniClient(retries=0, requests_per_minute=1)
    client._rate_limiter.WINDOW_S = 0.25                     # the limiter really waits ~0.25 s between requests
    install(client, t1=Fast([(200, CONTENT_HTML, HTML)]))
    engine = CrawlEngine(Three(), client=client, obey_robots=False, concurrency=1)
    engine.throttle = DomainThrottle(1, 0.0, True, start_delay=0.0)
    stats = await engine.run()
    assert stats.pages == 3
    assert engine.throttle.delay_of("shop.test") < 0.01      # its floor: the 0.25 s limiter waits are not the server's latency


async def test_the_limiter_forgets_idle_domains_so_its_state_stays_bounded():
    lim, clock = limiter(5)
    for i in range(10_000):
        await lim.acquire(f"d{i}.test")
        if i % 100 == 99:
            clock.t += 61.0                                   # every domain seen so far is idle by now
    assert len(lim._locks) <= 2 * lim.PRUNE_EVERY + 100 and set(lim._locks) == set(lim._starts)


async def test_pruning_keeps_a_busy_domains_window():
    lim, clock = limiter(3)
    for _ in range(3):
        await lim.acquire("busy.test")
    for i in range(3 * lim.PRUNE_EVERY):                      # several prunes, no time passes: busy.test is not idle
        await lim.acquire(f"other{i}.test")
    assert "busy.test" in lim._locks
    await lim.acquire("busy.test")                            # its 4th start inside the window still has to wait
    assert clock.slept and clock.slept[-1] == 60.0


@pytest.mark.parametrize("bad", [True, False, float("nan"), float("inf"), float("-inf"), "5", 0, -1])
async def test_timeouts_must_be_positive_finite_numbers(bad):
    with pytest.raises(ConfigError, match="timeout"):
        OmniClient(timeout=bad)
    client = make_client()
    install(client, t1=CustomFetcher([(200, CONTENT_HTML, HTML)]))
    with pytest.raises(ConfigError, match="timeout"):
        await client.fetch("https://shop.test/a", timeout=bad)
    assert OmniClient(timeout=2).timeout == 2 and OmniClient(timeout=0.5).timeout == 0.5


@pytest.mark.parametrize("value", ["0", "-3"])
def test_the_cli_timeout_must_be_a_positive_number(value):
    res = CliRunner().invoke(cli, ["get", "http://127.0.0.1:9/", "--timeout", value])
    assert res.exit_code == 2 and "timeout" in res.output.lower()


async def test_a_spa_shell_then_a_datadome_403_at_tier_2_reports_exactly_one_event_for_tier_2(waits):
    events: list = []
    client = make_client(on_challenge=events.append)
    t1 = CustomFetcher([(200, SHELL, HTML)])
    t2 = CustomFetcher([(403, '<iframe src="https://geo.captcha-delivery.com/captcha/?cid=1"></iframe>', {**HTML, "x-datadome": "protected"})], tier=2)
    install(client, t1=t1, t2=t2)
    res = await client.fetch("https://shop.test/a")
    assert res.status_code == 403 and res.fetcher_tier == 2 and len(t1.calls) == 1 and len(t2.calls) == 1
    assert len(events) == 1 and events[0].tier == 2 and events[0].status_code == 403 and events[0].block.system == DefenseSystem.DATADOME
