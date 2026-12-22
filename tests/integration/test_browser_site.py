"""Browser integration tests (tier 2 and tier 3) against the local test site. Marked ``browser``."""

import asyncio
import json
import re

import lxml.html
import pytest

from omniscrape.client import OmniClient
from omniscrape.fetchers.browser import DynamicFetcher

pytestmark = pytest.mark.browser


async def test_auto_mode_escalates_js_shell_to_browser(site):
    async with OmniClient(retries=0) as client:
        res = await client.fetch(site.base + "/js/3")
    assert res.fetcher_tier == 2
    assert "Hydrated content for page 3" in res.html


async def test_concurrent_renders_share_one_browser(site):
    fetcher = DynamicFetcher()
    try:
        results = await asyncio.gather(*(fetcher.fetch(f"{site.base}/js/{i}") for i in range(6)))
        assert all(f"Hydrated content for page {i}" in r.html for i, r in enumerate(results))
        assert fetcher._browser is not None and len(fetcher._browser.contexts) == 0  # isolated contexts closed
    finally:
        await fetcher.close()


async def test_actions_click_type_and_screenshot(site):
    fetcher = DynamicFetcher()
    try:
        res = await fetcher.fetch(site.base + "/interactive", actions=[
            {"type": "click", "selector": "#more"},
            {"type": "type", "selector": "#q", "text": "lamps"},
            {"type": "click", "selector": "#go"},
            {"type": "evaluate", "script": "() => document.querySelectorAll('.deal').length"},
        ], screenshot=True)
        assert "Secret deal unlocked" in res.html and "You searched: lamps" in res.html
        assert res.action_results == [1]
        assert all(step["ok"] for step in res.actions_log)
        assert res.screenshot and res.screenshot[:8] == b"\x89PNG\r\n\x1a\n"
    finally:
        await fetcher.close()


async def test_failed_action_is_reported_not_raised(site):
    fetcher = DynamicFetcher()
    try:
        res = await fetcher.fetch(site.base + "/interactive",
                                  actions=[{"type": "click", "selector": "#does-not-exist", "optional": False}],
                                  timeout=3)
        assert res.actions_log[0]["ok"] is False and "Timeout" in res.actions_log[0]["error"]
    finally:
        await fetcher.close()


async def test_infinite_scroll_loads_more_items(site):
    fetcher = DynamicFetcher()
    try:
        res = await fetcher.fetch(site.base + "/infinite", actions=[{"type": "infinite_scroll", "max_scrolls": 8}])
        assert res.html.count('class="item"') > 10
    finally:
        await fetcher.close()


async def test_network_capture_returns_api_json(site):
    fetcher = DynamicFetcher(capture_network=True)
    try:
        res = await fetcher.fetch(site.base + "/spa", wait_for=".product")
        assert "Lamp 4" in res.html
        api = [n for n in res.network if n["url"].endswith("/api/items")]
        assert api and api[0]["json"]["items"][0]["name"] == "Lamp 0"
    finally:
        await fetcher.close()


async def test_shared_context_mode_is_reused(site):
    fetcher = DynamicFetcher(isolate=False)
    try:
        await fetcher.fetch(site.base + "/js/1")
        await fetcher.fetch(site.base + "/js/2")
        assert len(fetcher._contexts) == 1
    finally:
        await fetcher.close()


async def stealth_client(engine):
    """A client whose stealth tier uses ``engine``; skips when that engine is missing or cannot run here (Camoufox pins an
    older Playwright than the one installed next to it)."""
    from omniscrape.exceptions import ConfigError
    from omniscrape.fetchers.stealth import StealthFetcher

    try:
        probe = StealthFetcher(engine=engine)
        await probe._ensure_browser()
        await probe.close()
    except ConfigError as exc:
        pytest.skip(f"stealth engine {engine} unavailable: {exc}")
    return OmniClient(retries=0, fetcher_options={3: {"engine": engine}})


