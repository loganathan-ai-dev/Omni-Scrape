"""Block detection with reasons (``diagnose_block``), the challenge notifier and the retry / circuit-breaker policy around it.

The detection rules are tuned on the ``dev`` split of the defense corpus (``benchmarks/corpus/defense_cases.py``);
these tests pin the rules themselves with small, independent pages.
"""

import logging

import pytest

import omniscrape
from omniscrape.classifier.detector import BlockInfo, ChallengeEvent, detect_defense, diagnose_block
from omniscrape.client import OmniClient, build_scrape_result
from omniscrape.exceptions import CircuitBreakerOpenError
from omniscrape.models import DefenseSystem, FetchResult
from omniscrape.resilience.circuit_breaker import CircuitBreaker
from tests.unit.test_client_and_fetch import CONTENT_HTML, ScriptedFetcher, install

HTML = {"content-type": "text/html; charset=utf-8"}
PROSE = "<p>" + "Our team reviews every order by hand before it leaves the warehouse. " * 30 + "</p>"      # about 2,100 characters
CF = {"server": "cloudflare", "cf-ray": "8a3f2c1d4e5b6a70-LHR"}


def page(title: str, body: str = "", head: str = "") -> str:
    return f"<!DOCTYPE html><html><head><meta charset=utf-8><title>{title}</title>{head}</head><body>{body}</body></html>"


def chrome(main: str) -> str:
    nav = "".join(f'<li><a href="/{s}">{s}</a></li>' for s in ("shop", "guides", "about", "contact"))
    return page("Club", f"<header><nav><ul>{nav}</ul></nav></header><main>{main}</main><footer><p>&copy; 2026 Club Ltd.</p></footer>")


def system(status: int, headers: dict, body: str) -> str:
    return diagnose_block(status, headers, body).system.value


# ------------------------------------------------------------------------------------------------ the API
def test_diagnose_block_returns_system_kind_and_evidence_and_detect_defense_agrees():
    info = diagnose_block(403, {"cf-mitigated": "challenge", **CF}, "<html></html>")
    assert isinstance(info, BlockInfo) and info.blocked
    assert (info.system, info.kind) == (DefenseSystem.CLOUDFLARE, "challenge")
    assert "cf-mitigated" in info.evidence and info.reason is not None and info.reason.startswith("cloudflare challenge")
    assert detect_defense(403, {"cf-mitigated": "challenge", **CF}, "<html></html>") == info.system
    clear = diagnose_block(200, HTML, page("Hello", PROSE))
    assert (clear.system, clear.kind, clear.blocked, clear.reason) == (DefenseSystem.NONE, "none", False, None)


def test_block_info_challenge_event_and_diagnose_block_are_exported():
    for name in ("BlockInfo", "ChallengeEvent", "diagnose_block"):
        assert name in omniscrape.__all__ and getattr(omniscrape, name) is not None
    assert DefenseSystem.IMPERVA.value == "imperva" and DefenseSystem.UNKNOWN.value == "unknown"


# ------------------------------------------------------------------------------------------------ headers
@pytest.mark.parametrize("status", [200, 202, 403, 503])
def test_cf_mitigated_challenge_counts_on_any_status(status):
    info = diagnose_block(status, {"CF-Mitigated": "challenge", "Content-Type": "application/json"}, "{}")
    assert (info.system, info.kind) == (DefenseSystem.CLOUDFLARE, "challenge")


@pytest.mark.parametrize("status", [200, 202, 403])
@pytest.mark.parametrize("action,kind", [("challenge", "challenge"), ("captcha", "captcha")])
def test_aws_waf_action_header_counts_on_any_status_with_any_header_case(status, action, kind):
    info = diagnose_block(status, {"X-Amzn-Waf-Action": action}, "")
    assert (info.system, info.kind) == (DefenseSystem.AWS_WAF, kind)


@pytest.mark.parametrize("status", [200, 202, 204, 301, 401, 404, 429, 500, 503])
def test_cdn_headers_alone_flag_only_a_403(status):
    body = page("Hello", PROSE)
    for headers in (CF, {"server": "AkamaiGHost"}, {"x-iinfo": "4-1-1 NNNN CT(0 0 0)", "x-cdn": "Imperva"}):
        assert system(status, headers, body) == "none", (status, headers)


