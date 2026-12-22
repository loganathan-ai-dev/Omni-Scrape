"""Session state, tracker blocking, the persistent stealth profile, ``record_session`` and the CLI controls (no browser, no network)."""

import asyncio
import json
import os
import sys
import types

import pytest
from click.testing import CliRunner

from omniscrape.cli.main import cli
from omniscrape.exceptions import ConfigError
from omniscrape.fetchers import stealth
from omniscrape.fetchers.state import (
    apply_state_to_persistent,
    capture_state,
    cookies_for_url,
    describe_state,
    load_storage_state,
    playwright_cookies,
    save_context_state,
    state_for_context,
    supports_indexed_db,
    write_state_file,
)
from omniscrape.fetchers.trackers import TRACKER_HOSTS, is_tracker_host, url_is_tracker

NOW = 1_800_000_000.0
SECRET = "s3cr3t-cookie-value-xyz"


def cookie(name="sid", value=SECRET, domain="shop.test", path="/", expires=-1, secure=False, http_only=True):
    return {"name": name, "value": value, "domain": domain, "path": path, "expires": expires, "httpOnly": http_only,
            "secure": secure, "sameSite": "Lax"}


def state_of(*cookies, origins=()):
    return {"cookies": list(cookies), "origins": list(origins)}


# ------------------------------------------------------------------------------------------------ loading and validation
def test_load_reads_a_file_and_a_dict_and_returns_a_private_copy(tmp_path):
    original = state_of(cookie())
    path = tmp_path / "s.json"
    path.write_text(json.dumps(original), encoding="utf-8")
    from_file = load_storage_state(path)
    assert from_file["cookies"][0]["name"] == "sid" and from_file["origins"] == []
    from_dict = load_storage_state(original)
    from_dict["cookies"].clear()
    assert original["cookies"], "the caller's dict is not modified"
    assert load_storage_state(str(path))["cookies"][0]["value"] == SECRET


def test_a_missing_file_says_how_to_record_one(tmp_path):
    with pytest.raises(ConfigError, match=r"does not exist.*omniscrape session"):
        load_storage_state(tmp_path / "nope.json")


@pytest.mark.parametrize("text,message", [
    ("{not json", "not valid JSON"),
    ("[1, 2]", "must be a JSON object"),
    ("{}", "neither 'cookies' nor 'origins'"),
    ('{"cookies": {"a": 1}}', "'cookies' must be a list"),
    ('{"cookies": [], "origins": "x"}', "'origins' must be a list"),
    ('{"cookies": [{"name": "a"}]}', r"cookies\[0\] must be an object"),
    ('{"cookies": [1]}', r"cookies\[0\]"),
    ('{"origins": [{"localStorage": []}]}', r"origins\[0\] must be an object with a string 'origin'"),
    ('{"origins": [{"origin": "https://a.test", "localStorage": 5}]}', "localStorage must be a list"),
    ('{"origins": [{"origin": "https://a.test", "localStorage": [{"name": 1}]}]}', r"localStorage\[0\] must be an object with string"),
    ('{"origins": [{"origin": "https://a.test", "localStorage": ["x"]}]}', r"localStorage\[0\]"),
    ('{"cookies": [{"name": "a", "value": "1", "domain": "a.test", "expires": "never"}]}', "'expires' must be a number"),
    ('{"cookies": [{"name": "a", "value": "1", "domain": "a.test", "expires": true}]}', "'expires' must be a number"),
    ('{"cookies": [{"name": "a", "value": "1", "domain": "a.test", "sameSite": "bogus"}]}', "'sameSite' must be one of"),
    ('{"cookies": [{"name": "a", "value": "1", "domain": "a.test", "path": 5}]}', "'path' must be a string"),
    ('{"cookies": [{"name": "a", "value": "1", "domain": "a.test", "httpOnly": "yes"}]}', "'httpOnly' must be true or false"),
    ('{"cookies": [{"name": "a", "value": "1", "domain": "a.test", "secure": 1}]}', "'secure' must be true or false"),
    ('{"cookies": [{"name": "a", "value": "1", "domain": ""}]}', "non-empty string 'domain'"),
    ('{"cookies": [{"name": "a", "value": "1", "domain": "   "}]}', "non-empty string 'domain'"),
    ('{"cookies": [{"name": "a", "value": "1", "domain": ".com"}]}', "every site under that suffix"),
    ('{"cookies": [{"name": "a", "value": "1", "domain": "."}]}', "every site under that suffix"),
])
def test_a_bad_state_is_a_config_error(tmp_path, text, message):
    path = tmp_path / "bad.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match=message):
        load_storage_state(path)


def test_error_messages_never_contain_cookie_values(tmp_path):
    for bad in ('{"cookies": [{"name": "sid", "value": "' + SECRET + '"}]} trailing',                       # broken JSON with a value
                json.dumps({"cookies": [{"name": "sid", "value": SECRET}], "origins": 5}),
                json.dumps({"cookies": [{"name": "sid", "value": SECRET}]})):                          # missing domain
        path = tmp_path / "leak.json"
        path.write_text(bad, encoding="utf-8")
        with pytest.raises(ConfigError) as caught:
            load_storage_state(path)
        assert SECRET not in str(caught.value) and SECRET not in repr(caught.value)
    with pytest.raises(ConfigError) as caught:
        load_storage_state({"cookies": [{"name": "sid", "value": SECRET}]})
    assert SECRET not in str(caught.value)


def test_a_state_with_a_byte_order_mark_loads(tmp_path):
    path = tmp_path / "bom.json"
    path.write_bytes(b"\xef\xbb\xbf" + json.dumps(state_of(cookie())).encode("utf-8"))       # Notepad / PowerShell write this
    assert load_storage_state(path)["cookies"][0]["name"] == "sid"


def test_a_bad_cookie_shape_never_leaks_its_value_and_valid_optional_fields_pass():
    for field, bad in (("expires", "never"), ("sameSite", "bogus"), ("path", 5), ("secure", "x")):
        with pytest.raises(ConfigError) as caught:
            load_storage_state(state_of({**cookie(), field: bad}))
        assert SECRET not in str(caught.value)
    for same_site in ("Strict", "Lax", "None"):
        load_storage_state(state_of({**cookie(), "sameSite": same_site, "expires": 1.5e9}))
    load_storage_state(state_of({"name": "a", "value": "1", "domain": "localhost"}))           # a dotless host-only domain is fine
    load_storage_state(state_of({"name": "a", "value": "1", "url": "https://a.test/"}))
    load_storage_state({"cookies": [], "origins": [{"origin": "https://a.test", "localStorage": [{"name": "k", "value": ""}]}]})


def test_a_domain_cookie_for_a_bare_suffix_matches_no_site():
    assert cookies_for_url([cookie(domain=".com")], "https://a.example.com/", now=NOW) == {}
    assert cookies_for_url([cookie(domain=".localhost")], "https://a.localhost/", now=NOW) == {}
    assert cookies_for_url([cookie(domain="localhost")], "http://localhost:8000/", now=NOW) == {"sid": SECRET}      # exact host-only
    assert cookies_for_url([cookie(domain=".localhost")], "http://localhost/", now=NOW) == {"sid": SECRET}


def test_describe_state_reports_counts_only():
    text = describe_state(state_of(cookie(), cookie("b"), origins=[{"origin": "https://a.test", "localStorage": [{"name": "k", "value": SECRET}]}]))
    assert text == "2 cookies, 1 origin with stored data" and SECRET not in text


