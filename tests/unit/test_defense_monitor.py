"""DefenseMonitor: outcome mapping, what an event holds, logging and metrics, configuration, secrets, zero cost when off."""

import asyncio
import json
import logging
import subprocess
import sys
import textwrap
import threading
import time

import pytest

from omniscrape.classifier.detector import assess_result
from omniscrape.classifier.models import ChallengeType, DefenseProvider, RecommendedAction
from omniscrape.exceptions import (
    CircuitBreakerOpenError,
    ConfigError,
    ConnectionTimeoutError,
    DNSResolutionError,
    NetworkError,
    RateLimitError,
)
from omniscrape.models import DefenseSystem, FetchResult
from omniscrape.observability import defense as defense_module
from omniscrape.observability.defense import (
    DefenseMonitor,
    DefenseOutcome,
    MemoryDefenseStore,
    ProxyOutcome,
    SQLiteDefenseStore,
    mask_proxy_id,
    monitor_from_settings,
    normalize_domain,
    reset_default_monitor,
    settings_from_env,
    suppress_defense_monitoring,
)
from omniscrape.observability.logging import JSONFormatter
from omniscrape.observability.metrics import global_metrics
from omniscrape.recovery import RecoveryCatalog

CF_CHALLENGE = ("<html><head><title>Just a moment...</title></head><body>"
                "<script src='/cdn-cgi/challenge-platform/h/g/orchestrate/managed/v1'></script></body></html>")
ORDINARY = "<html><head><title>Shop</title></head><body>" + "<p>An ordinary product page with text.</p>" * 40 + "</body></html>"
LOGIN = "<html><body><form><input type='password' name='p'></form></body></html>"


def page(status=200, html=ORDINARY, headers=None, url="https://shop.example/item", **extra):
    return FetchResult(url=url, status_code=status, html=html, headers=headers or {"content-type": "text/html"}, **extra)


@pytest.fixture
def monitor():
    with DefenseMonitor(MemoryDefenseStore()) as m:
        yield m


@pytest.mark.parametrize("result, has_state, outcome, action", [
    (page(), False, "success", "proceed"),
    (page(302), False, "success", "proceed"),
    (page(403, "Forbidden"), False, "blocked", "contact_site_owner"),
    (page(999, ""), False, "blocked", "contact_site_owner"),
    (page(403, CF_CHALLENGE, {"cf-mitigated": "challenge"}), False, "blocked", "use_recorded_session"),
    (page(403, CF_CHALLENGE, {"cf-mitigated": "challenge"}), True, "blocked", "use_official_api"),
    (page(200, CF_CHALLENGE), False, "blocked", "use_recorded_session"),             # a challenge served with 200
    (page(429, "error code: 1015", {"server": "cloudflare", "content-type": "text/html"}), False, "rate_limited", "backoff"),
    (page(429, "slow down"), False, "rate_limited", "backoff"),
    (page(503, "<h1>Down for maintenance</h1>"), False, "server_error", "backoff"),
    (page(500, "oops"), False, "server_error", "backoff"),
    (page(501, "no"), False, "server_error", "manual_review"),                       # the assessment's own advice
    (page(401, "no"), False, "auth_required", "manual_review"),                      # the assessment's own advice
    (page(401, "no"), True, "auth_expired", "reauthenticate"),                       # expiry beats everything else
    (page(200, LOGIN, url="https://shop.example/login"), True, "auth_expired", "reauthenticate"),
    (page(200, LOGIN, url="https://shop.example/login"), False, "success", "proceed"),
    (page(404, "gone"), False, "other_error", "manual_review"),
    (page(0, ""), False, "other_error", "manual_review"),
])
def test_outcome_precedence(monitor, result, has_state, outcome, action):
    event = monitor.record_fetch(result, url="https://shop.example/item", has_state=has_state)
    assert (event.outcome.value, event.recommended_action.value) == (outcome, action)
    assert event.auth_expired == (outcome == "auth_expired")
    if event.auth_expired:
        assert event.retry_allowed is False                  # a retry cannot renew a session


