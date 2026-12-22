"""The structured bot-defense assessment (``assess_response`` / ``assess_result`` / ``detect_auth_expiry``): every provider and
challenge type, weak signals, status tables, hostile input, confidence, cache, redaction, auth expiry, zero network, and the
legacy bridge (``assessment.legacy`` equals ``diagnose_block`` for every committed corpus page)."""

import asyncio
import copy
import json
import pickle
import socket
import subprocess
import sys
import time

import pytest
from pydantic import ValidationError

import omniscrape
from omniscrape.classifier import classifiers, detector, signatures
from omniscrape.classifier.classifiers import confidence_of
from omniscrape.classifier.detector import (
    BlockInfo,
    assess_response,
    assess_result,
    detect_auth_expiry,
    diagnose_block,
    result_signature,
)
from omniscrape.classifier.models import (
    AuthExpiryInfo,
    ChallengeType,
    DefenseAssessment,
    DefenseProvider,
    EvidenceItem,
    LegacyVerdict,
    RecommendedAction,
)
from omniscrape.classifier.signatures import ALLOWED_MARKERS, DEFENSE_RULESET_VERSION, RULES
from omniscrape.models import DefenseSystem, FetchResult

HTML = {"content-type": "text/html; charset=utf-8"}
PROSE = "<p>" + "Our team reviews every order by hand before it leaves the warehouse. " * 30 + "</p>"      # about 2,100 characters
CF = {"server": "cloudflare", "cf-ray": "8a3f2c1d4e5b6a70-LHR"}

NO_SESSION = (RecommendedAction.USE_RECORDED_SESSION, [RecommendedAction.USE_OFFICIAL_API, RecommendedAction.CONTACT_SITE_OWNER,
                                                        RecommendedAction.USE_LICENSED_PROVIDER])
FOR_BLOCK = (RecommendedAction.CONTACT_SITE_OWNER, [RecommendedAction.USE_OFFICIAL_API, RecommendedAction.USE_LICENSED_PROVIDER,
                                                     RecommendedAction.MANUAL_REVIEW])
FOR_RATE = (RecommendedAction.BACKOFF, [RecommendedAction.USE_OFFICIAL_API, RecommendedAction.USE_LICENSED_PROVIDER])


def page(title: str, body: str = "", head: str = "") -> str:
    return f"<!DOCTYPE html><html><head><meta charset=utf-8><title>{title}</title>{head}</head><body>{body}</body></html>"


# --------------------------------------------------------------------------------------------------- fixtures
CF_MANAGED = page("Just a moment...", "<noscript>Enable JavaScript and cookies to continue</noscript>"
                  "<script>window._cf_chl_opt={cvId:'3',cZone:'shop.example',cType:'managed',cRay:'8a3f'};</script>"
                  '<script src="/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1?ray=8a3f"></script>')
CF_JS = page("Just a moment...", "<script>window._cf_chl_opt={cvId:'3',cType:'non-interactive',cRay:'8a3f'};</script>"
             '<script src="/cdn-cgi/challenge-platform/h/b/orchestrate/jsch/v1?ray=8a3f"></script>')
CF_INTERSTITIAL = page("Just a moment...", '<script src="/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1?ray=8a3f"></script>')
CF_TURNSTILE = page("Attention Required", '<div class="cf-turnstile" data-sitekey="0x4AAA"></div>'
                    '<script src="https://challenges.cloudflare.com/turnstile/v0/api.js"></script>')
CF_BLOCK = page("Attention Required! | Cloudflare", '<div id="cf-error-details"><h1>Sorry, you have been blocked</h1>'
                "<p>Cloudflare Ray ID: 8a3f2c1d4e5b6a70</p></div>")
CF_1015 = page("Error 1015 | Rate limited", "<div id='cf-wrapper'><h1>Error 1015</h1><h2>You are being rate limited</h2>"
               "<p>Cloudflare Ray ID: 8a3f</p></div>")
DD_CAPTCHA = page("shop.example", '<iframe src="https://geo.captcha-delivery.com/captcha/?initialCid=AHrlq&cid=1" width="100%" height="100%"></iframe>')
DD_INTERSTITIAL = page("shop.example", "<script>var dd={'rt':'i','cid':'AHrlq','host':'geo.captcha-delivery.com'}</script>"
                       '<script src="https://ct.captcha-delivery.com/i.js"></script>')
PX_CAPTCHA = page("Access to this page has been denied", '<div id="px-captcha"></div><script>window._pxAppId="PXk3a9sLq2"</script>')
PX_VERIFY = page("Please wait", "<p>Verifying you are human</p>" '<script src="https://client.px-cdn.net/PXk3a9sLq2/main.min.js"></script>')
KASADA_IPS = '<html><head><script src="/149e9513-01fa-4fb0-aad4-566afd725d1b/2d206a39-8ed7-437e-a3be-862e0f06eea3/ips.js?x=1"></script></head></html>'
AKAMAI_REF = ("<HTML><HEAD><TITLE>Access Denied</TITLE></HEAD><BODY><H1>Access Denied</H1>You don't have permission to access "
              '"http&#58;&#47;&#47;shop&#46;example&#47;" on this server.<P>Reference&#32;&#35;18&#46;2b3c0f17&#46;1700000000&#46;1a2b3c4d</BODY></HTML>')
AKAMAI_CPT = page("Pardon the interruption", '<script src="/_sec/cp_challenge/ak-challenge-3-10.htm?sec-cpt=abc"></script>')
AWS_GOKU = page("Challenge", '<script>window.gokuProps={"key":"AQIDAHh","iv":"A6x","context":"abc"};</script>'
                '<script src="https://abc.edge.sdk.awswaf.com/abc/def/challenge.js"></script>')
AWS_CAPTCHA = page("Human Verification", '<form action="/validateCaptcha"><p>Enter the characters you see below</p><input name="amzn"></form>')
CLOUDFRONT_BLOCK = "<html><body><h1>ERROR: The request could not be satisfied</h1><p>Request blocked.</p><pre>Generated by cloudfront (CloudFront)</pre></body></html>"
INCAP_IFRAME = ('<html><head><META NAME="ROBOTS" CONTENT="NOINDEX, NOFOLLOW"></head><body><iframe id="main-iframe" src="/_Incapsula_Resource?CWUDNSAI=24&'
                'incident_id=1127-120563392749166727&edet=12" width="100%" height="100%">Request unsuccessful. Incapsula incident ID: 1127-1205</iframe></body></html>')
PARDON = page("Pardon Our Interruption", "<h1>Pardon Our Interruption</h1><p>As you were browsing something about your browser made us think you were a bot.</p>")
RECAPTCHA_WALL = page("Please verify", '<div class="g-recaptcha" data-sitekey="6Lc"></div><script src="https://www.google.com/recaptcha/api.js"></script>'
                      "<button>Continue</button>")
HCAPTCHA_WALL = page("Please verify", '<div class="h-captcha" data-sitekey="10000000"></div><script src="https://js.hcaptcha.com/1/api.js"></script>'
                     "<button>Continue</button>")
GENERIC_DENIED = page("Access Denied", "<h1>Access Denied</h1><p>You do not have permission to view this page.</p>")
SUCURI = page("You are being redirected", "<script>sucuri_cloudproxy_js='';</script><noscript>Please wait</noscript>")


def fixture(name, status, headers, body, provider, ctype, kind, system, rules, *, blocked=True, retry=False, actions=None):
    return pytest.param(status, headers, body, provider, ctype, kind, system, rules, blocked, retry, actions, id=name)


