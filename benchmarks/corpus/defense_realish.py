"""Block-detection pages written like real vendor and site output, by an independent reviewer rather than by the detector's
author (Review B): Cloudflare error and challenge pages, DataDome, PerimeterX, Kasada, AWS WAF / CloudFront, Akamai, Imperva /
Distil, Sucuri, Wordfence, F5, Azure Front Door, Google's /sorry page, Reddit's network block, DDoS-Guard, Alibaba Cloud WAF,
German and Spanish custom gates, a Turnstile-only gate, and the look-alikes that must NOT be flagged (vendor SDKs on normal
pages, age gates, help articles, quoted markers, a plain API 429 behind Cloudflare, 404 / 410 / 451 / 500, a maintenance 503,
a login with a CAPTCHA, a status page, a legal 451).

Each ``case(name, status, headers, body, block, accepted, note)`` is the reviewer's original: ``block`` is True / False, or
``None`` for a page that is genuinely ambiguous (a default nginx or Apache 403, ModSecurity's deny, a Fastly "Guru Meditation"
page, an S3 ``AccessDenied`` XML behind Cloudflare). **The ambiguous pages are not written to the corpus** (nothing is scored on
them); every other page is committed to ``corpus/data/defense/dev/`` as ``gen_realish_<name>`` with the label in ``SYSTEM`` /
``KIND`` below. ``accepted`` is the set of systems the reviewer thought defensible; the committed label is one of them.

They tuned the Phase B detector, so they live in the ``dev`` split (truth field ``"source": "realish"``, reported by the suite
as the separate group ``realish``); the ``holdout`` split still needs pages written by someone else.
"""

from typing import Any

CHROME_HEAD = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/assets/app.3f9a1c.css"><script src="/assets/vendor.81bd2e.js" defer></script>"""
NAV = """<header class="site-header"><a class="logo" href="/">Northwind Outfitters</a><nav><ul><li><a href="/men">Men</a></li><li><a href="/women">Women</a></li>
<li><a href="/kids">Kids</a></li><li><a href="/sale">Sale</a></li><li><a href="/stores">Stores</a></li></ul></nav>
<form action="/search"><input type="search" name="q" placeholder="Search products"></form><a href="/account/login">Sign in</a> <a href="/cart">Cart (0)</a></header>"""
FOOTER = """<footer><div class="cols"><div><h4>Help</h4><ul><li><a href="/help/shipping">Shipping</a></li><li><a href="/help/returns">Returns</a></li>
<li><a href="/help/contact">Contact us</a></li></ul></div><div><h4>Company</h4><ul><li><a href="/about">About</a></li><li><a href="/careers">Careers</a></li>
<li><a href="/press">Press</a></li></ul></div></div><p>&copy; 2026 Northwind Outfitters Ltd. All rights reserved. <a href="/privacy">Privacy</a> · <a href="/terms">Terms</a></p></footer>"""

CF_H = {"server": "cloudflare", "cf-ray": "8f3c2a1b9d4e7f60-FRA", "content-type": "text/html; charset=UTF-8"}

CASES: list[dict[str, Any]] = []


def case(name, status, headers, body, block, accepted=None, note=""):
    CASES.append(dict(name=name, status=status, headers=headers, body=body, block=block, accepted=accepted, note=note))


# =====================================================================================  POSITIVES
case("cf_1015_rate_limited_429", 429, {**CF_H, "retry-after": "60"}, """<!DOCTYPE html>
<!--[if lt IE 7]> <html class="no-js ie6 oldie" lang="en-US"> <![endif]-->
<!--[if gt IE 8]><!--> <html class="no-js" lang="en-US"> <!--<![endif]-->
<head><title>Access denied | shop.example.org used Cloudflare to restrict access</title>
<meta charset="UTF-8" /><meta http-equiv="Content-Type" content="text/html; charset=UTF-8" /><meta name="robots" content="noindex, nofollow" />
<link rel="stylesheet" id="cf_styles-css" href="/cdn-cgi/styles/main.css" /></head>
<body><div id="cf-wrapper"><div id="cf-error-details" class="p-0">
<header class="mx-auto pt-10 lg:pt-6 lg:px-8 w-240 lg:w-full mb-8">
<h1 class="inline-block sm:block sm:mb-2 font-light text-60 lg:text-4xl text-black-dark leading-tight mr-2"><span class="inline-block">Error</span><span class="code-label">1015</span></h1>
<span class="inline-block sm:block font-mono text-15 lg:text-sm lg:leading-relaxed">Ray ID: 8f3c2a1b9d4e7f60 &bull;</span>
<h2 class="text-gray-600 leading-1.3 text-3xl font-light">You are being rate limited</h2></header>
<section class="w-240 lg:w-full mx-auto mb-8 lg:px-8"><div id="what-happened-section" class="w-1/2 md:w-full">
<h2 class="text-3xl leading-tight font-normal mb-4 text-black-dark antialiased">What happened?</h2>
<p>The owner of this website (shop.example.org) has banned you temporarily from accessing this website.</p></div></section>
<div class="cf-error-footer cf-wrapper w-240 lg:w-full py-10 sm:py-4 sm:px-8 mx-auto text-center sm:text-left border-solid border-0 border-t border-gray-300">
<p class="text-13"><span class="cf-footer-item sm:block sm:mb-1">Cloudflare Ray ID: <strong class="font-semibold">8f3c2a1b9d4e7f60</strong></span>
<span class="cf-footer-separator sm:hidden">&bull;</span><span id="cf-footer-item-ip" class="cf-footer-item hidden sm:block sm:mb-1">Your IP: <button type="button" id="cf-footer-ip-reveal" class="cf-footer-ip-reveal-btn">Click to reveal</button></span>
<span class="cf-footer-item sm:block sm:mb-1"><span>Performance &amp; security by</span> <a rel="noopener noreferrer" href="https://www.cloudflare.com/5xx-error-landing" target="_blank">Cloudflare</a></span></p></div></div></div></body></html>""",
     True, "cloudflare", "real 1015 layout")

case("cf_1006_banned_ip_403", 403, {"server": "cloudflare", "content-type": "text/html; charset=UTF-8"}, """<!DOCTYPE html>
<html class="no-js" lang="en-US"><head><title>Access denied | forum.example.net used Cloudflare to restrict access</title>
<meta charset="UTF-8" /><meta name="robots" content="noindex, nofollow" /><link rel="stylesheet" id="cf_styles-css" href="/cdn-cgi/styles/main.css" /></head>
<body><div id="cf-wrapper"><div id="cf-error-details" class="p-0"><header class="mx-auto pt-10">
<h1 class="inline-block"><span class="inline-block">Error</span><span class="code-label">1006</span></h1>
<span class="inline-block">Ray ID: 8f3c2a1b9d4e7f61 &bull; 2026-12-21 10:02:11 UTC</span>
<h2 class="text-gray-600">Access denied</h2></header>
<section><h2>What happened?</h2><p>The owner of this website (forum.example.net) has banned your IP address (203.0.113.7).</p></section>
<div class="cf-error-footer"><p>Cloudflare Ray ID: <strong>8f3c2a1b9d4e7f61</strong> &bull; Performance &amp; security by <a href="https://www.cloudflare.com/5xx-error-landing">Cloudflare</a></p></div></div></div></body></html>""",
     True, "cloudflare")