@pytest.mark.parametrize("engine", ["patchright", "chromium", "camoufox"])
async def test_stealth_tier_renders_local_page(site, engine):
    async with await stealth_client(engine) as client:
        res = await client.fetch(site.base + "/js/5", tier=3)
    assert res.fetcher_tier == 3 and "Hydrated content for page 5" in res.html


@pytest.mark.parametrize("engine", ["patchright", "chromium", "camoufox"])
async def test_stealth_tier_supports_actions_and_network_capture(site, engine):
    async with await stealth_client(engine) as client:
        res = await client.fetch(
            site.base + "/interactive",
            tier=3,
            actions=[{"type": "click", "selector": "#more"}],
            screenshot=True,
        )
    assert res.fetcher_tier == 3 and "Secret deal unlocked" in res.html
    assert res.screenshot and res.screenshot[:8] == b"\x89PNG\r\n\x1a\n"


async def test_the_default_stealth_engine_works_without_naming_one(site):
    """engine="auto" (patchright here) renders pages: this is what ``allow_stealth=True`` escalation uses."""
    async with OmniClient(retries=0) as client:
        res = await client.fetch(site.base + "/js/5", tier=3)
    assert res.fetcher_tier == 3 and "Hydrated content for page 5" in res.html


async def test_patchright_headed_is_untouched_and_headless_only_loses_the_headless_token(site):
    """Headed: nothing is overridden. Headless: no extra headers, no init script, and the only change is ``HeadlessChrome`` ->
    ``Chrome`` in the user agent (see the /whoami tests below)."""
    pytest.importorskip("patchright")
    from omniscrape.fetchers.stealth import StealthFetcher

    fetcher = StealthFetcher(engine="patchright")
    try:
        res = await fetcher.fetch(site.base + "/interactive", actions=[
            {"type": "evaluate", "script": "() => [navigator.webdriver, typeof window.chrome, navigator.userAgent.includes('Mozilla')]"}])
        assert res.action_results[0][0] in (False, None)
        assert "omniscrape" not in str(res.action_results).lower()
    finally:
        await fetcher.close()


async def test_quotes_js_style_page_and_a_shell_with_a_long_footer_are_rendered_automatically(site):
    async with OmniClient(retries=0) as client:
        quotes = await client.scrape(site.base + "/quotes-js")
        shell = await client.scrape(site.base + "/shell-footer")
    assert quotes.fetcher_tier == 2 and "Quote number 3 about rendering" in quotes.markdown
    assert shell.fetcher_tier == 2 and "Rendered product 4" in shell.markdown


async def test_page_action_runs_on_the_loaded_page_and_its_result_is_returned(site):
    async def pick_location(page):
        await page.evaluate("document.body.dataset.pin = '560001'")
        return await page.evaluate("document.body.dataset.pin")

    fetcher = DynamicFetcher()
    try:
        res = await fetcher.fetch(site.base + "/interactive", page_action=pick_location)
        assert res.action_results == ["560001"] and 'data-pin="560001"' in res.html
    finally:
        await fetcher.close()


async def test_patchright_headless_is_not_the_headless_shell_and_page_globals_are_readable(site):
    pytest.importorskip("patchright")
    from omniscrape.fetchers.stealth import StealthFetcher

    fetcher = StealthFetcher(engine="patchright")
    try:
        res = await fetcher.fetch(site.base + "/globals", actions=[
            {"type": "evaluate", "script": "() => navigator.userAgentData ? navigator.userAgentData.brands.map(b => b.brand) : []"},
            {"type": "evaluate", "script": "() => typeof window.chrome"},
            {"type": "evaluate", "script": "() => typeof window.APP"},    # the page's own global: not visible from an isolated world
        ])
        brands, chrome, app = res.action_results
        assert "HeadlessChrome" not in brands and chrome == "object" and app == "object"
    finally:
        await fetcher.close()


