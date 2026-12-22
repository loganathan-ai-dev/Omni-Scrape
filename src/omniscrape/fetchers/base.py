"""Abstract base fetcher interface and shared helpers."""

import asyncio
import os
import re
import sys
import threading
from abc import ABC, abstractmethod
from typing import Any, Awaitable, Callable, Optional

from omniscrape.exceptions import ConfigError
from omniscrape.fetchers.proxy import parse_proxy
from omniscrape.models import FetchResult
from omniscrape.observability.logging import get_logger

logger = get_logger("omniscrape.fetchers.base")

# A fixed Chrome 124 on Windows. Kept importable (the HTTP fallback fetcher and ``DEFAULT_HEADERS`` still use it), but the
# browser tiers no longer send it: they derive the user agent from the browser they actually drive (``browser_user_agent``).
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

_OS_TOKENS = (
    ("win", "Windows NT 10.0; Win64; x64"),
    ("darwin", "Macintosh; Intel Mac OS X 10_15_7"),
)
_LINUX_TOKEN = "X11; Linux x86_64"


def browser_user_agent(version: str, platform: Optional[str] = None) -> str:
    """The user agent a Chrome ``version`` (``"160.0.8195.19"``) sends: Chrome's reduced format, ``Chrome/<major>.0.0.0``.

    The OS token follows ``platform`` (``sys.platform`` by default): Windows, macOS or Linux. This is what a real Chrome
    reports, so it agrees with ``sec-ch-ua`` / ``navigator.userAgentData`` (which carry the same major version) and
    with ``navigator.platform`` of the machine the browser runs on.
    """
    major = _major_version(version)
    if major is None:
        raise ValueError(f"not a browser version: {version!r}")
    plat = (platform if platform is not None else sys.platform).lower()
    token = next((t for prefix, t in _OS_TOKENS if plat.startswith(prefix)), _LINUX_TOKEN)
    return f"Mozilla/5.0 ({token}) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"


def _major_version(version: Any) -> Optional[int]:
    match = re.match(r"\s*(\d+)", str(version or ""))
    return int(match.group(1)) if match else None


def derived_user_agent(version: Any) -> Optional[str]:
    """``browser_user_agent`` for a driven browser's ``.version``, or ``None`` when that is not a Chrome-style version
    (an unknown CDP target): the browser's own user agent is then left alone."""
    return browser_user_agent(str(version)) if _major_version(version) is not None else None


def playwright_supports_new_headless() -> bool:
    """Playwright >= 1.49 can launch Chrome's new headless (``channel="chromium"``)."""
    try:
        from importlib.metadata import version

        numbers = re.findall(r"\d+", version("playwright"))[:2]
        return (int(numbers[0]), int(numbers[1])) >= (1, 49)
    except Exception:
        return False


_NOTED: set[str] = set()


def _note_once(key: str, message: str) -> None:
    """Log ``message`` to stderr the first time ``key`` comes up in this process."""
    if key not in _NOTED:
        _NOTED.add(key)
        logger.info(message)


def new_headless_channel(headless: bool, executable_path: Optional[str], channel: Optional[str],
                         new_headless: bool = True) -> tuple[Optional[str], bool]:
    """``(channel, chosen_by_us)`` for a Playwright Chromium launch.

    A ``channel`` or ``executable_path`` from the caller always wins. Otherwise a headless launch with ``new_headless``
    asks for ``channel="chromium"``, Chrome's *new* headless: the full browser, whose client hints carry no
    ``HeadlessChrome`` brand (the default headless shell advertises it in ``sec-ch-ua`` and ``navigator.userAgentData``,
    whatever user agent is set). It costs about 30% more render time and 70% more memory than the shell, which is why
    tier 2 asks for it only on request (``DynamicFetcher(new_headless=True)``) and the stealth ``chromium`` engine always
    does. Older Playwright (< 1.49) has no such channel and keeps the headless shell (one note on stderr).
    """
    if channel or executable_path:
        return channel, False
    if headless and new_headless:
        if playwright_supports_new_headless():
            return "chromium", True
        _note_once("no-new-headless", "Chrome's new headless needs Playwright >= 1.49; using the headless shell, whose "
                                      "client hints say HeadlessChrome")
    return None, False


# ---------------------------------------------------------------------------------------------- persistent profiles
# One Chromium profile folder can be open in one browser at a time. A second fetcher on the same ``user_data_dir`` in this
# process is refused early (and named) instead of failing with an opaque "target closed"; another *process* holding the
# folder shows up as a launch failure, which ``profile_launch_error`` turns into the same message.
_PROFILES_IN_USE: dict[str, int] = {}
_PROFILES_LOCK = threading.Lock()


def _profile_key(user_data_dir: "str | os.PathLike[str]") -> str:
    return os.path.normcase(os.path.realpath(os.path.expanduser(os.fspath(user_data_dir))))


