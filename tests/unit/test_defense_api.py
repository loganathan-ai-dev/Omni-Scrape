"""The read-only monitoring API (``omniscrape serve``): answers, arithmetic, filters, and what it must never do or say."""

import asyncio
import inspect
import json
import logging
import logging.config
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta

import pytest
import uvicorn
from click.testing import CliRunner
from fastapi.testclient import TestClient

from omniscrape.api import ApiSettings, create_app, open_monitor, service
from omniscrape.api.readonly import ReadOnlyDefenseStore, StoreUnavailable
from omniscrape.api.security import PATHS, Guard, allowed_hosts, host_of, is_loopback, token_digest
from omniscrape.cli.serve_cmd import INSTALL_HINT, LOG_CONFIG, serve
from omniscrape.exceptions import ConfigError, NetworkError
from omniscrape.models import FetchResult
from omniscrape.observability.defense import (
    DefenseMonitor,
    MemoryDefenseStore,
    SQLiteDefenseStore,
    reset_default_monitor,
)

BASE = "http://127.0.0.1:8765"
STATUS, DOMAINS, EVENTS, DIAGNOSTICS = PATHS
START = datetime(2026, 1, 1, tzinfo=UTC)
TOKEN = "made-up-token-1234567890"
_ENV = ("OMNISCRAPE_API_TOKEN", "OMNISCRAPE_DEFENSE_MONITOR", "OMNISCRAPE_DEFENSE_DB", "OMNISCRAPE_DEFENSE_STORE",
        "OMNISCRAPE_DEFENSE_RETENTION_DAYS", "OMNISCRAPE_DEFENSE_MAX_EVENTS", "OMNISCRAPE_RECOVERY_CATALOG")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)
    yield
    reset_default_monitor()


class Clock:
    def __init__(self, start=START):
        self.now = start

    def __call__(self):
        return self.now


def stamp(minute):
    return (START + timedelta(minutes=minute)).strftime("%Y-%m-%dT%H:%M:%S.000000Z")


def client_for(monitor, **settings):
    return TestClient(create_app(monitor, ApiSettings(**settings)), base_url=BASE)


def page(url, status=200, headers=None, html="<html><body><p>ordinary page</p></body></html>", **more):
    return FetchResult(url=url, status_code=status, headers=headers or {}, html=html, **more)


def blocked(url):
    return page(url, 403, {"cf-mitigated": "challenge"}, "")


def monitor_on(store):
    return DefenseMonitor(store, log_events=False)


def populate(monitor, clock):
    """Seven fetches, one a minute: two successes and one each of blocked, rate limited, 500, network error and 401."""
    fetches = [
        ("https://a.example/", page("https://a.example/")),
        ("https://shop.example/p", blocked("https://shop.example/p")),
        ("https://shop.example/q", page("https://shop.example/q")),
        ("https://shop.example/r", page("https://shop.example/r", 429, html="")),
        ("https://b.example/", page("https://b.example/", 500, html="")),
        ("https://c.example/", NetworkError("connection refused")),
        ("https://d.example/", page("https://d.example/", 401, html="")),
    ]
    for minute, (url, result) in enumerate(fetches):
        clock.now = START + timedelta(minutes=minute)
        monitor.record_fetch(result, url=url)
    monitor.flush(10)


@pytest.fixture
def populated():
    clock = Clock()
    monitor = monitor_on(MemoryDefenseStore(clock=clock))
    populate(monitor, clock)
    return client_for(monitor)


def get(client, path, **params):
    response = client.get(path, params=params)
    assert response.status_code == 200, response.text
    return response.json()


# ------------------------------------------------------------------------------------------------ empty
def test_every_endpoint_on_an_empty_store():
    client = client_for(monitor_on(MemoryDefenseStore()))
    status = get(client, STATUS)
    totals = status["totals"]
    assert totals["success_rate"] == 0.0 and totals["failure_rate"] == 0.0
    assert set(totals.values()) == {0}
    assert (status["domains_total"], status["domains_blocked"], status["providers"], status["challenge_types"]) == (0, 0, {}, {})
    assert status["store"] == {"backend": "memory", "state": "ok", "retention_days": 7, "max_events": 10_000,
                               "dropped": 0, "errors": 0, "last_error": None}
    assert status["ruleset_version"]
    assert get(client, DOMAINS) == {"total": 0, "limit": 50, "offset": 0, "items": []}
    assert get(client, EVENTS) == {"total": 0, "limit": 100, "offset": 0, "items": []}
    diagnostics = get(client, DIAGNOSTICS)
    assert diagnostics["domain_info"] is None
    assert diagnostics["recovery_catalog"] == {"loaded": False, "domains_configured": 0, "error": None}
    assert "cloudflare" in diagnostics["providers"] and "captcha" in diagnostics["challenge_types"]


# ------------------------------------------------------------------------------------------------ populated
def test_status_totals_and_rates(populated):
    status = get(populated, STATUS)
    assert status["totals"] == {
        "requests_total": 7, "success_total": 2, "failure_total": 5, "blocked_total": 1, "rate_limited_total": 1,
        "auth_expired_total": 0, "auth_required_total": 1, "server_error_total": 1, "network_error_total": 1,
        "other_error_total": 0, "success_rate": 0.2857, "failure_rate": 0.7143}
    assert (status["domains_total"], status["domains_blocked"]) == (5, 1)
    assert status["providers"] == {"cloudflare": {"count": 1, "last_seen": stamp(1)}}
    assert status["challenge_types"]["challenge"] == 1


def test_one_domain_in_full(populated):
    items = {item["domain"]: item for item in get(populated, DOMAINS)["items"]}
    shop = items["shop.example"]
    assert (shop["requests_total"], shop["success_total"], shop["failure_total"]) == (3, 1, 2)
    assert (shop["blocked_total"], shop["rate_limited_total"], shop["auth_expired_total"]) == (1, 1, 0)
    assert (shop["success_rate"], shop["failure_rate"]) == (0.3333, 0.6667)
    assert (shop["first_seen"], shop["last_seen"]) == (stamp(1), stamp(3))
    assert (shop["first_detection"], shop["last_detection"]) == (stamp(1), stamp(3))
    assert shop["latest"]["outcome"] == "rate_limited" and shop["latest"]["http_status"] == 429
    assert shop["latest"]["recommended_action"] == "backoff"
    assert items["a.example"]["first_detection"] is None and items["a.example"]["last_detection"] is None


