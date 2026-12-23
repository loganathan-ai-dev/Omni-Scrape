"""The memory and SQLite monitoring stores: queries, retention, size, concurrency, failures, parity."""

import logging
import os
import random
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest

from omniscrape.exceptions import ConfigError
from omniscrape.observability import stores as stores_module
from omniscrape.observability.defense import DefenseMonitor
from omniscrape.observability.events import (
    CrawlProgressEvent,
    DefenseEvent,
    ProxyEvent,
    format_timestamp,
    parse_timestamp,
)
from omniscrape.observability.stores import MemoryDefenseStore, SQLiteDefenseStore, finish_fork, prepare_fork

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self, now=NOW):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture(params=["memory", "sqlite"])
def make(request, tmp_path):
    made = []

    def factory(**options):
        options.setdefault("clock", Clock())
        if request.param == "memory":
            store = MemoryDefenseStore(**options)
        else:
            store = SQLiteDefenseStore(tmp_path / f"d{len(made)}.db", **options)
        made.append(store)
        return store

    yield factory
    for store in made:
        store.close()


def fetch_event(seconds=0, domain="a.example", outcome="success", provider="none", challenge="none", status=200, at=NOW):
    return DefenseEvent(timestamp=format_timestamp(at + timedelta(seconds=seconds)), domain=domain, outcome=outcome,
                        provider=provider, challenge_type=challenge, http_status=status,
                        recommended_action="proceed" if outcome == "success" else "backoff", retry_allowed=True)


def test_empty_store(make):
    store = make()
    status = store.status_summary()
    totals = status["totals"]
    assert set(totals.values()) == {0}
    assert totals["success_rate"] == 0.0 == totals["failure_rate"]
    assert (status["domains_total"], status["domains_blocked"], status["providers"], status["challenge_types"]) == (0, 0, {}, {})
    assert status["schema_version"] == 1 and status["ruleset_version"] and "path" not in status["store"]
    assert store.events() == {"total": 0, "limit": 100, "offset": 0, "items": []}
    assert store.domains() == {"total": 0, "limit": 50, "offset": 0, "items": []}
    assert store.proxies()["items"] == [] and store.crawl_progress()["items"] == []
    assert store.diagnostics("a.example")["domain_info"] == {"domain": "a.example", "found": False}


def _fill(store):
    store.record(fetch_event(0, "b.example"))
    store.record(fetch_event(1, "a.example", "blocked", "cloudflare", "challenge", 403))
    store.record(fetch_event(2, "a.example"))
    store.record(fetch_event(3, "c.example", "rate_limited", "none", "rate_limit", 429))
    store.record(fetch_event(4, "b.example", "blocked", "unknown", "block", 403))
    store.record(fetch_event(5, "b.example", "blocked", "datadome", "captcha", 403))


def test_aggregates(make):
    store = make()
    _fill(store)
    status = store.status_summary()
    totals = status["totals"]
    assert (totals["requests_total"], totals["success_total"], totals["failure_total"], totals["blocked_total"],
            totals["rate_limited_total"], totals["success_rate"], totals["failure_rate"]) == (6, 2, 4, 3, 1, 0.3333, 0.6667)
    assert (status["domains_total"], status["domains_blocked"]) == (3, 2)
    assert status["providers"]["cloudflare"] == {"count": 1, "last_seen": format_timestamp(NOW + timedelta(seconds=1))}
    assert status["challenge_types"] == {"block": 1, "captcha": 1, "challenge": 1, "rate_limit": 1}

    items = store.domains()["items"]
    assert [i["domain"] for i in items] == ["b.example", "c.example", "a.example"]        # last seen first
    b = items[0]
    assert (b["requests_total"], b["blocked_total"], b["success_total"]) == (3, 2, 1)
    assert b["first_seen"] == format_timestamp(NOW) and b["first_detection"] == format_timestamp(NOW + timedelta(seconds=4))
    assert b["latest"]["provider"] == "datadome" and b["latest"]["http_status"] == 403
    assert [i["domain"] for i in store.domains(order="blocked")["items"]] == ["b.example", "a.example", "c.example"]
    assert [i["domain"] for i in store.domains(order="domain")["items"]] == ["a.example", "b.example", "c.example"]
    assert [i["domain"] for i in store.domains(blocked_only=True, order="domain")["items"]] == ["a.example", "b.example"]
    assert [i["domain"] for i in store.domains(provider="cloudflare")["items"]] == ["a.example"]
    page = store.domains(order="domain", limit=1, offset=1)
    assert page["total"] == 3 and [i["domain"] for i in page["items"]] == ["b.example"]