P, C, T, A = DefenseProvider, ChallengeType, "kind", RecommendedAction
S = DefenseSystem
PROVIDER_FIXTURES = [
    # ---- Cloudflare
    fixture("cf_managed", 403, {"cf-mitigated": "challenge", **CF, **HTML}, CF_MANAGED, P.CLOUDFLARE, C.MANAGED_CHALLENGE, "challenge", S.CLOUDFLARE,
            {"cloudflare.cf_mitigated_challenge", "cloudflare.cf_chl_opt_managed", "cloudflare.challenge_platform"}),
    fixture("cf_js", 503, {**CF, **HTML}, CF_JS, P.CLOUDFLARE, C.JS_CHALLENGE, "challenge", S.CLOUDFLARE,
            {"cloudflare.cf_chl_opt_js", "cloudflare.challenge_platform"}),
    fixture("cf_generic_header_only", 200, {"cf-mitigated": "challenge", "content-type": "application/json"}, "{}", P.CLOUDFLARE, C.CHALLENGE,
            "challenge", S.CLOUDFLARE, {"cloudflare.cf_mitigated_challenge"}),
    fixture("cf_generic_interstitial_2xx", 200, HTML, CF_INTERSTITIAL, P.CLOUDFLARE, C.CHALLENGE, "challenge", S.CLOUDFLARE,
            {"cloudflare.challenge_platform", "cloudflare.just_a_moment_title"}),
    fixture("cf_turnstile", 403, HTML, CF_TURNSTILE, P.CLOUDFLARE, C.TURNSTILE, "captcha", S.CLOUDFLARE, {"cloudflare.turnstile_widget"}),
    fixture("cf_block_page", 403, {**CF, **HTML}, CF_BLOCK, P.CLOUDFLARE, C.BLOCK, "block", S.CLOUDFLARE,
            {"cloudflare.error_page", "cloudflare.attention_required_title"}, actions=FOR_BLOCK),
    fixture("cf_cdn_headers_403", 403, {**CF, **HTML}, "<html><body>x</body></html>", P.CLOUDFLARE, C.BLOCK, "block", S.CLOUDFLARE,
            {"cloudflare.cdn_headers"}, actions=FOR_BLOCK),
    fixture("cf_1015_html", 429, HTML, CF_1015, P.CLOUDFLARE, C.RATE_LIMIT, "rate_limit", S.CLOUDFLARE, {"cloudflare.error_page"},
            retry=True, actions=FOR_RATE),
    fixture("cf_1015_text", 429, {"server": "cloudflare", "content-type": "text/plain"}, "error code: 1015", P.CLOUDFLARE, C.RATE_LIMIT, "rate_limit",
            S.CLOUDFLARE, {"cloudflare.error_code_text", "cloudflare.error_1015_rate_limit"}, retry=True, actions=FOR_RATE),
    # ---- DataDome
    fixture("dd_captcha_403", 403, HTML, DD_CAPTCHA, P.DATADOME, C.CAPTCHA, "captcha", S.DATADOME, {"datadome.captcha_delivery"}),
    fixture("dd_interstitial_200", 200, HTML, DD_INTERSTITIAL, P.DATADOME, C.CHALLENGE, "challenge", S.DATADOME,
            {"datadome.captcha_delivery", "datadome.interstitial"}),
    fixture("dd_header_403", 403, {"x-datadome": "protected"}, "", P.DATADOME, C.BLOCK, "block", S.DATADOME, {"datadome.header"}, actions=FOR_BLOCK),
    fixture("dd_header_429", 429, {"x-dd-b": "1", **HTML}, page("Slow down", "<p>Too fast</p>"), P.DATADOME, C.RATE_LIMIT, "rate_limit", S.DATADOME,
            {"datadome.header"}, retry=True, actions=FOR_RATE),
    # ---- HUMAN / PerimeterX
    fixture("px_captcha_403", 403, HTML, PX_CAPTCHA, P.PERIMETERX, C.CAPTCHA, "captcha", S.PERIMETERX, {"perimeterx.px_captcha"}),
    fixture("px_verify_200", 200, HTML, PX_VERIFY, P.PERIMETERX, C.CHALLENGE, "challenge", S.PERIMETERX, {"perimeterx.tag_challenge_text"}),
    # ---- Kasada
    fixture("kasada_ips_429", 429, HTML, KASADA_IPS, P.KASADA, C.CHALLENGE, "challenge", S.KASADA, {"kasada.ips_js"}),
    fixture("kasada_header_403", 403, {"x-kpsdk-ct": "abc"}, "", P.KASADA, C.CHALLENGE, "challenge", S.KASADA, {"kasada.kpsdk_header"}),
    # ---- Akamai
    fixture("akamai_reference_403", 403, HTML, AKAMAI_REF, P.AKAMAI, C.BLOCK, "block", S.AKAMAI, {"akamai.reference_page"}, actions=FOR_BLOCK),
    fixture("akamai_header_403", 403, {"server": "AkamaiGHost", **HTML}, "<html><body>x</body></html>", P.AKAMAI, C.BLOCK, "block", S.AKAMAI,
            {"akamai.akamaighost_header"}, actions=FOR_BLOCK),
    fixture("akamai_sec_cpt_200", 200, HTML, AKAMAI_CPT, P.AKAMAI, C.CHALLENGE, "challenge", S.AKAMAI, {"akamai.sec_cpt_challenge"}),
    # ---- AWS WAF
    fixture("aws_action_captcha_200", 200, {"x-amzn-waf-action": "captcha"}, "", P.AWS_WAF, C.CAPTCHA, "captcha", S.AWS_WAF, {"aws_waf.action_captcha"}),
    fixture("aws_action_challenge_202", 202, {"x-amzn-waf-action": "challenge", **HTML}, "<html></html>", P.AWS_WAF, C.CHALLENGE, "challenge",
            S.AWS_WAF, {"aws_waf.action_challenge"}),
    fixture("aws_goku_405", 405, HTML, AWS_GOKU, P.AWS_WAF, C.CHALLENGE, "challenge", S.AWS_WAF, {"aws_waf.goku_props", "aws_waf.waf_script"}),
    fixture("aws_captcha_page_403", 403, HTML, AWS_CAPTCHA, P.AWS_WAF, C.CAPTCHA, "captcha", S.AWS_WAF, {"aws_waf.captcha_page"}),
    fixture("aws_cloudfront_403", 403, HTML, CLOUDFRONT_BLOCK, P.AWS_WAF, C.BLOCK, "block", S.AWS_WAF, {"aws_waf.cloudfront_blocked"}, actions=FOR_BLOCK),
    # ---- Imperva
    fixture("imperva_iframe_403", 403, HTML, INCAP_IFRAME, P.IMPERVA, C.BLOCK, "block", S.IMPERVA,
            {"imperva.block_resource", "imperva.incident_page"}, actions=FOR_BLOCK),
    fixture("imperva_pardon_200", 200, HTML, PARDON + "<!--Incapsula-->", P.IMPERVA, C.CHALLENGE, "challenge", S.IMPERVA, {"imperva.pardon_interruption"}),
    fixture("imperva_headers_403", 403, {"x-iinfo": "4-1-1 NNNN CT(0 0 0)", **HTML}, "<html><body>x</body></html>", P.IMPERVA, C.BLOCK, "block",
            S.IMPERVA, {"imperva.cdn_headers"}, actions=FOR_BLOCK),
    # ---- reCAPTCHA / hCaptcha (legacy system stays UNKNOWN)
    fixture("recaptcha_wall", 200, HTML, RECAPTCHA_WALL, P.RECAPTCHA, C.CAPTCHA, "captcha", S.UNKNOWN, {"recaptcha.wall", "generic.captcha_wall"}),
    fixture("hcaptcha_wall", 403, HTML, HCAPTCHA_WALL, P.HCAPTCHA, C.CAPTCHA, "captcha", S.UNKNOWN, {"hcaptcha.wall", "generic.captcha_wall"}),
    # ---- generic / unknown
    fixture("generic_denial_heading", 403, HTML, GENERIC_DENIED, P.UNKNOWN, C.BLOCK, "block", S.UNKNOWN, {"generic.denial_heading"}, actions=FOR_BLOCK),
    fixture("sucuri_challenge", 200, HTML, SUCURI, P.UNKNOWN, C.CHALLENGE, "challenge", S.UNKNOWN, {"generic.sucuri_challenge"}),
    fixture("status_999", 999, {}, "", P.UNKNOWN, C.BLOCK, "block", S.UNKNOWN, {"generic.status_999"}, actions=FOR_BLOCK),
]


@pytest.mark.parametrize("status,headers,body,provider,ctype,kind,system,rules,blocked,retry,actions", PROVIDER_FIXTURES)
def test_every_provider_and_challenge_type_has_a_full_structured_assessment(status, headers, body, provider, ctype, kind, system, rules, blocked,
                                                                           retry, actions):
    a = assess_response(status, headers, body)
    assert isinstance(a, DefenseAssessment)
    assert (a.blocked, a.provider, a.challenge_type, a.kind) == (blocked, provider, ctype, kind)
    assert a.http_status == status and a.retry_allowed is retry
    assert (a.legacy.system, a.legacy.kind) == (system, kind)
    ids = {e.rule_id for e in a.evidence}
    assert rules <= ids, (rules, ids)
    assert a.evidence and 0.0 < a.confidence <= 0.99
    primary, alts = actions or NO_SESSION
    assert (a.recommended_action, a.alternative_actions) == (primary, alts)
    assert a.legacy == LegacyVerdict(**{"system": system, "kind": kind, "evidence": diagnose_block(status, headers, body).evidence})


