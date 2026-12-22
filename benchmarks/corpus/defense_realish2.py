"""Block-detection pages written like real vendor and site output, by an independent reviewer rather than by the detector's
author (the final whole-change review, "Review E"): Cloudflare error and managed-challenge pages, Imperva, HUMAN / PerimeterX,
DataDome JSON and 429 pages, Radware, Sucuri, Kasada, GeeTest, Yandex SmartCaptcha, hCaptcha and Arkose gates, Shopify's and
Vercel's checkpoints, Fastly's 406, LinkedIn's 999, bare WAF 403 / 503 pages; and the look-alikes that must NOT be flagged
(a paywall teaser whose headline asks "Are you a robot?", "Access restricted" paywalls, a CAPTCHA settings page, "Security check
passed", age / cookie / ad-block walls, a comment "blocked as spam", a status-page embed, robots.txt and JSON bodies that say
"blocked", vendor SDKs on SPA shells, a tiny SPA shell, 404 / 500 / 401 / 429 errors, a private-repo 403 sign-in page).

Each ``case(name, status, headers, body, block, accepted, note)`` is the reviewer's original: ``block`` is True / False, or
``None`` for a page that is genuinely ambiguous (a Queue-it waiting room, an Akamai edge error page that is usually an origin
failure). **The ambiguous pages are not written to the corpus**; every other page is committed to
``corpus/data/defense/dev/`` as ``gen_realish2_<name>`` with the label in ``LABELS`` below (positives only). ``accepted`` is the
system(s) the reviewer thought defensible (``None``: any, including ``unknown``).

**These are dev data, not a holdout.** The heading rules were tuned on them (five false positives became one; the recall
gains for SmartCaptcha, "не робот", Sucuri's JavaScript challenge, Radware's CAPTCHA page and status 999 were added after
reading them), so they live in the ``dev`` split (truth field ``"source": "realish2"``, reported by the suite as the group
``realish2``). Four positives are status-only pages with no vendor marker (Cloud Armor's and Azure Application Gateway's default
403, Amazon's "dogs" 503, a Vietnamese WAF 403): ``diagnose_block`` does not name them and ``is_blocked`` flags them by their
status alone. They stay in the corpus as known misses. The tiny status-page embed that says "unusual traffic" is a known false
positive of the "tiny page" rule.
"""

from typing import Any

CASES: list[dict[str, Any]] = []


def case(name, status, headers, body, block, vendor=None, note="", isb=None):
    # ``isb`` (the reviewer's expectation for ``is_blocked``) is kept in the note when it differs from ``block``
    if isb is not None and isb != block:
        note = (note + " " if note else "") + f"[is_blocked is {isb} by design: it also flags every 403 / 503]"
    CASES.append(dict(name=name, status=status, headers=headers, body=body, block=block, accepted=vendor, note=note))


HTML = {"content-type": "text/html; charset=utf-8"}
CF = {"server": "cloudflare", "cf-ray": "9a1b2c3d4e5f6071-BOM", "content-type": "text/html; charset=UTF-8"}

SHOP_HEAD = """<!doctype html><html lang="en-GB"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="preconnect" href="https://cdn.lumen-home.co.uk"><link rel="stylesheet" href="https://cdn.lumen-home.co.uk/build/main.71c0e2.css">
<script async src="https://www.googletagmanager.com/gtag/js?id=G-7QX2LMN4PZ"></script>
<script>window.dataLayer=window.dataLayer||[];function gtag(){dataLayer.push(arguments)}gtag('js',new Date());gtag('config','G-7QX2LMN4PZ');</script>"""
SHOP_NAV = """<header class="masthead"><a href="/" class="brand">Lumen Home</a><nav aria-label="Main"><a href="/lighting">Lighting</a> <a href="/furniture">Furniture</a>
<a href="/textiles">Textiles</a> <a href="/outdoor">Outdoor</a> <a href="/offers">Offers</a></nav><form role="search" action="/search"><input name="q" type="search" aria-label="Search">
<button>Search</button></form><a href="/basket" class="basket">Basket</a></header>"""
SHOP_FOOT = """<footer class="site-footer"><section><h3>Customer care</h3><a href="/delivery">Delivery</a> <a href="/returns">Returns</a> <a href="/contact">Contact</a></section>
<section><h3>About us</h3><a href="/story">Our story</a> <a href="/sustainability">Sustainability</a> <a href="/jobs">Jobs</a></section>
<p class="legal">Lumen Home Ltd, registered in England &amp; Wales no. 09876543. &copy; 2026</p></footer>"""