def test_event_order_filters_and_pages(make):
    store = make()
    _fill(store)
    everything = store.events()
    assert [e.seq for e in everything["items"]] == [6, 5, 4, 3, 2, 1]                     # newest first
    page = store.events(limit=2, offset=2)
    assert page["total"] == 6 and [e.seq for e in page["items"]] == [4, 3]
    assert store.events(offset=100)["items"] == []
    assert [e.seq for e in store.events(domain="https://B.example/x")["items"]] == [6, 5, 1]
    assert [e.seq for e in store.events(outcome="blocked", domain="b.example")["items"]] == [6, 5]
    assert [e.seq for e in store.events(provider="unknown")["items"]] == [5]
    assert [e.seq for e in store.events(challenge_type="rate_limit")["items"]] == [4]
    since, until = NOW + timedelta(seconds=1), (NOW + timedelta(seconds=3)).isoformat().replace("+00:00", "Z")
    assert [e.seq for e in store.events(since=since, until=until)["items"]] == [4, 3, 2]   # inclusive
    local = (NOW + timedelta(seconds=4)).astimezone(datetime.now().astimezone().tzinfo)
    assert [e.seq for e in store.events(since=local)["items"]] == [6, 5]
    assert store.events(domain="nobody.example")["total"] == 0


@pytest.mark.parametrize("query", [
    lambda s: s.events(limit=0), lambda s: s.events(limit=1001), lambda s: s.events(offset=-1),
    lambda s: s.events(provider="acme"), lambda s: s.events(outcome="great"), lambda s: s.events(challenge_type="x"),
    lambda s: s.events(since="2026-12-22T00:00:00"), lambda s: s.events(until="yesterday"),
    lambda s: s.domains(limit=501), lambda s: s.domains(order="random"), lambda s: s.domains(provider="acme"),
])
def test_invalid_queries(make, query):
    with pytest.raises(ValueError):
        query(make())


def test_timestamps():
    assert parse_timestamp("2026-12-22T12:00:00Z") == "2026-12-22T12:00:00.000000Z"
    assert parse_timestamp("2026-12-22T17:30:00+05:30") == "2026-12-22T12:00:00.000000Z"


def test_retention(make):
    clock = Clock()
    store = make(retention_days=2, clock=clock)
    store.record(fetch_event(at=NOW - timedelta(days=3)))
    store.record(fetch_event(at=NOW - timedelta(days=1)))
    store.record(fetch_event(at=NOW))
    assert store.events()["total"] == 2 and store.status_summary()["totals"]["requests_total"] == 2
    clock.now = NOW + timedelta(days=1, hours=1)
    assert store.events()["total"] == 1
    clock.now = NOW + timedelta(days=30)
    assert store.events()["total"] == 0 and store.domains()["total"] == 0


def test_size_limit_is_per_kind(make):
    store = make(max_events=50)
    for i in range(60):
        store.record(fetch_event(i))
    for _ in range(500):                                       # a chatty proxy pool does not push fetch history out
        store.record(ProxyEvent(timestamp=format_timestamp(NOW), proxy_id="10.0.0.1:1", outcome="success"))
        store.record(CrawlProgressEvent(timestamp=format_timestamp(NOW), counters={"pages": 1}))
    events = store.events(limit=1000)
    assert events["total"] == 50 and events["items"][-1].timestamp == format_timestamp(NOW + timedelta(seconds=10))
    assert store.proxies()["items"][0]["requests_total"] == 50
    assert store.crawl_progress(limit=1000)["total"] == 50


