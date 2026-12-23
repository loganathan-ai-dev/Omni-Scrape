"""Legitimate access recovery: what a person (or an integration) may do about a restricted or failed fetch.

``RecoveryCatalog`` is a file the operator writes: for the sites they are allowed to use, where the official API, the owner's
contact, a licensed provider, the login page and the terms are. ``RecoveryAdvisor`` orders the recommended actions for an
assessment or an outcome and adds that catalog's details.

It only advises. It makes no request, retries nothing, solves and bypasses nothing, returns no cookie and rotates no proxy or
account. Recording a session is something an authorised person does by hand (``omniscrape session URL --save state.json``).
"""

import ipaddress
import json
import os
from collections.abc import Mapping
from typing import Annotated, Any, Literal, Optional, Union
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, PrivateAttr, ValidationError, field_validator

from omniscrape.classifier.models import ChallengeType, DefenseAssessment, RecommendedAction
from omniscrape.exceptions import ConfigError
from omniscrape.observability.events import UNKNOWN_DOMAIN, DefenseOutcome, normalize_domain
from omniscrape.observability.logging import get_logger

logger = get_logger("omniscrape.recovery")

CATALOG_ENV = "OMNISCRAPE_RECOVERY_CATALOG"
SESSION_COMMAND = "omniscrape session URL --save state.json"
_MAX_CATALOG_BYTES = 1_000_000


# ------------------------------------------------------------------------------------------------------------ catalog
def _https(value: str) -> str:
    """An ``https://`` URL with an ordinary host name, in ASCII (an international domain in its ``xn--`` form), without
    credentials, whitespace or control characters. The message never repeats the value."""
    error = "expected an https:// URL with an ASCII host name and no credentials or spaces"
    if len(value) > 2000 or not value.isascii() or any(ch <= " " or ch in "\\\x7f" for ch in value):
        raise ValueError(error)          # non-ASCII look-alikes would send a person to another site than the one they read
    try:
        parts = urlsplit(value)
        _ = parts.port
    except ValueError:
        raise ValueError(error) from None
    if parts.scheme != "https" or "@" in parts.netloc or normalize_domain(value) == UNKNOWN_DOMAIN:
        raise ValueError(error)
    return value


