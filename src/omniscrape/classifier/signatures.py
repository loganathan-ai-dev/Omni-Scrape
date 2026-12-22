"""Rule metadata of the structured defense assessment: stable rule ids, weights and the canonical marker labels.

A *rule* here is a name for a signal that ``classifiers`` looks for; the matching code lives there. Rule ids are part of the
public contract (they appear in ``EvidenceItem.rule_id``, in events and in dashboards) and never change meaning: a new
signal gets a new id and ``DEFENSE_RULESET_VERSION`` moves on.

Weight classes (the strength of the signal, not a probability):

* ``0.97`` a definitive control header (``cf-mitigated``, ``x-amzn-waf-action``);
* ``0.92`` a strong provider marker on a block or challenge shell;
* ``0.85`` an identified denial (a generic CAPTCHA wall, a provider marker on a refusal status, the rule of an older detection);
* ``0.80`` a bare 403 / 999, a plain 429, a CDN-header refusal, a denial heading;
* ``0.35`` to ``0.50`` weak corroboration (an SDK tag, a cookie name, a CDN header on a page that is already a block): only ever
  attached when a primary rule fired, and never on its own.

``matched`` is the rule's own canonical marker label (at most 40 characters), never text captured from a page. The module holds
only immutable data.
"""

from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping, Optional

from omniscrape.classifier.models import DefenseProvider

DEFENSE_RULESET_VERSION = "2026-12-21.1"

W_CONTROL_HEADER = 0.97
W_STRONG = 0.92
W_IDENTIFIED = 0.85
W_GENERIC = 0.80
W_WEAK_COOKIE = 0.40
W_WEAK_TAG = 0.35

# The statuses ``OmniClient`` retries (``client.RETRY_STATUSES``; a test keeps the two in step).
RETRYABLE_STATUSES = frozenset({408, 500, 502, 503, 504, 520, 521, 522, 523, 524})

PRIMARY = "primary"
FALLBACK = "fallback"      # counts as primary only when no other primary rule of the provider matched
WEAK = "weak"              # corroboration, attached only once a primary or fallback rule fired


@dataclass(frozen=True)
class Rule:
    id: str
    provider: DefenseProvider
    source: str                       # "status" | "header" | "cookie" | "html" | "text"
    detail: str                       # a fixed description (no page text); the assessment adds the HTTP status
    matched: Optional[str]            # canonical marker label, <= 40 characters
    weight: float
    role: str = PRIMARY


