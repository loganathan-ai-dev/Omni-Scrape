"""Opt-in monitoring of fetch outcomes: ``DefenseMonitor`` and its configuration.

Nothing imports this module unless monitoring is asked for, so it costs nothing when off; a caller's whole cost of a disabled
monitor is ``if monitor is not None``.

    monitor = DefenseMonitor(MemoryDefenseStore())          # or SQLiteDefenseStore("defense.db")
    monitor.record_fetch(result, url=url)                   # or an exception
    monitor.status()

The ``record_*`` methods are plain calls that are safe on an event loop: a memory store is updated in place, a database store
is written by one background thread (no SQLite call on the caller's thread). They never raise. What is stored is described in
``observability.events``: never page text, ``legacy.evidence``, URL paths or queries, cookies, headers, exception messages or
proxy credentials. The full host name and an exception's class name are stored, so a secret used as a subdomain would be kept.

Environment (see ``monitor_from_settings``): ``OMNISCRAPE_DEFENSE_MONITOR``, ``OMNISCRAPE_DEFENSE_DB``,
``OMNISCRAPE_DEFENSE_STORE``, ``OMNISCRAPE_DEFENSE_RETENTION_DAYS``, ``OMNISCRAPE_DEFENSE_MAX_EVENTS``.
``OMNISCRAPE_DEFENSE_MONITOR=0`` keeps monitoring off even when a database is configured.
"""

import logging
import os
import threading
from collections.abc import Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Optional, Union

from omniscrape.classifier.detector import assess_result, detect_auth_expiry
from omniscrape.classifier.models import ChallengeType, DefenseAssessment, RecommendedAction
from omniscrape.exceptions import CircuitBreakerOpenError, ConfigError, NetworkError
from omniscrape.models import FetchResult
from omniscrape.observability.events import (
    SCHEMA_VERSION,
    CrawlProgressEvent,
    DefenseEvent,
    DefenseOutcome,
    MonitorEvent,
    ProxyEvent,
    ProxyOutcome,
    format_timestamp,
    mask_proxy_id,
    normalize_domain,
    safe_class_name,
)
from omniscrape.observability.logging import get_logger
from omniscrape.observability.metrics import global_metrics
from omniscrape.observability.stores import (
    DEFAULT_MEMORY_EVENTS,
    DEFAULT_RETENTION_DAYS,
    DEFAULT_SQLITE_EVENTS,
    DefenseStore,
    MemoryDefenseStore,
    SQLiteDefenseStore,
    ThrottledWarning,
    fork_aware,
)
from omniscrape.observability.suppress import monitoring_suppressed, suppress_defense_monitoring
from omniscrape.recovery import RecoveryAdvisor, RecoveryCatalog

__all__ = [
    "SCHEMA_VERSION",
    "CrawlProgressEvent",
    "DefenseEvent",
    "DefenseMonitor",
    "DefenseOutcome",
    "DefenseSettings",
    "DefenseStore",
    "MemoryDefenseStore",
    "ProxyEvent",
    "ProxyOutcome",
    "SQLiteDefenseStore",
    "mask_proxy_id",
    "monitor_from_settings",
    "monitoring_suppressed",
    "normalize_domain",
    "outcome_for",
    "reset_default_monitor",
    "settings_from_env",
    "store_from_settings",
    "suppress_defense_monitoring",
]

logger = get_logger("omniscrape.observability.defense")

ENV_ENABLE = "OMNISCRAPE_DEFENSE_MONITOR"
ENV_STORE = "OMNISCRAPE_DEFENSE_STORE"
ENV_DB = "OMNISCRAPE_DEFENSE_DB"
ENV_RETENTION = "OMNISCRAPE_DEFENSE_RETENTION_DAYS"
ENV_MAX_EVENTS = "OMNISCRAPE_DEFENSE_MAX_EVENTS"
_TRUE = frozenset({"1", "true", "on", "yes"})
_FALSE = frozenset({"0", "false", "off", "no"})