@pytest.mark.parametrize("exc, outcome, action", [
    (NetworkError("boom"), "network_error", "backoff"),
    (ConnectionTimeoutError("slow"), "network_error", "backoff"),
    (DNSResolutionError("nx"), "network_error", "backoff"),
    (TimeoutError(), "network_error", "backoff"),
    (CircuitBreakerOpenError("open"), "other_error", "backoff"),
    (ValueError("x"), "other_error", "manual_review"),
    (RateLimitError("429"), "other_error", "manual_review"),
])
def test_exception_outcomes(monitor, exc, outcome, action):
    event = monitor.record_exception(exc, "https://Shop.Example:8443/a?b=c", latency_ms=12.5)
    assert (event.outcome.value, event.recommended_action.value) == (outcome, action)
    assert (event.error_type, event.domain, event.http_status, event.tier, event.latency_ms) \
        == (type(exc).__name__, "shop.example", None, None, 12.5)


def test_event_carries_the_assessment_without_its_text(monitor):
    result = page(403, CF_CHALLENGE, {"cf-mitigated": "challenge", "content-type": "text/html"}, fetcher_tier=2, latency_ms=7.0)
    event = monitor.record_fetch(result, url=result.url)
    assert event.provider == DefenseProvider.CLOUDFLARE and event.challenge_type == ChallengeType.MANAGED_CHALLENGE
    assert event.kind == "challenge" and event.confidence > 0.9 and event.retry_allowed is False
    assert "cloudflare.cf_mitigated_challenge" in event.rule_ids
    assert (event.tier, event.latency_ms, event.http_status, event.seq) == (2, 7.0, 403, 1)
    assert event.alternative_actions == [RecommendedAction.USE_OFFICIAL_API, RecommendedAction.CONTACT_SITE_OWNER,
                                         RecommendedAction.USE_LICENSED_PROVIDER]
    assert monitor.events()["items"] == [event]
    assert json.loads(event.model_dump_json())["event_type"] == "fetch"


def test_the_domain_is_the_requested_host(monitor):
    event = monitor.record_fetch(page(url="https://accounts.other.example/landing"), url="https://shop.example/x")
    assert event.domain == "shop.example"
    assert monitor.record_fetch(page(url="https://b.example/")).domain == "b.example"


@pytest.mark.parametrize("value, expected", [
    ("https://User:pw@Shop.Example.:443/p?q=1#f", "shop.example"),
    ("shop.example", "shop.example"),
    ("shop.example:8080", "shop.example"),
    ("http://[2001:DB8::1]:80/x", "2001:db8::1"),
    ("::1", "::1"),
    ("https://bücher.example/", "xn--bcher-kva.example"),
    ("https://user:pa/ss@shop.example/", "unknown"),      # the "host" would be the user name
    ("https://user:pa?ss@shop.example/", "unknown"),
    ("user:pw@shop.example/path", "unknown"),
    ("token=abc123", "unknown"),
    ("", "unknown"),
    (None, "unknown"),
    ("https://[bad/", "unknown"),
])
def test_normalize_domain(value, expected):
    assert normalize_domain(value) == expected


@pytest.mark.parametrize("value, expected", [
    ("10.0.0.1:8080", "10.0.0.1:8080"),
    ("http://10.0.0.1:8080", "10.0.0.1:8080"),
    ("http://user:p@ss:w/rd@gw.example:8080/x?t=1", "gw.example:8080"),  # proxy-example
    ("socks5://bob:secret@[2001:db8::1]:1080", "[2001:db8::1]:1080"),
    ("user:secret@gw.example:8080", "gw.example:8080"),
    ("***@gw.example:8080", "gw.example:8080"),
    ("10.0.0.1:8080:user:secret", "10.0.0.1:8080"),
    ("10.0.0.1:8080:user:se:cr/et", "10.0.0.1:8080"),  # proxy-example
    ("gw.example:8080#17", "gw.example:8080#17"),
    ("HTTP://u:p@squid:3128", "http://squid:3128"),  # proxy-example
    ("socks5://localhost:1080", "localhost:1080"),
    ("proxy-12", "proxy-12"),
    ("10.0.0.1:8080:user:sec@ret.example:99", "unrecognized"),     # two readings: none is taken  # proxy-example
    ("admin:12345", "unrecognized"),                               # could be user:password
    ("hunter2", "unrecognized"),
    ("user:secret", "unrecognized"),
    ("http://user:secret", "unrecognized"),
    ("http://gw.example", "unrecognized"),
    ("", "unrecognized"),
    (None, "unrecognized"),
])
def test_mask_proxy_id(value, expected):
    assert mask_proxy_id(value) == expected
    assert mask_proxy_id(expected) == expected