def claim_profile(user_data_dir: "str | os.PathLike[str]", owner: object) -> str:
    """Mark the profile folder as in use by ``owner`` (a fetcher) and return its key; a second owner in this process gets a
    ``ConfigError`` naming ``user_data_dir``. Pair with ``release_profile`` when the launch fails or the fetcher closes."""
    key = _profile_key(user_data_dir)
    with _PROFILES_LOCK:
        holder = _PROFILES_IN_USE.get(key)
        if holder is not None and holder != id(owner):
            raise ConfigError(f"user_data_dir {os.fspath(user_data_dir)!r} is already open in another fetcher in this process: "
                              "one browser profile can be used by one browser at a time. Reuse that fetcher, close it first, "
                              "or give this one its own user_data_dir")
        _PROFILES_IN_USE[key] = id(owner)
    return key


def release_profile(key: Optional[str], owner: object) -> None:
    """Free a profile claimed with ``claim_profile`` (a no-op for a key another owner holds, or ``None``)."""
    if key is None:
        return
    with _PROFILES_LOCK:
        if _PROFILES_IN_USE.get(key) == id(owner):
            del _PROFILES_IN_USE[key]


_LOCKED_PROFILE = re.compile(r"Target (page, context or browser )?(has been )?closed|ProcessSingleton|profile .*in use|"
                             r"user data directory is already in use|SingletonLock", re.I)


def profile_launch_error(user_data_dir: "str | os.PathLike[str]", exc: BaseException) -> Optional[ConfigError]:
    """A ``ConfigError`` for a persistent launch that failed the way a profile held by another browser fails (Playwright's
    ``TargetClosedError`` / "browser has been closed", a ``SingletonLock``), else ``None`` (the caller re-raises the original)."""
    if type(exc).__name__ == "TargetClosedError" or _LOCKED_PROFILE.search(str(exc)):
        return ConfigError(f"the browser could not start with user_data_dir {os.fspath(user_data_dir)!r}: the profile is in use by "
                           "another browser (another script or a Chrome window on the same folder?). Close it, or give this "
                           "fetcher its own user_data_dir")
    return None


# A launch that failed because the build or channel is not there (not a locked profile, a timeout or a crash).
_MISSING_BUILD = re.compile(r"Executable doesn't exist|Unsupported chromium channel|Chromium distribution .* is not found", re.I)


async def launch_chromium(launch: Callable[..., Awaitable[Any]], *args: Any, headless: bool, executable_path: Optional[str] = None,
                          channel: Optional[str] = None, new_headless: bool = True, **kwargs: Any) -> tuple[Any, Optional[str]]:
    """Run ``launch`` (``chromium.launch`` or ``launch_persistent_context``) with the channel from ``new_headless_channel``.

    Returns ``(browser_or_context, channel_used)``. When the new headless build is not installed
    (``playwright install chromium --only-shell``) the launch falls back to the default headless shell with a note on
    stderr; only a missing build or channel does that, any other failure (a locked profile, a timeout) is raised as it is,
    and a channel the caller named is never second-guessed."""
    chosen, ours = new_headless_channel(headless, executable_path, channel, new_headless)
    try:
        return await launch(*args, headless=headless, executable_path=executable_path, channel=chosen, **kwargs), chosen
    except Exception as exc:
        if not ours or not _MISSING_BUILD.search(str(exc)):
            raise
        logger.info(f"Chrome's new headless is not available ({str(exc).splitlines()[0][:120]}); "
                    "using the headless shell, whose client hints say HeadlessChrome")
        return await launch(*args, headless=headless, executable_path=executable_path, channel=None, **kwargs), None


# ---------------------------------------------------------------------------------------------- user agent of a running browser
async def native_user_agent(browser: Any) -> Optional[str]:
    """The user agent a launched or attached browser reports by itself (``None`` when it cannot be asked).

    Read through a browser-level CDP session (``Browser.getVersion``: no page or context is created), with a throwaway
    page as the fallback for drivers without CDP sessions."""
    try:
        session = await browser.new_browser_cdp_session()
        try:
            info = await session.send("Browser.getVersion")
        finally:
            try:
                await session.detach()
            except Exception:
                pass
        native = info.get("userAgent") if isinstance(info, dict) else None
        if isinstance(native, str) and native:
            return native
    except Exception:
        pass
    try:
        context = await browser.new_context()
        try:
            native = await (await context.new_page()).evaluate("navigator.userAgent")
        finally:
            await context.close()
        return native if isinstance(native, str) and native else None
    except Exception:
        return None


def unheadless_user_agent(native: str, *, reduce_version: bool = False) -> Optional[str]:
    """``native`` with the ``HeadlessChrome`` token changed to ``Chrome`` (version reduced to ``<major>.0.0.0`` when asked,
    as Chrome's own UA reduction does); ``None`` when ``native`` carries no such token."""
    if "HeadlessChrome" not in native:
        return None
    swapped = native.replace("HeadlessChrome", "Chrome")
    return re.sub(r"(Chrome/\d+)(?:\.\d+)+", r"\1.0.0.0", swapped) if reduce_version else swapped


