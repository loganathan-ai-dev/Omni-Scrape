"""Provider rule evaluation: turns the legacy verdict of ``diagnose_block`` into a structured ``DefenseAssessment``.

The legacy verdict (``LegacyVerdict``, produced by ``diagnose_block`` and passed in by ``detector.assess_response``) stays the
source of truth for *whether* a response is a block, which ``DefenseSystem`` serves it and what ``kind`` it is. This module adds,
for a legacy-blocked response, the provider (the legacy system 1:1, and reCAPTCHA / hCaptcha for an otherwise unnamed CAPTCHA
wall), the challenge subtype (Cloudflare managed / JavaScript / Turnstile, otherwise generic), the rules that fired as evidence,
a confidence, a recommended legitimate action and whether retrying makes sense. For a response the legacy rules do not call a
block it applies the status table (bare 403 / 999 are refusals, a plain 429 is a rate limit, 5xx may be retried, 401 asks for
credentials, anything ordinary proceeds).

Everything is a pure function of its arguments: no I/O, no solving, no state. Weak signals (an SDK tag, a cookie name, a CDN
header on a page that is already a block) are attached only as corroboration once a primary rule fired and never make a response
a block. Evidence never holds page text, cookie values or URLs: a rule contributes its fixed description and its own canonical
marker label (``signatures``).

``confidence`` is ``0.0`` without rules and otherwise
``round(min(0.99, max(weights) + min(0.03, 0.005 * (distinct_rule_ids - 1))), 3)``: a deterministic heuristic that rewards
corroboration, not a calibrated probability.
"""

import re
from typing import Any, Callable, Iterable, Mapping, Optional
from urllib.parse import urlsplit

from omniscrape.classifier.models import (
    AuthExpiryInfo,
    ChallengeType,
    DefenseAssessment,
    DefenseProvider,
    EvidenceItem,
    LegacyVerdict,
    RecommendedAction,
)
from omniscrape.classifier.signatures import FALLBACK, PRIMARY, RETRYABLE_STATUSES, RULES, RULES_BY_PROVIDER, WEAK, Rule
from omniscrape.models import DefenseSystem, FetchResult

HEAD_LIMIT = 20_000        # the part of the body the rules read: the same bound as ``diagnose_block`` (``detector._HEAD_LIMIT``)
_MAX_COOKIE_NAMES = 200
_HARD = frozenset({403, 405, 429, 503})

_SYSTEM_TO_PROVIDER = {
    DefenseSystem.CLOUDFLARE: DefenseProvider.CLOUDFLARE,
    DefenseSystem.DATADOME: DefenseProvider.DATADOME,
    DefenseSystem.PERIMETERX: DefenseProvider.PERIMETERX,
    DefenseSystem.KASADA: DefenseProvider.KASADA,
    DefenseSystem.AWS_WAF: DefenseProvider.AWS_WAF,
    DefenseSystem.AKAMAI: DefenseProvider.AKAMAI,
    DefenseSystem.IMPERVA: DefenseProvider.IMPERVA,
    DefenseSystem.UNKNOWN: DefenseProvider.UNKNOWN,
    DefenseSystem.NONE: DefenseProvider.NONE,
}

_KIND_TO_TYPE = {
    "challenge": ChallengeType.CHALLENGE,
    "captcha": ChallengeType.CAPTCHA,
    "block": ChallengeType.BLOCK,
    "rate_limit": ChallengeType.RATE_LIMIT,
}

CLEAR_LEGACY = LegacyVerdict(system=DefenseSystem.NONE, kind="none", evidence="")

_ACTIONS_SESSION = (RecommendedAction.USE_OFFICIAL_API, RecommendedAction.CONTACT_SITE_OWNER, RecommendedAction.USE_LICENSED_PROVIDER)
_ACTIONS_BLOCK = (RecommendedAction.USE_OFFICIAL_API, RecommendedAction.USE_LICENSED_PROVIDER, RecommendedAction.MANUAL_REVIEW)
_ACTIONS_RATE = (RecommendedAction.USE_OFFICIAL_API, RecommendedAction.USE_LICENSED_PROVIDER)
_ACTIONS_401 = (RecommendedAction.REAUTHENTICATE, RecommendedAction.USE_RECORDED_SESSION)