# ------------------------------------------------------------------------------------------------ tier-1 cookie selection
@pytest.mark.parametrize("domain,url,sent", [
    (".shop.test", "https://shop.test/a", True),                 # a domain cookie matches its own host ...
    (".shop.test", "https://www.shop.test/a", True),             # ... and every subdomain
    (".shop.test", "https://a.b.shop.test/", True),
    (".shop.test", "https://notshop.test/", False),              # a dot boundary, not a substring
    (".shop.test", "https://shop.test.evil.example/", False),
    ("shop.test", "https://shop.test/a", True),                  # host-only: that exact host only
    ("shop.test", "https://www.shop.test/a", False),
    ("www.shop.test", "https://shop.test/", False),
    (".www.shop.test", "https://shop.test/", False),             # a subdomain cookie is not sent up to the parent
    ("127.0.0.1", "http://127.0.0.1:8000/x", True),
    (".127.0.0.1", "http://127.0.0.1/x", True),
    ("127.0.0.1", "http://127.0.0.2/x", False),
    ("SHOP.TEST", "https://shop.test/", True),                   # case-insensitive
])
def test_tier1_cookies_follow_the_domain_rules(domain, url, sent):
    assert (cookies_for_url([cookie(domain=domain)], url, now=NOW) == {"sid": SECRET}) is sent


@pytest.mark.parametrize("path,url,sent", [
    ("/", "https://shop.test/anything", True),
    ("/account", "https://shop.test/account", True),
    ("/account", "https://shop.test/account/orders", True),
    ("/account", "https://shop.test/accounts", False),           # a prefix only on a "/" boundary
    ("/account/", "https://shop.test/account/orders", True),
    ("/account", "https://shop.test/", False),
    ("/a/b", "https://shop.test/a", False),
    ("/", "https://shop.test", True),                            # an empty request path is "/"
])
def test_tier1_cookies_follow_the_path_rules(path, url, sent):
    assert (cookies_for_url([cookie(path=path)], url, now=NOW) == {"sid": SECRET}) is sent


def test_secure_cookies_go_over_https_only():
    secure = [cookie(secure=True)]
    assert cookies_for_url(secure, "https://shop.test/", now=NOW) == {"sid": SECRET}
    assert cookies_for_url(secure, "http://shop.test/", now=NOW) == {}
    assert cookies_for_url([cookie(secure=False)], "http://shop.test/", now=NOW) == {"sid": SECRET}


def test_expired_cookies_are_dropped_and_session_cookies_are_kept():
    assert cookies_for_url([cookie(expires=NOW - 1)], "https://shop.test/", now=NOW) == {}
    assert cookies_for_url([cookie(expires=NOW)], "https://shop.test/", now=NOW) == {}
    assert cookies_for_url([cookie(expires=NOW + 60)], "https://shop.test/", now=NOW) == {"sid": SECRET}
    for session in (-1, 0, None):
        assert cookies_for_url([cookie(expires=session)], "https://shop.test/", now=NOW) == {"sid": SECRET}


def test_the_most_specific_cookie_wins_a_name_clash_and_junk_is_skipped():
    jar = [cookie(value="root", path="/"), cookie(value="deep", path="/shop/cart"), cookie("other", "x", domain="elsewhere.test"),
           {"name": "", "value": "v", "domain": "shop.test"}, {"name": "n", "value": 5, "domain": "shop.test"}]
    assert cookies_for_url(jar, "https://shop.test/shop/cart/items", now=NOW) == {"sid": "deep"}
    assert cookies_for_url(jar, "https://shop.test/", now=NOW) == {"sid": "root"}
    assert cookies_for_url(jar, "not a url", now=NOW) == {}


def test_a_cookie_with_only_a_url_is_host_only_for_it():
    jar = [{"name": "a", "value": "1", "url": "https://shop.test/app/page"}]
    assert cookies_for_url(jar, "https://shop.test/app/x", now=NOW) == {"a": "1"}
    assert cookies_for_url(jar, "https://www.shop.test/app/x", now=NOW) == {}


# ------------------------------------------------------------------------------------------------ browser-side helpers
def test_playwright_cookies_drop_expired_ones_and_unknown_keys():
    out = playwright_cookies(state_of(cookie(expires=NOW - 5), {**cookie("b"), "partitionKey": "p", "extra": 1}), now=NOW)
    assert [c["name"] for c in out] == ["b"] and "extra" not in out[0] and "partitionKey" not in out[0]


def test_indexeddb_is_left_out_for_a_playwright_that_does_not_know_it():
    state = state_of(origins=[{"origin": "https://a.test", "localStorage": [], "indexedDB": [{"name": "db"}]}])
    assert state_for_context(state, indexed_db=True) is state
    stripped = state_for_context(state, indexed_db=False)
    assert "indexedDB" not in stripped["origins"][0] and "indexedDB" in state["origins"][0]


def test_supports_indexed_db_is_read_from_the_signature():
    class New:
        class BrowserContext:
            async def storage_state(self, *, path=None, indexed_db=None): ...

    class Old:
        class BrowserContext:
            async def storage_state(self, *, path=None): ...

    assert supports_indexed_db(New) is True and supports_indexed_db(Old) is False and supports_indexed_db(object()) is False


async def test_capture_state_asks_for_indexeddb_when_supported_and_falls_back_when_not():
    calls = []

    class New:
        async def storage_state(self, *, indexed_db=None, path=None):
            calls.append(indexed_db)
            return {"cookies": [], "origins": []}

    class Old:
        async def storage_state(self, *, path=None):
            calls.append("old")
            return {"cookies": [], "origins": []}

    class Lying:                                  # advertises the flag but rejects it
        async def storage_state(self, *args, indexed_db=None, **kw):
            if indexed_db:
                raise TypeError("unexpected keyword argument 'indexed_db'")
            calls.append("lying")
            return {"cookies": [], "origins": []}

    for context in (New(), Old(), Lying()):
        assert await capture_state(context) == {"cookies": [], "origins": []}
    assert calls == [True, "old", "lying"]


async def test_a_persistent_profile_gets_the_cookies_but_warns_about_localstorage(caplog):
    added = []

    class Context:
        async def cookies(self):
            return []

        async def add_cookies(self, cookies):
            added.append(cookies)

    state = state_of(cookie(), cookie("old", expires=1), origins=[{"origin": "https://a.test", "localStorage": [{"name": "k", "value": SECRET}]}])
    await apply_state_to_persistent(Context(), state)
    assert [c["name"] for c in added[0]] == ["sid"]
    assert "localStorage" in caplog.text and "persistent" in caplog.text and SECRET not in caplog.text


async def test_a_persistent_profile_keeps_the_cookies_it_already_holds_the_state_only_seeds():
    added = []

    class Context:
        async def cookies(self):                       # run 1 left a newer sid in the profile (the site rotated it)
            return [{"name": "sid", "value": "NEWER", "domain": ".shop.test", "path": "/"}]

        async def add_cookies(self, cookies):
            added.append(cookies)

    state = state_of(cookie("sid", "OLD", domain="shop.test"), cookie("pin", "560001"), cookie("sid", "other-path", path="/a"))
    await apply_state_to_persistent(Context(), state)
    assert sorted((c["name"], c["path"]) for c in added[0]) == [("pin", "/"), ("sid", "/a")]     # same name+domain+path is skipped
    assert all(c["value"] != "OLD" for c in added[0])


