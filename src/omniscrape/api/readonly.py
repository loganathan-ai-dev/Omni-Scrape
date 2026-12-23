"""The server's view of a SQLite monitoring database that other processes write.

``SQLiteDefenseStore`` creates the file, switches it to WAL and deletes what is past *its own* retention, which a reader must
not do: the writer's limits may be larger. This store opens the database read-only, once per query (so a database that is
created, replaced or repaired while the server runs is picked up), and says when it cannot read it instead of answering
with nothing.

With no ``-wal`` or ``-journal`` file beside it, nobody is writing and everything is in the database file itself. A plain
read-only open would still create ``-wal`` and ``-shm`` there, and fail where the folder cannot be written, so the file is
then opened as ``immutable``. SQLite takes no lock for that, so the answer is only used if the file did not change while it
was read and no writer appeared; otherwise it is read again the ordinary way."""

import os
import threading
import time
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

from omniscrape.classifier.models import ChallengeType, DefenseProvider, RecommendedAction
from omniscrape.observability.aggregate import Row
from omniscrape.observability.events import (
    _TIMESTAMP,
    SCHEMA_VERSION,
    DefenseOutcome,
    MonitorEvent,
    normalize_domain,
    safe_class_name,
)
from omniscrape.observability.stores import NotADefenseDatabase, SchemaVersionError, SQLiteDefenseStore

_BUSY_TIMEOUT = 2.0
_TICK_S = 0.05            # file times advance in steps (about 16 ms on Windows): two writes within one look like one
_OUTCOMES = frozenset(o.value for o in DefenseOutcome)
_PROVIDERS = frozenset(p.value for p in DefenseProvider)
_CHALLENGES = frozenset(c.value for c in ChallengeType)
_ACTIONS = frozenset(a.value for a in RecommendedAction)
# a database holds few hosts in many rows; typed, so that a number is never answered from a string's entry
_domain = lru_cache(maxsize=4096, typed=True)(normalize_domain)


class StoreUnavailable(Exception):
    """The database exists but cannot be read now. ``reason`` is a fixed name (``SQLITE_BUSY``...), never a message."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _clean(row: Row) -> Optional[Row]:
    """A row as the library writes it, or ``None``: the summaries read columns directly, so a file that was edited by hand
    must not put arbitrary text into an answer."""
    if not (row.outcome in _OUTCOMES and row.provider in _PROVIDERS and row.challenge_type in _CHALLENGES
            and row.recommended_action in _ACTIONS and isinstance(row.timestamp, str) and _TIMESTAMP.fullmatch(row.timestamp)):
        return None
    status = row.http_status
    return row._replace(domain=_domain(row.domain),
                        http_status=status if isinstance(status, int) and 0 < status <= 999 else None)


class ReadOnlyDefenseStore(SQLiteDefenseStore):
    """The queries of ``SQLiteDefenseStore`` on a database that is never created, changed or pruned here. A missing or still
    empty file has no events; an unusable one raises ``StoreUnavailable``. ``retention_days`` and ``max_events`` only limit
    what is shown."""

    def __init__(self, path: str, **limits: Any):
        limits.setdefault("busy_timeout", _BUSY_TIMEOUT)
        super().__init__(path, **limits)
        # one query at a time: each holds up to max_events rows, and in parallel they are slower as well as larger
        self._gate = threading.Lock()

    def _after_fork(self, child: bool, state: Any) -> None:
        super()._after_fork(child, state)
        if child:
            self._gate = threading.Lock()

    def record(self, event: MonitorEvent) -> Optional[MonitorEvent]:
        return None

    def exists(self) -> bool:
        return os.path.exists(self.path)

    def check(self) -> None:
        """Raise ``StoreUnavailable`` if there is a file and it cannot be read as a monitoring database."""
        self._read(None, None)

    def _uri(self) -> str:
        uri = Path(self.path).as_uri()
        if uri.startswith("file://") and not uri.startswith("file:///"):      # a Windows network share
            uri = "file:////" + uri[len("file://"):]
        return uri + "?mode=ro"

    def _stamp(self) -> Optional[tuple[int, int]]:
        try:
            info = os.stat(self.path)
        except OSError:
            return None
        return info.st_size, info.st_mtime_ns

    def _open(self, query: Optional[Callable[[Any], Any]], empty: Any, *, immutable: bool) -> Any:
        import sqlite3

        uri = self._uri() + ("&immutable=1" if immutable else "")
        conn = sqlite3.connect(uri, uri=True, timeout=self.busy_timeout, isolation_level=None)
        try:
            # a locked database is waited for here, before the gate: it must not hold up the other requests
            tables = {name for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if not tables:
                return empty
            if "defense_meta" not in tables:
                raise NotADefenseDatabase()
            if conn.execute("SELECT MAX(schema_version) FROM defense_meta").fetchone()[0] != SCHEMA_VERSION:
                raise SchemaVersionError()
            if query is None:
                return empty
            with self._gate:
                return query(conn)
        finally:
            conn.close()

    def _answer(self, query: Optional[Callable[[Any], Any]], empty: Any) -> Any:
        import sqlite3

        wal = self.path + "-wal"
        if not (os.path.exists(wal) or os.path.exists(self.path + "-journal")):
            before = self._stamp()
            if before is not None and 0 <= (age := time.time() - before[1] / 1e9) < _TICK_S:
                time.sleep(_TICK_S - age)         # written just now: another write must get another time
                before = self._stamp()
            result, failure = None, None
            try:
                result = self._open(query, empty, immutable=True)
            except Exception as exc:
                failure = exc
            if self._stamp() == before and not os.path.exists(wal):
                if failure is None:
                    return result
                if not isinstance(failure, sqlite3.DatabaseError):
                    raise failure
        return self._open(query, empty, immutable=False)

    def _read(self, query: Optional[Callable[[Any], Any]], empty: Any) -> Any:
        if not self.exists():
            self._last_error = None
            return empty
        try:
            result = self._answer(query, empty)
        except Exception as exc:
            reason = getattr(exc, "sqlite_errorname", None) or safe_class_name(exc)
            self._errors += 1
            self._last_error = reason
            self._warn(f"the monitoring database could not be read: {reason}")
            raise StoreUnavailable(reason) from None
        self._last_error = None
        return result

    def _rows(self) -> list[Row]:
        return [clean for clean in map(_clean, super()._rows()) if clean is not None]
