"""Record a browser session by hand: a person logs in, accepts cookies or sets a delivery location, and the state is saved.

    omniscrape session https://shop.example/ --save state.json

opens a **headed** browser on the URL, waits until you press Enter in the terminal, then saves the browser's storage state
(cookies, localStorage, IndexedDB) and closes it. Reuse the file with ``OmniClient(state="state.json")``,
``DynamicFetcher(storage_state=...)`` or ``StealthFetcher(storage_state=...)`` (``--state state.json`` on the CLI).

This is for a *person* to do things in a real browser. OmniScrape does not solve or click CAPTCHAs and challenges, has no
hook that hands cookies back, and never logs a cookie value. The saved file holds your login cookies: it is created
readable by its owner only (POSIX; on Windows it keeps the folder's access rights), and must not be committed or shared.
"""

import asyncio
import importlib
import inspect
import os
import re
import sys
import threading
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional, Union

from omniscrape.exceptions import ConfigError
from omniscrape.fetchers.state import check_state_target, save_context_state
from omniscrape.fetchers.stealth import _have
from omniscrape.observability.logging import get_logger

logger = get_logger("omniscrape.session")

SESSION_ENGINES = ("auto", "patchright", "chromium")
PROMPT = ("\nA browser window is open. Log in, accept cookies or set your location there, then come back here and press "
          "Enter to save the session (Ctrl+C cancels without saving; closing the window cancels too)... ")
# The only launch argument for plain Chromium: it hides ``navigator.webdriver`` for a person's login. ``--no-sandbox`` (in
# ``CHROMIUM_ARGS`` for the scraping fetchers) is deliberately absent: a window where a person types a password keeps the sandbox.
RECORDER_ARGS = ["--disable-blink-features=AutomationControlled"]


def _resolve_session_engine(engine: str) -> str:
    if engine not in SESSION_ENGINES:
        raise ConfigError(f"unknown session engine {engine!r}; choose one of {', '.join(SESSION_ENGINES)}")
    if engine == "auto":
        return "patchright" if _have("patchright") else "chromium"
    if engine == "patchright" and not _have("patchright"):
        raise ConfigError('engine="patchright" needs patchright: pip install "omni-scraper[stealth]" && patchright install chromium')
    return engine


async def wait_for_enter() -> None:
    """The default "wait for the person": print a prompt on **stderr** and return once a line is read from the terminal.

    Reading happens on a daemon thread, so an interrupted run never hangs at interpreter exit waiting for a keypress. Raises
    ``ConfigError`` when stdin is closed (no terminal): saving at once would store an empty session."""
    loop = asyncio.get_running_loop()
    done: asyncio.Future[str] = loop.create_future()

    def read() -> None:
        try:
            line = sys.stdin.readline()
        except Exception:                      # a closed or odd stdin counts as "no terminal"
            line = ""
        def deliver() -> None:
            if not done.done():
                done.set_result(line)

        try:
            loop.call_soon_threadsafe(deliver)
        except RuntimeError:                   # the loop is gone (the run was interrupted): nobody is waiting any more
            pass

    print(PROMPT, end="", file=sys.stderr, flush=True)
    threading.Thread(target=read, daemon=True, name="omniscrape-session-input").start()
    if not await done:
        raise ConfigError("there is no terminal to read Enter from (stdin is closed); run `omniscrape session` in an "
                          "interactive shell")


