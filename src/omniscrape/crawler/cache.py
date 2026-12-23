"""A crawl cache in one SQLite file, for ``CrawlEngine(cache=...)``.

Two modes:

* ``"revalidate"`` (default): a page stored with an ``ETag`` or ``Last-Modified`` is asked for again with ``If-None-Match`` /
  ``If-Modified-Since``. On HTTP 304 the stored page is returned with ``response.unchanged`` set, so links are still followed.
  Only pages fetched over HTTP are stored; pages without either header, or with ``Cache-Control: no-store`` or ``Vary: *``,
  are downloaded normally every time.
* ``"replay"`` (development): a stored page is returned without asking the site (``response.from_cache``), a missing one is
  downloaded and stored, browser-rendered pages and ``no-store`` pages included. ``max_age`` seconds limits how old an answer
  may be. robots.txt and sitemaps are still read from the site by the engine.

Only 2xx pages that are not a recognised block are stored, without their cookies, ``Set-Cookie``, ``Link``, redirect and
other secret headers. The key is the URL as requested (without its ``#fragment``), the tier and the engine's ``variant`` (a
digest of the request headers, fetch options and client proxy). ``CrawlEngine`` never asks the cache about a request that
carries cookies, an authorization or a saved login state, and stops using it once a crawl has sent a form. A login made by
opening a link is not recognised: use no cache for such a crawl. With a proxy pool the proxy is not part of the key.
``max_bytes`` limits the stored content; the file itself is somewhat larger.

The file is a cache: delete it at any time. A foreign, locked or corrupt file is left as it is and the crawl goes on without
it (a warning on stderr).
"""

import asyncio
import contextlib
import hashlib
import json
import os
import re
import sqlite3
import time
import zlib
from collections.abc import Awaitable, Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Union
from urllib.parse import parse_qsl, quote, urldefrag, urlsplit

from omniscrape.classifier.detector import diagnose_fetched, needs_rendering, seal_fetched
from omniscrape.classifier.strategies import detected_block
from omniscrape.crawler.spider import Request
from omniscrape.exceptions import ConfigError
from omniscrape.models import FetchResult
from omniscrape.observability.logging import get_logger
from omniscrape.observability.stores import ThrottledWarning

logger = get_logger("omniscrape.crawler.cache")

MODES = ("revalidate", "replay")
_APP_ID = 0x4F6D4331            # "OmC1" in the file header: how our own database is recognised
_LAYOUT = 1                     # of the table and of the key: a file with another number is left alone
_RETRY_S = 5.0                  # after a locked or unwritable database, how long the cache is skipped

# response headers (and query parameters of a URL) whose values are never written to the file
_SECRET = re.compile(r"cookie|auth(?!or(?!iz))|token|secret|session|passw|api[-_]?key|csrf|credential|signature|jwt", re.IGNORECASE)
_SECRET_PARAMETERS = frozenset({"sig", "code", "key", "sid", "jwt", "ticket"})          # exact names, too short to search for
# ... and headers that are cookies, say where the request came from, or carry addresses that may hold such values
_DROPPED_HEADERS = frozenset({"set-cookie", "set-cookie2", "clear-site-data", "www-authenticate", "via", "x-forwarded-for",
                              "link", "location", "content-location", "refresh"})
_REFRESHED_BY_304 = frozenset({"etag", "last-modified", "cache-control", "expires", "date", "vary"})

_SAME_QUERY = "? "              # no real URL ends like this

_CREATE = """CREATE TABLE pages (key TEXT PRIMARY KEY, url TEXT, status INTEGER, headers TEXT, body BLOB, raw BLOB,
    extra TEXT, tier INTEGER, etag TEXT, last_modified TEXT, no_store INTEGER, redirected INTEGER, stored REAL, size INTEGER)"""


class _Foreign(Exception):
    """The file is not a crawl cache of ours (or a damaged one): it is not touched."""


@dataclass
class _Entry:
    url: Optional[str]          # final URL; None: the requested one, and one ending in _SAME_QUERY: with the request's query,
                                # because it holds what may be a secret, so it is not written
    status: int
    headers: dict[str, str]
    html: str
    raw: Optional[bytes]        # the undecoded body, when the request asked for it (``keep_body``)
    extra: dict[str, Any]       # captured network responses and action results
    tier: int
    etag: Optional[str]
    last_modified: Optional[str]
    no_store: bool
    redirected: bool
    stored: float