@pytest.mark.parametrize("order, expected", [
    ("last_seen", ["d", "c", "b", "shop", "a"]),
    ("blocked", ["shop", "a", "b", "c", "d"]),
    ("domain", ["a", "b", "c", "d", "shop"]),
])
def test_domain_order_and_paging(populated, order, expected):
    names = [f"{n}.example" for n in expected]
    assert [i["domain"] for i in get(populated, DOMAINS, order=order)["items"]] == names
    paged = get(populated, DOMAINS, order=order, limit=2, offset=2)
    assert (paged["total"], paged["limit"], paged["offset"]) == (5, 2, 2)
    assert [i["domain"] for i in paged["items"]] == names[2:4]


def test_domain_filters(populated):
    assert [i["domain"] for i in get(populated, DOMAINS, blocked_only="true")["items"]] == ["shop.example"]
    assert [i["domain"] for i in get(populated, DOMAINS, provider="cloudflare")["items"]] == ["shop.example"]
    assert get(populated, DOMAINS, provider="datadome")["total"] == 0


def test_events_newest_first_and_every_filter(populated):
    def seqs(**params):
        return [e["seq"] for e in get(populated, EVENTS, **params)["items"]]

    assert seqs() == [7, 6, 5, 4, 3, 2, 1]
    assert seqs(limit=3, offset=3) == [4, 3, 2]
    assert seqs(domain="shop.example") == [4, 3, 2]
    assert seqs(domain="SHOP.Example") == [4, 3, 2]
    assert seqs(outcome="blocked") == [2]
    assert seqs(provider="cloudflare") == [2]
    assert seqs(challenge_type="challenge") == [2]
    assert seqs(since=stamp(1), until=stamp(3)) == [4, 3, 2]                  # both ends included
    assert seqs(since="2026-01-01T01:05:00+01:00") == [7, 6]                  # any time zone
    assert seqs(since=stamp(3), until=stamp(1)) == []
    assert seqs(domain="shop.example", outcome="success") == [3]
    nothing = get(populated, EVENTS, domain="never-seen.example")
    assert (nothing["total"], nothing["items"]) == (0, [])
    event = get(populated, EVENTS, outcome="network_error")["items"][0]
    assert (event["error_type"], event["http_status"], event["domain"]) == ("NetworkError", None, "c.example")


def test_diagnostics_for_a_known_and_an_unknown_domain(populated):
    info = get(populated, DIAGNOSTICS, domain="shop.example")["domain_info"]
    assert info["found"] is True
    assert info["latest"]["outcome"] == "rate_limited"
    assert info["recommended_action"] == "backoff"
    assert info["alternative_actions"] == ["use_official_api", "use_licensed_provider"]
    assert info["catalog"] is None
    unknown = get(populated, DIAGNOSTICS, domain="never-seen.example")["domain_info"]
    assert unknown == {"domain": "never-seen.example", "found": False, "latest": None, "recommended_action": None,
                       "alternative_actions": [], "catalog": None}


def test_diagnostics_shows_the_catalog_without_notes_or_query_strings(monkeypatch, tmp_path):
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({"version": 1, "domains": {"*.shop.example": {
        "official_api": {"docs_url": "https://api.shop.example/docs?key=zzsecret#zzfrag", "env_vars": ["SHOP_API_KEY"]},
        "site_owner": {"contact_url": "https://shop.example/contact"},
        "licensed_provider": {"name": "Approved Data", "docs_url": "https://provider.example/docs"},
        "recorded_session": {"login_url": "https://shop.example/login"},
        "terms_url": "https://shop.example/terms", "notes": "zznotes"}}}), encoding="utf-8")
    monkeypatch.setenv("OMNISCRAPE_RECOVERY_CATALOG", str(catalog))
    client = client_for(monitor_on(MemoryDefenseStore()))
    response = client.get(DIAGNOSTICS, params={"domain": "www.shop.example"})
    body = response.json()
    assert body["recovery_catalog"] == {"loaded": True, "domains_configured": 1, "error": None}
    entry = body["domain_info"]["catalog"]
    assert entry["catalog_entry"] == "*.shop.example"
    assert entry["official_api"] == {"docs_url": "https://api.shop.example/docs", "env_vars": ["SHOP_API_KEY"]}
    assert entry["site_owner"]["contact_url"] == "https://shop.example/contact"
    assert entry["licensed_provider"]["name"] == "Approved Data"
    assert entry["recorded_session"]["login_url"] == "https://shop.example/login"
    assert entry["terms_url"] == "https://shop.example/terms"
    assert "zz" not in response.text


def test_a_missing_catalog_is_reported_without_its_path(monkeypatch, tmp_path):
    monkeypatch.setenv("OMNISCRAPE_RECOVERY_CATALOG", str(tmp_path / "zzsecretdir" / "catalog.json"))
    response = client_for(monitor_on(MemoryDefenseStore())).get(DIAGNOSTICS)
    state = response.json()["recovery_catalog"]
    assert state["loaded"] is False and "FileNotFoundError" in state["error"]
    assert "zzsecretdir" not in response.text


def test_the_reported_defaults_are_the_librarys(monkeypatch):
    from omniscrape.client import OmniClient
    from omniscrape.crawler.engine import CrawlEngine

    client_args = inspect.signature(OmniClient.__init__).parameters
    engine_args = inspect.signature(CrawlEngine.__init__).parameters
    defaults = service.DEFAULTS
    assert defaults["timeout_s"] == client_args["timeout"].default
    assert defaults["retries"] == client_args["retries"].default
    assert defaults["requests_per_minute"] == client_args["requests_per_minute"].default
    assert client_args["circuit_breaker"].default is None and defaults["circuit_breaker_enabled"] is False
    assert defaults["block_pause_s"] == engine_args["block_pause_s"].default
    assert defaults["obey_robots"] == engine_args["obey_robots"].default
    client = client_for(monitor_on(MemoryDefenseStore()))
    assert get(client, DIAGNOSTICS)["defaults"] == {**defaults, "monitoring_enabled": False}
    monkeypatch.setenv("OMNISCRAPE_DEFENSE_MONITOR", "1")
    assert get(client, DIAGNOSTICS)["defaults"]["monitoring_enabled"] is True