async def test_a_persistent_profile_with_every_cookie_already_held_adds_nothing():
    class Context:
        async def cookies(self):
            return [{"name": "sid", "value": "NEWER", "domain": "shop.test", "path": "/"}]

        async def add_cookies(self, cookies):
            raise AssertionError("nothing is left to add")

    await apply_state_to_persistent(Context(), state_of(cookie("sid", "OLD")))


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_the_state_file_is_written_owner_only_even_over_an_existing_loose_file(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps(state_of()), encoding="utf-8")      # an earlier valid state: a file that is not one is refused
    path.chmod(0o666)
    write_state_file(path, state_of(cookie()))
    assert (path.stat().st_mode & 0o777) == 0o600
    fresh = write_state_file(tmp_path / "deep" / "dir" / "new.json", state_of())
    assert (fresh.stat().st_mode & 0o777) == 0o600 and json.loads(fresh.read_text(encoding="utf-8"))["cookies"] == []


def test_the_state_file_round_trips_and_creates_missing_folders(tmp_path):
    target = write_state_file(tmp_path / "a" / "b.json", state_of(cookie()))
    assert load_storage_state(target)["cookies"][0]["value"] == SECRET


async def test_save_context_state_writes_what_the_context_reports(tmp_path):
    class Context:
        async def storage_state(self, *, indexed_db=None):
            return state_of(cookie())

    saved = await save_context_state(Context(), tmp_path / "ctx.json")
    assert json.loads(saved.read_text(encoding="utf-8"))["cookies"][0]["name"] == "sid"


# ------------------------------------------------------------------------------------------------ tracker list
BOT_DEFENCE_HOSTS = [
    "client.px-cloud.net", "captcha.px-cdn.net", "collector-pxabc.px-cloud.net", "perimeterx.net", "sensor.perimeterx.net",
    "js.datadome.co", "api-js.datadome.co", "geo.captcha-delivery.com", "ct.captcha-delivery.com",
    "www.google.com", "www.recaptcha.net", "www.gstatic.com", "hcaptcha.com", "js.hcaptcha.com", "newassets.hcaptcha.com",
    "challenges.cloudflare.com", "cdn-cgi.cloudflare.com", "ips.kasada.io", "kasada.io", "awswaf.com",
    "a.token.awswaf.com", "challenge.awswaf.com", "ak-bmsc.akamai.net", "akamaihd.net", "bm.akamai.com",
    "api.geetest.com", "static.geetest.com", "client-api.arkoselabs.com", "funcaptcha.com", "api.funcaptcha.com",
    "iframe.incapsula.com", "imperva.com", "www.imperva.com", "turnstile.cloudflare.com", "recaptcha.google.com",
]
BOT_DEFENCE_WORDS = ("perimeterx", "px-cdn", "px-cloud", "pxchk", "datadome", "captcha", "recaptcha", "gstatic", "hcaptcha",
                     "cloudflare", "kasada", "awswaf", "akamai", "geetest", "arkose", "funcaptcha", "incapsula", "imperva",
                     "turnstile", "challenge")


def test_no_bot_defence_or_captcha_host_is_in_the_tracker_list():
    for host in TRACKER_HOSTS:
        assert not any(word in host for word in BOT_DEFENCE_WORDS), host
    for host in BOT_DEFENCE_HOSTS:
        assert not is_tracker_host(host), host
    assert not url_is_tracker("https://www.google.com/recaptcha/api.js")
    assert not url_is_tracker("https://www.gstatic.com/recaptcha/releases/x/recaptcha__en.js")


def test_tracker_hosts_match_on_a_dot_boundary():
    assert is_tracker_host("google-analytics.com") and is_tracker_host("ssl.google-analytics.com")
    assert is_tracker_host("www.googletagmanager.com") and is_tracker_host("WWW.GoogleTagManager.com.")
    assert not is_tracker_host("notgoogle-analytics.com") and not is_tracker_host("google-analytics.com.evil.example")
    assert not is_tracker_host("") and not is_tracker_host(None) and not is_tracker_host("localhost")
    assert is_tracker_host("bat.bing.com") and not is_tracker_host("www.bing.com")      # a specific host, not all of bing


def test_the_tracker_list_covers_the_named_vendors():
    for host in ("www.google-analytics.com", "www.googletagmanager.com", "securepubads.g.doubleclick.net",
                 "pagead2.googlesyndication.com", "connect.facebook.net", "static.hotjar.com", "cdn.segment.com",
                 "api.mixpanel.com", "www.clarity.ms", "static.criteo.net", "cdn.taboola.com", "widgets.outbrain.com",
                 "cdn.amplitude.com", "edge.fullstory.com", "cdn.heapanalytics.com", "pixel.quantserve.com",
                 "sb.scorecardresearch.com", "x.demdex.net", "stats.g.omtrdc.net", "cdn.optimizely.com", "js.hs-analytics.net"):
        assert is_tracker_host(host), host
    assert 40 <= len(TRACKER_HOSTS) <= 70


def test_url_is_tracker_ignores_hostless_urls():
    assert url_is_tracker("https://www.google-analytics.com/analytics.js") and not url_is_tracker("data:text/javascript,1")
    assert not url_is_tracker("about:blank") and not url_is_tracker("http://[bad")


async def test_the_request_filter_aborts_trackers_and_resources_and_lets_everything_else_through():
    from omniscrape.fetchers.browser import install_request_filter

    class Frame:
        def __init__(self, parent=None):
            self.parent_frame = parent

    class Request:
        def __init__(self, url, resource_type="script", navigation=False, main=True):
            self.url, self.resource_type, self._nav = url, resource_type, navigation
            self.frame = Frame(None if main else Frame())

        def is_navigation_request(self):
            return self._nav

    class Route:
        def __init__(self, request):
            self.request, self.outcome = request, None

        async def abort(self):
            self.outcome = "abort"

        async def fallback(self):
            self.outcome = "fallback"

    async def run(handler_flags, request):
        installed = []

        class Context:
            async def route(self, pattern, handler):
                installed.append(handler)

        await install_request_filter(Context(), **handler_flags)
        if not installed:
            return "no route"
        route = Route(request)
        await installed[0](route)
        return route.outcome

    both = {"block_resources": True, "block_trackers": True}
    assert await run({"block_resources": False, "block_trackers": False}, Request("https://a.test/x.js")) == "no route"
    assert await run(both, Request("https://www.google-analytics.com/analytics.js")) == "abort"
    assert await run(both, Request("https://a.test/pic.png", "image")) == "abort"
    assert await run(both, Request("https://a.test/app.js")) == "fallback"
    assert await run({"block_resources": True, "block_trackers": False}, Request("https://www.google-analytics.com/a.js")) == "fallback"
    assert await run({"block_resources": False, "block_trackers": True}, Request("https://a.test/pic.png", "image")) == "fallback"
    # a tracker's own page, asked for as the top-level navigation, is the caller's choice; its iframes are blocked
    assert await run(both, Request("https://www.google-analytics.com/", "document", navigation=True)) == "fallback"
    assert await run(both, Request("https://www.google-analytics.com/", "document", navigation=True, main=False)) == "abort"