def test_every_provider_value_is_covered_by_a_fixture():
    covered = {p.values[3] for p in PROVIDER_FIXTURES}
    assert covered == set(DefenseProvider) - {DefenseProvider.NONE}
    types = {p.values[4] for p in PROVIDER_FIXTURES}
    assert types == set(ChallengeType) - {ChallengeType.NONE}


def test_a_cloudflare_header_alone_is_a_generic_challenge_and_a_body_rule_refines_it():
    only = assess_response(403, {"cf-mitigated": "challenge", "content-type": "application/json"}, "{}")
    assert only.challenge_type == ChallengeType.CHALLENGE and [e.rule_id for e in only.evidence] == ["cloudflare.cf_mitigated_challenge"]
    refined = assess_response(403, {"cf-mitigated": "challenge", **HTML}, CF_MANAGED)
    assert refined.challenge_type == ChallengeType.MANAGED_CHALLENGE
    assert assess_response(403, {"cf-mitigated": "block", **HTML}, "<html></html>").challenge_type == ChallengeType.BLOCK


def test_the_plans_example_json_shape():
    a = assess_response(403, {"cf-mitigated": "challenge", **CF, **HTML}, CF_MANAGED)
    data = json.loads(a.model_dump_json())
    assert set(data) == {"blocked", "provider", "challenge_type", "kind", "confidence", "http_status", "recommended_action",
                         "alternative_actions", "retry_allowed", "evidence", "legacy"}
    assert data["provider"] == "cloudflare" and data["challenge_type"] == "managed_challenge" and data["legacy"]["system"] == "cloudflare"
    assert set(data["evidence"][0]) == {"rule_id", "source", "detail", "matched", "weight"}
    assert data["evidence"][0]["rule_id"] == "cloudflare.cf_mitigated_challenge" and data["evidence"][0]["weight"] == 0.97


# --------------------------------------------------------------------------------------------------- weak signals
WEAK_PAGES = [
    pytest.param(200, {"set-cookie": "__cf_bm=abc; Path=/", **CF, **HTML},
                 page("Shop", PROSE + '<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script>'), id="cloudflare_jsd_snippet"),
    pytest.param(200, {"set-cookie": "datadome=abc; Path=/", **HTML}, page("Tickets", PROSE + '<script src="https://js.datadome.co/tags.js"></script>'),
                 id="datadome_tag"),
    pytest.param(200, HTML, page("Flights", PROSE + '<script>window._pxAppId="PXk3a9sLq2"</script><script src="//client.px-cdn.net/PXk3a9sLq2/main.min.js"></script>'),
                 id="px_sensor"),
    pytest.param(200, HTML, page("Shop", PROSE + '<script src="/149e9513-01fa-4fb0-aad4-566afd725d1b/2d206a39-8ed7-437e-a3be-862e0f06eea3/p.js"></script>'),
                 id="kasada_sdk"),
    pytest.param(200, {"x-iinfo": "4-1-1 NNNN", "x-cdn": "Imperva", **HTML}, page("Quotes", PROSE + '<script src="/_Incapsula_Resource?SWJIYLWA=719d34d3&ns=1"></script>'),
                 id="imperva_injected_script"),
    pytest.param(200, {"server": "AkamaiGHost", "set-cookie": "_abck=abc; Path=/", **HTML}, page("Hello", PROSE), id="akamai_cookies"),
    pytest.param(200, HTML, page("Shop", PROSE + '<script src="https://abc.edge.sdk.awswaf.com/abc/challenge.js"></script>'), id="aws_sdk"),
    pytest.param(200, HTML, page("Sign in", '<form><input type="password"><div class="g-recaptcha"></div></form><script src="https://www.google.com/recaptcha/api.js"></script>' + PROSE),
                 id="recaptcha_login_form"),
    pytest.param(200, HTML, page("Contact", '<form><textarea name="m"></textarea><div class="h-captcha"></div></form><script src="https://js.hcaptcha.com/1/api.js"></script>' + PROSE),
                 id="hcaptcha_contact_form"),
]


@pytest.mark.parametrize("status,headers,body", WEAK_PAGES)
def test_vendor_tags_sdks_and_cookies_on_an_ordinary_page_are_never_a_block(status, headers, body):
    a = assess_response(status, headers, body, cookie_names=["__cf_bm", "datadome", "_px3", "_abck", "incap_ses_1", "aws-waf-token"])
    assert (a.blocked, a.provider, a.challenge_type, a.kind) == (False, DefenseProvider.NONE, ChallengeType.NONE, "none")
    assert a.evidence == [] and a.confidence == 0.0 and a.retry_allowed is True and a.recommended_action == RecommendedAction.PROCEED
    assert a.legacy.system == DefenseSystem.NONE


def test_weak_corroboration_is_attached_only_when_a_primary_rule_fired():
    body = CF_MANAGED + '<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script>'
    with_cookies = assess_response(403, {"cf-mitigated": "challenge", **CF, **HTML}, body, cookie_names=["cf_clearance", "session"])
    by_id = {e.rule_id: e for e in with_cookies.evidence}
    assert by_id["cloudflare.cookie"].weight == 0.40 and by_id["cloudflare.jsd_snippet"].weight == 0.35 and by_id["cloudflare.server_header"].weight == 0.35
    assert with_cookies.evidence[0].weight == 0.97 and all(e.weight <= 0.5 for e in with_cookies.evidence if e.rule_id in {"cloudflare.cookie", "cloudflare.jsd_snippet"})
    assert with_cookies.blocked and with_cookies.confidence == 0.99               # 0.97 + 0.03 cap from 6 distinct rules
    # the same cookie and snippet without a primary rule prove nothing
    quiet = assess_response(200, {**CF, **HTML}, page("Shop", PROSE + '<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script>'),
                            cookie_names=["cf_clearance"])
    assert quiet.blocked is False and quiet.evidence == []


# --------------------------------------------------------------------------------------------------- statuses
@pytest.mark.parametrize("status,headers,body,ctype,kind,blocked,retry,primary", [
    (200, HTML, page("Hello", PROSE), C.NONE, "none", False, True, A.PROCEED),
    (204, {}, "", C.NONE, "none", False, True, A.PROCEED),
    (301, {"location": "/x"}, "", C.NONE, "none", False, True, A.PROCEED),
    (429, {"retry-after": "30", **HTML}, page("429 Too Many Requests", "<h1>Too Many Requests</h1><p>Slow down.</p>"), C.RATE_LIMIT, "rate_limit", False, True, A.BACKOFF),
    (429, CF, "<html></html>", C.RATE_LIMIT, "rate_limit", False, True, A.BACKOFF),
    (503, HTML, page("Maintenance", "<p>We will be back soon.</p>"), C.NONE, "none", False, True, A.BACKOFF),
    (503, {**CF, **HTML}, page("Maintenance", "<p>Back soon.</p>"), C.NONE, "none", False, True, A.BACKOFF),
    (500, {}, "oops", C.NONE, "none", False, True, A.BACKOFF),
    (502, {}, "", C.NONE, "none", False, True, A.BACKOFF),
    (501, {}, "", C.NONE, "none", False, False, A.MANUAL_REVIEW),
    (401, HTML, page("Sign in", "<p>Please sign in.</p>"), C.NONE, "none", False, False, A.MANUAL_REVIEW),
    (404, HTML, page("Not found", "<p>No such page.</p>"), C.NONE, "none", False, False, A.MANUAL_REVIEW),
    (405, HTML, page("Method Not Allowed", "<p>Use POST.</p>"), C.NONE, "none", False, False, A.MANUAL_REVIEW),
    (403, HTML, "", C.BLOCK, "block", True, False, A.CONTACT_SITE_OWNER),
    (403, {"content-type": "application/json"}, '{"error":"forbidden"}', C.BLOCK, "block", True, False, A.CONTACT_SITE_OWNER),
])
def test_status_table_without_a_recognised_defense(status, headers, body, ctype, kind, blocked, retry, primary):
    a = assess_response(status, headers, body)
    assert (a.challenge_type, a.kind, a.blocked, a.retry_allowed, a.recommended_action) == (ctype, kind, blocked, retry, primary)
    assert a.legacy.system == DefenseSystem.NONE or status == 503 and "cloudflare" in str(headers)


