"""Block-detection corpus: responses that ARE an anti-bot block, challenge or CAPTCHA, and look-alikes that are NOT.

Every case is one HTML body plus a JSON file with the HTTP status, the response headers and the expected answer:
``blocked`` (bool), ``system`` (a ``DefenseSystem`` value, or ``imperva`` / ``unknown`` for vendors the detector may not
know yet, or ``none``) and ``kind`` (``challenge`` | ``captcha`` | ``block`` | ``rate_limit`` | ``none``).

Positives: interstitial, CAPTCHA and "access denied" pages in the shapes the vendors really serve (Cloudflare, DataDome,
PerimeterX / HUMAN, Kasada, AWS WAF, Akamai, Imperva / Incapsula, and several vendors the detector has no name for),
on 200, 202, 403, 405, 429 and 503. A few are header-only: the body is empty or generic and only a header says "challenge".
Hard negatives (``blocked`` is false): login and contact forms that embed a CAPTCHA widget, articles and documentation
about Cloudflare / CAPTCHAs / "403 Access Denied", ordinary pages that merely carry the CDN's headers or cookies or the
vendor's script tag, a maintenance 503, a 404, a 202 API response, a redirect. The suite adds every static page of the
main, grid and render corpora as further negatives.

Only public, generic vendor markers are used (script hosts, element ids, well-known page titles and wording).

Splits: tune detectors on ``dev``; ``holdout`` is deliberately written in other styles and wording (other structure,
other phrasing of the challenge text, other markup variants of the same vendors) and is the report. Both splits are a
self-benchmark: the pages are written by hand, not captured.

Written to ``corpus/data/defense/{dev,holdout}/`` (a new folder: no existing suite reads it). The generator has no
randomness; the committed files must equal a fresh generation (``tests/unit/test_defense_corpus.py``).

The dev split also holds the independent reviewers' pages from ``defense_realish.py`` and ``defense_realish2.py`` (truth field
``"source": "realish"`` / ``"realish2"``).

Usage: python -m benchmarks.corpus.defense_cases
"""

import argparse
import json
from typing import Any

from benchmarks.common import CORPUS_DIR

DEFENSE_DIR = CORPUS_DIR / "defense"
PREFIX = "gen_"
HTML = {"content-type": "text/html; charset=UTF-8"}
JSON_CT = {"content-type": "application/json"}

SYSTEMS = {"cloudflare", "datadome", "akamai", "perimeterx", "kasada", "aws_waf", "imperva", "unknown", "none"}
KINDS = {"challenge", "captcha", "block", "rate_limit", "none"}

_PROSE = [
    "Our team reviews every order by hand before it leaves the warehouse in Leeds.",
    "Delivery usually takes between two and four working days, depending on where you live.",
    "If an item arrives damaged, send us a photograph and we will replace it free of charge.",
    "The spring catalogue includes waterproof jackets, trail shoes and a new range of insulated flasks.",
    "Members receive early access to sales and a printed copy of the annual gear guide.",
    "We publish our repair guides under an open licence so that anyone can improve and reuse them.",
    "Opening hours are nine to six on weekdays and ten to four on Saturdays, except on bank holidays.",
    "Each product page lists the materials, the weight and the country of manufacture.",
    "Customer reviews are moderated, and we never remove a review because it is critical.",
    "You can return unworn items within thirty days for a full refund to the original payment method.",
    "The committee meets on the first Tuesday of the month and the minutes are posted on the site.",
    "A newsletter goes out every other Friday with new arrivals, repair tips and a short reading list.",
]


def prose(chars: int, start: int = 0) -> str:
    out, i = "", start
    while len(out) < chars:
        out += _PROSE[i % len(_PROSE)] + " "
        i += 1
    return out.strip()


def paragraphs(chars: int, start: int = 0, per: int = 400) -> str:
    text, parts, i = prose(chars, start), [], 0
    while i < len(text):
        parts.append(f"<p>{text[i:i + per].strip()}</p>")
        i += per
    return "".join(parts)


def doc(title: str, body: str, head: str = "", lang: str = "en") -> str:
    return (f'<!DOCTYPE html><html lang="{lang}"><head><meta charset="utf-8"><meta name="viewport" '
            f'content="width=device-width, initial-scale=1"><title>{title}</title>{head}</head><body>{body}</body></html>')


def chrome(main: str, name: str = "Northfield Outdoor Supply", extra_head: str = "", title: str = "") -> str:
    nav = "".join(f'<li><a href="/{s}">{s.title()}</a></li>' for s in ("shop", "guides", "repairs", "about", "contact", "basket"))
    foot = "".join(f'<a href="/{s}">{s.title()}</a> ' for s in ("privacy", "terms", "delivery", "returns", "careers", "stockists"))
    body = (f'<header><a class="logo" href="/">{name}</a><nav><ul>{nav}</ul></nav></header><main>{main}</main>'
            f'<footer><p>&copy; 2026 {name} Ltd. Registered in England and Wales.</p><p>{foot}</p></footer>')
    return doc(title or name, body, extra_head)


CASES: list[dict[str, Any]] = []


def add(split: str, name: str, group: str, status: int, headers: dict[str, str], html: str, system: str, kind: str,
        note: str = "", vendor: str = "") -> None:
    """``group`` is ``positive`` or ``hard_negative``; negatives always expect system ``none`` and kind ``none``."""
    positive = group == "positive"
    assert system in SYSTEMS and kind in KINDS, name
    assert positive == (system != "none") == (kind != "none"), name
    CASES.append({"split": split, "name": name, "group": group, "status": status, "headers": headers, "html": html,
                  "blocked": positive, "system": system, "kind": kind, "note": note, "vendor": vendor or system})


def pos(split: str, name: str, status: int, headers: dict[str, str], html: str, system: str, kind: str, note: str = "") -> None:
    add(split, name, "positive", status, headers, html, system, kind, note)


def neg(split: str, name: str, status: int, headers: dict[str, str], html: str, note: str = "") -> None:
    add(split, name, "hard_negative", status, headers, html, "none", "none", note, vendor="none")


CF_RAY = "8a3f2c1d4e5b6a70-LHR"
CF = {"server": "cloudflare", "cf-ray": CF_RAY, **HTML}

# ======================================================================================================== dev: positives
# ---- Cloudflare
pos("dev", "cf_iuam_503", 503, {**CF, "cache-control": "no-cache"}, doc(
    "Just a moment...",
    '<div class="main-wrapper" role="main"><div class="main-content"><h1><span id="challenge-error-text">shop.example.com</span></h1>'
    '<h2 id="challenge-running">Checking your browser before accessing shop.example.com.</h2>'
    '<noscript><div id="challenge-error-title"><div class="h2"><span id="challenge-error-text">Enable JavaScript and cookies to continue</span></div></div></noscript>'
    '<div id="trk_jschal_js"></div><p>This process is automatic. Your browser will redirect to your requested content shortly.</p>'
    '<p>Please allow up to 5 seconds&hellip;</p></div></div>'
    '<script>window._cf_chl_opt={cvId:"2",cZone:"shop.example.com",cType:"non-interactive",cNounce:"41920",cRay:"8a3f2c1d4e5b6a70",cHash:"0e4c1f3a",'
    'cUPMDTk:"\\/?__cf_chl_tk=Q1w2",cFPWv:"g",cTTimeMs:"1000",cMTimeMs:"0",cTplV:5};</script>'
    '<script src="/cdn-cgi/challenge-platform/h/g/orchestrate/jsch/v1?ray=8a3f2c1d4e5b6a70"></script>'),
    "cloudflare", "challenge", "legacy 'Checking your browser' interstitial")
pos("dev", "cf_managed_403", 403, {**CF, "cf-mitigated": "challenge"}, doc(
    "Just a moment...",
    '<div class="main-wrapper" role="main"><h1>example-store.com</h1><h2 class="h2" id="challenge-running">Verify you are human by completing the action below.</h2>'
    '<div id="turnstile-wrapper"></div><noscript>Enable JavaScript and cookies to continue</noscript></div>'
    '<script>(function(){window._cf_chl_opt={cvId:"3",cZone:"example-store.com",cType:"managed",cRay:"8a3f2c1d4e5b6a70",cH:"zv8",cFPWv:"g"};'
    'var a=document.createElement("script");a.src="/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1?ray=8a3f2c1d4e5b6a70";'
    'document.getElementsByTagName("head")[0].appendChild(a);})();</script>',
    head='<meta http-equiv="refresh" content="360">'),
    "cloudflare", "challenge", "managed challenge with cf-mitigated")
pos("dev", "cf_interstitial_200", 200, {"server": "cloudflare", **HTML}, doc(
    "Just a moment...",
    '<div id="cf-wrapper"><h1>Please wait...</h1><p>Checking your browser before accessing the website.</p>'
    '<p id="cf-spinner-please-wait">Redirecting</p></div>'
    '<script>window._cf_chl_opt={cType:"interactive",cZone:"news.example.org",cRay:"7ed2a11f3b9c0d44"};</script>'
    '<script src="/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1?ray=7ed2a11f3b9c0d44"></script>'),
    "cloudflare", "challenge", "interstitial served with 200 and no cf-mitigated header")
pos("dev", "cf_error_1020_403", 403, CF, doc(
    "Attention Required! | Cloudflare",
    '<div id="cf-wrapper"><div id="cf-error-details" class="cf-error-details-wrapper"><h1 data-translate="block_headline">Sorry, you have been blocked</h1>'
    '<h2 class="cf-subheadline"><span data-translate="unable_to_access">You are unable to access</span> shop.example.com</h2>'
    '<div class="cf-section cf-highlight"><div class="cf-wrapper"><h2 data-translate="blocked_why_headline">Why have I been blocked?</h2>'
    '<p data-translate="blocked_why_detail">This website is using a security service to protect itself from online attacks. The action you just performed '
    'triggered the security solution. There are several actions that could trigger this block.</p></div></div>'
    '<div class="cf-error-footer cf-wrapper"><p><span>Cloudflare Ray ID: <strong>8a3f2c1d4e5b6a70</strong></span> &bull; <span>Your IP: 203.0.113.9</span> '
    '&bull; <span>Performance &amp; security by <a rel="noopener noreferrer" href="https://www.cloudflare.com">Cloudflare</a></span></p></div></div></div>',
    head='<link rel="stylesheet" href="/cdn-cgi/styles/cf.errors.css">'),
    "cloudflare", "block", "error 1020")
