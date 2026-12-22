"""Priority request queue with fingerprint dedup and optional SQLite persistence (pause/resume).

Higher ``priority`` is served first; ties are FIFO. Pending requests are kept in one heap per site (the URL's
``host[:port]``), so a scheduler can take the best request whose site is ready now: it ``hold``-s a site that has to wait
and ``unhold``-s it later. With a ``path``, every request and its state (pending / done / failed) is stored, so an
interrupted crawl resumes with nothing lost or repeated.
"""

import heapq
import json
import sqlite3
import time
from typing import Any, Optional
from urllib.parse import urlsplit

from omniscrape.crawler.spider import Request
from omniscrape.crawler.urls import fingerprint
from omniscrape.exceptions import ConfigError

_COLUMNS = "fp, url, method, priority, depth, callback, meta, headers, tier, session, body, body_type, dont_filter"
# columns added after the first release of the queue file; older files get them on open
_ADDED = {"tier": "TEXT", "session": "TEXT", "body": "BLOB", "body_type": "TEXT", "final": "TEXT", "cb": "TEXT",
          "dont_filter": "INTEGER",
          "blocked": "INTEGER"}


def site_of(url: str) -> str:
    return urlsplit(url).netloc.lower()


def _encode_body(req: Request) -> tuple[Any, Optional[str]]:
    if req.json is not None:
        return json.dumps(req.json), "json"
    if req.data is None:
        return None, None
    if isinstance(req.data, (bytes, str)):
        return req.data, "raw"
    pairs = req.data.items() if isinstance(req.data, dict) else req.data
    try:
        return json.dumps([[_text(part) for part in pair] for pair in pairs], default=str), "form"
    except UnicodeDecodeError as exc:
        raise ConfigError(f"a form field of {req.url} is bytes that are not UTF-8, which a queue file cannot keep "
                          "(send it as a bytes body instead)") from exc


def _text(value: Any) -> Any:
    """A form key or value as it is saved: bytes become the text they are sent as."""
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8")
    if isinstance(value, (list, tuple)):
        return [_text(item) for item in value]
    return value


def _decode_body(body: Any, kind: Optional[str]) -> dict[str, Any]:
    if kind == "json":
        return {"json": json.loads(body)}
    if kind == "raw":
        return {"data": body}
    if kind == "form":
        pairs = json.loads(body)
        keys = [pair[0] for pair in pairs]
        return {"data": dict(pairs) if len(set(keys)) == len(keys) else [tuple(pair) for pair in pairs]}
    return {}