@pytest.mark.parametrize("status", [403])
def test_cdn_headers_flag_a_403(status):
    assert system(status, CF, "<html><body>x</body></html>") == "cloudflare"
    assert system(status, {"server": "AkamaiGHost"}, "<html><body>x</body></html>") == "akamai"
    assert system(status, {"x-iinfo": "4-1-1 NNNN CT(0 0 0)"}, "<html><body>x</body></html>") == "imperva"


def test_a_plain_429_is_a_rate_limit_not_a_block():
    body = page("429 Too Many Requests", "<h1>Too Many Requests</h1><p>Slow down and try again in a minute.</p>")
    assert diagnose_block(429, {"retry-after": "60", **HTML}, body).system == DefenseSystem.NONE
    cf_body = page("Error 1015 | Rate limited", "<div id='cf-wrapper'><h1>Error 1015</h1><h2>You are being rate limited</h2><p>Cloudflare Ray ID: 8a3f</p></div>")
    info = diagnose_block(429, {"content-type": "text/html"}, cf_body)
    assert (info.system, info.kind) == (DefenseSystem.CLOUDFLARE, "rate_limit")
    assert diagnose_block(429, CF, "<html></html>").system == DefenseSystem.NONE      # a CDN header alone is no reason on a 429


# ------------------------------------------------------------------------------------------------ Imperva
INCAP_INJECT = '<script type="text/javascript" src="/_Incapsula_Resource?SWJIYLWA=719d34d31c8e3a6e6fffd425f7e032f3&ns=1"></script>'
INCAP_IFRAME = ('<html><head><META NAME="ROBOTS" CONTENT="NOINDEX, NOFOLLOW"></head><body><iframe id="main-iframe" src="/_Incapsula_Resource?CWUDNSAI=24&'
                'incident_id=1127-120563392749166727&edet=12" width="100%" height="100%">Request unsuccessful. Incapsula incident ID: 1127-1205</iframe></body></html>')


def test_imperva_block_iframe_and_pardon_our_interruption_are_recognised():
    assert diagnose_block(403, HTML, INCAP_IFRAME).system == DefenseSystem.IMPERVA
    pardon = page("Pardon Our Interruption", "<h1>Pardon Our Interruption</h1><p>As you were browsing something about your browser made us think you were a bot.</p>" + INCAP_INJECT)
    info = diagnose_block(200, HTML, pardon)
    assert (info.system, info.kind) == (DefenseSystem.IMPERVA, "challenge")


def test_the_incapsula_script_injected_into_normal_pages_is_not_a_block():
    for body in (page("Quotes", PROSE + INCAP_INJECT), page("Contact", "<p>Write to us.</p>" + INCAP_INJECT)):
        assert system(200, {"x-iinfo": "4-1-1 NNNN", "x-cdn": "Imperva", **HTML}, body) == "none"
    assert system(401, {"x-iinfo": "4-1-1 NNNN", **HTML}, page("Sign in", "<p>Sign in to continue.</p>" + INCAP_INJECT)) == "none"


@pytest.mark.parametrize("joiner", [", ", "\n", "\r\n"])
def test_incap_cookies_on_a_403_are_matched_whatever_joins_the_set_cookie_values(joiner):
    cookies = joiner.join(["Visid_Incap_2381=Qm3a; path=/; Domain=.shop.example", "INCAP_SES_1127_2381=9q1x; path=/"])
    assert system(403, {"Set-Cookie": cookies, **HTML}, page("Forbidden", "<p>Not allowed.</p>")) == "imperva"
    assert system(200, {"Set-Cookie": cookies, **HTML}, page("Home", PROSE)) == "none"


# ------------------------------------------------------------------------------------------------ vendor tags on normal pages
PX_TAG = '<script>(function(){window._pxAppId="PXk3a9sLq2";var s=document.createElement("script");s.src="//client.perimeterx.net/PXk3a9sLq2/main.min.js";document.head.appendChild(s);})();</script>'


def test_the_human_tag_is_a_block_only_with_a_block_status_or_on_a_challenge_page():
    shell = page("Flights", '<div id="root"></div>' + PX_TAG + '<script src="/static/app.js"></script>')
    assert system(200, HTML, shell) == "none"
    assert system(200, HTML, page("Hours", PROSE + PX_TAG)) == "none"
    assert system(403, HTML, shell) == "perimeterx"
    assert system(200, HTML, page("Please wait", "<p>Verifying your browser.</p>" + PX_TAG)) == "perimeterx"
    assert system(200, HTML, page("Wait", '<div id="px-captcha"></div>')) == "perimeterx"