pos("dev", "cf_turnstile_page_403", 403, {"server": "cloudflare", **HTML}, chrome(
    '<h1>Verify you are human</h1><p>We need to check that you are not a robot before we show you this page.</p>'
    '<form method="POST" action="/verify"><div class="cf-turnstile" data-sitekey="0x4AAAAAAABkMYinukE8nzYS" data-theme="light"></div>'
    '<button type="submit">Continue</button></form>'
    '<script src="https://challenges.cloudflare.com/turnstile/v0/api.js" async defer></script>', title="Security check"),
    "cloudflare", "captcha", "full-page Turnstile gate on a block status")
pos("dev", "cf_header_only_403", 403, {**CF, "cf-mitigated": "challenge"}, "<html><head></head><body></body></html>",
    "cloudflare", "challenge", "no markers in the body: only cf-mitigated says challenge")
pos("dev", "cf_header_only_200", 200, {**CF, "cf-mitigated": "challenge"},
    doc("Loading", '<p>Please wait.</p>'), "cloudflare", "challenge", "challenge flagged only by the header, on 200")
pos("dev", "cf_ratelimit_429", 429, {**CF, "retry-after": "30"}, doc(
    "Error 1015 | Rate limited",
    '<div id="cf-wrapper"><h1>Error 1015</h1><h2>You are being rate limited</h2><p>The owner of this website (api.example.com) has banned you temporarily '
    'from accessing this website.</p><p>Cloudflare Ray ID: 8a3f2c1d4e5b6a70</p></div>'),
    "cloudflare", "rate_limit", "error 1015")

# ---- DataDome
DD_COOKIE = "datadome=7Jt2o9qLw1GxkPz3RmNvB8aYhCdEf0; Max-Age=31536000; Domain=.shop.example; Path=/; Secure; SameSite=Lax"
pos("dev", "dd_captcha_403", 403, {"x-datadome": "protected", "x-dd-b": "1", "set-cookie": DD_COOKIE, **HTML}, doc(
    "shop.example",
    '<p id="cmsg">Please enable JS and disable any ad blocker</p>'
    "<script>var dd={'rt':'c','cid':'AHrlqAAAAAMA7q1fU9ZkS4kA1c8hHg==','hsh':'7B8D9B1A5E6C3F4A2D1E0F9C8B7A6D','t':'bv','s':41275,'e':'a1b2c3','host':'geo.captcha-delivery.com'}</script>"
    '<script src="https://ct.captcha-delivery.com/c.js"></script>'),
    "datadome", "captcha", "classic DataDome block page")
pos("dev", "dd_iframe_403", 403, {"set-cookie": DD_COOKIE, **HTML}, doc(
    "Access blocked",
    '<iframe src="https://geo.captcha-delivery.com/captcha/?initialCid=AHrlqAAAAAMA7q1f&hash=7B8D9B1A5E6C&cid=Zq1&t=fe&referer=https%3A%2F%2Fshop.example%2F&s=41275&e=a1b2c3" '
    'width="100%" height="100%" style="height:100vh;border:0"></iframe>'),
    "datadome", "captcha", "full-page captcha iframe")
pos("dev", "dd_interstitial_200", 200, {"set-cookie": DD_COOKIE, **HTML}, doc(
    "Verifying your device",
    '<h1>One moment, please</h1><p>We are checking that your connection looks like a person.</p>'
    "<script>var dd={'rt':'i','cid':'AHrlqAAAAAMA','hsh':'7B8D9B1A5E6C','b':998877,'s':41275,'host':'geo.captcha-delivery.com'}</script>"
    '<script src="https://ct.captcha-delivery.com/i.js"></script>'),
    "datadome", "challenge", "device-check interstitial on 200")
pos("dev", "dd_header_429", 429, {"x-datadome": "protected", "x-datadome-cid": "AHrlqAAAAAMA", "retry-after": "60", **HTML},
    doc("Too many requests", "<h1>Too many requests</h1><p>Please try again later.</p>"), "datadome", "rate_limit",
    "no marker in the body: x-datadome header")

# ---- PerimeterX / HUMAN
pos("dev", "px_press_hold_403", 403, {"set-cookie": "_pxhd=Kx8s0q1ZlM:aa11-bb22-cc33; Path=/; Max-Age=31536000", **HTML}, doc(
    "Access to this page has been denied",
    '<div class="px-captcha-container"><h1>Please verify you are a human</h1><p>Press &amp; Hold to confirm you are a human (and not a bot).</p>'
    '<div id="px-captcha"></div><p>Reference ID 5ae7b020-7a41-11ef-8c36-9d5e1c0b1a44</p></div>'
    '<script>window._pxAppId="PXk3a9sLq2";window._pxJsClientSrc="/k3a9sLq2/init.js";window._pxHostUrl="/k3a9sLq2/xhr";window._pxUuid="5ae7b020";window._pxFirstPartyEnabled=true;</script>'
    '<script src="/k3a9sLq2/captcha/captcha.js?a=c&u=5ae7b020&v=&m=0"></script>'),
    "perimeterx", "captcha", "press and hold")
pos("dev", "px_captcha_429", 429, HTML, doc(
    "Are you a robot?",
    '<h1>Are you a robot?</h1><p>We have detected unusual activity from your device. Please verify yourself.</p><div id="px-captcha"></div>'
    '<script src="https://captcha.px-cdn.net/PXk3a9sLq2/captcha.js?a=c&m=0"></script>'),
    "perimeterx", "captcha", "px-captcha widget on 429")
pos("dev", "px_short_200", 200, HTML, doc(
    "Please wait",
    '<p>Verifying your browser.</p><script>window._pxAppId="PXk3a9sLq2";var s=document.createElement("script");s.src="https://client.perimeterx.net/PXk3a9sLq2/main.min.js";'
    'document.head.appendChild(s);</script><div id="px-captcha"></div>'),
    "perimeterx", "challenge", "short page with the HUMAN sensor and an empty captcha slot, on 200")

# ---- Kasada
pos("dev", "kasada_429_ipsjs", 429, {"x-kpsdk-ct": "0Er5Dq8", **HTML}, doc(
    "", '<script>window.KPSDK={};KPSDK.now=typeof performance!=="undefined"&&performance.now?performance.now.bind(performance):Date.now.bind(Date);KPSDK.start=KPSDK.now();</script>'
    '<script src="/ips.js?KP_UIDz=0Er5Dq8nVx&KP_UIDz-ssn=0Er5Dq8nVx" async></script>'),
    "kasada", "challenge", "ips.js bootstrap on 429")
pos("dev", "kasada_403_headers", 403, {"x-kpsdk-ct": "0Er5Dq8", "x-kpsdk-cd": "{}", **HTML},
    "<html><head></head><body></body></html>", "kasada", "challenge", "header-only Kasada block")

# ---- AWS WAF
pos("dev", "awswaf_202_marker", 202, {"x-amzn-requestid": "e3a1c9", "server": "CloudFront", **HTML}, doc(
    "",
    '<script>window.gokuProps={"key":"AQIDAHg","iv":"CgAAC8","context":"Zm9v"};</script>'
    '<script src="https://3f9a1c.edge.sdk.awswaf.com/3f9a1c/2e7b6d/challenge.js"></script>'
    '<noscript><h1>JavaScript is disabled</h1>In order to continue, we need to verify that you are not a robot. This requires JavaScript.</noscript>'),
    "aws_waf", "challenge", "marker in the body on a 202 (the shape IMDb serves)")
pos("dev", "awswaf_202_header_only", 202, {"x-amzn-waf-action": "challenge", "x-amzn-requestid": "e3a1c9", **HTML},
    "<html><head></head><body></body></html>", "aws_waf", "challenge", "202 whose only signal is x-amzn-waf-action")
pos("dev", "awswaf_405_challenge", 405, {"x-amzn-waf-action": "challenge", **HTML}, doc(
    "", '<script src="https://3f9a1c.edge.sdk.awswaf.com/3f9a1c/2e7b6d/challenge.js"></script>'
        '<script>AwsWafIntegration.saveReferrer();AwsWafIntegration.checkForceRefresh();</script>'),
    "aws_waf", "challenge", "405 challenge page")
pos("dev", "awswaf_captcha_200", 200, {"x-amzn-waf-action": "captcha", **HTML}, doc(
    "Human Verification",
    '<h1>Human Verification</h1><p>Solve the puzzle to continue.</p><div id="captcha-container"></div>'
    '<script src="https://3f9a1c.edge.sdk.awswaf.com/3f9a1c/2e7b6d/jsapi.js"></script><script>AwsWafCaptcha.renderCaptcha(document.getElementById("captcha-container"),{apiKey:"k"});</script>'),
    "aws_waf", "captcha", "WAF CAPTCHA on 200")
pos("dev", "amazon_robot_503", 503, {"server": "Server", **HTML}, doc(
    "Robot Check",
    '<div class="a-container"><h4>Enter the characters you see below</h4><p>Sorry, we just need to make sure you\'re not a robot. For best results, please make sure your browser is accepting cookies.</p>'
    '<form action="/errors/validateCaptcha" method="get"><input type="text" name="field-keywords" placeholder="Type characters"><button type="submit">Continue shopping</button></form></div>'),
    "aws_waf", "captcha", "Amazon's own robot check, labelled aws_waf only because tests/unit/test_bugfixes.py pins that contract")

# ---- Akamai
pos("dev", "akamai_denied_403", 403, {"server": "AkamaiGHost", "mime-version": "1.0", **HTML}, doc(
    "Access Denied",
    '<h1>Access Denied</h1>You don\'t have permission to access "http&#58;&#47;&#47;www&#46;shop&#46;example&#47;p&#47;12345" on this server.<p>'
    'Reference #18.5f3c1b02.1735689600.1a2b3c4d<p><a href="https://errors.edgesuite.net/18.5f3c1b02.1735689600.1a2b3c4d">https://errors.edgesuite.net/18.5f3c1b02.1735689600.1a2b3c4d</a></p>'),
    "akamai", "block", "classic Akamai edge denial")