# ------------------------------------------------------------------------------------------------ DynamicFetcher with a spy Playwright
class FakeContext:
    def __init__(self, spy, persistent=False):
        self.spy, self.persistent = spy, persistent

    async def close(self):
        return None

    async def route(self, *a, **k):
        self.spy.routes += 1

    async def cookies(self):
        return []

    async def add_cookies(self, cookies):
        self.spy.added.append(cookies)

    async def add_init_script(self, script):
        self.spy.scripts.append(script)

    async def storage_state(self, **kw):
        self.spy.state_calls.append(kw)
        return state_of(cookie())


class FakePlaywright:
    def __init__(self):
        self.contexts, self.persistent, self.added, self.routes, self.state_calls, self.stopped = [], [], [], 0, [], 0
        self.scripts: list[str] = []
        spy = self

        class Browser:
            version = "160.0.8195.19"

            async def new_browser_cdp_session(self):
                class Session:
                    async def send(self, method):
                        return {"userAgent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 HeadlessChrome/160.0.0.0 Safari/537.36"}

                    async def detach(self):
                        return None

                return Session()

            async def new_context(self, **kw):
                spy.contexts.append(kw)
                return FakeContext(spy)

            async def close(self):
                return None

        class Chromium:
            @staticmethod
            async def launch(**kw):
                return Browser()

            @staticmethod
            async def launch_persistent_context(path, **kw):
                spy.persistent.append((path, kw))
                return FakeContext(spy, persistent=True)

        self.chromium = Chromium()

    async def stop(self):
        self.stopped += 1


def fake_playwright(monkeypatch, module="playwright.async_api"):
    import omniscrape.fetchers.base as base

    spy = FakePlaywright()

    class Starter:
        async def start(self):
            return spy

    if module == "playwright.async_api":
        import playwright.async_api as pw

        monkeypatch.setattr(pw, "async_playwright", lambda: Starter())
    else:
        fake = types.ModuleType(module)
        fake.async_playwright = lambda: Starter()
        monkeypatch.setitem(sys.modules, module.split(".")[0], types.ModuleType(module.split(".")[0]))
        monkeypatch.setitem(sys.modules, module, fake)
    monkeypatch.setattr(base, "playwright_supports_new_headless", lambda: True)
    return spy


async def test_tier2_hands_the_state_to_every_new_context(monkeypatch, tmp_path):
    from omniscrape.fetchers.browser import DynamicFetcher

    spy = fake_playwright(monkeypatch)
    path = tmp_path / "s.json"
    path.write_text(json.dumps(state_of(cookie(), origins=[{"origin": "https://a.test", "localStorage": [], "indexedDB": []}])), encoding="utf-8")
    fetcher = DynamicFetcher(storage_state=path)
    await fetcher._init_browser()
    await fetcher._new_context(None, None)
    await fetcher._new_context(None, None)
    assert [c["storage_state"]["cookies"][0]["name"] for c in spy.contexts] == ["sid", "sid"]
    plain = DynamicFetcher()
    await plain._init_browser()
    await plain._new_context(None, None)
    assert "storage_state" not in spy.contexts[-1]


async def test_tier2_persistent_profile_applies_only_the_cookies(monkeypatch, tmp_path):
    from omniscrape.fetchers.browser import DynamicFetcher

    spy = fake_playwright(monkeypatch)
    fetcher = DynamicFetcher(user_data_dir=str(tmp_path / "p"), storage_state=state_of(cookie()))
    await fetcher._init_browser()
    assert "storage_state" not in spy.persistent[0][1]            # launch_persistent_context takes none
    assert [c["name"] for c in spy.added[0]] == ["sid"]
    assert (await fetcher.save_state(tmp_path / "out.json")).endswith("out.json")
    assert spy.state_calls and (tmp_path / "out.json").exists()


class TargetClosedError(Exception):
    """Playwright's error for a browser that went away at launch: a profile folder held by another browser does this."""


async def test_a_second_fetcher_on_one_profile_folder_is_refused_early_and_released_on_close(monkeypatch, tmp_path):
    from omniscrape.fetchers.browser import DynamicFetcher

    installed(monkeypatch)
    spy = fake_playwright(monkeypatch)
    first = DynamicFetcher(user_data_dir=str(tmp_path / "p"))
    await first._init_browser()
    second = DynamicFetcher(user_data_dir=str(tmp_path / "p" / ".." / "p"))
    with pytest.raises(ConfigError, match=r"user_data_dir .* already open in another fetcher"):
        await second._init_browser()
    assert len(spy.persistent) == 1 and spy.stopped == 1                   # the second launch never reached the browser
    stealthy = stealth.StealthFetcher(engine="chromium", user_data_dir=tmp_path / "p")
    with pytest.raises(ConfigError, match="already open in another fetcher"):
        await stealthy._ensure_browser()
    await first.close()
    await second._init_browser()                                           # freed by close(): now it may have the folder
    await second.close()


async def test_a_persistent_launch_that_fails_like_a_held_profile_names_user_data_dir(monkeypatch, tmp_path):
    from omniscrape.fetchers.browser import DynamicFetcher

    installed(monkeypatch)
    spy = fake_playwright(monkeypatch)

    async def held(path, **kw):
        raise TargetClosedError("BrowserType.launch_persistent_context: Target page, context or browser has been closed")

    spy.chromium.launch_persistent_context = held
    fetcher = DynamicFetcher(user_data_dir=str(tmp_path / "p"))
    with pytest.raises(ConfigError, match=r"user_data_dir .* in use by another browser"):
        await fetcher._init_browser()
    stealthy = stealth.StealthFetcher(engine="chromium", user_data_dir=tmp_path / "q")
    with pytest.raises(ConfigError, match=r"user_data_dir .* in use by another browser"):
        await stealthy._ensure_browser()
    # a failed launch released its claim: the same folder can be tried again (here it works)
    async def free(path, **kw):
        return FakeContext(spy, persistent=True)

    spy.chromium.launch_persistent_context = free
    await DynamicFetcher(user_data_dir=str(tmp_path / "p"))._init_browser()
    retry = stealth.StealthFetcher(engine="chromium", user_data_dir=tmp_path / "q")
    await retry._ensure_browser()
    await retry.close()


async def test_a_failed_launch_for_another_reason_is_not_reworded(monkeypatch, tmp_path):
    from omniscrape.fetchers.browser import DynamicFetcher

    installed(monkeypatch)
    spy = fake_playwright(monkeypatch)

    async def broken(path, **kw):
        raise RuntimeError("some other launch failure")

    spy.chromium.launch_persistent_context = broken
    with pytest.raises(RuntimeError, match="some other launch failure"):
        await DynamicFetcher(user_data_dir=str(tmp_path / "p"))._init_browser()


async def test_tier2_save_state_without_a_surviving_context_is_a_clear_config_error(monkeypatch, tmp_path):
    from omniscrape.fetchers.browser import DynamicFetcher

    fake_playwright(monkeypatch)
    isolated = DynamicFetcher()
    with pytest.raises(ConfigError, match="isolate=True"):
        await isolated.save_state(tmp_path / "x.json")
    shared = DynamicFetcher(isolate=False)
    with pytest.raises(ConfigError, match="fetch a page first"):
        await shared.save_state(tmp_path / "x.json")
    await shared._init_browser()
    context, owned = await shared._context_for(None, None)
    assert owned is False
    await shared.save_state(tmp_path / "y.json")
    assert (tmp_path / "y.json").exists() and not (tmp_path / "x.json").exists()
    await shared.close()
    assert shared._last_shared is None