def test_mask_proxy_id_is_stable_for_anything():
    import random

    rng = random.Random(5)
    pieces = ["a", "gw", "example", "com", "10", "8080", ":", "@", ".", "/", "#", "?", "//", "http://", "[", "]", "::1", "proxy-",
              "user", "pw", " "]
    for _ in range(20_000):
        once = mask_proxy_id("".join(rng.choice(pieces) for _ in range(rng.randrange(1, 10))))
        assert mask_proxy_id(once) == once
        assert "@" not in once


def test_proxy_and_crawl_events(monitor):
    monitor.record_proxy("http://u:p@10.0.0.1:8000", ProxyOutcome.SUCCESS, latency_ms=10)  # proxy-example
    monitor.record_proxy("10.0.0.1:8000", True, latency_ms=30)
    monitor.record_proxy("10.0.0.1:8000", "timeout")
    monitor.record_proxy("10.0.0.2:8000", False)
    monitor.record_proxy("10.0.0.2:8000", "no-such-outcome")        # ignored, never raises
    listed = monitor.proxies()
    assert [p["proxy_id"] for p in listed["items"]] == ["10.0.0.2:8000", "10.0.0.1:8000"]     # worst first
    one = listed["items"][1]
    assert (one["requests_total"], one["success_total"], one["timeout_total"], one["avg_latency_ms"], one["last_outcome"]) \
        == (3, 2, 1, 20.0, "timeout")

    from omniscrape.crawler.engine import CrawlStats

    stats = CrawlStats()
    stats.pages, stats.blocked = 5, 1
    stats.status_counts.update({200: 5, 403: 1})
    monitor.record_crawl_progress(stats.to_dict(), run_id=3)
    monitor.record_crawl_progress({"pages": 9, "queued": 2, "junk": 1, "items": -1, "failed": True, "done": "3"},
                                  run_id=3, final=True)
    progress = monitor.crawl_progress(run_id=3)
    assert progress["total"] == 2
    assert progress["items"][0].counters == {"pages": 9, "queued": 2} and progress["items"][0].final
    first = progress["items"][1].counters
    assert (first["pages"], first["blocked"], first["status_200"], first["status_403"]) == (5, 1, 5, 1)
    assert "elapsed_s" not in first and "pages_per_sec" not in first
    assert monitor.status()["totals"]["requests_total"] == 0        # other kinds are not fetches


def test_disabled_closed_and_suppressed(monitor):
    off = DefenseMonitor(MemoryDefenseStore(), enabled=False)
    assert off.record_fetch(page()) is None
    off.record_proxy("10.0.0.1:1", True)
    off.record_crawl_progress({"pages": 1})
    assert off.events()["total"] == 0 and off.proxies()["total"] == 0 and off.crawl_progress()["total"] == 0

    with suppress_defense_monitoring():
        assert monitor.record_fetch(page()) is None
    assert monitor.record_fetch(page()) is not None

    monitor.close()
    monitor.close()
    assert monitor.record_fetch(page()) is None


async def test_suppression_does_not_leak_into_other_tasks(monitor):
    entered, recorded = asyncio.Event(), asyncio.Event()

    async def infrastructure():
        with suppress_defense_monitoring():
            entered.set()
            await recorded.wait()
            assert monitor.record_fetch(page()) is None

    async def user_fetch():
        await entered.wait()
        assert monitor.record_fetch(page()) is not None
        recorded.set()

    await asyncio.gather(infrastructure(), user_fetch())
    assert monitor.events()["total"] == 1


class _BrokenStore(MemoryDefenseStore):
    def record(self, event):
        raise RuntimeError("secret-in-message")


def test_a_failing_store_never_breaks_recording_and_warns_once(caplog):
    with DefenseMonitor(_BrokenStore(), log_events=False) as broken, caplog.at_level(logging.WARNING):
        for _ in range(50):
            assert broken.record_fetch(page()) is None
            broken.record_proxy("10.0.0.1:1", True)
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1 and "RuntimeError" in warnings[0] and "secret" not in warnings[0]