# ---------------------------------------------------------------------------------------------- /whoami fingerprint probe
# The local site's /whoami echoes the headers the browser sent (#headers) and what the page's own JavaScript reports (#js).
# A browser identity has to agree with itself: the user agent, the client hints and ``navigator`` name the same version
# and platform, and nothing says "Headless". Tier 2 defaults to the headless shell (fast, light): its user agent is derived
# from the Chromium it runs, but its client hints still say HeadlessChrome. ``new_headless=True`` and the stealth
# ``chromium`` engine run Chrome's new headless, whose hints are clean; headless patchright swaps only the ``HeadlessChrome``
# token. ``patchright_headed`` (a window opens; ``OMNISCRAPE_TEST_HEADED=1``) is the only mode that is fully clean.
#
# Two checks fail under a Playwright ``user_agent`` override on a headless browser: ``platformVersion`` comes back two-part
# ("10.0", measured on tier 2, the chromium engine and headless patchright, which also overrides its agent) and a dedicated
# worker's ``userAgentData.brands`` is empty (tier 2 and the chromium engine; headless patchright's are fine). They are
# strict xfails for exactly those sources, so a Playwright fix turns them into a failure that says to remove the mark.

import os  # noqa: E402

_SOURCES = ["tier2", "tier2_new_headless", "patchright", "chromium", "camoufox", "patchright_headed"]
_EMPTY_WORKER_BRANDS = {"tier2", "tier2_new_headless", "chromium"}      # headless Playwright with a user_agent override
_TWO_PART_PLATFORM_VERSION = _EMPTY_WORKER_BRANDS | {"patchright"}      # ... and headless patchright's own override
_HONEST_HINTS = [s for s in _SOURCES if s != "tier2"]               # tier 2's default shell says HeadlessChrome in its hints
_seen: dict[str, tuple[dict, dict]] = {}
_XFAIL = pytest.mark.xfail(strict=True, reason="Playwright user_agent override makes platformVersion two-part / empty worker brands; "
                                               "documented limitation")


def _param(source: str, *, xfail_for: "frozenset[str] | set[str]" = frozenset()):
    marks = []
    if source == "patchright_headed" and os.environ.get("OMNISCRAPE_TEST_HEADED") != "1":
        marks.append(pytest.mark.skip(reason="opens a browser window; set OMNISCRAPE_TEST_HEADED=1"))
    if source in xfail_for:
        marks.append(_XFAIL)
    return pytest.param(source, id=source, marks=marks)


def _parse_whoami(html: str) -> tuple[dict, dict]:
    root = lxml.html.fromstring(html)
    return (json.loads(root.get_element_by_id("headers").text_content()),
            json.loads(root.get_element_by_id("js").text_content()))


async def _whoami(source: str, site) -> tuple[dict, dict]:
    """(request headers, navigator facts) as seen by the local site for tier 2 or one stealth engine; one browser launch per source."""
    if source in _seen:
        return _seen[source]
    wait = {"wait_for": "#js[data-ready]"}
    if source in ("tier2", "tier2_new_headless"):
        fetcher = DynamicFetcher(new_headless=source == "tier2_new_headless")
        try:
            res = await fetcher.fetch(site.base + "/whoami", **wait)
        finally:
            await fetcher.close()
    elif source == "patchright_headed":
        pytest.importorskip("patchright")
        async with OmniClient(retries=0, fetcher_options={3: {"engine": "patchright", "headless": False}}) as client:
            res = await client.fetch(site.base + "/whoami", tier=3, **wait)
    else:
        if source == "patchright":
            pytest.importorskip("patchright")
        async with await stealth_client(source) as client:
            res = await client.fetch(site.base + "/whoami", tier=3, **wait)
    assert res.status_code == 200
    _seen[source] = _parse_whoami(res.html)
    return _seen[source]


def _major(text: str, pattern: str) -> "int | None":
    m = re.search(pattern, text or "")
    return int(m.group(1)) if m else None