case("cf_1010_browser_signature_403_noheaders", 403, {"content-type": "text/html"}, """<!DOCTYPE html><html lang="en-US"><head>
<title>Access denied | api.example.io used Cloudflare to restrict access</title><meta name="robots" content="noindex, nofollow" /></head>
<body><div id="cf-wrapper"><div id="cf-error-details"><h1><span>Error</span> <span class="code-label">1010</span></h1>
<h2>Access denied</h2><p>The owner of this website (api.example.io) has banned your access based on your browser's signature (8f3c2a1b9d4e7f62-ams).</p>
<p>Cloudflare Ray ID: <strong>8f3c2a1b9d4e7f62</strong></p></div></div></body></html>""",
     True, "cloudflare", "headers stripped by a proxy in front of the scraper")

case("cf_managed_challenge_ja_403", 403, {"content-type": "text/html; charset=UTF-8", "server": "cloudflare", "cf-ray": "8f3c2a1b9d4e7f63-NRT",
                                           "cross-origin-embedder-policy": "require-corp"}, """<!DOCTYPE html><html lang="ja-JP"><head><title>しばらくお待ちください…</title>
<meta http-equiv="Content-Type" content="text/html; charset=UTF-8"><meta http-equiv="X-UA-Compatible" content="IE=Edge"><meta name="robots" content="noindex,nofollow">
<meta name="viewport" content="width=device-width,initial-scale=1"><style>*{box-sizing:border-box;margin:0;padding:0}html{line-height:1.15}</style>
<meta http-equiv="refresh" content="390"></head><body class="no-js"><div class="main-wrapper" role="main"><div class="main-content">
<noscript><div class="h2"><span id="challenge-error-text">続行するには JavaScript と Cookie を有効にしてください</span></div></noscript></div></div>
<script>(function(){window._cf_chl_opt={cvId: '3',cZone: "www.example.jp",cType: 'managed',cRay: '8f3c2a1b9d4e7f63',cH: 'Xx9...',cUPMDTk: "/?__cf_chl_tk=abc",cFPWv: 'b',cITimeS: '1734775331'};
var cpo = document.createElement('script');cpo.src = '/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1?ray=8f3c2a1b9d4e7f63';window._cf_chl_opt.cOgUHash = location.hash;
var a = document.getElementsByTagName('head')[0];a.appendChild(cpo);}());</script></body></html>""",
     True, "cloudflare", "localised title; cf-mitigated header absent (older edge)")

case("turnstile_only_gate_200", 200, {"content-type": "text/html; charset=utf-8", "server": "nginx"}, """<!doctype html><html><head><meta charset="utf-8">
<title>Acme Tickets</title><script src="https://challenges.cloudflare.com/turnstile/v0/api.js" async defer></script>
<style>body{font-family:system-ui;display:grid;place-items:center;height:100vh}</style></head><body>
<main><h1>Please complete the security check to continue</h1>
<form method="POST" action="/__gate/verify"><input type="hidden" name="next" value="/events/412">
<div class="cf-turnstile" data-sitekey="0x4AAAAAAAB1cdEfGhIjKl" data-callback="onPass"></div></form>
<p class="small">Ref 7f1e-22c9</p></main><script>function onPass(){document.forms[0].submit()}</script></body></html>""",
     True, {"unknown", "cloudflare"}, "site-own gate built on Turnstile, served 200")

case("datadome_captcha_403_v2", 403, {"content-type": "text/html;charset=utf-8", "x-datadome": "protected", "x-dd-b": "1",
                                       "set-cookie": "datadome=4Fq~abc; Max-Age=31536000; Domain=.example.fr; Path=/; Secure; SameSite=Lax",
                                       "server": "nginx"}, """<html lang="en"><head><title>example.fr</title><style>#cmsg{animation: A 1.5s;}@keyframes A{0%{opacity:0;}99%{opacity:0;}100%{opacity:1;}}</style></head>
<body style="margin:0"><p id="cmsg">Please enable JS and disable any ad blocker</p>
<script data-cfasync="false">var dd={'rt':'c','cid':'AHrlqAAAAAMAk9mFq1lKxoQAI3Yk1g==','hsh':'2211F522B61E269B869FA6EAFFB5E1','t':'fe','qp':'','s':47891,'e':'a1b2c3','host':'geo.captcha-delivery.com','cookie':'4Fq~abc'}</script>
<script data-cfasync="false" src="https://ct.captcha-delivery.com/c.js"></script></body></html>""",
     True, "datadome")

case("datadome_json_403_api", 403, {"content-type": "application/json; charset=utf-8", "x-datadome": "protected", "x-dd-type": "captcha"},
     """{"url":"https://geo.captcha-delivery.com/captcha/?initialCid=AHrlqAAAAAMAk9mFq1lKxoQAI3Yk1g%3D%3D&hash=2211F522B61E269B869FA6EAFFB5E1&cid=4Fq~abc&t=fe&referer=https%3A%2F%2Fapi.example.fr%2Fv2%2Fsearch&s=47891&e=a1b2c3"}""",
     True, "datadome")

case("px_press_hold_403_firstparty", 403, {"content-type": "text/html", "server": "nginx"}, """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Access to this page has been denied</title>
<link href="https://fonts.googleapis.com/css?family=Open+Sans:300,400,600,700" rel="stylesheet"><style>html,body{margin:0;padding:0;font-family:'Open Sans',sans-serif;color:#000}
.px-container{align-items:center;display:flex;flex:1;justify-content:space-between;flex-direction:column;height:100%}</style>
<script>window._pxVid = '';window._pxUuid = 'a3d1c5e0-bf11-11ef-9c2d-5b7e0f2a1c44';window._pxAppId = 'PXu6b0qd2S';window._pxHostUrl = '/u6b0qd2S/xhr';
window._pxCustomLogo = null;window._pxJsClientSrc = '/u6b0qd2S/init.js';window._pxMobile = false;window._pxFirstPartyEnabled = true;
var pxCaptchaSrc = '/u6b0qd2S/captcha/captcha.js?a=c&u=a3d1c5e0-bf11-11ef-9c2d-5b7e0f2a1c44&v=&m=0';</script></head>
<body><section class="px-container"><div class="px-inner-container"><div class="page-title-wrapper"><div class="page-title">
<h1>Before we continue...</h1></div></div><div class="content-wrapper"><div class="content"><div id="px-captcha"></div>
<p>Press &amp; Hold to confirm you are<br>a human (and not a bot).</p></div></div>
<div class="page-footer-wrapper"><div class="page-footer"><p>Reference ID a3d1c5e0-bf11-11ef-9c2d-5b7e0f2a1c44</p></div></div></div></section>
<script src="/u6b0qd2S/captcha/captcha.js?a=c&u=a3d1c5e0&v=&m=0"></script></body></html>""",
     True, "perimeterx")

case("akamai_edgesuite_403", 403, {"server": "AkamaiGHost", "mime-version": "1.0", "content-type": "text/html", "expires": "Sat, 21 Dec 2026 10:00:00 GMT"},
     """<HTML><HEAD>
<TITLE>Access Denied</TITLE>
</HEAD><BODY>
<H1>Access Denied</H1>

You don't have permission to access "http&#58;&#47;&#47;www&#46;example&#46;com&#47;product&#47;12345" on this server.<P>
Reference&#32;&#35;18&#46;6f2c3e17&#46;1734775331&#46;2a4b5c6d
<P>https&#58;&#47;&#47;errors&#46;edgesuite&#46;net&#47;18&#46;6f2c3e17&#46;1734775331&#46;2a4b5c6d</P>
</BODY>
</HTML>""", True, "akamai")