HttpsUrl = Annotated[str, AfterValidator(_https)]
EnvName = Annotated[str, Field(pattern=r"^[A-Z_][A-Z0-9_]*$", max_length=100)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class OfficialApi(_Strict):
    docs_url: HttpsUrl
    env_vars: list[EnvName] = Field(default_factory=list, max_length=20)    # names only, never values


class SiteOwner(_Strict):
    contact_url: Optional[HttpsUrl] = None
    allowlist_url: Optional[HttpsUrl] = None


class LicensedProvider(_Strict):
    name: str = Field(min_length=1, max_length=100)
    docs_url: HttpsUrl


class RecordedSession(_Strict):
    login_url: HttpsUrl


class DomainRecovery(_Strict):
    """The legitimate routes to one site's data."""

    official_api: Optional[OfficialApi] = None
    site_owner: Optional[SiteOwner] = None
    licensed_provider: Optional[LicensedProvider] = None
    recorded_session: Optional[RecordedSession] = None
    terms_url: Optional[HttpsUrl] = None
    notes: Optional[str] = Field(default=None, max_length=500)


def _catalog_key(key: str) -> str:
    """A normalised catalog key: a host name, optionally ``*.`` in front. No scheme, path, port or whitespace."""
    wildcard = key.startswith("*.")
    host = key[2:] if wildcard else key
    bad = not host or "://" in host or any(ch.isspace() or ch in "/?#@\\*" for ch in host)
    if not bad and ":" in host:
        try:
            ipaddress.IPv6Address(host)
        except ValueError:
            bad = True
    name = UNKNOWN_DOMAIN if bad else normalize_domain(host)
    if name == UNKNOWN_DOMAIN and host.lower() != UNKNOWN_DOMAIN:
        raise ValueError("domain keys must be host names, optionally starting with '*.'")
    return f"*.{name}" if wildcard else name


class RecoveryCatalog(_Strict):
    """Version 1 of the catalog file. An unknown field anywhere is an error."""

    version: Literal[1] = 1
    domains: dict[str, DomainRecovery] = Field(default_factory=dict)

    _loaded: bool = PrivateAttr(default=False)
    _error: Optional[str] = PrivateAttr(default=None)

    @field_validator("domains")
    @classmethod
    def _keys(cls, value: dict[str, DomainRecovery]) -> dict[str, DomainRecovery]:
        out: dict[str, DomainRecovery] = {}
        for key, entry in value.items():
            name = _catalog_key(key)
            if name in out:
                raise ValueError("the same domain is listed twice")
            out[name] = entry
        return out

    @property
    def loaded(self) -> bool:
        """True when this catalog came from a file or dict that was read successfully."""
        return self._loaded

    @property
    def error(self) -> Optional[str]:
        """Why ``from_env`` fell back to an empty catalog (field names and error types only), or ``None``."""
        return self._error

    @classmethod
    def from_dict(cls, data: Any) -> "RecoveryCatalog":
        """Validate ``data``; ``ConfigError`` naming the fields that are wrong (never their values or domain keys)."""
        if not isinstance(data, Mapping) or "version" not in data:
            raise ConfigError("invalid recovery catalog: expected an object with \"version\": 1 and \"domains\"")
        try:
            catalog = cls.model_validate(dict(data))
        except ValidationError as exc:
            raise ConfigError(f"invalid recovery catalog: {_describe(exc)}") from None
        catalog._loaded = True
        return catalog

    @classmethod
    def load(cls, path: Union[str, "os.PathLike[str]"]) -> "RecoveryCatalog":
        """Read a catalog file once (no watching); ``ConfigError`` when it is missing or malformed."""
        try:
            with open(path, "rb") as handle:
                raw = handle.read(_MAX_CATALOG_BYTES + 1)
        except OSError as exc:
            raise ConfigError(f"the recovery catalog cannot be read ({type(exc).__name__})") from None
        if len(raw) > _MAX_CATALOG_BYTES:
            raise ConfigError("the recovery catalog is larger than 1 MB")
        try:
            data = json.loads(raw.decode("utf-8-sig"))
        except (ValueError, RecursionError) as exc:
            raise ConfigError(f"the recovery catalog is not valid JSON ({type(exc).__name__})") from None
        return cls.from_dict(data)

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "RecoveryCatalog":
        """The catalog named by ``OMNISCRAPE_RECOVERY_CATALOG``; an empty one when unset, or (with a warning) when unusable."""
        path = (os.environ if env is None else env).get(CATALOG_ENV)
        if not path:
            return cls()
        try:
            return cls.load(path)
        except ConfigError as exc:
            logger.warning(f"{exc.message}; continuing without a recovery catalog")
            empty = cls()
            empty._error = exc.message
            return empty

    def entry_for(self, domain: str) -> Optional[tuple[str, DomainRecovery]]:
        """(key, entry) for a host: the exact host if listed, otherwise the longest matching ``*.`` suffix (subdomains only)."""
        host = normalize_domain(domain)
        if host == UNKNOWN_DOMAIN:
            return None
        if host in self.domains:
            return host, self.domains[host]
        labels = host.split(".")
        for start in range(1, len(labels)):
            key = "*." + ".".join(labels[start:])
            if key in self.domains:
                return key, self.domains[key]
        return None


_FIELDS = frozenset(name for model in (RecoveryCatalog, DomainRecovery, OfficialApi, SiteOwner, LicensedProvider, RecordedSession)
                    for name in model.model_fields)


def _describe(exc: ValidationError) -> str:
    """``domains.*.official_api.docs_url (value_error)``: known field names and positions only."""
    out = []
    for error in exc.errors(include_input=False, include_url=False)[:5]:
        place = ".".join(str(p) if isinstance(p, int) or p in _FIELDS else "*" for p in error["loc"]) or "catalog"
        out.append(f"{place} ({error['type']})")
    return ", ".join(out)


# ------------------------------------------------------------------------------------------------------------ advisor
A = RecommendedAction
_Actions = tuple[RecommendedAction, tuple[RecommendedAction, ...]]

_PROCEED: _Actions = (A.PROCEED, ())
_CHALLENGE: _Actions = (A.USE_RECORDED_SESSION, (A.USE_OFFICIAL_API, A.CONTACT_SITE_OWNER, A.USE_LICENSED_PROVIDER))
# the supplied session did not get past the restriction: do not loop on it
_CHALLENGE_WITH_STATE: _Actions = (A.USE_OFFICIAL_API,
                                   (A.USE_RECORDED_SESSION, A.CONTACT_SITE_OWNER, A.USE_LICENSED_PROVIDER))
_DENIED: _Actions = (A.CONTACT_SITE_OWNER, (A.USE_OFFICIAL_API, A.USE_LICENSED_PROVIDER, A.MANUAL_REVIEW))
_RATE_LIMITED: _Actions = (A.BACKOFF, (A.USE_OFFICIAL_API, A.USE_LICENSED_PROVIDER))
_REAUTH: _Actions = (A.REAUTHENTICATE, ())
_NO_CREDENTIALS: _Actions = (A.MANUAL_REVIEW, (A.REAUTHENTICATE, A.USE_RECORDED_SESSION))
_BACKOFF: _Actions = (A.BACKOFF, ())
_REVIEW: _Actions = (A.MANUAL_REVIEW, (A.USE_OFFICIAL_API,))


class RecoveryAdvice(BaseModel):
    """What to do next, in order, plus the catalog's details for the domain. Advice only."""

    primary: RecommendedAction
    alternatives: list[RecommendedAction] = Field(default_factory=list)
    details: dict[str, Any] = Field(default_factory=dict)


class RecoveryAdvisor:
    """Deterministic advice. The catalog adds details; it never changes the order."""

    def __init__(self, catalog: Optional[RecoveryCatalog] = None):
        self.catalog = catalog if catalog is not None else RecoveryCatalog()

    def actions(self, assessment_or_outcome: Union[DefenseAssessment, DefenseOutcome, str],
                has_state: bool = False) -> tuple[RecommendedAction, list[RecommendedAction]]:
        """(primary, alternatives). Without state, an assessment's own recommendation is kept as it is."""
        primary, alternatives = self._order(assessment_or_outcome, has_state)
        return primary, list(alternatives)

    def _order(self, subject: Union[DefenseAssessment, DefenseOutcome, str], has_state: bool) -> _Actions:
        if isinstance(subject, DefenseAssessment):
            if subject.blocked or subject.kind == "rate_limit":
                if subject.kind == "rate_limit" or subject.challenge_type == ChallengeType.RATE_LIMIT:
                    return _RATE_LIMITED
                if subject.kind in ("challenge", "captcha"):
                    return _CHALLENGE_WITH_STATE if has_state else _CHALLENGE
                return _DENIED
            if subject.http_status == 401:
                return _REAUTH if has_state else _NO_CREDENTIALS
            return subject.recommended_action, tuple(subject.alternative_actions)
        outcome = DefenseOutcome(subject)
        if outcome == DefenseOutcome.BLOCKED:             # no detail: treated as a challenge
            return _CHALLENGE_WITH_STATE if has_state else _CHALLENGE
        return {
            DefenseOutcome.SUCCESS: _PROCEED,
            DefenseOutcome.RATE_LIMITED: _RATE_LIMITED,
            DefenseOutcome.AUTH_EXPIRED: _REAUTH,
            DefenseOutcome.AUTH_REQUIRED: _NO_CREDENTIALS,
            DefenseOutcome.SERVER_ERROR: _BACKOFF,
            DefenseOutcome.NETWORK_ERROR: _BACKOFF,
            DefenseOutcome.OTHER_ERROR: _REVIEW,
        }[outcome]

    def recommend(self, assessment_or_outcome: Union[DefenseAssessment, DefenseOutcome, str], domain: str,
                  has_state: bool = False) -> RecoveryAdvice:
        """``domain`` is a host name or URL. ``has_state``: a saved session with cookies for this host was supplied."""
        primary, alternatives = self.actions(assessment_or_outcome, has_state)
        return RecoveryAdvice(primary=primary, alternatives=alternatives,
                              details=self.details(domain, [primary, *alternatives]))

    def details(self, domain: str, actions: list[RecommendedAction]) -> dict[str, Any]:
        """The catalog entry of ``domain`` and, when a session is among the actions, the command that records one."""
        out: dict[str, Any] = {}
        if not actions or actions[0] == A.PROCEED:
            return out
        match = self.catalog.entry_for(domain)
        if match:
            key, entry = match
            out = {"catalog_entry": key, **entry.model_dump(exclude_none=True)}
        if A.REAUTHENTICATE in actions or A.USE_RECORDED_SESSION in actions:
            out["session_command"] = SESSION_COMMAND
        return out