def test_record_returns_the_stored_event(make):
    store = make()
    first, second = store.record(fetch_event()), store.record(fetch_event())
    assert (first.seq, second.seq) == (1, 2) and store.events()["items"] == [second, first]


def test_concurrent_writers_in_threads(make):
    store = make()
    errors = []

    def write(n):
        try:
            for i in range(150):
                assert store.record(fetch_event(i, f"t{n}.example")) is not None
                if i % 50 == 0:
                    store.status_summary()
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=write, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors and store.health()["dropped"] == 0
    seqs = [e.seq for e in store.events(limit=1000)["items"]] + [e.seq for e in store.events(limit=1000, offset=1000)["items"]]
    assert seqs == list(range(1200, 0, -1)) and store.domains()["total"] == 8


def _random_events(seed, count):
    rng = random.Random(seed)
    at = NOW - timedelta(days=3)
    for _ in range(count):
        at += timedelta(seconds=rng.randrange(0, 900))
        jitter = timedelta(seconds=rng.choice((0, 0, 0, -30, -4000)))      # several writers: not strictly in order
        stamp = format_timestamp(at + jitter)
        roll = rng.random()
        if roll < 0.1:
            yield ProxyEvent(timestamp=stamp, proxy_id=f"10.0.0.{rng.randrange(4)}:80",
                             outcome=rng.choice(("success", "failure", "timeout")), latency_ms=rng.choice((None, 5, 9.5)))
        elif roll < 0.15:
            yield CrawlProgressEvent(timestamp=stamp, run_id=rng.randrange(2), counters={"pages": rng.randrange(99)})
        else:
            outcome = rng.choice(("success", "success", "blocked", "rate_limited", "server_error", "network_error",
                                  "other_error", "auth_expired", "auth_required"))
            yield DefenseEvent(timestamp=stamp, domain=rng.choice(("a.example", "b.example", "c.d.example", "e.example")),
                               outcome=outcome, provider=rng.choice(("none", "none", "cloudflare", "akamai", "unknown")),
                               challenge_type=rng.choice(("none", "challenge", "block")),
                               http_status=rng.choice((None, 200, 403, 503)), recommended_action="backoff",
                               retry_allowed=rng.choice((None, True, False)))


@pytest.mark.parametrize("seed, max_events", [(1, 10_000), (2, 120), (3, 37)])
def test_memory_and_sqlite_answer_alike(tmp_path, seed, max_events):
    clock = Clock(NOW - timedelta(days=3))
    memory = MemoryDefenseStore(max_events=max_events, retention_days=2, clock=clock)
    database = SQLiteDefenseStore(tmp_path / "p.db", max_events=max_events, retention_days=2, clock=clock)
    try:
        for i, event in enumerate(_random_events(seed, 700)):
            clock.now = max(clock.now, datetime.fromisoformat(event.timestamp))
            assert memory.record(event) == database.record(event)
            if i % 97 and i != 699:
                continue
            assert _answers(memory, random.Random(i + seed)) == _answers(database, random.Random(i + seed))
        clock.now += timedelta(days=1)                                       # everything ages
        assert _answers(memory, random.Random(9)) == _answers(database, random.Random(9))
    finally:
        database.close()


def _answers(store, rng):
    summary = store.status_summary()
    del summary["store"]
    since = NOW - timedelta(days=rng.randrange(0, 4), seconds=rng.randrange(0, 3600))
    filters = {"domain": rng.choice((None, "a.example")), "provider": rng.choice((None, "cloudflare")),
               "outcome": rng.choice((None, "blocked", "success")), "since": rng.choice((None, since)),
               "until": rng.choice((None, NOW)), "limit": rng.randrange(1, 40), "offset": rng.randrange(0, 5)}
    order = rng.choice(("last_seen", "blocked", "domain"))
    return (summary, store.events(), store.events(**filters), store.domains(order=order),
            store.domains(blocked_only=True, provider="akamai"), store.proxies(), store.crawl_progress(),
            store.crawl_progress(run_id=1, limit=3), store.diagnostics("a.example")["domain_info"])