def _lower(headers: Mapping[str, Any]) -> dict[str, str]:
    return {str(name).lower(): str(value) for name, value in headers.items()}


def _directives(value: str) -> set[str]:
    return {part.strip().split("=", 1)[0].lower() for part in value.split(",") if part.strip()}


def _sent(url: str) -> str:
    """The URL the server is asked for. Nothing else is normalised: ``/docs`` and ``/docs/`` can be two pages, and relative
    links depend on which one it is."""
    return urldefrag(url.strip())[0]


def _key(request: Request, tier: Any, variant: str) -> Optional[str]:
    """What tells this request's answer apart from others, hashed; ``None`` for a URL with a password in it."""
    if "@" in urlsplit(request.url).netloc:
        return None
    identity = json.dumps([_LAYOUT, _sent(request.url), str(tier), variant])
    return hashlib.sha256(identity.encode("utf-8", "surrogatepass")).hexdigest()


def _secret_query(url: str) -> bool:
    return any(name.lower() in _SECRET_PARAMETERS or _SECRET.search(name)
               for name, _ in _query(url))


def _query(url: str) -> list[tuple[str, str]]:
    return parse_qsl(urlsplit(url).query, keep_blank_values=True)


def _final_url(entry: _Entry, requested: str) -> str:
    """The address the stored page ended at, for a request of ``requested``."""
    if entry.url is None:
        return requested
    if not entry.url.endswith(_SAME_QUERY):
        return entry.url
    return entry.url[:-1] + quote(urlsplit(requested.strip()).query, safe="%/?:@!$&'()*+,;=-._~[]")


def _stored_headers(headers: Mapping[str, str]) -> dict[str, str]:
    return {name: value for name, value in headers.items()
            if name.lower() not in _DROPPED_HEADERS and not name.lower().startswith("proxy-")
            and not _SECRET.search(name)}


def _restore(entry: _Entry, url: str, state: str, latency_ms: float = 0.0) -> FetchResult:
    """A ``FetchResult`` that parses and is assessed like the fresh one (cookies are not kept)."""
    verdict = diagnose_fetched(entry.status, entry.headers, entry.html)
    result = FetchResult(url=_final_url(entry, url), status_code=entry.status, headers=dict(entry.headers), html=entry.html,
                         latency_ms=latency_ms, fetcher_tier=entry.tier, defense_detected=verdict.system,
                         block_reason=verdict.reason, **entry.extra)
    result._redirected = entry.redirected
    result._body = entry.raw
    result._cache_state = state
    seal_fetched(result, verdict)
    return result