def test_bare_403_is_unknown_with_one_rule_and_a_plain_429_is_a_rate_limit_that_is_not_a_block():
    bare = assess_response(403, {}, "")
    assert (bare.provider, bare.legacy.system, bare.legacy.kind, bare.legacy.reason) == (DefenseProvider.UNKNOWN, DefenseSystem.NONE, "none", None)
    assert [(e.rule_id, e.source, e.weight) for e in bare.evidence] == [("generic.bare_403", "status", 0.8)] and bare.confidence == 0.8
    limited = assess_response(429, {}, "")
    assert (limited.blocked, limited.provider, limited.challenge_type) == (False, DefenseProvider.NONE, ChallengeType.RATE_LIMIT)
    assert [e.rule_id for e in limited.evidence] == ["generic.http_429"] and limited.confidence == 0.8
    assert (limited.recommended_action, limited.alternative_actions) == FOR_RATE


def test_401_asks_for_credentials_and_is_not_a_block():
    a = assess_response(401, {"www-authenticate": "Bearer"}, "")
    assert (a.blocked, a.challenge_type, a.retry_allowed, a.recommended_action) == (False, ChallengeType.NONE, False, RecommendedAction.MANUAL_REVIEW)
    assert RecommendedAction.REAUTHENTICATE in a.alternative_actions


def test_a_vendor_rate_limit_page_is_blocked_true_with_backoff_and_a_vendor_challenge_on_429_is_not_retried():
    limited = assess_response(429, HTML, CF_1015)
    assert (limited.blocked, limited.retry_allowed, limited.recommended_action) == (True, True, RecommendedAction.BACKOFF)
    challenge = assess_response(429, HTML, KASADA_IPS)
    assert (challenge.blocked, challenge.retry_allowed, challenge.challenge_type) == (True, False, ChallengeType.CHALLENGE)


def test_a_challenge_served_with_503_is_not_retried_but_a_maintenance_503_is():
    assert assess_response(503, {**CF, **HTML}, CF_JS).retry_allowed is False
    assert assess_response(503, HTML, page("Maintenance", "<p>Back soon</p>")).retry_allowed is True


def test_challenge_pages_with_2xx_statuses_are_blocks():
    for status in (200, 202):
        a = assess_response(status, HTML, CF_MANAGED)
        assert a.blocked and a.provider == DefenseProvider.CLOUDFLARE and a.retry_allowed is False


def test_json_and_xml_bodies_are_never_read_as_a_block_page():
    json_body = json.dumps({"error": "blocked", "message": "Access denied: unusual traffic, verify you are human", "captcha": True})
    for status in (200, 404):
        a = assess_response(status, {"content-type": "application/json"}, json_body)
        assert a.blocked is False and a.evidence == [] and a.legacy.system == DefenseSystem.NONE
    xml = '<?xml version="1.0"?><error><message>Access denied</message><captcha>g-recaptcha</captcha></error>'
    a = assess_response(200, {"content-type": "application/xml"}, xml)
    assert a.blocked is False and a.provider == DefenseProvider.NONE
    # a data body on a 403 is a refusal (nothing says why), not a vendor's page: the CDN headers are not read either
    forbidden = assess_response(403, {"content-type": "application/json", **CF}, json_body)
    assert (forbidden.blocked, forbidden.provider, forbidden.legacy.system) == (True, DefenseProvider.UNKNOWN, DefenseSystem.NONE)
    # a header rule still applies to a JSON reply
    assert assess_response(200, {"cf-mitigated": "challenge", "content-type": "application/json"}, "{}").blocked is True


# --------------------------------------------------------------------------------------------------- hostile input
def test_malformed_input_never_raises():
    class Weird:
        def __str__(self):
            raise RuntimeError("no")

    cases = [
        (200, None, None), (None, None, None), ("403", {}, ""), (True, {}, ""), (10**30, {}, ""), (-5, {}, "x"), (200, {}, b"\xff\xfe<html>"),
        (200, {b"cf-mitigated": b"challenge"}, ""), (200, {"a": 1, "b": None, 3: "x"}, "<html>"), (200, {"a": Weird()}, ""), (200, [("a", "b")], ""),
        (200, "not a mapping", ""), (200, {}, 12345), (200, {}, bytearray(b"<title>Just a moment")), (403, {"content-type": None}, "<"),
        (200, {"": ""}, "\x00\x00"), (200, {"set-cookie": "a=b" * 10000}, "x"), (200, {}, "\ud800 lone surrogate"),
    ]
    for status, headers, body in cases:
        a = assess_response(status, headers, body, cookie_names=[1, None, "ok", b"bytes"])
        assert isinstance(a, DefenseAssessment)
    assert assess_response(200, {}, "", cookie_names=None).blocked is False        # a non-iterable of names
    assert assess_response(200, {}, "", cookie_names=42).blocked is False
    assert assess_response("403", {}, "").blocked is True and assess_response(True, {}, "").http_status == 0
    # bytes and a non-str mapping are read like their text
    assert assess_response(403, {b"cf-mitigated": b"challenge"}, b"{}").provider == DefenseProvider.CLOUDFLARE


