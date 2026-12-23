"""What the routes answer: the monitor's queries, plus the store's state and the library defaults.

All of it blocks (SQLite, up to ``max_events`` rows), so the routes are plain ``def`` functions."""

from collections.abc import Callable
from typing import Any, Optional, TypeVar

from omniscrape.api.readonly import ReadOnlyDefenseStore, StoreUnavailable
from omniscrape.exceptions import ConfigError
from omniscrape.observability import aggregate
from omniscrape.observability.defense import DefenseMonitor, SQLiteDefenseStore, settings_from_env
from omniscrape.resilience.retry import MAX_RETRY_AFTER_SECONDS

# as the OmniClient and CrawlEngine signatures (a test compares them); importing those here would load the fetchers
DEFAULTS: dict[str, Any] = {"obey_robots": True, "timeout_s": 30.0, "retries": 2,
                            "retry_after_cap_s": MAX_RETRY_AFTER_SECONDS, "requests_per_minute": None,
                            "block_pause_s": 30.0, "circuit_breaker_enabled": False}


Answer = TypeVar("Answer")


def read(monitor: DefenseMonitor, query: Callable[[], Answer]) -> Answer:
    """``query()``, or ``StoreUnavailable`` when the store could not answer it.

    The read-only store raises that itself. A store the caller passed in answers with nothing and only counts the failure
    (``health()``), so the count is compared: an older error, since recovered from, does not count."""
    store = monitor.store
    if isinstance(store, ReadOnlyDefenseStore):
        return query()
    # "StoreBusy" (a write holding the store) is noted without being counted: forget an old one to see a new one
    if isinstance(store, SQLiteDefenseStore) and store._last_error == "StoreBusy":
        store._last_error = None
    errors = store.health()["errors"]
    result = query()
    health = store.health()
    if health["errors"] > errors or health["last_error"] == "StoreBusy":
        raise StoreUnavailable(health["last_error"])
    return result


def _state(monitor: DefenseMonitor) -> tuple[str, Optional[str]]:
    store = monitor.store
    try:
        if isinstance(store, ReadOnlyDefenseStore):
            if not store.exists():
                return "waiting", None
            store.check()
        elif store.blocking:
            read(monitor, lambda: monitor.events(limit=1))
    except StoreUnavailable as exc:
        return "error", exc.reason
    return "ok", None


def _empty_status(monitor: DefenseMonitor, reason: Optional[str]) -> dict[str, Any]:
    # diagnostics(None) reads no events: it gives the fields that do not depend on the database
    head = monitor.diagnostics()
    return {**{key: head[key] for key in ("generated_at", "schema_version", "ruleset_version")},
            "store": {**head["store"], "last_error": reason}, **aggregate.status_summary([])}


def status(monitor: DefenseMonitor) -> dict[str, Any]:
    state, reason = _state(monitor)
    out = None
    if state != "error":
        try:
            out = read(monitor, monitor.status)
        except StoreUnavailable as exc:
            state, reason = "error", exc.reason
    if out is None:
        out = _empty_status(monitor, reason)
    out["store"]["state"] = state
    return out


def _monitoring_enabled() -> bool:
    try:
        return settings_from_env() is not None
    except ConfigError:
        return False


def diagnostics(monitor: DefenseMonitor, domain: Optional[str] = None) -> dict[str, Any]:
    state, reason = _state(monitor)
    out = None
    if state != "error":
        try:
            out = read(monitor, lambda: monitor.diagnostics(domain))
        except StoreUnavailable as exc:
            state, reason = "error", exc.reason
    if out is None:                      # whether the domain is known cannot be said: no domain_info
        out = monitor.diagnostics()
        out["store"]["last_error"] = reason
    out["store"]["state"] = state
    out["defaults"] = {**DEFAULTS, "monitoring_enabled": _monitoring_enabled()}
    return out