def test_a_bad_storage_state_fails_at_construction():
    from omniscrape.fetchers.browser import DynamicFetcher
    from omniscrape.fetchers.stealth import StealthFetcher

    with pytest.raises(ConfigError):
        DynamicFetcher(storage_state="definitely-not-here.json")
    with pytest.raises(ConfigError):
        StealthFetcher(engine="chromium", storage_state={"cookies": "x"})


async def test_tier2_block_trackers_installs_a_route_only_when_asked(monkeypatch):
    from omniscrape.fetchers.browser import DynamicFetcher

    spy = fake_playwright(monkeypatch)
    for kw, routes in (({"block_resources": False}, 0), ({"block_resources": False, "block_trackers": True}, 1),
                       ({"block_resources": True}, 1), ({}, 1)):
        spy.routes = 0
        fetcher = DynamicFetcher(**kw)
        await fetcher._init_browser()
        await fetcher._new_context(None, None)
        assert spy.routes == routes, kw


# ------------------------------------------------------------------------------------------------ StealthFetcher persistent profile
def installed(monkeypatch, **modules):
    monkeypatch.setattr(stealth, "_have", lambda name: modules.get(name, False))


def test_a_persistent_profile_is_not_supported_by_camoufox(monkeypatch, tmp_path):
    installed(monkeypatch, camoucat=True)
    with pytest.raises(ConfigError, match="not supported by the Camoufox engine"):
        stealth.StealthFetcher(engine="camoufox", user_data_dir=tmp_path)
    auto = stealth.StealthFetcher(engine="auto", user_data_dir=tmp_path)           # auto would have picked camoufox
    assert auto.engine == "chromium"


@pytest.mark.parametrize("headless,channel,expect_channel,expect_ua,viewport", [
    (True, None, "chromium", "Chrome/", False),
    (False, None, None, None, True),
    (True, "chrome", "chrome", "Chrome/", False),
])
async def test_patchright_persistent_profile_follows_the_fresh_context_identity_rules(monkeypatch, tmp_path, headless, channel,
                                                                                      expect_channel, expect_ua, viewport):
    installed(monkeypatch, patchright=True)
    spy = fake_playwright(monkeypatch, "patchright.async_api")
    probes = []

    class Browser:
        version = "156.0.0.0"

        async def new_browser_cdp_session(self):
            class S:
                async def send(self, m):
                    return {"userAgent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) HeadlessChrome/156.0.0.0 Safari/537.36"}

                async def detach(self):
                    return None
            return S()

        async def close(self):
            probes.append("closed")

    async def launch(**kw):
        probes.append(kw)
        return Browser()

    spy.chromium.launch = launch
    fetcher = stealth.StealthFetcher(engine="patchright", headless=headless, channel=channel, user_data_dir=tmp_path / "prof")
    await fetcher._ensure_browser()
    path, kw = spy.persistent[0]
    assert path == str(tmp_path / "prof") and kw["headless"] is headless and kw["channel"] == expect_channel
    assert "args" not in kw and "extra_http_headers" not in kw and ("no_viewport" in kw) is viewport      # patchright: left alone
    if expect_ua:
        assert "HeadlessChrome" not in kw["user_agent"] and expect_ua in kw["user_agent"] and probes[-1] == "closed"
    else:
        assert "user_agent" not in kw and probes == []                 # headed: no probe, no override
    assert fetcher._persistent is not None and fetcher._browser is None and fetcher._launched()
    await fetcher.close()
    assert fetcher._persistent is None and spy.stopped == 1


async def test_the_persistent_chromium_engine_gets_args_init_script_state_cookies_and_routes(monkeypatch, tmp_path):
    installed(monkeypatch)
    spy = fake_playwright(monkeypatch)
    fetcher = stealth.StealthFetcher(engine="chromium", user_data_dir=tmp_path / "p", block_trackers=True,
                                     storage_state=state_of(cookie()))
    await fetcher._ensure_browser()
    path, kw = spy.persistent[0]
    assert "--disable-blink-features=AutomationControlled" in kw["args"] and kw["channel"] == "chromium"
    assert kw["user_agent"] and "HeadlessChrome" not in kw["user_agent"] and kw["screen"]["width"] >= 1920
    assert len(spy.scripts) == 1 and spy.routes == 1 and [c["name"] for c in spy.added[0]] == ["sid"]
    await fetcher.close()


async def test_a_failed_persistent_launch_closes_everything_and_publishes_nothing(monkeypatch, tmp_path):
    installed(monkeypatch)
    spy = fake_playwright(monkeypatch)
    closed = []

    async def add_cookies(self, cookies):
        raise RuntimeError("boom")

    async def close(self):
        closed.append(1)

    monkeypatch.setattr(FakeContext, "add_cookies", add_cookies)
    monkeypatch.setattr(FakeContext, "close", close)
    fetcher = stealth.StealthFetcher(engine="chromium", user_data_dir=tmp_path / "p", storage_state=state_of(cookie()))
    with pytest.raises(RuntimeError, match="boom"):
        await fetcher._ensure_browser()
    assert closed == [1] and spy.stopped == 1
    assert fetcher._persistent is None and fetcher._browser is None and fetcher._playwright is None and not fetcher._launched()


async def test_stealth_save_state_needs_a_persistent_profile(monkeypatch, tmp_path):
    installed(monkeypatch)
    with pytest.raises(ConfigError, match="user_data_dir"):
        await stealth.StealthFetcher(engine="chromium").save_state(tmp_path / "x.json")
    spy = fake_playwright(monkeypatch)
    fetcher = stealth.StealthFetcher(engine="chromium", user_data_dir=tmp_path / "p")
    await fetcher._ensure_browser()
    saved = await fetcher.save_state(tmp_path / "s.json")
    assert saved.endswith("s.json") and spy.state_calls == [{}]          # this fake has no indexed_db flag (old Playwright)
    await fetcher.close()


async def test_stealth_fresh_contexts_receive_the_state(monkeypatch):
    installed(monkeypatch)
    spy = fake_playwright(monkeypatch)
    seen = {}

    async def fake_run(context, page, url, **kw):
        raise RuntimeError("stop here")

    class Ctx(FakeContext):
        async def new_page(self):
            return object()

    async def new_context(**kw):
        seen.update(kw)
        return Ctx(spy)

    monkeypatch.setattr(stealth, "run_playwright_fetch", fake_run)
    fetcher = stealth.StealthFetcher(engine="chromium", storage_state=state_of(cookie()), block_trackers=True)
    await fetcher._ensure_browser()
    fetcher._browser.new_context = new_context
    with pytest.raises(Exception, match="stop here"):
        await fetcher.fetch("https://s.test/")
    assert seen["storage_state"]["cookies"][0]["name"] == "sid" and spy.routes == 1


# ------------------------------------------------------------------------------------------------ OmniClient(state=...)
def _spy_fetcher(tier, calls, html="<html><body>ok</body></html>"):
    from omniscrape.fetchers.base import BaseFetcher
    from omniscrape.models import FetchResult

    class Spy(BaseFetcher):
        async def fetch(self, url, **kw):
            calls.append({"tier": tier, "url": url, **kw})
            return FetchResult(url=url, status_code=200, html=html, fetcher_tier=tier)

        async def close(self):
            return None

    Spy.tier = tier
    return Spy()