case("imperva_incident_iframe_200", 200, {"content-type": "text/html", "x-iinfo": "8-12345678-0 0NNN RT(1734775331678 12) q(0 -1 -1 -1) r(0 -1) B12(4,315,0) U18",
                                           "x-cdn": "Imperva", "set-cookie": "visid_incap_2245=abc; expires=Sat, 20 Dec 2027; HttpOnly; path=/; Domain=.example.com"},
     """<html style="height:100%"><head><META NAME="ROBOTS" CONTENT="NOINDEX, NOFOLLOW"><meta name="format-detection" content="telephone=no"><meta name="viewport" content="initial-scale=1.0"><meta http-equiv="X-UA-Compatible" content="IE=edge,chrome=1"></head><body style="margin:0px;height:100%"><iframe id="main-iframe" src="/_Incapsula_Resource?CWUDNSAI=24&xinfo=8-12345678-0%200NNN%20RT%281734775331678%2012%29%20q%280%20-1%20-1%20-1%29&incident_id=1234000560012345678-123456789012345678&edet=12&cinfo=04000000&rpinfo=0&mth=GET" frameborder=0 width="100%" height="100%" marginheight="0px" marginwidth="0px">Request unsuccessful. Incapsula incident ID: 1234000560012345678-123456789012345678</iframe></body></html>""",
     True, "imperva")

case("distil_pardon_200", 200, {"content-type": "text/html"}, """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<title>Pardon Our Interruption</title><meta name="viewport" content="width=device-width"><link rel="stylesheet" href="/distil_r_captcha.css"></head>
<body><div class="container"><h1>Pardon Our Interruption...</h1>
<p>As you were browsing <strong>www.example.com</strong> something about your browser made us think you were a bot. There are a few reasons this might happen:</p>
<ul><li>You're a power user moving through this website with super-human speed.</li><li>You've disabled JavaScript and/or cookies in your web browser.</li>
<li>A third-party browser plugin, such as Ghostery or NoScript, is preventing JavaScript from running.</li></ul>
<p>To request an unblock, please fill out the form below and we will review it as soon as possible.</p>
<form method="post" action="/distil_r_captcha_challenge"><div class="g-recaptcha" data-sitekey="6LcXyz"></div><input type="submit" value="Submit"></form></div>
<script src="https://www.google.com/recaptcha/api.js"></script></body></html>""",
     True, {"imperva", "unknown"}, "Distil (now Imperva) page")

case("awswaf_captcha_405_noheader", 405, {"content-type": "text/html; charset=UTF-8", "server": "CloudFront", "x-cache": "Error from cloudfront"},
     """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title></title>
<style>body{font-family:"Arial"}</style><script type="text/javascript">window.awsWafCookieDomainList = [];
window.gokuProps = {"key":"AQIDAHjcYu/GjX+QlghicBgQ/7bFaQZ+m5FKCMDnO+vTbNg96AG","iv":"D549bAEbdQAACg8b","context":"Kp3v...=="};</script>
<script src="https://ab12cd34ef56.edge.captcha-sdk.awswaf.com/ab12cd34ef56/jsapi.js"></script></head>
<body><div id="captcha-container"></div><script type="text/javascript">AwsWafIntegration.saveReferrer();window.addEventListener("load", function() {
const container = document.querySelector("#captcha-container");CaptchaScript.renderCaptcha(container, async (voucher) => {await ChallengeScript.submitCaptcha(voucher);window.location.reload(true);});});</script>
<noscript><h1>JavaScript is disabled</h1>In order to continue, we need to verify that you're not a robot. This requires JavaScript. Enable JavaScript and then reload the page.</noscript></body></html>""",
     True, "aws_waf")

case("awswaf_challenge_202_body_only", 202, {"content-type": "text/html; charset=UTF-8", "server": "CloudFront"},
     """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title></title><script type="text/javascript">window.awsWafCookieDomainList = [];
window.gokuProps = {"key":"AQIDAHjcYu/GjX","iv":"D549bAEb","context":"Zm9v"};</script>
<script src="https://9f8e7d6c5b4a.3a2b1c0d.us-east-1.token.awswaf.com/9f8e7d6c5b4a/3a2b1c0d/1e2f3a4b/challenge.js"></script></head>
<body><div id="challenge-container"></div><script type="text/javascript">AwsWafIntegration.saveReferrer();AwsWafIntegration.checkForceRefresh().then((forceRefresh) => {
if (forceRefresh) {AwsWafIntegration.forceRefreshToken().then(() => {window.location.reload(true);});} else {AwsWafIntegration.getToken().then(() => {window.location.reload(true);});}});</script>
<noscript><h1>JavaScript is disabled</h1>In order to continue, you need to verify that you're not a robot by solving a CAPTCHA puzzle.</noscript></body></html>""",
     True, "aws_waf")

case("kasada_429_ipsjs", 429, {"content-type": "text/html", "cache-control": "no-store"},
     """<!DOCTYPE html><html><head><meta charset="utf-8"></head><body><script>window.KPSDK={};KPSDK.now=typeof performance!=='undefined'&&performance.now?performance.now.bind(performance):Date.now.bind(Date);KPSDK.start=KPSDK.now();</script>
<script src="/7a1b2c3d-4e5f-6071-8293-a4b5c6d7e8f9/0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0/ips.js?tkrm_alpekz_s1.3=0EOFXoNFf" async></script></body></html>""",
     True, "kasada")

case("sucuri_block_403", 403, {"server": "Sucuri/Cloudproxy", "x-sucuri-id": "18015", "x-sucuri-block": "BNP003", "content-type": "text/html"},
     """<!DOCTYPE html><html lang="en"><head><title>Sucuri WebSite Firewall - Access Denied</title><meta name="robots" content="noindex, nofollow">
<link rel="stylesheet" href="https://cdn.sucuri.net/sucuri-firewall-block.css"></head><body><div id="main-container"><header class="app-header clearfix"><div class="wrap">
<a href="https://www.sucuri.net/?utm_source=firewall_block" class="logo"></a><span class="site-link"><a href="https://www.sucuri.net/?utm_source=firewall_block">www.sucuri.net</a></span></div></header>
<section class="app-content access-denied clearfix"><div class="box center width-max-940"><h1 class="brand-font font-size-xtra no-margin"><i class="icon-circle-red"></i>Access Denied - Sucuri Website Firewall</h1>
<p class="medium-text code-snippet">If you are the site owner (or you manage this site), please whitelist your IP or if you think this block is an error please <a href="https://support.sucuri.net/">open a support ticket</a> and make sure to include the block details (displayed in the box below), so we can assist you in troubleshooting the issue.</p>
<h2>Block details:</h2><table class="property-table overflow-break-all line-height-16"><tr><td>Your IP:</td><td><span>203.0.113.7</span></td></tr>
<tr><td>URL:</td><td><span>www.example.org/</span></td></tr><tr><td>Your Browser: </td><td><span>python-requests/2.32</span></td></tr>
<tr><td>Block ID:</td><td><span>BNP003</span></td></tr><tr><td>Block reason:</td><td><span>Bad bot access attempt.</span></td></tr>
<tr><td>Time:</td><td><span>2026-12-21 05:02:11</span></td></tr><tr><td>Server ID:</td><td><span>18015</span></td></tr></table></div></section>
<footer><span>&copy; 2026 Sucuri Inc. All rights reserved.</span><span id="privacy-policy"><a href="https://sucuri.net/privacy-policy">Privacy</a></span></footer></div></body></html>""",
     True, "unknown")

