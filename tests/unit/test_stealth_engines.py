"""Stealth tier engines: patchright first, Camoufox with the Windows certificate fix, plain Chromium as the fallback."""

import sys
import types

import pytest

from omniscrape.exceptions import ConfigError, NetworkError
from omniscrape.fetchers import stealth
from omniscrape.fetchers.stealth import FIREFOX_PREFS, StealthFetcher, resolve_engine


def installed(monkeypatch, **modules):
    monkeypatch.setattr(stealth, "_have", lambda name: modules.get(name, False))


def test_auto_prefers_patchright_then_camoufox_then_plain_chromium(monkeypatch):
    installed(monkeypatch, patchright=True, camoucat=True)
    assert resolve_engine("auto") == "patchright"
    installed(monkeypatch, camoucat=True)
    assert resolve_engine("auto") == "camoufox"
    installed(monkeypatch, camoufox=True)
    assert resolve_engine("auto") == "camoufox"
    installed(monkeypatch)
    assert resolve_engine("auto") == "chromium" and resolve_engine("chromium") == "chromium"


def test_naming_an_engine_that_is_not_installed_says_which_extra_to_install(monkeypatch):
    installed(monkeypatch)
    with pytest.raises(ConfigError, match=r"omni-scraper\[stealth\].*patchright install chromium"):
        resolve_engine("patchright")
    with pytest.raises(ConfigError, match=r"stealth-firefox"):
        resolve_engine("camoufox")
    with pytest.raises(ConfigError, match="unknown stealth engine"):
        StealthFetcher(engine="firefox")


def test_the_old_camoufox_attribute_still_answers(monkeypatch):
    installed(monkeypatch, camoucat=True)
    assert StealthFetcher(engine="camoufox")._camoufox_available is True
    assert StealthFetcher(engine="chromium")._camoufox_available is False


async def test_camoufox_is_launched_trusting_the_system_certificate_store(monkeypatch):
    installed(monkeypatch, camoucat=True)
    seen = {}

    class Launcher:
        def __init__(self, **kw):
            seen.update(kw)

        async def __aenter__(self):
            return "browser"

    fake = types.ModuleType("camoucat.async_api")
    fake.AsyncCamoucat = Launcher
    monkeypatch.setitem(sys.modules, "camoucat", types.ModuleType("camoucat"))
    monkeypatch.setitem(sys.modules, "camoucat.async_api", fake)
    fetcher = StealthFetcher(engine="camoufox")
    await fetcher._ensure_browser()
    assert fetcher._browser == "browser" and seen["firefox_user_prefs"] == FIREFOX_PREFS == {"security.enterprise_roots.enabled": True}
    assert seen["headless"] is True


async def test_an_incompatible_playwright_is_explained_not_leaked_as_a_module_error(monkeypatch):
    installed(monkeypatch, camoucat=True)

    class Launcher:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            raise ModuleNotFoundError("No module named 'playwright._impl._element_handle'")

    fake = types.ModuleType("camoucat.async_api")
    fake.AsyncCamoucat = Launcher
    monkeypatch.setitem(sys.modules, "camoucat", types.ModuleType("camoucat"))
    monkeypatch.setitem(sys.modules, "camoucat.async_api", fake)
    with pytest.raises(ConfigError, match=r"playwright<1\.63.*patchright"):
        await StealthFetcher(engine="camoufox")._ensure_browser()


@pytest.mark.parametrize("engine,module,command", [("patchright", "patchright.async_api", "patchright install chromium"),
                                                    ("chromium", "playwright.async_api", "playwright install chromium")])
async def test_a_missing_chromium_build_names_the_install_command_and_stops_the_driver(monkeypatch, engine, module, command):
    installed(monkeypatch, patchright=True)
    stopped = []

    class Driver:
        class chromium:  # noqa: N801
            @staticmethod
            async def launch(**kw):
                raise RuntimeError("BrowserType.launch: Executable doesn't exist at /x/chrome")

        async def stop(self):
            stopped.append(1)

    class Starter:
        async def start(self):
            return Driver()

    fake = types.ModuleType(module)
    fake.async_playwright = lambda: Starter()
    monkeypatch.setitem(sys.modules, module.split(".")[0], types.ModuleType(module.split(".")[0]))
    monkeypatch.setitem(sys.modules, module, fake)
    fetcher = StealthFetcher(engine=engine)
    with pytest.raises(ConfigError, match=command):
        await fetcher._ensure_browser()
    assert stopped == [1] and fetcher._playwright is None and fetcher._browser is None


