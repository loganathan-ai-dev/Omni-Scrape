"""Reusable sessions, the persistent stealth profile and tracker blocking, against local servers (no internet).

``/login`` sets a session cookie (``sid``, HttpOnly, one hour) and a location cookie (``pin``); ``/account`` echoes the
``Cookie`` header it received. A state saved from a browser that visited ``/login`` must make ``/account`` say "logged in" for
every tier. Marked ``browser`` (needs Playwright's Chromium; the stealth tests need patchright).
"""

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from omniscrape.client import OmniClient
from omniscrape.exceptions import ConfigError
from omniscrape.fetchers.browser import DynamicFetcher

pytestmark = pytest.mark.browser

_BODY = ("<!doctype html><html><head><title>{title}</title></head><body><h1>{title}</h1>"
         "<p>This page has enough plain text for the extractor to call it a complete page, and no scripts at all.</p>"
         "<pre id='cookie'>{cookie}</pre></body></html>")


def _session_server():
    """``(server, base_url, seen)``; ``seen`` lists ``(path, Cookie header)`` of every request."""
    seen: list[tuple[str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):  # noqa: N802
            cookie = self.headers.get("Cookie", "")
            seen.append((self.path, cookie))
            if self.path.startswith("/login"):
                body = _BODY.format(title="Login", cookie="").encode()
                self.send_response(200)
                self.send_header("Set-Cookie", "sid=s3cr3t-token; Path=/; HttpOnly; Max-Age=3600")
                self.send_header("Set-Cookie", "pin=560001; Path=/; Max-Age=3600")
            elif self.path.startswith("/account"):
                state = "logged in" if "sid=s3cr3t-token" in cookie else "anonymous"
                body = _BODY.format(title=f"Account: {state}", cookie=cookie).encode()
                self.send_response(200)
            elif self.path.startswith("/shell"):
                body = (b'<!doctype html><html><head><title>Shop</title><script src="/app.js"></script></head>'
                        b'<body><div id="root"></div></body></html>')
                self.send_response(200)
            elif self.path == "/app.js":
                body = (b"fetch('/api/me').then(r => r.json()).then(j => { document.getElementById('root').innerHTML = "
                        b"'<h1>Rendered ' + (j.cookie.includes('sid=s3cr3t-token') ? 'logged in' : 'anonymous') + '</h1>' + "
                        b"'<p>Product text paragraph number one is here.</p>'.repeat(20); });")
                self.send_response(200)
                self.send_header("Content-Type", "application/javascript")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            elif self.path == "/api/me":
                body = json.dumps({"cookie": cookie}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            else:
                body = b"{}"
                self.send_response(404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}", seen


@pytest.fixture
def login_site():
    server, base, seen = _session_server()
    try:
        yield base, seen
    finally:
        server.shutdown()
        server.server_close()


async def _record(base, path, **kw):
    """The real ``record_session`` against a real (headless) browser; the person is a function that does nothing."""
    from omniscrape.session import record_session

    calls = []

    async def person():
        calls.append(1)                  # "the person logs in here": /login already set the cookies

    saved = await record_session(base + "/login", path, headless=True, engine="chromium", wait=person, **kw)
    assert calls == [1]
    return saved


@pytest.fixture
async def saved_state(login_site, tmp_path):
    base, _ = login_site
    path = tmp_path / "state.json"
    await _record(base, path)
    return path


async def test_record_session_saves_the_cookies_a_browser_received(login_site, tmp_path):
    base, _ = login_site
    path = tmp_path / "nested" / "state.json"
    saved = await _record(base, path)
    data = json.loads(saved.read_text(encoding="utf-8"))
    cookies = {c["name"]: c for c in data["cookies"]}
    assert cookies["sid"]["value"] == "s3cr3t-token" and cookies["sid"]["httpOnly"] is True
    assert cookies["pin"]["value"] == "560001" and cookies["sid"]["expires"] > 0
    assert "origins" in data


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
async def test_the_saved_session_file_is_owner_only(login_site, tmp_path):
    base, _ = login_site
    existing = tmp_path / "loose.json"
    existing.write_text('{"cookies": [], "origins": []}', encoding="utf-8")      # an earlier valid state
    existing.chmod(0o644)
    await _record(base, existing)
    assert (existing.stat().st_mode & 0o777) == 0o600


async def test_record_session_does_not_save_when_the_wait_fails(login_site, tmp_path):
    from omniscrape.session import record_session

    base, _ = login_site
    path = tmp_path / "never.json"

    async def person():
        raise RuntimeError("the person gave up")          # a failed wait propagates and nothing is written

    with pytest.raises(RuntimeError, match="gave up"):
        await record_session(base + "/login", path, headless=True, engine="chromium", wait=person)
    assert not path.exists()


async def test_closing_the_window_cancels_the_recording_and_saves_nothing(login_site, tmp_path, monkeypatch):
    """The person closes the only window while the prompt still waits for Enter: the browser process stays alive, so only the
    page's ``close`` event says so. (Playwright's ``window.close()`` is ignored for a page it opened itself, so the test closes
    the page through Playwright: the same event a closed window raises. The real headed window was closed with WM_CLOSE by hand.)"""
    import asyncio

    from playwright.async_api import Page

    from omniscrape.session import record_session

    base, _ = login_site
    path = tmp_path / "never.json"
    original = Page.goto

    async def goto_then_close_the_window(self, *args, **kwargs):
        response = await original(self, *args, **kwargs)
        asyncio.get_running_loop().call_later(0.5, lambda: asyncio.ensure_future(self.close()))
        return response

    monkeypatch.setattr(Page, "goto", goto_then_close_the_window)
    finished = []

    async def person():
        await asyncio.sleep(20)                           # still "logging in" when the window goes away
        finished.append(1)

    with pytest.raises(ConfigError, match="closed before the session was saved"):
        await record_session(base + "/login", path, headless=True, engine="chromium", wait=person)
    assert not path.exists() and finished == []           # cancelled at once, not after the wait ran out


async def test_record_session_refuses_a_file_that_is_not_a_session_before_opening_a_browser(login_site, tmp_path):
    from omniscrape.session import record_session

    base, seen = login_site
    precious = tmp_path / "pyproject.toml"
    precious.write_text("[project]\nname = 'x'\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="not a session state"):
        await record_session(base + "/login", precious, headless=True, engine="chromium", wait=lambda: None)
    assert seen == [] and precious.read_text(encoding="utf-8").startswith("[project]")      # no browser, no request


async def test_a_persistent_profile_keeps_a_newer_cookie_over_the_state_it_was_seeded_from(login_site, tmp_path):
    """Run 1 seeds the profile from the state; the site then rotates ``sid`` inside the profile. Run 2 loads the same state
    again: the profile's newer ``sid`` must survive (it used to be overwritten by the state's older copy)."""
    from omniscrape.fetchers.stealth import StealthFetcher

    base, seen = login_site
    import time

    host = base.split("//")[1].split(":")[0]
    later = time.time() + 3600               # a persistent cookie: Chromium does not write session cookies to the profile
    state = {"cookies": [{"name": "sid", "value": "s3cr3t-token", "domain": host, "path": "/", "expires": later,
                          "httpOnly": True, "secure": False, "sameSite": "Lax"}], "origins": []}
    profile = tmp_path / "profile"
    first = StealthFetcher(engine="chromium", user_data_dir=profile, storage_state=state)
    try:
        await first.fetch(base + "/account")
        context = first._persistent
        await context.add_cookies([{"name": "sid", "value": "NEWER", "domain": host, "path": "/", "expires": later + 60}])  # a rotation
    finally:
        await first.close()
    second = StealthFetcher(engine="chromium", user_data_dir=profile, storage_state=state)
    try:
        seen.clear()
        res = await second.fetch(base + "/account")
    finally:
        await second.close()
    assert "sid=NEWER" in res.html and "s3cr3t-token" not in res.html and "sid=NEWER" in seen[-1][1]


async def test_tier1_sends_only_the_matching_cookies_from_the_state(login_site, saved_state):
    base, seen = login_site
    async with OmniClient(retries=0, state=saved_state) as client:
        res = await client.fetch(base + "/account", tier=1)
    assert res.fetcher_tier == 1 and "Account: logged in" in res.html
    assert "pin=560001" in seen[-1][1]


async def test_tier1_without_a_state_is_anonymous(login_site):
    base, _ = login_site
    async with OmniClient(retries=0) as client:
        res = await client.fetch(base + "/account", tier=1)
    assert "Account: anonymous" in res.html


async def test_tier2_loads_the_state_into_its_contexts(login_site, saved_state):
    base, _ = login_site
    async with OmniClient(retries=0, state=saved_state) as client:
        res = await client.fetch(base + "/account", tier=2)
    assert res.fetcher_tier == 2 and "Account: logged in" in res.html


async def test_dynamic_fetcher_storage_state_accepts_a_path_and_a_dict(login_site, saved_state):
    base, _ = login_site
    for source in (str(saved_state), json.loads(saved_state.read_text(encoding="utf-8"))):
        fetcher = DynamicFetcher(storage_state=source)
        try:
            res = await fetcher.fetch(base + "/account")
        finally:
            await fetcher.close()
        assert "Account: logged in" in res.html


async def test_a_state_survives_an_escalation_from_tier_1_to_tier_2_without_duplicate_cookies(login_site, saved_state):
    """The shell page is fetched by tier 1 (with the matching saved cookies), then rendered by tier 2 (which loaded the state
    into its context): the cookie carry must not duplicate or re-scope the saved cookies."""
    base, seen = login_site
    async with OmniClient(retries=0, state=saved_state, fetcher_options={2: {"block_resources": False}}) as client:
        res = await client.fetch(base + "/shell")
    assert res.fetcher_tier == 2 and "Rendered logged in" in res.html
    assert [c for path, c in seen if path == "/shell"][0].count("sid=") == 1           # tier 1 sent it once
    api = [c for path, c in seen if path == "/api/me"][0]
    names = [part.split("=")[0].strip() for part in api.split(";") if part.strip()]
    assert len(names) == len(set(names)) and "sid" in names, api


async def test_save_state_from_a_shared_context_round_trips_to_a_later_run(login_site, tmp_path):
    base, _ = login_site
    fetcher = DynamicFetcher(isolate=False)
    try:
        await fetcher.fetch(base + "/login")
        saved = await fetcher.save_state(tmp_path / "shared.json")
    finally:
        await fetcher.close()
    assert {c["name"] for c in json.loads(open(saved, encoding="utf-8").read())["cookies"]} == {"sid", "pin"}
    async with OmniClient(retries=0, state=saved) as client:
        assert "logged in" in (await client.fetch(base + "/account", tier=1)).html
        assert "logged in" in (await client.fetch(base + "/account", tier=2)).html


async def test_save_state_with_isolated_contexts_explains_why_there_is_nothing_to_save(login_site, tmp_path):
    base, _ = login_site
    fetcher = DynamicFetcher()
    try:
        await fetcher.fetch(base + "/login")
        with pytest.raises(ConfigError, match="isolate"):
            await fetcher.save_state(tmp_path / "x.json")
    finally:
        await fetcher.close()
    assert not (tmp_path / "x.json").exists()


async def test_a_missing_state_file_is_a_config_error_before_any_request(tmp_path):
    with pytest.raises(ConfigError, match="does not exist"):
        OmniClient(state=tmp_path / "missing.json")
    with pytest.raises(ConfigError, match="does not exist"):
        DynamicFetcher(storage_state=tmp_path / "missing.json")


# ---------------------------------------------------------------------------------------------- persistent stealth profile
def _need_patchright():
    pytest.importorskip("patchright")


@pytest.mark.parametrize("engine", ["patchright", "chromium"])
async def test_a_persistent_stealth_profile_keeps_cookies_between_runs(login_site, tmp_path, engine):
    from omniscrape.fetchers.stealth import StealthFetcher

    if engine == "patchright":
        _need_patchright()
    base, _ = login_site
    profile = tmp_path / "profile"
    first = StealthFetcher(engine=engine, user_data_dir=profile)
    try:
        res = await first.fetch(base + "/account")
        assert "anonymous" in res.html
        await first.fetch(base + "/login")
        assert first._persistent is not None and first._browser is None
    finally:
        await first.close()
    second = StealthFetcher(engine=engine, user_data_dir=profile)
    try:
        res = await second.fetch(base + "/account")
    finally:
        await second.close()
    assert "Account: logged in" in res.html


async def test_a_persistent_stealth_profile_saves_its_state_and_loads_state_cookies(login_site, tmp_path):
    from omniscrape.fetchers.stealth import StealthFetcher

    base, _ = login_site
    fetcher = StealthFetcher(engine="chromium", user_data_dir=tmp_path / "p1")
    try:
        await fetcher.fetch(base + "/login")
        saved = await fetcher.save_state(tmp_path / "from-profile.json")
    finally:
        await fetcher.close()
    other = StealthFetcher(engine="chromium", user_data_dir=tmp_path / "p2", storage_state=saved)
    try:
        res = await other.fetch(base + "/account")
    finally:
        await other.close()
    assert "Account: logged in" in res.html


async def test_stealth_fresh_contexts_load_storage_state_and_cannot_save(login_site, saved_state, tmp_path):
    from omniscrape.fetchers.stealth import StealthFetcher

    base, _ = login_site
    fetcher = StealthFetcher(engine="chromium", storage_state=saved_state)
    try:
        res = await fetcher.fetch(base + "/account")
        with pytest.raises(ConfigError, match="user_data_dir"):
            await fetcher.save_state(tmp_path / "x.json")
    finally:
        await fetcher.close()
    assert "Account: logged in" in res.html


async def test_a_persistent_stealth_profile_runs_headless_with_the_clean_user_agent(site, tmp_path):
    """Same identity rules as a fresh context: no ``HeadlessChrome`` in the headless user agent or client hints."""
    import lxml.html

    from omniscrape.fetchers.stealth import StealthFetcher

    _need_patchright()
    fetcher = StealthFetcher(engine="patchright", user_data_dir=tmp_path / "ident")
    try:
        res = await fetcher.fetch(site.base + "/whoami", wait_for="#js[data-ready]")
    finally:
        await fetcher.close()
    root = lxml.html.fromstring(res.html)
    headers = json.loads(root.get_element_by_id("headers").text_content())
    js = json.loads(root.get_element_by_id("js").text_content())
    assert "Headless" not in headers["User-Agent"] and headers["User-Agent"] == js["userAgent"]
    assert "Headless" not in headers.get("sec-ch-ua", "")


# ---------------------------------------------------------------------------------------------- tracker blocking
_TRACKER_HOSTS = ("www.googletagmanager.com", "www.google-analytics.com")


class _Spied(DynamicFetcher):
    """A tier-2 fetcher that records every request each context makes, and answers tracker hosts locally when they are not
    blocked (so the test never needs the internet). The spy route is registered first, so the fetcher's own filter runs
    ahead of it: a blocked request never reaches the spy."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.attempted: list[str] = []
        self.failed: list[str] = []
        self.reached: list[str] = []

    async def _install_blocking(self, context):
        async def spy(route):
            host = route.request.url.split("/")[2]
            if host in _TRACKER_HOSTS:
                self.reached.append(host)
                await route.fulfill(status=200, content_type="application/javascript", body="/* stub */")
            else:
                await route.fallback()

        await context.route("**/*", spy)
        context.on("request", lambda r: self.attempted.append(r.url.split("/")[2]))
        context.on("requestfailed", lambda r: self.failed.append(r.url.split("/")[2]))
        await super()._install_blocking(context)


async def test_block_trackers_aborts_listed_hosts_and_the_page_still_loads(site):
    fetcher = _Spied(block_trackers=True)
    try:
        res = await fetcher.fetch(site.base + "/tracker-ref")
    finally:
        await fetcher.close()
    assert res.status_code == 200 and "Tracker reference" in res.html
    assert set(_TRACKER_HOSTS) <= set(fetcher.attempted)          # the page asked for them
    assert set(_TRACKER_HOSTS) <= set(fetcher.failed)             # and every one was aborted
    assert fetcher.reached == []                                 # nothing got through to the spy


async def test_without_block_trackers_the_same_requests_are_made(site):
    fetcher = _Spied()
    try:
        res = await fetcher.fetch(site.base + "/tracker-ref")
    finally:
        await fetcher.close()
    assert "Tracker reference" in res.html
    assert set(_TRACKER_HOSTS) <= set(fetcher.attempted) and set(fetcher.reached) == set(_TRACKER_HOSTS)
    assert not (set(_TRACKER_HOSTS) & set(fetcher.failed))


async def test_block_trackers_does_not_break_resource_blocking(site):
    fetcher = _Spied(block_trackers=True, block_resources=True)
    try:
        res = await fetcher.fetch(site.base + "/tracker-ref")
    finally:
        await fetcher.close()
    assert "Tracker reference" in res.html and set(_TRACKER_HOSTS) <= set(fetcher.failed)


async def test_stealth_block_trackers_aborts_listed_hosts(site):
    from omniscrape.fetchers.stealth import StealthFetcher

    attempted, failed = [], []

    class Spied(StealthFetcher):
        async def _install_routes(self, context):
            async def spy(route):
                if route.request.url.split("/")[2] in _TRACKER_HOSTS:
                    await route.fulfill(status=200, content_type="application/javascript", body="/* stub */")
                else:
                    await route.fallback()

            await context.route("**/*", spy)
            context.on("request", lambda r: attempted.append(r.url.split("/")[2]))
            context.on("requestfailed", lambda r: failed.append(r.url.split("/")[2]))
            await super()._install_routes(context)

    fetcher = Spied(engine="chromium", block_trackers=True)
    try:
        res = await fetcher.fetch(site.base + "/tracker-ref")
    finally:
        await fetcher.close()
    assert "Tracker reference" in res.html
    assert set(_TRACKER_HOSTS) <= set(attempted) and set(_TRACKER_HOSTS) <= set(failed)