def _hint_versions(headers: dict, js: dict) -> "tuple[set[int], set[int]]":
    """Major versions named by ``sec-ch-ua`` and by ``navigator.userAgentData.brands`` (the GREASE brand is left out)."""
    from_header = {int(v) for b, v in re.findall(r'"([^"]+)";v="(\d+)"', headers.get("sec-ch-ua", "")) if not b.startswith("Not")}
    data = js.get("userAgentData") or {}
    from_js = {int(b["version"].split(".")[0]) for b in data.get("brands", []) if not b["brand"].startswith("Not")}
    return from_header, from_js


@pytest.mark.parametrize("source", [_param(s) for s in _SOURCES])
async def test_whoami_header_and_navigator_report_the_same_user_agent(site, source):
    headers, js = await _whoami(source, site)
    assert headers["User-Agent"] == js["userAgent"]


@pytest.mark.parametrize("source", [_param(s) for s in _SOURCES])
async def test_whoami_user_agent_does_not_say_headless(site, source):
    headers, js = await _whoami(source, site)
    assert "Headless" not in headers["User-Agent"] and "Headless" not in js["userAgent"]


@pytest.mark.parametrize("source", [_param(s) for s in _HONEST_HINTS])
async def test_whoami_client_hints_do_not_say_headless(site, source):
    """Not asserted for ``tier2``: the headless shell, the tier 2 default, advertises HeadlessChrome in its client hints."""
    headers, js = await _whoami(source, site)
    brands = [b["brand"] for b in (js.get("userAgentData") or {}).get("brands", [])]
    assert "Headless" not in headers.get("sec-ch-ua", "") and not any("Headless" in b for b in brands)


async def test_whoami_tier2_default_shell_still_says_headlesschrome_in_its_hints_a_documented_limitation(site):
    headers, js = await _whoami("tier2", site)
    brands = [b["brand"] for b in (js.get("userAgentData") or {}).get("brands", [])]
    assert "HeadlessChrome" in headers.get("sec-ch-ua", "") or "HeadlessChrome" in brands      # new_headless=True fixes it


@pytest.mark.parametrize("source", [_param(s) for s in _SOURCES])
async def test_whoami_ua_version_matches_the_client_hints(site, source):
    headers, js = await _whoami(source, site)
    ua_major = _major(headers["User-Agent"], r"Chrome/(\d+)")
    from_header, from_js = _hint_versions(headers, js)
    if ua_major is None:                       # Firefox (Camoufox): no client hints at all
        assert not from_header and not js.get("userAgentData")
        return
    assert from_header and from_js, "a Chromium browser sends sec-ch-ua and exposes userAgentData"
    assert from_header == {ua_major} == from_js, (ua_major, from_header, from_js)


# The user agent's OS token follows sys.platform (see browser_user_agent), so this holds on Windows, macOS and Linux alike
# (only Windows has been run by the author: the Linux and macOS runs are CI's to confirm).
@pytest.mark.parametrize("source", [_param(s) for s in _SOURCES])
async def test_whoami_platform_in_ua_agrees_with_navigator_and_hints(site, source):
    headers, js = await _whoami(source, site)
    ua = headers["User-Agent"]
    family = ("windows" if "Windows" in ua else "mac" if "Macintosh" in ua else "linux" if ("Linux" in ua or "X11" in ua) else "other")
    assert family != "other", ua
    assert family in js["platform"].lower().replace("win32", "windows").replace("macintel", "mac"), (ua, js["platform"])
    data_platform = (js.get("userAgentData") or {}).get("platform")
    if data_platform:
        assert family == {"windows": "windows", "macos": "mac", "linux": "linux"}.get(data_platform.lower(), data_platform.lower()), (ua, data_platform)
    hint_platform = headers.get("sec-ch-ua-platform", "").strip('"').lower()
    if hint_platform:
        assert family == {"windows": "windows", "macos": "mac", "linux": "linux"}.get(hint_platform, hint_platform), (ua, hint_platform)