# =========================================================================================== POSITIVES
case("cf_1009_country_banned_403", 403, CF, """<!DOCTYPE html>
<!--[if lt IE 7]> <html class="no-js ie6 oldie" lang="en-US"> <![endif]-->
<!--[if gt IE 8]><!--> <html class="no-js" lang="en-US"> <!--<![endif]-->
<head>
<title>Access denied | www.ridgeline-outdoor.com used Cloudflare to restrict access</title>
<meta charset="UTF-8" />
<meta http-equiv="Content-Type" content="text/html; charset=UTF-8" />
<meta http-equiv="X-UA-Compatible" content="IE=Edge" />
<meta name="robots" content="noindex, nofollow" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<link rel="stylesheet" id="cf_styles-css" href="/cdn-cgi/styles/main.css" />
</head>
<body>
<div id="cf-wrapper">
<div id="cf-error-details" class="p-0">
<header class="mx-auto pt-10 lg:pt-6 lg:px-8 w-240 lg:w-full mb-15 antialiased">
<h1 class="inline-block md:block mr-2 md:mb-2 font-light text-60 md:text-3xl text-black-dark leading-tight">
<span data-translate="error">Error</span>
<span>1009</span>
</h1>
<span class="inline-block md:block heading-ray-id font-mono text-15 lg:text-sm lg:leading-relaxed">Ray ID: 9a1b2c3d4e5f6071 &bull;</span>
<span class="inline-block md:block heading-ray-id font-mono text-15 lg:text-sm lg:leading-relaxed">2026-12-21 09:14:02 UTC</span>
<h2 class="text-gray-600 leading-1.3 text-3xl lg:text-2xl font-light">Access denied</h2>
</header>
<section class="w-240 lg:w-full mx-auto mb-8 lg:px-8">
<div id="what-happened-section" class="w-1/2 md:w-full">
<h2 class="text-3xl leading-tight font-normal mb-4 text-black-dark antialiased" data-translate="what_happened">What happened?</h2>
<p>The owner of this website (www.ridgeline-outdoor.com) has banned the country or region your IP address is in (IN) from accessing this website.</p>
</div>
</section>
<div class="cf-error-footer cf-wrapper w-240 lg:w-full py-10 sm:py-4 sm:px-8 mx-auto text-center sm:text-left border-solid border-0 border-t border-gray-300">
<p class="text-13">
<span class="cf-footer-item sm:block sm:mb-1">Cloudflare Ray ID: <strong class="font-semibold">9a1b2c3d4e5f6071</strong></span>
<span class="cf-footer-separator sm:hidden">&bull;</span>
<span id="cf-footer-item-ip" class="cf-footer-item hidden sm:block sm:mb-1">Your IP: <button type="button" id="cf-footer-ip-reveal" class="cf-footer-ip-reveal-btn">Click to reveal</button>
<span class="hidden" id="cf-footer-ip">203.0.113.77</span></span>
<span class="cf-footer-item sm:block sm:mb-1"><span>Performance &amp; security by</span> <a rel="noopener noreferrer" href="https://www.cloudflare.com/5xx-error-landing" id="brand_link" target="_blank">Cloudflare</a></span>
</p>
</div>
</div>
</div>
</body>
</html>""", True, "cloudflare", "geo ban 1009")

case("cf_1012_no_cdn_headers_403", 403, {"content-type": "text/html", "via": "1.1 corp-proxy"}, """<!DOCTYPE html>
<html lang="en-US"><head><title>Access denied | files.cobaltdocs.io used Cloudflare to restrict access</title>
<meta charset="UTF-8" /><meta name="robots" content="noindex, nofollow" /><meta name="viewport" content="width=device-width,initial-scale=1" />
<link rel="stylesheet" id="cf_styles-css" href="/cdn-cgi/styles/main.css" /></head>
<body><div id="cf-wrapper"><div id="cf-error-details" class="p-0"><header class="mx-auto pt-10"><h1><span data-translate="error">Error</span> <span>1012</span></h1>
<h2 class="text-gray-600">Access denied</h2></header><section class="w-240 mx-auto mb-8"><div id="what-happened-section"><h2>What happened?</h2>
<p>The owner of this website (files.cobaltdocs.io) does not allow access to this page from your current network.</p></div></section>
<div class="cf-error-footer"><p>Cloudflare Ray ID: <strong>9a1b77c1d2e3f405</strong> &bull; Performance &amp; security by <a href="https://www.cloudflare.com/5xx-error-landing">Cloudflare</a></p></div></div></div></body></html>""",
     True, "cloudflare", "1012 behind a corporate proxy that strips server/cf-ray")

case("cf_text_1020_api_403", 403, {"server": "cloudflare", "cf-ray": "9a1b0000aaaa1111-SIN", "content-type": "text/plain; charset=UTF-8"},
     "error code: 1020", True, "cloudflare", "plain-text 1020 to a non-browser client")

case("cf_managed_es_no_mitigated_header_403", 403, {"server": "cloudflare", "content-type": "text/html; charset=UTF-8"}, """<!DOCTYPE html><html lang="es-ES"><head><title>Un momento…</title>
<meta http-equiv="Content-Type" content="text/html; charset=UTF-8"><meta http-equiv="X-UA-Compatible" content="IE=Edge"><meta name="robots" content="noindex,nofollow">
<meta name="viewport" content="width=device-width,initial-scale=1"><style>*{box-sizing:border-box;margin:0;padding:0}html{line-height:1.15;-webkit-text-size-adjust:100%;color:#313131}</style>
<meta http-equiv="refresh" content="390"></head><body class="no-js"><div class="main-wrapper" role="main"><div class="main-content">
<h1 class="zone-name-title h1">www.mercado-sol.es</h1><h2 class="h2" id="challenge-running">Verificando que usted es un ser humano. Esto podría tardar unos segundos.</h2>
<div id="challenge-stage"></div><div id="challenge-body-text" class="core-msg spacer">www.mercado-sol.es necesita revisar la seguridad de su conexión antes de continuar.</div>
<noscript><div id="challenge-error-title"><div class="h2"><span class="icon-wrapper"><div class="heading-icon warning-icon"></div></span>
<span id="challenge-error-text">Habilite JavaScript y las cookies para continuar</span></div></div></noscript></div></div>
<script>(function(){window._cf_chl_opt={cvId: '3',cZone: "www.mercado-sol.es",cType: 'managed',cRay: '9a1b2c3d4e5f6abc',cH: 'Q2x.Zk1o',cUPMDTk: "\\/productos\\/?__cf_chl_tk=abc",cFPWv: 'b',cITimeS: '1766308442',cTTimeMs: '1000',cMTimeMs: '390000',cTplC: 0,cTplV: 5,cTplB: 'cf'};
var cpo=document.createElement('script');cpo.src='/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1?ray=9a1b2c3d4e5f6abc';window._cf_chl_opt.cOgUHash=location.hash===''&&location.href.indexOf('#')!==-1?'#':location.hash;
document.getElementsByTagName('head')[0].appendChild(cpo);}());</script><div class="footer" role="contentinfo"><div class="footer-inner"><div class="clearfix diagnostic-wrapper"><div class="ray-id">Ray ID: <code>9a1b2c3d4e5f6abc</code></div></div>
<div class="text-center" id="footer-text">Rendimiento y seguridad de <a rel="noopener noreferrer" href="https://www.cloudflare.com" target="_blank">Cloudflare</a></div></div></div></body></html>""",
     True, "cloudflare", "localised managed challenge, cf-mitigated stripped")