# ------------------------------------------------------------------------------------------------------------ patterns
_CF_JSD = re.compile(r"/cdn-cgi/challenge-platform/(?:h/\w/)?scripts/jsd/")
_CF_TEXT_ERROR = re.compile(r"\s*error code: 10\d\d\b")
_CF_TITLE_MOMENT = re.compile(r"<title[^>]{0,100}>\s*just a moment")
_CF_TITLE_ATTENTION = re.compile(r"<title[^>]{0,100}>\s*attention required! \| cloudflare")
_CF_MANAGED = re.compile(r"ctype[\"']?\s*:\s*[\"']managed[\"']|/orchestrate/managed/")
_CF_JS = re.compile(r"ctype[\"']?\s*:\s*[\"']non-interactive[\"']|/orchestrate/jsch/|/jsch/v1")
_HUMAN_CHALLENGE = re.compile(r"human\s*challenge")
_KASADA = re.compile(r"(?<![\w-])ips\.js|kpsdk|/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}/p\.js")
_KASADA_IPS = re.compile(r"(?<![\w-])ips\.js")
_AKAMAI_REF = re.compile(r"reference\s*#\d+\.[0-9a-f]+")
_AWS_SCRIPT = re.compile(r"awswafintegration|aws-waf-token|awswaf\.com/[^\"'\s]{0,300}challenge\.js")
_AWS_CAPTCHA = re.compile(r"validatecaptcha|enter the characters you see below|sorry,\s+we just need to make sure you'?re not a robot")
_INCAP_BLOCK_RESOURCE = re.compile(r"_incapsula_resource\?(?!swjiylwa)")
_IMPERVA_TITLE = re.compile(r"<(?:title|h1)[^>]{0,100}>\s*pardon our interruption")


class _Ctx:
    """The lower-cased view of one response that the predicates read."""

    __slots__ = ("status", "h", "low", "cookies", "selected", "_cf_low")

    def __init__(self, status: int, h: dict[str, str], low: str, cookies: frozenset[str]):
        self.status = status
        self.h = h
        self.low = low
        self.cookies = cookies
        self.selected: frozenset[str] = frozenset()
        self._cf_low: Optional[str] = None

    @property
    def cf_low(self) -> str:
        """The body without Cloudflare's JS-detections snippet (it is on ordinary pages and is not a challenge)."""
        if self._cf_low is None:
            self._cf_low = _CF_JSD.sub("", self.low) if "scripts/jsd" in self.low else self.low
        return self._cf_low

    def cookie(self, names: tuple[str, ...] = (), prefixes: tuple[str, ...] = ()) -> bool:
        if any(n in self.cookies for n in names):
            return True
        return bool(prefixes) and any(c.startswith(prefixes) for c in self.cookies)


def _cdn_cloudflare(c: _Ctx) -> bool:
    return "cloudflare" in c.h.get("server", "") or "cf-ray" in c.h


def _cdn_imperva(c: _Ctx) -> bool:
    cookie = c.h.get("set-cookie", "")
    return ("x-iinfo" in c.h or c.h.get("x-cdn", "") in ("imperva", "incapsula") or "incap_ses_" in cookie
            or "visid_incap_" in cookie or "nlbi_" in cookie or c.cookie(prefixes=("incap_ses_", "visid_incap_", "nlbi_")))


def _kasada_header(c: _Ctx) -> bool:
    return any(k.startswith("x-kpsdk") for k in c.h)


def _datadome_header(c: _Ctx) -> bool:
    return "x-datadome" in c.h or any(k.startswith("x-dd-") for k in c.h)


def _px_tag(c: _Ctx) -> bool:
    return "_pxappid" in c.low or "px-cdn.net" in c.low or "px-cloud.net" in c.low or "perimeterx" in c.low


def _akamai_low(c: _Ctx) -> str:
    """The body with numeric character references decoded (Akamai's page may spell ``Reference #`` with them)."""
    if "&#" in c.low:
        import html as _html

        return _html.unescape(c.low)
    return c.low


def _waf_action(c: _Ctx) -> str:
    return c.h.get("x-amzn-waf-action", "")