async def user_agent_override(browser: Any, *, local: bool, headless: bool, swap_only: bool = False) -> Optional[str]:
    """The user agent to set on contexts of ``browser`` so it stops saying ``HeadlessChrome``, or ``None`` to leave the
    browser's own alone (a headed browser already reports a clean agent, so nothing is overridden there).

    ``local`` browsers (launched by us) get ``browser_user_agent(browser.version)``: Chrome's reduced format with the host's
    OS token. ``swap_only`` (patchright) changes just the token of the browser's own agent. A remote browser (``cdp_url``)
    gets its *own* agent with the token swapped and the version reduced, so the OS comes from the remote machine."""
    native = await native_user_agent(browser)
    if native is None:                      # cannot ask: a headless local Chromium is known to say HeadlessChrome
        return derived_user_agent(getattr(browser, "version", None)) if (local and headless and not swap_only) else None
    if "HeadlessChrome" not in native:
        return None
    if swap_only:
        return unheadless_user_agent(native)
    if local:
        return derived_user_agent(getattr(browser, "version", None)) or unheadless_user_agent(native, reduce_version=True)
    return unheadless_user_agent(native, reduce_version=True)


def screen_for_new_headless(viewport: Optional[dict[str, int]]) -> dict[str, int]:
    """A desktop-sized ``screen`` for contexts of Chrome's new headless, so ``outerHeight`` (viewport plus chrome) never
    exceeds ``screen.height``."""
    vw = (viewport or {}).get("width", 1280)
    vh = (viewport or {}).get("height", 720)
    return {"width": max(1920, vw), "height": max(1080, vh + 120)}


class BaseFetcher(ABC):
    """Abstract interface implemented by all fetcher tiers.

    Implementations return HTTP error statuses as normal ``FetchResult`` objects and raise
    ``NetworkError`` subclasses only for transport failures. Retry and escalation decisions are
    made by ``OmniClient``.
    """

    #: Escalation tier (1 = HTTP, 2 = browser, 3 = stealth). Informational for custom fetchers.
    tier: int = 1

    @abstractmethod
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
        **kwargs: Any,
    ) -> FetchResult:
        """Fetch a URL and return a standardized FetchResult."""

    @abstractmethod
    async def close(self) -> None:
        """Release underlying connections and browser resources."""

    async def __aenter__(self) -> "BaseFetcher":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()


def keep_raw_body(result: FetchResult, body: bytes) -> None:
    """Attach the undecoded response bytes as ``result._body`` (private; only for ``fetch(keep_body=True)``)."""
    result._body = body


def require_get(method: str) -> None:
    """The browser tiers only navigate (a GET): quietly turning a POST into a GET would fetch something else."""
    if str(method).upper() != "GET":
        raise ConfigError(f"the browser tiers can only do GET, not {str(method).upper()}: use the HTTP tier (tier=1)")


def playwright_proxy(proxy: Optional[str]) -> Optional[dict[str, str]]:
    """Playwright's proxy dict (auth split out) for any proxy string ``parse_proxy`` accepts; ``ConfigError`` for bad input
    and for a SOCKS proxy with credentials, which Chromium cannot use."""
    return parse_proxy(proxy).playwright() if proxy else None


class LeasedCache:
    """Objects kept per key (a browser context per proxy, an HTTP client per proxy) with a cap: the least recently used one
    is closed to make room, never one that is in use. While all are in use the cap is exceeded until one is returned."""

    def __init__(self, items: dict, limit: int, close: Callable[[Any], Awaitable[Any]]):
        if limit < 1:
            raise ConfigError(f"the cache limit must be at least 1, got {limit!r}")
        self.items = items              # least recently used first
        self.limit = limit
        self._close = close
        self._leases: dict[int, int] = {}
        self._lock = asyncio.Lock()     # one creation at a time: two fetches of one key must not both build it

    async def lease(self, key: Any, create: Callable[[], Awaitable[Any]]) -> Any:
        async with self._lock:
            item = self.items.pop(key, None)
            if item is None:
                item = await create()
            self.items[key] = item
            self._leases[id(item)] = self._leases.get(id(item), 0) + 1
        try:
            await self._trim()
        except BaseException:           # cancelled while closing an old one: the caller never gets ``item`` to return it
            self._leases[id(item)] -= 1
            raise
        return item

    async def release(self, item: Any) -> None:
        left = self._leases.pop(id(item), 0) - 1
        if left > 0:
            self._leases[id(item)] = left
        await self._trim()

    async def _trim(self) -> None:
        extra = len(self.items) - self.limit
        if extra <= 0:
            return
        victims = [key for key, item in self.items.items() if not self._leases.get(id(item))][:extra]
        for item in [self.items.pop(key) for key in victims]:       # all removed before the first await
            try:
                await self._close(item)
            except Exception:  # pragma: no cover - best effort: it is being thrown away
                pass

    def clear(self) -> None:
        self.items.clear()
        self._leases.clear()