async def record_session(
    url: str,
    path: Union[str, "os.PathLike[str]"],
    *,
    engine: str = "auto",
    channel: Optional[str] = None,
    headless: bool = False,
    wait: Optional[Callable[[], Union[None, Awaitable[None]]]] = None,
    timeout: float = 60.0,
) -> Path:
    """Open a browser on ``url``, wait for a person to finish, and save the session to ``path``. Returns the file's path.

    * ``engine``: ``"auto"`` (patchright if installed, else plain Playwright Chromium), ``"patchright"`` or ``"chromium"``.
      patchright is left untouched (no extra arguments, user agent or headers).
    * ``channel``: ``"chrome"`` (or ``"msedge"``) to use an installed browser instead of the downloaded Chromium.
    * ``headless``: ``False`` (the point: a real window for a person). ``True`` exists for tests and CI.
    * ``wait``: how to wait for the person; a sync or async callable. The default prints a prompt on stderr and waits for
      Enter (``wait_for_enter``). If the person closes the window (the last page, or the whole browser) before it returns,
      nothing is saved and ``ConfigError`` says so.
    * ``timeout``: seconds allowed for the first page load; a failed load is logged and the browser stays open so the
      person can type the address themselves.

    The target is checked before the browser opens (a symlink, a directory, a folder that cannot be written, or an existing
    file that is not a session state is refused; replacing an earlier state is allowed and said on stderr). The file is
    written atomically, readable by its owner only on POSIX (best effort on Windows), and holds **every cookie of the
    window**, including those of a sign-in provider such as Google: never commit or share it, and keep it out of a
    cloud-synced folder. Needs a display when ``headless=False``. OmniScrape never solves or clicks a challenge here."""
    chosen = _resolve_session_engine(engine)
    check_state_target(path)                   # refuse a bad target now: a login must not be lost at save time
    module_name = "patchright.async_api" if chosen == "patchright" else "playwright.async_api"
    try:
        api = importlib.import_module(module_name)
    except ImportError as exc:
        raise ConfigError(f"{module_name} could not be imported ({exc}); pip install \"omni-scraper[browser]\" && playwright "
                          "install chromium (or the [stealth] extra for patchright)") from exc
    waiter = wait or wait_for_enter
    playwright: Any = await api.async_playwright().start()
    browser: Any = None
    try:
        try:
            launch_args: dict[str, Any] = {"headless": headless, "channel": channel}
            if chosen == "chromium":
                launch_args["args"] = list(RECORDER_ARGS)
            browser = await playwright.chromium.launch(**launch_args)
        except Exception as exc:
            if "Executable doesn't exist" in str(exc):
                cmd = "patchright install chromium" if chosen == "patchright" else "playwright install chromium"
                raise ConfigError(f"the {chosen} browser is not installed: run `{cmd}` (or pass channel=\"chrome\" to use an "
                                  "installed Chrome)") from exc
            if re.search(r"distribution .* is not found|Unsupported chromium channel", str(exc), re.I):
                raise ConfigError(f"the browser channel {channel!r} is not installed on this machine: install that browser, "
                                  "or leave --channel out to use the downloaded Chromium") from exc
            raise
        # a headed window is its own size (patchright's recommendation); a headless test browser keeps the default viewport
        context = await browser.new_context(**({} if headless else {"no_viewport": True}))
        page = await context.new_page()
        disconnected = asyncio.Event()
        browser.on("disconnected", lambda *_: disconnected.set())

        def check_closed(*_: Any) -> None:
            if not context.pages:                  # the person closed the last window: nothing is left to save
                disconnected.set()

        page.on("close", check_closed)
        context.on("page", lambda new_page: new_page.on("close", check_closed))
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=timeout * 1000)
        except Exception as exc:
            logger.warning(f"could not load {url} ({type(exc).__name__}); the browser stays open: enter the address in it")
        outcome = waiter()
        waiting = asyncio.ensure_future(outcome if inspect.isawaitable(outcome) else _completed())
        closed = asyncio.ensure_future(disconnected.wait())
        try:
            await asyncio.wait({waiting, closed}, return_when=asyncio.FIRST_COMPLETED)
            if not waiting.done():
                raise ConfigError("the browser was closed before the session was saved; nothing was written")
            waiting.result()                   # a failed wait (no terminal, a test's error) propagates
        finally:
            for task in (waiting, closed):
                if not task.done():
                    task.cancel()
        if disconnected.is_set():
            raise ConfigError("the browser was closed before the session was saved; nothing was written")
        saved = await save_context_state(context, path)
        logger.info(f"saved the session to {saved}")
        return saved
    finally:
        if browser is not None:
            try:
                await browser.close()
            except Exception:  # pragma: no cover - best effort
                pass
        try:
            await playwright.stop()
        except Exception:  # pragma: no cover - best effort
            pass


async def _completed() -> None:
    return None
