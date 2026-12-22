"""Models of the structured bot-defense assessment (see ``omniscrape.classifier.classifiers``).

These sit next to, and never replace, the legacy ``BlockInfo`` / ``DefenseSystem`` pair: ``DefenseAssessment.legacy`` carries the
exact legacy verdict (``diagnose_block``) so existing callers and tests keep their values, and the rest is an additive layer
(provider, challenge type, confidence, evidence, a recommended legitimate action and whether a retry makes sense).

Nothing here holds page text: evidence is a rule id, a fixed description and (at most) the rule's own canonical marker label.
This module is not ``omniscrape.models`` (the scraping data models); it imports only that module's ``DefenseSystem``.
"""

from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from omniscrape.models import DefenseSystem


class ChallengeType(str, Enum):
    NONE = "none"
    MANAGED_CHALLENGE = "managed_challenge"
    JS_CHALLENGE = "js_challenge"
    TURNSTILE = "turnstile"
    CHALLENGE = "challenge"            # generic interstitial / unknown challenge subtype
    CAPTCHA = "captcha"
    RATE_LIMIT = "rate_limit"
    BLOCK = "block"                    # access-denied / blocked page


class DefenseProvider(str, Enum):
    NONE = "none"
    CLOUDFLARE = "cloudflare"
    DATADOME = "datadome"
    PERIMETERX = "perimeterx"          # HUMAN / PerimeterX
    KASADA = "kasada"
    AWS_WAF = "aws_waf"
    AKAMAI = "akamai"
    IMPERVA = "imperva"
    RECAPTCHA = "recaptcha"
    HCAPTCHA = "hcaptcha"
    UNKNOWN = "unknown"


class RecommendedAction(str, Enum):
    """Advice for a person or an integration. Nothing here is carried out by OmniScrape: no solving, no bypass."""

    PROCEED = "proceed"
    MANUAL_REVIEW = "manual_review"
    USE_RECORDED_SESSION = "use_recorded_session"
    USE_OFFICIAL_API = "use_official_api"
    CONTACT_SITE_OWNER = "contact_site_owner"
    USE_LICENSED_PROVIDER = "use_licensed_provider"
    BACKOFF = "backoff"
    REAUTHENTICATE = "reauthenticate"


def _no_control_chars(value: Optional[str]) -> Optional[str]:
    if value is not None and any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("control characters are not allowed")
    return value


class EvidenceItem(BaseModel):
    """One rule that fired. ``detail`` is a fixed description of the rule, ``matched`` the rule's own canonical marker label;
    neither is ever text taken from the response."""

    model_config = ConfigDict(frozen=True)

    rule_id: str = Field(max_length=80)             # stable id, e.g. "cloudflare.cf_mitigated_challenge"
    source: Literal["status", "header", "cookie", "html", "text"]
    detail: str = Field(max_length=120)
    matched: Optional[str] = Field(default=None, max_length=40)
    weight: float = Field(ge=0.0, le=1.0)

    @field_validator("rule_id", "detail", "matched")
    @classmethod
    def _plain_text(cls, value: Optional[str]) -> Optional[str]:
        return _no_control_chars(value)


class LegacyVerdict(BaseModel):
    """The verdict of ``diagnose_block`` for this response, unchanged (the source of truth for ``blocked`` and ``system``).

    Only ``EvidenceItem`` is guaranteed free of response text. ``evidence`` here is the legacy note, which can hold up to 24
    characters of a header value or 40 characters of page text (a matched heading or phrase), and, for a block a fetcher
    reported itself, its ``block_reason`` cut to 120 characters.
    Anything that stores or sends assessments elsewhere (monitoring events, the API) must use ``DefenseAssessment.evidence``
    and never ``legacy.evidence``."""

    model_config = ConfigDict(frozen=True)

    system: DefenseSystem                  # exact value diagnose_block returned
    kind: str = "none"                     # exact legacy kind: none | challenge | captcha | block | rate_limit
    evidence: str = ""

    @field_validator("evidence")
    @classmethod
    def _bounded(cls, value: str) -> str:
        """At most 120 characters (a fetcher-reported ``block_reason`` is arbitrary text; the legacy templates are shorter)."""
        return value[:120]

    @property
    def reason(self) -> Optional[str]:
        """Same wording as ``BlockInfo.reason`` (``None`` when the legacy verdict is not a block)."""
        if self.system == DefenseSystem.NONE:
            return None
        return f"{self.system.value} {self.kind}: {self.evidence}" if self.evidence else f"{self.system.value} {self.kind}"


class DefenseAssessment(BaseModel):
    """What a response is, as far as bot defenses go: blocked or not, by which provider, what kind of challenge, how sure the
    rules are, and what a person could legitimately do next.

    ``confidence`` is a deterministic heuristic score derived from the rules that fired, not a calibrated probability.
    ``blocked`` intentionally differs from ``strategies.is_blocked`` for a bare 503 and a plain 429 (not blocks here).
    """

    blocked: bool
    provider: DefenseProvider
    challenge_type: ChallengeType
    kind: Literal["none", "challenge", "captcha", "block", "rate_limit"]
    confidence: float = Field(ge=0.0, le=1.0)
    http_status: int
    recommended_action: RecommendedAction
    alternative_actions: list[RecommendedAction] = Field(default_factory=list)
    retry_allowed: bool
    evidence: list[EvidenceItem] = Field(default_factory=list)
    legacy: LegacyVerdict


class AuthExpiryInfo(BaseModel):
    """A saved session looks expired (HTTP 401, or a redirect to a login page, while a session state was supplied)."""

    expired: bool
    reason: Literal["http_401_with_state", "redirect_to_login_with_state"]
    has_state: bool
    login_path: Optional[str] = None       # normalised path only: never a query string, a fragment or a form value