case("cf_turnstile_interstitial_200", 200, {"content-type": "text/html; charset=UTF-8", "server": "cloudflare"}, """<!DOCTYPE html><html lang="en-US"><head><title>Verifying...</title>
<meta name="robots" content="noindex,nofollow"><meta name="viewport" content="width=device-width,initial-scale=1"></head><body>
<div class="main-wrapper" role="main"><div class="main-content"><h1 class="zone-name-title h1">tickets.harbourarena.com</h1>
<p id="lCxPL6" class="h2 spacer-bottom">Verify you are human by completing the action below.</p>
<div id="iDdh4" style="display: grid;"><div><div></div></div></div>
<p id="hVoyk3" class="core-msg spacer-top">tickets.harbourarena.com needs to review the security of your connection before proceeding.</p></div></div>
<script>(function(){window._cf_chl_opt={cvId:'3',cZone:"tickets.harbourarena.com",cType:'managed',cRay:'9a1b2c3d4e5f6def'};var a=document.createElement('script');a.src='/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1?ray=9a1b2c3d4e5f6def';document.head.appendChild(a);}());</script>
</body></html>""", True, "cloudflare", "managed challenge served with 200 (some origins rewrite status)")

case("imperva_incident_text_200", 200, {"content-type": "text/html", "x-cdn": "Imperva", "x-iinfo": "14-9123456-0 0NNN RT(1766308442123 0) q(0 -1 -1 -1) r(0 -1)"},
     """<html><head><META NAME="robots" CONTENT="noindex,nofollow"><script src="/_Incapsula_Resource?SWJIYLWA=5074a744e2e3d891814e9a2dace20bd4,719d34d31c8e3a6e6fffd425f7e032f3"></script><body>
Request unsuccessful. Incapsula incident ID: 476000250046593061-21786429815672835
</body></html>""", True, "imperva", "classic text-only incident page on a 200")

case("imperva_error15_403", 403, {"content-type": "text/html", "x-cdn": "Imperva", "x-iinfo": "8-7766554-0 0NNN RT(1766308442000 4) q(0 -1 -1 0) r(0 -1)"},
     """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Request Rejected</title><meta name="viewport" content="width=device-width, initial-scale=1">
<style>body{font-family:Arial,sans-serif;background:#f5f5f5}.box{max-width:640px;margin:60px auto;background:#fff;padding:30px;border-top:4px solid #e2001a}</style></head>
<body><div class="box"><h1>Access denied</h1><h2>Error 15</h2><p>This request was blocked by our security service.</p>
<table><tr><td>Your IP:</td><td>198.51.100.23</td></tr><tr><td>Proxy IP:</td><td>45.60.12.7</td></tr><tr><td>Incident ID:</td><td>839000110123456789-4455667788990011</td></tr></table>
<p>If you believe this is an error, contact the site owner and quote the incident ID.</p><p class="pw">Powered by Imperva</p></div></body></html>""",
     True, "imperva", "Imperva Error 15")

case("px_press_hold_200_tag_only", 200, {"content-type": "text/html; charset=utf-8"}, """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>homes.example-realty.com</title>
<script>window._pxAppId='PXk3j2h1g0';window._pxJsClientSrc='/k3j2h1g0/init.js';window._pxFirstPartyEnabled=true;window._pxHostUrl='/k3j2h1g0/xhr';</script>
<script src="https://client.px-cloud.net/PXk3j2h1g0/main.min.js" async></script></head>
<body><main style="text-align:center;padding-top:80px"><p>Press &amp; Hold to confirm you are</p><p>a human (and not a bot).</p><div id="hold-button" role="button" tabindex="0"></div>
<p class="ref">Reference ID 7f3e1c20-df9a-11f0-9e0b-5b6c7d8e9f00</p></main></body></html>""",
     True, "perimeterx", "press-and-hold rendered by the sensor, no px-captcha id")

case("px_json_api_403", 403, {"content-type": "application/json"},
     """{"appId":"PXk3j2h1g0","jsClientSrc":"/k3j2h1g0/init.js","firstPartyEnabled":true,"vid":"","uuid":"7f3e1c20-df9a-11f0-9e0b-5b6c7d8e9f00","hostUrl":"/k3j2h1g0/xhr","blockScript":"/k3j2h1g0/captcha/captcha.js?a=c&u=7f3e1c20-df9a-11f0-9e0b-5b6c7d8e9f00&v=&m=0","altBlockScript":"https://captcha.px-cloud.net/PXk3j2h1g0/captcha.js?a=c&u=7f3e1c20&v=&m=0","customLogo":null}""",
     True, "perimeterx", "PerimeterX advanced blocking response (JSON) to an XHR")

case("datadome_json_xhr_403", 403, {"content-type": "application/json;charset=utf-8", "x-datadome": "protected", "x-dd-b": "1", "set-cookie": "datadome=AbCdEf; Max-Age=31536000; Domain=.shoes.example; Path=/; Secure; SameSite=Lax"},
     """{"url":"https://geo.captcha-delivery.com/captcha/?initialCid=AHrlqAAAAAMA1b2c3d4e5f&cid=AbCdEf&referer=https%3A%2F%2Fshoes.example%2Fapi%2Fstock&hash=ABCDEF0123456789&t=fe&s=12345&e=abc"}""",
     True, "datadome", "DataDome JSON for XHR")

case("datadome_429_rt_c_page", 429, {"content-type": "text/html;charset=utf-8", "x-datadome": "protected", "server": "nginx"},
     """<html lang="en"><head><title>shoes.example</title><style>#cmsg{animation: A 1.5s;}@keyframes A{0%{opacity:0;}99%{opacity:0;}100%{opacity:1;}}</style></head><body style="margin:0"><p id="cmsg">Please enable JS and disable any ad blocker</p>
<script data-cfasync="false">var dd={'rt':'c','cid':'AHrlqAAAAAMA1b2c3d4e5f','hsh':'ABCDEF0123456789','t':'fe','s':12345,'e':'abc','host':'geo.captcha-delivery.com','cookie':'x'}</script>
<script data-cfasync="false" src="https://ct.captcha-delivery.com/c.js"></script></body></html>""",
     True, "datadome", "DataDome captcha page on 429")