async def test_the_client_hands_the_http_tier_the_matching_state_cookies_whole():
    from omniscrape.client import OmniClient

    calls = []
    state = state_of(cookie("sid", "from-state"), cookie("pin", "560001"), cookie("other", "x", domain="elsewhere.test"),
                     cookie("tls", "y", secure=True), cookie("acct", "z", path="/account"))
    client = OmniClient(retries=0, state=state)
    client._fetchers["http"] = _spy_fetcher(1, calls)
    await client.fetch("http://shop.test/page", tier=1)
    await client.fetch("https://shop.test/account/x", tier=1, cookies={"sid": "mine"})
    # whole cookie dicts (scope and flags intact) in ``state_cookies``: tier 1 builds a jar from them, so host-only, path and
    # Secure still apply on every redirect hop; elsewhere.test, Secure-over-http and the /account path are filtered out here
    assert [c["name"] for c in calls[0]["state_cookies"]] == ["sid", "pin"] and "cookies" not in calls[0]
    assert {c["name"]: c for c in calls[0]["state_cookies"]}["sid"]["domain"] == "shop.test"
    assert sorted(c["name"] for c in calls[1]["state_cookies"]) == ["acct", "pin", "sid", "tls"]
    assert calls[1]["cookies"] == {"sid": "mine"}                       # the caller's own cookies stay a separate, winning argument


async def test_other_http_style_tiers_still_get_a_plain_cookie_dict():
    from omniscrape.client import OmniClient

    calls = []
    client = OmniClient(retries=0, state=state_of(cookie("sid", "from-state"), cookie("pin", "560001")))
    client._fetchers["httpx"] = _spy_fetcher(1, calls)
    await client.fetch("http://shop.test/page", tier="httpx")
    await client.fetch("http://shop.test/page", tier="httpx", cookies={"sid": "mine"})
    assert calls[0]["cookies"] == {"sid": "from-state", "pin": "560001"} and "state_cookies" not in calls[0]
    assert calls[1]["cookies"] == {"sid": "mine", "pin": "560001"}      # the caller wins a name clash


async def test_the_client_without_a_state_does_not_touch_the_cookie_arguments():
    from omniscrape.client import OmniClient

    calls = []
    client = OmniClient(retries=0)
    client._fetchers["http"] = _spy_fetcher(1, calls)
    await client.fetch("http://shop.test/page", tier=1)
    assert "cookies" not in calls[0] and "state_cookies" not in calls[0] and client._state is None


async def test_state_cookies_are_not_added_a_second_time_for_the_browser_tiers():
    from omniscrape.client import OmniClient

    calls = []
    client = OmniClient(retries=0, state=state_of(cookie("sid", "from-state")))
    client._fetchers["browser"] = _spy_fetcher(2, calls)
    client._fetchers["stealth"] = _spy_fetcher(3, calls)
    await client.fetch("http://shop.test/page", tier=2)
    await client.fetch("http://shop.test/page", tier=3)
    assert all("cookies" not in c and "state_cookies" not in c for c in calls)         # the browser tiers load the state into their contexts


async def test_the_client_passes_the_state_to_the_browser_fetchers_without_overriding_an_explicit_one(monkeypatch):
    import omniscrape.client as client_module
    from omniscrape.client import OmniClient

    made = []
    monkeypatch.setattr(client_module, "create_fetcher", lambda name, **options: made.append((name, options)) or _spy_fetcher(1, []))
    state = state_of(cookie())
    client = OmniClient(state=state, fetcher_options={3: {"engine": "chromium", "storage_state": {"cookies": [], "origins": []}}})
    for ref in (1, 2, 3):
        await client.get_fetcher(ref)
    options = dict(made)
    assert "storage_state" not in options["http"]
    assert options["browser"]["storage_state"]["cookies"][0]["name"] == "sid"
    assert options["stealth"]["storage_state"] == {"cookies": [], "origins": []} and options["stealth"]["engine"] == "chromium"


def test_the_client_reads_and_validates_the_state_once_at_construction(tmp_path):
    from omniscrape.client import OmniClient

    path = tmp_path / "s.json"
    path.write_text(json.dumps(state_of(cookie())), encoding="utf-8")
    client = OmniClient(state=path)
    path.unlink()
    assert client._state["cookies"][0]["name"] == "sid"                  # read once: the file is not needed again
    with pytest.raises(ConfigError, match="does not exist"):
        OmniClient(state=tmp_path / "gone.json")


async def test_module_level_fetch_passes_state_and_fetcher_options_to_the_client(monkeypatch):
    import omniscrape
    import omniscrape.client as client_module

    seen = {}

    class FakeClient:
        def __init__(self, **kw):
            seen.update(kw)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

        async def fetch(self, url, **kw):
            return "fetched"

    monkeypatch.setattr(client_module, "OmniClient", FakeClient)
    assert await omniscrape.fetch("https://s.test/", state="s.json", fetcher_options={3: {"engine": "chromium"}}) == "fetched"
    assert seen["state"] == "s.json" and seen["fetcher_options"] == {3: {"engine": "chromium"}}


def test_the_mcp_tools_take_no_file_path_parameters():
    pytest.importorskip("mcp")
    import inspect

    from omniscrape.mcp import server

    source = inspect.getsource(server)
    assert "storage_state" not in source and "state_path" not in source and "user_data_dir" not in source


# ------------------------------------------------------------------------------------------------ record_session (fake driver)
class SessionDriver:
    """A fake Playwright for ``record_session``: records what was launched and saved, lets a test close the browser."""

    def __init__(self, goto_error=None):
        self.launch, self.context_kwargs, self.pages, self.saved, self.closed, self.stopped = {}, {}, [], 0, 0, 0
        self.goto_error, self.handlers = goto_error, {}
        self.open_pages, self.page_handlers, self.context_handlers = [], {}, {}
        spy = self

        class Page:
            async def goto(self, url, **kw):
                spy.pages.append((url, kw))
                if spy.goto_error:
                    raise spy.goto_error

            def on(self, event, handler):
                spy.page_handlers.setdefault(event, []).append(handler)

        class Context:
            @property
            def pages(self):
                return spy.open_pages

            def on(self, event, handler):
                spy.context_handlers.setdefault(event, []).append(handler)

            async def new_page(self):
                page = Page()
                spy.open_pages.append(page)
                return page

            async def storage_state(self, **kw):
                spy.saved += 1
                return state_of(cookie())

        class Browser:
            async def new_context(self, **kw):
                spy.context_kwargs = kw
                return Context()

            def on(self, event, handler):
                spy.handlers[event] = handler

            async def close(self):
                spy.closed += 1

        class Chromium:
            @staticmethod
            async def launch(**kw):
                spy.launch = kw
                return Browser()

        self.chromium = Chromium()

    async def stop(self):
        self.stopped += 1


@pytest.fixture
def session_driver(monkeypatch):
    holder = {}

    def make(module="playwright.async_api", **kw):
        spy = SessionDriver(**kw)

        class Starter:
            async def start(self):
                return spy

        fake = types.ModuleType(module)
        fake.async_playwright = lambda: Starter()
        monkeypatch.setitem(sys.modules, module.split(".")[0], types.ModuleType(module.split(".")[0]))
        monkeypatch.setitem(sys.modules, module, fake)
        holder["spy"] = spy
        return spy

    return make