# ------------------------------------------------------------------------------------------------------------- SQLite
def test_sqlite_needs_a_file_and_opens_lazily(tmp_path):
    for bad in ("", "  ", ":memory:"):
        with pytest.raises(ConfigError):
            SQLiteDefenseStore(bad)
    for options in ({"max_events": 0}, {"retention_days": 0}, {"max_events": True}):
        with pytest.raises(ConfigError):
            SQLiteDefenseStore(tmp_path / "x.db", **options)
    with pytest.raises(ConfigError):
        MemoryDefenseStore(max_events=-1)
    store = SQLiteDefenseStore(tmp_path / "deep" / "x.db")
    assert not (tmp_path / "deep").exists()
    store.close()
    assert not (tmp_path / "deep").exists()


def test_close_leaves_no_handle_and_reopening_keeps_the_data(tmp_path):
    path = tmp_path / "x.db"
    store = SQLiteDefenseStore(path)
    store.record(fetch_event(at=datetime.now(UTC)))
    store.close()
    store.close()
    assert [p.name for p in tmp_path.iterdir()] == ["x.db"]             # the WAL was folded back in
    assert store.record(fetch_event()) is None and store.events()["total"] == 0        # closed: nothing, no error
    again = SQLiteDefenseStore(path)
    assert again.events()["total"] == 1
    again.close()
    path.rename(tmp_path / "moved.db")                                  # fails on Windows while a handle is open
    (tmp_path / "moved.db").unlink()


def test_pruning_keeps_the_file_small(tmp_path):
    clock = Clock()
    store = SQLiteDefenseStore(tmp_path / "x.db", max_events=200, clock=clock)
    for i in range(3000):
        store.record(fetch_event(i))
    rows = store._conn.execute("SELECT COUNT(*) FROM defense_events").fetchone()[0]
    assert rows <= 220                                                  # the limit plus one pruning interval
    store.close()
    assert (tmp_path / "x.db").stat().st_size < 600_000
    reopened = SQLiteDefenseStore(tmp_path / "x.db", max_events=10, clock=clock)
    reopened.status_summary()
    assert reopened._conn.execute("SELECT COUNT(*) FROM defense_events").fetchone()[0] == 10      # pruned on open
    clock.now = NOW + timedelta(days=60)
    reopened.close()
    later = SQLiteDefenseStore(tmp_path / "x.db", clock=clock)
    later.status_summary()
    assert later._conn.execute("SELECT COUNT(*) FROM defense_events").fetchone()[0] == 0
    later.close()


def test_several_processes_create_and_write_one_database(tmp_path):
    code = textwrap.dedent("""
        import pathlib, sys, time
        from datetime import UTC, datetime
        from omniscrape.observability.events import DefenseEvent, format_timestamp
        from omniscrape.observability.stores import SQLiteDefenseStore

        folder, name = pathlib.Path(sys.argv[1]), sys.argv[2]
        (folder / name).touch()
        while not (folder / "go").exists():
            time.sleep(0.005)
        store = SQLiteDefenseStore(folder / "x.db")
        for _ in range(150):
            event = DefenseEvent(timestamp=format_timestamp(datetime.now(UTC)), domain=name + ".example", outcome="success")
            assert store.record(event) is not None, store.health()
        store.close()
        assert store.health()["errors"] == 0
    """)
    names = ("one", "two", "three", "four")
    children = [subprocess.Popen([sys.executable, "-c", code, str(tmp_path), name], stderr=subprocess.PIPE, text=True)
                for name in names]
    deadline = time.monotonic() + 60
    while not all((tmp_path / name).exists() for name in names) and time.monotonic() < deadline:
        time.sleep(0.01)
    (tmp_path / "go").touch()
    for child in children:
        _, err = child.communicate(timeout=120)
        assert child.returncode == 0, err
    store = SQLiteDefenseStore(tmp_path / "x.db")
    assert {d["domain"]: d["requests_total"] for d in store.domains()["items"]} == {f"{n}.example": 150 for n in names}
    assert len({e.seq for e in store.events(limit=1000)["items"]}) == 600
    assert store._conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    store.close()