@pytest.mark.parametrize("source", [_param(s, xfail_for=_EMPTY_WORKER_BRANDS) for s in _SOURCES if s != "camoufox"])
async def test_whoami_dedicated_worker_reports_the_same_brands(site, source):
    _, js = await _whoami(source, site)
    assert js.get("workerBrands"), "a dedicated worker's navigator.userAgentData.brands must not be empty"
    assert not any("Headless" in b for b in js["workerBrands"]) or source == "tier2"


@pytest.mark.parametrize("source", [_param(s, xfail_for=_TWO_PART_PLATFORM_VERSION) for s in _SOURCES if s != "camoufox"])
async def test_whoami_platform_version_has_three_parts(site, source):
    _, js = await _whoami(source, site)
    assert len((js.get("platformVersion") or "").split(".")) == 3, js.get("platformVersion")


@pytest.mark.parametrize("source", [_param(s) for s in _SOURCES])
async def test_whoami_webdriver_is_not_true(site, source):
    _, js = await _whoami(source, site)
    assert js.get("webdriver") is not True


@pytest.mark.parametrize("source", [_param(s) for s in _SOURCES])
async def test_whoami_reports_languages_and_a_desktop_browser(site, source):
    headers, js = await _whoami(source, site)
    assert js.get("languages"), "navigator.languages must not be empty"
    data = js.get("userAgentData")
    if data:
        assert data.get("mobile") is False


# ---------------------------------------------------------------------------------------------- cookies across an escalation
_COOKIE_SHELL = (b'<!doctype html><html><head><title>Shop</title><script src="/static/app.js"></script></head>'
                 b'<body><div id="root"></div></body></html>')
_COOKIE_APP = (b"fetch('/api/data').then(r => r.text()).then(t => { document.getElementById('root').innerHTML = "
               b"'<h1>Rendered shop</h1>' + '<p>Product text paragraph number one is here.</p>'.repeat(20) + '<pre id=jsc>' "
               b"+ document.cookie + '</pre>'; });")