def test_hostile_pages_are_fast_and_linear():
    def timed(status, headers, body):
        best = 1e9
        for _ in range(3):
            t = time.perf_counter()
            assess_response(status, headers, body)
            best = min(best, time.perf_counter() - t)
        return best

    shapes = {
        "angle_brackets": lambda n: "<" * n,
        "huge_title": lambda n: "<html><title>" + "Just a moment " * (n // 14) + "</title>",
        "nested_scripts": lambda n: "<script>" * (n // 8),
        "block_status_noise": lambda n: "x " * (n // 2),
        "markers": lambda n: "px-captcha challenge-platform captcha-delivery.com " * (n // 48),
    }
    for name, make in shapes.items():
        for status, headers in ((200, HTML), (403, {**CF, **HTML}), (429, HTML)):
            small, big = timed(status, headers, make(1_000_000)), timed(status, headers, make(4_000_000))
            assert big < 0.25, (name, status, big)                      # about 50 ms on a quiet machine; generous for a loaded runner
            assert big < small * 12 + 0.02, (name, status, small, big)   # linear in what is read: the rules read at most the first 20 KB


def test_one_megabyte_bodies_and_header_floods_stay_cheap():
    t = time.perf_counter()
    for _ in range(5):
        assess_response(403, {f"x-h{i}": "v" * 100 for i in range(5000)}, "<" * 1_000_000)
    assert (time.perf_counter() - t) / 5 < 0.25


# --------------------------------------------------------------------------------------------------- confidence
def test_confidence_formula_and_documented_values():
    assert confidence_of([]) == 0.0
    assert confidence_of([("a", 0.97)]) == 0.97
    assert confidence_of([("a", 0.97), ("b", 0.92)]) == 0.975
    assert confidence_of([("a", 0.92), ("b", 0.92), ("c", 0.35)]) == 0.93
    assert confidence_of([("a", 0.97), ("a", 0.5)]) == 0.97              # a repeated id counts once
    assert confidence_of([("a", 0.97)] + [(f"r{i}", 0.4) for i in range(10)]) == 0.99     # bonus capped at 0.03, total capped at 0.99
    assert confidence_of([("a", 0.8), ("b", 0.4)]) == 0.805
    # documented fixture values
    assert assess_response(403, {"cf-mitigated": "challenge", "content-type": "application/json"}, "{}").confidence == 0.97
    assert assess_response(403, {"cf-mitigated": "challenge", "server": "cloudflare", "content-type": "application/json"}, "{}").confidence == 0.975
    assert assess_response(403, HTML, "").confidence == 0.8
    assert assess_response(429, HTML, "").confidence == 0.8
    assert assess_response(200, HTML, page("Hello", PROSE)).confidence == 0.0
    assert assess_response(403, HTML, PX_CAPTCHA).confidence == 0.925            # px-captcha + the app-id tag on a refusal
    assert assess_response(403, HTML, AWS_CAPTCHA).confidence == 0.92


def test_every_assessment_confidence_follows_its_own_evidence():
    for p in PROVIDER_FIXTURES:
        a = assess_response(*p.values[:3])
        assert a.confidence == confidence_of((e.rule_id, e.weight) for e in a.evidence)
        assert [e.weight for e in a.evidence] == sorted((e.weight for e in a.evidence), reverse=True)       # strongest first


# --------------------------------------------------------------------------------------------------- the cache
def make_result(**kw):
    base = dict(url="https://shop.example/p", status_code=200, headers=dict(HTML), html=page("Hello", PROSE), cookies={})
    base.update(kw)
    return FetchResult(**base)


def test_assess_result_caches_against_a_signature_of_its_inputs():
    r = make_result()
    first = assess_result(r)
    assert first.blocked is False and r._assessment is first and r._assessment_sig == result_signature(r)
    assert assess_result(r) is first                                        # the cache is reused
    assert assess_result(r.model_copy()) is first                           # an identical copy keeps it too
    assert r._diagnosed is False                                            # a hand-built result is assessed on demand, not marked diagnosed


@pytest.mark.parametrize("update", [
    {"status_code": 403}, {"status_code": 429}, {"html": CF_MANAGED}, {"headers": {"cf-mitigated": "challenge"}},
    {"cookies": {"datadome": "x"}}, {"headers": {**HTML, "x-extra": "1"}},
])
def test_model_copy_with_changed_inputs_is_assessed_again(update):
    r = make_result()
    stale = assess_result(r)
    copy_ = r.model_copy(update=update)
    assert copy_._assessment is stale                                       # pydantic copies the private attrs ...
    fresh = assess_result(copy_)
    assert fresh is not stale and copy_._assessment is fresh                # ... the signature check rejects them
    expected = assess_response(copy_.status_code, copy_.headers, copy_.html, cookie_names=sorted(copy_.cookies))
    assert fresh.model_dump() == expected.model_dump()


def test_a_304_style_replacement_is_assessed_for_its_own_inputs():
    cached = make_result(html=CF_MANAGED, status_code=403, headers={"cf-mitigated": "challenge"})
    assert assess_result(cached).blocked
    replaced = cached.model_copy(update={"status_code": 200, "headers": dict(HTML), "html": page("Hello", PROSE)})
    assert assess_result(replaced).blocked is False


def test_the_private_assessment_is_not_serialised_and_survives_pickle_and_copies():
    r = make_result(html=CF_MANAGED, status_code=403, headers={"cf-mitigated": "challenge"})
    a = assess_result(r)
    assert "_assessment" not in r.model_dump() and "_assessment_sig" not in r.model_dump()
    dumped = r.model_dump_json()
    assert "managed_challenge" not in dumped and "_assessment" not in dumped and "cf_mitigated" not in dumped
    assert FetchResult.model_validate_json(dumped)._assessment is None
    thawed = pickle.loads(pickle.dumps(r))
    assert thawed._assessment == a and assess_result(thawed) == a
    deep = copy.deepcopy(r)
    assert deep._assessment == a and deep._assessment is not a
    assert FetchResult(url="u", status_code=200, html="")._assessment is None
    assert FetchResult(url="u", status_code=200, html="")._assessment_sig is None


def test_assess_result_reads_cookie_names_from_cookies_the_jar_and_set_cookie():
    r = make_result(status_code=403, html=CF_MANAGED, headers={"cf-mitigated": "challenge", "set-cookie": "__cf_bm=SECRETVALUE; Path=/; HttpOnly"},
                    cookies={"cf_clearance": "SECRETVALUE2"})
    r._cookie_jar = [{"name": "jarcookie", "value": "SECRETVALUE3"}]
    assert detector.result_cookie_names(r) == ["__cf_bm", "cf_clearance", "jarcookie"]
    a = assess_result(r)
    assert any(e.rule_id == "cloudflare.cookie" for e in a.evidence)
    assert "SECRETVALUE" not in a.model_dump_json()
    # names are part of the signature: another cookie name means another assessment
    other = r.model_copy(update={"cookies": {}})
    other._cookie_jar = []
    assert result_signature(other) != result_signature(r)


def test_a_custom_fetchers_reported_defense_is_honoured_like_the_client_does():
    r = make_result(status_code=200, defense_detected=DefenseSystem.DATADOME, block_reason="custom says so")
    a = assess_result(r)
    assert (a.blocked, a.provider, a.kind, a.legacy.system, a.legacy.evidence) == (True, DefenseProvider.DATADOME, "block", DefenseSystem.DATADOME, "custom says so")
    assert a.retry_allowed is False


def test_assess_result_never_raises():
    class Broken:
        status_code = "x"

        def __getattr__(self, name):
            raise RuntimeError(name)

    assert isinstance(assess_result(Broken()), DefenseAssessment)            # type: ignore[arg-type]


# --------------------------------------------------------------------------------------------------- built-in fetchers
class _FakeHeaders(dict):
    def get_list(self, key):
        return []

    def multi_items(self):
        return list(self.items())


class _FakeResp:
    def __init__(self, url, status, headers, text, cookies=None):
        self.url, self.status_code, self.text = url, status, text
        self.headers, self.cookies = _FakeHeaders(headers), cookies or {}


async def _fetch_tier1(monkeypatch, status, headers, text, cookies=None):
    from curl_cffi.requests import AsyncSession

    from omniscrape.fetchers.http import FastFetcher

    async def fake(self, method, url, **kw):
        return _FakeResp(url, status, headers, text, cookies)

    monkeypatch.setattr(AsyncSession, "request", fake)
    fetcher = FastFetcher()
    try:
        return await fetcher.fetch("https://shop.example/p")
    finally:
        await fetcher.close()


@pytest.mark.parametrize("status,headers,text", [
    (200, HTML, page("Hello", PROSE)), (403, {"cf-mitigated": "challenge", **CF, **HTML}, CF_MANAGED), (429, HTML, "slow down"),
    (403, HTML, ""), (200, HTML, DD_CAPTCHA),
])
async def test_tier1_assesses_once_and_fills_the_legacy_fields_from_it(monkeypatch, status, headers, text):
    r = await _fetch_tier1(monkeypatch, status, headers, text, {"session": "v"})
    a = r._assessment
    info = diagnose_block(status, r.headers, r.html)
    assert r._diagnosed is True
    if 200 <= status < 400 and info.system == DefenseSystem.NONE:
        # the ordinary page: the fetcher keeps only the O(1) token (lazy assessment), assess_result rebuilds it from the status
        assert a is None and r._assessment_sig is None and r._assessment_token is not None
        assert assess_result(r) == assess_response(status, r.headers, r.html, cookie_names=["session"])
        assert (r.defense_detected, r.block_reason) == (DefenseSystem.NONE, None)
        return
    assert a is not None and assess_result(r) is a       # the cache is valid: nothing is assessed twice
    assert (r.defense_detected, r.block_reason) == (info.system, info.reason) == (a.legacy.system, a.legacy.reason)
    assert (a.legacy.system, a.legacy.kind, a.legacy.evidence) == (info.system, info.kind, info.evidence)


async def test_tier1_does_not_assess_twice(monkeypatch):
    calls = []
    real = detector.diagnose_block

    def spy(*a, **k):
        calls.append(1)
        return real(*a, **k)

    monkeypatch.setattr(detector, "diagnose_block", spy)
    r = await _fetch_tier1(monkeypatch, 200, HTML, page("Hello", PROSE))
    assert len(calls) == 1
    assess_result(r)
    assert len(calls) == 1


async def test_httpx_fetcher_assesses_once_and_marks_the_result_diagnosed():
    httpx = pytest.importorskip("httpx")
    from omniscrape.fetchers.httpx_fetcher import HttpxFetcher

    def handler(request):
        return httpx.Response(403, headers={"cf-mitigated": "challenge", "set-cookie": "__cf_bm=abc; Path=/", "content-type": "text/html"}, text=CF_MANAGED)

    fetcher = HttpxFetcher(http2=False)
    fetcher._clients[None] = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        r = await fetcher.fetch("https://shop.example/p")
    finally:
        await fetcher.close()
    a = r._assessment
    assert a is not None and r._diagnosed and assess_result(r) is a
    assert (a.provider, a.challenge_type, r.defense_detected) == (DefenseProvider.CLOUDFLARE, ChallengeType.MANAGED_CHALLENGE, DefenseSystem.CLOUDFLARE)
    assert any(e.rule_id == "cloudflare.cookie" for e in a.evidence)


@pytest.mark.parametrize("which", ["browser", "stealth"])
async def test_browser_tiers_assess_once_too(monkeypatch, tmp_path, which):
    from omniscrape.fetchers import stealth
    from omniscrape.fetchers.browser import DynamicFetcher
    from tests.unit.test_bugfixes import _persistent_fetch_harness

    monkeypatch.setattr(stealth, "_have", lambda name: False)
    _persistent_fetch_harness(monkeypatch, [])

    async def fake_run(context, page_, url, **kw):
        return {"status_code": 403, "headers": {"cf-mitigated": "challenge", "content-type": "text/html"}, "html": CF_MANAGED, "url": url,
                "cookies": {"__cf_bm": "SECRET"}, "cookie_jar": [{"name": "__cf_bm", "value": "SECRET"}], "screenshot": None, "pdf": None,
                "network": [], "actions_log": [], "action_results": []}

    import omniscrape.fetchers.browser as browser_mod

    monkeypatch.setattr(browser_mod, "run_playwright_fetch", fake_run)
    monkeypatch.setattr(stealth, "run_playwright_fetch", fake_run)
    fetcher = (DynamicFetcher(user_data_dir=str(tmp_path / "p")) if which == "browser"
               else stealth.StealthFetcher(engine="chromium", user_data_dir=tmp_path / "p"))
    try:
        r = await fetcher.fetch("https://shop.example/p")
    finally:
        await fetcher.close()
    a = r._assessment
    assert a is not None and r._diagnosed and assess_result(r) is a
    assert (a.provider, a.challenge_type) == (DefenseProvider.CLOUDFLARE, ChallengeType.MANAGED_CHALLENGE)
    assert r.defense_detected == DefenseSystem.CLOUDFLARE and r.block_reason == a.legacy.reason
    assert "SECRET" not in a.model_dump_json()


# --------------------------------------------------------------------------------------------------- redaction and models
def test_evidence_never_holds_page_text_cookie_values_or_urls():
    secret = "SECRET-TOKEN-9f3a"
    body = (page(f"Just a moment... {secret}", f'<a href="https://x.example/cb?token={secret}">go</a>')
            + "<script>window._cf_chl_opt={cType:'managed',secret:'" + secret + "'};</script>/cdn-cgi/challenge-platform/")
    a = assess_response(403, {"cf-mitigated": "challenge", "set-cookie": f"cf_clearance={secret}", "authorization": f"Bearer {secret}", **HTML}, body,
                        cookie_names=["cf_clearance"])
    blob = a.model_dump_json()
    assert secret not in blob and "token=" not in blob and "Bearer" not in blob and "https://" not in blob and "<" not in blob
    for e in a.evidence:
        assert e.matched is None or e.matched in ALLOWED_MARKERS
        assert secret not in e.detail and len(e.detail) <= 120 and (e.matched is None or len(e.matched) <= 40)
    assert secret not in a.legacy.evidence


def test_every_rule_is_well_formed_and_every_matched_label_is_allowlisted():
    import re

    assert DEFENSE_RULESET_VERSION == "2026-12-21.1" and signatures.DEFENSE_RULESET_VERSION == DEFENSE_RULESET_VERSION
    assert len(RULES) > 70
    for rid, rule in RULES.items():
        assert rid == rule.id and re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", rid), rid
        assert rule.source in ("status", "header", "cookie", "html", "text") and 0.0 < rule.weight <= 0.97
        assert len(rule.detail) + len(" on HTTP 999") <= 120 and not any(ord(c) < 32 for c in rule.detail)
        assert rule.matched is None or (len(rule.matched) <= 40 and rule.matched in ALLOWED_MARKERS)
        classifiers.evidence_item(rule, 999)            # a valid EvidenceItem
        if rule.role == signatures.WEAK:
            assert 0.35 <= rule.weight <= 0.50, rid
        elif rule.id.endswith("legacy_detection") or rule.id.startswith(("generic.", "recaptcha.", "hcaptcha.")):
            assert 0.80 <= rule.weight <= 0.85, rid
    assert RULES["cloudflare.cf_mitigated_challenge"].weight == 0.97 and RULES["generic.bare_403"].weight == 0.80
    assert not hasattr(RULES, "__setitem__")        # immutable mapping


def test_evidence_item_validators():
    ok = dict(rule_id="a.b", source="header", detail="x" * 120, matched="m" * 40, weight=0.5)
    assert EvidenceItem(**ok).detail == "x" * 120
    for bad in ({"detail": "x" * 121}, {"matched": "m" * 41}, {"detail": "a\nb"}, {"matched": "a\x00b"}, {"detail": "a\x1fb"}, {"rule_id": "a\tb"},
                {"detail": "a\x7fb"}, {"weight": 1.5}, {"weight": -0.1}, {"source": "url"}):
        with pytest.raises(ValidationError):
            EvidenceItem(**{**ok, **bad})
    assert EvidenceItem(**{**ok, "matched": None}).matched is None


def test_legacy_verdict_reason_is_worded_exactly_like_block_info():
    for system in DefenseSystem:
        for kind in ("none", "challenge", "captcha", "block", "rate_limit"):
            for evidence in ("", "cf-mitigated: challenge header on HTTP 403"):
                info = BlockInfo(system, kind, evidence)
                assert LegacyVerdict(system=system, kind=kind, evidence=evidence).reason == info.reason
    assert LegacyVerdict(system=DefenseSystem.NONE).reason is None


def test_auth_expiry_info_model():
    info = AuthExpiryInfo(expired=True, reason="http_401_with_state", has_state=True)
    assert info.login_path is None
    with pytest.raises(ValidationError):
        AuthExpiryInfo(expired=True, reason="other", has_state=True)            # type: ignore[arg-type]


def test_shared_constants_stay_in_step_with_the_modules_they_mirror():
    from omniscrape.client import RETRY_STATUSES

    assert signatures.RETRYABLE_STATUSES == frozenset(RETRY_STATUSES)
    assert classifiers.HEAD_LIMIT == detector._HEAD_LIMIT


def test_the_ordinary_page_assessments_are_independent_objects():
    a, b = assess_response(200, HTML, "<p>x</p>"), assess_response(200, HTML, "<p>y</p>")
    a.evidence.append("junk")                                                  # type: ignore[arg-type]
    a.alternative_actions.append(RecommendedAction.MANUAL_REVIEW)
    assert b.evidence == [] and b.alternative_actions == [] and assess_response(200, HTML, "<p>z</p>").evidence == []


# --------------------------------------------------------------------------------------------------- auth expiry
def login_result(url, status=200, html=None, headers=None):
    return FetchResult(url=url, status_code=status, headers=headers or dict(HTML), html=html if html is not None else page("Welcome", PROSE))


PASSWORD_PAGE = page("Please identify yourself", '<form method="post"><input type="text" name="u"><input type="password" name="p"></form>')


def test_401_with_state_is_an_expired_session_and_without_state_it_is_not():
    r = login_result("https://shop.example/account", 401)
    assert detect_auth_expiry(r, "https://shop.example/account", True) == AuthExpiryInfo(expired=True, reason="http_401_with_state", has_state=True)
    assert detect_auth_expiry(r, "https://shop.example/account", False) is None


@pytest.mark.parametrize("final", ["https://shop.example/login", "https://shop.example/users/sign_in?return_to=%2Faccount", "https://shop.example/auth/",
                                   "https://SHOP.example/signin/", "https://shop.example/account/login.php", "https://shop.example/sso"])
def test_a_redirect_to_a_login_path_with_state_is_flagged_with_the_normalised_path_only(final):
    info = detect_auth_expiry(login_result(final), "https://shop.example/account/orders", True)
    assert info is not None and info.reason == "redirect_to_login_with_state" and info.has_state and info.expired
    assert info.login_path is not None and info.login_path.startswith("/") and "?" not in info.login_path and "return_to" not in info.login_path
    assert info.login_path == info.login_path.lower()


def test_a_redirect_to_a_page_with_a_password_input_is_flagged_even_if_the_path_is_not_login_like():
    info = detect_auth_expiry(login_result("https://shop.example/welcome-back", html=PASSWORD_PAGE), "https://shop.example/account", True)
    assert info is not None and info.login_path == "/welcome-back"


@pytest.mark.parametrize("final,original,status,has_state,html", [
    ("https://shop.example/login", "https://shop.example/account", 200, False, None),          # no state: a public page redirecting to login
    ("https://other.example/login", "https://shop.example/account", 200, True, None),          # another host
    ("https://shop.example/login", "https://shop.example/login", 200, True, None),             # the original was the login page
    ("https://shop.example/signin", "https://shop.example/login", 200, True, None),            # ... a login path as well
    ("https://shop.example/account", "https://shop.example/account", 200, True, PASSWORD_PAGE),   # same path: a change-password page is not an expiry
    ("https://shop.example/pricing", "https://shop.example/account", 200, True, None),         # redirected elsewhere, no password input
    ("https://shop.example/login", "https://shop.example/account", 500, True, None),           # not a 2xx
    ("https://shop.example/blog", "https://shop.example/account", 200, True, page("Blog", "<p>Reset your password in settings.</p>" + PROSE)),
])
def test_ordinary_redirects_are_not_auth_expiry(final, original, status, has_state, html):
    assert detect_auth_expiry(login_result(final, status, html), original, has_state) is None


def test_the_login_path_drops_queries_fragments_params_and_opaque_ids():
    info = detect_auth_expiry(login_result("https://shop.example/session/abc123def456ghi789jk/login;jsessionid=XYZ?token=SECRET#frag"),
                              "https://shop.example/account", True)
    assert info is not None and "SECRET" not in info.model_dump_json() and "jsessionid" not in info.model_dump_json() and "frag" not in info.model_dump_json()
    assert info.login_path == "/session/:id/login"


def test_auth_expiry_never_raises():
    for url, original in ((None, "x"), ("", ""), ("https://a", None), ("::", "::")):
        r = FetchResult.model_construct(url=url, status_code=200, headers={}, html="")
        assert detect_auth_expiry(r, original, True) is None                    # type: ignore[arg-type]
    assert detect_auth_expiry(object(), "https://a.example/", True) is None     # type: ignore[arg-type]


# --------------------------------------------------------------------------------------------------- no network
def test_assessment_makes_no_network_calls(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("network call")

    monkeypatch.setattr(socket, "socket", boom)
    monkeypatch.setattr(socket, "create_connection", boom)
    monkeypatch.setattr(socket, "getaddrinfo", boom)
    monkeypatch.setattr(asyncio, "open_connection", boom)
    from curl_cffi.requests import AsyncSession, Session

    monkeypatch.setattr(AsyncSession, "request", boom)
    monkeypatch.setattr(Session, "request", boom)
    for p in PROVIDER_FIXTURES:
        assert assess_response(*p.values[:3]).evidence
    r = make_result(html=CF_MANAGED, status_code=403, headers={"cf-mitigated": "challenge"})
    assert assess_result(r).blocked
    assert detect_auth_expiry(login_result("https://shop.example/login"), "https://shop.example/account", True) is not None


# --------------------------------------------------------------------------------------------------- the legacy bridge
from benchmarks.common import read_text  # noqa: E402
from benchmarks.corpus.defense_cases import load_defense  # noqa: E402
from benchmarks.suites import defense_detect  # noqa: E402

DOCS = defense_detect.build_docs() if load_defense() else []
# A hand-built expectation (not computed by diagnose_block): the legacy bridge must stay exactly this, whatever the assessment adds.
@pytest.mark.parametrize("status,headers,body,expected", [
    (403, {"cf-mitigated": "challenge"}, "", ("cloudflare", "challenge", "cf-mitigated: challenge header on HTTP 403")),
    (200, {"x-amzn-waf-action": "captcha"}, "<html></html>", ("aws_waf", "captcha", "x-amzn-waf-action: captcha header on HTTP 200")),
    (403, {"x-datadome": "protected"}, "", ("datadome", "block", "x-datadome header on HTTP 403")),
    (200, HTML, CF_MANAGED, ("cloudflare", "challenge", "Cloudflare challenge page on HTTP 200")),
    (429, HTML, "<h1>Too Many Requests</h1>", ("none", "none", "")),
    (200, HTML, page("Hello", PROSE), ("none", "none", "")),
    (403, HTML, "<html><body>nope</body></html>", ("none", "none", "")),            # a bare 403: legacy says none, the assessment says block
])
def test_the_legacy_verdict_equals_a_hand_written_tuple(status, headers, body, expected):
    a = assess_response(status, headers, body)
    assert (a.legacy.system.value, a.legacy.kind, a.legacy.evidence) == expected
    info = diagnose_block(status, headers, body)
    assert (info.system.value, info.kind, info.evidence) == expected
    assert a.legacy.reason == info.reason == (None if expected[0] == "none" else f"{expected[0]} {expected[1]}: {expected[2]}")


needs_corpus = pytest.mark.skipif(not DOCS, reason="run: python -m benchmarks.corpus.defense_cases")

_KIND_TYPES = {
    "none": {ChallengeType.NONE, ChallengeType.RATE_LIMIT},
    "challenge": {ChallengeType.CHALLENGE, ChallengeType.MANAGED_CHALLENGE, ChallengeType.JS_CHALLENGE, ChallengeType.TURNSTILE},
    "captcha": {ChallengeType.CAPTCHA, ChallengeType.TURNSTILE},
    "block": {ChallengeType.BLOCK},
    "rate_limit": {ChallengeType.RATE_LIMIT},
}
_PROVIDER_OF = {
    DefenseSystem.CLOUDFLARE: DefenseProvider.CLOUDFLARE, DefenseSystem.DATADOME: DefenseProvider.DATADOME,
    DefenseSystem.PERIMETERX: DefenseProvider.PERIMETERX, DefenseSystem.KASADA: DefenseProvider.KASADA,
    DefenseSystem.AWS_WAF: DefenseProvider.AWS_WAF, DefenseSystem.AKAMAI: DefenseProvider.AKAMAI, DefenseSystem.IMPERVA: DefenseProvider.IMPERVA,
}


@needs_corpus
def test_legacy_equals_diagnose_block_for_every_committed_page_and_blocked_follows_the_decision_table():
    seen = {"defense": 0, "static_corpus": 0, "static_grid": 0, "render": 0}
    splits = set()
    blocked_pages = 0
    for d in DOCS:
        body = read_text(d["html_path"])
        a = assess_response(d["status"], d["headers"], body)
        info = diagnose_block(d["status"], d["headers"], body)
        assert (a.legacy.system, a.legacy.kind, a.legacy.evidence) == (info.system, info.kind, info.evidence), d["id"]
        assert a.legacy.reason == info.reason, d["id"]
        # the decision table: blocked for a legacy block of any kind and for a bare 403 / 999, otherwise not
        assert a.blocked == (info.blocked or d["status"] in (403, 999)), d["id"]
        # provider mapping (plan 3.3)
        if info.system in _PROVIDER_OF:
            assert a.provider == _PROVIDER_OF[info.system], d["id"]
        elif info.system == DefenseSystem.UNKNOWN:
            assert a.provider in (DefenseProvider.UNKNOWN, DefenseProvider.RECAPTCHA, DefenseProvider.HCAPTCHA, DefenseProvider.CLOUDFLARE), d["id"]
            assert a.provider != DefenseProvider.CLOUDFLARE or a.challenge_type == ChallengeType.TURNSTILE, d["id"]      # a Turnstile-only wall
            assert a.kind in ("challenge", "captcha") or a.provider == DefenseProvider.UNKNOWN, d["id"]
        else:
            assert a.provider == (DefenseProvider.UNKNOWN if a.blocked else DefenseProvider.NONE), d["id"]
        # normalised kind and challenge type
        if info.blocked:
            assert a.kind == info.kind and a.challenge_type in _KIND_TYPES[info.kind], d["id"]
            assert a.retry_allowed is (info.kind == "rate_limit") and a.recommended_action in (
                RecommendedAction.BACKOFF, RecommendedAction.USE_RECORDED_SESSION, RecommendedAction.CONTACT_SITE_OWNER), d["id"]
        elif a.blocked:
            assert (a.kind, a.challenge_type, a.retry_allowed) == ("block", ChallengeType.BLOCK, False), d["id"]
        else:                                   # ordinary: only a plain 429 carries evidence (its status rule)
            assert a.kind == ("rate_limit" if d["status"] == 429 else "none"), d["id"]
            assert bool(a.evidence) == (d["status"] == 429), d["id"]
        # evidence and confidence
        assert a.confidence == confidence_of((e.rule_id, e.weight) for e in a.evidence), d["id"]
        assert not a.blocked or a.evidence, d["id"]
        for e in a.evidence:
            assert e.rule_id in RULES and (e.matched is None or e.matched in ALLOWED_MARKERS), (d["id"], e)
            assert len(e.detail) <= 120, d["id"]
        if d["split"] == "dev":
            assert not any(e.rule_id.endswith("legacy_detection") for e in a.evidence), (d["id"], a.legacy.evidence)
        seen[d["group"] if d["group"] in seen else "defense"] += 1
        splits.add(d["split"])
        blocked_pages += a.blocked
    assert {"dev", "holdout"} <= splits and seen["static_corpus"] and seen["static_grid"] and seen["render"] and seen["defense"] > 150
    assert blocked_pages > 100


@needs_corpus
def test_the_corpus_covers_every_provider_and_challenge_type_through_the_assessment():
    providers, types = set(), set()
    for d in DOCS:
        a = assess_response(d["status"], d["headers"], read_text(d["html_path"]))
        providers.add(a.provider)
        types.add(a.challenge_type)
    assert providers >= set(DefenseProvider)
    assert types >= {ChallengeType.NONE, ChallengeType.CHALLENGE, ChallengeType.CAPTCHA, ChallengeType.BLOCK, ChallengeType.RATE_LIMIT,
                     ChallengeType.MANAGED_CHALLENGE}


@needs_corpus
def test_static_pages_are_ordinary_not_blocked_assessments():
    n = 0
    for d in DOCS:
        if d["group"] in ("static_corpus", "static_grid", "render"):
            a = assess_response(d["status"], d["headers"], read_text(d["html_path"]))
            assert not a.blocked and a.evidence == [] and a.recommended_action == RecommendedAction.PROCEED, d["id"]
            n += 1
    assert n > 200


# --------------------------------------------------------------------------------------------------- exports and import cost
@pytest.mark.parametrize("name", ["DefenseAssessment", "DefenseProvider", "ChallengeType", "RecommendedAction", "EvidenceItem", "LegacyVerdict",
                                  "AuthExpiryInfo", "assess_response", "assess_result", "detect_auth_expiry"])
def test_phase_one_names_are_public(name):
    assert name in omniscrape.__all__ and name in omniscrape._LAZY_IMPORTS and getattr(omniscrape, name) is not None
    import omniscrape.classifier as pkg

    assert name in pkg.__all__


def test_import_omniscrape_stays_lazy():
    code = ("import sys, omniscrape; print(sorted(m for m in sys.modules if m.startswith('omniscrape')))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    assert out.strip() == "['omniscrape', 'omniscrape._version']"
    out = subprocess.run([sys.executable, "-c", "import sys, omniscrape; omniscrape.assess_response; print('omniscrape.classifier.classifiers' in sys.modules)"],
                         capture_output=True, text=True, check=True).stdout
    assert out.strip() == "True"


# ---------------------------------------------------------------------------------------- batch 1 review fixes
async def test_a_mutated_copy_of_a_clean_fetched_page_is_assessed_again(monkeypatch):
    from omniscrape.classifier.strategies import detected_block, is_clean_success

    r = await _fetch_tier1(monkeypatch, 200, HTML, page("Hello", PROSE))
    assert r._assessment_sig is None and r._assessment is None and r._assessment_token is not None
    assert is_clean_success(r) and not detected_block(r) and assess_result(r) == assess_response(200, r.headers, r.html)
    assert is_clean_success(r.model_copy())                                            # an unchanged copy is still the fetched page
    mutated = r.model_copy(update={"headers": {**r.headers, "cf-mitigated": "challenge"}})
    assert not is_clean_success(mutated)
    a = assess_result(mutated)
    assert a.blocked and a.provider == DefenseProvider.CLOUDFLARE and a.challenge_type == ChallengeType.CHALLENGE
    assert detected_block(mutated) is True
    for update in ({"status_code": 403}, {"html": CF_MANAGED}):
        copy = r.model_copy(update=update)
        assert not is_clean_success(copy) and assess_result(copy).blocked and detected_block(copy)
    r.headers["cf-mitigated"] = "challenge"                                           # an in-place edit changes the header count
    assert not is_clean_success(r) and assess_result(r).blocked


async def test_blocked_and_non_2xx_pages_keep_the_sealed_assessment(monkeypatch):
    for status, headers, text in ((403, {"cf-mitigated": "challenge", **CF, **HTML}, CF_MANAGED), (404, HTML, "gone"), (429, HTML, "slow down")):
        r = await _fetch_tier1(monkeypatch, status, headers, text)
        assert r._assessment is not None and r._assessment_sig is not None and r._assessment_token is None


class _StrWhoseStrRaises(str):
    __slots__ = ()

    def __str__(self):
        raise RuntimeError("no __str__ for you")


def test_a_str_subclass_whose_str_raises_does_not_break_the_assessment():
    body = _StrWhoseStrRaises(page("Hello", PROSE))
    a = assess_response(200, HTML, body)
    assert a.blocked is False and a.legacy.system == DefenseSystem.NONE
    blocked = assess_response(403, {"cf-mitigated": "challenge"}, _StrWhoseStrRaises("<html></html>"))
    assert blocked.blocked and blocked.provider == DefenseProvider.CLOUDFLARE


def test_a_fetcher_reported_block_reason_is_cut_inside_legacy_verdict():
    assert len(LegacyVerdict(system=DefenseSystem.AKAMAI, kind="block", evidence="x" * 500).evidence) == 120
    reported = FetchResult(url="https://a.test/", status_code=200, html="<html><body>ok</body></html>", defense_detected=DefenseSystem.AKAMAI,
                           block_reason="akamai block: " + "secret-text " * 100)
    a = assess_result(reported)
    assert a.blocked and len(a.legacy.evidence) == 120 and len(a.legacy.reason) <= 140


TURNSTILE_WALL = page("Checking your browser", '<h1>Verify you are human</h1><div class="cf-turnstile" data-sitekey="0x4AAA"></div>',
                      '<script src="https://challenges.cloudflare.com/turnstile/v0/api.js"></script>')
TURNSTILE_FORM = page("Contact", "<h1>Contact us</h1><form><input name=a><div class='cf-turnstile'></div></form>" + PROSE,
                      '<script src="https://challenges.cloudflare.com/turnstile/v0/api.js"></script>')


def test_a_turnstile_only_wall_on_a_2xx_is_cloudflare_turnstile_while_the_legacy_verdict_is_unchanged():
    a = assess_response(200, HTML, TURNSTILE_WALL)
    info = diagnose_block(200, HTML, TURNSTILE_WALL)
    assert (info.system, info.kind) == (DefenseSystem.UNKNOWN, "challenge")                   # legacy, as it was
    assert (a.legacy.system, a.legacy.kind, a.legacy.evidence) == (info.system, info.kind, info.evidence)
    assert a.blocked and a.provider == DefenseProvider.CLOUDFLARE and a.challenge_type == ChallengeType.TURNSTILE
    assert "cloudflare.turnstile_widget" in [e.rule_id for e in a.evidence] and a.retry_allowed is False
    assert a.confidence == confidence_of((e.rule_id, e.weight) for e in a.evidence)
    form = assess_response(200, HTML, TURNSTILE_FORM)                                       # a widget on an ordinary form is not a wall
    assert not form.blocked and form.provider == DefenseProvider.NONE


def test_the_auth_expiry_login_path_masks_a_long_letters_only_segment():
    final = FetchResult(url="https://a.test/account/login/abcdefghijklmnopqrstuv?next=%2Fx", status_code=200,
                        html="<html><body>sign in</body></html>", headers=HTML)
    info = detect_auth_expiry(final, "https://a.test/dashboard", has_state=True)
    assert info is not None and info.login_path == "/account/login/:id"
    assert "abcdefghijklmnopqrstuv" not in info.model_dump_json()
    other_host = FetchResult(url="https://sso.example/login", status_code=200, html="<input type=password>", headers=HTML)
    assert detect_auth_expiry(other_host, "https://a.test/dashboard", has_state=True) is None        # a cross-host SSO is never flagged


def test_classify_result_for_a_block_no_longer_recommends_the_stealth_fetcher():
    from omniscrape.classifier.detector import classify_result
    from omniscrape.models import PageType

    for status, headers, body in ((403, {"x-datadome": "protected"}, ""), (200, HTML, CF_MANAGED), (403, HTML, "nope")):
        c = classify_result(FetchResult(url="https://a.test/", status_code=status, headers=headers, html=body))
        assert c.page_type == PageType.ANTI_BOT and c.recommended_fetcher != "StealthFetcher"