class RequestQueue:
    def __init__(self, path: Optional[str] = None):
        self.path = path
        self._sites: dict[str, list[tuple[int, int, str]]] = {}     # site -> heap of (-priority, seq, key)
        self._ready: list[tuple[int, int, str]] = []                # (-priority, seq, site) of the sites not held
        self._held: set[str] = set()
        self._requests: dict[str, Request] = {}                     # key -> pending request
        self._seen: set[str] = set()                                # fingerprints
        self.visited: set[tuple[str, str]] = set()                  # (final URL, callback) of parsed pages
        self._meta: dict[str, str] = {}
        self._next_seq = 0
        self._conn: Optional[sqlite3.Connection] = None
        if path:
            self._conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("""CREATE TABLE IF NOT EXISTS requests (
                fp TEXT PRIMARY KEY, url TEXT, method TEXT, priority INTEGER, depth INTEGER,
                callback TEXT, meta TEXT, headers TEXT, state TEXT, seq INTEGER, updated REAL, tier TEXT,
                session TEXT)""")
            columns = {row[1] for row in self._conn.execute("PRAGMA table_info(requests)")}
            for column, kind in _ADDED.items():
                if column not in columns:
                    self._conn.execute(f"ALTER TABLE requests ADD COLUMN {column} {kind}")
            self._conn.execute("CREATE TABLE IF NOT EXISTS crawl_meta (key TEXT PRIMARY KEY, value TEXT)")
            self._load()

    # ------------------------------------------------------------------ persistence
    def _load(self) -> None:
        assert self._conn is not None
        self._meta = dict(self._conn.execute("SELECT key, value FROM crawl_meta").fetchall())
        self._next_seq = (self._conn.execute("SELECT MAX(seq) FROM requests").fetchone()[0] or 0) + 1
        for key, final, cb in self._conn.execute("SELECT fp, final, cb FROM requests").fetchall():
            self._seen.add(key.partition("#")[0])
            if final and cb:
                self.visited.add((final, cb))
                self._seen.add(fingerprint(final))
        self._push_rows("state='pending'")

    def _push_rows(self, where: str) -> int:
        assert self._conn is not None
        rows = self._conn.execute(f"SELECT seq, {_COLUMNS} FROM requests WHERE {where} ORDER BY seq").fetchall()
        for seq, key, url, method, priority, depth, callback, meta, headers, tier, session, body, body_type, again in rows:
            req = Request(url=url, method=method, priority=priority, depth=depth,
                          meta=json.loads(meta or "{}"), headers=json.loads(headers or "{}"),
                          tier=json.loads(tier) if tier else None, session=session or None, dont_filter=bool(again),
                          **_decode_body(body, body_type))
            req.callback_name = callback
            self._push(req, key, seq)
        return len(rows)

    def _row(self, req: Request) -> Optional[tuple[Any, ...]]:
        """The saved columns of a request (without its key). Built before the request is marked as seen, so that one that
        cannot be saved (``TypeError`` / ``ValueError`` / ``ConfigError``) leaves no trace."""
        if self._conn is None:
            return None
        body, body_type = _encode_body(req)
        return (req.url, req.method, req.priority, req.depth, req.callback_name, json.dumps(req.meta, default=str),
                json.dumps(req.headers), json.dumps(req.tier) if req.tier is not None else None, req.session, body,
                body_type, int(req.dont_filter))

    def _save(self, key: str, row: Optional[tuple[Any, ...]], state: str, seq: int) -> None:
        if self._conn is None or row is None:
            return
        self._conn.execute(
            f"INSERT OR REPLACE INTO requests ({_COLUMNS}, state, seq, updated) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (key, *row, state, seq, time.time()),
        )

    def _set_state(self, key: str, state: str) -> None:
        if self._conn is not None:
            self._conn.execute("UPDATE requests SET state=?, updated=? WHERE fp=?", (state, time.time(), key))

    def get_meta(self, name: str) -> Optional[str]:
        return self._meta.get(name)

    def set_meta(self, name: str, value: str) -> None:
        self._meta[name] = value
        if self._conn is not None:
            self._conn.execute("INSERT OR REPLACE INTO crawl_meta (key, value) VALUES (?,?)", (name, value))

    def reset(self) -> None:
        """Forget everything (start a fresh crawl)."""
        for container in (self._sites, self._ready, self._held, self._requests, self._seen, self.visited, self._meta):
            container.clear()
        if self._conn is not None:
            self._conn.execute("DELETE FROM requests")
            self._conn.execute("DELETE FROM crawl_meta")

    def retry_failed(self) -> int:
        """Put the failed requests back in the queue, except the pages that failed because the site blocked them."""
        if self._conn is None:
            return 0
        retryable = "state='failed' AND blocked IS NOT 1"
        count = self._push_rows(retryable)
        self._conn.execute(f"UPDATE requests SET state='pending', updated=? WHERE {retryable}", (time.time(),))
        return count

    # ------------------------------------------------------------------ queue ops
    def _head(self, site: str) -> Optional[tuple[int, int, str]]:
        heap = self._sites.get(site)
        while heap and heap[0][2] not in self._requests:       # dropped entries
            heapq.heappop(heap)
        if not heap:
            self._sites.pop(site, None)
            return None
        return heap[0]

    def _announce(self, site: str) -> None:
        if site not in self._held:
            head = self._head(site)
            if head is not None:
                heapq.heappush(self._ready, (head[0], head[1], site))

    def _push(self, req: Request, key: str, seq: int) -> None:
        self._requests[key] = req
        site = site_of(req.url)
        heap = self._sites.setdefault(site, [])
        heapq.heappush(heap, (-req.priority, seq, key))
        if heap[0][2] == key:
            self._announce(site)

    def _new_entry(self, req: Request) -> Optional[tuple[str, int]]:
        """``(key, seq)`` for a request to be recorded, or ``None`` for a duplicate. Every accepted ``dont_filter`` request
        gets an entry of its own, so several of them for one URL do not replace each other."""
        fp = req.fingerprint()
        if fp in self._seen and not req.dont_filter:
            return None
        seq = self._next_seq
        self._next_seq += 1
        key = f"{fp}#{seq}" if fp in self._seen else fp
        self._seen.add(fp)
        return key, seq

    def add(self, req: Request) -> bool:
        """Queue a request; returns False if an equivalent request was already seen."""
        row = self._row(req)
        entry = self._new_entry(req)
        if entry is None:
            return False
        key, seq = entry
        self._save(key, row, "pending", seq)
        self._push(req, key, seq)
        return True

    def record(self, req: Request, state: str) -> bool:
        """Remember a request that will not be fetched; returns False if it was already seen."""
        row = self._row(req)
        entry = self._new_entry(req)
        if entry is None:
            return False
        self._save(entry[0], row, state, entry[1])
        return True

    def has_seen(self, fp: str) -> bool:
        return fp in self._seen

    def mark_seen(self, fp: str) -> None:
        self._seen.add(fp)

    def pending(self, key: str) -> Optional[Request]:
        return self._requests.get(key)

    def drop(self, key: str) -> None:
        """Remove a pending request that no longer needs fetching."""
        req = self._requests.pop(key, None)
        if req is not None:
            self._set_state(key, "done")
            self._announce(site_of(req.url))

    def next_site(self) -> Optional[tuple[str, Request]]:
        """``(site, request)``: the best request among the sites that are not held. Removes nothing."""
        while self._ready:
            priority, seq, site = self._ready[0]
            head = None if site in self._held else self._head(site)
            if head is None or head[:2] != (priority, seq):
                heapq.heappop(self._ready)
                continue
            return site, self._requests[head[2]]
        return None

    def pop_site(self, site: str) -> Optional[tuple[str, Request]]:
        if self._head(site) is None:
            return None
        key = heapq.heappop(self._sites[site])[2]
        req = self._requests.pop(key)
        self._announce(site)
        return key, req

    def hold(self, site: str) -> None:
        self._held.add(site)

    def unhold(self, site: str) -> None:
        if site in self._held:
            self._held.discard(site)
            self._announce(site)

    def has_site(self, site: str) -> bool:
        return self._head(site) is not None

    def head(self, site: str) -> Optional[Request]:
        """The next request of ``site``, held or not."""
        head = self._head(site)
        return None if head is None else self._requests[head[2]]

    def pop(self) -> Optional[tuple[str, Request]]:
        """The best pending request of all sites, held or not."""
        heads = [(head, site) for site in list(self._sites) if (head := self._head(site)) is not None]
        return self.pop_site(min(heads)[1]) if heads else None

    def has_unfinished(self) -> bool:
        return bool(self._requests)

    def mark_done(self, key: str, *, final: Optional[str] = None, callback: Optional[str] = None) -> None:
        """``final`` / ``callback`` are given for a parsed page, so that a resumed crawl still knows it."""
        if self._conn is not None and final is not None:
            self._conn.execute("UPDATE requests SET state='done', updated=?, final=?, cb=? WHERE fp=?",
                               (time.time(), final, callback, key))
        else:
            self._set_state(key, "done")

    def mark_failed(self, key: str) -> None:
        self._set_state(key, "failed")

    def mark_blocked(self, key: str) -> None:
        """A failure that is a block: stored as ``failed``, and left alone by ``retry_failed``."""
        if self._conn is not None:
            self._conn.execute("UPDATE requests SET state='failed', blocked=1, updated=? WHERE fp=?", (time.time(), key))

    def __len__(self) -> int:
        return len(self._requests)

    def counts(self) -> dict[str, int]:
        if self._conn is None:
            return {"pending": len(self._requests)}
        rows = self._conn.execute("SELECT state, COUNT(*) FROM requests GROUP BY state").fetchall()
        return {state: n for state, n in rows}

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def __del__(self) -> None:  # pragma: no cover - best effort
        try:
            self.close()
        except Exception:
            pass
