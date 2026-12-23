"""Tier 3: hardened browser fetcher (patchright, Camoufox/Camoucat, or hardened Playwright Chromium).

This tier is never selected automatically (a blocked page is not escalated to it; ``allow_stealth`` is deprecated and does
nothing): pass ``tier=3`` or name it in ``fetcher_options``. It does not solve CAPTCHAs, Turnstile or other challenges; if a
challenge is still present after loading, the result is returned with ``defense_detected`` set so the caller can treat it
as an access restriction.

Engines (``StealthFetcher(engine=...)``):

* ``"patchright"``: Chromium driven by `patchright <https://pypi.org/project/patchright/>`_, a Playwright build that does
  not leak the automation protocol (``Runtime.enable`` and friends). It is left alone on purpose: no extra headers, no init
  scripts, no launch arguments, and **headed mode is completely untouched** (no user agent either). The one exception is
  headless mode: Chrome's new headless puts ``HeadlessChrome/<version>`` in ``User-Agent`` and ``navigator.userAgent`` (its
  client hints are clean), so headless runs send the browser's *own* user agent with that single token changed to
  ``Chrome``; the version, OS and everything else are what the browser reported. ``pip install "omni-scraper[stealth]"``
  then ``patchright install chromium`` (or pass ``channel="chrome"`` to use an installed Chrome; ``headless=False`` is the
  least detectable mode).
* ``"camoufox"``: Camoufox / Camoucat (a patched Firefox). ``pip install "omni-scraper[stealth-firefox]"``. It pins an older
  Playwright, which is why it is a separate extra. The Windows certificate store is trusted
  (``security.enterprise_roots.enabled``) so corporate and antivirus CAs do not break every HTTPS page.
* ``"chromium"``: plain Playwright Chromium with a few hardening flags (the fallback when neither is installed). Its user
  agent is derived from the Chromium that runs (``browser_user_agent``) and headless runs use Chrome's new headless
  (Playwright >= 1.49) so ``sec-ch-ua`` and ``navigator.userAgentData`` agree with it and carry no ``HeadlessChrome``.
* ``"auto"`` (default): patchright if installed, else Camoucat/Camoufox, else ``"chromium"``.

Sessions and profiles:

* ``storage_state=`` (a path or dict: Playwright's storage-state JSON, as written by ``omniscrape session`` /
  ``record_session``) is loaded into every new context. It is for a *person's* login or location choice made in a real
  browser; nothing here solves or clicks a challenge.
* ``user_data_dir=`` runs one **persistent profile** (``launch_persistent_context``, as patchright recommends): cookies,
  localStorage and logins survive between runs. It is a single shared context (every fetch is a new tab of it, so
  concurrent fetches share cookies, and per-request ``proxy=`` cannot apply), unlike the default fresh context per fetch.
  Not supported by Camoufox (``ConfigError``). A state's localStorage cannot be loaded into a persistent profile (cookies are).
* ``await fetcher.save_state(path)`` saves the persistent profile's state; with fresh contexts there is nothing to save.
* ``block_trackers=True`` aborts requests to analytics and ad hosts (``fetchers.trackers.TRACKER_HOSTS``).
"""

import asyncio
import importlib.util
import os
import re
import time
from typing import Any, Awaitable, Callable, Optional, Union

from omniscrape.classifier.detector import diagnose_fetched, seal_fetched
from omniscrape.exceptions import ConfigError, PageActionError
from omniscrape.fetchers.actions import run_playwright_fetch
from omniscrape.fetchers.base import (
    BaseFetcher,
    claim_profile,
    launch_chromium,
    playwright_proxy,
    profile_launch_error,
    release_profile,
    require_get,
    screen_for_new_headless,
    user_agent_override,
)
from omniscrape.fetchers.browser import install_request_filter, refuse_persistent_proxy
from omniscrape.fetchers.http import wrap_network_error
from omniscrape.fetchers.meter import PageTally, current_meter
from omniscrape.fetchers.proxy import parse_proxy, scrub_exception
from omniscrape.fetchers.state import (
    apply_state_to_persistent,
    cookies_for_context,
    load_storage_state,
    save_context_state,
    state_for_context,
    supports_indexed_db,
)
from omniscrape.models import FetchResult
from omniscrape.observability.logging import get_logger
from omniscrape.observability.metrics import global_metrics