class CrawlCache:
    """``CrawlEngine(spider, cache=CrawlCache("crawl.cache"))``; see the module docstring for the two modes.

    ``max_pages`` / ``max_bytes`` (of compressed pages) limit the file; the pages stored or confirmed longest ago go first.
    ``max_age`` (replay only): seconds after which a stored page is asked for again. One cache may serve several crawls of
    one process; ``close()`` it (or use ``with``) when they are done."""

    def __init__(self, path: Union[str, "os.PathLike[str]"], mode: str = "revalidate", *, max_age: Optional[float] = None,
                 max_pages: Optional[int] = 100_000, max_bytes: Optional[int] = 500 * 1024 * 1024,
                 busy_timeout: float = 1.0):
        if mode not in MODES:
            raise ConfigError(f"cache mode must be one of {', '.join(MODES)}, got {mode!r}")
        if max_age is not None and (mode != "replay" or isinstance(max_age, bool) or not max_age > 0):
            raise ConfigError("max_age is a positive number of seconds and only used in replay mode")
        for name, value in (("max_pages", max_pages), ("max_bytes", max_bytes)):
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 1):
                raise ConfigError(f"{name} must be a positive integer (or None for no limit)")
        self.path = os.path.abspath(os.path.expanduser(os.fspath(path)))
        self.mode = mode
        self.max_age = max_age
        self.max_pages = max_pages
        self.max_bytes = max_bytes
        self.busy_timeout = busy_timeout
        self._conn: Optional[sqlite3.Connection] = None
        self._thread: Optional[ThreadPoolExecutor] = None
        self._count = 0
        self._size = 0
        self._puts = 0
        self._broken = False
        self._retry_at = 0.0
        self._warn = ThrottledWarning()

    def __enter__(self) -> "CrawlCache":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # ------------------------------------------------------------------ the engine's hook
    async def fetch(self, request: Request, download: Callable[..., Awaitable[FetchResult]], *, tier: Any,
                    variant: str) -> FetchResult:
        """The answer for ``request``: the stored page, or ``await download(extra_headers)``. A problem with the cache never
        fails the page: it is then downloaded as without a cache."""
        key: Optional[str] = None
        entry: Optional[_Entry] = None
        stored: Optional[FetchResult] = None
        replay = self.mode == "replay"
        try:
            key = _key(request, tier, variant)
            entry = await self._run(self._get, key) if key else None
            if entry is not None:                   # restored now, so that nothing can fail after the download
                stored = _restore(entry, request.url, "hit")
                if replay and (self.max_age is None or time.time() - entry.stored <= self.max_age):
                    if not detected_block(stored):  # newer block rules may recognise what an older version stored
                        return stored
        except Exception as exc:
            self._problem(exc)
            entry = stored = None

        conditions: dict[str, str] = {}
        # only a page that came over HTTP: a 304 for the HTML shell says nothing about what a browser rendered
        if entry is not None and entry.tier == 1 and (replay or not entry.no_store):
            if entry.etag:
                conditions["If-None-Match"] = entry.etag
            if entry.last_modified:
                conditions["If-Modified-Since"] = entry.last_modified
        result = await (download(conditions) if conditions else download())
        if key is None:
            return result
        if conditions and result.status_code == 304 and not detected_block(result):
            assert entry is not None
            if _sent(result.url) == _sent(_final_url(entry, request.url)):
                return await self._unchanged(key, entry, request, result)
            result = await download()               # it now redirects elsewhere: the 304 was about another page
        try:
            await self._remember(key, request, result, tier)
        except Exception as exc:
            self._problem(exc)
        return result

    async def _unchanged(self, key: str, entry: _Entry, request: Request, answer: FetchResult) -> FetchResult:
        fresh = {name: value for name, value in _stored_headers(answer.headers).items() if name.lower() in _REFRESHED_BY_304}
        replaced = {name.lower() for name in fresh}
        entry.headers = {**{k: v for k, v in entry.headers.items() if k.lower() not in replaced}, **fresh}
        low = _lower(entry.headers)
        entry.etag, entry.last_modified = low.get("etag"), low.get("last-modified")
        entry.no_store = "no-store" in _directives(low.get("cache-control", ""))
        try:
            if answer._cache_state == "personal":
                pass                    # asked around a login: nothing it says goes into the file
            elif entry.no_store and self.mode != "replay":
                await self._run(self._delete, key)
            else:
                await self._run(self._touch, key, entry)
        except Exception as exc:
            self._problem(exc)
        return _restore(entry, request.url, "unchanged", answer.latency_ms)

    async def _remember(self, key: str, request: Request, result: FetchResult, tier: Any) -> None:
        if result._cache_state == "personal":           # downloaded around a login (e.g. a retry after a form was sent)
            return
        status = result.status_code
        if status in (404, 410):
            await self._run(self._delete, key)          # gone: a later replay must not bring it back
            return
        if not 200 <= status < 300 or status == 206 or detected_block(result):
            return                                      # an error or a block says nothing about the stored page
        entry = self._entry(request, result, tier)
        if entry is None:
            await self._run(self._delete, key)          # the stored page is out of date
        else:
            await self._run(self._put, key, entry)

    def _entry(self, request: Request, result: FetchResult, tier: Any) -> Optional[_Entry]:
        """What to store for a good page, or ``None`` if this one is not to be kept."""
        if result.warnings or result.screenshot is not None or result.pdf is not None:
            return None                                 # e.g. a page that could not be rendered
        url: Optional[str] = result.url
        if "@" in urlsplit(result.url).netloc:
            return None
        if _secret_query(result.url):
            if _query(result.url) != _query(request.url):
                return None                             # it was redirected to an address that must not be written
            # the query of the request: only its hash is in the file
            url = None if _sent(result.url) == _sent(request.url) else urlsplit(result.url)._replace(query="", fragment="").geturl() + _SAME_QUERY
        headers = _stored_headers(result.headers)
        low = _lower(result.headers)
        # automatic rendering was due but did not happen (the browser budget was used up): a 304 would keep serving the shell
        if tier is None and result.fetcher_tier == 1 and needs_rendering(result.html, low.get("content-type")).needs_js:
            return None
        etag, modified = low.get("etag"), low.get("last-modified")
        no_store = "no-store" in _directives(low.get("cache-control", ""))
        if self.mode != "replay" and (result.fetcher_tier != 1 or not (etag or modified) or no_store
                                      or "*" in _directives(low.get("vary", ""))):
            return None
        extra = {name: value for name in ("network", "action_results") if (value := getattr(result, name))}
        return _Entry(url, result.status_code, headers, result.html, result._body, extra, result.fetcher_tier, etag, modified,
                      no_store, result._redirected, time.time())

    # ------------------------------------------------------------------ the database (in the cache's own thread)
    async def _run(self, operation: Callable[..., Any], *args: Any) -> Any:
        """``operation(connection, *args)`` off the event loop; ``None`` when the cache cannot be used. Never raises."""
        if self._broken or time.monotonic() < self._retry_at:
            return None
        if self._thread is None:
            self._thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="omniscrape-cache")
        return await asyncio.get_running_loop().run_in_executor(self._thread, self._guarded, operation, args)

    def _guarded(self, operation: Callable[..., Any], args: tuple[Any, ...]) -> Any:
        if self._broken or time.monotonic() < self._retry_at:
            return None
        try:
            return operation(self._connect(), *args)
        except _Foreign as exc:
            self._broken = True
            self._warn(f"crawl cache not used, {self.path} {exc}; the file is left as it is")
        except sqlite3.OperationalError as exc:             # locked, read-only, disk full: try again later
            self._retry_at = time.monotonic() + _RETRY_S
            self._warn(f"crawl cache skipped for {_RETRY_S:.0f}s ({self.path}: {exc})")
        except sqlite3.DatabaseError as exc:
            self._broken = True
            self._warn(f"crawl cache not used, {self.path} is damaged ({exc}); delete it to start a new one")
        except Exception as exc:                            # a cache must never break the crawl
            self._problem(exc)
        return None

    def _problem(self, exc: Exception) -> None:
        self._warn(f"crawl cache error for {self.path}: {type(exc).__name__}: {exc}")

    def _check_file(self) -> bool:
        """``False`` for a file to be created, ``True`` for our own; ``_Foreign`` for anything else, without changing it."""
        path = Path(self.path)
        if path.is_dir():
            raise _Foreign("is a directory")
        if not path.exists() or path.stat().st_size == 0:
            return False
        if path.stat().st_size < 512:                       # too small for any database
            raise _Foreign("is not a crawl cache")
        uri = path.as_uri()
        if not uri.startswith("file:///"):                  # a Windows network share: SQLite wants an empty authority
            uri = "file:////" + uri[len("file://"):]
        probe = sqlite3.connect(uri + "?mode=ro&immutable=1", uri=True)             # no locks, no journal files
        try:
            marks = (probe.execute("PRAGMA application_id").fetchone()[0], probe.execute("PRAGMA user_version").fetchone()[0])
        except sqlite3.DatabaseError as exc:
            raise _Foreign(f"is not a crawl cache ({exc})") from exc
        finally:
            probe.close()
        if marks != (_APP_ID, _LAYOUT):
            raise _Foreign("is not a crawl cache of this version")
        return True

    def _connect(self) -> sqlite3.Connection:
        if self._conn is not None:
            return self._conn
        ours = self._check_file()
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=self.busy_timeout, isolation_level=None, check_same_thread=False)
        try:
            if ours:
                if conn.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
                    raise _Foreign("is damaged (delete it to start a new one)")
            else:
                conn.execute("BEGIN IMMEDIATE")             # the mark and the table appear together, or not at all
                if not conn.execute("SELECT 1 FROM sqlite_master").fetchone():
                    conn.execute(f"PRAGMA application_id={_APP_ID}")
                    conn.execute(f"PRAGMA user_version={_LAYOUT}")
                    conn.execute(_CREATE)
                    conn.execute("CREATE INDEX pages_stored ON pages (stored, size)")
                elif conn.execute("PRAGMA application_id").fetchone()[0] != _APP_ID:   # created by another program just now
                    raise _Foreign("is not a crawl cache")
                conn.execute("COMMIT")
                if os.name == "posix":
                    os.chmod(self.path, 0o600)              # pages may be private
            conn.execute("PRAGMA journal_mode=WAL")         # after the mark, which must be in the main file
            conn.execute("PRAGMA synchronous=NORMAL")
            self._measure(conn)
            if self._over():                                # reopened with smaller limits: give the space back
                self._trim(conn)
                with contextlib.suppress(sqlite3.OperationalError):     # another program is using the file
                    conn.execute("VACUUM")
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except BaseException:
            conn.close()
            raise
        self._conn = conn
        return conn

    def _measure(self, conn: sqlite3.Connection) -> None:
        self._count, self._size = conn.execute("SELECT COUNT(*), COALESCE(SUM(size), 0) FROM pages").fetchone()

    def _get(self, conn: sqlite3.Connection, key: str) -> Optional[_Entry]:
        row = conn.execute("SELECT url, status, headers, body, raw, extra, tier, etag, last_modified, no_store, redirected, "
                           "stored FROM pages WHERE key = ?", (key,)).fetchone()
        if row is None:
            return None
        try:
            url, status, headers, body, raw, extra, tier, etag, modified, no_store, redirected, stored = row
            return _Entry(url, status, json.loads(headers), zlib.decompress(body).decode("utf-8", "surrogatepass"),
                          None if raw is None else zlib.decompress(raw), json.loads(extra) if extra else {}, tier, etag,
                          modified, bool(no_store), bool(redirected), stored)
        except (zlib.error, ValueError, TypeError):
            logger.debug("crawl cache: a damaged row is ignored")
            return None

    def _put(self, conn: sqlite3.Connection, key: str, entry: _Entry) -> None:
        headers = json.dumps(entry.headers)
        body = zlib.compress(entry.html.encode("utf-8", "surrogatepass"))
        raw = None if entry.raw is None else zlib.compress(entry.raw)
        try:
            extra = json.dumps(entry.extra) if entry.extra else None
        except (TypeError, ValueError):                     # a script result that is not JSON cannot be restored
            self._delete(conn, key)
            return
        size = len(headers) + len(body) + len(raw or b"") + len(extra or "")
        if self.max_bytes is not None and size > self.max_bytes:
            self._delete(conn, key)
            return
        old = conn.execute("SELECT size FROM pages WHERE key = ?", (key,)).fetchone()
        conn.execute("INSERT OR REPLACE INTO pages VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (key, entry.url, entry.status, headers, body, raw, extra, entry.tier, entry.etag, entry.last_modified,
                      int(entry.no_store), int(entry.redirected), entry.stored, size))
        self._count += old is None
        self._size += size - (old[0] if old else 0)
        self._puts += 1
        if self._puts % 256 == 0:                           # another process may share the file
            self._measure(conn)
        self._trim(conn)

    def _over(self) -> bool:
        return ((self.max_pages is not None and self._count > self.max_pages)
                or (self.max_bytes is not None and self._size > self.max_bytes))

    def _trim(self, conn: sqlite3.Connection) -> None:
        """Remove the oldest pages until the limits hold."""
        while self._over():
            oldest = conn.execute("SELECT key FROM pages ORDER BY stored, rowid LIMIT 1").fetchone()
            if oldest is None:
                self._measure(conn)
                return
            self._delete(conn, oldest[0])

    def _touch(self, conn: sqlite3.Connection, key: str, entry: _Entry) -> None:
        conn.execute("UPDATE pages SET headers = ?, etag = ?, last_modified = ?, no_store = ?, stored = ? WHERE key = ?",
                     (json.dumps(entry.headers), entry.etag, entry.last_modified, int(entry.no_store), time.time(), key))

    def _delete(self, conn: sqlite3.Connection, key: str) -> None:
        old = conn.execute("SELECT size FROM pages WHERE key = ?", (key,)).fetchone()
        if old:
            conn.execute("DELETE FROM pages WHERE key = ?", (key,))
            self._count -= 1
            self._size -= old[0]

    def close(self) -> None:
        """Close the file. The cache opens it again if it is used afterwards."""
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.shutdown(wait=True)                      # first: a waiting operation must not reopen the file
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error as exc:
                logger.warning(f"closing the crawl cache failed: {exc}")
