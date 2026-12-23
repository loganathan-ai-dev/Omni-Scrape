"""Where monitoring events live: a bounded in-memory store and a bounded SQLite store with the same answers.

Both keep, **per event kind**, the newest ``max_events`` events of the last ``retention_days`` days, so a flood of proxy or
progress events never pushes the fetch history out.

A store may be shared with a forked child: see ``prepare_fork``.

A store never raises from ``record``: a locked, corrupt or unwritable database costs events, not scrapes. The failure is
counted (``health()``), logged at most once a minute, and writes pause for a growing while before the next attempt.
"""

import json
import os
import threading
import time
import weakref
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Optional, Union

from omniscrape.classifier.models import ChallengeType, DefenseProvider
from omniscrape.classifier.signatures import DEFENSE_RULESET_VERSION
from omniscrape.exceptions import ConfigError
from omniscrape.observability import aggregate
from omniscrape.observability.aggregate import Row
from omniscrape.observability.events import (
    EVENT_CRAWL,
    EVENT_FETCH,
    EVENT_MODELS,
    EVENT_PROXY,
    SCHEMA_VERSION,
    CrawlProgressEvent,
    DefenseEvent,
    DefenseOutcome,
    MonitorEvent,
    ProxyEvent,
    format_timestamp,
    normalize_domain,
    parse_timestamp,
    safe_class_name,
)
from omniscrape.observability.logging import get_logger

logger = get_logger("omniscrape.observability.defense")