_CHECKS: Mapping[str, Callable[[_Ctx], bool]] = {
    # ---- Cloudflare
    "cloudflare.cf_mitigated_challenge": lambda c: "challenge" in c.h.get("cf-mitigated", ""),
    "cloudflare.cf_mitigated_block": lambda c: bool(c.h.get("cf-mitigated")) and "challenge" not in c.h["cf-mitigated"],
    "cloudflare.challenge_platform": lambda c: "challenge-platform" in c.cf_low,
    "cloudflare.cf_chl_opt": lambda c: "cf_chl_opt" in c.low,
    "cloudflare.cf_chl_opt_managed": lambda c: ("managed" in c.low) and _CF_MANAGED.search(c.low) is not None,
    "cloudflare.cf_chl_opt_js": lambda c: _CF_JS.search(c.low) is not None,
    "cloudflare.just_a_moment_title": lambda c: "just a moment" in c.low and _CF_TITLE_MOMENT.search(c.low) is not None,
    "cloudflare.attention_required_title": lambda c: "attention required" in c.low and _CF_TITLE_ATTENTION.search(c.low) is not None,
    "cloudflare.turnstile_widget": lambda c: "cf-turnstile" in c.low or "challenges.cloudflare.com" in c.low,
    "cloudflare.error_page": lambda c: "cf-error-details" in c.low or "cloudflare ray id" in c.low or "you have been blocked" in c.low,
    "cloudflare.error_code_text": lambda c: _CF_TEXT_ERROR.match(c.low) is not None,
    "cloudflare.error_1015_rate_limit": lambda c: "error 1015" in c.low or "error code: 1015" in c.low or "rate limited" in c.low,
    "cloudflare.cdn_headers": _cdn_cloudflare,
    "cloudflare.jsd_snippet": lambda c: "scripts/jsd" in c.low,
    "cloudflare.server_header": lambda c: _cdn_cloudflare(c) and "cloudflare.cdn_headers" not in c.selected,
    "cloudflare.cookie": lambda c: c.cookie(("cf_clearance", "__cf_bm", "__cfruid", "_cfuvid"), ("cf_chl_",)),
    # ---- DataDome
    "datadome.header": _datadome_header,
    "datadome.captcha_delivery": lambda c: "captcha-delivery.com" in c.low,
    "datadome.interstitial": lambda c: "captcha-delivery.com" in c.low and ("'rt':'i'" in c.low or '"rt":"i"' in c.low or "/interstitial" in c.low),
    "datadome.marker_on_block": lambda c: c.status in _HARD and "datadome" in c.low,
    "datadome.cookie": lambda c: c.cookie(("datadome",)),
    "datadome.tag": lambda c: "datadome.js" in c.low or "dd.js" in c.low or "api-js.datadome.co" in c.low,
    # ---- HUMAN / PerimeterX
    "perimeterx.px_captcha": lambda c: "px-captcha" in c.low,
    "perimeterx.pxhd": lambda c: "_pxhd" in c.low,
    "perimeterx.human_challenge": lambda c: "human" in c.low and _HUMAN_CHALLENGE.search(c.low) is not None,
    "perimeterx.sdk_on_block": lambda c: c.status in _HARD and _px_tag(c),
    "perimeterx.tag_challenge_text": lambda c: 200 <= c.status < 300 and _px_tag(c),
    "perimeterx.cookie": lambda c: c.cookie(("_px3", "_pxvid", "_pxhd", "pxcts"), ("_px",)),
    "perimeterx.sensor_tag": lambda c: "_pxappid" in c.low and not ({"perimeterx.sdk_on_block", "perimeterx.tag_challenge_text"} & c.selected),
    # ---- Kasada
    "kasada.kpsdk_header": _kasada_header,
    "kasada.ips_js": lambda c: _KASADA_IPS.search(c.low) is not None,
    "kasada.kpsdk_bootstrap": lambda c: c.status in (403, 429) and _KASADA.search(c.low) is not None,
    "kasada.sdk_tag": lambda c: "kpsdk" in c.low and "kasada.kpsdk_bootstrap" not in c.selected,
    "kasada.cookie": lambda c: c.cookie(("kp_uidz",), ("kp_uidz", "x-kpsdk")),
    # ---- Akamai
    "akamai.reference_page": lambda c: _AKAMAI_REF.search(_akamai_low(c)) is not None,
    "akamai.edgesuite_errors": lambda c: "errors.edgesuite.net" in _akamai_low(c),
    "akamai.sec_cpt_challenge": lambda c: any(t in c.low for t in ("sec-cpt", "_sec/cp_challenge", "sec_cpt", "sec-if-cpt")),
    "akamai.akamaighost_header": lambda c: "akamaighost" in c.h.get("server", ""),
    "akamai.server_header": lambda c: "akamaighost" in c.h.get("server", "") and "akamai.akamaighost_header" not in c.selected,
    "akamai.cookie": lambda c: c.cookie(("_abck", "bm_sv", "ak_bmsc", "bm_sz", "bm_mi")),
    # ---- AWS WAF
    "aws_waf.action_challenge": lambda c: _waf_action(c) == "challenge",
    "aws_waf.action_captcha": lambda c: _waf_action(c) == "captcha",
    "aws_waf.action_block": lambda c: bool(_waf_action(c)) and _waf_action(c) not in ("challenge", "captcha"),
    "aws_waf.goku_props": lambda c: "gokuprops" in c.low,
    "aws_waf.captcha_page": lambda c: _AWS_CAPTCHA.search(c.low) is not None,
    "aws_waf.waf_script": lambda c: _AWS_SCRIPT.search(c.low) is not None,
    "aws_waf.cloudfront_blocked": lambda c: "generated by cloudfront" in c.low and "request blocked" in c.low,
    "aws_waf.marker_on_block": lambda c: c.status in _HARD and "awswaf" in c.low,
    "aws_waf.sdk": lambda c: ("awswafintegration" in c.low or "awswaf.com" in c.low) and "aws_waf.waf_script" not in c.selected,
    "aws_waf.cookie": lambda c: c.cookie(("aws-waf-token",)),
    # ---- Imperva
    "imperva.incident_page": lambda c: "incapsula incident" in c.low,
    "imperva.block_resource": lambda c: "_incapsula_resource" in c.low and _INCAP_BLOCK_RESOURCE.search(c.low) is not None,
    "imperva.pardon_interruption": lambda c: "pardon our interruption" in c.low and _IMPERVA_TITLE.search(c.low) is not None,
    "imperva.block_text": lambda c: any(t in c.low for t in ("additional security check", "blocked by our security service")),
    "imperva.script_on_403": lambda c: c.status == 403 and "_incapsula_resource" in c.low,
    "imperva.cdn_headers": _cdn_imperva,
    "imperva.injected_script": lambda c: "_incapsula_resource?swjiylwa" in c.low,
    "imperva.cookie": lambda c: c.cookie(prefixes=("incap_ses_", "visid_incap_", "nlbi_")),
}