_P = DefenseProvider
_RULES: tuple[Rule, ...] = (
    # ---- Cloudflare
    Rule("cloudflare.cf_mitigated_challenge", _P.CLOUDFLARE, "header", "cf-mitigated challenge header", "cf-mitigated: challenge", W_CONTROL_HEADER),
    Rule("cloudflare.cf_mitigated_block", _P.CLOUDFLARE, "header", "cf-mitigated block header", "cf-mitigated: block", W_CONTROL_HEADER),
    Rule("cloudflare.challenge_platform", _P.CLOUDFLARE, "html", "Cloudflare challenge platform script", "/cdn-cgi/challenge-platform/", W_STRONG),
    Rule("cloudflare.cf_chl_opt", _P.CLOUDFLARE, "html", "Cloudflare challenge options object", "cf_chl_opt", W_STRONG),
    Rule("cloudflare.cf_chl_opt_managed", _P.CLOUDFLARE, "html", "Cloudflare challenge script with cType managed", "cType: 'managed'", W_STRONG),
    Rule("cloudflare.cf_chl_opt_js", _P.CLOUDFLARE, "html", "Cloudflare challenge script of the JavaScript challenge type", "cType: 'non-interactive'", W_STRONG),
    Rule("cloudflare.just_a_moment_title", _P.CLOUDFLARE, "html", "Cloudflare interstitial page title", "Just a moment...", W_STRONG),
    Rule("cloudflare.attention_required_title", _P.CLOUDFLARE, "html", "Cloudflare block page title", "Attention Required! | Cloudflare", W_STRONG),
    Rule("cloudflare.turnstile_widget", _P.CLOUDFLARE, "html", "Cloudflare Turnstile widget or script host", "cf-turnstile", W_STRONG),
    Rule("cloudflare.error_page", _P.CLOUDFLARE, "html", "Cloudflare error page markup", "cf-error-details", W_STRONG),
    Rule("cloudflare.error_code_text", _P.CLOUDFLARE, "text", "Cloudflare plain-text error code", "error code: 10xx", W_STRONG),
    Rule("cloudflare.error_1015_rate_limit", _P.CLOUDFLARE, "text", "Cloudflare error 1015 (rate limited)", "error 1015", W_STRONG),
    Rule("cloudflare.cdn_headers", _P.CLOUDFLARE, "header", "Cloudflare CDN headers on a refused request", "server: cloudflare / cf-ray", W_GENERIC, FALLBACK),
    Rule("cloudflare.jsd_snippet", _P.CLOUDFLARE, "html", "Cloudflare JavaScript-detections snippet", "scripts/jsd/", W_WEAK_TAG, WEAK),
    Rule("cloudflare.server_header", _P.CLOUDFLARE, "header", "Cloudflare CDN headers", "server: cloudflare / cf-ray", W_WEAK_TAG, WEAK),
    Rule("cloudflare.cookie", _P.CLOUDFLARE, "cookie", "Cloudflare bot-management cookie name", "cf_clearance / __cf_bm", W_WEAK_COOKIE, WEAK),
    # ---- DataDome
    Rule("datadome.header", _P.DATADOME, "header", "DataDome response header on a refusal", "x-datadome / x-dd-*", W_STRONG),
    Rule("datadome.captcha_delivery", _P.DATADOME, "html", "DataDome challenge host", "captcha-delivery.com", W_STRONG),
    Rule("datadome.interstitial", _P.DATADOME, "html", "DataDome interstitial challenge marker", "interstitial", W_STRONG),
    Rule("datadome.marker_on_block", _P.DATADOME, "html", "DataDome marker on a refusal", "datadome", W_IDENTIFIED),
    Rule("datadome.cookie", _P.DATADOME, "cookie", "DataDome cookie name", "datadome", W_WEAK_COOKIE, WEAK),
    Rule("datadome.tag", _P.DATADOME, "html", "DataDome script tag", "datadome script", W_WEAK_TAG, WEAK),
    # ---- HUMAN / PerimeterX
    Rule("perimeterx.px_captcha", _P.PERIMETERX, "html", "px-captcha element", "px-captcha", W_STRONG),
    Rule("perimeterx.pxhd", _P.PERIMETERX, "html", "_pxhd marker", "_pxhd", W_STRONG),
    Rule("perimeterx.human_challenge", _P.PERIMETERX, "html", "HUMAN challenge wording", "human challenge", W_STRONG),
    Rule("perimeterx.sdk_on_block", _P.PERIMETERX, "html", "HUMAN/PerimeterX script or app id on a refusal", "px-cdn.net / _pxappid", W_IDENTIFIED),
    Rule("perimeterx.tag_challenge_text", _P.PERIMETERX, "html", "Sensor tag on a page that only verifies the visitor", "_pxappid + verify text", W_IDENTIFIED),
    Rule("perimeterx.cookie", _P.PERIMETERX, "cookie", "HUMAN/PerimeterX cookie name", "_px3 / _pxvid / _pxhd", W_WEAK_COOKIE, WEAK),
    Rule("perimeterx.sensor_tag", _P.PERIMETERX, "html", "HUMAN/PerimeterX sensor tag", "_pxappid", W_WEAK_TAG, WEAK),
    # ---- Kasada
    Rule("kasada.kpsdk_header", _P.KASADA, "header", "Kasada x-kpsdk response header", "x-kpsdk-*", W_STRONG),
    Rule("kasada.ips_js", _P.KASADA, "html", "Kasada ips.js challenge script", "ips.js", W_STRONG),
    Rule("kasada.kpsdk_bootstrap", _P.KASADA, "html", "Kasada bootstrap script on a refusal", "kpsdk / p.js", W_IDENTIFIED),
    Rule("kasada.sdk_tag", _P.KASADA, "html", "Kasada SDK tag", "kpsdk", W_WEAK_TAG, WEAK),
    Rule("kasada.cookie", _P.KASADA, "cookie", "Kasada cookie name", "kp_uidz", W_WEAK_COOKIE, WEAK),
    # ---- Akamai
    Rule("akamai.reference_page", _P.AKAMAI, "html", "Akamai denial page with a reference number", "Reference #", W_STRONG),
    Rule("akamai.edgesuite_errors", _P.AKAMAI, "html", "Akamai errors.edgesuite.net denial page", "errors.edgesuite.net", W_STRONG),
    Rule("akamai.sec_cpt_challenge", _P.AKAMAI, "html", "Akamai sec-cpt challenge markup", "sec-cpt", W_STRONG),
    Rule("akamai.akamaighost_header", _P.AKAMAI, "header", "AkamaiGHost server header on a refused request", "server: AkamaiGHost", W_GENERIC, FALLBACK),
    Rule("akamai.server_header", _P.AKAMAI, "header", "AkamaiGHost server header", "server: AkamaiGHost", W_WEAK_TAG, WEAK),
    Rule("akamai.cookie", _P.AKAMAI, "cookie", "Akamai bot-manager cookie name", "_abck / bm_sv / ak_bmsc", W_WEAK_COOKIE, WEAK),
    # ---- AWS WAF
    Rule("aws_waf.action_challenge", _P.AWS_WAF, "header", "x-amzn-waf-action challenge header", "x-amzn-waf-action: challenge", W_CONTROL_HEADER),
    Rule("aws_waf.action_captcha", _P.AWS_WAF, "header", "x-amzn-waf-action captcha header", "x-amzn-waf-action: captcha", W_CONTROL_HEADER),
    Rule("aws_waf.action_block", _P.AWS_WAF, "header", "x-amzn-waf-action header on a refusal", "x-amzn-waf-action: block", W_CONTROL_HEADER),
    Rule("aws_waf.goku_props", _P.AWS_WAF, "html", "AWS WAF challenge page properties", "gokuprops", W_STRONG),
    # Despite the provider it is filed under, these markers ("validatecaptcha", "enter the characters you see below", "we just need
    # to make sure you're not a robot") are Amazon's own Robot Check page (the retail site's CAPTCHA), not an AWS WAF page. The
    # plan maps them to AWS WAF and the mapping is kept; docs/fetching-and-stealth.md says so.
    Rule("aws_waf.captcha_page", _P.AWS_WAF, "html", "AWS WAF CAPTCHA page wording", "validatecaptcha", W_STRONG),
    Rule("aws_waf.waf_script", _P.AWS_WAF, "html", "AWS WAF integration or challenge script", "awswaf challenge script", W_STRONG),
    Rule("aws_waf.cloudfront_blocked", _P.AWS_WAF, "html", "CloudFront request-blocked page", "Request blocked", W_IDENTIFIED),
    Rule("aws_waf.marker_on_block", _P.AWS_WAF, "html", "AWS WAF marker on a refusal", "awswaf", W_IDENTIFIED),
    Rule("aws_waf.sdk", _P.AWS_WAF, "html", "AWS WAF SDK script", "awswafintegration", W_WEAK_TAG, WEAK),
    Rule("aws_waf.cookie", _P.AWS_WAF, "cookie", "AWS WAF token cookie name", "aws-waf-token", W_WEAK_COOKIE, WEAK),
    # ---- Imperva / Incapsula
    Rule("imperva.incident_page", _P.IMPERVA, "html", "Imperva incident page", "Incapsula incident", W_STRONG),
    Rule("imperva.block_resource", _P.IMPERVA, "html", "Imperva block iframe resource", "_incapsula_resource", W_STRONG),
    Rule("imperva.pardon_interruption", _P.IMPERVA, "html", "Imperva interruption page title", "Pardon Our Interruption", W_STRONG),
    Rule("imperva.block_text", _P.IMPERVA, "html", "Imperva security-service block wording", "security service block", W_STRONG),
    Rule("imperva.script_on_403", _P.IMPERVA, "html", "Incapsula script on a 403", "_incapsula_resource", W_IDENTIFIED),
    Rule("imperva.cdn_headers", _P.IMPERVA, "header", "Imperva headers or cookies on a refused request", "x-iinfo / incap_ses_", W_GENERIC, FALLBACK),
    Rule("imperva.injected_script", _P.IMPERVA, "html", "Incapsula injected script", "swjiylwa script", W_WEAK_TAG, WEAK),
    Rule("imperva.cookie", _P.IMPERVA, "cookie", "Imperva cookie name", "incap_ses_ / visid_incap_", W_WEAK_COOKIE, WEAK),
    # ---- CAPTCHA vendors with no legacy DefenseSystem of their own
    Rule("recaptcha.wall", _P.RECAPTCHA, "html", "reCAPTCHA widget on a CAPTCHA wall", "g-recaptcha", W_IDENTIFIED),
    Rule("hcaptcha.wall", _P.HCAPTCHA, "html", "hCaptcha widget on a CAPTCHA wall", "h-captcha", W_IDENTIFIED),
    # ---- generic / unknown
    Rule("generic.captcha_wall", _P.UNKNOWN, "html", "CAPTCHA widget is the whole page", "captcha widget", W_IDENTIFIED),
    Rule("generic.denial_heading", _P.UNKNOWN, "html", "Denial wording in the title or a heading", None, W_GENERIC),
    Rule("generic.denial_text", _P.UNKNOWN, "text", "Denial wording is the page's only text", None, W_GENERIC),
    Rule("generic.sucuri_challenge", _P.UNKNOWN, "html", "Sucuri CloudProxy JavaScript challenge", "sucuri_cloudproxy_js", W_IDENTIFIED),
    Rule("generic.radware_bot_manager", _P.UNKNOWN, "html", "Radware Bot Manager page", "radware bot manager", W_IDENTIFIED),
    Rule("generic.status_999", _P.UNKNOWN, "status", "Non-standard HTTP 999 refusal", "HTTP 999", W_GENERIC),
    Rule("generic.bare_403", _P.UNKNOWN, "status", "HTTP 403 with no recognised block marker", "HTTP 403", W_GENERIC),
    Rule("generic.http_429", _P.NONE, "status", "HTTP 429 with no recognised block marker", "HTTP 429", W_GENERIC),
    # ---- what a provider's older detection reports when none of the rules above can name the marker
    *(Rule(f"{p.value}.legacy_detection", p, "html", "Block verdict of the built-in rules (no canonical marker kept)", None, W_IDENTIFIED)
      for p in (_P.CLOUDFLARE, _P.DATADOME, _P.PERIMETERX, _P.KASADA, _P.AKAMAI, _P.AWS_WAF, _P.IMPERVA)),
    Rule("generic.legacy_detection", _P.UNKNOWN, "html", "Block verdict of the built-in rules (no canonical marker kept)", None, W_GENERIC),
)

RULES: Mapping[str, Rule] = MappingProxyType({r.id: r for r in _RULES})
RULES_BY_PROVIDER: Mapping[DefenseProvider, tuple[Rule, ...]] = MappingProxyType(
    {p: tuple(r for r in _RULES if r.provider == p) for p in DefenseProvider})
ALLOWED_MARKERS: frozenset[str] = frozenset(r.matched for r in _RULES if r.matched)

assert len(RULES) == len(_RULES), "duplicate rule id"