pos("dev", "akamai_plain_ref_403", 403, HTML, doc(
    "Access Denied",
    "<h1>Access Denied</h1><p>You don't have permission to access this resource.</p><p>Reference #18.5f3c1b02.1735689650.2b3c4d5e</p>"),
    "akamai", "block", "Reference # number without any Akamai header")
pos("dev", "akamai_header_only_403", 403, {"server": "AkamaiGHost", **HTML}, "<html><body><h1>Forbidden</h1></body></html>",
    "akamai", "block", "AkamaiGHost on a 403 with a generic body")

# ---- Imperva / Incapsula
INCAP_COOKIES = ("visid_incap_2381234=Qm3a9o1dTkq8vN5Hc7Zr2Y0hA2cAAAAAQUIPAAAAAAC1; expires=Sun, 12 Jan 2027 10:00:00 GMT; HttpOnly; path=/; Domain=.shop.example, "
                 "incap_ses_1127_2381234=9q1xR0wZ7Ua3pD0yb2m3D2xBA2cAAAAAhK0hL3Qm1F0JpTq1w==; path=/; Domain=.shop.example")
pos("dev", "imperva_iframe_403", 403, {"x-cdn": "Incapsula", "x-iinfo": "11-8223931-0 0NNN RT(1735689600 5) q(0 -1 -1 -1) r(0 -1) U6", "set-cookie": INCAP_COOKIES, **HTML},
    '<html style="height:100%"><head><META NAME="ROBOTS" CONTENT="NOINDEX, NOFOLLOW"><meta name="format-detection" content="telephone=no"><meta name="viewport" content="initial-scale=1.0">'
    '<meta http-equiv="X-UA-Compatible" content="IE=edge,chrome=1"></head><body style="margin:0px;height:100%"><iframe id="main-iframe" '
    'src="/_Incapsula_Resource?CWUDNSAI=24&xinfo=11-8223931-0%200NNN%20RT%281735689600%205%29&incident_id=1127000430074511282-120563392749166727&edet=12&cinfo=04000000&rpinfo=0&mth=GET" '
    'frameborder=0 width="100%" height="100%" marginheight="0px" marginwidth="0px">Request unsuccessful. Incapsula incident ID: 1127000430074511282-120563392749166727</iframe></body></html>',
    "imperva", "block", "the classic Incapsula iframe")
pos("dev", "imperva_pardon_403", 403, {"x-cdn": "Imperva", "x-iinfo": "9-1190023-0 0NNN RT(1735689700 3) q(0 -1 -1 -1) r(0 -1)", **HTML}, doc(
    "Pardon Our Interruption",
    '<div class="container"><h1>Pardon Our Interruption</h1><p>As you were browsing something about your browser made us think you were a bot. There are a few reasons this might happen:</p>'
    '<ul><li>You\'re a power user moving through this website with super-human speed.</li><li>You\'ve disabled JavaScript in your web browser.</li>'
    '<li>A third-party browser plugin, such as Ghostery or NoScript, is preventing JavaScript from running.</li></ul>'
    '<p>To regain access, please make sure that cookies and JavaScript are enabled before reloading the page.</p></div>'
    '<script type="text/javascript" src="/_Incapsula_Resource?SWJIYLWA=719d34d31c8e3a6e6fffd425f7e032f3"></script>'),
    "imperva", "challenge", "Pardon Our Interruption")
pos("dev", "imperva_pardon_200", 200, HTML, doc(
    "Pardon Our Interruption",
    '<h1>Pardon Our Interruption...</h1><p>As you were browsing something about your browser made us think you were a bot.</p>'
    '<script src="/_Incapsula_Resource?SWJIYLWA=5074a744e2e3d891814e9a2dace20bd4"></script>'),
    "imperva", "challenge", "Pardon Our Interruption served with 200")
pos("dev", "imperva_header_cookie_403", 403, {"x-iinfo": "7-3374411-0 0NNN RT(1735689800 0) q(0 -1 -1 -1) r(0 -1)", "set-cookie": INCAP_COOKIES, **HTML},
    doc("Request blocked", "<h1>Request blocked</h1><p>The security rules of this site stopped your request.</p>"),
    "imperva", "block", "only x-iinfo and incap cookies identify the vendor")
pos("dev", "imperva_cookie_newline_403", 403, {"set-cookie": INCAP_COOKIES.replace(", incap_ses", "\nincap_ses"), **HTML},
    doc("Forbidden", "<h1>Forbidden</h1><p>Your request was not allowed.</p>"),
    "imperva", "block", "set-cookie values joined with a newline (the shape Playwright returns)")

# ---- unknown vendors
pos("dev", "recaptcha_gate_403", 403, HTML, doc(
    "Verify you are human",
    '<div class="wrap"><h1>Verify you are human</h1><p>Please complete the CAPTCHA below to continue to the site.</p>'
    '<form action="/captcha/verify" method="post"><div class="g-recaptcha" data-sitekey="6LcXqzMUAAAAAJb7Z0mG8v1gJ2kq0pXw9Hc4s1nD"></div><input type="submit" value="Continue"></form></div>'
    '<script src="https://www.google.com/recaptcha/api.js" async defer></script>'),
    "unknown", "captcha", "a bare reCAPTCHA gate")
pos("dev", "recaptcha_gate_200", 200, HTML, doc(
    "Are you a robot?",
    '<h1>Are you a robot?</h1><p>Please confirm that you are a human to view this page.</p>'
    '<form method="post"><div class="g-recaptcha" data-sitekey="6LcXqzMUAAAAAJb7Z0mG8v1gJ2kq0pXw9Hc4s1nD"></div><button>I am not a robot</button></form>'
    '<script src="https://www.google.com/recaptcha/api.js"></script>'),
    "unknown", "captcha", "the same gate on a 200")
pos("dev", "hcaptcha_gate_429", 429, {"retry-after": "120", **HTML}, doc(
    "Please verify you are human",
    '<main><h1>Please verify you are human</h1><p>Unusual traffic was detected from your network.</p><div class="h-captcha" data-sitekey="10000000-ffff-ffff-ffff-000000000001"></div></main>'
    '<script src="https://js.hcaptcha.com/1/api.js" async defer></script>'),
    "unknown", "captcha", "hCaptcha gate on 429")
pos("dev", "hcaptcha_gate_200", 200, HTML, doc(
    "Checking your browser",
    '<h1>Checking your browser</h1><p>Complete the check to prove you are not a bot.</p><div class="h-captcha" data-sitekey="10000000-ffff-ffff-ffff-000000000001"></div>'
    '<script src="https://js.hcaptcha.com/1/api.js"></script>'),
    "unknown", "captcha", "hCaptcha gate on 200")
pos("dev", "access_denied_200", 200, HTML, doc(
    "Access Denied",
    '<h1>Access Denied</h1><p>Your request has been blocked because it looks automated. If you believe this is a mistake, contact support and quote your IP address.</p>'),
    "unknown", "block", "an 'Access denied' page served with 200")
pos("dev", "access_denied_503", 503, {"server": "nginx", **HTML}, doc(
    "Access denied",
    '<div style="font-family:Arial"><h1>Access denied</h1><p>Error 503. Your IP address 203.0.113.9 has been blocked due to suspicious activity.</p><p>Incident ID: 90a1-44ce-77f0</p></div>'),
    "unknown", "block", "unrecognised 503 block page")
pos("dev", "ip_blocked_403", 403, {"server": "nginx", **HTML}, doc(
    "403 Forbidden - Access Denied",
    "<h1>Access Denied</h1><p>Your access to this website has been denied by the site's firewall.</p>"),
    "unknown", "block", "generic firewall denial")
pos("dev", "unusual_traffic_429", 429, HTML, doc(
    "Unusual traffic detected",
    '<h1>About this page</h1><p>Our systems have detected unusual traffic from your computer network. This page checks to see if it is really you sending the requests, and not a robot.</p>'
    '<form action="/sorry/index" method="post"><div class="g-recaptcha" data-sitekey="6LfwuyUTAAAAAOAmoS0fdqijC2PbbdH4kjq62Y1b"></div></form>'
    '<script src="https://www.google.com/recaptcha/api.js"></script>'),
    "unknown", "captcha", "'unusual traffic' CAPTCHA page")

# ---- dev siblings of the holdout mechanisms (same mechanism, other vendor / site / wording)
pos("dev", "akamai_entity_ref_403_dev", 403, {"content-type": "text/html"}, (
    "<HTML><HEAD>\n<TITLE>Access Denied</TITLE>\n</HEAD><BODY>\n<H1>Access Denied</H1>\n \nYou don't have permission to access \"http&#58;&#47;&#47;shop&#46;outlet&#46;example&#47;cart&#47;checkout\" on this server.<P>\n"
    "Reference&#32;&#35;18&#46;2d4e6f01&#46;1735690100&#46;7a8b9c0d\n<P>https&#58;&#47;&#47;errors&#46;edgesuite&#46;net&#47;18&#46;2d4e6f01&#46;1735690100&#46;7a8b9c0d</P>\n</BODY>\n</HTML>\n"),
    "akamai", "block", "entity-encoded 'Reference #' on another URL, no Akamai header")
pos("dev", "akamai_sec_cpt_dev", 200, {"content-type": "text/html"}, doc(
    "One moment",
    '<div class="sec-container"><p>Please stand by, while we are checking your browser...</p><div id="sec-if-cpt-container" class="sec-cpt-if"></div></div>'
    '<script>var sec_cpt_cfg={"provider":"interactive","token":"AAQAAAAMx"};window.sec_cpt=sec_cpt_cfg;</script>'
    '<script type="text/javascript" src="/_sec/cp_challenge/sec-cpt-int-3-5.js"></script>'),
    "akamai", "challenge", "Akamai sec-cpt, different markup, no Akamai header")
pos("dev", "f5_request_rejected_200", 200, {"content-type": "text/html"}, (
    "<html><head><title>Request Rejected</title></head><body>The requested URL was rejected. Please consult with your administrator.<br><br>"
    "Your support ID is: 1234567890<br><br><a href='javascript:history.back();'>[Go Back]</a></body></html>"),
    "unknown", "block", "an F5 style rejection page, served with 200, no heading")
