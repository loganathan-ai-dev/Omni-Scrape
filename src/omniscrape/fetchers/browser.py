"""Tier 2: Playwright Chromium for JavaScript-rendered pages.

* One browser per fetcher (launched once, even under concurrent first requests).
* Readiness: ``wait_until`` + optional ``wait_for`` selector + DOM settle (mutation-quiet), not a fixed sleep.
* ``isolate=True`` (default) gives every fetch a fresh context (no shared cookies); ``isolate=False``
  reuses one context per proxy/header set, which is faster for crawls of public pages. At most ``max_contexts`` are kept:
  the least recently used one is closed to make room (never one a fetch is using).
* Page actions, infinite scroll, screenshots, PDF and capture of XHR/fetch JSON responses.
* ``cdp_url`` attaches to a running Chromium-compatible browser (e.g. Lightpanda, remote Chrome);
  ``user_data_dir`` keeps a persistent profile (logins, cookies).

Browser identity: a headless browser's own user agent says ``HeadlessChrome``, so the fetcher sets one **derived from the
browser that actually runs** (``Chrome/<its major>.0.0.0`` plus the host OS token, see ``browser_user_agent``; over
``cdp_url`` the remote browser's own agent with the token swapped), which agrees with ``sec-ch-ua`` /
``navigator.userAgentData``, as those carry the real version. A headed browser already reports a clean agent, so nothing is
overridden. Pass ``user_agent="..."`` to send exactly that string instead.

Headless mode: by default tier 2 runs Chromium's **headless shell** (fast and light). Its client hints still say
``HeadlessChrome`` (the user agent does not). ``new_headless=True`` runs Chrome's new headless instead
(``channel="chromium"``, Playwright >= 1.49), whose client hints carry no such brand; measured on the 60-page render suite it
takes about 30% longer and uses about 70% more memory. An explicit ``executable_path`` is used as given. Any Playwright
``user_agent`` override leaves ``navigator.userAgentData``'s ``platformVersion`` two-part ("10.0") and the brands of a
dedicated worker empty; only a headed browser is fully clean.

Sessions: ``storage_state=`` (a path or dict, Playwright's storage-state JSON from ``omniscrape session`` /
``record_session``) is loaded into every new context; ``await fetcher.save_state(path)`` writes the shared or persistent
context's state back. A persistent profile (``user_data_dir``) takes only the state's cookies (Playwright cannot load
localStorage into one). ``block_trackers=True`` aborts requests to a built-in list of analytics and ad hosts.
"""

import asyncio
import os
import time
from typing import Any, Awaitable, Callable, Optional, Union

from omniscrape.classifier.detector import diagnose_fetched, seal_fetched
from omniscrape.exceptions import ConfigError, PageActionError
from omniscrape.fetchers.actions import run_playwright_fetch
from omniscrape.fetchers.base import (
    BaseFetcher,
    LeasedCache,
    claim_profile,
    derived_user_agent,
    launch_chromium,
    playwright_proxy,
    profile_launch_error,
    release_profile,
    require_get,
    screen_for_new_headless,
    user_agent_override,
)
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
from omniscrape.fetchers.trackers import url_is_tracker
from omniscrape.models import FetchResult
from omniscrape.observability.metrics import global_metrics

BLOCKED_TYPES = {"image", "media", "font"}
LAUNCH_ARGS = ["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage",
               "--disable-blink-features=AutomationControlled"]


def refuse_persistent_proxy(proxy: Optional[str], user_data_dir: Optional[str]) -> None:
    """A persistent profile is one browser context shared by every fetch, launched once: it cannot switch proxy per request.
    Quietly sending the request without the proxy would reveal the caller's own address, so a per-request ``proxy`` is an
    error (``ConfigError``)."""
    if proxy and user_data_dir:
        raise ConfigError("a persistent profile (user_data_dir) cannot use a per-request proxy: its browser is launched once "
                          "and shared by every fetch, so the request would go out without the proxy. Drop user_data_dir to "
                          "use a proxy (a fresh context per fetch), or drop the proxy to keep the profile")