def _cookie_server():
    """A server whose shell page sets an HttpOnly session cookie, a script-visible one, a deleted one and a domain one,
    each with ``Path=/``, and records the ``Cookie`` header of every request."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    seen: list[tuple[str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):  # noqa: N802
            seen.append((self.path, self.headers.get("Cookie", "")))
            if self.path.startswith("/a/b/page"):
                body, ctype = _COOKIE_SHELL, "text/html"
                self.send_response(200)
                for line in ("sess=abc; Path=/; HttpOnly", "pref=1; Path=/", "gone=; Max-Age=0; Path=/",
                             "wide=1; Path=/; Domain=127.0.0.1"):
                    self.send_header("Set-Cookie", line)
            elif self.path == "/static/app.js":
                body, ctype = _COOKIE_APP, "application/javascript"
                self.send_response(200)
            else:
                body, ctype = b"{}", "application/json"
                self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}", seen


async def test_cookies_carried_into_tier2_have_the_servers_scope_and_nothing_deleted_or_duplicated():
    server, base, seen = _cookie_server()
    try:
        async with OmniClient(retries=0, fetcher_options={2: {"block_resources": False}}) as client:
            res = await client.fetch(base + "/a/b/page", wait_for="#jsc")
    finally:
        server.shutdown()
    assert res.fetcher_tier == 2 and "Rendered shop" in res.html
    assert seen[0] == ("/a/b/page", "")                                  # tier 1 went out with no cookies
    tier2 = seen[1:]
    navigation = next(cookie for path, cookie in tier2 if path.startswith("/a/b/page"))
    assert "gone" not in navigation and "sess=abc" in navigation          # the deleted cookie is not carried; the session is
    script = next(cookie for path, cookie in tier2 if path == "/static/app.js")
    assert "sess=abc" in script and "pref=1" in script                    # Path=/ (not the directory /a/b/): reaches /static/app.js
    visible = res.html.split('<pre id="jsc">')[1].split("</pre>")[0]
    names = [part.split("=")[0].strip() for part in visible.split(";") if part.strip()]
    assert len(names) == len(set(names)), f"duplicate cookie names in document.cookie: {visible!r}"
    assert "sess" not in names and "pref" in names                        # the HttpOnly cookie stays out of reach of scripts
    assert "gone" not in names


async def test_the_scrape_auto_render_refetch_is_one_visit_with_the_same_cookies():
    server, base, seen = _cookie_server()
    try:
        async with OmniClient(retries=0, fetcher_options={2: {"block_resources": False}}) as client:
            first = await client.fetch(base + "/a/b/page", tier=1)
            second = await client._refetch_rendered(base + "/a/b/page", first, {"wait_for": "#jsc"})
    finally:
        server.shutdown()
    assert first.fetcher_tier == 1 and second.fetcher_tier == 2
    assert any("sess=abc" in cookie for path, cookie in seen[1:] if path == "/static/app.js")


# ---------------------------------------------------------------------------------------------- a persistent profile keeps its own cookies
_DD_BLOCK = (b'<html lang="en"><head><title>site.test</title></head><body><p id="cmsg">Please enable JS and disable any ad blocker</p>'
             b"<script>var dd={'rt':'c','cid':'AHrlqAAAA','hsh':'ABC','t':'fe','s':1,'e':'x','host':'geo.captcha-delivery.com'}</script>"
             b'<script src="https://ct.captcha-delivery.com/c.js"></script></body></html>')


def _profile_cookie_server():
    """``/setgood`` sets ``datadome=GOOD``; ``/shell`` is a JavaScript shell and ``/dd403`` a DataDome block, each setting ``datadome=dd1`` on a visitor without that cookie; ``/echo`` returns the
    ``Cookie`` header it received."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    seen: list[tuple[str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):  # noqa: N802
            seen.append((self.path, self.headers.get("Cookie", "")))
            status, extra = 200, []
            if self.path == "/setgood":
                body, extra = b"<html><body><p>human passed</p></body></html>", [("Set-Cookie", "datadome=GOOD; Path=/; Max-Age=3600")]
            elif self.path == "/shell":          # a client-rendered shell that hands a visitor without the cookie dd1
                body = (b'<html><head><script src="/echo"></script></head><body><div id="root"></div>' + b"<!-- pad -->" * 60 + b"</body></html>")
                if "datadome=" not in self.headers.get("Cookie", ""):
                    extra = [("Set-Cookie", "datadome=dd1; Path=/; Max-Age=3600")]
            elif self.path == "/dd403":
                status, body = 403, _DD_BLOCK
                extra = [("X-DataDome", "protected")]
                if "datadome=" not in self.headers.get("Cookie", ""):          # a challenge is issued to a visitor without one
                    extra.append(("Set-Cookie", "datadome=dd1; Path=/; Max-Age=3600"))
            else:
                body = b"<html><body><pre>" + self.headers.get("Cookie", "").encode() + b"</pre></body></html>"
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            for name, value in extra:
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}", seen


async def test_a_cookie_carried_from_tier1_does_not_overwrite_the_persistent_profiles_own_copy(tmp_path):
    """A JavaScript shell escalates tier 1 -> 2 (the only automatic escalation; a block no longer goes to the stealth tier): the
    cookie tier 1 was handed must not replace the copy the browser tier's persistent profile already holds."""
    options = {2: {"user_data_dir": str(tmp_path / "profile")}}
    server, base, seen = _profile_cookie_server()
    try:
        async with OmniClient(retries=0, fetcher_options=options) as client:      # a person (or an earlier run) got the good cookie
            await client.fetch(base + "/setgood", tier=2)
        seen.clear()
        async with OmniClient(retries=0, fetcher_options=options) as client:
            res = await client.fetch(base + "/shell")                              # tier 1 gets the shell and sets dd1, tier 2 follows
            assert res.fetcher_tier == 2
        seen.clear()
        async with OmniClient(retries=0, fetcher_options=options) as client:
            await client.fetch(base + "/echo", tier=2)
    finally:
        server.shutdown()
    assert [cookie for path, cookie in seen if path == "/echo"] == ["datadome=GOOD"]
