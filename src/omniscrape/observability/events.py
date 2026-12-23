"""Sanitised monitoring events: the only shapes the defense stores ever hold.

One schema (``SCHEMA_VERSION``), several event kinds told apart by ``event_type``: ``"fetch"`` (``DefenseEvent``, one per logical
fetch), ``"proxy"`` (``ProxyEvent``) and ``"crawl"`` (``CrawlProgressEvent``). A later kind adds a model to ``EVENT_MODELS``; a
reader that meets a kind it does not know skips it.

The sanitising lives in the models' validators, so it applies to every way an event is built (the monitor, a direct
``store.record``, a row read back from a database): a domain is a bare hostname, a proxy id is credential-free, rule ids are the
known ones, an error is a class name, counters are integers under known names. No field holds page text, a path, a query
string, a header, a cookie or an exception message.

The host name is stored in full, so a secret that is part of it (a token used as a subdomain) is kept, and so is the class
name of an exception.
"""

import ipaddress
import math
import re
from datetime import UTC, datetime
from enum import Enum
from typing import Any, Literal, Optional, Union
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, field_validator

from omniscrape.classifier.models import ChallengeType, DefenseProvider, RecommendedAction
from omniscrape.classifier.signatures import RULES

SCHEMA_VERSION = 1
EVENT_FETCH = "fetch"
EVENT_PROXY = "proxy"
EVENT_CRAWL = "crawl"

UNKNOWN_DOMAIN = "unknown"
UNKNOWN_PROXY = "unrecognized"
_MAX_RULE_IDS = 20
_MAX_COUNTER = 2**62


class DefenseOutcome(str, Enum):
    SUCCESS = "success"
    BLOCKED = "blocked"
    RATE_LIMITED = "rate_limited"
    SERVER_ERROR = "server_error"
    AUTH_EXPIRED = "auth_expired"
    AUTH_REQUIRED = "auth_required"        # HTTP 401 without a supplied session: missing credentials, not an expired session
    NETWORK_ERROR = "network_error"
    OTHER_ERROR = "other_error"


class ProxyOutcome(str, Enum):
    """What happened to the proxy itself (never what the site answered: a 403 through a working proxy is ``success``)."""

    SUCCESS = "success"
    FAILURE = "failure"
    TIMEOUT = "timeout"
    AUTH_FAILED = "auth_failed"            # HTTP 407


# Counter names a crawl progress event may carry (``CrawlStats.to_dict()`` keys plus queue sizes); anything else is dropped.
CRAWL_COUNTERS = frozenset({
    "pages", "items", "failed", "dropped_items", "robots_blocked", "filtered_offsite", "filtered_depth", "filtered_budget",
    "duplicates", "invalid_requests", "blocked", "queued", "in_flight", "pending", "done", "retried",
    "browser_pages", "storage_errors", "cached", "unchanged", "matches", "repeated_pages", "soft_404_pages",
})

_HOSTNAME = re.compile(r"[a-z0-9_](?:[a-z0-9_-]{0,62})?(?:\.[a-z0-9_-]{1,63})*")
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,79}")
_TIMESTAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z")


def normalize_domain(value: Any, *, require_scheme: bool = False) -> str:
    """The lower-cased hostname of a URL (or of a bare host name unless ``require_scheme``): no scheme, port, userinfo, path or
    query. ``"unknown"`` when there is no valid hostname. A URL with an invalid port is rejected as a whole: with an unencoded
    ``/`` or ``?`` in a password, what looks like the host would be the user name."""
    try:
        if not isinstance(value, str) or not value:
            return UNKNOWN_DOMAIN
        if "://" not in value:
            if require_scheme or any(c in value for c in "/?#@\\ "):
                return UNKNOWN_DOMAIN
            if value.count(":") > 1 and not value.startswith("["):
                return ipaddress.ip_address(value).compressed
            value = "//" + value
        parts = urlsplit(value)
        _ = parts.port                                   # raises ValueError for a port that is not a number in range
        host = (parts.hostname or "").rstrip(".").lower()
        if ":" in host:
            return ipaddress.ip_address(host.split("%", 1)[0]).compressed
        if not host.isascii():
            host = host.encode("idna").decode("ascii")
        if len(host) <= 253 and _HOSTNAME.fullmatch(host):
            return host
    except Exception:
        pass
    return UNKNOWN_DOMAIN