case("wordfence_firewall_403", 403, {"content-type": "text/html; charset=UTF-8", "server": "Apache"}, """<!DOCTYPE html><html><head>
<meta http-equiv="Content-Type" content="text/html; charset=UTF-8"><title>403 Forbidden</title><link rel="stylesheet" href="https://example.blog/wp-content/plugins/wordfence/css/wordfenceBox.1734.css"></head>
<body><div class="container"><h1>A potentially unsafe operation has been detected in your request to this site</h1>
<p>Your access to this service has been limited. (HTTP response code 403)</p>
<p>If you think you have been blocked in error, contact the owner of this site for assistance.</p>
<div class="about"><h2>About Wordfence</h2><p>Wordfence is a security plugin installed on over 4 million WordPress sites. The owner of this site is using Wordfence to manage access to their site.</p>
<p>You can also read the documentation to learn about Wordfence's blocking tools, or visit wordfence.com to learn more about Wordfence.</p></div>
<p class="generated">Generated by Wordfence at Sat, 21 Dec 2026 5:02:11 GMT.<br>Your computer's time: <script>document.write(new Date().toUTCString());</script>.</p></div></body></html>""",
     True, "unknown")

case("wordfence_rate_limit_503", 503, {"content-type": "text/html; charset=UTF-8", "retry-after": "600"}, """<!DOCTYPE html><html><head>
<title>Your access to this site has been limited by the site owner</title></head><body>
<h1>Your access to this site has been limited by the site owner</h1><p>Your access to this service has been limited. (HTTP response code 503)</p>
<p>If you think you have been blocked in error, contact the owner of this site for assistance.</p><p>Block Technical Data</p>
<table><tr><td>Block Reason:</td><td>You have been temporarily blocked because you exceeded the maximum number of page views per minute.</td></tr>
<tr><td>Time:</td><td>Sat, 21 Dec 2026 5:02:11 GMT</td></tr></table>
<p>About Wordfence: Wordfence is a security plugin installed on over 4 million WordPress sites.</p></body></html>""",
     True, "unknown", "close to the known holdout miss; independent wording")

case("f5_asm_rejected_200", 200, {"content-type": "text/html; charset=utf-8", "cache-control": "no-cache", "connection": "close",
                                  "set-cookie": "TS01a2b3c4=01e3f; Path=/"},
     """<html><head><title>Request Rejected</title></head><body>The requested URL was rejected. Please consult with your administrator.<br><br>Your support ID is: 14837562918374652910<br><br><a href='javascript:history.back();'>[Go Back]</a></body></html>""",
     True, "unknown")

case("modsecurity_apache_403", 403, {"content-type": "text/html; charset=iso-8859-1", "server": "Apache/2.4.58 (Ubuntu)"},
     """<!DOCTYPE HTML PUBLIC "-//IETF//DTD HTML 2.0//EN">
<html><head>
<title>403 Forbidden</title>
</head><body>
<h1>Forbidden</h1>
<p>You don't have permission to access this resource.</p>
<hr>
<address>Apache/2.4.58 (Ubuntu) Server at www.example.org Port 443</address>
</body></html>""",
     None, None, "ModSecurity's default deny is indistinguishable from any Apache 403: ambiguous")

case("fastly_guru_meditation_403", 403, {"content-type": "text/html; charset=utf-8", "server": "Varnish", "via": "1.1 varnish",
                                         "x-served-by": "cache-fra-etou8220119-FRA", "x-cache": "MISS"},
     """<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Strict//EN" "http://www.w3.org/TR/xhtml1/DTD/xhtml1-strict.dtd">
<html><head><title>403 Forbidden</title></head><body><h1>Error 403 Forbidden</h1><p>Forbidden</p><h3>Guru Mediation:</h3>
<p>Details: cache-fra-etou8220119-FRA 1734775331 2938475610</p><hr><p>Varnish cache server</p></body></html>""",
     None, None, "edge deny (often a bot rule) but no vendor/bot evidence: ambiguous; is_blocked True by status is right")

case("azure_frontdoor_waf_403", 403, {"content-type": "text/html", "x-azure-ref": "20261221T050211Z-17c8f6b9d7dxhlr8hC1FRA",
                                      "x-cache": "CONFIG_NOCACHE"},
     """<html><head><title>Request Blocked</title></head><body><p>The request is blocked.</p><p>Reference: 20261221T050211Z-17c8f6b9d7dxhlr8hC1FRA</p></body></html>""",
     True, "unknown")

case("cloudfront_waf_block_403", 403, {"content-type": "text/html", "server": "CloudFront", "x-cache": "Error from cloudfront",
                                       "x-amz-cf-id": "Zq9...==", "x-amz-cf-pop": "FRA56-P5"},
     """<!DOCTYPE HTML PUBLIC "-//W3C//DTD HTML 4.01 Transitional//EN" "http://www.w3.org/TR/html4/loose.dtd">
<HTML><HEAD><META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=iso-8859-1">
<TITLE>ERROR: The request could not be satisfied</TITLE>
</HEAD><BODY>
<H1>403 ERROR</H1>
<H2>The request could not be satisfied.</H2>
<HR noshade size="1px">
Request blocked.
We can't connect to the server for this app or website at this time. There might be too much traffic or a configuration error. Try again later, or contact the app or website owner.
<BR clear="all">
If you provide content to customers through CloudFront, you can find steps to troubleshoot and help prevent this error by reviewing the CloudFront documentation.
<BR clear="all">
<HR noshade size="1px">
<PRE>
Generated by cloudfront (CloudFront)
Request ID: Zq9xYz-AbCdEf==
</PRE>
<ADDRESS>
</ADDRESS>
</BODY></HTML>""", True, {"aws_waf", "unknown"}, "AWS WAF block action through CloudFront (also used for geo blocks)")

case("google_sorry_429", 429, {"content-type": "text/html; charset=UTF-8", "server": "HTTP server (unknown)", "x-xss-protection": "0"},
     """<html><head><meta http-equiv="content-type" content="text/html; charset=utf-8"><meta name="viewport" content="initial-scale=1"><title>https://www.google.com/search?q=site%3Aexample.com&amp;hl=en</title></head>
<body style="font-family: arial, sans-serif; background-color: #fff; color: #000; padding:20px; font-size:18px; overscroll-behavior:contain;" onload="e=document.getElementById('captcha');if(e){e.focus();} if(solveSimpleChallenge) {solveSimpleChallenge(,);}">
<div style="max-width:400px;"><hr noshade size="1" style="color:#ccc; background-color:#ccc;"><br>
<form id="captcha-form" action="index" method="post"><noscript><div style="font-size:13px;">In order to continue, please enable javascript on your web browser.</div></noscript>
<script src="https://www.google.com/recaptcha/api.js" async defer></script><script>var submitCallback = function(response) {document.getElementById('captcha-form').submit();};</script>
<div id="recaptcha" class="g-recaptcha" data-sitekey="6LfwuyUTAAAAAOAmoS0fdqijC2PbbdH4kjq62Y1b" data-callback="submitCallback" data-s="abc"></div>
<input type='hidden' name='q' value='EgS...'><input type="hidden" name="continue" value="https://www.google.com/search?q=site%3Aexample.com&amp;hl=en"></form>
<hr noshade size="1" style="color:#ccc; background-color:#ccc;"><div style="font-size:13px;"><b>About this page</b><br><br>
Our systems have detected unusual traffic from your computer network.  This page checks to see if it&#39;s really you sending the requests, and not a robot.  <a href="#" onclick="document.getElementById('infoDiv').style.display='block';">Why did this happen?</a><br><br>
<div id="infoDiv" style="display:none; background-color:#eee; padding:10px; margin:0 0 15px 0; line-height:1.4em;">This page appears when Google automatically detects requests coming from your computer network which appear to be in violation of the <a href="//www.google.com/policies/terms/">Terms of Service</a>. The block will expire shortly after those requests stop.  In the meantime, solving the above CAPTCHA will let you continue to use our services.</div>
IP address: 203.0.113.7<br>Time: 2026-12-21T05:02:11Z<br>URL: https://www.google.com/search?q=site%3Aexample.com&amp;hl=en<br></div></div></body></html>""",
     True, "unknown")