pos("dev", "modsecurity_406", 406, {"server": "Apache", "content-type": "text/html; charset=iso-8859-1"}, (
    "<!DOCTYPE HTML PUBLIC \"-//IETF//DTD HTML 2.0//EN\"><html><head><title>406 Not Acceptable</title></head><body><h1>Not Acceptable!</h1>"
    "<p>An appropriate representation of the requested resource could not be found on this server. This error was generated by Mod_Security.</p></body></html>"),
    "unknown", "block", "a ModSecurity rule rejection")
pos("dev", "geetest_or_arkose_gate_403", 403, HTML, doc(
    "Security verification",
    '<div class="gate"><h2>Complete the security verification</h2><p>We need to confirm that you are a person before you continue.</p>'
    '<div id="captcha-slot"></div></div><script src="https://static.geetest.com/v4/gt4.js"></script>'
    '<script>initGeetest4({captchaId:"647f5ed2ed8acb4be36784e01556bb71"},function(c){c.appendTo("#captcha-slot");});</script>'),
    "unknown", "captcha", "a Geetest gate")
pos("dev", "acceso_denegado_403", 403, {"server": "nginx", **HTML}, doc(
    "Acceso denegado",
    '<h1>Acceso denegado</h1><p>Su dirección IP ha sido bloqueada por nuestro cortafuegos debido a actividad sospechosa.</p><p>Identificador: 7f3a-91c0</p>', lang="es"),
    "unknown", "block", "Spanish 'Access denied' page")
pos("dev", "recaptcha_iframe_only_200", 200, HTML, (
    '<!DOCTYPE html><html><head><meta charset="utf-8"></head><body><form action="/check" method="post">'
    '<iframe src="https://www.google.com/recaptcha/api2/anchor?ar=1&k=6LcXqzMUAAAAAJb7Z0mG8v1gJ2kq0pXw9Hc4s1nD&co=aHR0cHM6Ly9leGFtcGxlLm9yZzo0NDM.&hl=en&v=abc&size=normal" '
    'width="304" height="78"></iframe><button type="submit">Submit</button></form></body></html>'),
    "unknown", "captcha", "only a reCAPTCHA iframe and a button")

# ===================================================================================================== dev: hard negatives
SITE_NOTE = "kept as a negative: the widget sits on a normal page"
neg("dev", "login_recaptcha_form", 200, {"server": "nginx", **HTML}, chrome(
    '<h1>Sign in</h1><p>Welcome back. Sign in to see your orders and saved baskets.</p>'
    '<form action="/login" method="post"><label>Email <input type="email" name="email"></label><label>Password <input type="password" name="password"></label>'
    '<div class="g-recaptcha" data-sitekey="6LcXqzMUAAAAAJb7Z0mG8v1gJ2kq0pXw9Hc4s1nD"></div><button type="submit">Sign in</button></form>'
    '<p><a href="/forgot">Forgot your password?</a></p>'
    '<script src="https://www.google.com/recaptcha/api.js" async defer></script>', title="Sign in"), SITE_NOTE)
neg("dev", "contact_turnstile_form", 200, CF, chrome(
    '<h1>Contact us</h1><p>Tell us what you need and we will reply within one working day.</p>' + paragraphs(900) +
    '<form action="/contact" method="post"><input name="name" placeholder="Your name"><input name="email" type="email" placeholder="Email"><textarea name="msg"></textarea>'
    '<div class="cf-turnstile" data-sitekey="0x4AAAAAAABkMYinukE8nzYS"></div><button>Send</button></form>'
    '<script src="https://challenges.cloudflare.com/turnstile/v0/api.js" async defer></script>', title="Contact"), "Cloudflare-fronted site with a Turnstile widget on a form")
neg("dev", "signup_hcaptcha_form", 200, HTML, chrome(
    '<h1>Create an account</h1>' + paragraphs(1200, 3) +
    '<form method="post"><input name="user"><input name="email"><input type="password" name="pw"><div class="h-captcha" data-sitekey="10000000-ffff-ffff-ffff-000000000001"></div>'
    '<button>Create account</button></form><script src="https://js.hcaptcha.com/1/api.js" async defer></script>', title="Sign up"), SITE_NOTE)
neg("dev", "password_reset_recaptcha_short", 200, HTML, doc(
    "Reset your password",
    '<div class="card"><h1>Reset your password</h1><p>Enter your email and we will send you a link.</p><form method="post" action="/reset"><input type="email" name="email" placeholder="Email address">'
    '<div class="g-recaptcha" data-sitekey="6LcXqzMUAAAAAJb7Z0mG8v1gJ2kq0pXw9Hc4s1nD"></div><button>Send link</button></form></div>'
    '<script src="https://www.google.com/recaptcha/api.js" async defer></script>'), "very little text, a reCAPTCHA widget, but a form with a purpose")
neg("dev", "article_about_cloudflare", 200, {**CF, "cf-cache-status": "HIT"}, chrome(
    '<article><h1>Why you sometimes see "Just a moment..." when you browse</h1><p class="byline">By Priya Raman &middot; 12 March 2026</p>'
    '<p>Many readers write to ask about the "Just a moment..." screen that Cloudflare sometimes shows before a page. It is a browser check: a script in the page runs a '
    'few tests, and when they pass, you are sent on to the site.</p>' + paragraphs(2600, 2) +
    '<p>Developers can see the check in their network tab as a request to <code>/cdn-cgi/challenge-platform/</code>. A site owner can tune how often visitors see it.</p>'
    + paragraphs(1800, 5) + '</article>', title="Why you see Just a moment"), "text about the challenge, not the challenge")
neg("dev", "article_captcha_ux", 200, HTML, chrome(
    '<article><h1>Are CAPTCHAs still worth it? "Verify you are human" in 2026</h1>' + paragraphs(3200, 1) +
    '<blockquote>"Please verify you are human" has become the most disliked sentence on the internet.</blockquote>' + paragraphs(2400, 6) +
    '<p>Alternatives include invisible scoring, proof-of-work and passkeys.</p></article>', title="Are CAPTCHAs worth it"), "an essay about CAPTCHAs")
neg("dev", "article_datadome_code", 200, HTML, chrome(
    '<article><h1>How bot-management vendors detect headless browsers</h1>' + paragraphs(2000, 4) +
    '<pre><code>var dd={\'rt\':\'c\',\'host\':\'geo.captcha-delivery.com\'}; // DataDome block page\nwindow._pxAppId = "PXexample"; // PerimeterX\nKPSDK.start = KPSDK.now(); // Kasada</code></pre>'
    + paragraphs(2400, 8) + '</article>', title="Detecting headless browsers"), "code samples quoting vendor markers inside a long article")
neg("dev", "article_imperva_incapsula", 200, HTML, chrome(
    '<article><h1>What "Pardon Our Interruption" means</h1><p>Readers of this forum often ask why they get a page called Pardon Our Interruption, or an Incapsula incident ID.</p>'
    + paragraphs(2800, 2) + '<p>Look for <code>_Incapsula_Resource</code> in the page source to confirm the page comes from Imperva.</p></article>', title="Pardon Our Interruption explained"),
    "an explainer quoting Imperva wording")
neg("dev", "docs_403_access_denied", 200, {"server": "nginx", **HTML}, chrome(
    '<h1>Troubleshooting "403 Access Denied"</h1><p>An HTTP 403 response means the server understood your request but refuses to authorise it. '
    'The page often reads <strong>Access Denied</strong> or <strong>Forbidden</strong>.</p>' + paragraphs(6200, 0) +
    '<h2>Common causes</h2><ul><li>Missing or wrong credentials</li><li>File permissions on the server</li><li>An IP allow-list</li><li>A web application firewall rule</li></ul>' + paragraphs(5200, 3),
    name="Open Handbook", title="Troubleshooting 403 Access Denied"), "long documentation about 403 / Access Denied")
neg("dev", "normal_page_cloudflare_headers", 200, {"server": "cloudflare", "cf-ray": CF_RAY, "cf-cache-status": "DYNAMIC", "alt-svc": 'h3=":443"; ma=86400', **HTML}, chrome(
    '<h1>Trail shoes</h1>' + "".join(f'<div class="product"><h2><a href="/p/{i}">Ridge Runner {i}</a></h2><p>Lightweight shoe for wet ground.</p><span>&pound;{60 + i}</span></div>' for i in range(8))
    + paragraphs(900, 7), title="Trail shoes"), "ordinary page behind Cloudflare")
neg("dev", "normal_page_akamai_headers", 200, {"server": "AkamaiGHost", "x-akamai-transformed": "9 12345 0 pmb=mRUM,1", "x-cache": "TCP_HIT from a23-45-67-89.deploy.akamaitechnologies.com", **HTML}, chrome(
    '<h1>Spring sale</h1>' + paragraphs(1800, 2) + '<p>Delivered fast by our partners.</p>', title="Spring sale"), "ordinary page with Akamai headers and an akamai host in a header")
neg("dev", "normal_page_imperva_headers", 200, {"x-iinfo": "4-9921033-9921041 NNNN CT(0 0 0) RT(1735690000 1) q(0 0 0 0) r(1 1) U6", "x-cdn": "Imperva", "set-cookie": INCAP_COOKIES, **HTML}, chrome(
    '<h1>Insurance quotes</h1>' + paragraphs(1600, 1), title="Insurance quotes"), "Imperva sets these headers and cookies on every response")
neg("dev", "normal_page_datadome_tag", 200, {"set-cookie": DD_COOKIE, "server": "nginx", **HTML}, chrome(
    '<h1>Concert tickets</h1>' + paragraphs(1400, 4) +
    '<script>window.ddjskey="5B8F1D2E3C4A5B6C7D8E9F0A1B2C3D";window.ddoptions={"endpoint":"https://dd.shop.example/js/","ajaxListenerPath":true};</script>'
    '<script src="https://js.datadome.co/tags.js" async></script>', title="Concert tickets"), "the vendor's tag on a normal page")
neg("dev", "normal_page_px_tag", 200, HTML, chrome(
    '<h1>Flight deals</h1>' + paragraphs(1400, 6) +
    '<script type="text/javascript">(function(){window._pxAppId="PXk3a9sLq2";var p=document.getElementsByTagName("script")[0],s=document.createElement("script");'
    's.async=1;s.src="//client.perimeterx.net/PXk3a9sLq2/main.min.js";p.parentNode.insertBefore(s,p);}());</script>', title="Flight deals"), "the vendor's tag on a normal page")