async def test_record_session_opens_a_headed_browser_waits_for_the_person_then_saves(session_driver, monkeypatch, tmp_path):
    from omniscrape import session

    monkeypatch.setattr(session, "_have", lambda name: name == "patchright")
    spy = session_driver("patchright.async_api")
    order = []

    async def person():
        order.append(("wait", spy.saved))

    saved = await session.record_session("https://shop.test/login", tmp_path / "state.json", wait=person)
    assert order == [("wait", 0)]                                           # saved only after the person was done
    assert spy.launch == {"headless": False, "channel": None}              # patchright: nothing else, and headed
    assert spy.context_kwargs == {"no_viewport": True}
    assert spy.pages[0][0] == "https://shop.test/login" and spy.saved == 1 and spy.closed == 1 and spy.stopped == 1
    assert json.loads(saved.read_text(encoding="utf-8"))["cookies"][0]["name"] == "sid"


async def test_record_session_auto_falls_back_to_plain_chromium_and_takes_a_channel_and_a_sync_wait(session_driver, monkeypatch, tmp_path):
    from omniscrape import session

    monkeypatch.setattr(session, "_have", lambda name: False)
    spy = session_driver("playwright.async_api")
    waited = []
    await session.record_session("https://shop.test/", tmp_path / "s.json", channel="chrome", wait=lambda: waited.append(1))
    assert waited == [1] and spy.launch["channel"] == "chrome" and spy.launch["headless"] is False
    assert spy.launch["args"] == ["--disable-blink-features=AutomationControlled"]
    assert "--no-sandbox" not in spy.launch["args"]            # a window where a person types a password keeps Chromium's sandbox


async def test_record_session_headless_keeps_the_default_viewport(session_driver, monkeypatch, tmp_path):
    from omniscrape import session

    monkeypatch.setattr(session, "_have", lambda name: False)
    spy = session_driver()
    await session.record_session("https://shop.test/", tmp_path / "s.json", headless=True, wait=lambda: None)
    assert spy.launch["headless"] is True and spy.context_kwargs == {}


async def test_record_session_survives_a_failed_first_load_and_still_waits(session_driver, monkeypatch, tmp_path, caplog):
    from omniscrape import session

    monkeypatch.setattr(session, "_have", lambda name: False)
    session_driver(goto_error=RuntimeError("net::ERR_NAME_NOT_RESOLVED"))
    waited = []
    await session.record_session("https://typo.test/", tmp_path / "s.json", wait=lambda: waited.append(1))
    assert waited == [1] and "could not load" in caplog.text


async def test_record_session_writes_nothing_when_the_wait_fails_and_still_closes_the_browser(session_driver, monkeypatch, tmp_path):
    from omniscrape import session

    monkeypatch.setattr(session, "_have", lambda name: False)
    spy = session_driver()

    def person():
        raise ConfigError("no terminal")

    with pytest.raises(ConfigError, match="no terminal"):
        await session.record_session("https://shop.test/", tmp_path / "s.json", wait=person)
    assert not (tmp_path / "s.json").exists() and spy.saved == 0 and spy.closed == 1 and spy.stopped == 1


async def test_record_session_reports_a_browser_closed_before_the_person_finished(session_driver, monkeypatch, tmp_path):
    from omniscrape import session

    monkeypatch.setattr(session, "_have", lambda name: False)
    spy = session_driver()

    async def person():
        spy.handlers["disconnected"](None)               # the window was closed
        await asyncio.sleep(10)

    with pytest.raises(ConfigError, match="closed before the session was saved"):
        await session.record_session("https://shop.test/", tmp_path / "s.json", wait=person)
    assert spy.saved == 0 and not (tmp_path / "s.json").exists()


async def test_record_session_treats_closing_the_last_window_as_a_cancel(session_driver, monkeypatch, tmp_path):
    from omniscrape import session

    monkeypatch.setattr(session, "_have", lambda name: False)
    spy = session_driver()

    async def person():
        spy.open_pages.clear()                          # the person closed the window: the browser process lives on
        for handler in spy.page_handlers["close"]:
            handler(None)
        await asyncio.sleep(10)

    with pytest.raises(ConfigError, match="closed before the session was saved"):
        await session.record_session("https://shop.test/", tmp_path / "s.json", wait=person)
    assert spy.saved == 0 and not (tmp_path / "s.json").exists() and spy.closed == 1


async def test_record_session_keeps_waiting_while_another_window_is_open(session_driver, monkeypatch, tmp_path):
    from omniscrape import session

    monkeypatch.setattr(session, "_have", lambda name: False)
    spy = session_driver()

    async def person():
        popup = types.SimpleNamespace(on=lambda event, handler: spy.page_handlers.setdefault(event, []).append(handler))
        spy.open_pages.append(popup)                    # a login pop-up opens ...
        for handler in spy.context_handlers["page"]:
            handler(popup)
        spy.open_pages.pop(0)                           # ... and the first window closes: one page is left
        for handler in spy.page_handlers["close"]:
            handler(None)
        await asyncio.sleep(0)

    await session.record_session("https://shop.test/", tmp_path / "s.json", wait=person)
    assert spy.saved == 1 and (tmp_path / "s.json").exists()


async def test_record_session_cancels_when_the_last_page_of_a_popup_chain_closes(session_driver, monkeypatch, tmp_path):
    from omniscrape import session

    monkeypatch.setattr(session, "_have", lambda name: False)
    spy = session_driver()

    async def person():
        popup = types.SimpleNamespace(on=lambda event, handler: spy.page_handlers.setdefault(event, []).append(handler))
        spy.open_pages.append(popup)
        for handler in spy.context_handlers["page"]:
            handler(popup)
        spy.open_pages.clear()                          # both closed; the pop-up's own close handler fires last
        for handler in spy.page_handlers["close"]:
            handler(None)
        await asyncio.sleep(10)

    with pytest.raises(ConfigError, match="closed before the session was saved"):
        await session.record_session("https://shop.test/", tmp_path / "s.json", wait=person)
    assert spy.saved == 0