def test_a_broken_result_is_not_fatal(monitor):
    assert monitor.record_fetch(None) is None


def test_logging_and_metrics(monitor, caplog, capsys):
    before = dict(global_metrics.snapshot()["counters"])
    with caplog.at_level(logging.INFO, logger="omniscrape.observability.defense"):
        monitor.record_fetch(page())
        monitor.record_fetch(page(403, "Forbidden"), url="https://shop.example/private/path?token=abc")
    records = [r for r in caplog.records if r.name == "omniscrape.observability.defense"]
    assert len(records) == 1                                        # successes are DEBUG
    line = json.loads(JSONFormatter().format(records[0]))
    assert line["outcome"] == "blocked" and line["domain"] == "shop.example" and "token" not in json.dumps(line)
    after = global_metrics.snapshot()["counters"]
    for name, delta in {"defense.requests_total": 2, "defense.success_total": 1, "defense.outcome.blocked": 1,
                        "defense.provider.unknown": 1}.items():
        assert after[name] - before.get(name, 0) == delta
    assert capsys.readouterr().out == ""


def test_diagnostics_and_catalog(tmp_path, monkeypatch):
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({"version": 1, "domains": {"shop.example": {"terms_url": "https://shop.example/terms"}}}))
    monkeypatch.setenv("OMNISCRAPE_RECOVERY_CATALOG", str(catalog))
    with DefenseMonitor(MemoryDefenseStore()) as m:
        m.record_fetch(page(403, "Forbidden"))
        out = m.diagnostics("https://SHOP.example/x")
        assert out["recovery_catalog"] == {"loaded": True, "domains_configured": 1, "error": None}
        info = out["domain_info"]
        assert info["found"] and info["latest"]["outcome"] == "blocked"
        assert info["recommended_action"] == "contact_site_owner" and info["alternative_actions"]
        assert info["catalog"]["terms_url"] == "https://shop.example/terms"
        unknown = m.diagnostics("other.example")["domain_info"]
        assert (unknown["found"], unknown["recommended_action"], unknown["catalog"]) == (False, None, None)
        assert "domain_info" not in m.diagnostics()
        json.dumps(out)


# ------------------------------------------------------------------------------------------------------ configuration
@pytest.mark.parametrize("env, expected", [
    ({}, None),
    ({"OMNISCRAPE_DEFENSE_MONITOR": "0"}, None),
    ({"OMNISCRAPE_DEFENSE_RETENTION_DAYS": "junk", "OMNISCRAPE_DEFENSE_STORE": "junk"}, None),   # off: not even read
    ({"OMNISCRAPE_DEFENSE_MONITOR": "1"}, ("memory", None, 7, 10_000)),
    ({"OMNISCRAPE_DEFENSE_MONITOR": " On "}, ("memory", None, 7, 10_000)),
    ({"OMNISCRAPE_DEFENSE_MONITOR": "true", "OMNISCRAPE_DEFENSE_RETENTION_DAYS": "3",
      "OMNISCRAPE_DEFENSE_MAX_EVENTS": "5"}, ("memory", None, 3, 5)),
    ({"OMNISCRAPE_DEFENSE_DB": "x.db"}, ("sqlite", "x.db", 7, 50_000)),
    ({"OMNISCRAPE_DEFENSE_DB": "x.db", "OMNISCRAPE_DEFENSE_STORE": "memory"}, ("memory", None, 7, 10_000)),
    # an explicit "off" wins over a configured database
    ({"OMNISCRAPE_DEFENSE_MONITOR": "0", "OMNISCRAPE_DEFENSE_DB": "x.db"}, None),
    ({"OMNISCRAPE_DEFENSE_MONITOR": " Off ", "OMNISCRAPE_DEFENSE_DB": "x.db"}, None),
    ({"OMNISCRAPE_DEFENSE_MONITOR": "false", "OMNISCRAPE_DEFENSE_STORE": "sqlite", "OMNISCRAPE_DEFENSE_DB": "x.db"}, None),
])
def test_settings_from_env(env, expected):
    settings = settings_from_env(env)
    got = None if settings is None else (settings.backend, settings.path, settings.retention_days, settings.max_events)
    assert got == expected