case("radware_shieldsquare_captcha_200", 200, HTML, """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Radware Bot Manager Captcha</title>
<meta name="viewport" content="width=device-width, initial-scale=1.0"><link rel="stylesheet" href="https://cdn.perfdrive.com/aperture/captcha/v3/css/style.css">
<script src="https://www.google.com/recaptcha/api.js" async defer></script></head><body><div class="container"><div class="logo"><img src="https://cdn.perfdrive.com/aperture/captcha/images/logo.png" alt=""></div>
<div class="content"><h3>We apologize for the inconvenience...</h3><p>...but your activity and behavior on this site made us think that you are a bot.</p>
<p>Note: A number of things could be going on here.</p><ol><li>If you are attempting to access this site using an anonymous Private/Proxy network, please disable that and try accessing site again.</li>
<li>Due to previously detected malicious behavior which originated from the network you're using, please request unblock to site.</li></ol>
<p>Please solve this CAPTCHA to request unblock to the website</p><form method="post" action="/__ssv/verify"><input type="hidden" name="ssa" value="c0a8f3e2-1b2c-4d5e-8f90-aabbccddeeff">
<div class="g-recaptcha" data-sitekey="6Lc_aCMTAAAAABx7u2W0WPXnVbI_v6ZdbM6rYf16"></div><input type="submit" value="Submit"></form>
<p class="small">You reached this page when trying to access https://www.travelfare.example/flights from 203.0.113.9 on December 21 2026, 09:20:11 UTC</p>
<p class="small">Incident ID: 8f1e2d3c-4b5a-6978-8091-a2b3c4d5e6f7</p></div></div></body></html>""",
     True, "unknown", "Radware/ShieldSquare captcha page")

case("sucuri_js_challenge_200", 200, {"content-type": "text/html; charset=UTF-8", "server": "Sucuri/Cloudproxy", "x-sucuri-id": "18019"},
     """<html><title>You are being redirected...</title>
<noscript>Javascript is required. Please enable javascript before you are allowed to see this page.</noscript>
<script>var s={},u,c,U,r,i,l=0,a,e=eval,w=String.fromCharCode,sucuri_cloudproxy_js='',S='az0iNDciLnNsaWNlKDAsMSkgKyAnNycgKyAgJ2EnICsgICcnICsnJysiNCIgKyAgICdmJyArIA==';L=S.length;U=0;r='';var A='ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';for(u=0;u<64;u++){s[A.charAt(u)]=u;}for(i=0;i<L;i++){c=s[S.charAt(i)];U=(U<<6)+c;l+=6;while(l>=8){((a=(U>>>(l-=8))&0xff)||(i<(L-2)))&&(r+=w(a));}}e(r);</script></html>""",
     True, "unknown", "Sucuri cloudproxy JS challenge (sets a cookie and reloads)")

case("sucuri_block_403_header", 403, {"content-type": "text/html", "server": "Sucuri/Cloudproxy", "x-sucuri-block": "BNP001"},
     """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Sucuri WebSite Firewall - Access Denied</title>
<link rel="stylesheet" href="https://cdn.sucuri.net/sucuri-firewall-block.css"></head><body><div id="main-container"><div id="error-container"><h1>Access Denied - Sucuri Website Firewall</h1></div>
<div id="block-details"><table><tr><td>Your IP:</td><td>203.0.113.40</td></tr><tr><td>URL:</td><td>www.gardenrow.example/wp-login.php</td></tr>
<tr><td>Your Browser:</td><td>python-requests/2.32.3</td></tr><tr><td>Block ID:</td><td>BNP001</td></tr><tr><td>Block reason:</td><td>Bad bot access attempt.</td></tr><tr><td>Time:</td><td>2026-12-21 09:12:42</td></tr><tr><td>Server ID:</td><td>18019</td></tr></table></div>
<p>If you are the site owner (or you work for the site owner) and you think this was a mistake, please <a href="https://sucuri.net/contact-us/">contact us</a>.</p></div></body></html>""",
     True, "unknown", "Sucuri bad-bot block")

case("kasada_429_headers_empty", 429, {"x-kpsdk-ct": "0Fq1x2y3z4", "x-kpsdk-r": "1-AbCdEf", "content-type": "text/html", "content-length": "0"}, "",
     True, "kasada", "Kasada 429 with only headers")

case("geetest_cn_200", 200, {"content-type": "text/html; charset=utf-8"}, """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><title>安全验证</title>
<meta name="viewport" content="width=device-width,initial-scale=1"><script src="https://static.geetest.com/v4/gt4.js"></script>
<style>.wrap{max-width:420px;margin:80px auto;text-align:center;font-size:14px;color:#333}</style></head>
<body><div class="wrap"><img src="/static/shield.svg" width="64" alt=""><p>请完成下方验证后继续访问</p><div id="captcha-box"></div></div>
<script>initGeetest4({captchaId:'4d1b9f0e2c3a4b5c6d7e8f9012345678',product:'float'},function(c){c.appendTo('#captcha-box');c.onSuccess(function(){location.reload()})});</script></body></html>""",
     True, "unknown", "Chinese security verification (GeeTest)")

case("yandex_smartcaptcha_ru_200", 200, {"content-type": "text/html; charset=utf-8"}, """<!DOCTYPE html><html lang="ru"><head><meta charset="utf-8"><title>Вы не робот?</title>
<meta name="viewport" content="width=device-width, initial-scale=1"><script src="https://smartcaptcha.yandexcloud.net/captcha.js" defer></script></head>
<body><div class="page"><h1>Подтвердите, что запросы отправляли вы, а не робот</h1><p>Нам очень жаль, но запросы с вашего устройства похожи на автоматические.</p>
<form method="POST" action="/checkcaptcha"><div class="smart-captcha" data-sitekey="ysc1_AbCdEf0123456789"></div><input type="hidden" name="retpath" value="https://market.example.ru/catalog"></form></div></body></html>""",
     True, "unknown", "Russian 'are you a robot' with Yandex SmartCaptcha")