# The unnamed-vendor rules, found through the wording of the legacy evidence (a heading or page-text denial leaves no marker to
# re-match; the evidence strings are fixed templates of ``diagnose_block``, and a corpus test pins that each maps to a rule).
_GENERIC_BY_EVIDENCE = (
    ("captcha widget is the whole page", "generic.captcha_wall"),
    ("in the title or heading", "generic.denial_heading"),
    ("is the page's text", "generic.denial_text"),
    ("sucuri cloudproxy", "generic.sucuri_challenge"),
    ("radware bot manager", "generic.radware_bot_manager"),
    ("non-standard", "generic.status_999"),
)

_RECAPTCHA_MARKERS = ("g-recaptcha", "grecaptcha", "recaptcha/api.js", "google.com/recaptcha")
_HCAPTCHA_MARKERS = ("h-captcha", "hcaptcha.com")


# ------------------------------------------------------------------------------------------------------------ helpers
def confidence_of(rule_ids_and_weights: Iterable[tuple[str, float]]) -> float:
    """``0.0`` without rules; else ``round(min(0.99, max(weight) + min(0.03, 0.005 * (distinct_ids - 1))), 3)``."""
    seen: dict[str, float] = {}
    for rid, weight in rule_ids_and_weights:
        seen[rid] = max(weight, seen.get(rid, 0.0))
    if not seen:
        return 0.0
    return round(min(0.99, max(seen.values()) + min(0.03, 0.005 * (len(seen) - 1))), 3)


def evidence_item(rule: Rule, status: int) -> EvidenceItem:
    """The evidence of a rule: its fixed description (plus the HTTP status, an integer) and its own canonical marker."""
    detail = rule.detail if rule.source == "status" else f"{rule.detail} on HTTP {status}"
    return EvidenceItem(rule_id=rule.id, source=rule.source, detail=detail, matched=rule.matched, weight=rule.weight)  # type: ignore[arg-type]