_LABEL = re.compile(r"proxy[-_#]?\d{1,9}")
_NUMBER_SUFFIX = re.compile(r"#\d{1,9}$")


def _address(text: str, *, allow_single_label: bool) -> Optional[str]:
    """``host:port`` if ``text`` is exactly that. A one-word host is only taken where the form leaves no doubt that it is a
    host (after a scheme), because ``user:1234`` looks the same; its id keeps a scheme, so that it stays recognisable."""
    if text.startswith("["):
        host, sep, port = text[1:].partition("]:")
        try:
            host = f"[{ipaddress.ip_address(host).compressed}]" if sep else ""
        except ValueError:
            return None
    else:
        host, sep, port = text.partition(":")
        host = host.lower()
        if not _HOSTNAME.fullmatch(host) or not ("." in host or host == "localhost" or allow_single_label):
            return None
    if not (host and port.isascii() and port.isdigit() and 0 < int(port) <= 65535):
        return None
    return f"{host}:{int(port)}"


def mask_proxy_id(value: Any) -> str:
    """A credential-free id for a proxy. The caller should already pass a masked id; this makes sure of it.

    Accepted: ``host:port`` (scheme and ``user:password@`` are dropped, as are the last two fields of ``host:port:user:pass``; a
    one-word host such as ``squid`` is taken only after a scheme, which its id keeps), an
    optional ``#<number>`` suffix to tell proxies behind one gateway apart, or a label ``proxy-<number>``. Everything else,
    a bare word included (it could be a password), becomes ``"unrecognized"``."""
    try:
        if not isinstance(value, str):
            return UNKNOWN_PROXY
        text = value.strip()
        if _LABEL.fullmatch(text):
            return text
        suffix = ""
        found = _NUMBER_SUFFIX.search(text)
        if found:
            suffix, text = found.group(0), text[: found.start()]
        scheme, sep, rest = text.partition("://")
        had_scheme = bool(sep) and scheme.isalnum()
        if not had_scheme:
            rest = text
        fields = rest.split(":")
        four_field = len(fields) >= 4 and _address(f"{fields[0]}:{fields[1]}", allow_single_label=False)
        if "@" in rest:
            if four_field:
                return UNKNOWN_PROXY                     # could be either form: do not guess which part is the password
            rest = rest.rpartition("@")[2]
        elif four_field and not rest.startswith("["):
            return four_field + suffix
        for stop in "/?#":
            rest = rest.partition(stop)[0]
        address = _address(rest, allow_single_label=had_scheme)
        if not address:
            return UNKNOWN_PROXY
        if not _address(address, allow_single_label=False):
            address = f"{scheme.lower()}://{address}"          # a one-word host: without the scheme it would not be read back
        return address + suffix
    except Exception:
        return UNKNOWN_PROXY


def safe_class_name(exc: Any) -> str:
    name = type(exc).__name__
    return name if _IDENTIFIER.fullmatch(name) else "Exception"


def format_timestamp(moment: datetime) -> str:
    """Fixed-width UTC ISO 8601 (``2026-12-22T10:00:00.000000Z``), so that string order is time order."""
    # not strftime: before Python 3.14, %Y does not pad a year below 1000 on Linux
    return moment.astimezone(UTC).replace(tzinfo=None).isoformat(timespec="microseconds") + "Z"