# ------------------------------------------------------------------------------------------------ invalid input
@pytest.mark.parametrize("path, params", [
    (DOMAINS, {"limit": 0}), (DOMAINS, {"limit": 501}), (DOMAINS, {"limit": "zzhostile"}), (DOMAINS, {"offset": -1}),
    (DOMAINS, {"offset": 10**30}), (DOMAINS, {"order": "zzhostile"}), (DOMAINS, {"provider": "zzhostile"}),
    (DOMAINS, {"blocked_only": "zzhostile"}),
    (EVENTS, {"limit": 1001}), (EVENTS, {"limit": 0}), (EVENTS, {"offset": -1}), (EVENTS, {"outcome": "zzhostile"}),
    (EVENTS, {"provider": "zzhostile"}), (EVENTS, {"challenge_type": "zzhostile"}), (EVENTS, {"since": "zzhostile"}),
    (EVENTS, {"since": "2026-01-01T00:00:00"}), (EVENTS, {"until": "2026-01-01"}),
    (EVENTS, {"since": "0001-01-01T00:00:00+01:00"}), (EVENTS, {"until": "9999-12-31T23:59:59-01:00"}),
    (EVENTS, {"since": "zzhostile" * 2000}),
    (EVENTS, {"domain": "https://zzhostile.example/x"}), (EVENTS, {"domain": "zzhostile.example/secret"}),
    (EVENTS, {"domain": "user:zzhostile@zzhostile.example"}), (EVENTS, {"domain": "zzhostile" * 40}),
    (DIAGNOSTICS, {"domain": "zzhostile.example?token=1"}), (DIAGNOSTICS, {"domain": "zzhostile <script>"}),
    (DIAGNOSTICS, {"domain": ""}),
])
def test_invalid_values_are_422_and_never_repeated(populated, path, params):
    response = populated.get(path, params=params)
    assert response.status_code == 422, response.text
    assert "zzhostile" not in response.text and len(response.text) < 300
    detail = response.json()["detail"][0]
    assert detail["loc"] == ["query", next(iter(params))] and detail["msg"] == "invalid value"


# ------------------------------------------------------------------------------------------------ token
@pytest.mark.parametrize("path", [*PATHS, "/", "/nothing"])
def test_a_configured_token_is_required_everywhere(path):
    client = client_for(monitor_on(MemoryDefenseStore()), token=TOKEN)
    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": f"Basic {TOKEN}"},
                    {"Authorization": TOKEN}, {"Authorization": "Bearer"}, {"Authorization": f"Bearer {TOKEN}x"}):
        for method in ("GET", "POST"):
            response = client.request(method, path, headers=headers)
            assert response.status_code == 401, (method, headers)
            assert response.headers["www-authenticate"] == "Bearer"
            assert response.json() == {"detail": "Unauthorized"}


@pytest.mark.parametrize("scheme", ["Bearer", "bearer"])
def test_the_right_token_answers(scheme):
    client = client_for(monitor_on(MemoryDefenseStore()), token=TOKEN)
    for path in PATHS:
        assert client.get(path, headers={"Authorization": f"{scheme} {TOKEN}"}).status_code == 200


def test_the_token_comes_from_the_environment_and_is_never_logged_or_shown(monkeypatch, caplog):
    monkeypatch.setenv("OMNISCRAPE_API_TOKEN", f"  {TOKEN}\n")
    client = TestClient(create_app(monitor_on(MemoryDefenseStore())), base_url=BASE)
    with caplog.at_level(logging.DEBUG):
        assert client.get(STATUS).status_code == 401
        assert client.get(STATUS, headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200
    assert TOKEN not in caplog.text + str([getattr(r, "extra", None) for r in caplog.records])
    assert TOKEN not in repr(ApiSettings(token=TOKEN))


def test_the_application_never_holds_the_token():
    app = create_app(monitor_on(MemoryDefenseStore()), ApiSettings(token=TOKEN))
    assert app.user_middleware and TOKEN not in repr(app.user_middleware)


def test_a_token_from_undecodable_bytes_works_and_one_without_bytes_is_refused():
    monitor = monitor_on(MemoryDefenseStore())
    # "\udcff" is how POSIX hands over a byte of the environment that is not UTF-8; the client sends the byte itself
    guard = Guard(None, digest=token_digest("to\udcffk"), hosts=allowed_hosts("127.0.0.1"))
    headers = [(b"host", b"localhost"), (b"authorization", b"Bearer to\xffk")]
    assert guard._refusal({"method": "GET", "headers": headers}) is None
    with pytest.raises(ConfigError):
        create_app(monitor, ApiSettings(token="\ud800"))


def test_a_blank_token_is_no_token(monkeypatch):
    monkeypatch.setenv("OMNISCRAPE_API_TOKEN", "   ")
    assert TestClient(create_app(monitor_on(MemoryDefenseStore())), base_url=BASE).get(STATUS).status_code == 200
    with pytest.raises(ConfigError):
        create_app(monitor_on(MemoryDefenseStore()), ApiSettings(host="0.0.0.0"))


# ------------------------------------------------------------------------------------------------ Host, methods, routes
@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.1:8765", "localhost:8765", "LocalHost.", "[::1]:8765", "[::1]"])
def test_loopback_host_headers_are_accepted(populated, host):
    assert populated.get(STATUS, headers={"Host": host}).status_code == 200


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8765", "127.0.0.1.evil.example", "localhost.evil.example",
                                  "testserver", "localhost@evil.example", "evil.example@localhost", "[::1]evil.example",
                                  "localhost:80@evil", "0.0.0.0", "192.168.1.5", ""])