def test_stealth_extras_split_patchright_from_camoufox():
    import tomllib
    from pathlib import Path

    extras = tomllib.loads((Path(__file__).resolve().parents[2] / "pyproject.toml").read_text(encoding="utf-8"))["project"]["optional-dependencies"]
    assert any(d.startswith("patchright") for d in extras["stealth"]) and not any("camoufox" in d for d in extras["stealth"])
    assert any(d.startswith("camoufox") for d in extras["stealth-firefox"])
    assert "stealth" in extras["all"][0] and "stealth-firefox" not in extras["all"][0]


NATIVE_HEADLESS_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) HeadlessChrome/156.0.0.0 Safari/537.36"


class SpyDriver:
    """A stand-in for a Playwright driver that records how the browser and its contexts are created."""

    def __init__(self):
        self.launch_kwargs, self.context_kwargs, self.init_scripts = {}, {}, []
        self.launch_calls: list[dict] = []
        self.native_user_agent = NATIVE_HEADLESS_UA
        self.gate = None                  # an asyncio.Event that holds the user agent probe open until it is set
        self.closed_browsers = self.stopped = 0
        spy = self

        class Page:
            async def evaluate(self, script):
                if spy.gate is not None:
                    await spy.gate.wait()
                return spy.native_user_agent

        class Context:
            async def add_init_script(self, script):
                spy.init_scripts.append(script)

            async def new_page(self):
                return Page()

            async def close(self):
                return None

        class Browser:
            version = "160.0.8195.19"

            async def new_context(self, **kw):
                spy.context_kwargs = kw
                return Context()

            async def close(self):
                spy.closed_browsers += 1

        class Chromium:
            @staticmethod
            async def launch(**kw):
                spy.launch_kwargs = kw
                spy.launch_calls.append(kw)
                return Browser()

        self.chromium = Chromium()

    async def stop(self):
        self.stopped += 1


def install_spy(monkeypatch, module):
    spy = SpyDriver()

    class Starter:
        async def start(self):
            return spy

    fake = types.ModuleType(module)
    fake.async_playwright = lambda: Starter()
    monkeypatch.setitem(sys.modules, module.split(".")[0], types.ModuleType(module.split(".")[0]))
    monkeypatch.setitem(sys.modules, module, fake)
    return spy


@pytest.mark.parametrize("headless,channel,expected", [(True, None, "chromium"), (True, "chrome", "chrome"), (False, None, None)])
async def test_patchright_runs_chromes_new_headless_not_the_stripped_headless_shell(monkeypatch, headless, channel, expected):
    installed(monkeypatch, patchright=True)
    spy = install_spy(monkeypatch, "patchright.async_api")
    fetcher = StealthFetcher(engine="patchright", headless=headless, channel=channel)
    await fetcher._ensure_browser()
    assert spy.launch_kwargs == {"headless": headless, "channel": expected}      # nothing else: no args, no flags


async def test_patchright_contexts_are_left_unmodified_and_the_viewport_follows_the_mode(monkeypatch):
    installed(monkeypatch, patchright=True)
    for headless in (True, False):
        spy = install_spy(monkeypatch, "patchright.async_api")
        fetcher = StealthFetcher(engine="patchright", headless=headless)
        await fetcher._ensure_browser()
        context = await fetcher._browser.new_context(**{"proxy": None, **({"no_viewport": True} if not headless else {})})
        assert context is not None
    # drive the real fetch() code path far enough to see what it asks for
    spy = install_spy(monkeypatch, "patchright.async_api")
    seen = {}

    async def fake_run(context, page, url, **kw):
        seen.update(kw)
        raise RuntimeError("stop here")

    class Ctx:
        async def new_page(self):
            return object()

        async def close(self):
            return None

        async def add_init_script(self, script):
            spy.init_scripts.append(script)

    async def new_context(**kw):
        spy.context_kwargs = kw
        return Ctx()

    for headless, headers in ((True, None), (False, {"X-Test": "1"})):
        monkeypatch.setattr(stealth, "run_playwright_fetch", fake_run)
        fetcher = StealthFetcher(engine="patchright", headless=headless)
        await fetcher._ensure_browser()
        fetcher._browser.new_context = new_context
        with pytest.raises(NetworkError, match="stop here"):
            await fetcher.fetch("https://s.test/", headers=headers)
        kw = spy.context_kwargs
        # headed: nothing overridden. headless: only the browser's own agent with the HeadlessChrome token swapped
        assert kw.get("user_agent") == (NATIVE_HEADLESS_UA.replace("HeadlessChrome", "Chrome") if headless else None)
        assert spy.init_scripts == []
        assert ("extra_http_headers" in kw) == bool(headers) and (kw.get("extra_http_headers") or {}) == (headers or {})
        assert kw.get("no_viewport") is (None if headless else True)
        assert seen["evaluate_kwargs"] == {"isolated_context": False}