def test_the_datadome_tag_on_an_ordinary_page_is_not_a_block():
    tag = '<script src="https://js.datadome.co/tags.js" async></script>'
    assert system(200, {"set-cookie": "datadome=abc; Path=/", **HTML}, page("Tickets", PROSE + tag)) == "none"
    assert system(200, HTML, page("Tickets", '<div id="root"></div>' + tag)) == "none"
    assert system(403, {"x-datadome": "protected"}, "") == "datadome"
    iframe = page("Blocked", '<iframe src="https://geo.captcha-delivery.com/captcha/?cid=1"></iframe>')
    assert diagnose_block(403, HTML, iframe).kind == "captcha"
    assert diagnose_block(200, HTML, iframe).system == DefenseSystem.DATADOME


def test_kasada_marker_is_anchored_and_ordinary_scripts_are_not_kasada():
    for name in ("tooltips.js", "relationships.js", "membership-tips.js"):
        shell = page("App", f'<div id="root"></div><script src="/static/{name}"></script>')
        assert system(200, HTML, shell) == "none", name
        assert system(429, HTML, shell) == "none", name
    boot = page("", '<script>window.KPSDK={};</script><script src="/ips.js?KP_UIDz=0Er5" async></script>')
    assert diagnose_block(429, HTML, boot).system == DefenseSystem.KASADA
    assert diagnose_block(200, HTML, boot).system == DefenseSystem.KASADA


def test_akamai_entity_encoded_reference_and_sec_cpt():
    encoded = "<HTML><HEAD><TITLE>Access Denied</TITLE></HEAD><BODY><H1>Access Denied</H1>Reference&#32;&#35;18&#46;2d4e6f01&#46;1735690100&#46;7a8b9c0d</BODY></HTML>"
    assert system(403, {"content-type": "text/html"}, encoded) == "akamai"
    sec = page("One moment", '<div id="sec-if-cpt-container"></div><script src="/_sec/cp_challenge/sec-cpt-int-3-5.js"></script>')
    info = diagnose_block(200, HTML, sec)
    assert (info.system, info.kind) == (DefenseSystem.AKAMAI, "challenge")


def test_aws_waf_captcha_script_on_a_form_is_not_a_block_unless_the_header_says_so():
    form = page("Reset access", '<form method="post"><input type="email" name="email"><button>Email me</button></form>'
                '<script src="https://7d2e9f.edge.sdk.awswaf.com/7d2e9f/4c1b3a/jsapi.js"></script>')
    assert system(200, HTML, form) == "none"
    assert system(200, {"x-amzn-waf-action": "captcha"}, form) == "aws_waf"
    assert system(403, HTML, form) == "aws_waf"
    challenge = page("", '<script src="https://x.edge.sdk.awswaf.com/x/y/challenge.js"></script><script>window.gokuProps={"key":"a"};</script>')
    assert system(202, HTML, challenge) == "aws_waf"


# ------------------------------------------------------------------------------------------------ unidentified systems
@pytest.mark.parametrize("title,lang", [
    ("Access Denied", "en"), ("Request Rejected", "en"), ("Not Acceptable!", "en"), ("Verify you are human", "en"),
    ("Are you a robot?", "en"), ("Checking your browser", "en"), ("Accès refusé", "fr"), ("Acceso denegado", "es"),
    ("Zugriff verweigert", "de"),
])
def test_a_denial_or_verification_title_on_a_short_page_is_unknown(title, lang):
    body = page(title, f"<h1>{title}</h1><p>Your request could not be completed.</p>")
    assert system(403, HTML, body) == "unknown"
    assert system(200, HTML, body) == "unknown"                       # almost nothing else to read
    assert system(200, HTML, page(title, f"<h1>{title}</h1>" + PROSE)) == "none"      # a long page about it is not a block


def test_unknown_names_the_cdn_when_the_server_header_does():
    body = page("Request rejected", "<h1>Request rejected</h1>")
    assert system(503, CF, body) == "cloudflare"
    assert system(503, {"server": "nginx"}, body) == "unknown"