async def install_request_filter(context: Any, *, block_resources: bool, block_trackers: bool) -> None:
    """Abort images/media/fonts (``block_resources``) and requests to analytics and ad hosts (``block_trackers``) on
    ``context``. One route handler serves both; anything else falls through to the next handler or the network. A top-level
    navigation is never aborted: asking for a tracker host's own page is the caller's choice."""
    if not (block_resources or block_trackers):
        return

    async def route_filter(route: Any) -> None:
        request = route.request
        if (block_resources and request.resource_type in BLOCKED_TYPES) or (block_trackers and url_is_tracker(request.url)):
            if not (request.is_navigation_request() and request.frame.parent_frame is None):
                await route.abort()
                return
        await route.fallback()

    await context.route("**/*", route_filter)


class DynamicFetcher(BaseFetcher):
    tier = 2

    def __init__(
        self,
        headless: bool = True,
        block_resources: bool = True,
        wait_until: str = "load",
        settle_ms: int = 40,
        max_settle_ms: int = 3000,
        isolate: bool = True,
        user_agent: Optional[str] = None,
        viewport: Optional[dict[str, int]] = None,
        executable_path: Optional[str] = None,
        cdp_url: Optional[str] = None,
        user_data_dir: Optional[str] = None,
        capture_network: bool = False,
        max_idle_pages: int = 4,
        recycle_after: int = 25,
        new_headless: bool = False,
        storage_state: Optional[Union[str, "os.PathLike[str]", dict]] = None,
        block_trackers: bool = False,
        max_contexts: int = 16,
    ):
        """``storage_state``: a Playwright storage-state file (or dict) loaded into every new context, see the module
        docstring. It is read and validated here, so a missing or malformed file is a ``ConfigError`` at construction.
        ``block_trackers``: abort requests to analytics and advertising hosts (``fetchers.trackers.TRACKER_HOSTS``); off by
        default because some sites inject content through a tag manager."""
        self.headless = headless
        self.new_headless = new_headless                # True: Chrome's new headless (channel="chromium") instead of the shell
        self.block_resources = block_resources
        self.block_trackers = block_trackers
        self._state: Optional[dict[str, Any]] = load_storage_state(storage_state) if storage_state is not None else None
        self._state_for_context: Optional[dict[str, Any]] = None   # the state in the form this Playwright takes, set at launch
        self._last_shared: Any = None                              # the shared context used last (what save_state saves)
        self.wait_until = wait_until
        self.settle_ms = settle_ms
        self.max_settle_ms = max_settle_ms
        self.isolate = isolate and not user_data_dir
        self.user_agent = user_agent                   # an explicit string always wins; None = derive from the browser
        self._effective_user_agent: Optional[str] = user_agent
        self._screen: Optional[dict[str, int]] = None          # set when Chrome's new headless runs (see _new_context)
        self.viewport = viewport or {"width": 1366, "height": 900}
        self.executable_path = executable_path
        self.cdp_url = cdp_url
        self.user_data_dir = user_data_dir
        self.capture_network = capture_network
        self.max_idle_pages = max_idle_pages
        self.recycle_after = recycle_after
        self._idle_pages: dict[int, list[Any]] = {}   # shared-context mode: reusable tabs per context
        self._page_uses: dict[int, int] = {}
        self._playwright: Any = None
        self._browser: Any = None
        self._persistent: Any = None
        self._profile: Optional[str] = None            # key of the claimed user_data_dir (see ``claim_profile``)
        self._contexts: dict[tuple, Any] = {}       # shared-context mode, least recently used first
        self._context_cache = LeasedCache(self._contexts, max_contexts, self._drop_context)
        self._launch_lock = asyncio.Lock()

    # ------------------------------------------------------------------ lifecycle
    async def _init_browser(self) -> None:
        if self._browser is not None or self._persistent is not None:
            return
        async with self._launch_lock:  # concurrent first requests must share one browser
            if self._browser is None and self._persistent is None:
                await self._launch()

    async def _launch(self) -> None:
        from playwright.async_api import async_playwright

        self._playwright = await async_playwright().start()
        # Everything is built in locals and published to ``self`` only when complete: a concurrent caller (or a cancelled
        # launch) never sees a browser without its user agent, nor a half-installed persistent context.
        browser: Any = None
        persistent: Any = None
        try:
            if self._state is not None:
                import playwright.async_api as api

                self._state_for_context = state_for_context(self._state, indexed_db=supports_indexed_db(api))
            user_agent = self.user_agent                   # an explicit string always wins
            channel: Optional[str] = None
            if self.cdp_url:
                browser = await self._playwright.chromium.connect_over_cdp(self.cdp_url)
                if user_agent is None:                     # the remote browser's own agent, with only the headless token changed
                    user_agent = await user_agent_override(browser, local=False, headless=True)
            elif self.user_data_dir:
                # A persistent context takes its user agent at launch, before there is a browser to ask: the version comes
                # from a throwaway launch of the same executable (about 0.3 s, once per fetcher). Headed needs no override.
                if user_agent is None and self.headless:
                    user_agent = derived_user_agent(await self._installed_version())
                options: dict[str, Any] = {"args": LAUNCH_ARGS, "viewport": self.viewport}
                if user_agent:
                    options["user_agent"] = user_agent
                self._profile = claim_profile(self.user_data_dir, self)
                try:
                    persistent, channel = await launch_chromium(
                        self._playwright.chromium.launch_persistent_context, self.user_data_dir, headless=self.headless,
                        executable_path=self.executable_path, new_headless=self.new_headless, **options)
                except Exception as exc:
                    locked = profile_launch_error(self.user_data_dir, exc)
                    if locked is not None:
                        raise locked from exc
                    raise
                if self._state is not None:
                    await apply_state_to_persistent(persistent, self._state)
                await self._install_blocking(persistent)
            else:
                browser, channel = await launch_chromium(
                    self._playwright.chromium.launch, headless=self.headless, executable_path=self.executable_path,
                    new_headless=self.new_headless, args=LAUNCH_ARGS)
                if user_agent is None:
                    user_agent = await user_agent_override(browser, local=True, headless=self.headless)
            self._effective_user_agent = user_agent
            self._screen = screen_for_new_headless(self.viewport) if (channel == "chromium" and self.headless) else None
            self._browser, self._persistent = browser, persistent
        except BaseException:
            # A failed or cancelled launch (Chromium not installed, bad CDP URL, a cancelled caller) must not leave a browser
            # or the Playwright driver process behind: every retry would start another one.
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
            raise

    async def _installed_version(self) -> str:
        """The version of the Chromium this fetcher launches, read from a short-lived headless browser."""
        assert self._playwright is not None
        probe, _ = await launch_chromium(self._playwright.chromium.launch, headless=True, executable_path=self.executable_path,
                                         new_headless=self.new_headless)
        try:
            return str(probe.version)
        finally:
            await probe.close()

    async def _install_blocking(self, context: Any) -> None:
        await install_request_filter(context, block_resources=self.block_resources, block_trackers=self.block_trackers)

    async def _new_context(self, proxy: Optional[str], headers: Optional[dict[str, str]]) -> Any:
        options: dict[str, Any] = {}
        if self._effective_user_agent:
            options["user_agent"] = self._effective_user_agent
        if self._screen:                  # Chrome's new headless: a desktop screen, so outerHeight never exceeds screen.height
            options["screen"] = self._screen
        if self._state_for_context is not None:
            options["storage_state"] = self._state_for_context
        context = await self._browser.new_context(
            proxy=playwright_proxy(proxy), extra_http_headers=headers or {}, viewport=self.viewport, **options)
        await self._install_blocking(context)
        return context

    async def _context_for(self, proxy: Optional[str], headers: Optional[dict[str, str]]) -> tuple[Any, bool]:
        """Return (context, owned). Owned contexts are closed after the fetch; a shared one is leased and must be given
        back with ``self._context_cache.release(context)``."""
        if self._persistent is not None:
            return self._persistent, False
        if self.isolate:
            return await self._new_context(proxy, headers), True
        key = (proxy, tuple(sorted((headers or {}).items())))
        context = await self._context_cache.lease(key, lambda: self._new_context(proxy, headers))
        self._last_shared = context
        return context, False

    async def _drop_context(self, context: Any) -> None:
        """Close a shared context pushed out of the cache, with the tabs kept for it."""
        for page in self._idle_pages.pop(id(context), []):
            self._page_uses.pop(id(page), None)
        if self._last_shared is context:
            self._last_shared = None
        await context.close()

    async def save_state(self, path: Union[str, "os.PathLike[str]"]) -> str:
        """Save the browser's cookies, localStorage and IndexedDB (where Playwright >= 1.51 supports it) to ``path`` as a
        storage-state file (owner-only on POSIX), and return the path.

        Only a context that outlives a fetch can be saved: the persistent profile (``user_data_dir``), or the shared context
        of ``isolate=False`` (the one used last). With the default ``isolate=True`` every fetch gets a fresh context that is
        closed afterwards, so there is nothing to save: raises ``ConfigError``. The file holds login cookies; never commit
        or share it."""
        context = self._persistent if self._persistent is not None else self._last_shared
        if context is None:
            why = ("with isolate=True every fetch gets a fresh context that is closed afterwards" if self.isolate
                   else "fetch a page first")
            raise ConfigError(f"there is no browser context to save the state of ({why}). Use DynamicFetcher(isolate=False) or "
                              "user_data_dir=..., or record a session with `omniscrape session URL --save FILE`")
        return str(await save_context_state(context, path))

    # ------------------------------------------------------------------ fetch
    async def fetch(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: Optional[dict[str, str]] = None,
        cookies: Optional[dict[str, str]] = None,
        proxy: Optional[str] = None,
        timeout: float = 30.0,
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
        """``session_cookies``: structured cookies (as Playwright's ``add_cookies`` takes them) carried from the previous tier
        by ``OmniClient``; ``cookies`` stays a plain ``name -> value`` dict for the requested host."""
        require_get(method)
        refuse_persistent_proxy(proxy, None if self.cdp_url else self.user_data_dir)
        proxy = parse_proxy(proxy) if proxy else None
        playwright_proxy(proxy)          # a proxy the browser cannot use is refused before one is started
        await self._init_browser()
        start = time.perf_counter()
        try:
            context, owned = await self._context_for(proxy, headers)
        except Exception as exc:
            scrub_exception(exc, proxy)
            raise
        page = None
        tally = None
        try:
            if cookies or session_cookies:
                wanted = await cookies_for_context(context, cookies, session_cookies, url, persistent=context is self._persistent)
                if wanted:
                    await context.add_cookies(wanted)
            page = self._take_idle_page(context) if not owned else None
            page = page or await context.new_page()
            if (meter := current_meter()) is not None:
                tally = PageTally(page, meter)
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
            )
        except PageActionError:
            raise                      # the caller's own callable failed: not a network error, and never retried
        except Exception as exc:
            global_metrics.inc("fetch_tier2_errors")
            scrub_exception(exc, proxy)
            raise wrap_network_error(2, url, exc) from exc
        finally:
            if tally is not None:
                await tally.finish()              # before the page is closed, also when the fetch failed
            if page is not None:
                await self._release_page(context, page, owned)
            if owned:
                await context.close()
            elif context is not self._persistent:
                await self._context_cache.release(context)

        elapsed_ms = (time.perf_counter() - start) * 1000
        global_metrics.inc("fetch_tier2_requests")
        global_metrics.observe_latency("fetch_tier2_latency", elapsed_ms)
        verdict = diagnose_fetched(data["status_code"], data["headers"], data["html"], data["cookies"], data["cookie_jar"])
        result = FetchResult(
            url=data["url"],
            status_code=data["status_code"],
            headers=data["headers"],
            html=data["html"],
            cookies=data["cookies"],
            latency_ms=round(elapsed_ms, 2),
            fetcher_tier=2,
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

    def _take_idle_page(self, context: Any) -> Optional[Any]:
        pool = self._idle_pages.get(id(context), [])
        while pool:
            page = pool.pop()
            if not page.is_closed():
                return page
        return None

    async def _release_page(self, context: Any, page: Any, owned: bool) -> None:
        """Return a tab to the pool (shared-context mode) or close it."""
        try:
            pid = id(page)
            uses = self._page_uses.get(pid, 0) + 1
            pool = self._idle_pages.get(id(context), [])
            if (not owned and not page.is_closed() and len(pool) < self.max_idle_pages
                    and uses < self.recycle_after):
                self._page_uses[pid] = uses
                pool.append(page)
                self._idle_pages[id(context)] = pool        # only here: an isolated context must leave no entry
            else:
                self._page_uses.pop(pid, None)
                await page.close()
        except Exception:
            pass  # the page or browser is already gone

    async def close(self) -> None:
        self._idle_pages.clear()
        self._page_uses.clear()
        try:
            for ctx in self._contexts.values():
                try:
                    await ctx.close()
                except Exception:
                    pass
            try:
                if self._persistent is not None:
                    await self._persistent.close()
                if self._browser is not None:
                    await self._browser.close()
            finally:                     # the driver process is stopped even when closing the browser failed
                if self._playwright is not None:
                    await self._playwright.stop()
        finally:
            self._context_cache.clear()
            self._last_shared = None
            self._browser = self._persistent = self._playwright = None
            release_profile(self._profile, self)
            self._profile = None