def test_other_host_headers_are_refused(populated, host):
    response = populated.get(STATUS, headers={"Host": host})
    assert response.status_code == 400
    assert response.json() == {"detail": "Invalid Host header"}


def test_the_configured_and_allowed_hosts():
    monitor = monitor_on(MemoryDefenseStore())
    client = client_for(monitor, token=TOKEN, host="0.0.0.0", allowed_hosts=("Monitor.example.com:443", "192.168.1.5"))
    auth = {"Authorization": f"Bearer {TOKEN}"}
    for host, expected in (("monitor.example.com", 200), ("192.168.1.5:8765", 200), ("localhost", 200),
                           ("0.0.0.0:8765", 400), ("evil.example", 400)):
        assert client.get(STATUS, headers={**auth, "Host": host}).status_code == expected, host
    assert "192.168.1.5" in allowed_hosts("192.168.1.5")
    assert "fe80::1" in allowed_hosts("::1", ["fe80::1"]) and host_of("[fe80::1]:80") == "fe80::1"
    for bad in ("*", "*.example.com", "http://monitor.example.com", "a b", ""):
        with pytest.raises(ConfigError):
            create_app(monitor, ApiSettings(allowed_hosts=(bad,)))


@pytest.mark.parametrize("host, expected", [
    ("127.0.0.1", True), ("127.1.2.3", True), ("::1", True), ("[::1]", True), ("localhost", True), ("LOCALHOST", True),
    ("0.0.0.0", False), ("::", False), ("", False), ("192.168.1.5", False), ("127.0.0.1.evil.example", False),
    ("my-host", False),
])
def test_what_counts_as_loopback(host, expected):
    assert is_loopback(host) is expected


def _asgi(headers, token=None, kind="http"):
    sent = []

    async def app(scope, receive, send):
        raise AssertionError("must not reach the application")

    async def send(message):
        sent.append(message)

    scope = {"type": kind, "method": "GET", "path": STATUS, "headers": headers, "client": ("127.0.0.1", 1)}
    digest = token_digest(token) if token else None
    asyncio.run(Guard(app, digest=digest, hosts=allowed_hosts("127.0.0.1"))(scope, None, send))
    return sent


def test_two_host_headers_two_tokens_and_websockets_are_refused():
    assert _asgi([(b"host", b"localhost"), (b"host", b"evil.example")])[0]["status"] == 400
    assert _asgi([])[0]["status"] == 400
    two = [(b"host", b"localhost"), (b"authorization", b"Bearer t"), (b"authorization", b"Bearer t")]
    assert _asgi(two, token="t")[0]["status"] == 401
    assert _asgi([(b"host", b"localhost")], kind="websocket") == [{"type": "websocket.close", "code": 1008}]


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])
def test_only_get_is_allowed(populated, method):
    for path in PATHS:
        response = populated.request(method, path, headers={"Origin": "https://evil.example",
                                                            "Access-Control-Request-Method": "GET"})
        assert response.status_code == 405
        assert response.headers["allow"] == "GET"
        assert not [h for h in response.headers if h.startswith("access-control")]


def test_no_docs_no_cors_no_redirects_no_caching(populated):
    for path in ("/docs", "/redoc", "/openapi.json", "/", f"{STATUS}/"):
        assert populated.get(path, follow_redirects=False).status_code == 404, path
    response = populated.get(STATUS, headers={"Origin": "https://evil.example"})
    assert not [h for h in response.headers if h.startswith("access-control")]
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_the_access_log_has_no_query_string_and_no_unknown_path(populated, caplog):
    with caplog.at_level(logging.INFO, logger="omniscrape.api"):
        populated.get(EVENTS, params={"domain": "zzquery.example"})
        populated.get("/zzpath-secret")
    logged = [r.extra for r in caplog.records if r.name == "omniscrape.api"]
    assert [(e["method"], e["path"], e["status"]) for e in logged] == [("GET", EVENTS, 200), ("GET", "(other)", 404)]
    assert "zz" not in json.dumps(logged)


def test_an_unexpected_failure_is_a_plain_500(caplog):
    monitor = monitor_on(MemoryDefenseStore())

    def broken(**_):
        raise RuntimeError("zzsecret C:/private/defense.db")

    monitor.domains = broken
    with caplog.at_level(logging.INFO):
        response = client_for(monitor).get(DOMAINS)
    assert response.status_code == 500 and response.json() == {"detail": "Internal Server Error"}
    logged = caplog.text + json.dumps([getattr(r, "extra", None) for r in caplog.records])
    assert "RuntimeError" in logged and "zzsecret" not in logged


# ------------------------------------------------------------------------------------------------ nothing leaks
def test_no_answer_holds_a_path_a_credential_a_cookie_a_header_or_a_message(tmp_path):
    db = tmp_path / "zzdbdir" / "zzdbname.db"
    writer = monitor_on(SQLiteDefenseStore(db))
    url = "https://zzuser:zzpassword@shop.example:8443/zzpath/item?session=zzquery#zzfragment"  # proxy-example
    writer.record_fetch(page(url, 403, {"cf-mitigated": "challenge", "set-cookie": "sid=zzcookie",
                                        "authorization": "Bearer zzheader"},
                             "<html>zzbody</html>", cookies={"sid": "zzcookie"}), url=url)
    writer.record_fetch(NetworkError("proxy http://zzpu:zzpp@10.0.0.1:8080 failed for /zzpath"), url=url)  # proxy-example
    writer.record_proxy("http://zzpu:zzpp@10.0.0.1:8080", "failure")  # proxy-example
    writer.close()
    client = client_for(open_monitor(db=str(db)))
    answers = [client.get(STATUS), client.get(DOMAINS), client.get(EVENTS), client.get(DIAGNOSTICS),
               client.get(DIAGNOSTICS, params={"domain": "shop.example"}), client.get(EVENTS, params={"limit": 0})]
    assert get(client, EVENTS)["total"] == 2
    for response in answers:
        assert "zz" not in response.text and "10.0.0.1" not in response.text, response.text
        assert str(tmp_path.name) not in response.text