async def test_record_session_refuses_a_bad_target_before_it_opens_a_browser(session_driver, monkeypatch, tmp_path):
    from omniscrape import session

    monkeypatch.setattr(session, "_have", lambda name: False)
    spy = session_driver()
    precious = tmp_path / "pyproject.toml"
    precious.write_text("[project]\nname = 'x'\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="not a session state"):
        await session.record_session("https://shop.test/", precious, wait=lambda: None)
    assert spy.launch == {} and spy.pages == []                     # nothing was opened: a login is not lost at save time
    assert precious.read_text(encoding="utf-8").startswith("[project]")


async def test_record_session_maps_a_missing_channel_to_a_config_error(monkeypatch, tmp_path):
    from omniscrape import session

    monkeypatch.setattr(session, "_have", lambda name: False)

    class Driver:
        class chromium:  # noqa: N801
            @staticmethod
            async def launch(**kw):
                raise RuntimeError("BrowserType.launch: Chromium distribution 'chrome' is not found at C:\\x\\chrome.exe\n"
                                   "Run \"npx playwright install chrome\"")

        async def stop(self):
            return None

    class Starter:
        async def start(self):
            return Driver()

    fake = types.ModuleType("playwright.async_api")
    fake.async_playwright = lambda: Starter()
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.async_api", fake)
    with pytest.raises(ConfigError, match=r"channel 'chrome' is not installed.*leave --channel out") as caught:
        await session.record_session("https://shop.test/", tmp_path / "s.json", channel="chrome", wait=lambda: None)
    assert "npx" not in str(caught.value)


async def test_record_session_names_the_missing_browser_install_command(monkeypatch, tmp_path):
    from omniscrape import session

    monkeypatch.setattr(session, "_have", lambda name: False)

    class Driver:
        class chromium:  # noqa: N801
            @staticmethod
            async def launch(**kw):
                raise RuntimeError("BrowserType.launch: Executable doesn't exist at /x/chrome")

        stopped = 0

        async def stop(self):
            Driver.stopped += 1

    class Starter:
        async def start(self):
            return Driver()

    fake = types.ModuleType("playwright.async_api")
    fake.async_playwright = lambda: Starter()
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.async_api", fake)
    with pytest.raises(ConfigError, match="playwright install chromium"):
        await session.record_session("https://shop.test/", tmp_path / "s.json", wait=lambda: None)
    assert Driver.stopped == 1


async def test_record_session_validates_its_engine(monkeypatch, tmp_path):
    from omniscrape import session

    with pytest.raises(ConfigError, match="unknown session engine"):
        await session.record_session("https://s.test/", tmp_path / "s.json", engine="camoufox", wait=lambda: None)
    monkeypatch.setattr(session, "_have", lambda name: False)
    with pytest.raises(ConfigError, match=r"omni-scraper\[stealth\]"):
        await session.record_session("https://s.test/", tmp_path / "s.json", engine="patchright", wait=lambda: None)


async def test_the_default_wait_prompts_on_stderr_and_refuses_a_closed_stdin(monkeypatch, capsys):
    import io

    from omniscrape import session

    monkeypatch.setattr(sys, "stdin", io.StringIO("\n"))
    await session.wait_for_enter()
    captured = capsys.readouterr()
    assert "press Enter" in captured.err and captured.out == ""         # the prompt never goes to stdout
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    with pytest.raises(ConfigError, match="no terminal"):
        await session.wait_for_enter()


def test_record_session_is_exported():
    import omniscrape

    assert "record_session" in omniscrape.__all__ and "record_session" in omniscrape._LAZY_IMPORTS
    assert callable(omniscrape.record_session)


# ------------------------------------------------------------------------------------------------ CLI
def test_the_session_command_saves_warns_on_stderr_and_keeps_stdout_clean(monkeypatch, tmp_path):
    import omniscrape.session as session

    target = tmp_path / "state.json"
    seen = {}

    async def fake_record(url, path, **kw):
        seen.update(url=url, path=path, **kw)
        return write_state_file(path, state_of(cookie()))

    monkeypatch.setattr(session, "record_session", fake_record)
    result = _separate_streams_runner().invoke(
        cli, ["session", "https://shop.test/", "--save", str(target), "--engine", "chromium", "--channel", "chrome"])
    assert result.exit_code == 0, result.output
    assert seen["url"] == "https://shop.test/" and seen["engine"] == "chromium" and seen["channel"] == "chrome"
    assert result.stdout == "" and "login cookies" in result.stderr and "Do not commit" in result.stderr
    assert SECRET not in result.stderr and "1 cookie" in result.stderr


def _separate_streams_runner():
    try:
        return CliRunner(mix_stderr=False)         # click < 8.2
    except TypeError:
        return CliRunner()                         # click >= 8.2 always keeps stdout and stderr apart


def test_the_session_command_requires_save_and_a_known_engine():
    runner = CliRunner()
    assert runner.invoke(cli, ["session", "https://s.test/"]).exit_code == 2
    assert runner.invoke(cli, ["session", "https://s.test/", "--save", "x.json", "--engine", "camoufox"]).exit_code == 2


def test_the_session_command_reports_errors_without_a_traceback(monkeypatch, tmp_path):
    import omniscrape.session as session

    async def failing(url, path, **kw):
        raise ConfigError("the browser was closed before the session was saved; nothing was written")

    monkeypatch.setattr(session, "record_session", failing)
    result = CliRunner().invoke(cli, ["session", "https://s.test/", "--save", str(tmp_path / "x.json")])
    assert result.exit_code == 1 and "closed before the session was saved" in result.output and "Traceback" not in result.output


def test_fetch_options_route_engine_headed_and_state():
    from omniscrape.cli.main import _fetch_options

    base = _fetch_options(None, False, None, (), 30.0, None)
    assert "state" not in base and "fetcher_options" not in base
    opts = _fetch_options(None, True, None, (), 30.0, None, None, None, "patchright", True, "s.json")
    assert opts["state"] == "s.json"
    assert opts["fetcher_options"] == {2: {"headless": False}, 3: {"headless": False, "engine": "patchright"}}
    assert _fetch_options(None, True, None, (), 30.0, None, None, None, "camoufox", False, None)["fetcher_options"] == {3: {"engine": "camoufox"}}
    assert "fetcher_options" not in _fetch_options(None, True, None, (), 30.0, None, None, None, "auto", False, None)


def test_get_passes_the_new_options_through_to_scrape(monkeypatch):
    import omniscrape

    seen = {}

    async def fake_scrape(url, **kw):
        seen.update(kw)
        raise RuntimeError("stop")

    monkeypatch.setattr(omniscrape, "scrape", fake_scrape)
    CliRunner().invoke(cli, ["get", "https://s.test/", "--state", "s.json", "--engine", "chromium", "--headed", "--stealth"])
    assert seen["state"] == "s.json" and "allow_stealth" not in seen          # --stealth is a deprecated no-op
    assert seen["fetcher_options"] == {2: {"headless": False}, 3: {"headless": False, "engine": "chromium"}}


def test_error_messages_keep_square_brackets_that_look_like_markup(monkeypatch):
    """``pip install "omni-scraper[stealth]"`` printed as ``pip install "omni-scraper"``: Rich read ``[stealth]`` as a tag."""
    import omniscrape.session as session

    async def failing(url, path, **kw):
        raise ConfigError('needs patchright: pip install "omni-scraper[stealth]" && patchright install chromium [bold]x[/bold]')

    monkeypatch.setattr(session, "record_session", failing)
    result = CliRunner().invoke(cli, ["session", "https://s.test/", "--save", "x.json"])
    assert result.exit_code == 1
    assert 'pip install "omni-scraper[stealth]" && patchright install chromium [bold]x[/bold]' in " ".join(result.output.split())


def test_engine_without_tier_3_warns_on_stderr(capsys):
    from omniscrape.cli.main import _fetch_options

    _fetch_options(None, False, None, (), 30.0, None, None, None, "patchright", False, None)
    assert "--engine patchright only applies to the stealth tier" in capsys.readouterr().err
    _fetch_options(None, True, None, (), 30.0, None, None, None, "patchright", False, None)       # --stealth no longer enables it
    err = capsys.readouterr().err
    assert "--engine patchright only applies to the stealth tier" in err and "--stealth is deprecated" in err
    _fetch_options(3, False, None, (), 30.0, None, None, None, "patchright", False, None)
    assert capsys.readouterr().err == ""
    _fetch_options(None, False, None, (), 30.0, None)                       # no --engine: nothing to say
    assert capsys.readouterr().err == ""


def test_get_with_a_missing_state_file_is_a_clean_error(tmp_path):
    result = CliRunner().invoke(cli, ["get", "http://127.0.0.1:9/", "--state", str(tmp_path / "missing.json")])
    assert result.exit_code == 1 and "does not exist" in result.output and "Traceback" not in result.output


def test_the_new_options_are_listed_in_the_help_of_get_extract_and_schema_generate():
    runner = CliRunner()
    for command in (["get"], ["extract"], ["schema", "generate"]):
        text = runner.invoke(cli, [*command, "--help"]).output
        assert "--engine" in text and "--headed" in text and "--state" in text, command