logger = get_logger("omniscrape.fetchers.stealth")

ENGINES = ("auto", "patchright", "camoufox", "chromium")
FIREFOX_PREFS = {"security.enterprise_roots.enabled": True}   # trust the OS certificate store (Windows corporate CAs)
CHROMIUM_ARGS = ["--no-sandbox", "--disable-blink-features=AutomationControlled"]

_INIT_SCRIPT = """
Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
window.chrome = window.chrome || { runtime: {} };
"""


def _have(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def resolve_engine(engine: str) -> str:
    """The engine that will run for ``engine`` ("auto" picks the best installed one)."""
    if engine not in ENGINES:
        raise ConfigError(f"unknown stealth engine {engine!r}; choose one of {', '.join(ENGINES)}")
    if engine == "auto":
        if _have("patchright"):
            return "patchright"
        if _have("camoucat") or _have("camoufox"):
            return "camoufox"
        return "chromium"
    if engine == "patchright" and not _have("patchright"):
        raise ConfigError('engine="patchright" needs patchright: pip install "omni-scraper[stealth]" && patchright install chromium')
    if engine == "camoufox" and not (_have("camoucat") or _have("camoufox")):
        raise ConfigError('engine="camoufox" needs Camoufox/Camoucat: pip install "omni-scraper[stealth-firefox]"')
    return engine


class StealthFetcher(BaseFetcher):
    """Tier 3: one long-lived hardened browser; a fresh context per request."""

    tier = 3

    def __init__(
        self,
        headless: bool = True,
        block_resources: bool = False,
        wait_until: str = "domcontentloaded",
        settle_ms: int = 120,
        max_settle_ms: int = 2500,
        capture_network: bool = False,
        engine: str = "auto",
        channel: Optional[str] = None,
        user_data_dir: Optional[Union[str, "os.PathLike[str]"]] = None,
        storage_state: Optional[Union[str, "os.PathLike[str]", dict]] = None,
        block_trackers: bool = False,
    ):
        """``user_data_dir``: run one persistent browser profile there (see the module docstring); ``storage_state``: a
        storage-state file or dict loaded into every context (read and validated here: a missing or malformed file is a
        ``ConfigError``); ``block_trackers``: abort analytics and ad requests (off by default: some sites inject content
        through a tag manager)."""
        self.headless = headless
        self.block_resources = block_resources
        self.block_trackers = block_trackers
        self.wait_until = wait_until
        self.settle_ms = settle_ms
        self.max_settle_ms = max_settle_ms
        self.capture_network = capture_network
        self.channel = channel
        self.requested_engine = engine
        self.engine = resolve_engine(engine)
        self.user_data_dir = os.fspath(user_data_dir) if user_data_dir else None
        if self.user_data_dir and self.engine == "camoufox":
            if engine != "auto":
                raise ConfigError("user_data_dir (a persistent profile) is not supported by the Camoufox engine; use "
                                  'engine="patchright" or engine="chromium"')
            logger.info("user_data_dir needs a Chromium engine: using the plain Chromium engine instead of Camoufox")
            self.engine = "chromium"
        self._state: Optional[dict[str, Any]] = load_storage_state(storage_state) if storage_state is not None else None
        self._state_for_context: Optional[dict[str, Any]] = None   # the state in the form this Playwright takes, set at launch
        self._camoufox_cm: Any = None
        self._playwright: Any = None
        self._browser: Any = None
        self._persistent: Any = None                  # user_data_dir: the one persistent context (shared by every fetch)
        self._profile: Optional[str] = None           # key of the claimed user_data_dir (see ``claim_profile``)
        self._user_agent: Optional[str] = None        # set per engine at launch (see _launch); None = the browser's own
        self._screen: Optional[dict[str, int]] = None  # chromium engine on Chrome's new headless: a desktop-sized screen
        self._launch_lock = asyncio.Lock()

    def _launched(self) -> bool:
        return self._browser is not None or self._persistent is not None

    async def _ensure_browser(self) -> None:
        if self._launched():
            return
        async with self._launch_lock:  # concurrent first requests must share one browser
            if not self._launched():
                await self._launch()

    def _prepare_state(self, api_module: str) -> None:
        """The storage state in the form the driving Playwright takes (IndexedDB only where it is supported)."""
        if self._state is not None:
            self._state_for_context = state_for_context(
                self._state, indexed_db=supports_indexed_db(importlib.import_module(api_module)))

    async def _install_routes(self, context: Any) -> None:
        await install_request_filter(context, block_resources=self.block_resources, block_trackers=self.block_trackers)

    async def _launch(self) -> None:
        if self.engine == "camoufox":
            try:
                await self._launch_camoufox()
                return
            except ConfigError as exc:
                if self.requested_engine != "auto":
                    raise
                logger.warning(f"{exc}; falling back to the plain Chromium engine")
                self.engine = "chromium"
        name = "patchright.async_api" if self.engine == "patchright" else "playwright.async_api"
        try:
            module = importlib.import_module(name)
        except ImportError as exc:
            raise ConfigError(f"{name} could not be imported ({exc}); reinstall it, or pick another engine") from exc
        self._playwright = await module.async_playwright().start()
        # Built in locals and published to ``self`` only when complete (user agent first, browser last): a concurrent first
        # fetch never gets a browser whose user agent is still being worked out, and a cancelled launch leaves nothing behind.
        browser: Any = None
        persistent: Any = None
        try:
            self._prepare_state(name)
            screen: Optional[dict[str, int]] = None
            if self.user_data_dir:
                persistent, user_agent, screen = await self._launch_persistent()
            elif self.engine == "patchright":
                # patchright's own advice: no arguments, user agent or headers (they make the browser stand out). Headless
                # runs Chrome's "new headless" (channel="chromium": the full browser, with window.chrome, plugins and no
                # "HeadlessChrome" client hint) instead of the stripped headless shell that Playwright picks by default.
                channel = self.channel or ("chromium" if self.headless else None)
                browser = await self._playwright.chromium.launch(headless=self.headless, channel=channel)
                # headless only: the browser's own agent minus the HeadlessChrome token; headed stays untouched
                user_agent = await user_agent_override(browser, local=True, headless=True, swap_only=True) if self.headless else None
            else:
                # the chromium engine always asks for Chrome's new headless (identity matters on this tier)
                browser, channel = await launch_chromium(
                    self._playwright.chromium.launch, headless=self.headless, channel=self.channel,
                    args=CHROMIUM_ARGS)
                user_agent = await user_agent_override(browser, local=True, headless=self.headless)
                if channel == "chromium" and self.headless:
                    screen = screen_for_new_headless(None)
            self._user_agent, self._screen = user_agent, screen
            self._browser, self._persistent = browser, persistent
        except BaseException as exc:
            self._browser = self._persistent = None
            release_profile(self._profile, self)
            self._profile = None
            for opened in (persistent, browser):
                if opened is not None:
                    try:
                        await opened.close()
                    except Exception:  # pragma: no cover - best effort
                        pass
            driver, self._playwright = self._playwright, None
            try:
                await driver.stop()
            except Exception:  # pragma: no cover - best effort
                pass
            if self.channel and re.search(r"distribution .* is not found|Unsupported chromium channel", str(exc), re.I):
                raise ConfigError(f"the browser channel {self.channel!r} is not installed on this machine: install that browser, "
                                  "or drop channel= to use the downloaded Chromium") from exc
            if "Executable doesn't exist" in str(exc):
                cmd = "patchright install chromium" if self.engine == "patchright" else "playwright install chromium"
                raise ConfigError(f"the {self.engine} browser is not installed: run `{cmd}` (or pass channel=\"chrome\" to use "
                                  "an installed Chrome)") from exc
            raise

    async def _launch_persistent(self) -> tuple[Any, Optional[str], Optional[dict[str, int]]]:
        """``(context, user_agent, screen)`` of the persistent profile at ``user_data_dir``, fully set up (init script, state
        cookies, request filter) but not yet published to ``self``; the caller closes the context if anything after this
        fails. The same identity rules as a fresh context: patchright untouched (``no_viewport`` when headed, headless swaps
        only the ``HeadlessChrome`` token), the chromium engine on Chrome's new headless with a derived user agent. A
        persistent context takes its user agent at launch, before there is a browser to ask, so headless reads it from a
        short-lived probe launch of the same build (about 0.3 s, once per fetcher); headed needs no override."""
        assert self.user_data_dir is not None and self._playwright is not None
        chromium = self._playwright.chromium
        options: dict[str, Any] = {}
        screen: Optional[dict[str, int]] = None
        if self.engine == "patchright":
            channel = self.channel or ("chromium" if self.headless else None)
            user_agent = None
            if self.headless:
                probe = await chromium.launch(headless=True, channel=channel)
                try:
                    user_agent = await user_agent_override(probe, local=True, headless=True, swap_only=True)
                finally:
                    await probe.close()
        else:
            channel = self.channel
            user_agent = None
            if self.headless:
                probe, channel = await launch_chromium(chromium.launch, headless=True, channel=self.channel, args=CHROMIUM_ARGS)
                try:
                    user_agent = await user_agent_override(probe, local=True, headless=True)
                finally:
                    await probe.close()
                if channel == "chromium":
                    screen = screen_for_new_headless(None)
            options["args"] = CHROMIUM_ARGS
        if user_agent:
            options["user_agent"] = user_agent
        if screen:
            options["screen"] = screen
        if not self.headless:
            options["no_viewport"] = True            # a headed window is its own size (patchright's recommendation)
        self._profile = claim_profile(self.user_data_dir, self)
        try:
            context = await chromium.launch_persistent_context(
                self.user_data_dir, channel=channel, headless=self.headless, **options)
        except Exception as exc:
            locked = profile_launch_error(self.user_data_dir, exc)
            if locked is not None:
                raise locked from exc
            raise
        try:
            if self.engine == "chromium":
                await context.add_init_script(_INIT_SCRIPT)
            if self._state is not None:
                await apply_state_to_persistent(context, self._state)
            await self._install_routes(context)
        except BaseException:
            try:
                await context.close()
            except Exception:  # pragma: no cover - best effort
                pass
            raise
        return context, user_agent, screen

    async def _launch_camoufox(self) -> None:
        try:
            try:
                from camoucat.async_api import AsyncCamoucat as Launcher
            except ImportError:
                from camoufox.async_api import AsyncCamoufox as Launcher
            self._prepare_state("playwright.async_api")
            self._camoufox_cm = Launcher(headless=self.headless, firefox_user_prefs=FIREFOX_PREFS)
            self._browser = await self._camoufox_cm.__aenter__()
        except Exception as exc:
            self._camoufox_cm = None
            if "playwright._impl" in str(exc):
                raise ConfigError("Camoufox/Camoucat is not compatible with the installed Playwright (it needs playwright<1.63); "
                                  'install a compatible Playwright, or pip install "omni-scraper[stealth]" && patchright install '
                                  "chromium and use engine=\"patchright\"") from exc
            raise

    async def fetch(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: Optional[dict[str, str]] = None,
        cookies: Optional[dict[str, str]] = None,
        proxy: Optional[str] = None,
        timeout: float = 45.0,
        follow_redirects: bool = True,
        wait_until: Optional[str] = None,
        wait_for: Optional[str] = None,
        actions: Optional[list[dict[str, Any]]] = None,
        screenshot: bool = False,
        full_page: bool = True,
        pdf: bool = False,
        capture_network: Optional[bool] = None,
        page_action: Optional[Callable[[Any], Awaitable[Any]]] = None,
        session_cookies: Optional[list[dict[str, Any]]] = None,
        **kwargs: Any,
    ) -> FetchResult:
        require_get(method)
        refuse_persistent_proxy(proxy, self.user_data_dir)
        proxy = parse_proxy(proxy) if proxy else None
        playwright_proxy(proxy)          # a proxy the browser cannot use is refused before one is started
        await self._ensure_browser()
        start_time = time.perf_counter()

        persistent = self._persistent
        owned = persistent is None
        page = None
        tally = None
        if persistent is not None:
            # One shared profile: its headers are those of the launch (a per-request proxy was refused above)
            context = persistent
        else:
            context_args: dict[str, Any] = {"proxy": playwright_proxy(proxy)}
            if self.engine == "patchright":
                if not self.headless:        # patchright pairs no_viewport with a headed browser; headless would be 800x600
                    context_args["no_viewport"] = True
                if headers:                  # only what the caller asked for: patchright is left otherwise untouched
                    context_args["extra_http_headers"] = headers
                if self._user_agent:         # headless only: the browser's own agent minus the HeadlessChrome token
                    context_args["user_agent"] = self._user_agent
            else:
                context_args["extra_http_headers"] = headers or {}
                if self.engine == "chromium" and self._user_agent:
                    context_args["user_agent"] = self._user_agent
                if self.engine == "chromium" and self._screen:
                    context_args["screen"] = self._screen
            if self._state_for_context is not None:
                context_args["storage_state"] = self._state_for_context
            try:
                context = await self._browser.new_context(**context_args)
            except Exception as exc:
                scrub_exception(exc, proxy)
                raise
        try:
            if owned:
                if self.engine == "chromium":
                    await context.add_init_script(_INIT_SCRIPT)
                await self._install_routes(context)
            if cookies or session_cookies:
                wanted = await cookies_for_context(context, cookies, session_cookies, url, persistent=not owned)
                if wanted:
                    await context.add_cookies(wanted)

            page = await context.new_page()
            if (meter := current_meter()) is not None:
                tally = PageTally(page, meter)
            if not owned and headers:
                await page.set_extra_http_headers(headers)
            data = await run_playwright_fetch(
                context,
                page,
                url,
                timeout=timeout,
                wait_until=wait_until or self.wait_until,
                wait_for=wait_for,
                settle_ms=self.settle_ms,
                max_settle_ms=self.max_settle_ms,
                actions=actions,
                screenshot=screenshot,
                full_page=full_page,
                pdf=pdf,
                headless=self.headless,
                capture_network=capture_network if capture_network is not None else self.capture_network,
                page_action=page_action,
                evaluate_kwargs={"isolated_context": False} if self.engine == "patchright" else None,
            )
        except PageActionError:
            raise                      # the caller's own callable failed: not a network error, and never retried
        except Exception as exc:
            global_metrics.inc("fetch_tier3_errors")
            scrub_exception(exc, proxy)
            raise wrap_network_error(3, url, exc) from exc
        finally:
            if tally is not None:
                await tally.finish()              # before the page is closed, also when the fetch failed
            if owned:
                await context.close()
            elif page is not None:
                try:
                    await page.close()
                except Exception:      # the page or the profile is already gone
                    pass

        elapsed_ms = (time.perf_counter() - start_time) * 1000
        global_metrics.inc("fetch_tier3_requests")
        global_metrics.observe_latency("fetch_tier3_latency", elapsed_ms)
        verdict = diagnose_fetched(data["status_code"], data["headers"], data["html"], data["cookies"], data["cookie_jar"])
        result = FetchResult(
            url=data["url"],
            status_code=data["status_code"],
            headers=data["headers"],
            html=data["html"],
            cookies=data["cookies"],
            latency_ms=round(elapsed_ms, 2),
            fetcher_tier=3,
            defense_detected=verdict.system,
            block_reason=verdict.reason,
            screenshot=data["screenshot"],
            pdf=data["pdf"],
            network=data["network"],
            actions_log=data["actions_log"],
            action_results=data["action_results"],
        )
        result._cookie_jar = data["cookie_jar"]
        seal_fetched(result, verdict)
        return result

    async def save_state(self, path: Union[str, "os.PathLike[str]"]) -> str:
        """Save the persistent profile's cookies, localStorage and IndexedDB (where Playwright >= 1.51 supports it) to
        ``path`` as a storage-state file (owner-only on POSIX), and return the path. The file holds login cookies: never
        commit or share it.

        Only ``StealthFetcher(user_data_dir=...)`` has a context that outlives a fetch; otherwise every fetch uses a fresh
        context that is closed afterwards and there is nothing to save (``ConfigError``). To record a login or a location
        choice, use ``record_session`` / ``omniscrape session URL --save FILE``."""
        if self._persistent is None:
            raise ConfigError("there is no browser context to save the state of: StealthFetcher opens a fresh context for "
                              "every fetch and closes it afterwards. Use StealthFetcher(user_data_dir=...) (and fetch a page "
                              "first), or record a session with `omniscrape session URL --save FILE`")
        return str(await save_context_state(self._persistent, path))

    async def close(self) -> None:
        try:
            try:
                if self._camoufox_cm is not None:
                    await self._camoufox_cm.__aexit__(None, None, None)
                else:
                    if self._persistent is not None:
                        await self._persistent.close()
                    if self._browser is not None:
                        await self._browser.close()
            finally:
                if self._playwright is not None:
                    await self._playwright.stop()
        finally:
            self._camoufox_cm = self._browser = self._persistent = self._playwright = None
            release_profile(self._profile, self)
            self._profile = None