# ------------------------------------------------------------------------------------------------ the database
def _writer(db, count=1, **limits):
    monitor = monitor_on(SQLiteDefenseStore(db, **limits))
    for _ in range(count):
        monitor.record_fetch(blocked("https://shop.example/"), url="https://shop.example/")
    assert monitor.flush(10)
    return monitor


def _count(db):
    conn = sqlite3.connect(db)
    try:
        return conn.execute("SELECT COUNT(*) FROM defense_events").fetchone()[0]
    finally:
        conn.close()


def test_results_written_by_another_monitor_appear_while_it_runs_and_after(tmp_path):
    db = tmp_path / "a dir with 'quotes' #1" / "defense.db"
    writer = _writer(db)
    client = client_for(open_monitor(db=str(db)))
    assert get(client, STATUS)["totals"]["requests_total"] == 1
    writer.record_fetch(page("https://a.example/"), url="https://a.example/")
    writer.flush(10)
    assert get(client, STATUS)["totals"]["requests_total"] == 2
    writer.close()                                          # the last writer removes the -wal and -shm files
    assert get(client, STATUS)["totals"]["requests_total"] == 2
    assert get(client, STATUS)["store"]["backend"] == "sqlite"


def test_reading_never_prunes_or_changes_the_database(tmp_path, monkeypatch):
    db = tmp_path / "defense.db"
    _writer(db, 30).close()
    before = db.read_bytes()
    monkeypatch.setenv("OMNISCRAPE_DEFENSE_MAX_EVENTS", "5")          # a smaller limit than the writer's
    monkeypatch.setenv("OMNISCRAPE_DEFENSE_RETENTION_DAYS", "1")
    client = client_for(open_monitor(db=str(db)))
    assert get(client, STATUS)["totals"]["requests_total"] == 5
    assert get(client, EVENTS)["total"] == 5
    for path in (DOMAINS, DIAGNOSTICS):
        client.get(path)
    assert db.read_bytes() == before and _count(db) == 30


def test_the_database_named_by_the_environment_is_opened_read_only(tmp_path, monkeypatch):
    db = tmp_path / "defense.db"
    monkeypatch.setenv("OMNISCRAPE_DEFENSE_DB", str(db))
    client = TestClient(create_app(), base_url=BASE)
    assert get(client, STATUS)["store"]["state"] == "waiting"
    assert not db.exists()


def test_a_missing_database_is_empty_until_someone_writes_it(tmp_path):
    db = tmp_path / "later" / "defense.db"
    client = client_for(open_monitor(db=str(db)))
    status = get(client, STATUS)
    assert status["store"]["state"] == "waiting" and status["totals"]["requests_total"] == 0
    assert get(client, DOMAINS)["total"] == 0 and get(client, EVENTS)["total"] == 0
    assert get(client, DIAGNOSTICS, domain="shop.example")["domain_info"]["found"] is False
    assert not db.parent.exists()                            # nothing was created
    _writer(db).close()
    assert get(client, STATUS)["totals"]["requests_total"] == 1


def test_an_empty_file_is_an_empty_store_and_stays_empty(tmp_path):
    db = tmp_path / "defense.db"
    db.write_bytes(b"")
    client = client_for(open_monitor(db=str(db)))
    assert get(client, STATUS)["store"]["state"] == "ok"
    assert get(client, EVENTS)["total"] == 0
    assert db.read_bytes() == b""


def _foreign(db):
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE zzmine (x)")
    conn.execute("INSERT INTO zzmine VALUES (1)")
    conn.commit()
    conn.close()


def _garbage(db):
    db.write_bytes(b"not a database " * 400)


def _newer_schema(db):
    _writer(db).close()
    conn = sqlite3.connect(db)
    conn.execute("UPDATE defense_meta SET schema_version = 99")
    conn.commit()
    conn.close()


BROKEN = [(_foreign, "NotADefenseDatabase"), (_garbage, "SQLITE_NOTADB"), (_newer_schema, "SchemaVersionError")]


@pytest.mark.parametrize("make, reason", BROKEN)
def test_an_unusable_file_is_said_to_be_so_and_left_alone(tmp_path, make, reason):
    db = tmp_path / "zzsecretdir" / "defense.db"
    db.parent.mkdir()
    make(db)
    before = db.read_bytes()
    client = client_for(open_monitor(db=str(db)))
    status = client.get(STATUS)
    assert status.status_code == 200
    store = status.json()["store"]
    assert (store["state"], store["last_error"]) == ("error", reason)
    assert status.json()["totals"]["requests_total"] == 0
    for path in (DOMAINS, EVENTS):
        response = client.get(path)
        assert response.status_code == 503          # an empty list would read as "nothing was blocked"
        assert response.json() == {"detail": "The monitoring database cannot be read"}
    diagnostics = client.get(DIAGNOSTICS, params={"domain": "shop.example"})
    assert diagnostics.status_code == 200
    assert diagnostics.json()["store"]["state"] == "error" and diagnostics.json()["domain_info"] is None
    assert "zz" not in status.text + diagnostics.text
    assert db.read_bytes() == before


def test_a_locked_database_is_reported_and_answers_again_when_released(tmp_path):
    db = tmp_path / "defense.db"
    _writer(db).close()
    store = ReadOnlyDefenseStore(str(db), busy_timeout=0.05)
    client = client_for(monitor_on(store))
    holder = sqlite3.connect(db, isolation_level=None)
    try:
        holder.execute("PRAGMA locking_mode=EXCLUSIVE")
        holder.execute("BEGIN EXCLUSIVE")
        holder.execute("DELETE FROM defense_events WHERE seq < 0")
        status = get(client, STATUS)
        assert status["store"]["state"] == "error" and status["store"]["last_error"].startswith("SQLITE_BUSY")
        assert client.get(EVENTS).status_code == 503
        holder.execute("COMMIT")
    finally:
        holder.close()
    status = get(client, STATUS)
    assert (status["store"]["state"], status["store"]["last_error"]) == ("ok", None)
    assert status["totals"]["requests_total"] == 1