case("reddit_network_security_403", 403, {"content-type": "text/html; charset=utf-8", "server": "snooserv", "x-reddit-loid": ""},
     """<!doctype html><html><head><title>Blocked</title><meta name="viewport" content="width=device-width, initial-scale=1"></head><body>
<h1>whoa there, pardner!</h1>
<p>Your request has been blocked due to a network policy.</p>
<p>Try logging in or creating an account <a href="https://www.reddit.com/login/">here</a> to get back to browsing.</p>
<p>If you're running a script or application, please register or sign in with your developer credentials <a href="https://www.reddit.com/wiki/api/">here</a>. Additionally make sure your User-Agent is not empty and is something unique and descriptive and try again. if you're supplying an alternate User-Agent string, try changing back to default as that can sometimes result in a block.</p>
<p>You can read Reddit's Terms of Service <a href="https://www.reddit.com/wiki/api-terms/">here</a>.</p>
<p>if you think that we've incorrectly blocked you or you would like to discuss easier ways to get the data you want, please file a ticket <a href="https://support.reddithelp.com/hc/en-us/requests/new?ticket_form_id=21879292693140">here</a>.</p>
<p>when contacting us, please include your ip address which is: <strong>203.0.113.7</strong> and reddit account</p></body></html>""",
     True, "unknown", "a sign-in link sits next to the denial")

case("amazon_robot_check_200", 200, {"content-type": "text/html;charset=UTF-8", "server": "Server", "x-amz-rid": "ABCDEFG1234567890"},
     """<!doctype html><html lang="en" class="a-no-js" data-19ax5a9jf="dingo"><head><meta charset="utf-8"><meta http-equiv="x-ua-compatible" content="ie=edge">
<title dir="ltr">Amazon.com</title><meta name="viewport" content="width=device-width"><link rel="stylesheet" href="https://images-na.ssl-images-amazon.com/images/G/01/AUIClients/AmazonUI-3c913031596ca78a3768f4e934b1cc02ce238101.secure.min._V1_.css"></head>
<body><div class="a-container a-padding-double-large" style="min-width:350px;padding:44px 0 !important"><div class="a-row a-spacing-double-large" style="width: 350px; margin: 0 auto">
<div class="a-row a-spacing-medium a-text-center"><i class="a-icon a-logo"></i></div><div class="a-box a-alert a-alert-info a-spacing-base"><div class="a-box-inner"><i class="a-icon a-icon-alert"></i>
<h4>Enter the characters you see below</h4><p class="a-last">Sorry, we just need to make sure you're not a robot. For best results, please make sure your browser is accepting cookies.</p></div></div>
<div class="a-section"><div class="a-box a-color-offset-background"><div class="a-box-inner a-padding-extra-large"><form method="get" action="/errors/validateCaptcha" name="">
<input type=hidden name="amzn" value="abc123=="><input type=hidden name="amzn-r" value="&#047;dp&#047;B0C1234567">
<div class="a-row a-spacing-large"><div class="a-box"><div class="a-box-inner"><h4>Type the characters you see in this image:</h4><div class="a-row a-text-center"><img src="https://images-na.ssl-images-amazon.com/captcha/abcdef/Captcha_xyz.jpg"></div>
<div class="a-row a-spacing-base"><div class="a-row"><div class="a-column a-span6"></div><div class="a-column a-span6 a-span-last a-text-right"><a onclick="window.location.reload()">Try different image</a></div></div>
<input autocomplete="off" spellcheck="false" placeholder="Type characters" id="captchacharacters" name="field-keywords" type="text"></div></div></div></div>
<div class="a-section a-spacing-extra-large"><div class="a-row"><span class="a-button a-button-primary a-span12"><span class="a-button-inner"><button type="submit" class="a-button-text">Continue shopping</button></span></span></div></div></form></div></div></div></div>
<div class="a-divider a-divider-section"><div class="a-divider-inner"></div></div><div class="a-text-center a-spacing-small a-size-mini"><a href="https://www.amazon.com/gp/help/customer/display.html/ref=footer_cou?ie=UTF8&nodeId=508088">Conditions of Use</a><span class="a-letter-space"></span><a href="https://www.amazon.com/gp/help/customer/display.html/ref=footer_privacy?ie=UTF8&nodeId=468496">Privacy Policy</a></div>
<div class="a-text-center a-size-mini a-color-secondary">&copy; 1996-2026, Amazon.com, Inc. or its affiliates</div></div></body></html>""",
     True, {"aws_waf", "unknown"}, "Amazon's own robot check")

case("hcaptcha_verify_human_200", 200, {"content-type": "text/html; charset=utf-8", "server": "openresty"},
     """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Verification required</title><script src="https://js.hcaptcha.com/1/api.js" async defer></script>
<style>body{background:#f4f5f7;font:15px/1.5 sans-serif}.box{max-width:420px;margin:12vh auto;background:#fff;padding:32px;border-radius:8px}</style></head>
<body><div class="box"><h1>Please verify you are a human</h1><p>We've noticed a lot of requests from your network. Complete the check below to continue to the site.</p>
<form action="/.well-known/verify" method="post"><div class="h-captcha" data-sitekey="10000000-ffff-ffff-ffff-000000000001"></div><button type="submit">Continue</button></form></div></body></html>""",
     True, "unknown")

case("ddos_guard_ru_403", 403, {"content-type": "text/html; charset=utf-8", "server": "ddos-guard",
                                "set-cookie": "__ddg1_=AbCdEfG; Domain=.example.ru; HttpOnly; Path=/; Expires=Sun, 21-Dec-2027 05:02:11 GMT"},
     """<!DOCTYPE html><html lang="ru"><head><meta charset="utf-8"><title>DDoS-Guard</title><meta name="viewport" content="width=device-width, initial-scale=1">
<script src="/.well-known/ddos-guard/check?context=free_splash"></script></head><body><div class="ddg-wrapper"><div class="ddg-content">
<h1 class="ddg-title">Проверка браузера перед переходом на сайт example.ru</h1><p class="ddg-text">Это займёт не более пяти секунд. Пожалуйста, подождите…</p>
<p class="ddg-text ddg-small">DDoS-защита сайта от <a href="https://ddos-guard.net/">DDoS-Guard</a></p></div></div></body></html>""",
     True, "unknown", "Russian 'checking your browser' (DDoS-Guard)")

case("aliyun_waf_405_zh", 405, {"content-type": "text/html", "server": "Tengine", "eagleid": "0bc1d2e317347753311234567e"},
     """<!DOCTYPE html><html><head><meta charset="utf-8"><title>405</title><link rel="stylesheet" href="https://errors.aliyun.com/error.css"></head>
<body><div class="wrap"><div class="main"><img src="https://errors.aliyun.com/images/TB1TpamHpXXXXaJXXXXeB7nYVXX-104-162.png" alt="">
<div class="text"><h2>很抱歉，由于您访问的URL有可能对网站造成安全威胁，您的访问被阻断。</h2><p>您的请求ID是：0bc1d2e317347753311234567e</p></div></div></div></body></html>""",
     True, "unknown", "Alibaba Cloud WAF, Chinese 'your access has been blocked'")

case("de_custom_waf_zugriff_403", 403, {"content-type": "text/html; charset=utf-8", "server": "nginx"},
     """<!DOCTYPE html><html lang="de"><head><meta charset="utf-8"><title>Zugriff verweigert</title></head><body><main>
<h1>Zugriff verweigert</h1><p>Ihre Anfrage wurde von unserem Sicherheitssystem als automatisiert eingestuft und blockiert.</p>
<p>Wenn Sie glauben, dass es sich um einen Fehler handelt, kontaktieren Sie uns bitte unter Angabe der Vorfallsnummer <code>7F3A-91C2</code>.</p></main></body></html>""",
     True, "unknown")