def test_settings_arguments_override_the_environment():
    env = {"OMNISCRAPE_DEFENSE_STORE": "memory", "OMNISCRAPE_DEFENSE_DB": "env.db"}
    assert settings_from_env(env, db="cli.db").path == "cli.db"
    assert settings_from_env(env, store="sqlite").path == "env.db"
    assert settings_from_env({}, force=True).backend == "memory"
    assert settings_from_env({}, store="memory").backend == "memory"
    off = {"OMNISCRAPE_DEFENSE_MONITOR": "0"}                    # a command-line argument is a direct request
    assert settings_from_env(off, db="cli.db").path == "cli.db" and settings_from_env(off, force=True) is not None


@pytest.mark.parametrize("env", [
    {"OMNISCRAPE_DEFENSE_MONITOR": "1", "OMNISCRAPE_DEFENSE_STORE": "redis"},
    {"OMNISCRAPE_DEFENSE_MONITOR": "1", "OMNISCRAPE_DEFENSE_STORE": "sqlite"},
    {"OMNISCRAPE_DEFENSE_MONITOR": "1", "OMNISCRAPE_DEFENSE_RETENTION_DAYS": "0"},
    {"OMNISCRAPE_DEFENSE_MONITOR": "1", "OMNISCRAPE_DEFENSE_RETENTION_DAYS": "-1"},
    {"OMNISCRAPE_DEFENSE_MONITOR": "1", "OMNISCRAPE_DEFENSE_MAX_EVENTS": "many"},
])
def test_bad_settings(env):
    with pytest.raises(ConfigError):
        settings_from_env(env)


def test_shared_monitor(tmp_path):
    reset_default_monitor()
    env = {"OMNISCRAPE_DEFENSE_DB": str(tmp_path / "sub" / "d.db")}
    try:
        assert monitor_from_settings({}) is None
        first = monitor_from_settings(env)
        assert first is monitor_from_settings(env) and isinstance(first.store, SQLiteDefenseStore)
        assert not (tmp_path / "sub").exists()                       # nothing is opened until something is recorded
        first.record_fetch(page())
        assert first.status()["totals"]["requests_total"] == 1
        reset_default_monitor()
        assert first.closed
        second = monitor_from_settings(env)
        assert second is not first and second.status()["totals"]["requests_total"] == 1
        second.close()
        assert monitor_from_settings(env) is not second              # a closed one is replaced
    finally:
        reset_default_monitor()


def test_default_store_follows_the_environment(monkeypatch, tmp_path):
    monkeypatch.delenv("OMNISCRAPE_DEFENSE_DB", raising=False)
    monkeypatch.delenv("OMNISCRAPE_DEFENSE_MONITOR", raising=False)
    assert isinstance(DefenseMonitor().store, MemoryDefenseStore)
    monkeypatch.setenv("OMNISCRAPE_DEFENSE_DB", str(tmp_path / "d.db"))
    with DefenseMonitor() as m:
        assert isinstance(m.store, SQLiteDefenseStore)


# ------------------------------------------------------------------------------------------------ never blocks the caller
class _SlowStore(MemoryDefenseStore):
    blocking = True

    def __init__(self):
        super().__init__()
        self.gate = threading.Event()
        self.threads = set()

    def record(self, event):
        self.threads.add(threading.get_ident())
        self.gate.wait(10)
        return super().record(event)


def test_a_slow_database_does_not_hold_up_the_caller_and_the_queue_is_bounded():
    store = _SlowStore()
    with DefenseMonitor(store, max_pending=10, log_events=False) as m:
        started = time.perf_counter()
        for _ in range(50):
            event = m.record_fetch(page())
        assert time.perf_counter() - started < 5 and event.seq == 0     # returned without waiting for the write
        assert m.flush(timeout=0.05) is False
        store.gate.set()
        status = m.status()
    assert status["totals"]["requests_total"] == 10 and status["store"]["dropped"] == 40
    assert threading.get_ident() not in store.threads and len(store.threads) == 1


# ------------------------------------------------------------------------------------------------------------- secrets
SECRET = "Zq7SecretValue9xK"


class _ErrorWithSecret(Exception):
    pass