def test_rows_edited_by_hand_cannot_put_text_into_an_answer(tmp_path):
    db = tmp_path / "defense.db"
    _writer(db).close()
    conn = sqlite3.connect(db)
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    insert = ("INSERT INTO defense_events (timestamp, event_type, domain, outcome, provider, challenge_type, http_status, "
              "recommended_action, payload_json) VALUES (?, 'fetch', ?, ?, ?, 'none', ?, 'proceed', ?)")
    conn.execute(insert, (now, "https://x.example/zzpath?zz=1", "zzoutcome", "none", 200, "zzpayload"))
    conn.execute(insert, (now, "zz/not a host", "success", "none", "zzstatus", "{\"zz\": 1}"))
    conn.execute(insert, (now, "ok.example", "success", "zzprovider", 200, "[]"))
    conn.commit()
    conn.close()
    client = client_for(open_monitor(db=str(db)))
    for path in PATHS:
        response = client.get(path, params={"domain": "unknown"} if path == DIAGNOSTICS else {})
        assert response.status_code == 200, response.text
        assert "zz" not in response.text
    assert {i["domain"] for i in get(client, DOMAINS)["items"]} == {"shop.example", "unknown"}


def _listing(folder):
    return {entry.name: (entry.stat().st_size, entry.read_bytes()) for entry in sorted(folder.iterdir())}


def test_reading_a_closed_database_creates_no_file(tmp_path):
    db = tmp_path / "defense.db"
    _writer(db, 3).close()
    before = _listing(tmp_path)
    assert list(before) == ["defense.db"]
    client = client_for(open_monitor(db=str(db)))
    assert get(client, STATUS)["totals"]["requests_total"] == 3
    assert get(client, DOMAINS)["total"] == 1 and get(client, EVENTS)["total"] == 3
    assert get(client, DIAGNOSTICS, domain="shop.example")["domain_info"]["found"] is True
    assert _listing(tmp_path) == before


def test_another_applications_wal_database_gets_no_side_files(tmp_path):
    db = tmp_path / "theirs.db"
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE theirs (x)")
    conn.commit()
    conn.close()
    before = _listing(tmp_path)
    client = client_for(open_monitor(db=str(db)))
    assert get(client, STATUS)["store"]["last_error"] == "NotADefenseDatabase"
    assert _listing(tmp_path) == before


def test_a_live_writers_rows_that_are_only_in_the_wal_are_seen(tmp_path):
    db = tmp_path / "defense.db"
    _writer(db, 1).close()
    writer = _writer(db, 2)
    try:
        alone = sqlite3.connect(db.as_uri() + "?mode=ro&immutable=1", uri=True)      # the database file without its -wal
        assert alone.execute("SELECT COUNT(*) FROM defense_events").fetchone()[0] == 1
        alone.close()
        assert get(client_for(open_monitor(db=str(db))), STATUS)["totals"]["requests_total"] == 3
    finally:
        writer.close()


@pytest.mark.parametrize("keeps_running", [True, False])
def test_a_writer_that_starts_during_an_unlocked_read_makes_it_read_again(tmp_path, keeps_running):
    """With the writer still there a -wal has appeared; after it left, the database file has changed."""
    db = tmp_path / "defense.db"
    _writer(db, 1).close()
    store = ReadOnlyDefenseStore(str(db))
    opened, writers = [], []
    real = store._open

    def open_while_a_writer_starts(query, empty, *, immutable):
        opened.append(immutable)
        answer = real(query, empty, immutable=immutable)
        if immutable:
            writers.append(_writer(db, 2))
            if not keeps_running:
                writers[0].close()
        return answer

    store._open = open_while_a_writer_starts
    try:
        assert store.status_summary()["totals"]["requests_total"] == 3       # not the 1 the first read saw
    finally:
        writers[0].close()
    assert opened == [True, False]


def test_a_database_error_from_the_unlocked_read_is_tried_again_the_ordinary_way(tmp_path):
    db = tmp_path / "defense.db"
    _writer(db, 2).close()
    store = ReadOnlyDefenseStore(str(db))
    real = store._open

    def torn(query, empty, *, immutable):
        if immutable:
            raise sqlite3.DatabaseError("database disk image is malformed")
        return real(query, empty, immutable=immutable)

    store._open = torn
    assert store.status_summary()["totals"]["requests_total"] == 2


def test_queries_never_run_at_the_same_time(tmp_path):
    db = tmp_path / "defense.db"
    _writer(db, 3).close()
    store = ReadOnlyDefenseStore(str(db))
    real = store._visible                      # called inside every query
    inside, most, lock = [0], [0], threading.Lock()

    def slow(conn, kind):
        with lock:
            inside[0] += 1
            most[0] = max(most[0], inside[0])
        time.sleep(0.02)
        try:
            return real(conn, kind)
        finally:
            with lock:
                inside[0] -= 1

    store._visible = slow
    totals = []
    calls = [lambda: totals.append(store.status_summary()["totals"]["requests_total"]),
             lambda: totals.append(store.events()["total"])] * 4
    threads = [threading.Thread(target=call) for call in calls]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert totals == [3] * 8 and most[0] == 1


def test_waiting_for_a_locked_database_and_checking_it_do_not_queue_behind_a_query(tmp_path):
    db = tmp_path / "defense.db"
    _writer(db, 1).close()
    store = ReadOnlyDefenseStore(str(db), busy_timeout=0.05)
    outcomes = []

    def while_a_query_runs(call):
        with store._gate:                          # a slow query of another request
            thread = threading.Thread(target=call, daemon=True)
            thread.start()
            thread.join(30)
            assert not thread.is_alive()

    while_a_query_runs(lambda: outcomes.append(store.check()))
    holder = sqlite3.connect(db, isolation_level=None)
    try:
        holder.execute("PRAGMA locking_mode=EXCLUSIVE")
        holder.execute("BEGIN EXCLUSIVE")
        holder.execute("DELETE FROM defense_events WHERE seq < 0")

        def locked():
            try:
                store.status_summary()
            except Exception as exc:
                outcomes.append(type(exc).__name__)

        while_a_query_runs(locked)
    finally:
        holder.close()
    assert outcomes == [None, "StoreUnavailable"]


