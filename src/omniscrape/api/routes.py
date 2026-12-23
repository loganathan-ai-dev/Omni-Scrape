"""The four read-only endpoints."""

from typing import Annotated, Any, Literal, Optional

from fastapi import APIRouter, Query
from fastapi.exceptions import RequestValidationError

from omniscrape.api import service
from omniscrape.api.schemas import DiagnosticsResponse, DomainsResponse, EventsResponse, StatusResponse
from omniscrape.classifier.models import ChallengeType, DefenseProvider
from omniscrape.observability.defense import DefenseMonitor
from omniscrape.observability.events import UNKNOWN_DOMAIN, DefenseOutcome, normalize_domain, parse_timestamp

MAX_OFFSET = 1_000_000

Offset = Annotated[int, Query(ge=0, le=MAX_OFFSET)]
Domain = Annotated[Optional[str], Query(max_length=253)]
Moment = Annotated[Optional[str], Query(max_length=40)]


def _invalid(name: str) -> RequestValidationError:
    return RequestValidationError([{"loc": ("query", name), "type": "value_error"}])


def _host_name(value: Optional[str]) -> Optional[str]:
    """A bare host name (no scheme, port, path or credentials), normalised as the events store it."""
    if value is None:
        return None
    name = UNKNOWN_DOMAIN if "://" in value else normalize_domain(value)
    if name == UNKNOWN_DOMAIN and value.lower() != UNKNOWN_DOMAIN:
        raise _invalid("domain")
    return name


def _moment(name: str, value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    try:
        return parse_timestamp(value)
    except (ValueError, OverflowError):
        raise _invalid(name) from None


def build_router(monitor: DefenseMonitor) -> APIRouter:
    router = APIRouter(prefix="/api/defense")

    @router.get("/status", response_model=StatusResponse)
    def status() -> Any:
        return service.status(monitor)

    @router.get("/domains", response_model=DomainsResponse)
    def domains(limit: Annotated[int, Query(ge=1, le=500)] = 50, offset: Offset = 0, blocked_only: bool = False,
                provider: Optional[DefenseProvider] = None,
                order: Literal["last_seen", "blocked", "domain"] = "last_seen") -> Any:
        return service.read(monitor, lambda: monitor.domains(limit=limit, offset=offset, blocked_only=blocked_only,
                                                             provider=provider, order=order))

    @router.get("/events", response_model=EventsResponse)
    def events(domain: Domain = None, provider: Optional[DefenseProvider] = None,
               challenge_type: Optional[ChallengeType] = None, outcome: Optional[DefenseOutcome] = None,
               since: Moment = None, until: Moment = None,
               limit: Annotated[int, Query(ge=1, le=1000)] = 100, offset: Offset = 0) -> Any:
        filters: dict[str, Any] = {"domain": _host_name(domain), "since": _moment("since", since),
                                   "until": _moment("until", until)}
        return service.read(monitor, lambda: monitor.events(provider=provider, challenge_type=challenge_type,
                                                            outcome=outcome, limit=limit, offset=offset, **filters))

    @router.get("/diagnostics", response_model=DiagnosticsResponse)
    def diagnostics(domain: Domain = None) -> Any:
        return service.diagnostics(monitor, _host_name(domain))

    return router