case("es_verify_hcaptcha_200", 200, {"content-type": "text/html; charset=utf-8"},
     """<!DOCTYPE html><html lang="es"><head><meta charset="utf-8"><title>Comprobación de seguridad</title><script src="https://js.hcaptcha.com/1/api.js?hl=es" async defer></script></head>
<body><h1>Confirma que eres humano</h1><p>Hemos detectado tráfico inusual desde tu conexión.</p><form method="post" action="/verificar"><div class="h-captcha" data-sitekey="abcd-1234"></div><button>Continuar</button></form></body></html>""",
     True, "unknown", "Spanish CAPTCHA gate on 200")

case("cf_attention_required_403", 403, {"content-type": "text/html; charset=UTF-8"}, """<!DOCTYPE html>
<!--[if lt IE 7]> <html class="no-js ie6 oldie" lang="en-US"> <![endif]--><!--[if gt IE 8]><!--> <html class="no-js" lang="en-US"> <!--<![endif]-->
<head><title>Attention Required! | Cloudflare</title><meta charset="UTF-8" /><meta name="robots" content="noindex, nofollow" />
<link rel="stylesheet" id="cf_styles-css" href="/cdn-cgi/styles/cf.errors.css" /></head><body><div id="cf-wrapper"><div class="cf-alert cf-alert-error cf-cookie-error" id="cookie-alert" data-translate="enable_cookies">Please enable cookies.</div>
<div id="cf-error-details" class="cf-error-details-wrapper"><div class="cf-wrapper cf-header cf-error-overview"><h1 data-translate="block_headline">Sorry, you have been blocked</h1>
<h2 class="cf-subheadline"><span data-translate="unable_to_access">You are unable to access</span> example.com</h2></div>
<div class="cf-section cf-wrapper"><div class="cf-columns two"><div class="cf-column"><h2 data-translate="blocked_why_headline">Why have I been blocked?</h2>
<p data-translate="blocked_why_detail">This website is using a security service to protect itself from online attacks. The action you just performed triggered the security solution. There are several actions that could trigger this block including submitting a certain word or phrase, a SQL command or malformed data.</p></div>
<div class="cf-column"><h2 data-translate="blocked_resolve_headline">What can I do to resolve this?</h2><p data-translate="blocked_resolve_detail">You can email the site owner to let them know you were blocked. Please include what you were doing when this page came up and the Cloudflare Ray ID found at the bottom of this page.</p></div></div></div>
<div class="cf-error-footer cf-wrapper"><p class="text-13"><span class="cf-footer-item">Cloudflare Ray ID: <strong>8f3c2a1b9d4e7f64</strong></span></p></div></div></div></body></html>""",
     True, "cloudflare")

# =====================================================================================  HARD NEGATIVES
case("neg_cf_jsd_spa_shell_200", 200, {**CF_H, "cf-cache-status": "DYNAMIC"}, """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Dashboard · Ledgerly</title>
<meta name="viewport" content="width=device-width,initial-scale=1"><link rel="icon" href="/favicon.ico"><script type="module" crossorigin src="/assets/index-4f8a2c1d.js"></script>
<link rel="stylesheet" href="/assets/index-91ab33e0.css"></head><body><div id="root"></div>
<script>(function(){function c(){var b=a.contentDocument||a.contentWindow.document;if(b){var d=b.createElement('script');d.innerHTML="window.__CF$cv$params={r:'8f3c2a1b9d4e7f65',t:'MTczNDc3NTMzMS4wMDAwMDA='};var a=document.createElement('script');a.nonce='';a.src='/cdn-cgi/challenge-platform/scripts/jsd/main.js';document.getElementsByTagName('head')[0].appendChild(a);";b.getElementsByTagName('head')[0].appendChild(d)}}if(document.body){var a=document.createElement('iframe');a.height=1;a.width=1;a.style.position='absolute';a.style.top=0;a.style.left=0;a.style.border='none';a.style.visibility='hidden';document.body.appendChild(a);if('loading'!==document.readyState)c();else if(window.addEventListener)document.addEventListener('DOMContentLoaded',c);else{var e=document.onreadystatechange||function(){};document.onreadystatechange=function(b){e(b);'loading'!==document.readyState&&(document.onreadystatechange=e,c())}}}})();</script></body></html>""",
     False, None, "Cloudflare Bot Management JS-detections snippet, injected into normal pages")

case("neg_cf_jsd_short_page_200", 200, {**CF_H}, """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Thanks for subscribing</title></head><body>
<main><h1>You're on the list!</h1><p>Thanks for subscribing to the Ledgerly newsletter. Check your inbox for a confirmation email.</p><p><a href="/">Back to home</a></p></main>
<script>(function(){function c(){var b=a.contentDocument||a.contentWindow.document;if(b){var d=b.createElement('script');d.innerHTML="window.__CF$cv$params={r:'8f3c2a1b9d4e7f66',t:'MTczNDc3NTMzMi4wMDAwMDA='};var a=document.createElement('script');a.nonce='';a.src='/cdn-cgi/challenge-platform/scripts/jsd/main.js';document.getElementsByTagName('head')[0].appendChild(a);";b.getElementsByTagName('head')[0].appendChild(d)}}if(document.body){var a=document.createElement('iframe');a.height=1;a.width=1;a.style.visibility='hidden';document.body.appendChild(a);c();}})();</script></body></html>""",
     False, None, "same snippet on a short normal page")

case("neg_kasada_sdk_spa_200", 200, {"content-type": "text/html; charset=utf-8", "server": "envoy"}, """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Book a room | Example Hotels</title>
<script>window.KPSDK={};KPSDK.now=typeof performance!=='undefined'&&performance.now?performance.now.bind(performance):Date.now.bind(Date);KPSDK.start=KPSDK.now();
document.addEventListener('kpsdk-load',function(){window.KPSDK.configure([{protocol:'https:',method:'POST',domain:'www.example-hotels.com',path:'/api/availability'}])});</script>
<script src="/149e9513-01fa-4fb0-aad4-566afd725d1b/2d206a39-8ed7-437e-a3be-862e0f06eea3/p.js" async></script>
<script type="module" src="/static/js/main.8c1d2e3f.js"></script></head><body><noscript>You need to enable JavaScript to run this app.</noscript><div id="app"></div></body></html>""",
     False, None, "Kasada client SDK (p.js + KPSDK.configure) is on every page of a protected site")

case("neg_awswaf_sdk_spa_200", 200, {"content-type": "text/html", "server": "CloudFront", "x-cache": "Hit from cloudfront"}, """<!doctype html><html><head><meta charset="utf-8"><title>Checkout · Example Shop</title>
<script type="text/javascript" src="https://ab12cd34ef56.eu-west-1.sdk.awswaf.com/ab12cd34ef56/9f8e7d6c5b4a/challenge.js" defer></script>
<script type="module" src="/assets/app.71c2.js"></script></head><body><div id="root"></div>
<script>window.addEventListener('load',async()=>{window.api=(u,o)=>AwsWafIntegration.fetch(u,o)});</script></body></html>""",
     False, None, "AWS WAF application-integration SDK on a normal SPA shell")

case("neg_px_spa_humans_txt_200", 200, {"content-type": "text/html; charset=utf-8"}, """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Example Homes</title>
<link rel="author" href="/humans.txt"><script>window._pxAppId='PXa1B2c3D4';</script><script src="//client.px-cloud.net/PXa1B2c3D4/main.min.js" async></script>
<script>window.__CONFIG__={"routes":{"verifyEmail":"/account/verify-email","home":"/"},"apiBase":"/api/v3"};</script>
<script defer src="/static/bundle.5d2a.js"></script></head><body><div id="root"></div></body></html>""",
     False, None, "HUMAN tag + 'human'/'verify' in non-visible markup on a SPA shell")