PASSED_IN = [lambda store: {"store": store}, lambda store: {"monitor": monitor_on(store)}]


@pytest.mark.parametrize("passed", PASSED_IN, ids=["store", "monitor"])
def test_a_passed_in_store_that_cannot_be_read_says_so_until_it_can(tmp_path, passed):
    db = tmp_path / "defense.db"
    _garbage(db)
    client = TestClient(create_app(**passed(SQLiteDefenseStore(db))), base_url=BASE)
    for _ in range(2):
        store = get(client, STATUS)["store"]
        assert (store["state"], store["last_error"]) == ("error", "SQLITE_NOTADB")
        assert client.get(DOMAINS).status_code == 503 and client.get(EVENTS).status_code == 503
        assert get(client, DIAGNOSTICS)["store"]["state"] == "error"
        diagnostics = get(client, DIAGNOSTICS, domain="shop.example")
        assert diagnostics["store"]["state"] == "error" and diagnostics["domain_info"] is None
    db.unlink()
    _writer(db).close()
    assert get(client, STATUS)["store"]["state"] == "ok"             # the errors counted before do not stick
    assert get(client, EVENTS)["total"] == 1 and get(client, DOMAINS)["total"] == 1
    assert get(client, DIAGNOSTICS, domain="shop.example")["domain_info"]["found"] is True


def test_a_passed_in_store_held_by_a_stuck_write_is_an_error_each_time(tmp_path):
    db = tmp_path / "defense.db"
    store = SQLiteDefenseStore(db, busy_timeout=0.05)
    store.status_summary()
    client = TestClient(create_app(store=store), base_url=BASE)
    held, release = threading.Event(), threading.Event()

    def stuck_write():
        with store._lock:
            held.set()
            release.wait(60)

    thread = threading.Thread(target=stuck_write)
    thread.start()
    try:
        assert held.wait(30)
        assert client.get(EVENTS).status_code == 503
        assert client.get(EVENTS).status_code == 503
    finally:
        release.set()
        thread.join(30)
    assert get(client, STATUS)["store"]["state"] == "ok"
    assert client.get(EVENTS).status_code == 200


# ------------------------------------------------------------------------------------------------ the command
@pytest.fixture
def started(monkeypatch):
    """What ``uvicorn.run`` was called with (nothing is bound)."""
    calls = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: calls.append((app, options)))
    return calls


def run_serve(*args):
    return CliRunner().invoke(serve, list(args), catch_exceptions=False)


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.5", "monitor.example.com"])
def test_serve_refuses_a_network_host_without_a_token_before_binding(started, monkeypatch, host):
    for value in (None, "   "):
        if value:
            monkeypatch.setenv("OMNISCRAPE_API_TOKEN", value)
        result = run_serve("--host", host)
        assert result.exit_code == 1 and "OMNISCRAPE_API_TOKEN" in result.stderr
        assert result.stdout == "" and not started


def test_serve_refuses_an_empty_host_and_db_with_the_memory_store(started, tmp_path):
    assert run_serve("--host", "").exit_code == 2
    assert run_serve("--db", str(tmp_path / "d.db"), "--store", "memory").exit_code == 2
    assert not started