async def test_auto_falls_back_to_plain_chromium_when_camoufox_cannot_run_but_a_named_camoufox_does_not(monkeypatch):
    installed(monkeypatch, camoucat=True)

    class Launcher:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            raise ModuleNotFoundError("No module named 'playwright._impl._element_handle'")

    fake = types.ModuleType("camoucat.async_api")
    fake.AsyncCamoucat = Launcher
    monkeypatch.setitem(sys.modules, "camoucat", types.ModuleType("camoucat"))
    monkeypatch.setitem(sys.modules, "camoucat.async_api", fake)
    spy = install_spy(monkeypatch, "playwright.async_api")
    auto = StealthFetcher(engine="auto")
    assert auto.engine == "camoufox"
    await auto._ensure_browser()
    assert auto.engine == "chromium" and spy.launch_kwargs["headless"] is True
    with pytest.raises(ConfigError, match="patchright"):
        await StealthFetcher(engine="camoufox")._ensure_browser()


async def test_a_missing_patchright_browser_is_not_counted_against_the_domain(tmp_path):
    from omniscrape.client import OmniClient
    from omniscrape.resilience.circuit_breaker import CircuitBreaker
    from omniscrape.resilience.dead_letter import DeadLetterQueue

    class Missing(StealthFetcher):
        async def fetch(self, url, **kw):
            raise ConfigError("the patchright browser is not installed: run `patchright install chromium`")

    client = OmniClient(retries=0, dead_letter=DeadLetterQueue(str(tmp_path / "dl.db")), circuit_breaker=CircuitBreaker(failure_threshold=1))
    client._fetchers["stealth"] = Missing(engine="chromium")
    with pytest.raises(ConfigError):
        await client.fetch("https://s.test/x", tier=3)
    assert client.dead_letter.list() == [] and client.circuit_breaker._failures.get("s.test", 0) == 0


# ---------------------------------------------------------------------------------------------- browser identity (Phase C)
async def _context_kwargs_of(monkeypatch, engine, *, headless=True, channel=None, new_headless=True, native=None):
    """Launch ``engine`` on a spy driver, run ``fetch`` up to the context and return (spy, kwargs the context was created with)."""
    import omniscrape.fetchers.base as base

    installed(monkeypatch, patchright=True)
    monkeypatch.setattr(base, "playwright_supports_new_headless", lambda: new_headless)
    module = "patchright.async_api" if engine == "patchright" else "playwright.async_api"
    spy = install_spy(monkeypatch, module)
    if native is not None:
        spy.native_user_agent = native
    seen = {}

    async def fake_run(context, page, url, **kw):
        raise RuntimeError("stop here")

    class Ctx:
        async def new_page(self):
            return object()

        async def close(self):
            return None

        async def add_init_script(self, script):
            return None

    async def new_context(**kw):
        seen.update(kw)
        return Ctx()

    monkeypatch.setattr(stealth, "run_playwright_fetch", fake_run)
    fetcher = StealthFetcher(engine=engine, headless=headless, channel=channel)
    await fetcher._ensure_browser()
    fetcher._browser.new_context = new_context
    with pytest.raises(NetworkError, match="stop here"):
        await fetcher.fetch("https://s.test/")
    return spy, seen


async def test_chromium_engine_derives_its_user_agent_from_the_browser_and_runs_the_new_headless(monkeypatch):
    from omniscrape.fetchers.base import DEFAULT_USER_AGENT, browser_user_agent

    spy, ctx = await _context_kwargs_of(monkeypatch, "chromium")
    assert ctx["user_agent"] == browser_user_agent("160.0.8195.19") and ctx["user_agent"] != DEFAULT_USER_AGENT
    assert spy.launch_kwargs["channel"] == "chromium" and spy.launch_kwargs["headless"] is True


@pytest.mark.parametrize("kw,new_headless,channel", [({"headless": False}, True, None), ({"channel": "chrome"}, True, "chrome"), ({}, False, None)])
async def test_chromium_engine_new_headless_only_when_headless_supported_and_not_overridden(monkeypatch, kw, new_headless, channel):
    spy, _ = await _context_kwargs_of(monkeypatch, "chromium", new_headless=new_headless, **kw)
    assert spy.launch_kwargs["channel"] == channel


async def test_headless_patchright_sends_its_own_user_agent_with_only_the_headless_token_changed(monkeypatch):
    spy, ctx = await _context_kwargs_of(monkeypatch, "patchright")
    assert ctx["user_agent"] == NATIVE_HEADLESS_UA.replace("HeadlessChrome", "Chrome")
    assert "Chrome/156.0.0.0" in ctx["user_agent"] and "Headless" not in ctx["user_agent"]       # the browser's own version
    assert spy.launch_kwargs == {"headless": True, "channel": "chromium"}                       # launch untouched