def test_reopen_after_a_crash(tmp_path):
    code = textwrap.dedent("""
        import os, sys
        from omniscrape.models import FetchResult
        from omniscrape.observability.defense import DefenseMonitor, SQLiteDefenseStore

        monitor = DefenseMonitor(SQLiteDefenseStore(sys.argv[1]), log_events=False)
        for _ in range(100):
            monitor.record_fetch(FetchResult(url="https://a.example/", status_code=200, html="ok"))
        monitor.flush()
        os._exit(3)                      # no close, no checkpoint
    """)
    done = subprocess.run([sys.executable, "-c", code, str(tmp_path / "x.db")], capture_output=True, text=True, timeout=120)
    assert done.returncode == 3, done.stderr
    store = SQLiteDefenseStore(tmp_path / "x.db")
    assert store.status_summary()["totals"]["requests_total"] == 100
    assert store._conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    store.close()


def test_pending_events_are_written_at_a_normal_exit(tmp_path):
    code = textwrap.dedent("""
        import sys
        from omniscrape.models import FetchResult
        from omniscrape.observability.defense import DefenseMonitor, SQLiteDefenseStore

        monitor = DefenseMonitor(SQLiteDefenseStore(sys.argv[1]), log_events=False)
        for _ in range(200):
            monitor.record_fetch(FetchResult(url="https://a.example/", status_code=200, html="ok"))
    """)
    done = subprocess.run([sys.executable, "-c", code, str(tmp_path / "x.db")], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    store = SQLiteDefenseStore(tmp_path / "x.db")
    assert store.events()["total"] == 200
    store.close()


def _warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.name == "omniscrape.observability.defense"]


def test_a_corrupt_database_is_reported_and_left_alone(tmp_path, caplog):
    path = tmp_path / "x.db"
    junk = b"this is somebody's file, not a database" * 100
    path.write_bytes(junk)
    store = SQLiteDefenseStore(path)
    with caplog.at_level(logging.WARNING):
        for _ in range(100):
            assert store.record(fetch_event()) is None
        assert store.status_summary()["totals"]["requests_total"] == 0
        assert store.events()["total"] == 0
    assert store.health() == {"dropped": 100, "errors": store.health()["errors"], "last_error": "SQLITE_NOTADB"}
    assert store.health()["errors"] == 3                        # one write attempt (then backing off) and two reads
    assert len(_warnings(caplog)) == 1 and str(tmp_path) not in _warnings(caplog)[0]
    store.close()
    assert path.read_bytes() == junk


def test_an_unusable_path_or_schema(tmp_path, caplog):
    (tmp_path / "folder.db").mkdir()
    a = SQLiteDefenseStore(tmp_path / "folder.db")
    started = time.monotonic()
    assert a.record(fetch_event()) is None and a.health()["errors"] == 1
    assert a.health()["last_error"].startswith("SQLITE_CANTOPEN")
    assert time.monotonic() - started < 3                        # not mistaken for a lock and retried
    a.close()

    other = sqlite3.connect(tmp_path / "newer.db")
    other.execute("CREATE TABLE defense_meta (schema_version INTEGER, ruleset_version TEXT)")
    other.execute("INSERT INTO defense_meta VALUES (99, 'x')")
    other.commit()
    other.close()
    b = SQLiteDefenseStore(tmp_path / "newer.db")
    assert b.record(fetch_event()) is None and b.health()["last_error"] == "SchemaVersionError"
    b.close()