def _push_secrets(m):
    url = f"https://user_{SECRET}:{SECRET}@shop.example/{SECRET}/x?token={SECRET}#{SECRET}"
    cookies = {f"session_{SECRET}": SECRET, "cf_clearance": SECRET}
    results = [
        page(403, f"<html><title>Access denied {SECRET}</title><body>{SECRET}</body></html>", {
            "set-cookie": f"__cf_bm={SECRET}; Path=/", "authorization": f"Bearer {SECRET}", "content-type": "text/html",
            "server": f"cloudflare-{SECRET}"}, url=url, cookies=cookies),
        page(403, CF_CHALLENGE + SECRET, {"cf-mitigated": f"challenge {SECRET[:12]}"}, url=url),       # header value in legacy.evidence
        page(200, f"<html><body>{SECRET}</body></html>", url=url, cookies=cookies),
        page(403, SECRET, url=url, defense_detected=DefenseSystem.DATADOME, block_reason=f"reason {SECRET}"),
        page(429, SECRET, {"retry-after": SECRET}, url=url),
        page(200, LOGIN + SECRET, url=f"https://shop.example/login?next={SECRET}"),
        page(200, ORDINARY, url=url, warnings=[SECRET]),
    ]
    # the legacy verdict really does quote the response, so keeping it out of the events is what is being tested
    quoted = [assess_result(r).legacy.evidence.lower() for r in results]
    assert sum(SECRET[:12].lower() in evidence for evidence in quoted) >= 2
    for result in results:
        for has_state in (False, True):
            m.record_fetch(result, url=url, has_state=has_state)
            m.record_fetch(result, has_state=has_state)
    for exc in (NetworkError(f"proxy http://u:{SECRET}@h:1 failed", details={"p": SECRET}), _ErrorWithSecret(SECRET),
                CircuitBreakerOpenError(SECRET)):
        m.record_exception(exc, url)
        m.record_exception(exc, f"user:{SECRET}@shop.example")
    m.record_exception(NetworkError("x"), SECRET)
    for proxy in (f"http://user:{SECRET}@gw.example:8000", f"gw.example:8000:user:{SECRET}", f"user:{SECRET}@gw.example:8000",
                  f"http://{SECRET}@gw.example:8000/{SECRET}?k={SECRET}", SECRET, f"user:{SECRET}",
                  f"http://user:{SECRET}", f"gw.example:8000:user:{SECRET}@x.example:1"):
        m.record_proxy(proxy, True, latency_ms=1)
    m.record_proxy("10.0.0.1:1", SECRET)
    m.record_proxy("10.0.0.1:1", True, latency_ms=SECRET)
    m.record_crawl_progress({SECRET: 1, "pages": SECRET, "status_counts": {SECRET: 1}, "items": 2}, run_id=1)
    m.record_crawl_progress({"pages": 1}, run_id=SECRET)


@pytest.mark.parametrize("backend", ["memory", "sqlite"])
def test_no_secret_reaches_a_store_a_log_or_a_repr(tmp_path, caplog, capsys, backend):
    store = MemoryDefenseStore() if backend == "memory" else SQLiteDefenseStore(tmp_path / "secrets.db")
    caplog.set_level(logging.DEBUG)
    for name in ("omniscrape.observability.defense", "omniscrape.recovery"):
        logging.getLogger(name).setLevel(logging.DEBUG)
    try:
        catalog = RecoveryCatalog.from_dict({"version": 1, "domains": {"shop.example": {"terms_url": "https://shop.example/t"}}})
        m = DefenseMonitor(store, catalog=catalog)
        _push_secrets(m)
        status, events, proxies = m.status(), m.events(limit=1000), m.proxies()
        assert status["totals"]["requests_total"] == events["total"] > 30
        assert {p["proxy_id"] for p in proxies["items"]} == {"gw.example:8000", "unrecognized", "10.0.0.1:1"}
        seen = [repr(m), repr(store), repr(status), repr(events), repr(proxies), repr(m.crawl_progress()), repr(m.domains()),
                repr(m.diagnostics("shop.example")), repr(m.advisor), repr(m.advisor.recommend("auth_expired", "shop.example"))]
        seen += [e.model_dump_json() for e in events["items"]]
        if backend == "sqlite":
            files = sorted(tmp_path.glob("secrets.db*"))
            assert any(f.name.endswith("-wal") for f in files)            # read while the WAL still exists
            seen += [f.read_bytes().decode("latin-1") for f in files]
            m.close()
            seen += [f.read_bytes().decode("latin-1") for f in tmp_path.glob("secrets.db*")]
        m.close()
    finally:
        for name in ("omniscrape.observability.defense", "omniscrape.recovery"):
            logging.getLogger(name).setLevel(logging.INFO)
    formatter = JSONFormatter()
    assert any(r.name == "omniscrape.observability.defense" for r in caplog.records)
    seen += [formatter.format(r) for r in caplog.records if r.name.startswith("omniscrape.")
             and r.name in ("omniscrape.observability.defense", "omniscrape.recovery")]
    out, err = capsys.readouterr()
    seen += [out, err]
    assert out == ""
    for text in seen:
        assert SECRET.lower() not in text.lower()
        assert SECRET[:12].lower() not in text.lower()