case("neg_age_gate_200", 200, {"content-type": "text/html; charset=utf-8", **{k: v for k, v in CF_H.items() if k != "content-type"}}, """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Age Verification | Hopworks Brewing</title></head>
<body class="age-gate"><div class="modal"><img src="/logo.svg" alt="Hopworks"><h1>Please verify you are 21 years of age or older to enter this site.</h1>
<form action="/age-gate" method="post"><button name="ok" value="1">Yes, I am 21+</button> <button name="ok" value="0">No</button><label><input type="checkbox" name="remember"> Remember me</label></form>
<p class="legal">Please enjoy responsibly.</p></div></body></html>""",
     False, None, "age gate")

case("neg_help_center_access_denied_200", 200, {"content-type": "text/html; charset=utf-8"}, CHROME_HEAD + """<title>Why do I see "Access denied" when I open my order? – Northwind Help Center</title></head><body>""" + NAV + """
<main><nav class="breadcrumbs"><a href="/help">Help Center</a> › <a href="/help/orders">Orders</a></nav><article><h1>Why do I see "Access denied" when I open my order?</h1>
<p>Orders can only be viewed from the account that placed them. Sign in with the email address on your receipt and try the link again.</p>
<p>Still stuck? <a href="/help/contact">Contact us</a>.</p></article></main>""" + FOOTER + "</body></html>",
     False, None, "help article titled with the phrase, with chrome")

case("neg_help_snippet_verify_human_200", 200, {"content-type": "text/html; charset=utf-8"}, """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Why am I asked to verify that I'm not a robot? · Ledgerly Docs</title></head>
<body><h1>Why am I asked to verify that I'm not a robot?</h1><p>We show a short check when a sign-in comes from a new network. It keeps other people out of your account. The check takes a few seconds and appears at most once a day.</p><p><a href="/docs">All articles</a></p></body></html>""",
     False, None, "short docs page whose title is a challenge phrase")

case("neg_short_article_quotes_cf_chl_200", 200, {"content-type": "text/html; charset=utf-8"}, """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Re: scraper gets "Just a moment..." page - python-list</title></head>
<body><pre>On Sat, 21 Dec 2026, someone wrote:
&gt; My script prints a page with window._cf_chl_opt and a script from
&gt; /cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1 instead of the HTML.

That is Cloudflare's challenge page. The site asked Cloudflare to check visitors;
use the site's API or ask the owner for access.

--
Regards</pre><hr><a href="/archives/python-list">Thread index</a></body></html>""",
     False, None, "mailing-list message quoting challenge markers")

case("neg_login_recaptcha_v2_200", 200, {"content-type": "text/html; charset=utf-8"}, """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Log in · Ledgerly</title><script src="https://www.google.com/recaptcha/api.js" async defer></script></head>
<body><form action="/session" method="post"><h1>Welcome back</h1><label>Email <input type="email" name="email"></label><label>Password <input type="password" name="password"></label>
<div class="g-recaptcha" data-sitekey="6LeIxAcTAAAAAJcZVRqyHh71UMIEGNQ_MXjiZKhI"></div><button type="submit">Log in</button></form><p><a href="/signup">Create an account</a></p></body></html>""",
     False, None)

case("neg_newsletter_turnstile_403_like_200", 200, {"content-type": "text/html", **{k: v for k, v in CF_H.items() if k != "content-type"}}, """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Subscribe</title>
<script src="https://challenges.cloudflare.com/turnstile/v0/api.js" defer></script></head><body><h1>Get the weekly digest</h1>
<form method="post" action="/subscribe"><input type="email" name="email" placeholder="you@example.com"><div class="cf-turnstile" data-sitekey="0x4AAAAAAA"></div><button>Subscribe</button></form></body></html>""",
     False, None, "short Turnstile-protected form")

case("neg_bare_captcha_widget_comment_200", 200, {"content-type": "text/html"}, """<!DOCTYPE html><html><head><title>Leave a comment</title><script src="https://www.google.com/recaptcha/api.js"></script></head>
<body><h2>Comment</h2><form method="post" action="/comments"><textarea name="body"></textarea><div class="g-recaptcha" data-sitekey="6Lc..."></div><button>Post</button></form></body></html>""",
     False, None)

case("neg_404_with_chrome", 404, {"content-type": "text/html; charset=utf-8", **{k: v for k, v in CF_H.items() if k != "content-type"}},
     CHROME_HEAD + "<title>Page not found | Northwind Outfitters</title></head><body>" + NAV + """<main><h1>Sorry, we can't find that page</h1><p>The page may have moved or no longer exists.</p>
<p><a href="/">Go to the homepage</a></p></main>""" + FOOTER + "</body></html>", False, None)

case("neg_410_gone", 410, {"content-type": "text/html"}, """<!DOCTYPE html><html><head><title>410 Gone</title></head><body><h1>This listing has been removed</h1><p>The seller has ended this listing.</p><a href="/search">Search similar items</a></body></html>""", False, None)

case("neg_500_cf", 500, {**CF_H}, """<!DOCTYPE html><html><head><title>Something went wrong</title></head><body><h1>Something went wrong</h1><p>We're looking into it. Please try again in a few minutes.</p></body></html>""", False, None)

case("neg_maintenance_503_cf", 503, {**CF_H, "retry-after": "1800"}, """<!DOCTYPE html><html><head><title>We'll be back soon | Ledgerly</title></head><body><main><h1>We'll be back soon!</h1>
<p>Ledgerly is down for scheduled maintenance. We expect to be back by 06:00 UTC. Follow <a href="https://status.ledgerly.example">our status page</a> for updates.</p></main></body></html>""",
     False, None, "is_blocked True by status is pre-existing; diagnose should be NONE")

case("neg_api_401_json_cf", 401, {**CF_H, "content-type": "application/json", "www-authenticate": 'Bearer realm="api"'},
     """{"error":"unauthorized","message":"Missing or invalid API key"}""", False, None)

case("neg_api_429_json_cf_retry_after", 429, {**CF_H, "content-type": "application/json", "retry-after": "20",
                                              "x-ratelimit-limit-requests": "500", "x-ratelimit-remaining-requests": "0", "x-ratelimit-reset-requests": "20s"},
     """{"error":{"message":"Rate limit reached for requests per minute. Please try again in 20s.","type":"requests","code":"rate_limit_exceeded"}}""",
     False, None, "an API's own rate limit, behind Cloudflare")

case("neg_api_429_plain_retry_after", 429, {"content-type": "application/json", "retry-after": "30", "x-ratelimit-remaining": "0"},
     """{"message":"API rate limit exceeded","documentation_url":"https://docs.example.dev/rate-limits"}""", False, None)

case("neg_api_405_cf", 405, {**CF_H, "content-type": "application/json", "allow": "POST"}, """{"detail":"Method \\"GET\\" not allowed."}""", False, None,
     "HEAD flagged this as Cloudflare; Phase B must not")

case("neg_paywall_200", 200, {"content-type": "text/html"}, CHROME_HEAD + """<title>The quiet economics of rail freight | The Ledger</title></head><body>""" + NAV + """<article><h1>The quiet economics of rail freight</h1><p class="dek">Why shippers are coming back to the railways.</p>
<p>When the first container trains rolled out of the port this spring, few expected the volumes to hold.</p><div class="paywall"><h2>Subscribe to keep reading</h2><p>Get unlimited access for $1 a week.</p><a href="/subscribe">Subscribe</a> <a href="/login">Sign in</a></div></article>""" + FOOTER + "</body></html>",
     False, None)