DEFAULT_RETENTION_DAYS = 7
DEFAULT_MEMORY_EVENTS = 10_000
DEFAULT_SQLITE_EVENTS = 50_000
MAX_RETENTION_DAYS = 3650
Timestamp = Union[str, datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


# ------------------------------------------------------------------------------------------------------------ fork
# A forked child has one thread: a lock another thread held stays locked for ever, a writer thread is gone, and SQLite
# forbids carrying a connection (and the locks it believes it holds) into the child. Objects in ``fork_aware`` are told.
fork_aware: "weakref.WeakSet[Any]" = weakref.WeakSet()       # with _before_fork() -> state, _after_fork(child, state)
_forking = threading.local()


def prepare_fork() -> None:
    _forking.states = [(obj, obj._before_fork()) for obj in list(fork_aware)]


def finish_fork(child: bool) -> None:
    states, _forking.states = getattr(_forking, "states", []), []
    for obj, state in states:
        obj._after_fork(child, state)


if hasattr(os, "register_at_fork"):                          # Linux, macOS
    os.register_at_fork(before=prepare_fork, after_in_parent=lambda: finish_fork(False),
                        after_in_child=lambda: finish_fork(True))


class ThrottledWarning:
    """A warning written at most once per ``interval`` seconds, saying how many were left out."""

    def __init__(self, interval: float = 60.0):
        self.interval = interval
        self._lock = threading.Lock()
        self._next = 0.0
        self._skipped = 0

    def __call__(self, message: str) -> None:
        with self._lock:
            now = time.monotonic()
            if now < self._next:
                self._skipped += 1
                return
            skipped, self._skipped = self._skipped, 0
            self._next = now + self.interval
        logger.warning(f"{message} ({skipped} similar warnings not shown)" if skipped else message)


def _positive_int(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ConfigError(f"{name} must be a positive integer")
    return value


def _bounds(limit: int, offset: int, maximum: int) -> None:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= maximum:
        raise ValueError(f"limit must be between 1 and {maximum}")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("offset must be 0 or more")


class _Filters:
    """The validated filters of an ``events()`` query."""

    def __init__(self, domain: Optional[str], provider: Any, challenge_type: Any, outcome: Any,
                 since: Optional[Timestamp], until: Optional[Timestamp]):
        self.domain = None if domain is None else normalize_domain(domain)
        self.provider = None if provider is None else DefenseProvider(provider).value
        self.challenge_type = None if challenge_type is None else ChallengeType(challenge_type).value
        self.outcome = None if outcome is None else DefenseOutcome(outcome).value
        self.since = None if since is None else parse_timestamp(since)
        self.until = None if until is None else parse_timestamp(until)

    def match(self, event: DefenseEvent) -> bool:
        return ((self.domain is None or event.domain == self.domain)
                and (self.provider is None or event.provider.value == self.provider)
                and (self.challenge_type is None or event.challenge_type.value == self.challenge_type)
                and (self.outcome is None or event.outcome.value == self.outcome)
                and (self.since is None or event.timestamp >= self.since)
                and (self.until is None or event.timestamp <= self.until))


def _row(event: DefenseEvent) -> Row:
    return Row(event.seq, event.timestamp, event.domain, event.outcome.value, event.provider.value, event.challenge_type.value,
               event.http_status, event.recommended_action.value, event.retry_allowed)


class DefenseStore(ABC):
    """A bounded event store. ``record`` is thread-safe and never raises; the queries are plain synchronous calls (use
    ``asyncio.to_thread`` from async code with a database store)."""

    backend = "abstract"
    blocking = False                     # True: ``record`` does I/O, so ``DefenseMonitor`` calls it from its writer thread

    def __init__(self, retention_days: int, max_events: int, clock: Callable[[], datetime]):
        self.retention_days = min(_positive_int("retention_days", retention_days), MAX_RETENTION_DAYS)
        self.max_events = _positive_int("max_events", max_events)
        self.clock = clock
        fork_aware.add(self)

    def _cutoff(self) -> str:
        return format_timestamp(self.clock() - timedelta(days=self.retention_days))

    def _before_fork(self) -> Any:
        return None

    def _after_fork(self, child: bool, state: Any) -> None:
        return None

    # ------------------------------------------------------------------ implemented by the backends
    @abstractmethod
    def record(self, event: MonitorEvent) -> Optional[MonitorEvent]:
        """Store ``event`` and return it with its ``seq``, or ``None`` when it was dropped."""

    @abstractmethod
    def _rows(self) -> list[Row]:
        """The retained fetch events, oldest first."""

    @abstractmethod
    def _events_of(self, event_type: str) -> Sequence[MonitorEvent]:
        """The retained events of one kind, oldest first."""

    @abstractmethod
    def _query(self, filters: _Filters, limit: int, offset: int) -> tuple[int, list[DefenseEvent]]:
        """(number of matching fetch events, one page of them newest first)."""

    def health(self) -> dict[str, Any]:
        return {"dropped": 0, "errors": 0, "last_error": None}

    def close(self) -> None:
        """Release files (the memory store holds none). Safe to call twice."""
        return None

    # ------------------------------------------------------------------ queries
    def describe(self) -> dict[str, Any]:
        """Backend and limits (never a path)."""
        return {"backend": self.backend, "retention_days": self.retention_days, "max_events": self.max_events}

    def status_summary(self) -> dict[str, Any]:
        summary = aggregate.status_summary(self._rows())
        return {"generated_at": format_timestamp(self.clock()), "schema_version": SCHEMA_VERSION,
                "ruleset_version": DEFENSE_RULESET_VERSION, "store": {**self.describe(), **self.health()}, **summary}

    def domains(self, *, limit: int = 50, offset: int = 0, blocked_only: bool = False, provider: Optional[str] = None,
                order: str = "last_seen") -> dict[str, Any]:
        _bounds(limit, offset, 500)
        if order not in aggregate.DOMAIN_ORDERS:
            raise ValueError(f"order must be one of {', '.join(aggregate.DOMAIN_ORDERS)}")
        wanted = None if provider is None else DefenseProvider(provider).value
        return aggregate.domain_page(self._rows(), limit=limit, offset=offset, blocked_only=bool(blocked_only),
                                     provider=wanted, order=order)

    def events(self, *, domain: Optional[str] = None, provider: Optional[str] = None, challenge_type: Optional[str] = None,
               outcome: Optional[str] = None, since: Optional[Timestamp] = None, until: Optional[Timestamp] = None,
               limit: int = 100, offset: int = 0) -> dict[str, Any]:
        """Fetch events newest first; ``since`` / ``until`` are inclusive and need a timezone."""
        _bounds(limit, offset, 1000)
        filters = _Filters(domain, provider, challenge_type, outcome, since, until)
        total, items = self._query(filters, limit, offset)
        return {"total": total, "limit": limit, "offset": offset, "items": items}

    def proxies(self, *, limit: int = 100, offset: int = 0) -> dict[str, Any]:
        _bounds(limit, offset, 1000)
        events = [e for e in self._events_of(EVENT_PROXY) if isinstance(e, ProxyEvent)]
        return aggregate.proxy_page(events, limit=limit, offset=offset)

    def crawl_progress(self, *, run_id: Optional[int] = None, limit: int = 100) -> dict[str, Any]:
        """Crawl progress snapshots, newest first."""
        _bounds(limit, 0, 1000)
        events = [e for e in self._events_of(EVENT_CRAWL)
                  if isinstance(e, CrawlProgressEvent) and (run_id is None or e.run_id == run_id)]
        return {"total": len(events), "limit": limit, "items": events[::-1][:limit]}

    def diagnostics(self, domain: Optional[str] = None) -> dict[str, Any]:
        out: dict[str, Any] = {
            "generated_at": format_timestamp(self.clock()),
            "schema_version": SCHEMA_VERSION,
            "ruleset_version": DEFENSE_RULESET_VERSION,
            "providers": [p.value for p in DefenseProvider if p != DefenseProvider.NONE],
            "challenge_types": [c.value for c in ChallengeType if c != ChallengeType.NONE],
            "store": {**self.describe(), **self.health()},
        }
        if domain is not None:
            name = normalize_domain(domain)
            rows = [row for row in self._rows() if row.domain == name]
            info: dict[str, Any] = {"domain": name, "found": bool(rows)}
            if rows:
                latest = max(rows, key=lambda row: row.seq)
                info["latest"] = aggregate.latest_of(latest)
            out["domain_info"] = info
        return out


class MemoryDefenseStore(DefenseStore):
    """Process-local, thread-safe, bounded. The default."""

    backend = "memory"

    def __init__(self, max_events: int = DEFAULT_MEMORY_EVENTS, retention_days: int = DEFAULT_RETENTION_DAYS,
                 *, clock: Callable[[], datetime] = utc_now):
        super().__init__(retention_days, max_events, clock)
        self._lock = threading.Lock()
        self._kinds: dict[str, deque[MonitorEvent]] = {}
        self._seq = 0

    def _after_fork(self, child: bool, state: Any) -> None:
        if child:
            self._lock = threading.Lock()

    def record(self, event: MonitorEvent) -> Optional[MonitorEvent]:
        kind = getattr(event, "event_type", "")
        cutoff = self._cutoff()
        with self._lock:
            self._seq += 1
            stored = event.model_copy(update={"seq": self._seq})
            events = self._kinds.setdefault(kind, deque())
            events.append(stored)
            while events and (len(events) > self.max_events or events[0].timestamp < cutoff):
                events.popleft()                      # an expired event behind a newer one waits its turn (reads skip it)
        return stored

    def _events_of(self, event_type: str) -> list[MonitorEvent]:
        cutoff = self._cutoff()
        with self._lock:
            return [e for e in self._kinds.get(event_type, ()) if e.timestamp >= cutoff]

    def _fetch_events(self) -> list[DefenseEvent]:
        return [e for e in self._events_of(EVENT_FETCH) if isinstance(e, DefenseEvent)]

    def _rows(self) -> list[Row]:
        return [_row(e) for e in self._fetch_events()]

    def _query(self, filters: _Filters, limit: int, offset: int) -> tuple[int, list[DefenseEvent]]:
        matched = [e for e in reversed(self._fetch_events()) if filters.match(e)]
        return len(matched), matched[offset:offset + limit]


_TABLES = (
    "CREATE TABLE IF NOT EXISTS defense_meta (schema_version INTEGER NOT NULL, ruleset_version TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS defense_events (seq INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT NOT NULL, "
    "event_type TEXT NOT NULL, domain TEXT, outcome TEXT, provider TEXT, challenge_type TEXT, http_status INTEGER, "
    "recommended_action TEXT, retry_allowed INTEGER, payload_json TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS defense_events_kind ON defense_events (event_type, seq)",
    "CREATE INDEX IF NOT EXISTS defense_events_domain ON defense_events (domain)",
    "CREATE INDEX IF NOT EXISTS defense_events_time ON defense_events (timestamp)",
    "CREATE INDEX IF NOT EXISTS defense_events_outcome ON defense_events (outcome)",
    "CREATE INDEX IF NOT EXISTS defense_events_provider ON defense_events (provider)",
)
_PRUNE_EVERY = 200
_MAX_BACKOFF = 30.0


class SchemaVersionError(Exception):
    pass


class NotADefenseDatabase(Exception):
    """The file is a SQLite database of something else."""


# connections a forked child inherited although ``_before_fork`` closes them: SQLite forbids using or even closing them
_abandoned: list[Any] = []


class SQLiteDefenseStore(DefenseStore):
    """A database several processes can write to at once (WAL, ``busy_timeout``).

    Nothing is opened until the first operation. One connection, used under a lock, until ``close()``. A file that is not a
    usable database, or a database that holds other tables and no ``defense_meta``, is left as it is (never deleted, renamed or
    switched to WAL): the store reports the error and drops events."""

    backend = "sqlite"
    blocking = True

    def __init__(self, path: Union[str, "os.PathLike[str]"], retention_days: int = DEFAULT_RETENTION_DAYS,
                 max_events: int = DEFAULT_SQLITE_EVENTS, *, busy_timeout: float = 5.0,
                 clock: Callable[[], datetime] = utc_now):
        super().__init__(retention_days, max_events, clock)
        name = os.fspath(path)
        if not isinstance(name, str) or not name.strip() or name == ":memory:":
            raise ConfigError("the SQLite defense store needs a file path")
        self.path = os.path.abspath(os.path.expanduser(name))
        self.busy_timeout = busy_timeout
        self._lock = threading.RLock()
        self._conn: Any = None
        self._closed = False
        self._since_prune = 0
        self._prune_every = max(1, min(_PRUNE_EVERY, self.max_events // 10))
        self._dropped = 0
        self._errors = 0
        self._last_error: Optional[str] = None
        self._backoff = 0.0
        self._retry_at = 0.0
        self._warn = ThrottledWarning()

    # ------------------------------------------------------------------ connection
    def _connect(self) -> Any:
        if self._conn is not None:
            return self._conn
        if self._closed:
            raise RuntimeError("the store is closed")
        import sqlite3

        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        deadline = time.monotonic() + self.busy_timeout
        while True:
            conn = sqlite3.connect(self.path, timeout=self.busy_timeout, isolation_level=None, check_same_thread=False)
            try:
                self._prepare(conn)
                break
            except sqlite3.OperationalError as exc:
                conn.close()                      # switching to WAL can report "locked" without waiting: try again
                if not any(word in str(exc) for word in ("locked", "busy")) or time.monotonic() >= deadline:
                    raise
                time.sleep(0.02)
            except BaseException:
                conn.close()
                raise
        self._conn = conn
        self._prune()
        return conn

    def _prepare(self, conn: Any) -> None:
        conn.execute(f"PRAGMA busy_timeout={max(0, int(self.busy_timeout * 1000))}")
        tables = {name for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if tables and "defense_meta" not in tables:          # ours are created in one transaction: all or none
            raise NotADefenseDatabase()                      # before anything is changed
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA journal_size_limit=4194304")
        conn.execute("BEGIN IMMEDIATE")
        try:
            for statement in _TABLES:
                conn.execute(statement)
            row = conn.execute("SELECT MAX(schema_version) FROM defense_meta").fetchone()
            if row[0] is None:
                conn.execute("INSERT INTO defense_meta VALUES (?, ?)", (SCHEMA_VERSION, DEFENSE_RULESET_VERSION))
            elif row[0] != SCHEMA_VERSION:
                raise SchemaVersionError()
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise

    def _before_fork(self) -> bool:
        """Wait for a write in progress and close the connection: the next operation reopens it, here and in the child."""
        held = self._lock.acquire(timeout=2 * self.busy_timeout + 1)
        if held:
            self._disconnect()
        return held

    def _after_fork(self, child: bool, state: Any) -> None:
        if child:
            if self._conn is not None:
                _abandoned.append(self._conn)
                self._conn = None
            self._lock = threading.RLock()
            self._warn = ThrottledWarning()
        elif state:
            self._lock.release()

    def _disconnect(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    def _failed(self, exc: BaseException, doing: str) -> None:
        self._errors += 1
        # SQLITE_BUSY, SQLITE_CANTOPEN, SQLITE_FULL, ...: a fixed name, unlike the message, which can hold a path
        self._last_error = getattr(exc, "sqlite_errorname", None) or safe_class_name(exc)
        self._disconnect()                       # the next attempt reopens: the file may have been repaired or replaced
        self._warn(f"defense store could not {doing}: {self._last_error}; scraping is not affected")

    # ------------------------------------------------------------------ writing
    def record(self, event: MonitorEvent) -> Optional[MonitorEvent]:
        with self._lock:
            if self._closed or time.monotonic() < self._retry_at:
                self._dropped += 1
                return None
            try:
                stored = self._insert(event)
            except Exception as exc:
                self._dropped += 1
                self._backoff = min(_MAX_BACKOFF, self._backoff * 2 or 1.0)
                self._retry_at = time.monotonic() + self._backoff
                self._failed(exc, "write an event")
                return None
            self._backoff = self._retry_at = 0.0
            self._since_prune += 1
            if self._since_prune >= self._prune_every:
                try:
                    self._prune()
                except Exception as exc:
                    self._failed(exc, "prune old events")
            return stored

    def _insert(self, event: MonitorEvent) -> MonitorEvent:
        data = event.model_dump(mode="json", exclude={"seq"})
        cursor = self._connect().execute(
            "INSERT INTO defense_events (timestamp, event_type, domain, outcome, provider, challenge_type, http_status, "
            "recommended_action, retry_allowed, payload_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (data["timestamp"], data["event_type"], data.get("domain"), data.get("outcome"), data.get("provider"),
             data.get("challenge_type"), data.get("http_status"), data.get("recommended_action"), data.get("retry_allowed"),
             json.dumps(data, separators=(",", ":"))),
        )
        return event.model_copy(update={"seq": cursor.lastrowid})

    def _prune(self) -> None:
        """Delete what is past retention, then what is past ``max_events`` of each kind."""
        self._since_prune = 0
        conn = self._conn
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("DELETE FROM defense_events WHERE timestamp < ?", (self._cutoff(),))
            for (kind,) in conn.execute("SELECT DISTINCT event_type FROM defense_events").fetchall():
                conn.execute(
                    "DELETE FROM defense_events WHERE event_type = ? AND seq <= (SELECT seq FROM defense_events "
                    "WHERE event_type = ? ORDER BY seq DESC LIMIT 1 OFFSET ?)", (kind, kind, self.max_events))
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise

    # ------------------------------------------------------------------ reading
    def _visible(self, conn: Any, kind: str) -> tuple[list[str], list[Any]]:
        """The WHERE clause of what is retained right now (pruning runs only now and then)."""
        cutoff = self._cutoff()
        row = conn.execute("SELECT seq FROM defense_events WHERE event_type = ? AND timestamp >= ? "
                           "ORDER BY seq DESC LIMIT 1 OFFSET ?", (kind, cutoff, self.max_events)).fetchone()
        return ["event_type = ?", "timestamp >= ?", "seq > ?"], [kind, cutoff, row[0] if row else 0]

    def _read(self, query: Callable[[Any], Any], empty: Any) -> Any:
        """``query(connection)``, or ``empty`` when the database cannot be read (``health()`` then names the error)."""
        if not self._lock.acquire(timeout=2 * self.busy_timeout + 1):     # a query never waits without a limit
            self._last_error = "StoreBusy"
            return empty
        try:
            return query(self._connect())
        except Exception as exc:
            self._failed(exc, "read events")
            return empty
        finally:
            self._lock.release()

    @staticmethod
    def _decode(rows: Sequence[tuple[int, str]], kind: str) -> list[Any]:
        model = EVENT_MODELS[kind]
        out = []
        for seq, payload in rows:
            try:
                out.append(model.model_validate({**json.loads(payload), "seq": seq}))
            except Exception:
                continue                          # a damaged or foreign row is skipped, not fatal
        return out

    def _rows(self) -> list[Row]:
        def query(conn: Any) -> list[Row]:
            where, args = self._visible(conn, EVENT_FETCH)
            rows = conn.execute(
                "SELECT seq, timestamp, domain, outcome, provider, challenge_type, http_status, recommended_action, "
                f"retry_allowed FROM defense_events WHERE {' AND '.join(where)} ORDER BY seq", args).fetchall()
            return [Row._make((*row[:8], None if row[8] is None else bool(row[8]))) for row in rows]

        return self._read(query, [])

    def _events_of(self, event_type: str) -> list[MonitorEvent]:
        def query(conn: Any) -> list[MonitorEvent]:
            where, args = self._visible(conn, event_type)
            rows = conn.execute(f"SELECT seq, payload_json FROM defense_events WHERE {' AND '.join(where)} ORDER BY seq",
                                args).fetchall()
            return self._decode(rows, event_type)

        return self._read(query, [])

    def _query(self, filters: _Filters, limit: int, offset: int) -> tuple[int, list[DefenseEvent]]:
        def query(conn: Any) -> tuple[int, list[DefenseEvent]]:
            where, args = self._visible(conn, EVENT_FETCH)
            for column, value in (("domain", filters.domain), ("provider", filters.provider),
                                  ("challenge_type", filters.challenge_type), ("outcome", filters.outcome)):
                if value is not None:
                    where.append(f"{column} = ?")
                    args.append(value)
            for operator, value in ((">=", filters.since), ("<=", filters.until)):
                if value is not None:
                    where.append(f"timestamp {operator} ?")
                    args.append(value)
            clause = " AND ".join(where)
            total = conn.execute(f"SELECT COUNT(*) FROM defense_events WHERE {clause}", args).fetchone()[0]
            rows = conn.execute(f"SELECT seq, payload_json FROM defense_events WHERE {clause} ORDER BY seq DESC "
                                "LIMIT ? OFFSET ?", [*args, limit, offset]).fetchall()
            return total, self._decode(rows, EVENT_FETCH)

        return self._read(query, (0, []))

    def health(self) -> dict[str, Any]:
        return {"dropped": self._dropped, "errors": self._errors, "last_error": self._last_error}

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._disconnect()