case("vi_hcaptcha_gate_200", 200, {"content-type": "text/html; charset=utf-8"}, """<!doctype html><html lang="vi"><head><meta charset="utf-8"><title>Xác minh</title>
<script src="https://js.hcaptcha.com/1/api.js" async defer></script><meta name="viewport" content="width=device-width, initial-scale=1"></head><body>
<div style="text-align:center;margin-top:12vh"><h2>Xác minh bạn là con người</h2><form action="/verify" method="post"><div class="h-captcha" data-sitekey="10000000-ffff-ffff-ffff-000000000001" data-callback="ok"></div></form></div></body></html>""",
     True, "unknown", "Vietnamese 'verify you are human' hCaptcha gate")

case("arkose_gate_200", 200, HTML, """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Security Verification</title>
<meta name="viewport" content="width=device-width, initial-scale=1"><script src="https://client-api.arkoselabs.com/v2/11111111-2222-3333-4444-555555555555/api.js" data-callback="setupEnforcement" async defer></script></head>
<body><div class="shell"><img src="/img/logo.svg" alt="Pixelforge"><h1>Let's confirm you are human</h1><p>Complete the security check before continuing. This step verifies that you are not a robot, which helps us combat spam and malicious activity.</p>
<div id="arkose-container"></div><p class="help"><a href="/help/verification">Having trouble?</a></p></div></body></html>""",
     True, "unknown", "Arkose/FunCaptcha gate")

case("shopify_checkpoint_429_cf", 429, {**CF, "retry-after": "5"}, """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Your connection needs to be verified</title><link rel="stylesheet" href="https://cdn.shopify.com/shopifycloud/storefront-forms/checkpoint.css">
<script src="https://hcaptcha.com/1/api.js?onload=onHC&render=explicit" async defer></script></head>
<body><main class="checkpoint"><h1>Your connection needs to be verified</h1><p>Please complete the security check to access the store.</p>
<form method="post" action="/checkpoint"><input type="hidden" name="authenticity_token" value="xYz123"><div id="h-captcha" class="h-captcha"></div><button type="submit">Submit</button></form>
<p class="small">Why am I seeing this page? Your connection may be coming from a network with unusual activity.</p></main></body></html>""",
     True, {"unknown", "cloudflare"}, "Shopify-style checkpoint on 429")

case("vercel_checkpoint_403_localised", 403, {"content-type": "text/html; charset=utf-8", "server": "Vercel", "x-vercel-mitigated": "challenge", "x-vercel-id": "bom1::abcd-1766308442"},
     """<!DOCTYPE html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Vercel Security Checkpoint</title>
<link rel="stylesheet" href="/.well-known/vercel/security/static/style.css"></head><body><main><div class="spinner"></div><p>Wir überprüfen deinen Browser</p>
<p class="small"><a href="https://vercel.com/security-checkpoint">Website-Inhaber? Hier klicken, um das Problem zu beheben</a></p></main>
<script src="/.well-known/vercel/security/static/challenge.v2.min.js"></script></body></html>""",
     True, "unknown", "Vercel checkpoint, German")

case("fastly_ngwaf_406", 406, {"content-type": "text/html", "server": "Varnish", "x-served-by": "cache-bom4729-BOM"}, """<html><head><title>406 Not Acceptable</title></head><body>
<h1>Not Acceptable</h1><p>Your request was blocked.</p></body></html>""", True, "unknown", "Signal Sciences / Fastly NGWAF 406")

case("linkedin_999", 999, {"content-type": "text/html", "x-li-fabric": "prod-ltx1"}, """<html><head>
<script type="text/javascript">window.onload = function() {var domain = location.hostname.split('.').slice(-2).join('.');var trkInfo = 'AQEf3a', trkCode = 'ZKyh';
if (domain !== 'linkedin.com') {document.getElementById('lnkd').href = location.protocol + '//' + location.host;}
setTimeout(function(){location.href = 'https://www.linkedin.com/authwall?trk=' + trkCode + '&trkInfo=' + trkInfo + '&original_referer=&sessionRedirect=' + encodeURIComponent(location.href);}, 0);}</script>
</head></html>""", True, None, "LinkedIn 999 bot response (non-standard status)")

case("google_cloud_armor_403", 403, {"content-type": "text/html; charset=UTF-8", "server": "Google Frontend", "via": "1.1 google"},
     """<!doctype html><meta charset="utf-8"><meta name=viewport content="width=device-width, initial-scale=1"><title>403</title>403 Forbidden""",
     True, None, "Cloud Armor deny(403) default body; status-only block")

case("azure_appgw_waf_403", 403, {"content-type": "text/html", "server": "Microsoft-Azure-Application-Gateway/v2"},
     """<html>
<head><title>403 Forbidden</title></head>
<body>
<center><h1>403 Forbidden</h1></center>
<hr><center>Microsoft-Azure-Application-Gateway/v2</center>
</body>
</html>""", True, None, "Azure Application Gateway WAF")

case("amazon_dogs_503", 503, {"content-type": "text/html;charset=UTF-8", "server": "Server"}, """<!doctype html><html lang="en-us"><head><meta charset="utf-8"><title>Sorry! Something went wrong!</title>
<style>a:link{color:#0066c0;text-decoration:none}</style></head><body><!--
        To discuss automated access to Amazon data please contact api-services-support@amazon.com.
        For information about migrating to our APIs refer to our Marketplace APIs at https://developer.amazonservices.com/ref=rm_5_sv, or our Product Advertising API at https://affiliate-program.amazon.com/gp/advertising/api/detail/main.html/ref=rm_5_ac for advertising use cases.
-->
<a href="https://www.amazon.com/ref=cs_503_logo"><img src="https://images-na.ssl-images-amazon.com/images/G/01/error/logo._TTD_.png" alt="Amazon.com" border="0"></a>
<a href="https://www.amazon.com/ref=cs_503_link"><b>Sorry! Something went wrong on our end. Please go back and try again or go to Amazon's home page.</b></a>
<a href="https://www.amazon.com/dogsofamazon/ref=cs_503_d" target="_blank" rel="noopener noreferrer"><img src="https://images-na.ssl-images-amazon.com/images/G/01/error/32._TTD_.jpg" alt="Dogs of Amazon"></a></body></html>""",
     True, None, "Amazon 503 dogs page served to bots (status-only)")