case("neg_451_legal", 451, {"content-type": "text/html"}, """<!DOCTYPE html><html><head><title>451: Unavailable for legal reasons</title></head><body><h1>451: Unavailable for legal reasons</h1>
<p>We recognize you are attempting to access this website from a country belonging to the European Economic Area (EEA) including the EU which enforces the General Data Protection Regulation (GDPR) and therefore access cannot be granted at this time.</p>
<p>For any issues, contact newsroom@example-gazette.com.</p></body></html>""", False, None, "legal/geo restriction: not an anti-bot block (stealth cannot help)")

case("neg_nginx_403_default", 403, {"content-type": "text/html", "server": "nginx/1.24.0"},
     """<html>\r\n<head><title>403 Forbidden</title></head>\r\n<body>\r\n<center><h1>403 Forbidden</h1></center>\r\n<hr><center>nginx/1.24.0</center>\r\n</body>\r\n</html>\r\n""",
     None, None, "ambiguous: deny rule or directory index; no evidence of a bot system")

case("neg_s3_access_denied_xml_cf_403", 403, {**CF_H, "content-type": "application/xml"},
     """<?xml version="1.0" encoding="UTF-8"?>\n<Error><Code>AccessDenied</Code><Message>Access Denied</Message><RequestId>4J2K9Q8ZP1</RequestId><HostId>abc=</HostId></Error>""",
     None, None, "private object behind Cloudflare: not Cloudflare's block (vendor attribution wrong if 'cloudflare')")

case("neg_cookie_consent_wall_200", 200, {"content-type": "text/html; charset=utf-8"}, """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Before you continue</title></head><body>
<div role="dialog" aria-labelledby="t"><h1 id="t">Before you continue to Example News</h1><p>We use cookies and data to deliver and maintain our services, track outages and protect against spam, fraud and abuse, and measure audience engagement.</p>
<form method="post" action="/consent/save"><button name="set" value="reject">Reject all</button><button name="set" value="accept">Accept all</button></form><a href="/consent/more">More options</a></div></body></html>""",
     False, None)

case("neg_status_page_200", 200, {"content-type": "text/html; charset=utf-8"}, """<!DOCTYPE html><html><head><title>Ledgerly Status</title></head><body><h1>All Systems Operational</h1>
<ul class="components"><li>API <span>Operational</span></li><li>Dashboard <span>Operational</span></li><li>Bot detection &amp; CAPTCHA verification <span>Operational</span></li>
<li>Rate limiting <span>Operational</span></li><li>Webhooks <span>Degraded performance</span></li></ul><h2>Past incidents</h2><p>Dec 20 — Some users were blocked by an over-eager firewall rule. Resolved.</p></body></html>""",
     False, None)

case("neg_oauth_popup_blocked_200", 200, {"content-type": "text/html"}, """<!DOCTYPE html><html><head><title>Popup blocked</title></head><body><p>Please allow pop-ups for this site and try again.</p></body></html>""",
     False, None, "tiny OAuth helper page")

case("neg_imperva_short_product_200", 200, {"content-type": "text/html", "x-iinfo": "9-1234-0 0NNN RT(1 2) q(0 -1 -1 0) r(0 -1)", "x-cdn": "Imperva",
                                            "set-cookie": "incap_ses_1234_5678=abc; path=/; Domain=.example.com"},
     """<!DOCTYPE html><html><head><title>Trail Runner 2 – Example Gear</title></head><body><h1>Trail Runner 2</h1><p class="price">$129.00</p><button>Add to cart</button>
<script type="text/javascript" src="/_Incapsula_Resource?SWJIYLWA=719d34d31c8e3a6e6fffd425f7e032f3&ns=1&cb=1287345"></script></body></html>""", False, None)

case("neg_dd_tag_short_200", 200, {"content-type": "text/html", "x-datadome": "protected", "x-dd-b": "1"},
     """<!DOCTYPE html><html><head><title>Example Tickets</title><script>window.ddjskey='ABC123';window.ddoptions={endpoint:'https://api-js.datadome.co/js/'};</script>
<script src="https://js.datadome.co/tags.js" async></script></head><body><div id="app"></div></body></html>""", False, None,
     "DataDome tag on an allowed 200 (x-datadome header also on allowed responses in some integrations)")

case("neg_dd_503_maintenance", 503, {"content-type": "text/html", "x-datadome": "protected", "retry-after": "600"},
     """<!DOCTYPE html><html><head><title>Maintenance</title></head><body><h1>We're doing some maintenance</h1><p>Back shortly.</p></body></html>""", False, None,
     "maintenance on a DataDome site")


# ============================================================================================ labels (positives only)
# The reviewer's page says what it is; these are the system and kind it should be reported as. Where the reviewer accepted two
# systems, the label is the one that is true of the page itself (Amazon's own robot check is Amazon's, not AWS WAF's, even
# though AWS WAF's CAPTCHA page uses the same words), except CloudFront's "Request blocked" page, which is AWS WAF's block action.
LABELS = {
    "cf_1015_rate_limited_429": ("cloudflare", "rate_limit"),
    "cf_1006_banned_ip_403": ("cloudflare", "block"),
    "cf_1010_browser_signature_403_noheaders": ("cloudflare", "block"),
    "cf_managed_challenge_ja_403": ("cloudflare", "challenge"),
    "turnstile_only_gate_200": ("unknown", "captcha"),
    "datadome_captcha_403_v2": ("datadome", "captcha"),
    "datadome_json_403_api": ("datadome", "captcha"),
    "px_press_hold_403_firstparty": ("perimeterx", "captcha"),
    "akamai_edgesuite_403": ("akamai", "block"),
    "imperva_incident_iframe_200": ("imperva", "block"),
    "distil_pardon_200": ("imperva", "challenge"),
    "awswaf_captcha_405_noheader": ("aws_waf", "captcha"),
    "awswaf_challenge_202_body_only": ("aws_waf", "challenge"),
    "kasada_429_ipsjs": ("kasada", "challenge"),
    "sucuri_block_403": ("unknown", "block"),
    "wordfence_firewall_403": ("unknown", "block"),
    "wordfence_rate_limit_503": ("unknown", "block"),
    "f5_asm_rejected_200": ("unknown", "block"),
    "azure_frontdoor_waf_403": ("unknown", "block"),
    "cloudfront_waf_block_403": ("aws_waf", "block"),
    "google_sorry_429": ("unknown", "captcha"),
    "reddit_network_security_403": ("unknown", "block"),
    "amazon_robot_check_200": ("unknown", "captcha"),
    "hcaptcha_verify_human_200": ("unknown", "captcha"),
    "ddos_guard_ru_403": ("unknown", "challenge"),
    "aliyun_waf_405_zh": ("unknown", "block"),
    "de_custom_waf_zugriff_403": ("unknown", "block"),
    "es_verify_hcaptcha_200": ("unknown", "captcha"),
    "cf_attention_required_403": ("cloudflare", "block"),
}


def scored_cases() -> list[dict[str, Any]]:
    """The pages that are written to the corpus: every case except the ambiguous ones, each with its label."""
    out = []
    for c in CASES:
        if c["block"] is None:
            continue
        if c["block"]:
            system, kind = LABELS[c["name"]]
            accepted = c["accepted"]
            assert accepted is None or system in (accepted if isinstance(accepted, set) else {accepted}), c["name"]
        else:
            system, kind = "none", "none"
        out.append({**c, "system": system, "kind": kind})
    return out