# ------------------------------------------------------------------------------------------------------- zero cost, demo
def _run(code, *args, cwd=None):
    return subprocess.run([sys.executable, "-c", textwrap.dedent(code), *args], capture_output=True, text=True, timeout=120,
                          cwd=cwd)


def test_importing_the_package_loads_no_monitoring_code():
    done = _run("""
        import sys
        import omniscrape
        import omniscrape.observability.suppress
        bad = [m for m in sys.modules if m in ('omniscrape.observability.defense', 'omniscrape.observability.stores',
               'omniscrape.observability.events', 'omniscrape.recovery', 'sqlite3', 'fastapi')]
        print(bad)
    """)
    assert done.stdout.strip() == "[]", done.stderr


def test_standalone_example_of_1000_mixed_events(tmp_path):
    done = _run("""
        import json, random, sys
        from omniscrape.exceptions import NetworkError
        from omniscrape.models import FetchResult
        from omniscrape.observability.defense import DefenseMonitor, SQLiteDefenseStore

        rng = random.Random(1)
        pages = [(200, "<p>ok</p>"), (403, "Forbidden"), (429, "slow"), (503, "down"), (404, "gone")]
        with DefenseMonitor(SQLiteDefenseStore(sys.argv[1]), log_events=False) as monitor:
            for i in range(1000):
                url = f"https://site{rng.randrange(5)}.example/{i}"
                if rng.random() < 0.1:
                    monitor.record_fetch(NetworkError("down"), url=url)
                else:
                    status, html = rng.choice(pages)
                    monitor.record_fetch(FetchResult(url=url, status_code=status, html=html), url=url)
            print(json.dumps(monitor.status()))
        print('fastapi' in sys.modules, file=sys.stderr)
    """, str(tmp_path / "demo.db"))
    assert done.returncode == 0, done.stderr
    summary = json.loads(done.stdout)
    totals = summary["totals"]
    assert totals["requests_total"] == 1000 and summary["domains_total"] == 5 and summary["store"]["dropped"] == 0
    assert totals["success_total"] + totals["failure_total"] == 1000
    assert sum(v for k, v in totals.items() if k.endswith("_total") and k not in
               ("requests_total", "success_total", "failure_total")) == totals["failure_total"]
    assert done.stderr.strip() == "False"
    assert defense_module.DefenseOutcome is DefenseOutcome


def test_events_that_fail_validation_are_counted_as_dropped():
    with DefenseMonitor(MemoryDefenseStore(), log_events=False) as m:
        m.record_proxy("10.0.0.1:1", "no-such-outcome")
        m.record_crawl_progress(None)
        assert m.record_fetch(None) is None
        assert m.status()["store"]["dropped"] == 3 and m.diagnostics()["store"]["dropped"] == 3


def test_a_status_counter_needs_ascii_digits(monitor):
    monitor.record_crawl_progress({"status_200": 1, "status_\u00b200": 2, "status_\u0662\u0660\u0660": 3})
    assert monitor.crawl_progress()["items"][0].counters == {"status_200": 1}


async def test_recording_can_be_switched_back_on_inside_a_suppressed_block(monitor):
    with suppress_defense_monitoring():
        with suppress_defense_monitoring(False):
            assert monitor.record_fetch(page()) is not None
        assert monitor.record_fetch(page()) is None
