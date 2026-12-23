"""The shapes of the four answers. They are also the allowlist: a field that is not declared here is not sent."""

from typing import Annotated, Literal, Optional
from urllib.parse import urlsplit, urlunsplit

from pydantic import AfterValidator, BaseModel

from omniscrape.classifier.models import ChallengeType, DefenseProvider, RecommendedAction
from omniscrape.observability.events import DefenseEvent, DefenseOutcome

StoreState = Literal["ok", "waiting", "error"]


def _without_query(url: str) -> str:
    """A catalog link without its query string or fragment, where a signed link would carry its token."""
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


Link = Annotated[str, AfterValidator(_without_query)]


class StoreInfo(BaseModel):
    """Which store answers and whether it can be read (never where it is). ``waiting``: no database file yet."""

    backend: str
    state: StoreState
    retention_days: int
    max_events: int
    dropped: int
    errors: int
    last_error: Optional[str]


class Totals(BaseModel):
    requests_total: int
    success_total: int
    failure_total: int
    blocked_total: int
    rate_limited_total: int
    auth_expired_total: int
    auth_required_total: int
    server_error_total: int
    network_error_total: int
    other_error_total: int
    success_rate: float
    failure_rate: float


class ProviderCount(BaseModel):
    count: int
    last_seen: str


class StatusResponse(BaseModel):
    generated_at: str
    schema_version: int
    ruleset_version: str
    store: StoreInfo
    totals: Totals
    domains_total: int
    domains_blocked: int
    providers: dict[str, ProviderCount]
    challenge_types: dict[str, int]


class Latest(BaseModel):
    timestamp: str
    outcome: DefenseOutcome
    provider: DefenseProvider
    challenge_type: ChallengeType
    http_status: Optional[int]
    recommended_action: RecommendedAction
    retry_allowed: Optional[bool]


class DomainEntry(BaseModel):
    domain: str
    requests_total: int
    success_total: int
    failure_total: int
    blocked_total: int
    rate_limited_total: int
    auth_expired_total: int
    success_rate: float
    failure_rate: float
    first_seen: str
    last_seen: str
    first_detection: Optional[str]
    last_detection: Optional[str]
    latest: Latest


class DomainsResponse(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[DomainEntry]


class EventsResponse(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[DefenseEvent]


class OfficialApiLink(BaseModel):
    docs_url: Link
    env_vars: list[str] = []


class SiteOwnerLinks(BaseModel):
    contact_url: Optional[Link] = None
    allowlist_url: Optional[Link] = None


class ProviderLink(BaseModel):
    name: str
    docs_url: Link


class SessionLink(BaseModel):
    login_url: Link


class CatalogDetails(BaseModel):
    """A recovery catalog entry. Its free-text ``notes`` are not served."""

    catalog_entry: str
    official_api: Optional[OfficialApiLink] = None
    site_owner: Optional[SiteOwnerLinks] = None
    licensed_provider: Optional[ProviderLink] = None
    recorded_session: Optional[SessionLink] = None
    terms_url: Optional[Link] = None


class DomainInfo(BaseModel):
    domain: str
    found: bool
    latest: Optional[Latest] = None
    recommended_action: Optional[RecommendedAction] = None
    alternative_actions: list[RecommendedAction] = []
    catalog: Optional[CatalogDetails] = None


class Defaults(BaseModel):
    """The library's defaults (a process that writes events may have set others)."""

    obey_robots: bool
    timeout_s: float
    retries: int
    retry_after_cap_s: float
    requests_per_minute: Optional[int]
    block_pause_s: float
    circuit_breaker_enabled: bool
    monitoring_enabled: bool


class CatalogState(BaseModel):
    loaded: bool
    domains_configured: int
    error: Optional[str]


class DiagnosticsResponse(BaseModel):
    generated_at: str
    schema_version: int
    ruleset_version: str
    providers: list[str]
    challenge_types: list[str]
    store: StoreInfo
    defaults: Defaults
    recovery_catalog: CatalogState
    domain_info: Optional[DomainInfo] = None