def test_a_locked_database_costs_events_not_time_and_recovers(tmp_path):
    path = tmp_path / "x.db"
    store = SQLiteDefenseStore(path, busy_timeout=0.2)
    assert store.record(fetch_event()) is not None
    blocker = sqlite3.connect(path, isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    try:
        started = time.monotonic()
        for _ in range(200):
            assert store.record(fetch_event()) is None
        assert time.monotonic() - started < 3                    # one wait, then writes pause instead of queueing up
        assert store.health() == {"dropped": 200, "errors": 1, "last_error": "SQLITE_BUSY"}
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()
    store._retry_at = 0.0                                        # the pause is over
    assert store.record(fetch_event()) is not None and store.events()["total"] == 2
    store.close()


def test_damaged_and_unknown_rows_are_skipped(tmp_path):
    store = SQLiteDefenseStore(tmp_path / "x.db", clock=Clock())
    store.record(fetch_event())
    store._conn.execute("INSERT INTO defense_events (timestamp, event_type, domain, outcome, provider, challenge_type, "
                        "recommended_action, payload_json) VALUES (?, 'fetch', 'a.example', 'success', 'none', 'none', "
                        "'proceed', '{not json')", (format_timestamp(NOW),))
    store._conn.execute("INSERT INTO defense_events (timestamp, event_type, payload_json) VALUES (?, 'future_kind', '{}')",
                        (format_timestamp(NOW),))
    assert len(store.events()["items"]) == 1
    store.status_summary()
    store.close()
    again = SQLiteDefenseStore(tmp_path / "x.db", clock=Clock())        # pruning on open copes with the unknown kind
    assert len(again.events()["items"]) == 1 and again.health()["errors"] == 0
    again.close()


# ------------------------------------------------------------------------------------------------ somebody else's database
@pytest.mark.parametrize("journal", ["delete", "wal"])
def test_another_applications_database_is_left_alone(tmp_path, journal):
    path = tmp_path / "app.db"
    other = sqlite3.connect(path)
    other.execute(f"PRAGMA journal_mode={journal}")
    other.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT)")
    other.execute("INSERT INTO users (name) VALUES ('kept')")
    other.commit()
    other.close()
    before = path.read_bytes()

    store = SQLiteDefenseStore(path)
    assert store.record(fetch_event()) is None and store.events()["total"] == 0
    assert store.health()["last_error"] == "NotADefenseDatabase" and store.health()["dropped"] == 1
    store.close()

    assert path.read_bytes() == before
    check = sqlite3.connect(path)
    assert check.execute("PRAGMA journal_mode").fetchone()[0] == journal
    assert [r[0] for r in check.execute("SELECT name FROM sqlite_master")] == ["users"]
    check.close()


@pytest.mark.parametrize("prepare", [
    lambda path: path.write_bytes(b""),
    lambda path: sqlite3.connect(path).execute("PRAGMA user_version=7").connection.close(),
], ids=["empty-file", "database-without-tables"])
def test_an_empty_file_is_used(tmp_path, prepare):
    path = tmp_path / "new.db"
    prepare(path)
    store = SQLiteDefenseStore(path, clock=Clock())
    assert store.record(fetch_event()) is not None and store.events()["total"] == 1
    store.close()
    again = SQLiteDefenseStore(path, clock=Clock())              # it is recognised as ours from then on
    assert again.events()["total"] == 1
    again.close()


# ------------------------------------------------------------------------------------------------------------------ fork
def test_fork_hooks_give_the_child_new_locks_thread_and_connection(tmp_path):
    memory = MemoryDefenseStore()
    store = SQLiteDefenseStore(tmp_path / "x.db")
    with DefenseMonitor(store, log_events=False) as monitor:
        monitor.record_proxy("10.0.0.1:1", True)
        assert monitor.flush(5) and store._conn is not None and monitor._executor is not None
        parents_writer = monitor._executor
        locks = (monitor._lock, store._lock, memory._lock)

        prepare_fork()
        assert store._conn is None                               # nothing for a child to inherit
        finish_fork(child=True)
        assert monitor._executor is None and monitor._pending == 0
        assert all(new is not old for new, old in zip((monitor._lock, store._lock, memory._lock), locks))
        assert memory.record(fetch_event()) is not None
        monitor.record_proxy("10.0.0.1:1", True)
        assert monitor.proxies()["items"][0]["requests_total"] == 2 and monitor._executor is not parents_writer
        parents_writer.shutdown()