neg("dev", "maintenance_503", 503, {"retry-after": "3600", "server": "nginx", **HTML}, doc(
    "Down for maintenance",
    '<h1>We\'ll be back soon</h1><p>Our website is undergoing scheduled maintenance and will return at 06:00 UTC. Thank you for your patience.</p><p>Follow @northfield for updates.</p>'),
    "a genuine 503: not a bot block")
neg("dev", "not_found_404", 404, CF, chrome(
    '<h1>Page not found</h1><p>We could not find the page you asked for. It may have moved or been removed.</p><p><a href="/">Go to the home page</a></p>', title="404"), "a 404 behind Cloudflare")
neg("dev", "api_202_json_cf", 202, {"server": "cloudflare", "cf-ray": CF_RAY, "content-type": "application/json"},
    '{"status":"accepted","job_id":"b1a2c3d4","poll":"/jobs/b1a2c3d4"}', "a normal 202 API response behind Cloudflare")
neg("dev", "api_202_html_cf", 202, CF, doc("Request accepted", "<h1>Request accepted</h1><p>Your export is being prepared. We will email you when it is ready.</p>"),
    "a normal 202 HTML response behind Cloudflare")
neg("dev", "tiny_ok_200", 200, HTML, doc("OK", "<p>ok</p>"), "a tiny page that is simply ok")
neg("dev", "aws_waf_captcha_on_signup", 200, {"x-amzn-requestid": "e3a1c9", **HTML}, chrome(
    '<h1>Open an account</h1>' + paragraphs(1500, 5) +
    '<form id="signup" method="post"><input name="email"><input type="password" name="pw"><div id="captcha-container"></div><button>Continue</button></form>'
    '<script src="https://3f9a1c.edge.sdk.awswaf.com/3f9a1c/2e7b6d/jsapi.js"></script>', title="Open an account"),
    "a form that integrates the WAF CAPTCHA API on a normal page")
neg("dev", "docs_aws_waf", 200, HTML, chrome(
    '<h1>Using the AWS WAF challenge action</h1><p>When a rule uses the Challenge action, the client receives a small page with a <code>challenge.js</code> script and the header '
    '<code>x-amzn-waf-action: challenge</code>.</p>' + paragraphs(3600, 2), name="Cloud Notes", title="AWS WAF challenge action"), "documentation quoting the header")
neg("dev", "ratelimit_429_plain", 429, {"retry-after": "60", **HTML}, doc(
    "429 Too Many Requests",
    "<h1>Too Many Requests</h1><p>You have sent too many requests in a short time. Slow down and try again in a minute.</p>"),
    "rate limit from the origin, not an anti-bot block")

# genuine error pages that happen to sit behind a CDN
neg("dev", "maintenance_503_cf", 503, {**CF, "retry-after": "1800"}, chrome(
    '<h1>Scheduled maintenance</h1><p>The shop is closed while we update our stock system. We expect to be back by 08:00 on Sunday. Thank you for your patience.</p>',
    title="Back soon"), "a maintenance 503 served through Cloudflare, in the site's own template")
neg("dev", "api_401_json_cf", 401, {**CF, "content-type": "application/json", "www-authenticate": 'Bearer realm="api"'}, '{"error":"unauthorized"}',
    "an API asking for credentials, behind Cloudflare")
neg("dev", "members_only_403", 403, {"server": "nginx", **HTML}, chrome(
    '<h1>Access denied</h1><p>This area is for members. Sign in to continue, or <a href="/join">join the club</a>.</p><p><a href="/login">Sign in</a></p>',
    name="Hillside Rowing Club", title="Access denied"), "a members-only page: a login prompt, not a block")

# vendor tags and injected scripts on pages that are not blocks
PX_TAG = ('<script type="text/javascript">(function(){window._pxAppId="PXk3a9sLq2";var p=document.getElementsByTagName("script")[0],s=document.createElement("script");'
          's.async=1;s.src="//client.perimeterx.net/PXk3a9sLq2/main.min.js";p.parentNode.insertBefore(s,p);}());</script>')
INCAP_SCRIPT = '<script type="text/javascript" src="/_Incapsula_Resource?SWJIYLWA=719d34d31c8e3a6e6fffd425f7e032f3&ns=1&cb=1735690200"></script>'
INCAP_HDR = {"x-iinfo": "4-9921033-9921041 NNNN CT(0 0 0) RT(1735690000 1) q(0 0 0 0) r(1 1) U6", "x-cdn": "Imperva"}
neg("dev", "spa_shell_px_tag", 200, HTML, doc("Flight Deals", '<div id="root"></div>' + PX_TAG + '<script src="/static/app.4f2a1c.js" defer></script>'),
    "an empty single-page-app shell that also carries the HUMAN tag")
neg("dev", "short_page_px_tag", 200, HTML, doc("Opening times", '<main><h1>Opening times</h1>' + paragraphs(900, 6) + '</main>' + PX_TAG),
    "about 900 visible characters and the HUMAN tag")
neg("dev", "spa_shell_datadome_tag", 200, {"set-cookie": DD_COOKIE, **HTML}, doc(
    "Concert Tickets", '<div id="root"></div><script>window.ddjskey="5B8F1D2E3C4A5B6C7D8E9F0A1B2C3D";window.ddoptions={"endpoint":"https://dd.shop.example/js/"};</script>'
    '<script src="https://js.datadome.co/tags.js" async></script><script src="/static/app.9c1d.js" defer></script>'), "an app shell that carries the DataDome tag")
neg("dev", "normal_page_incapsula_inject", 200, {**INCAP_HDR, **HTML}, chrome(
    '<h1>Insurance quotes</h1>' + paragraphs(2400, 3) + INCAP_SCRIPT, title="Insurance quotes"), "a long page with the Imperva script injected into every response")
neg("dev", "normal_short_page_incapsula_inject", 200, {**INCAP_HDR, **HTML}, doc(
    "Contact", '<main><h1>Contact</h1>' + paragraphs(450, 1) + '</main>' + INCAP_SCRIPT), "a short (about 500 characters) page with the injected Imperva script")
neg("dev", "spa_tooltips_js", 200, HTML, doc(
    "Dashboard", '<div id="root"></div><script src="/static/vendor.js"></script><script src="/static/tooltips.js"></script><script src="/static/main.js"></script>'),
    "an app shell loading tooltips.js (ends in 'ips.js' but is not Kasada)")
neg("dev", "short_signin_awswaf_jsapi", 200, HTML, doc(
    "Reset access", '<section class="reset"><h2>Forgot your password?</h2><p>Type your email address and we will send a reset link.</p><form method="post" action="/reset">'
    '<input type="email" name="email"><div id="human-check"></div><button>Email me</button></form></section>'
    '<script src="https://7d2e9f.edge.sdk.awswaf.com/7d2e9f/4c1b3a/jsapi.js"></script>'), "a short reset card that loads the WAF CAPTCHA API; no x-amzn-waf-action header")

# ====================================================================================================== holdout: positives
H_CF = {"server": "cloudflare", "cf-ray": "9b1e0a7c2d3f4a55-AMS", "content-type": "text/html; charset=UTF-8"}
pos("holdout", "cf_verify_security_403", 403, {**H_CF, "cf-mitigated": "challenge", "critical-ch": "Sec-CH-UA-Bitness"}, doc(
    "Just a moment...",
    '<div class="core-msg spacer" id="challenge-body-text"><h1 class="zone-name-title h1">tickets.example.net</h1>'
    '<p id="NpTvr6" class="h2 spacer-bottom">Performing security verification</p>'
    '<p id="nLgjD2" class="core-msg spacer spacer-top">This website uses a security service to protect against malicious bots. This page is displayed while the website verifies you are not a bot.</p></div>'
    '<script>(function(){window._cf_chl_opt={cFPWv:"b",cH:"Wm4nQ",cITimeS:"1735689600",cRay:"9b1e0a7c2d3f4a55",cTplC:0,cTplV:5,cType:"managed",cUPMDTk:"/?__cf_chl_tk=Tz2k",cvId:"3",cZone:"tickets.example.net"};'
    'var d=document.createElement("script");d.nonce="";d.innerHTML="window.__CF$cv$params={r:\'9b1e0a7c2d3f4a55\'};var a=document.createElement(\'script\');a.nonce=\'\';'
    'a.src=\'/cdn-cgi/challenge-platform/scripts/jsd/main.js\';document.getElementsByTagName(\'head\')[0].appendChild(a);";document.getElementsByTagName("head")[0].appendChild(d);})();</script>'),
    "cloudflare", "challenge", "2025-style 'Performing security verification' page")
pos("holdout", "cf_verifying_200", 200, {"content-type": "text/html; charset=UTF-8", "cache-control": "private, max-age=0, no-store"}, doc(
    "Just a moment...",
    '<main><h1>docs.example.dev</h1><h2>Verifying you are human. This may take a few seconds.</h2><p>docs.example.dev needs to review the security of your connection before proceeding.</p></main>'
    '<script>window._cf_chl_opt={cvId:"3",cZone:"docs.example.dev",cType:"managed",cRay:"9b1e0a7c2d3f4a56"}</script><script src="/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1?ray=9b1e0a7c2d3f4a56"></script>'),
    "cloudflare", "challenge", "no Cloudflare headers survived the proxy; body only")
pos("holdout", "cf_api_header_only_403", 403, {**H_CF, "content-type": "application/json", "cf-mitigated": "challenge"}, '{"error":"forbidden"}',
    "cloudflare", "challenge", "an API call answered with a challenge: JSON body, cf-mitigated header")
pos("holdout", "cf_one_more_step_403", 403, H_CF, doc(
    "Attention Required! | Cloudflare",
    '<div class="cf-browser-verification"><h2>One more step</h2><p>Please complete the security check to access forum.example.org</p>'
    '<form id="challenge-form" action="/cdn-cgi/l/chk_captcha" method="get"><div class="h-captcha" data-sitekey="33f96e6a-38cd-421b-bb68-7806e1764460"></div></form>'
    '<p>Why do I have to complete a CAPTCHA?</p><p>Cloudflare Ray ID: 9b1e0a7c2d3f4a57 &bull; Your IP: 198.51.100.4</p></div>',
    head='<link rel="stylesheet" href="/cdn-cgi/styles/cf.errors.css">'),
    "cloudflare", "captcha", "legacy hCaptcha 'One more step' page")