def _clean_cookie_names(names: Iterable[Any]) -> frozenset[str]:
    out: set[str] = set()
    try:
        for n in names:
            if isinstance(n, str) and 0 < len(n) <= 100:
                out.add(n.lower())
                if len(out) >= _MAX_COOKIE_NAMES:
                    break
    except Exception:
        pass
    return frozenset(out)


def norm_status(status: Any) -> int:
    """``status`` as an int in 0-999 (a numeric string is read; anything else, a bool or an out-of-range number is ``0``)."""
    if isinstance(status, str) and status.isascii() and status.strip().isdigit() and len(status.strip()) <= 3:
        status = int(status)
    if isinstance(status, bool) or not isinstance(status, int) or not 0 <= status <= 999:
        return 0
    return status


def _decision(kind: str) -> tuple[bool, RecommendedAction, tuple[RecommendedAction, ...]]:
    """(retry_allowed, primary, alternatives) of a legacy-blocked response of this kind."""
    if kind == "rate_limit":
        return True, RecommendedAction.BACKOFF, _ACTIONS_RATE
    if kind == "block":
        return False, RecommendedAction.CONTACT_SITE_OWNER, _ACTIONS_BLOCK
    return False, RecommendedAction.USE_RECORDED_SESSION, _ACTIONS_SESSION      # challenge / captcha


def _make(status: int, legacy: LegacyVerdict, provider: DefenseProvider, ctype: ChallengeType, kind: str, blocked: bool,
          retry: bool, primary: RecommendedAction, alts: tuple[RecommendedAction, ...],
          evidence: list[EvidenceItem]) -> DefenseAssessment:
    return DefenseAssessment.model_construct(
        blocked=blocked, provider=provider, challenge_type=ctype, kind=kind,
        confidence=confidence_of((e.rule_id, e.weight) for e in evidence),
        http_status=status, recommended_action=primary, alternative_actions=list(alts), retry_allowed=retry,
        evidence=evidence, legacy=legacy)


def status_assessment(status: int, legacy: LegacyVerdict = CLEAR_LEGACY) -> DefenseAssessment:
    """The assessment of a response the legacy rules did not call a block, from its status alone (bare
    403 / 999 refused, plain 429 a rate limit, 5xx retried when ``OmniClient`` retries it, 401 asks for credentials, 2xx / 3xx
    proceed). The ordinary success path does no more than build one small object."""
    if 100 <= status < 400:
        # copied from a template, not built (about half the cost): the ordinary page of every fetch comes through here
        return _PROCEED.model_copy(update={"http_status": status, "alternative_actions": [], "evidence": [], "legacy": legacy})
    if status in (403, 999):
        rule = RULES["generic.bare_403" if status == 403 else "generic.status_999"]
        return _make(status, legacy, DefenseProvider.UNKNOWN, ChallengeType.BLOCK, "block", True, False,
                     RecommendedAction.CONTACT_SITE_OWNER, _ACTIONS_BLOCK, [evidence_item(rule, status)])
    if status == 429:
        return _make(status, legacy, DefenseProvider.NONE, ChallengeType.RATE_LIMIT, "rate_limit", False, True,
                     RecommendedAction.BACKOFF, _ACTIONS_RATE, [evidence_item(RULES["generic.http_429"], status)])
    if status == 401:
        return _make(status, legacy, DefenseProvider.NONE, ChallengeType.NONE, "none", False, False,
                     RecommendedAction.MANUAL_REVIEW, _ACTIONS_401, [])
    if status in RETRYABLE_STATUSES:
        return _make(status, legacy, DefenseProvider.NONE, ChallengeType.NONE, "none", False, True,
                     RecommendedAction.BACKOFF, (), [])
    return _make(status, legacy, DefenseProvider.NONE, ChallengeType.NONE, "none", False, False,
                 RecommendedAction.MANUAL_REVIEW, (), [])


_PROCEED = DefenseAssessment.model_construct(
    blocked=False, provider=DefenseProvider.NONE, challenge_type=ChallengeType.NONE, kind="none", confidence=0.0, http_status=200,
    recommended_action=RecommendedAction.PROCEED, alternative_actions=[], retry_allowed=True, evidence=[], legacy=CLEAR_LEGACY)


def _provider_rules(provider: DefenseProvider) -> tuple[Rule, ...]:
    return tuple(r for r in RULES_BY_PROVIDER.get(provider, ()) if r.id in _CHECKS)