def test_fork_hooks_in_the_parent_release_the_lock(tmp_path):
    store = SQLiteDefenseStore(tmp_path / "x.db")
    store.record(fetch_event())
    prepare_fork()
    finish_fork(child=False)
    done = []
    thread = threading.Thread(target=lambda: done.append(store.record(fetch_event())), daemon=True)
    thread.start()
    thread.join(10)
    assert done and done[0] is not None
    store.close()


def test_a_connection_that_reaches_a_child_is_parked_not_closed(tmp_path):
    store = SQLiteDefenseStore(tmp_path / "x.db", clock=Clock())
    store.record(fetch_event())
    inherited = store._conn
    store._after_fork(True, False)                               # as when another thread would not let go of the lock
    assert store._conn is None and inherited in stores_module._abandoned
    assert inherited.execute("SELECT 1").fetchone() == (1,)      # never closed
    assert store.record(fetch_event()) is not None and store._conn is not inherited
    store.close()
    stores_module._abandoned.remove(inherited)
    inherited.close()


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork (Linux, macOS)")
def test_a_forked_child_records_and_reads(tmp_path):
    code = textwrap.dedent("""
        import os, sys
        from omniscrape.models import FetchResult
        from omniscrape.observability.defense import DefenseMonitor, SQLiteDefenseStore

        page = FetchResult(url="https://a.example/", status_code=200, html="ok")
        monitor = DefenseMonitor(SQLiteDefenseStore(sys.argv[1]), log_events=False)
        for _ in range(200):
            monitor.record_fetch(page)                       # the writer is busy while we fork
        pid = os.fork()
        if pid == 0:
            monitor.record_fetch(page)
            seen = monitor.status()["totals"]["requests_total"]
            monitor.close()
            os._exit(0 if seen >= 1 else 1)
        _, status = os.waitpid(pid, 0)
        assert os.waitstatus_to_exitcode(status) == 0
        for _ in range(50):
            monitor.record_fetch(page)
        assert monitor.status()["totals"]["requests_total"] == 251
        assert monitor.status()["store"]["errors"] == 0
    """)
    done = subprocess.run([sys.executable, "-c", code, str(tmp_path / "x.db")], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr


def test_queries_never_wait_without_a_limit(tmp_path):
    class Stuck(MemoryDefenseStore):
        blocking = True
        gate = threading.Event()

        def record(self, event):
            self.gate.wait(30)
            return super().record(event)

    monitor = DefenseMonitor(Stuck(), log_events=False)
    monitor.read_timeout = 0.1
    monitor.record_proxy("10.0.0.1:1", True)
    started = time.monotonic()
    assert monitor.status()["totals"]["requests_total"] == 0 and monitor.proxies()["total"] == 0
    assert time.monotonic() - started < 10
    Stuck.gate.set()
    monitor.close()

    store = SQLiteDefenseStore(tmp_path / "x.db", busy_timeout=0.1)
    holding, release = threading.Event(), threading.Event()

    def hold():
        with store._lock:
            holding.set()
            release.wait(30)

    thread = threading.Thread(target=hold, daemon=True)
    thread.start()
    holding.wait(10)
    assert store.events()["total"] == 0 and store.health()["last_error"] == "StoreBusy"
    release.set()
    thread.join(10)
    store.close()


def test_timestamps_of_early_years_keep_their_width_and_retention_is_capped():
    assert format_timestamp(datetime(5, 1, 2, tzinfo=UTC)) == "0005-01-02T00:00:00.000000Z"
    store = MemoryDefenseStore(retention_days=10**9, clock=Clock())
    assert store.describe()["retention_days"] == 3650
    store.record(fetch_event())
    assert store.events()["total"] == 1