pos("holdout", "cf_under_attack_503", 503, {**H_CF, "cache-control": "max-age=15"}, doc(
    "Just a moment...",
    '<table width="100%" height="100%"><tr><td><h1>Checking if the site connection is secure</h1><p>blog.example.com needs to review the security of your connection before proceeding.</p>'
    '<noscript>Please turn JavaScript on and reload the page.</noscript></td></tr></table>'
    '<script>window._cf_chl_opt={cType:"non-interactive",cRay:"9b1e0a7c2d3f4a58",cZone:"blog.example.com"};</script>'),
    "cloudflare", "challenge", "503 'Under Attack' mode")
pos("holdout", "cf_ratelimited_429", 429, {**H_CF, "retry-after": "20"}, doc(
    "Error 1015 | Access denied",
    '<div id="cf-wrapper"><div id="cf-error-details"><h1><span class="cf-error-type" data-translate="error">Error</span> <span class="cf-error-code">1015</span></h1>'
    '<h2 class="cf-subheadline" data-translate="error_desc">You are being rate limited</h2>'
    '<p>The owner of this website (shop.example.net) has banned you temporarily from accessing this website.</p>'
    '<div class="cf-error-footer"><p>Cloudflare Ray ID: <strong>9b1e0a7c2d3f4a59</strong></p></div></div></div>'),
    "cloudflare", "rate_limit", "error 1015 page in another layout; headers already say Cloudflare")

pos("holdout", "cf_1020_no_headers_403", 403, {"content-type": "text/html; charset=UTF-8"}, doc(
    "Access denied | portal.example.com used Cloudflare to restrict access",
    '<div id="cf-wrapper"><div id="cf-error-details"><header><h1><span class="cf-error-type">Error</span> <span class="cf-error-code">1020</span></h1>'
    '<h2 class="cf-subheadline">Access denied</h2></header><section><p>What happened?</p><p>This website is using a security service to protect itself from online attacks.</p></section>'
    '<div class="cf-error-footer"><p>Cloudflare Ray ID: 9b1e0a7c2d3f4a5a &bull; Your IP: 198.51.100.4</p></div></div></div>',
    head='<link rel="stylesheet" href="/cdn-cgi/styles/cf.errors.css">'),
    "cloudflare", "block", "error 1020 with no Cloudflare headers, only the content-type survived")
pos("holdout", "cf_einen_moment_403", 403, {**H_CF, "cf-mitigated": "challenge"}, doc(
    "Einen Moment bitte...",
    '<div class="main-wrapper"><h1>forum.example.de</h1><h2>Überprüfung, ob die Verbindung sicher ist</h2><p>forum.example.de muss die Sicherheit Ihrer Verbindung überprüfen, bevor Sie fortfahren können.</p></div>'
    '<script>window._cf_chl_opt={cvId:"3",cZone:"forum.example.de",cType:"managed",cRay:"9b1e0a7c2d3f4a5b"};</script>', lang="de"),
    "cloudflare", "challenge", "German interstitial with cf-mitigated")
pos("holdout", "acces_refuse_403", 403, {"server": "nginx", "content-type": "text/html; charset=utf-8"}, doc(
    "Accès refusé",
    '<h1>Accès refusé</h1><p>Votre adresse IP a été bloquée suite à une activité suspecte. Contactez le support en indiquant l\'heure de votre visite.</p>', lang="fr"),
    "unknown", "block", "French 'Access denied' page")
pos("holdout", "recaptcha_net_iframe_200", 200, {"content-type": "text/html"}, (
    '<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8"></head><body><iframe src="https://www.recaptcha.net/recaptcha/api2/bframe?hl=fr&v=xyz&k=6LdBkq8UAAAAAPq3Yw0n1Lz9vA2t5Rj7sKcE4mHf" '
    'width="400" height="580"></iframe><button>Continuer</button></body></html>'),
    "unknown", "captcha", "only a recaptcha.net iframe and a button")

pos("holdout", "dd_json_403", 403, {"content-type": "application/json", "x-datadome": "protected", "set-cookie": DD_COOKIE},
    '{"url":"https://geo.captcha-delivery.com/captcha/?initialCid=AHrlqAAAAAMA7q1fU9ZkS4kA1c8hHg&hash=7B8D9B1A5E6C&cid=Zq1&t=fe&referer=https%3A%2F%2Fapi.shop.example%2Fv2%2Fproducts&s=41275&e=a1b2c3"}',
    "datadome", "captcha", "DataDome's answer to an API call")
pos("holdout", "dd_new_style_403", 403, {"content-type": "text/html; charset=utf-8", "set-cookie": DD_COOKIE}, (
    "<html lang=\"en\"><head><title>shop.example</title><style>#cmsg{animation: A 1.5s;}@keyframes A{0%{opacity:0;}99%{opacity:0;}100%{opacity:1;}}</style></head>"
    "<body style=\"margin:0\"><p id=\"cmsg\">Please enable JS and disable any ad blocker</p><script data-cfasync=\"false\">var dd={'rt':'c','cid':'AHrlqAAAAAMAsxm','hsh':'A55FBF4311ED6F1BF9911EB71931D5','b':2013141,'s':22437,'e':'cf30','qp':'','host':'geo.captcha-delivery.com','cookie':'7Jt2o9'}</script>"
    "<script data-cfasync=\"false\" src=\"https://ct.captcha-delivery.com/c.js\"></script></body></html>"),
    "datadome", "captcha", "minified DataDome block page")
pos("holdout", "dd_interstitial_iframe_200", 200, {"content-type": "text/html"}, doc(
    "", '<div style="display:flex;height:100vh"><iframe title="DataDome" src="https://geo.captcha-delivery.com/interstitial/?initialCid=AHrlqAAAAAMA&hash=7B8D&cid=Zq1&t=it&s=41275" '
        'style="width:100%;border:0" allow="accelerometer"></iframe></div>'),
    "datadome", "challenge", "interstitial iframe on 200")

pos("holdout", "px_denied_automation_403", 403, HTML, doc(
    "Access to this page has been denied.",
    '<section><div class="block"><h1>Access to this page has been denied</h1><p>Access to this page has been denied because we believe you are using automation tools to browse the website.</p>'
    '<p>This may happen as a result of the following:</p><ul><li>JavaScript is disabled or blocked by an extension (ad blockers for example)</li>'
    '<li>Your browser does not support cookies</li></ul><p>Reference ID: #a0b1c2d3-4e5f-11ef-9a8b-7c6d5e4f3a2b</p></div></section>'
    '<script>window._pxAppId="PXr7Tq91Zx";window._pxJsClientSrc="/r7Tq91Zx/init.js";window._pxHostUrl="/r7Tq91Zx/xhr";window._pxUuid="a0b1c2d3";window._pxVid="";window._pxCaptcha=true;</script>'
    '<script src="https://captcha.px-cdn.net/PXr7Tq91Zx/captcha.js?a=c&m=0"></script>'),
    "perimeterx", "block", "'automation tools' denial; no px-captcha element, only _pxAppId and px-cdn.net")
pos("holdout", "px_loader_200", 200, HTML, (
    '<!doctype html><html><head><meta charset="utf-8"><title>Just a second</title></head><body><p style="font:16px sans-serif">Checking your browser, one moment.</p>'
    '<script>window._pxAppId="PXr7Tq91Zx";window._pxHostUrl="/r7Tq91Zx/xhr";</script><script src="//client.px-cloud.net/PXr7Tq91Zx/main.min.js" async></script></body></html>'),
    "perimeterx", "challenge", "tiny loader page that only carries the HUMAN sensor")

pos("holdout", "kasada_pjs_429", 429, {"content-type": "text/html", "x-kpsdk-ct": "0F7bnQ2"}, (
    '<!DOCTYPE html><html><head><meta charset="utf-8"></head><body><script>window.KPSDK={};KPSDK.now=typeof performance!=="undefined"&&performance.now?performance.now.bind(performance):Date.now.bind(Date);KPSDK.start=KPSDK.now();</script>'
    '<script src="/149e9513-01fa-4fb0-aad4-566afd725d1b/2d206a39-8ed7-437e-a3be-862e0f06eea3/p.js" async></script></body></html>'),
    "kasada", "challenge", "newer p.js bootstrap (no ips.js)")
neg("holdout", "kasada_pjs_200", 200, {"content-type": "text/html", "x-kpsdk-ct": "0F7bnQ2", "x-kpsdk-cr": "true"}, (
    '<!DOCTYPE html><html><head></head><body><script>window.KPSDK={};</script>'
    '<script src="/149e9513-01fa-4fb0-aad4-566afd725d1b/2d206a39-8ed7-437e-a3be-862e0f06eea3/p.js" async></script></body></html>'),
    "the Kasada SDK (p.js + KPSDK) on a 200 is a normal protected page; relabelled from a positive after Review B (the challenge is "
    "ips.js, or the same bootstrap on a 403 / 429)")

pos("holdout", "awswaf_edge_405", 405, {"content-type": "text/html; charset=UTF-8", "x-amzn-waf-action": "challenge"}, (
    '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Verifying</title></head><body><div id="challenge-container"></div>'
    '<script type="text/javascript">window.awsWafCookieDomainList=[];window.gokuProps={"key":"AQIDAHjc","iv":"A6weLQCa","context":"ab12cd34"};</script>'
    '<script src="https://a1b2c3d4e5f6.9fe0ab12.us-east-1.token.awswaf.com/a1b2c3d4e5f6/challenge.js"></script>'
    '<noscript><h1>JavaScript is disabled</h1>In order to continue, we need to verify that you\'re not a robot. This requires JavaScript. Enable JavaScript and then reload the page.</noscript></body></html>'),
    "aws_waf", "challenge", "token.awswaf.com challenge with noscript text")
pos("holdout", "awswaf_202_empty_header", 202, {"X-Amzn-Waf-Action": "challenge", "Content-Type": "text/html"},
    "<html><head></head><body><p>Please wait.</p></body></html>",
    "aws_waf", "challenge", "generic body, only the Title-Case X-Amzn-Waf-Action header says challenge")