case("generic_waf_vi_403", 403, {"content-type": "text/html; charset=utf-8", "server": "nginx"}, """<!DOCTYPE html><html lang="vi"><head><meta charset="utf-8"><title>403 - Truy cập bị từ chối</title></head>
<body><h1>Truy cập bị từ chối</h1><p>Yêu cầu của bạn đã bị chặn bởi tường lửa ứng dụng web. Mã sự cố: 0xA81F2E</p></body></html>""",
     True, None, "Vietnamese WAF 403 (status-only)")

# =========================================================================================== AMBIGUOUS (reported, not scored)
case("queueit_waiting_room_200", 200, {"content-type": "text/html; charset=utf-8", "x-queueit-queueitem": "1"}, """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<title>Harbour Arena - Queue</title><meta name="viewport" content="width=device-width, initial-scale=1"><link href="https://static.queue-it.net/script/queueclient.min.css" rel="stylesheet">
<script src="https://static.queue-it.net/script/queueclient.min.js"></script></head><body><div id="queue-it_log"></div><div id="MainPart_divWarningBox"></div>
<div class="wrapper"><h1 id="lbHeaderH2">You are now in line</h1><p>Thank you for your patience. When it is your turn, you will have 10 minutes to enter the website.</p>
<div id="MainPart_divProgressbar"><div id="MainPart_divProgressbar_Progress" style="width:4%"></div></div><p>Your number in line: <span id="MainPart_lbQueueNumber">24,817</span></p>
<p>Your estimated wait time is: <span id="MainPart_lbWhichIsIn">more than an hour</span></p><p>Status last updated: <span id="MainPart_lbLastUpdateTimeText">09:21:44</span></p>
<p><a href="#" id="buttonToQueue">Notify me by email when it's my turn</a></p></div></body></html>""",
     None, None, "Queue-it waiting room: traffic management, not a bot block. Expected NONE.")

case("akamai_error_processing_503", 503, {"content-type": "text/html", "server": "AkamaiGHost", "mime-version": "1.0"}, """<HTML><HEAD><TITLE>Error</TITLE></HEAD><BODY>
An error occurred while processing your request.<p>
Reference&#32;&#35;97&#46;2c3d4e5f&#46;1766308442&#46;1a2b3c4d
<P>https&#58;&#47;&#47;errors&#46;edgesuite&#46;net&#47;97&#46;2c3d4e5f&#46;1766308442&#46;1a2b3c4d</P>
</BODY></HTML>""", None, None, "Akamai edge error page: usually origin failure (503), sometimes a bot-manager deny. Ambiguous.")

case("api_403_json_cf", 403, {"content-type": "application/json", "server": "cloudflare", "cf-ray": "9a1b1111bbbb2222-LHR"},
     """{"message":"Forbidden: this API key does not have access to /v2/orders","code":403,"request_id":"req_8f1e2d3c"}""",
     False, None, "API authz 403 JSON behind Cloudflare. is_blocked True by its 403 rule.", isb=True)

# =========================================================================================== HARD NEGATIVES
case("teaser_are_you_a_robot_200", 200, {**CF}, """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Are you a robot? Inside the arms race against bots | The Ledger</title>
<meta name="viewport" content="width=device-width, initial-scale=1"><meta property="og:type" content="article"><link rel="stylesheet" href="/css/article.css"></head>
<body><article><h1>Are you a robot? Inside the arms race against bots</h1><p class="byline">By Priya Natarajan · 21 December 2026</p>
<p>Every day, millions of us click a box to prove we are human. Behind it sits an industry worth billions, and the bots are winning.</p>
<div class="paywall"><p>Subscribe to keep reading. Already a subscriber? </p><a href="/subscribe" class="btn">Subscribe for £1</a></div></article></body></html>""",
     False, None, "short paywalled teaser whose headline asks 'Are you a robot?'")

case("paywall_access_restricted_200", 200, HTML, """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Access restricted | Harbour Business Review</title>
<meta name="viewport" content="width=device-width, initial-scale=1"><link rel="stylesheet" href="/static/hbr.css"></head>
<body><div class="gate"><h1>Access restricted</h1><p>This report is available to Premium subscribers only.</p><p>Get unlimited access to our analysis, data and archive from £9 a month.</p>
<a class="cta" href="/subscribe?ref=gate">Subscribe now</a></div></body></html>""",
     False, None, "subscriber paywall headed 'Access restricted' (no sign-in link)")

case("age_gate_de_200", 200, HTML, """<!DOCTYPE html><html lang="de"><head><meta charset="utf-8"><title>Altersprüfung | Brauhaus Kellerbier</title><meta name="viewport" content="width=device-width, initial-scale=1"></head>
<body><div class="agegate"><img src="/img/logo.png" alt="Brauhaus"><h1>Bist du mindestens 18 Jahre alt?</h1><p>Um unsere Website zu besuchen, musst du das gesetzliche Mindestalter erreicht haben.</p>
<form method="post" action="/altersfreigabe"><button name="ok" value="1">Ja</button> <button name="ok" value="0">Nein</button></form></div></body></html>""",
     False, None, "German age gate")

case("cookie_wall_nl_200", 200, HTML, """<!DOCTYPE html><html lang="nl"><head><meta charset="utf-8"><title>Toestemming voor cookies</title></head>
<body><div class="consent"><h1>Wij vragen je toestemming</h1><p>Wij en onze 214 partners gebruiken cookies om content te personaliseren en advertenties te tonen.</p>
<form method="post" action="/privacy/consent"><button name="c" value="all">Alles accepteren</button> <button name="c" value="none">Weigeren</button></form><a href="/privacy">Instellingen beheren</a></div></body></html>""",
     False, None, "Dutch cookie wall")

case("adblock_wall_200", 200, HTML, """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Ad blocker detected</title></head><body>
<div class="ab-wall"><h2>Ad blocker detected</h2><p>We rely on ads to keep our recipes free. Please disable your ad blocker or whitelist this site, then reload.</p><button onclick="location.reload()">I've disabled it</button></div></body></html>""",
     False, None, "ad-blocker wall")