def test_bare_captcha_pages_are_unknown_but_forms_with_a_widget_are_not():
    gate = page("Please verify", '<div class="g-recaptcha" data-sitekey="k"></div><script src="https://www.google.com/recaptcha/api.js"></script>')
    assert diagnose_block(403, HTML, gate) == BlockInfo(DefenseSystem.UNKNOWN, "captcha", "CAPTCHA widget is the whole page on HTTP 403")
    bare = '<html><body><form method="post"><iframe src="https://www.google.com/recaptcha/api2/anchor?k=k"></iframe><button>Submit</button></form></body></html>'
    assert system(200, HTML, bare) == "unknown"
    login = chrome('<h1>Sign in</h1><p>Welcome back.</p><form><input type="email"><input type="password"><div class="g-recaptcha" data-sitekey="k"></div></form>'
                   '<script src="https://www.google.com/recaptcha/api.js"></script>')
    assert system(200, HTML, login) == "none"
    reset = page("Reset", '<h1>Reset your password</h1><p>Enter your email.</p><form><input type="email"><div class="h-captcha"></div><button>Send</button></form>'
                 '<script src="https://js.hcaptcha.com/1/api.js"></script>')
    assert system(200, HTML, reset) == "none"


def test_a_members_only_access_denied_page_with_a_login_link_is_not_a_block():
    body = chrome('<h1>Access denied</h1><p>This area is for members. <a href="/login">Sign in</a> to continue.</p>')
    assert system(403, HTML, body) == "none"
    assert system(401, HTML, page("Access denied", "<h1>Access denied</h1>")) == "none"       # 401 asks for credentials


def test_ordinary_error_and_maintenance_pages_are_not_blocks():
    assert system(404, HTML, page("Page not found", "<h1>Not found</h1><p>Try the home page.</p>")) == "none"
    assert system(503, {"retry-after": "3600", **HTML}, page("Down for maintenance", "<h1>We'll be back soon</h1><p>Scheduled maintenance.</p>")) == "none"
    assert system(503, CF, page("Down for maintenance", "<h1>We'll be back soon</h1>")) == "none"
    assert system(200, HTML, "") == "none" and system(200, None, None) == "none"  # type: ignore[arg-type]


# ------------------------------------------------------------------------------------------------ result fields
def test_scrape_result_metadata_carries_block_reason():
    blocked = FetchResult(url="https://x.test/", status_code=403, html=page("Access Denied", "<h1>Access Denied</h1>"),
                          block_reason="unknown block: 'access denied' in the title or heading on HTTP 403")
    assert build_scrape_result(blocked).metadata["block_reason"].startswith("unknown block")
    assert "block_reason" not in build_scrape_result(FetchResult(url="https://x.test/", status_code=200, html=CONTENT_HTML)).metadata