def test_serve_with_a_token_binds_what_was_asked_and_logs_to_stderr(started, monkeypatch):
    monkeypatch.setenv("OMNISCRAPE_API_TOKEN", TOKEN)
    result = run_serve("--host", "0.0.0.0", "--port", "9123", "--allow-host", "monitor.example.com")
    assert result.exit_code == 0 and result.stdout == ""
    assert TOKEN not in result.stderr and "memory store is per process" in result.stderr
    app, options = started[0]
    assert (options["host"], options["port"], options["access_log"], options["ws"]) == ("0.0.0.0", 9123, False, "none")
    assert options["log_config"] is LOG_CONFIG
    assert [h["stream"] for h in LOG_CONFIG["handlers"].values()] == ["ext://sys.stderr"]
    logging.config.dictConfig({**LOG_CONFIG, "loggers": {}})
    client = TestClient(app, base_url="http://monitor.example.com")
    assert client.get(STATUS).status_code == 401
    assert client.get(STATUS, headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200


def test_serve_runs_one_worker_whatever_web_concurrency_says(started, monkeypatch):
    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    assert run_serve().exit_code == 0
    assert started[0][1]["workers"] == 1


def test_serve_says_what_cantopen_usually_means(started, tmp_path, monkeypatch):
    db = tmp_path / "defense.db"
    _writer(db).close()

    def cannot_open(self):
        raise StoreUnavailable("SQLITE_CANTOPEN")

    monkeypatch.setattr(ReadOnlyDefenseStore, "check", cannot_open)
    result = run_serve("--db", str(db))
    assert result.exit_code == 1 and not started
    assert "writable while another process is writing" in result.stderr and "-wal / -shm" in result.stderr


def test_serve_defaults_and_notes(started):
    result = run_serve()
    assert result.exit_code == 0 and result.stdout == ""
    assert (started[0][1]["host"], started[0][1]["port"]) == ("127.0.0.1", 8765)
    assert "no OMNISCRAPE_API_TOKEN" in result.stderr
    assert "add --allow-host" not in result.stderr


def test_serve_starts_on_a_database_that_is_not_there_yet(started, tmp_path):
    result = run_serve("--db", str(tmp_path / "zzsecretdir" / "d.db"))
    assert result.exit_code == 0 and "does not exist yet" in result.stderr
    assert "zzsecretdir" not in result.stderr and started
    assert not (tmp_path / "zzsecretdir").exists()


@pytest.mark.parametrize("make, reason", BROKEN)
def test_serve_refuses_an_unusable_database(started, tmp_path, make, reason):
    db = tmp_path / "defense.db"
    make(db)
    before = db.read_bytes()
    result = run_serve("--db", str(db))
    assert result.exit_code == 1 and "cannot be used" in result.stderr
    assert "Traceback" not in result.stderr and str(tmp_path) not in result.stderr
    assert result.stdout == "" and not started and db.read_bytes() == before


@pytest.mark.parametrize("name, value, message", [
    ("OMNISCRAPE_DEFENSE_STORE", "zzother", "must be 'memory' or 'sqlite'"),
    ("OMNISCRAPE_DEFENSE_STORE", "sqlite", "needs a path"),
    ("OMNISCRAPE_DEFENSE_MAX_EVENTS", "-1", "positive integer"),
])
def test_serve_explains_bad_settings(started, monkeypatch, name, value, message):
    monkeypatch.setenv(name, value)
    result = run_serve()
    assert result.exit_code == 1 and message in result.stderr and not started


def test_serve_explains_a_bad_allowed_host(started):
    result = run_serve("--allow-host", "*")
    assert result.exit_code == 1 and "allowed host" in result.stderr and not started


def test_ctrl_c_ends_quietly(monkeypatch):
    def interrupted(app, **options):
        raise KeyboardInterrupt

    monkeypatch.setattr(uvicorn, "run", interrupted)
    result = run_serve()
    assert result.exit_code == 0 and "Aborted" not in result.stderr


# ------------------------------------------------------------------------------------------------ fresh processes
def _python(code, *args, **env):
    return subprocess.run([sys.executable, "-c", code, *args], capture_output=True, text=True, timeout=120,
                          env={**os.environ, **env})


@pytest.mark.parametrize("missing", ["fastapi", "uvicorn"])
def test_a_missing_extra_is_explained(missing):
    result = _python(f"import sys; sys.modules[{missing!r}] = None; from omniscrape.cli.serve_cmd import serve; serve()")
    assert result.returncode == 1, result.stderr
    assert INSTALL_HINT in result.stderr and "Traceback" not in result.stderr
    assert result.stdout == ""


def test_nothing_but_serve_loads_the_web_stack():
    code = ("import sys, omniscrape\n"
            "from omniscrape.cli.main import cli\n"
            "from omniscrape.cli.serve_cmd import serve\n"
            "from click.testing import CliRunner\n"
            "cli.add_command(serve)\n"
            "for args in (['--help'], ['serve', '--help'], ['get', '--help'], ['crawl', '--help']):\n"
            "    assert CliRunner().invoke(cli, args).exit_code == 0, args\n"
            "import omniscrape.api.security\n"
            "print([m for m in ('fastapi', 'uvicorn', 'starlette', 'omniscrape.api.app',\n"
            "                   'omniscrape.observability.defense') if m in sys.modules])\n")
    result = _python(code)
    assert result.stdout.strip() == "[]", result.stderr


# ------------------------------------------------------------------------------------------------ end to end
_WRITER = """
import asyncio, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from omniscrape.client import OmniClient
from omniscrape.observability.defense import DefenseMonitor, SQLiteDefenseStore

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        blocked = self.path.startswith("/blocked")
        self.send_response(403 if blocked else 200)
        self.send_header("content-type", "text/html")
        if blocked:
            self.send_header("cf-mitigated", "challenge")
        self.end_headers()
        self.wfile.write(b"<html><body><h1>Catalogue</h1><p>An ordinary page of text.</p></body></html>")

    def log_message(self, *args):
        pass

async def main(db, path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with DefenseMonitor(SQLiteDefenseStore(db)) as monitor:
        async with OmniClient(monitor=monitor) as client:
            await client.fetch(f"http://127.0.0.1:{server.server_address[1]}{path}", tier=1)
    server.shutdown()

asyncio.run(main(sys.argv[1], sys.argv[2]))
"""


def _fetch(url, **headers):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(urllib.request.Request(url, headers=headers), timeout=10) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


def test_serve_reads_what_another_process_wrote(tmp_path):
    db = str(tmp_path / "defense.db")

    def write(path):
        result = _python(_WRITER, db, path)
        assert result.returncode == 0, result.stderr

    write("/blocked/zzpath?token=zzquery")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    out, err = tmp_path / "stdout.txt", tmp_path / "stderr.txt"
    command = ("from omniscrape.cli.main import cli; from omniscrape.cli.serve_cmd import serve; "
               "cli.add_command(serve); cli()")
    with open(out, "wb") as stdout, open(err, "wb") as stderr:
        server = subprocess.Popen([sys.executable, "-c", command, "serve", "--port", str(port), "--db", db],
                                  stdout=stdout, stderr=stderr,
                                  env={**os.environ, "OMNISCRAPE_API_TOKEN": TOKEN, "PYTHONUNBUFFERED": "1",
                                       "WEB_CONCURRENCY": "2"})
    try:
        base = f"http://127.0.0.1:{port}"
        auth = {"Authorization": f"Bearer {TOKEN}"}
        deadline = time.monotonic() + 60
        while True:
            try:
                _fetch(base + STATUS, **auth)
                break
            except OSError:
                assert server.poll() is None and time.monotonic() < deadline, err.read_text(errors="replace")
                time.sleep(0.1)
        write("/ok")                                                   # written while the server runs
        answers = {}
        for path in PATHS:
            status, body = _fetch(base + path + ("?domain=127.0.0.1" if path != STATUS else ""), **auth)
            assert status == 200, body
            assert "zz" not in body and "defense.db" not in body
            answers[path] = json.loads(body)
        totals = answers[STATUS]["totals"]
        assert (totals["requests_total"], totals["success_total"], totals["blocked_total"]) == (2, 1, 1)
        assert answers[DOMAINS]["items"][0]["domain"] == "127.0.0.1"
        assert [e["outcome"] for e in answers[EVENTS]["items"]] == ["success", "blocked"]
        assert answers[DIAGNOSTICS]["domain_info"]["found"] is True
        assert _fetch(base + STATUS)[0] == 401
        assert _fetch(base + STATUS, Host="evil.example", **auth)[0] == 400
    finally:
        server.terminate()
        server.wait(timeout=30)
    log = err.read_text(encoding="utf-8", errors="replace")
    assert out.read_bytes() == b""
    assert '"path": "/api/defense/events"' in log
    assert TOKEN not in log and "domain=" not in log and "Traceback" not in log