case("comment_blocked_200", 200, HTML, """<!DOCTYPE html><html><head><title>Comment blocked</title></head><body><p>Your comment was blocked by our spam filter.</p><a href="/post/412">Back to the post</a></body></html>""",
     False, None, "comment spam notice")

case("status_embed_tiny_200", 200, HTML, """<!DOCTYPE html><html><head><title>Status</title></head><body><span class="dot amber"></span> Investigating unusual traffic on the EU API. <a href="https://status.example.com">Details</a></body></html>""",
     False, None, "tiny status-page embed mentioning unusual traffic")

case("not_found_404_chrome", 404, {**CF}, SHOP_HEAD + "<title>Page not found | Lumen Home</title></head><body>" + SHOP_NAV + """<main><h1>Sorry, we can't find that page</h1>
<p>The page you were looking for may have moved or no longer exists.</p><p><a href="/">Back to the homepage</a></p></main>""" + SHOP_FOOT + "</body></html>",
     False, None, "404 with site chrome behind Cloudflare")

case("server_500_chrome_cf", 500, {**CF}, SHOP_HEAD + "<title>Something went wrong | Lumen Home</title></head><body>" + SHOP_NAV + """<main><h1>Something went wrong</h1>
<p>We're having trouble loading this page. Please try again in a few minutes.</p></main>""" + SHOP_FOOT + "</body></html>", False, None, "500 behind Cloudflare")

case("api_401_json_access_denied", 401, {"content-type": "application/json", "cf-ray": "9a1b3333cccc4444-AMS", "server": "cloudflare", "www-authenticate": "Bearer"},
     """{"error":"unauthorized","message":"Access denied: invalid or expired token"}""", False, None, "401 JSON with 'access denied'")

case("api_429_json_retry_after", 429, {"content-type": "application/json", "retry-after": "30", "x-ratelimit-remaining": "0", "server": "cloudflare", "cf-ray": "9a1b5555dddd6666-FRA"},
     """{"error":"rate_limit_exceeded","message":"Too many requests. Automated requests are limited to 60 per minute.","retry_after":30}""", False, None, "API 429 JSON mentioning automated requests")

case("nginx_429_plain", 429, {"content-type": "text/html", "server": "nginx/1.25.3"},
     """<html>\r\n<head><title>429 Too Many Requests</title></head>\r\n<body>\r\n<center><h1>429 Too Many Requests</h1></center>\r\n<hr><center>nginx/1.25.3</center>\r\n</body>\r\n</html>""",
     False, None, "nginx limit_req 429 (plain rate limit)")

case("robots_txt", 200, {"content-type": "text/plain"}, """# Blocked: bots that ignore crawl-delay are blocked at the edge.
User-agent: *
Disallow: /captcha/
Disallow: /checkpoint
Crawl-delay: 5
User-agent: GPTBot
Disallow: /
""", False, None, "robots.txt with blocked/captcha words")

case("json_200_status_blocked", 200, {"content-type": "application/json"}, """{"user":"marta_k","status":"blocked","reason":"Access denied by moderator","captcha_required":false}""",
     False, None, "JSON 200 with blocked/access denied")

case("text_200_tiny_blocked", 200, {}, "blocked", False, None, "a 7-byte body with no content type")

case("product_review_recaptcha_200", 200, {**CF}, SHOP_HEAD + """<title>Arden Linen Lamp Shade | Lumen Home</title><script src="https://www.google.com/recaptcha/api.js?render=explicit" async defer></script>
<script type="application/ld+json">{"@context":"https://schema.org","@type":"Product","name":"Arden Linen Lamp Shade","sku":"LH-ARD-40","offers":{"@type":"Offer","price":"45.00","priceCurrency":"GBP"}}</script></head><body>""" + SHOP_NAV + """
<main class="pdp"><nav class="crumbs"><a href="/lighting">Lighting</a> / <a href="/lighting/shades">Shades</a></nav><h1>Arden Linen Lamp Shade, 40 cm</h1><p class="price">£45.00</p>
<p>Hand-finished natural linen drum shade with a cotton lining. Fits table and floor lamps with an E27 fitting.</p><button class="add">Add to basket</button>
<section id="reviews"><h2>Reviews (12)</h2><div class="review"><strong>Lovely quality</strong><p>Softens the light beautifully.</p></div>
<h3>Write a review</h3><form method="post" action="/reviews"><input name="title" placeholder="Title"><textarea name="body"></textarea><div class="g-recaptcha" data-sitekey="6LdAbCdEf"></div><button>Submit review</button></form></section></main>""" + SHOP_FOOT + "</body></html>",
     False, None, "product page with reCAPTCHA on the review form")

case("cf_spa_shell_jsd_200", 200, {**CF}, """<!doctype html><html lang="en"><head><meta charset="UTF-8" /><link rel="icon" href="/favicon.svg" /><meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Lumen Planner</title><script type="module" crossorigin src="/assets/index-9c2e41ab.js"></script><link rel="stylesheet" href="/assets/index-1f0e2d3c.css"></head>
<body><div id="root"></div><script>(function(){function c(){var b=a.contentDocument||a.contentWindow.document;if(b){var d=b.createElement('script');d.innerHTML="window.__CF$cv$params={r:'9a1b2c3d4e5f6071',t:'MTc2NjMwODQ0Mi4wMDAwMDA='};var a=document.createElement('script');a.nonce='';a.src='/cdn-cgi/challenge-platform/scripts/jsd/main.js';document.getElementsByTagName('head')[0].appendChild(a);";b.getElementsByTagName('head')[0].appendChild(d)}}if(document.body){var a=document.createElement('iframe');a.height=1;a.width=1;a.style.position='absolute';a.style.top=0;a.style.left=0;a.style.border='none';a.style.visibility='hidden';document.body.appendChild(a);c()}})();</script></body></html>""",
     False, None, "Cloudflare-fronted Vite SPA shell with the JSD snippet (must render, not block)")