pos("holdout", "awswaf_captcha_403", 403, {"content-type": "text/html", "x-amzn-waf-action": "captcha"}, doc(
    "Verification required",
    '<div class="wrap"><p>Please complete this quick check to continue.</p><div id="captcha-box"></div></div>'
    '<script src="https://a1b2c3d4e5f6.edge.sdk.awswaf.com/a1b2c3d4e5f6/jsapi.js"></script><script>AwsWafCaptcha.renderCaptcha(document.getElementById("captcha-box"),{apiKey:"abc"});</script>'),
    "aws_waf", "captcha", "WAF CAPTCHA widget on a 403")

pos("holdout", "akamai_entity_ref_403", 403, {"content-type": "text/html", "cache-control": "max-age=10"}, (
    "<HTML><HEAD>\n<TITLE>Access Denied</TITLE>\n</HEAD><BODY>\n<H1>Access Denied</H1>\n \nYou don't have permission to access \"http&#58;&#47;&#47;www&#46;store&#46;example&#47;search&#63;q&#61;lamps\" on this server.<P>\n"
    "Reference&#32;&#35;18&#46;7a2b1c02&#46;1735689600&#46;3c4d5e6f\n<P>https&#58;&#47;&#47;errors&#46;edgesuite&#46;net&#47;18&#46;7a2b1c02&#46;1735689600&#46;3c4d5e6f</P>\n</BODY>\n</HTML>\n"),
    "akamai", "block", "entity-encoded 'Reference #', no Akamai server header")
pos("holdout", "akamai_sec_cpt_200", 200, {"content-type": "text/html;charset=utf-8", "server": "AkamaiGHost"}, (
    '<html><head><title>Challenge Validation</title></head><body><div id="sec-if-cpt-container" style="display:none"><div class="sec-cpt-if"><p>Checking your browser...</p></div></div>'
    '<script>var sec_cpt={"provider":"crypto","token":"AAQAAAAJ","timeout":5000};</script><script src="/_sec/cp_challenge/ak-challenge-4-3.js"></script></body></html>'),
    "akamai", "challenge", "Akamai sec-cpt crypto challenge")

pos("holdout", "imperva_incident_text_403", 403, {"x-cdn": "Imperva", "content-type": "text/html"}, doc(
    "Request blocked",
    '<div id="wrap"><div class="logo"></div><div class="msg"><h2>Request unsuccessful.</h2><p>Incapsula incident ID: 1034000710020391274-318002933002017413</p>'
    '<p>Your request was blocked by the security rules of this website. If you believe this is an error, contact the site administrator and include the incident ID above.</p></div></div>'),
    "imperva", "block", "Incapsula incident ID in plain text, x-cdn: Imperva")
pos("holdout", "imperva_extra_check_200", 200, {"content-type": "text/html"}, (
    '<!DOCTYPE html><html><head><title>Additional security check is required</title></head><body><div id="root"><h2>Additional security check is required</h2>'
    '<p>Your browser needs to complete a short check. Please wait while we verify your request.</p></div>'
    '<script src="/_Incapsula_Resource?SWJIYLWA=2977d8d74f63d7f8fedd011d0d52a1b8&ns=2&cb=1735689900"></script></body></html>'),
    "imperva", "challenge", "extra security check, no 'Pardon Our Interruption' wording")
pos("holdout", "imperva_cookie_header_403", 403, {"set-cookie": "incap_ses_988_1887452=Lz0bY5wuT0u3rX6gH1m3DbR5A2cAAAAAXq7t1xk2OpV8a7mQ==; path=/; Domain=.portal.example", "content-type": "text/html"},
    doc("Forbidden", "<h1>Forbidden</h1><p>You do not have permission to view this page.</p>"),
    "imperva", "block", "403 whose only vendor signal is an incap_ses_ cookie")

pos("holdout", "sucuri_firewall_403", 403, {"x-sucuri-id": "15016", "server": "Sucuri/Cloudproxy", "content-type": "text/html"}, doc(
    "Sucuri WebSite Firewall - Access Denied",
    '<div class="wrapper"><h1>Access Denied - Sucuri Website Firewall</h1><p>If you are the site owner (or you manage this site), please whitelist your IP or if you think this block is an error please open a support ticket '
    'and make sure to include the block details (displayed in the box below), so we can assist you in troubleshooting the issue.</p><table><tr><td>Your IP:</td><td>198.51.100.4</td></tr>'
    '<tr><td>Block ID:</td><td>BNP-ACL-URL</td></tr><tr><td>Block reason:</td><td>Access to this resource is blocked by the site owner.</td></tr></table></div>'),
    "unknown", "block", "a firewall vendor the detector has no name for")
pos("holdout", "wordfence_503", 503, {"content-type": "text/html"}, doc(
    "Your access to this site has been limited",
    '<div id="container"><h1>Your access to this site has been limited by the site owner</h1><p>Your access to this service has been limited. (HTTP response code 503)</p>'
    '<p>If you think you have been blocked in error, contact the owner of this site for assistance.</p><p>Block reason: Too many page not found errors</p><p>Generated by Wordfence at Sun, 12 Jan 2026 10:15:00 GMT.</p></div>'),
    "unknown", "block", "plugin firewall on a 503")
pos("holdout", "vercel_checkpoint_429", 429, {"x-vercel-mitigated": "challenge", "x-vercel-challenge-token": "2.1735689600.60.NzA", "content-type": "text/html; charset=utf-8"}, doc(
    "Vercel Security Checkpoint",
    '<div style="text-align:center;margin-top:20vh"><h1>We\'re verifying your browser</h1><p>Website owner? <a href="https://vercel.link/security-checkpoint">Click here to fix</a></p>'
    '<small>Vercel Security Checkpoint &middot; iad1::abcde-1735689600-1a2b3c4d</small></div><script>window.__vc_challenge=true;</script>'),
    "unknown", "challenge", "a hosting platform's checkpoint with its own header")
pos("holdout", "friendly_captcha_gate_403", 403, {"content-type": "text/html"}, chrome(
    '<h2>Security check</h2><p>Before we can show you this page, we have to be sure a person is visiting. Complete the check below.</p>'
    '<div class="frc-captcha" data-sitekey="FCMS1A2B3C4D5E6F"></div><script src="https://cdn.jsdelivr.net/npm/friendly-challenge@0.9.14/widget.min.js" async></script>', title="Security check"),
    "unknown", "captcha", "a CAPTCHA widget the detector has no name for, inside a site template")
pos("holdout", "blocked_div_200", 200, {"content-type": "text/html"}, doc(
    "Notice",
    '<div class="notice"><div class="big">403</div><div class="small">Request blocked</div><p>We are unable to complete your request. Automated access to this site is not permitted. '
    'Reference: 7C1F-02AA-91D3</p></div>'),
    "unknown", "block", "a block notice with no headings, served with 200")

# ==================================================================================================== holdout: hard negatives
neg("holdout", "login_hcaptcha", 200, {"content-type": "text/html; charset=utf-8", "server": "gunicorn"}, doc(
    "Log in &middot; Parish Notices",
    '<div class="page"><header><b>Parish Notices</b></header><section><h2>Log in</h2><form method="post"><p><label for="u">Username</label><input id="u" name="u"></p>'
    '<p><label for="p">Password</label><input id="p" type="password" name="p"></p><div class="h-captcha" data-sitekey="10000000-ffff-ffff-ffff-000000000001"></div><p><button>Log in</button></p></form>'
    '<p>New here? <a href="/register">Register</a> &middot; <a href="/help">Help</a></p></section><aside><h3>Latest notices</h3><ul><li>Bell ringing practice moved to Thursday</li><li>Harvest supper tickets on sale</li>'
    '<li>Churchyard working party, Saturday 9am</li></ul></aside><footer>Parish Notices &middot; run by volunteers &middot; <a href="/privacy">Privacy</a></footer></div>'
    '<script src="https://js.hcaptcha.com/1/api.js" async defer></script>'), "login form with an hCaptcha, wording unlike the dev pages")
neg("holdout", "checkout_invisible_recaptcha", 200, HTML, doc(
    "Checkout",
    '<div id="app"><h1>Checkout</h1><ol><li>Basket (3 items)</li><li><strong>Delivery</strong></li><li>Payment</li></ol>' + paragraphs(1500, 8) +
    '<button class="g-recaptcha" data-sitekey="6LcXqzMUAAAAAJb7Z0mG8v1gJ2kq0pXw9Hc4s1nD" data-callback="onSubmit" data-action="submit">Place order</button></div>'
    '<script src="https://www.google.com/recaptcha/api.js"></script><div class="grecaptcha-badge"></div>'), "invisible reCAPTCHA button on a checkout page")
neg("holdout", "essay_bot_management", 200, {"server": "cloudflare", "cf-ray": "9b1e0a7c2d3f4a60-AMS", **HTML}, doc(
    "Notes on bot management",
    '<div class="post"><h1>Notes on bot management: Cloudflare, Akamai, DataDome and the rest</h1><p class="meta">posted by Dev &middot; tagged security</p>' + paragraphs(3400, 3) +
    '<p>When a request is challenged you will typically see HTTP 403 and a title of "Just a moment..." or "Access Denied". The cf-mitigated header marks a challenge. '
    'AWS WAF answers with x-amzn-waf-action. Neither means that the site is down.</p>' + paragraphs(2600, 9) + '</div>'), "an essay that mentions the same words, headers included in the prose")
neg("holdout", "help_why_captcha", 200, HTML, chrome(
    '<h1>Why am I asked to verify I am human?</h1><p>Sometimes we show a short check before a page. It helps us keep out automated programs.</p>' + paragraphs(2800, 2) +
    '<h2>Still stuck?</h2><p>Write to us and include the time and your IP address.</p>', name="Northfield Help Centre", title="Why am I asked to verify"), "help article about verification")
neg("holdout", "docs_rate_limit_explainer", 200, HTML, chrome(
    '<h1>Handling "429 Too Many Requests" in your client</h1><p>A 429 status means you have exceeded a rate limit. Look for the <code>Retry-After</code> header.</p>' + paragraphs(5600, 1) +
    '<pre><code>HTTP/1.1 429 Too Many Requests\nRetry-After: 30</code></pre>', name="API Docs", title="Handling 429"), "documentation about 429")