def parse_timestamp(value: Union[str, datetime]) -> str:
    """A timezone-aware ``datetime`` or ISO 8601 string in the stored format; ``ValueError`` for a naive or unreadable one."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            raise ValueError("not an ISO 8601 timestamp") from None
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("the timestamp needs a timezone (for example a trailing Z)")
    return format_timestamp(value)


def _latency(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    return round(float(value), 3)


class MonitorEvent(BaseModel):
    """Common part of every event. ``seq`` is assigned by the store (0 until then)."""

    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    seq: int = 0
    timestamp: str

    @field_validator("timestamp")
    @classmethod
    def _fixed_width(cls, value: str) -> str:
        if not _TIMESTAMP.fullmatch(value):
            raise ValueError("expected YYYY-MM-DDTHH:MM:SS.ffffffZ")
        return value


class DefenseEvent(MonitorEvent):
    """One logical fetch."""

    event_type: Literal["fetch"] = "fetch"
    domain: str
    outcome: DefenseOutcome
    provider: DefenseProvider = DefenseProvider.NONE
    challenge_type: ChallengeType = ChallengeType.NONE
    kind: Literal["none", "challenge", "captcha", "block", "rate_limit"] = "none"
    confidence: float = 0.0
    http_status: Optional[int] = None
    recommended_action: RecommendedAction = RecommendedAction.MANUAL_REVIEW
    alternative_actions: list[RecommendedAction] = []
    retry_allowed: Optional[bool] = None
    tier: Optional[int] = None
    latency_ms: Optional[float] = None
    rule_ids: list[str] = []
    auth_expired: bool = False
    error_type: Optional[str] = None

    @field_validator("domain")
    @classmethod
    def _hostname_only(cls, value: str) -> str:
        return normalize_domain(value)

    @field_validator("confidence")
    @classmethod
    def _unit_interval(cls, value: float) -> float:
        return min(1.0, max(0.0, value)) if math.isfinite(value) else 0.0

    @field_validator("http_status")
    @classmethod
    def _status(cls, value: Optional[int]) -> Optional[int]:
        return value if value is not None and 0 < value <= 999 else None

    @field_validator("tier")
    @classmethod
    def _tier(cls, value: Optional[int]) -> Optional[int]:
        return value if value is not None and 0 <= value <= 99 else None

    @field_validator("latency_ms", mode="before")
    @classmethod
    def _bounded_latency(cls, value: Any) -> Optional[float]:
        return _latency(value)

    @field_validator("rule_ids")
    @classmethod
    def _known_rules(cls, value: list[str]) -> list[str]:
        return [rule for rule in value if rule in RULES][:_MAX_RULE_IDS]

    @field_validator("error_type")
    @classmethod
    def _class_name(cls, value: Optional[str]) -> Optional[str]:
        return value if value is None or _IDENTIFIER.fullmatch(value) else "Exception"


class ProxyEvent(MonitorEvent):
    """The health of a proxy after one request through it."""

    event_type: Literal["proxy"] = "proxy"
    proxy_id: str
    outcome: ProxyOutcome
    latency_ms: Optional[float] = None

    @field_validator("proxy_id", mode="before")
    @classmethod
    def _masked(cls, value: Any) -> str:
        return mask_proxy_id(value)

    @field_validator("latency_ms", mode="before")
    @classmethod
    def _bounded_latency(cls, value: Any) -> Optional[float]:
        return _latency(value)


class CrawlProgressEvent(MonitorEvent):
    """A snapshot of a crawl's counters. ``run_id`` is a number the caller picks to tell concurrent crawls apart."""

    event_type: Literal["crawl"] = "crawl"
    run_id: int = 0
    final: bool = False
    counters: dict[str, int] = {}

    @field_validator("run_id")
    @classmethod
    def _small(cls, value: int) -> int:
        return value if 0 <= value < _MAX_COUNTER else 0

    @field_validator("counters", mode="before")
    @classmethod
    def _known_counters(cls, value: Any) -> dict[str, int]:
        """Keeps the known counter names with non-negative integer values; a ``status_counts`` mapping becomes
        ``status_<code>`` entries. Everything else (a rate, an elapsed time, an unknown name) is dropped."""
        out: dict[str, int] = {}
        if not isinstance(value, dict):
            return out
        entries = [(k, v) for k, v in value.items() if isinstance(k, str) and (k in CRAWL_COUNTERS or _status_key(k))]
        statuses = value.get("status_counts")
        if isinstance(statuses, dict):
            entries += [(f"status_{k}", v) for k, v in statuses.items() if isinstance(k, int) and 100 <= k <= 999]
        for name, number in entries:
            if isinstance(number, int) and not isinstance(number, bool) and 0 <= number < _MAX_COUNTER:
                out[name] = int(number)
        return out


def _status_key(name: str) -> bool:
    return len(name) == 10 and name.startswith("status_") and name[7:].isascii() and name[7:].isdigit()


EVENT_MODELS: dict[str, type[MonitorEvent]] = {
    EVENT_FETCH: DefenseEvent,
    EVENT_PROXY: ProxyEvent,
    EVENT_CRAWL: CrawlProgressEvent,
}
