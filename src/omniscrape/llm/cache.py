"""SQLite cache of successful extraction results, so a repeated page costs nothing."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Union

from pydantic import BaseModel

from omniscrape.llm.input import PromptInput
from omniscrape.llm.models import LLMUsage

CACHE_VERSION = 1
DEFAULT_TTL = 30 * 86400.0
_now = time.time        # module-level so tests can patch the clock


@dataclass(frozen=True)
class CacheEntry:
    raw: str
    model: str
    usage: LLMUsage
    created: float


def schema_hash(schema: type[BaseModel]) -> str:
    blob = json.dumps(schema.model_json_schema(), sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def provider_identity(provider: Any) -> str:
    """The *requested* model plus anything that changes answers; never the model a fallback answered with."""
    ident = getattr(provider, "cache_identity", None)
    return str(ident) if ident else f"{getattr(provider, 'name', 'provider')}:{getattr(provider, 'model', '')}"


class LLMCache:
    """One SQLite connection (WAL), guarded by a lock; lookups are single-row primary-key reads."""

    def __init__(self, path: Union[str, Path, None] = None, *, ttl: Optional[float] = DEFAULT_TTL):
        self.ttl = ttl
        if path is None:
            path = Path.home() / ".omniscrape" / "llm_cache.db"
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=5)
        if self.path != ":memory:":
            self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS llm_results (key TEXT PRIMARY KEY, raw TEXT NOT NULL, "
            "model TEXT NOT NULL, usage TEXT NOT NULL, created REAL NOT NULL)"
        )

    @staticmethod
    def make_key(prompt: PromptInput, schema: type[BaseModel], provider: Any) -> str:
        blob = json.dumps(
            {"v": CACHE_VERSION, "prompt": prompt.fingerprint(), "schema": schema_hash(schema),
             "provider": provider_identity(provider)},
            sort_keys=True,
        )
        return hashlib.sha256(blob.encode()).hexdigest()

    def get(self, key: str) -> Optional[CacheEntry]:
        with self._lock:
            row = self._db.execute(
                "SELECT raw, model, usage, created FROM llm_results WHERE key=?", (key,)
            ).fetchone()
            if row is None:
                return None
            raw, model, usage, created = row
            if self.ttl is not None and _now() - created > self.ttl:
                self._db.execute("DELETE FROM llm_results WHERE key=?", (key,))
                return None
        try:
            return CacheEntry(raw, model, LLMUsage.model_validate_json(usage), created)
        except ValueError:
            self.delete(key)
            return None

    def put(self, key: str, raw: str, model: str, usage: LLMUsage) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO llm_results (key, raw, model, usage, created) VALUES (?,?,?,?,?)",
                (key, raw, model, usage.model_dump_json(), _now()),
            )

    def delete(self, key: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM llm_results WHERE key=?", (key,))

    def clear(self) -> None:
        with self._lock:
            self._db.execute("DELETE FROM llm_results")

    def __len__(self) -> int:
        with self._lock:
            return int(self._db.execute("SELECT COUNT(*) FROM llm_results").fetchone()[0])

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def __enter__(self) -> LLMCache:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()