neg("holdout", "normal_cf_cache_200", 200, {"server": "cloudflare", "cf-ray": "9b1e0a7c2d3f4a61-AMS", "cf-cache-status": "HIT", "age": "812", **HTML}, doc(
    "Local weather", '<main><h1>Weather for Leeds</h1><p>Light rain this afternoon, clearing by evening. High 11, low 4. Wind westerly 15 mph.</p></main>'), "tiny normal page, Cloudflare headers")
neg("holdout", "normal_akamai_edge_200", 200, {"server": "AkamaiGHost", "x-akamai-request-id": "1a2b3c4d", "edge-control": "max-age=60", **HTML}, doc(
    "Today's headlines", '<main><h1>Today\'s headlines</h1><ul><li>Council approves park plan</li><li>Rail strike called off</li><li>Library to open on Sundays</li></ul>' + paragraphs(1000, 4) + '</main>'),
    "short news page from an Akamai edge")
neg("holdout", "normal_incap_cookie_200", 200, {"set-cookie": "visid_incap_55=AbCd1; path=/, incap_ses_12_55=XyZ2; path=/", "x-cdn": "Imperva", **HTML}, doc(
    "Account overview", '<main><h1>Account overview</h1><p>Your balance is up to date. No payments are due this month.</p>' + paragraphs(900, 6) + '</main>'),
    "short logged-in page with Imperva cookies")
neg("holdout", "normal_px_cloud_tag_200", 200, HTML, doc(
    "Press releases", '<main><h1>Press releases</h1>' + paragraphs(1100, 2) + '</main>'
    '<script>window._pxAppId="PXr7Tq91Zx";</script><script src="//client.px-cloud.net/PXr7Tq91Zx/main.min.js" async></script>'),
    "the HUMAN sensor on a normal short page")
neg("holdout", "normal_datadome_tag_200", 200, HTML, doc(
    "Garden calendar", '<main><h1>Garden calendar</h1>' + paragraphs(1300, 7) + '</main>'
    '<script>window.ddjskey="1A2B3C4D5E6F";window.ddoptions={endpoint:"https://api-js.datadome.co/js/"};</script><script src="https://js.datadome.co/tags.js" async></script>'),
    "the DataDome tag on a normal short page")
neg("holdout", "status_503_planned", 503, {"retry-after": "7200", "content-type": "text/html"}, doc(
    "Service unavailable", '<h1>503 Service Unavailable</h1><p>The service is temporarily unavailable because of planned work. Please try again after 14:00.</p>'), "a plain 503 for planned work")
neg("holdout", "not_found_404_cf", 404, {"server": "cloudflare", "cf-ray": "9b1e0a7c2d3f4a62-AMS", **HTML}, doc(
    "404 - Not found", '<div class="err"><h1>404</h1><p>That page does not exist.</p><a href="/">Back to start</a></div>'), "404 with Cloudflare headers")
neg("holdout", "api_202_accepted", 202, {"server": "cloudflare", "cf-ray": "9b1e0a7c2d3f4a63-AMS", "content-type": "application/json"},
    '{"accepted":true,"queue_position":3}', "a normal 202 from an API")
neg("holdout", "short_login_awswaf_script", 200, HTML, doc(
    "Sign in", '<div class="card"><h1>Sign in</h1><form method="post"><input name="email"><input type="password" name="pw"><div id="waf-captcha"></div><button>Go</button></form></div>'
    '<script src="https://a1b2c3d4e5f6.edge.sdk.awswaf.com/a1b2c3d4e5f6/jsapi.js"></script>'), "short sign-in form that loads the AWS WAF CAPTCHA API script")
neg("holdout", "redirect_302_cf", 302, {"server": "cloudflare", "cf-ray": "9b1e0a7c2d3f4a64-AMS", "location": "https://www.example.com/en/", "content-type": "text/html"},
    '<html><head><title>302 Found</title></head><body><a href="https://www.example.com/en/">Found</a></body></html>', "a redirect behind Cloudflare")


neg("holdout", "rate_limit_429_html", 429, {"retry-after": "300", "content-type": "text/html"}, doc(
    "Slow down", '<h1>You are making requests too quickly</h1><p>Rate limit exceeded. Please wait five minutes and try again.</p>'),
    "rate limit from the origin, not an anti-bot block")
neg("holdout", "maintenance_503_akamai", 503, {"server": "AkamaiGHost", "retry-after": "2700", "content-type": "text/html; charset=utf-8"}, chrome(
    '<h1>We are updating the site</h1><p>Online services are paused for an upgrade and will be back this evening. Our shops stay open as usual.</p>',
    name="Marlow &amp; Finch", title="Site update"), "a maintenance page in the site's template, served by an Akamai edge")
neg("holdout", "members_401_imperva", 401, {"x-cdn": "Imperva", "x-iinfo": "10-5512345-0 0NNN RT(1735690300 2) q(0 -1 -1 -1) r(0 -1)", "content-type": "text/html"}, doc(
    "Policy documents",
    '<div class="portal"><h2>Policy documents</h2><p>Access denied. Sign in to view your policy documents.</p><form method="post" action="/signin"><label>Policy number <input name="policy"></label>'
    '<label>Password <input type="password" name="pw"></label><button>Sign in</button></form></div>'),
    "a login wall behind Imperva (401): asks for credentials, is not a block")
neg("holdout", "spa_incapsula_inject", 200, {**INCAP_HDR, "set-cookie": INCAP_COOKIES, "content-type": "text/html"}, (
    '<!DOCTYPE html><html><head><meta charset="utf-8"><title>Portal</title></head><body><div id="app"></div><script src="/js/chunk-vendors.7a1b.js"></script><script src="/js/app.3c9d.js"></script>'
    '<script type="text/javascript" src="/_Incapsula_Resource?SWJIYLWA=2977d8d74f63d7f8fedd011d0d52a1b8&ns=1&cb=1735690400"></script></body></html>'),
    "an app shell on an Imperva site: injected script, x-iinfo header and incap cookies, status 200")
neg("holdout", "spa_px_sensor_shell", 200, {"content-type": "text/html"}, (
    '<!DOCTYPE html><html><head><meta charset="utf-8"><title>Dashboard</title></head><body><div id="app"></div><script>window._pxAppId="PXr7Tq91Zx";</script>'
    '<script src="//client.px-cloud.net/PXr7Tq91Zx/main.min.js" async></script><script src="/dist/bundle.min.js"></script></body></html>'),
    "a Vue shell carrying the HUMAN sensor")
neg("holdout", "app_relationships_js", 200, {"content-type": "text/html"}, (
    '<!DOCTYPE html><html><head><meta charset="utf-8"><title>Contacts</title></head><body><div id="root"></div><script src="/assets/relationships.js"></script></body></html>'),
    "a short shell whose script name ends in 'ips.js'")


# ============================================================================================================ output helpers
def _truth(c: dict[str, Any], doc_id: str) -> dict[str, Any]:
    return {"type": "defense", "id": doc_id, "split": c["split"], "group": c["group"], "vendor": c["vendor"], "status": c["status"],
            "headers": c["headers"], "blocked": c["blocked"], "system": c["system"], "kind": c["kind"],
            "url": f"https://{c['name'].replace('_', '-')}.bench.local/", "note": c["note"]}


def generate(seed: int = 1337) -> dict[str, int]:
    """Write every case; ``seed`` is accepted for symmetry with the other generators (there is nothing random here)."""
    names = [(c["split"], c["name"]) for c in CASES]
    assert len(names) == len(set(names)), "duplicate case names"
    counts: dict[str, int] = {}
    for split in ("dev", "holdout"):
        out = DEFENSE_DIR / split
        out.mkdir(parents=True, exist_ok=True)
        for old in out.glob(f"{PREFIX}*"):
            old.unlink()
        for c in CASES:
            if c["split"] != split:
                continue
            doc_id = f"{PREFIX}{c['name']}"
            (out / f"{doc_id}.html").write_text(c["html"], encoding="utf-8", newline="\n")
            (out / f"{doc_id}.json").write_text(json.dumps(_truth(c, doc_id), indent=1), encoding="utf-8", newline="\n")
            counts[split] = counts.get(split, 0) + 1
        if split == "dev":
            counts[split] += _generate_realish(out)
    return counts


def _generate_realish(out: Any) -> int:
    """The independent reviewers' pages: ``defense_realish.py`` (``"source": "realish"``) and ``defense_realish2.py``
    (``"source": "realish2"``). Dev data both."""
    from benchmarks.corpus import defense_realish, defense_realish2

    return _write_independent(out, defense_realish.scored_cases(), "realish") + _write_independent(out, defense_realish2.scored_cases(), "realish2")


def _write_independent(out: Any, cases: list[dict[str, Any]], source: str) -> int:
    for c in cases:
        doc_id = f"{PREFIX}{source}_{c['name']}"
        truth = {"type": "defense", "id": doc_id, "split": "dev", "group": "positive" if c["block"] else "hard_negative",
                 "vendor": c["system"], "status": c["status"], "headers": c["headers"], "blocked": bool(c["block"]),
                 "system": c["system"], "kind": c["kind"], "url": f"https://{c['name'].replace('_', '-')}.bench.local/",
                 "note": c["note"], "source": source}
        (out / f"{doc_id}.html").write_text(c["body"], encoding="utf-8", newline="\n")
        (out / f"{doc_id}.json").write_text(json.dumps(truth, indent=1), encoding="utf-8", newline="\n")
    return len(cases)


def load_defense(split: str | None = None) -> list[dict[str, Any]]:
    docs = []
    for sp in ([split] if split else ["dev", "holdout"]):
        folder = DEFENSE_DIR / sp
        if not folder.exists():
            continue
        for truth_path in sorted(folder.glob("*.json")):
            docs.append({"id": truth_path.stem, "split": sp, "html_path": str(truth_path.with_suffix(".html")),
                         "truth": json.loads(truth_path.read_text(encoding="utf-8"))})
    return docs


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--seed", type=int, default=1337)
    args = ap.parse_args()
    print("generated:", generate(args.seed))


if __name__ == "__main__":
    main()