def _legacy_rule(provider: DefenseProvider) -> Rule:
    """The rule that says only "the legacy detection called it", for a response no other rule names."""
    own = f"{provider.value}.legacy_detection"
    return RULES[own if own in RULES else "generic.legacy_detection"]


def _evaluate(c: _Ctx, legacy: LegacyVerdict, provider: DefenseProvider) -> list[Rule]:
    """The rules that fired for the legacy-blocked response: primaries (else the fallback, else the legacy-detection rule),
    then the weak corroboration of the provider."""
    rules = _provider_rules(provider)
    evidence_text = legacy.evidence.lower()
    generic = [RULES[rid] for needle, rid in _GENERIC_BY_EVIDENCE if needle in evidence_text and (rid != "generic.status_999" or c.status == 999)]
    matched = [r for r in rules if r.role != WEAK and _CHECKS[r.id](c)]
    primaries = [r for r in matched if r.role == PRIMARY]
    if primaries:
        selected = primaries
    else:
        selected = [r for r in matched if r.role == FALLBACK]
    selected = selected + [g for g in generic if g not in selected]
    if not selected:
        selected = [_legacy_rule(provider)]
    c.selected = frozenset(r.id for r in selected)
    weak = [r for r in rules if r.role == WEAK and _CHECKS[r.id](c)]
    return selected + weak


def _captcha_vendor(low: str) -> Optional[DefenseProvider]:
    has_re = any(m in low for m in _RECAPTCHA_MARKERS)
    has_h = any(m in low for m in _HCAPTCHA_MARKERS)
    if has_re and not has_h:
        return DefenseProvider.RECAPTCHA
    if has_h and not has_re:
        return DefenseProvider.HCAPTCHA
    return None


def _refine_type(provider_system: DefenseProvider, kind: str, ids: frozenset[str]) -> ChallengeType:
    base = _KIND_TO_TYPE.get(kind, ChallengeType.BLOCK)
    if provider_system != DefenseProvider.CLOUDFLARE:
        return base
    if kind == "challenge":
        if "cloudflare.cf_chl_opt_managed" in ids:
            return ChallengeType.MANAGED_CHALLENGE
        if "cloudflare.cf_chl_opt_js" in ids:
            return ChallengeType.JS_CHALLENGE
    elif kind == "captcha" and "cloudflare.turnstile_widget" in ids:
        return ChallengeType.TURNSTILE
    return base


def assess_response_core(status_code: int, headers: Mapping[str, str], body: str, legacy: LegacyVerdict,
                         cookie_names: Iterable[str] = ()) -> DefenseAssessment:
    """The structured assessment of one response, given its legacy verdict (see the module docstring).

    ``headers`` must map ``str`` to ``str`` and ``body`` be a ``str`` (``detector.assess_response`` guarantees both; the rules read
    at most the first ``HEAD_LIMIT`` characters); ``cookie_names`` are names only. Never raises: any failure inside the rules
    leaves the legacy-detection evidence for the provider."""
    status = norm_status(status_code)
    if legacy.system == DefenseSystem.NONE:
        return status_assessment(status, legacy)
    kind = legacy.kind if legacy.kind in _KIND_TO_TYPE else "block"
    system_provider = _SYSTEM_TO_PROVIDER.get(legacy.system, DefenseProvider.UNKNOWN)
    provider = system_provider
    try:
        h = {str(k).lower(): str(v).lower() for k, v in headers.items()} if headers else {}
        low = (body or "")[:HEAD_LIMIT].lower()
        c = _Ctx(status, h, low, _clean_cookie_names(cookie_names))
        if system_provider == DefenseProvider.UNKNOWN and kind in ("captcha", "challenge"):
            provider = _captcha_vendor(low) or provider
            if provider == DefenseProvider.UNKNOWN and "cf-turnstile" in low and "challenges.cloudflare.com" in low:
                provider = DefenseProvider.CLOUDFLARE       # a Turnstile-only wall (no "captcha" word) the legacy rules called unnamed
        fired = _evaluate(c, legacy, system_provider)
        if provider != system_provider:      # reCAPTCHA / hCaptcha / Turnstile: the wall's own rule joins the generic ones
            wall = {DefenseProvider.RECAPTCHA: "recaptcha.wall", DefenseProvider.HCAPTCHA: "hcaptcha.wall"}.get(provider, "cloudflare.turnstile_widget")
            fired = [RULES[wall]] + fired
        evidence = [evidence_item(r, status) for r in fired]
    except Exception:
        fallback = _legacy_rule(provider)
        evidence = [evidence_item(fallback, status)]
    evidence.sort(key=lambda e: -e.weight)          # stable: equal weights keep the order the rules are listed in
    ctype = _refine_type(system_provider, kind, frozenset(e.rule_id for e in evidence))
    if provider == DefenseProvider.CLOUDFLARE and system_provider == DefenseProvider.UNKNOWN:
        ctype = ChallengeType.TURNSTILE            # only the Turnstile refinement above can get here
    retry, primary, alts = _decision(kind)
    return _make(status, legacy, provider, ctype, kind, True, retry, primary, alts, evidence)


