"""Pure aggregation of fetch and proxy events, shared by the memory and SQLite stores (so both answer the same way)."""

from collections.abc import Iterable, Sequence
from typing import Any, NamedTuple, Optional

from omniscrape.observability.events import DefenseOutcome, ProxyEvent, ProxyOutcome


class Row(NamedTuple):
    """The columns of a fetch event the summaries need (no payload has to be decoded)."""

    seq: int
    timestamp: str
    domain: str
    outcome: str
    provider: str
    challenge_type: str
    http_status: Optional[int]
    recommended_action: str
    retry_allowed: Optional[bool]


def is_detection(row: Row) -> bool:
    """A block or rate limit, or any event a defense provider was attributed to."""
    return row.outcome in (DefenseOutcome.BLOCKED.value, DefenseOutcome.RATE_LIMITED.value) or row.provider != "none"


def _rate(part: int, whole: int) -> float:
    return round(part / whole, 4) if whole else 0.0


_COUNTED = (DefenseOutcome.BLOCKED, DefenseOutcome.RATE_LIMITED, DefenseOutcome.AUTH_EXPIRED, DefenseOutcome.AUTH_REQUIRED,
            DefenseOutcome.SERVER_ERROR, DefenseOutcome.NETWORK_ERROR, DefenseOutcome.OTHER_ERROR)


def totals(rows: Sequence[Row]) -> dict[str, Any]:
    counts = {outcome.value: 0 for outcome in DefenseOutcome}
    for row in rows:
        counts[row.outcome] = counts.get(row.outcome, 0) + 1
    total, success = len(rows), counts[DefenseOutcome.SUCCESS.value]
    out: dict[str, Any] = {"requests_total": total, "success_total": success, "failure_total": total - success}
    out.update({f"{o.value}_total": counts[o.value] for o in _COUNTED})
    out["success_rate"] = _rate(success, total)
    out["failure_rate"] = _rate(total - success, total)
    return out


def status_summary(rows: Sequence[Row]) -> dict[str, Any]:
    providers: dict[str, dict[str, Any]] = {}
    challenges: dict[str, int] = {}
    domains: set[str] = set()
    blocked: set[str] = set()
    for row in rows:
        domains.add(row.domain)
        if row.outcome == DefenseOutcome.BLOCKED.value:
            blocked.add(row.domain)
        if row.provider != "none":
            entry = providers.setdefault(row.provider, {"count": 0, "last_seen": row.timestamp})
            entry["count"] += 1
            entry["last_seen"] = max(entry["last_seen"], row.timestamp)
        if row.challenge_type != "none":
            challenges[row.challenge_type] = challenges.get(row.challenge_type, 0) + 1
    return {"totals": totals(rows), "domains_total": len(domains), "domains_blocked": len(blocked),
            "providers": dict(sorted(providers.items())), "challenge_types": dict(sorted(challenges.items()))}


def latest_of(row: Row) -> dict[str, Any]:
    return {"timestamp": row.timestamp, "outcome": row.outcome, "provider": row.provider,
            "challenge_type": row.challenge_type, "http_status": row.http_status,
            "recommended_action": row.recommended_action, "retry_allowed": row.retry_allowed}


def _domain_entry(domain: str, rows: list[Row]) -> dict[str, Any]:
    counted = totals(rows)
    detections = [row.timestamp for row in rows if is_detection(row)]
    stamps = [row.timestamp for row in rows]
    return {
        "domain": domain,
        **{key: counted[key] for key in ("requests_total", "success_total", "failure_total", "blocked_total",
                                         "rate_limited_total", "auth_expired_total", "success_rate", "failure_rate")},
        "first_seen": min(stamps),
        "last_seen": max(stamps),
        "first_detection": min(detections) if detections else None,
        "last_detection": max(detections) if detections else None,
        "latest": latest_of(max(rows, key=lambda row: row.seq)),
    }


DOMAIN_ORDERS = ("last_seen", "blocked", "domain")


def domain_page(rows: Sequence[Row], *, limit: int, offset: int, blocked_only: bool, provider: Optional[str],
                order: str) -> dict[str, Any]:
    by_domain: dict[str, list[Row]] = {}
    for row in rows:
        by_domain.setdefault(row.domain, []).append(row)
    items = [_domain_entry(domain, group) for domain, group in by_domain.items()
             if provider is None or any(row.provider == provider for row in group)]
    if blocked_only:
        items = [item for item in items if item["blocked_total"] > 0]
    items.sort(key=lambda item: item["domain"])
    if order == "last_seen":
        items.sort(key=lambda item: item["last_seen"], reverse=True)     # stable: ties stay in domain order
    elif order == "blocked":
        items.sort(key=lambda item: item["blocked_total"], reverse=True)
    return {"total": len(items), "limit": limit, "offset": offset, "items": items[offset:offset + limit]}


def proxy_page(events: Iterable[ProxyEvent], *, limit: int, offset: int) -> dict[str, Any]:
    """Per-proxy health, worst success rate first."""
    groups: dict[str, list[ProxyEvent]] = {}
    for event in events:
        groups.setdefault(event.proxy_id, []).append(event)
    items = []
    for proxy_id, group in groups.items():
        success = sum(1 for e in group if e.outcome == ProxyOutcome.SUCCESS)
        latencies = [e.latency_ms for e in group if e.latency_ms is not None]
        last = max(group, key=lambda e: e.seq)
        items.append({
            "proxy_id": proxy_id,
            "requests_total": len(group),
            "success_total": success,
            "failure_total": len(group) - success,
            "timeout_total": sum(1 for e in group if e.outcome == ProxyOutcome.TIMEOUT),
            "auth_failed_total": sum(1 for e in group if e.outcome == ProxyOutcome.AUTH_FAILED),
            "success_rate": _rate(success, len(group)),
            "avg_latency_ms": round(sum(latencies) / len(latencies), 3) if latencies else None,
            "last_outcome": last.outcome.value,
            "last_seen": max(e.timestamp for e in group),
        })
    items.sort(key=lambda item: (item["success_rate"], item["proxy_id"]))
    return {"total": len(items), "limit": limit, "offset": offset, "items": items[offset:offset + limit]}