def outcome_for(assessment: DefenseAssessment, *, auth_expired: bool = False) -> DefenseOutcome:
    """The outcome of a final response, first match wins."""
    status = assessment.http_status
    if auth_expired:
        return DefenseOutcome.AUTH_EXPIRED
    if assessment.blocked:
        limited = assessment.challenge_type == ChallengeType.RATE_LIMIT
        return DefenseOutcome.RATE_LIMITED if limited else DefenseOutcome.BLOCKED
    if status == 429:
        return DefenseOutcome.RATE_LIMITED
    if 500 <= status < 600:
        return DefenseOutcome.SERVER_ERROR
    if status == 401:
        return DefenseOutcome.AUTH_REQUIRED
    if 200 <= status < 400:
        return DefenseOutcome.SUCCESS
    return DefenseOutcome.OTHER_ERROR


class DefenseMonitor:
    """Builds sanitised events and hands them to a store.

    ``store=None`` picks one from the environment (memory unless a database is configured). ``enabled=False`` makes every
    ``record_*`` a no-op. ``max_pending`` bounds the events waiting for a database writer; beyond it they are dropped and counted.
    The queries wait at most ``read_timeout`` seconds for pending writes, then answer with what is there.
    """

    read_timeout = 10.0

    def __init__(self, store: Optional[DefenseStore] = None, *, enabled: bool = True,
                 catalog: Optional[RecoveryCatalog] = None, log_events: bool = True, max_pending: int = 10_000):
        if store is None:
            settings = settings_from_env()
            store = store_from_settings(settings) if settings else MemoryDefenseStore()
        self.store = store
        self.enabled = enabled
        self.log_events = log_events
        if catalog is None:
            catalog = RecoveryCatalog.from_env() if enabled else RecoveryCatalog()
        self.advisor = RecoveryAdvisor(catalog)
        self.max_pending = max_pending
        self._lock = threading.Lock()
        self._executor: Optional[ThreadPoolExecutor] = None
        self._pending = 0
        self._dropped = 0
        self._closed = False
        self._warn = ThrottledWarning()
        fork_aware.add(self)

    def _before_fork(self) -> None:
        return None

    def _after_fork(self, child: bool, state: Any) -> None:
        """The writer thread does not exist in a forked child: start over with an empty queue (the parent writes its own)."""
        if child:
            self._lock, self._executor, self._pending = threading.Lock(), None, 0
            self._warn = ThrottledWarning()

    @property
    def closed(self) -> bool:
        return self._closed

    def _active(self) -> bool:
        return self.enabled and not self._closed

    def _problem(self, doing: str, exc: BaseException) -> None:
        with self._lock:
            self._dropped += 1
        self._warn(f"defense monitoring could not {doing}: {safe_class_name(exc)}; scraping is not affected")

    # ------------------------------------------------------------------ recording
    def record_fetch(self, result_or_exception: Union[FetchResult, BaseException], *, url: str = "",
                     latency_ms: Optional[float] = None, tier: Optional[int] = None,
                     has_state: bool = False) -> Optional[DefenseEvent]:
        """One logical fetch: its final result, or the exception that ended it. ``url`` is the URL that was asked for (only
        its host name is kept); ``has_state`` says a saved session with cookies for that host was supplied. Returns the event
        (``seq`` 0 when it is written in the background), or ``None`` when nothing is recorded."""
        if not self._active() or monitoring_suppressed():
            return None
        try:
            if isinstance(result_or_exception, BaseException):
                event = self._exception_event(result_or_exception, url, latency_ms, tier)
            else:
                event = self._result_event(result_or_exception, url, latency_ms, tier, bool(has_state))
            self._observe(event)
            stored = self._write(event)
        except Exception as exc:
            self._problem("record a fetch", exc)
            return None
        return stored if isinstance(stored, DefenseEvent) else event

    def record_exception(self, exc: BaseException, url: str = "", latency_ms: Optional[float] = None,
                         tier: Optional[int] = None) -> Optional[DefenseEvent]:
        """A fetch that raised. Only the exception's class name is kept."""
        return self.record_fetch(exc, url=url, latency_ms=latency_ms, tier=tier)

    def record_proxy(self, proxy_id: str, outcome: Union[ProxyOutcome, str, bool],
                     latency_ms: Optional[float] = None) -> None:
        """Health of one proxy after one request. ``proxy_id`` should be masked already (``mask_proxy_id`` is applied again);
        ``outcome`` is a ``ProxyOutcome`` or ``True`` / ``False``."""
        if not self._active():
            return
        try:
            if isinstance(outcome, bool):
                outcome = ProxyOutcome.SUCCESS if outcome else ProxyOutcome.FAILURE
            self._write(ProxyEvent(timestamp=self._now(), proxy_id=proxy_id, outcome=ProxyOutcome(outcome),
                                   latency_ms=latency_ms))
            global_metrics.inc("defense.proxy_events_total")
        except Exception as exc:
            self._problem("record a proxy result", exc)

    def record_crawl_progress(self, counters: Mapping[str, Any], *, run_id: int = 0, final: bool = False) -> None:
        """A snapshot of a crawl's counters (``CrawlStats.to_dict()`` can be passed as it is: only counters are kept)."""
        if not self._active():
            return
        try:
            self._write(CrawlProgressEvent(timestamp=self._now(), run_id=run_id, final=final, counters=dict(counters)))
        except Exception as exc:
            self._problem("record crawl progress", exc)

    def _now(self) -> str:
        return format_timestamp(self.store.clock())

    def _result_event(self, result: FetchResult, url: str, latency_ms: Optional[float], tier: Optional[int],
                      has_state: bool) -> DefenseEvent:
        assessment = assess_result(result)
        expiry = detect_auth_expiry(result, url or result.url, has_state) if has_state else None
        expired = bool(expiry and expiry.expired)
        outcome = outcome_for(assessment, auth_expired=expired)
        primary, alternatives = self.advisor.actions(outcome if expired else assessment, has_state)
        return DefenseEvent(
            timestamp=self._now(),
            domain=normalize_domain(url or result.url, require_scheme=True),
            outcome=outcome,
            provider=assessment.provider,
            challenge_type=assessment.challenge_type,
            kind=assessment.kind,
            confidence=assessment.confidence,
            http_status=assessment.http_status,
            recommended_action=primary,
            alternative_actions=alternatives,
            retry_allowed=assessment.retry_allowed and not expired,      # a retry cannot renew the session
            tier=result.fetcher_tier if tier is None else tier,
            latency_ms=result.latency_ms if latency_ms is None else latency_ms,
            rule_ids=[item.rule_id for item in assessment.evidence],       # ids only: never legacy.evidence
            auth_expired=expired,
        )

    def _exception_event(self, exc: BaseException, url: str, latency_ms: Optional[float],
                         tier: Optional[int]) -> DefenseEvent:
        if isinstance(exc, (NetworkError, TimeoutError, ConnectionError)):
            outcome = DefenseOutcome.NETWORK_ERROR
        else:
            outcome = DefenseOutcome.OTHER_ERROR
        alternatives: list[RecommendedAction] = []
        if isinstance(exc, CircuitBreakerOpenError):
            primary = RecommendedAction.BACKOFF
        else:
            primary, alternatives = self.advisor.actions(outcome)
        return DefenseEvent(
            timestamp=self._now(),
            domain=normalize_domain(url, require_scheme=True),
            outcome=outcome,
            recommended_action=primary,
            alternative_actions=alternatives,
            tier=tier,
            latency_ms=latency_ms,
            error_type=safe_class_name(exc),
        )

    def _observe(self, event: DefenseEvent) -> None:
        """Counters and one structured log line on stderr (successes at DEBUG)."""
        global_metrics.inc("defense.requests_total")
        global_metrics.inc(f"defense.outcome.{event.outcome.value}")
        success = event.outcome == DefenseOutcome.SUCCESS
        if success:
            global_metrics.inc("defense.success_total")
        if event.provider.value != "none":
            global_metrics.inc(f"defense.provider.{event.provider.value}")
        if event.latency_ms is not None:
            global_metrics.observe_latency("defense.latency_ms", event.latency_ms)
        level = logging.DEBUG if success else logging.INFO
        if self.log_events and logger.isEnabledFor(level):
            logger.log(level, "defense event", extra={"extra": event.model_dump(mode="json", exclude={"seq"})})

    def _write(self, event: MonitorEvent) -> Optional[MonitorEvent]:
        if not self.store.blocking:
            return self.store.record(event)
        with self._lock:
            if self._closed or self._pending >= self.max_pending:
                self._dropped += 1
                full = True
            else:
                full = False
                if self._executor is None:
                    self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="omniscrape-defense")
                self._pending += 1
                future = self._executor.submit(self.store.record, event)
        if full:
            self._warn("defense monitoring is dropping events: the store cannot keep up")
        else:
            future.add_done_callback(self._done)        # outside the lock: it may run at once, on this thread
        return None

    def _done(self, future: "Future[Any]") -> None:
        with self._lock:
            self._pending -= 1

    # ------------------------------------------------------------------ reading
    def flush(self, timeout: Optional[float] = None) -> bool:
        """Wait until the events recorded so far are written. False if that did not happen within ``timeout``."""
        with self._lock:
            executor = self._executor
        if executor is None:
            return True
        try:
            executor.submit(int).result(timeout)
        except RuntimeError:
            return True                       # already shut down, which drained it
        except TimeoutError:
            return False
        return True

    def status(self) -> dict[str, Any]:
        """Totals, providers and challenge types (see ``DefenseStore.status_summary``). Blocking: from async code use
        ``await asyncio.to_thread(monitor.status)``; the same holds for the other queries."""
        self.flush(self.read_timeout)
        out = self.store.status_summary()
        out["store"]["dropped"] += self._dropped
        return out

    def domains(self, **filters: Any) -> dict[str, Any]:
        self.flush(self.read_timeout)
        return self.store.domains(**filters)

    def events(self, **filters: Any) -> dict[str, Any]:
        self.flush(self.read_timeout)
        return self.store.events(**filters)

    def proxies(self, **page: Any) -> dict[str, Any]:
        self.flush(self.read_timeout)
        return self.store.proxies(**page)

    def crawl_progress(self, **filters: Any) -> dict[str, Any]:
        self.flush(self.read_timeout)
        return self.store.crawl_progress(**filters)

    def diagnostics(self, domain: Optional[str] = None) -> dict[str, Any]:
        """Ruleset, store health, the recovery catalog and, for ``domain``, its latest state and recommended actions."""
        self.flush(self.read_timeout)
        out = self.store.diagnostics(domain)
        out["store"]["dropped"] += self._dropped
        catalog = self.advisor.catalog
        out["monitoring_enabled"] = self.enabled
        out["recovery_catalog"] = {"loaded": catalog.loaded, "domains_configured": len(catalog.domains),
                                   "error": catalog.error}
        info = out.get("domain_info")
        if info is not None:
            latest = self.store.events(domain=info["domain"], limit=1)["items"] if info["found"] else []
            info["recommended_action"] = latest[0].recommended_action.value if latest else None
            info["alternative_actions"] = [a.value for a in latest[0].alternative_actions] if latest else []
            match = catalog.entry_for(info["domain"])
            info["catalog"] = {"catalog_entry": match[0], **match[1].model_dump(exclude_none=True)} if match else None
        return out

    # ------------------------------------------------------------------ lifecycle
    def close(self) -> None:
        """Write what is pending and release the store. Later ``record_*`` calls do nothing. Blocking; safe to repeat."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            executor = self._executor
        try:
            if executor is not None:
                executor.shutdown(wait=True)
            self.store.close()
        except Exception as exc:
            self._warn(f"defense monitoring could not close: {safe_class_name(exc)}")

    def __enter__(self) -> "DefenseMonitor":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


# ------------------------------------------------------------------------------------------------------ configuration
@dataclass(frozen=True)
class DefenseSettings:
    backend: str
    path: Optional[str]
    retention_days: int
    max_events: int


def _env_int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    if not (raw.isascii() and raw.isdigit() and len(raw) <= 12 and int(raw) > 0):
        raise ConfigError(f"{name} must be a positive integer")
    return int(raw)


def settings_from_env(env: Optional[Mapping[str, str]] = None, *, db: Optional[str] = None,
                      store: Optional[str] = None, force: bool = False) -> Optional[DefenseSettings]:
    """``None`` when monitoring is off: ``OMNISCRAPE_DEFENSE_MONITOR`` is ``0/false/off/no`` (whatever database is configured), or
    it is not ``1/true/on`` and there is no ``OMNISCRAPE_DEFENSE_DB``. A ``db`` / ``store`` / ``force`` argument (what a command
    line passes) switches it on regardless. Arguments override the environment.
    ``ConfigError`` for an unknown store, ``sqlite`` without a path, or a limit that is not a positive integer."""
    env = os.environ if env is None else env
    env_db = env.get(ENV_DB, "")
    switch = env.get(ENV_ENABLE, "").strip().lower()
    if not (force or db or store) and (switch in _FALSE or not (env_db or switch in _TRUE)):
        return None
    backend = (store or ("sqlite" if db else env.get(ENV_STORE, "")) or ("sqlite" if env_db else "memory")).strip().lower()
    if backend not in ("memory", "sqlite"):
        raise ConfigError(f"{ENV_STORE} must be 'memory' or 'sqlite'")
    path = (db or env_db or None) if backend == "sqlite" else None
    if backend == "sqlite" and not path:
        raise ConfigError(f"the sqlite defense store needs a path ({ENV_DB} or --db)")
    default_max = DEFAULT_SQLITE_EVENTS if backend == "sqlite" else DEFAULT_MEMORY_EVENTS
    return DefenseSettings(backend=backend, path=path,
                           retention_days=_env_int(env, ENV_RETENTION, DEFAULT_RETENTION_DAYS),
                           max_events=_env_int(env, ENV_MAX_EVENTS, default_max))


def store_from_settings(settings: DefenseSettings) -> DefenseStore:
    if settings.backend == "sqlite":
        assert settings.path is not None
        return SQLiteDefenseStore(settings.path, retention_days=settings.retention_days, max_events=settings.max_events)
    return MemoryDefenseStore(max_events=settings.max_events, retention_days=settings.retention_days)


_shared_lock = threading.Lock()
_shared: dict[tuple[Any, ...], DefenseMonitor] = {}


def _reset_shared_lock() -> None:
    global _shared_lock
    _shared_lock = threading.Lock()         # another thread may have held it at the moment of a fork


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_shared_lock)


def monitor_from_settings(env: Optional[Mapping[str, str]] = None, *, db: Optional[str] = None,
                          store: Optional[str] = None, force: bool = False) -> Optional[DefenseMonitor]:
    """The process-wide monitor for the configured store, or ``None`` when monitoring is off (see ``settings_from_env``).

    Every caller with the same settings gets the same monitor, so do not ``close()`` it; ``reset_default_monitor()`` does."""
    settings = settings_from_env(env, db=db, store=store, force=force)
    if settings is None:
        return None
    path = os.path.abspath(os.path.expanduser(settings.path)) if settings.path else None
    key = (os.getpid(), settings.backend, path, settings.retention_days, settings.max_events)
    with _shared_lock:
        monitor = _shared.get(key)
        if monitor is None or monitor.closed:
            monitor = _shared[key] = DefenseMonitor(store_from_settings(settings))
        return monitor


def reset_default_monitor() -> None:
    """Close and forget the shared monitors (for tests and for a configuration reload)."""
    with _shared_lock:
        monitors = list(_shared.values())
        _shared.clear()
    for monitor in monitors:
        monitor.close()