async def test_headed_patchright_is_completely_untouched(monkeypatch):
    spy, ctx = await _context_kwargs_of(monkeypatch, "patchright", headless=False)
    assert "user_agent" not in ctx and "extra_http_headers" not in ctx and spy.launch_kwargs == {"headless": False, "channel": None}


async def test_patchright_leaves_a_user_agent_alone_when_it_says_nothing_about_headless_or_cannot_be_read(monkeypatch):
    _, ctx = await _context_kwargs_of(monkeypatch, "patchright", native="Mozilla/5.0 (X11; Linux x86_64) Chrome/156.0.0.0 Safari/537.36")
    assert "user_agent" not in ctx
    installed(monkeypatch, patchright=True)
    spy = install_spy(monkeypatch, "patchright.async_api")

    async def broken(**kw):
        raise RuntimeError("no page")

    fetcher = StealthFetcher(engine="patchright")
    await fetcher._ensure_browser()
    # a browser that cannot open a context: the probe is best effort and leaves the user agent alone
    fetcher._browser.new_context = broken
    from omniscrape.fetchers.base import user_agent_override

    assert await user_agent_override(fetcher._browser, local=True, headless=True, swap_only=True) is None
    assert spy.launch_kwargs["headless"] is True


CLEAN_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/160.0.0.0 Safari/537.36"


async def test_headed_chromium_engine_passes_no_user_agent_and_no_screen(monkeypatch):
    spy, ctx = await _context_kwargs_of(monkeypatch, "chromium", headless=False, native=CLEAN_UA)
    assert "user_agent" not in ctx and "screen" not in ctx and spy.launch_kwargs["channel"] is None


async def test_chromium_engine_always_asks_for_the_new_headless_and_a_desktop_screen_with_it(monkeypatch):
    spy, ctx = await _context_kwargs_of(monkeypatch, "chromium")
    assert spy.launch_kwargs["channel"] == "chromium" and ctx["screen"] == {"width": 1920, "height": 1080}
    spy, ctx = await _context_kwargs_of(monkeypatch, "chromium", new_headless=False)          # Playwright < 1.49: the shell, no screen
    assert spy.launch_kwargs["channel"] is None and "screen" not in ctx


@pytest.mark.parametrize("engine", ["patchright", "chromium"])
async def test_a_second_fetch_during_the_user_agent_probe_gets_the_same_agent_as_the_first(monkeypatch, engine):
    import asyncio

    import omniscrape.fetchers.base as base

    installed(monkeypatch, patchright=True)
    monkeypatch.setattr(base, "playwright_supports_new_headless", lambda: True)
    spy = install_spy(monkeypatch, "patchright.async_api" if engine == "patchright" else "playwright.async_api")
    spy.gate = asyncio.Event()
    fetcher = StealthFetcher(engine=engine)
    first = asyncio.create_task(fetcher._ensure_browser())
    await asyncio.sleep(0.05)                          # parked inside the probe: the browser must not be visible yet
    assert fetcher._browser is None and fetcher._user_agent is None
    second = asyncio.create_task(fetcher._ensure_browser())
    await asyncio.sleep(0.05)
    assert not second.done()
    spy.gate.set()
    await asyncio.gather(first, second)
    expected = (NATIVE_HEADLESS_UA.replace("HeadlessChrome", "Chrome") if engine == "patchright"
                else base.browser_user_agent("160.0.8195.19"))
    assert fetcher._user_agent == expected and len(spy.launch_calls) == 1


@pytest.mark.parametrize("engine", ["patchright", "chromium"])
async def test_cancelling_the_launch_mid_probe_leaves_no_browser_and_the_next_call_launches_again(monkeypatch, engine):
    import asyncio

    import omniscrape.fetchers.base as base

    installed(monkeypatch, patchright=True)
    monkeypatch.setattr(base, "playwright_supports_new_headless", lambda: True)
    spy = install_spy(monkeypatch, "patchright.async_api" if engine == "patchright" else "playwright.async_api")
    spy.gate = asyncio.Event()
    fetcher = StealthFetcher(engine=engine)
    task = asyncio.create_task(fetcher._ensure_browser())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert fetcher._browser is None and fetcher._playwright is None and fetcher._user_agent is None
    assert spy.closed_browsers == 1 and spy.stopped == 1
    spy.gate.set()
    await fetcher._ensure_browser()
    assert fetcher._browser is not None and len(spy.launch_calls) == 2 and fetcher._user_agent