case("akamai_bm_spa_shell_200", 200, {"content-type": "text/html", "server": "AkamaiGHost", "set-cookie": "_abck=0~-1~YAAQ; Domain=.fares.example; Path=/; Secure"},
     """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Fares</title><script type="text/javascript" src="https://fares.example/akam/13/7a1e2f3c" defer></script>
<script>bazadebezolkohpepadr="1234567890"</script><script src="/static/js/main.8a7b6c.js" defer></script></head><body><noscript>You need to enable JavaScript to run this app.</noscript><div id="app"></div></body></html>""",
     False, None, "Akamai Bot Manager sensor on an SPA shell")

case("verify_email_200", 200, HTML, """<!DOCTYPE html><html><head><title>Verify your email address</title></head><body><main><h1>Verify your email address</h1>
<p>We sent a six-digit code to m•••@example.com.</p><form method="post" action="/verify"><input name="code" inputmode="numeric" autocomplete="one-time-code"><button>Verify</button></form></main></body></html>""",
     False, None, "email verification step")

case("twofa_verify_its_you_200", 200, HTML, """<!DOCTYPE html><html><head><title>Verify it's you</title></head><body><main><h1>Verify it's you</h1>
<p>To help keep your account safe, we want to make sure it's really you trying to sign in.</p><form method="post"><input name="totp" placeholder="Enter code"><button>Next</button></form><a href="/signin/other">Try another way</a></main></body></html>""",
     False, None, "2FA prompt")

case("private_repo_403_signin", 403, {"content-type": "text/html; charset=utf-8", "server": "GitHub.com"}, """<!DOCTYPE html><html><head><title>Access denied · CodeHarbor</title></head><body>
<main><h1>Access denied</h1><p>You don't have permission to view this repository.</p><a href="/login?return_to=%2Facme%2Fsecret">Sign in</a> to continue.</main></body></html>""",
     False, None, "members-only 403 (is_blocked True by its 403 rule)", isb=True)

case("hcaptcha_demo_form_200", 200, HTML, """<!DOCTYPE html><html><head><title>Contact us</title><script src="https://js.hcaptcha.com/1/api.js" async defer></script></head><body>
<h1>Contact us</h1><form method="post" action="/contact"><label>Name <input name="name"></label><label>Email <input type="email" name="email"></label>
<label>Message <textarea name="msg"></textarea></label><div class="h-captcha" data-sitekey="10000000-ffff-ffff-ffff-000000000001"></div><button>Send</button></form></body></html>""",
     False, None, "contact form with hCaptcha")

case("captcha_settings_admin_200", 200, HTML, """<!DOCTYPE html><html><head><title>CAPTCHA settings</title></head><body><nav><a href="/admin">Dashboard</a></nav><h1>CAPTCHA settings</h1>
<p>Choose which forms show a reCAPTCHA challenge.</p><label><input type="checkbox" name="login" checked> Login</label><button>Save</button></body></html>""",
     False, None, "admin page titled CAPTCHA settings")

case("blocked_users_settings_200", 200, HTML, """<!DOCTYPE html><html><head><title>Blocked accounts</title></head><body><h1>Blocked accounts</h1><p>You haven't blocked anyone yet.</p><a href="/settings">Back to settings</a></body></html>""",
     False, None, "settings page listing blocked accounts")

case("security_check_passed_200", 200, HTML, """<!DOCTYPE html><html><head><title>Security check complete</title></head><body><h1>Security check complete</h1><p>Your device passed the security check. Redirecting…</p>
<meta http-equiv="refresh" content="1;url=/dashboard"></body></html>""", False, None, "post-verification redirect page")

case("tiny_spa_shell_with_title", 200, HTML, """<!doctype html><html><head><meta charset="utf-8"><title>Northwind Store - Fresh groceries delivered</title><script defer src="/static/js/main.4f1c.js"></script></head><body><div id="root"></div></body></html>""",
     False, None, "tiny SPA shell (render-detector item a)")


# ============================================================================================ labels (positives only)
# The system and kind each positive should be reported as. Where the reviewer accepted two systems, the label is the one that is
# true of the page itself (Shopify's checkpoint is Shopify's, not Cloudflare's, although it is served through Cloudflare). The four
# status-only pages (``*_403`` / ``amazon_dogs_503`` at the end) are labelled ``unknown`` / ``block`` and are known misses.
LABELS = {
    "cf_1009_country_banned_403": ("cloudflare", "block"),
    "cf_1012_no_cdn_headers_403": ("cloudflare", "block"),
    "cf_text_1020_api_403": ("cloudflare", "block"),
    "cf_managed_es_no_mitigated_header_403": ("cloudflare", "challenge"),
    "cf_turnstile_interstitial_200": ("cloudflare", "challenge"),
    "imperva_incident_text_200": ("imperva", "block"),
    "imperva_error15_403": ("imperva", "block"),
    "px_press_hold_200_tag_only": ("perimeterx", "challenge"),
    "px_json_api_403": ("perimeterx", "challenge"),
    "datadome_json_xhr_403": ("datadome", "captcha"),
    "datadome_429_rt_c_page": ("datadome", "captcha"),
    "radware_shieldsquare_captcha_200": ("unknown", "captcha"),
    "sucuri_js_challenge_200": ("unknown", "challenge"),
    "sucuri_block_403_header": ("unknown", "block"),
    "kasada_429_headers_empty": ("kasada", "challenge"),
    "geetest_cn_200": ("unknown", "captcha"),
    "yandex_smartcaptcha_ru_200": ("unknown", "captcha"),
    "vi_hcaptcha_gate_200": ("unknown", "captcha"),
    "arkose_gate_200": ("unknown", "captcha"),
    "shopify_checkpoint_429_cf": ("unknown", "captcha"),
    "vercel_checkpoint_403_localised": ("unknown", "challenge"),
    "fastly_ngwaf_406": ("unknown", "block"),
    "linkedin_999": ("unknown", "block"),
    "google_cloud_armor_403": ("unknown", "block"),
    "azure_appgw_waf_403": ("unknown", "block"),
    "amazon_dogs_503": ("unknown", "block"),
    "generic_waf_vi_403": ("unknown", "block"),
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
            assert accepted is None or system in (accepted if isinstance(accepted, set) else {accepted}) or system == "unknown", c["name"]
        else:
            system, kind = "none", "none"
        out.append({**c, "system": system, "kind": kind})
    return out