async def test_fast_fetcher_sets_block_reason_from_the_diagnosis():
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from omniscrape.fetchers.http import FastFetcher

    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = (b"<html><head><title>Access Denied</title></head><body><h1>Access Denied</h1><p>Blocked.</p></body></html>"
                    if self.path == "/deny" else b"<html><head><title>Fine</title></head><body><p>ok</p></body></html>")
            self.send_response(403 if self.path == "/deny" else 200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    fetcher = FastFetcher()
    try:
        denied, fine = await fetcher.fetch(f"{base}/deny"), await fetcher.fetch(f"{base}/ok")
    finally:
        await fetcher.close()
        srv.shutdown()
    assert denied.defense_detected == DefenseSystem.UNKNOWN and denied.block_reason and "403" in denied.block_reason
    assert fine.defense_detected == DefenseSystem.NONE and fine.block_reason is None


# ------------------------------------------------------------------------------------------------ retries and escalation
ACCESS_DENIED = page("Access denied", "<h1>Access denied</h1><p>Your IP address has been blocked due to suspicious activity.</p>")
DATADOME_403 = page("Blocked", '<iframe src="https://geo.captcha-delivery.com/captcha/?cid=1"></iframe>')
CF_CHALLENGE_503 = page("Just a moment...", '<script src="/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1"></script>')
MAINTENANCE = page("Back soon", "<h1>Scheduled maintenance</h1><p>We will return at 06:00 UTC.</p>")


def client_with(*, retries=2, **kw) -> OmniClient:
    return OmniClient(retries=retries, retry_delay=0.001, **kw)


def _no_sleep(monkeypatch) -> list:
    """Replace the retry loop's sleep with a recorder: the seconds each retry would have waited."""
    waits: list = []

    async def fake_sleep(seconds):
        waits.append(round(seconds, 3))

    from types import SimpleNamespace

    import omniscrape.resilience.retry as retry_mod


    monkeypatch.setattr(retry_mod, "asyncio", SimpleNamespace(sleep=fake_sleep))     # only the retry loop's sleep
    return waits


async def test_an_unrecognised_vendor_503_block_page_is_not_retried():
    client = client_with()
    t1 = ScriptedFetcher([(503, ACCESS_DENIED, {"server": "nginx"})])
    install(client, t1=t1)
    res = await client.fetch("https://shop.test/a")
    assert len(t1.calls) == 1 and res.defense_detected == DefenseSystem.UNKNOWN


async def test_a_bare_503_and_a_cloudflare_fronted_maintenance_503_are_still_retried(monkeypatch):
    waits = _no_sleep(monkeypatch)       # a 503 now honours Retry-After too (60 s here): do not really wait
    for headers, body in (({}, ""), (CF, MAINTENANCE), ({"retry-after": "60"}, MAINTENANCE)):
        client = client_with(retries=2)
        t1 = ScriptedFetcher([(503, body, headers)])
        install(client, t1=t1)
        res = await client.fetch("https://shop.test/a")
        assert len(t1.calls) == 3 and res.status_code == 503, (headers, body[:20])
    assert max(waits) == 60.0 and len(waits) == 6          # the Retry-After of the third case (capped at 60 s) was asked for


async def test_a_cloudflare_503_challenge_is_not_retried():
    client = client_with()
    t1 = ScriptedFetcher([(503, CF_CHALLENGE_503, CF)])
    install(client, t1=t1)
    res = await client.fetch("https://shop.test/a")
    assert len(t1.calls) == 1 and res.defense_detected == DefenseSystem.CLOUDFLARE


async def test_a_datadome_403_makes_one_tier_1_request_and_no_tier_3_attempt_even_with_allow_stealth():
    # Part 2 policy: block-triggered escalation to the stealth tier is removed; ``allow_stealth`` is a deprecated no-op.
    for kw in ({}, {"allow_stealth": True}):
        client = client_with(**kw)
        t1 = ScriptedFetcher([(403, DATADOME_403, {"x-datadome": "protected"})])
        t3 = ScriptedFetcher([(403, DATADOME_403, {"x-datadome": "protected"})], tier=3)
        install(client, t1=t1, t3=t3)
        res = await client.fetch("https://shop.test/a")
        assert len(t1.calls) == 1 and len(t3.calls) == 0 and res.defense_detected == DefenseSystem.DATADOME
        assert res.fetcher_tier == 1
    client = client_with()
    t1 = ScriptedFetcher([(403, DATADOME_403, {"x-datadome": "protected"})])
    t3 = ScriptedFetcher([(200, CONTENT_HTML, {})], tier=3)
    install(client, t1=t1, t3=t3)
    res = await client.fetch("https://shop.test/a", allow_stealth=True)             # per call too
    assert len(t3.calls) == 0 and res.status_code == 403
    res = await client.fetch("https://shop.test/a", tier=3)                          # an explicit tier 3 still works
    assert len(t3.calls) == 1 and res.fetcher_tier == 3


async def test_a_plain_429_is_not_blocked_and_never_escalates():
    client = client_with(retries=0, allow_stealth=True)
    t1 = ScriptedFetcher([(429, page("429 Too Many Requests", "<h1>Too Many Requests</h1>"), {"retry-after": "60"})])
    t3 = ScriptedFetcher([(200, CONTENT_HTML, {})], tier=3)
    install(client, t1=t1, t3=t3)
    res = await client.fetch("https://shop.test/a")
    assert res.status_code == 429 and len(t3.calls) == 0


async def test_a_run_of_blocked_urls_opens_the_circuit_breaker():
    breaker = CircuitBreaker(failure_threshold=3, recovery_timeout=60)
    client = client_with(retries=0, circuit_breaker=breaker)
    t1 = ScriptedFetcher([(403, DATADOME_403, {"x-datadome": "protected"})])
    install(client, t1=t1)
    for i in range(3):
        await client.fetch(f"https://shop.test/p/{i}")
    with pytest.raises(CircuitBreakerOpenError):
        await client.fetch("https://shop.test/p/3")
    assert len(t1.calls) == 3


# ------------------------------------------------------------------------------------------------ on_challenge
async def test_on_challenge_is_called_once_with_the_diagnosis_of_a_blocked_result():
    events: list[ChallengeEvent] = []
    client = client_with(retries=0, on_challenge=events.append)
    t1 = ScriptedFetcher([(403, DATADOME_403, {"x-datadome": "protected"})])
    install(client, t1=t1)
    res = await client.fetch("https://shop.test/a")
    assert len(events) == 1
    ev = events[0]
    assert (ev.url, ev.status_code, ev.tier) == ("https://shop.test/a", 403, 1)
    assert ev.block.system == DefenseSystem.DATADOME and ev.block.kind == "captcha" and ev.block.evidence
    assert res.defense_detected == DefenseSystem.DATADOME


async def test_on_challenge_describes_a_bare_403_without_naming_a_system():
    events: list[ChallengeEvent] = []
    client = client_with(retries=0, on_challenge=events.append)
    install(client, t1=ScriptedFetcher([(403, "<html><body>no</body></html>", {})]))
    await client.fetch("https://shop.test/a")
    assert len(events) == 1 and events[0].block.system == DefenseSystem.NONE and events[0].block.kind == "block"


async def test_on_challenge_is_not_called_for_normal_pages_or_a_plain_429():
    events: list[ChallengeEvent] = []
    client = client_with(retries=0, on_challenge=events.append)
    install(client, t1=ScriptedFetcher([(200, CONTENT_HTML, {"cf-ray": "abc"})]))
    await client.fetch("https://shop.test/a")
    client2 = client_with(retries=0, on_challenge=events.append)
    install(client2, t1=ScriptedFetcher([(429, "", {})]))
    await client2.fetch("https://shop.test/b")
    assert events == []


async def test_on_challenge_runs_once_for_the_blocked_tier_1_response_and_there_is_no_stealth_escalation():
    events: list[ChallengeEvent] = []
    client = client_with(retries=0, allow_stealth=True, on_challenge=events.append)
    t3 = ScriptedFetcher([(200, CONTENT_HTML, {})], tier=3)
    install(client, t1=ScriptedFetcher([(403, DATADOME_403, {"x-datadome": "protected"})]), t3=t3)
    res = await client.fetch("https://shop.test/a")
    assert len(events) == 1 and events[0].tier == 1 and res.status_code == 403 and len(t3.calls) == 0


async def test_an_async_callback_is_awaited():
    seen: list[str] = []

    async def cb(event: ChallengeEvent) -> str:
        seen.append(event.block.system.value)
        return "ignored"

    client = client_with(retries=0, on_challenge=cb)
    install(client, t1=ScriptedFetcher([(403, DATADOME_403, {"x-datadome": "protected"})]))
    await client.fetch("https://shop.test/a")
    assert seen == ["datadome"]


async def test_a_raising_callback_is_logged_and_never_breaks_the_fetch(caplog):
    def boom(event: ChallengeEvent) -> None:
        raise RuntimeError("callback bug")

    async def aboom(event: ChallengeEvent) -> None:
        raise ValueError("async callback bug")

    for cb in (boom, aboom):
        client = client_with(retries=0, on_challenge=cb)
        install(client, t1=ScriptedFetcher([(403, DATADOME_403, {"x-datadome": "protected"})]))
        with caplog.at_level(logging.WARNING):
            res = await client.fetch("https://shop.test/a")
        assert res.status_code == 403
    assert "on_challenge callback failed" in caplog.text


class DiagnosingFetcher(ScriptedFetcher):
    """Like the real fetchers: fills ``defense_detected`` and ``block_reason`` from ``diagnose_block``."""

    async def fetch(self, url, **kwargs):
        res = await super().fetch(url, **kwargs)
        info = diagnose_block(res.status_code, res.headers, res.html)
        return res.model_copy(update={"defense_detected": info.system, "block_reason": info.reason})


async def test_fetch_many_and_scrape_reach_the_callback_through_fetch():
    events: list[ChallengeEvent] = []
    client = client_with(retries=0, on_challenge=events.append)
    install(client, t1=DiagnosingFetcher([(403, DATADOME_403, {"x-datadome": "protected"})]))
    await client.fetch_many(["https://shop.test/1", "https://shop.test/2"])
    scraped = await client.scrape("https://shop.test/3")
    assert len(events) == 3
    reason = scraped.metadata.get("block_reason")
    assert reason and reason.startswith("datadome ") and reason == events[-1].block.reason       # the diagnosis flows into the result