# ------------------------------------------------------------------------------------------------------ auth expiry
_LOGIN_PATH = re.compile(
    r"(?:^|/)(?:log-?in|sign-?in|sign_in|log_in|logon|sso|auth(?:enticate)?|connexion|anmelden|session/new"
    r"|(?:accounts?|users?|members?|customer|user)/(?:log-?in|sign-?in|sign_in|log_in|auth))(?:/|$|\.\w{1,5}$)")
_PASSWORD_INPUT = re.compile(r"<input\b[^>]{0,300}?type\s*=\s*[\"']?password")
_OPAQUE_SEGMENT = re.compile(r"^(?:(?=.*\d)[a-z0-9_-]{16,}|[a-z]{20,})$")
_AUTH_SCAN_LIMIT = 100_000
_MAX_LOGIN_PATH = 120


def _norm_path(url: str) -> str:
    """The path of ``url``, lower-cased, without ``;params``, query or fragment, duplicate or trailing slashes, and with opaque
    id-like segments (16+ characters with a digit) replaced by ``:id``; at most 120 characters."""
    path = urlsplit(url).path.split(";", 1)[0].lower()
    segments = [":id" if _OPAQUE_SEGMENT.match(s) else s for s in path.split("/") if s]
    return ("/" + "/".join(segments))[:_MAX_LOGIN_PATH]


def detect_auth_expiry(result: FetchResult, original_url: str, has_state: bool) -> Optional[AuthExpiryInfo]:
    """Whether a session the caller supplied looks expired. ``has_state`` means the client was given a saved session whose cookies
    match ``original_url``'s host (``bool(state and matching_state_cookies(state["cookies"], original_url))``).

    * HTTP 401 with state: expired (``http_401_with_state``). Without state it is missing credentials, not an expired session: ``None``.
    * A redirect to a login page needs all of: state; the final URL on the same host as ``original_url``; a final path that differs
      from the original and looks like a login path (``/login``, ``/signin``, ``/sso``, ...) or a final 2xx HTML page with a password
      input; and an original URL that was not itself a login path. ``login_path`` is the normalised final path, never a query
      string or a form value. A public page that redirects to a login without state is not flagged.

    No request is made, nothing is replayed or rotated; the answer is advice (re-record the session as an authorised person)."""
    try:
        if not has_state:
            return None
        status = norm_status(result.status_code)
        if status == 401:
            return AuthExpiryInfo(expired=True, reason="http_401_with_state", has_state=True)
        final, original = urlsplit(result.url), urlsplit(original_url)
        host = (final.hostname or "").lower()
        if not host or host != (original.hostname or "").lower():
            return None
        final_path, original_path = _norm_path(result.url), _norm_path(original_url)
        if final_path == original_path or _LOGIN_PATH.search(original_path):
            return None
        looks_login = _LOGIN_PATH.search(final_path) is not None
        if not looks_login:
            ctype = next((str(v).lower() for k, v in (result.headers or {}).items() if str(k).lower() == "content-type"), "")
            html = result.html if isinstance(result.html, str) else ""
            if not (200 <= status < 300 and (not ctype or "html" in ctype)
                    and "password" in html[:_AUTH_SCAN_LIMIT].lower() and _PASSWORD_INPUT.search(html[:_AUTH_SCAN_LIMIT].lower())):
                return None
        elif not 200 <= status < 300:
            return None
        return AuthExpiryInfo(expired=True, reason="redirect_to_login_with_state", has_state=True, login_path=final_path)
    except Exception:
        return None
