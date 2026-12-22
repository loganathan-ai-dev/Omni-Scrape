"""Session state: a Playwright *storage state* (cookies, localStorage, IndexedDB) saved by a person and reused by the fetchers.

A state file is what ``omniscrape session`` / ``record_session`` writes and what ``DynamicFetcher(storage_state=...)``,
``StealthFetcher(storage_state=...)`` and ``OmniClient(state=...)`` read. It is Playwright's own format::

    {"cookies": [{"name", "value", "domain", "path", "expires", "httpOnly", "secure", "sameSite"}, ...],
     "origins": [{"origin": "https://shop.example", "localStorage": [{"name", "value"}, ...], "indexedDB": [...]}]}

It holds **login cookies**: treat it like a password (owner-only file, never commit or share it). Nothing in this module
puts a cookie *value* into a log line or an exception message.
"""

import inspect
import json
import os
import tempfile
import time
from copy import deepcopy
from pathlib import Path
from typing import Any, Optional, Union
from urllib.parse import urlsplit

from omniscrape.exceptions import ConfigError
from omniscrape.fetchers.cookies import _PLAYWRIGHT_KEYS, _default_path, _is_ip, browser_cookies
from omniscrape.observability.logging import get_logger

logger = get_logger("omniscrape.fetchers.state")

StateSource = Union[str, "os.PathLike[str]", dict]


# ------------------------------------------------------------------------------------------------------ loading
def load_storage_state(source: StateSource) -> dict[str, Any]:
    """Read and validate a storage state from a file path or an already parsed dict.

    Returns ``{"cookies": [...], "origins": [...]}`` (a private copy). Raises ``ConfigError`` for a missing or unreadable
    file, bad JSON, or JSON that is not a storage state; the message names the file and the problem, never a cookie value."""
    if isinstance(source, dict):
        label, data = "storage state", deepcopy(source)
    else:
        path = Path(os.fspath(source)).expanduser()
        label = f"session state file {path}"
        try:
            raw = path.read_text(encoding="utf-8-sig")      # a BOM (Notepad, PowerShell) is not part of the JSON
        except FileNotFoundError:
            raise ConfigError(f"{label} does not exist; record one with: omniscrape session URL --save {path}") from None
        except (OSError, UnicodeDecodeError) as exc:
            raise ConfigError(f"{label} cannot be read ({type(exc).__name__})") from None
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:          # its message carries a position, never the document's text
            raise ConfigError(f"{label} is not valid JSON ({exc.msg} at line {exc.lineno}, column {exc.colno})") from None
    return _validated(data, label)


def _validated(data: Any, label: str) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ConfigError(f"{label} must be a JSON object with 'cookies' and 'origins' lists, not {type(data).__name__}")
    if "cookies" not in data and "origins" not in data:
        raise ConfigError(f"{label} has neither 'cookies' nor 'origins': it is not a Playwright storage state")
    cookies = data.get("cookies", [])
    origins = data.get("origins", [])
    if not isinstance(cookies, list):
        raise ConfigError(f"{label}: 'cookies' must be a list")
    if not isinstance(origins, list):
        raise ConfigError(f"{label}: 'origins' must be a list")
    for index, cookie in enumerate(cookies):
        _validate_cookie(cookie, f"{label}: cookies[{index}]")
    for index, origin in enumerate(origins):
        where = f"{label}: origins[{index}]"
        if not (isinstance(origin, dict) and isinstance(origin.get("origin"), str)):
            raise ConfigError(f"{where} must be an object with a string 'origin'")
        items = origin.get("localStorage", [])
        if not isinstance(items, list):
            raise ConfigError(f"{where}.localStorage must be a list")
        for position, item in enumerate(items):
            if not (isinstance(item, dict) and isinstance(item.get("name"), str) and isinstance(item.get("value"), str)):
                raise ConfigError(f"{where}.localStorage[{position}] must be an object with string 'name' and 'value'")
    return {**data, "cookies": cookies, "origins": origins}


_SAMESITE_VALUES = ("Strict", "Lax", "None")


def _validate_cookie(cookie: Any, where: str) -> None:
    """Raise ``ConfigError`` (naming ``where``, never a value) for a cookie Playwright would refuse later with a raw error."""
    if not (isinstance(cookie, dict) and isinstance(cookie.get("name"), str) and isinstance(cookie.get("value"), str)):
        raise ConfigError(f"{where} must be an object with string 'name' and 'value' and a 'domain'")
    domain, url = cookie.get("domain"), cookie.get("url")
    if not ((isinstance(domain, str) and domain.strip()) or (isinstance(url, str) and url.strip())):
        raise ConfigError(f"{where} needs a non-empty string 'domain' (or a 'url')")
    if isinstance(domain, str) and domain.startswith(".") and "." not in domain.strip("."):
        raise ConfigError(f"{where} has the domain {domain!r}, which would cover every site under that suffix; "
                          "use the site's own domain")
    expires = cookie.get("expires")
    if "expires" in cookie and (isinstance(expires, bool) or not isinstance(expires, (int, float))):
        raise ConfigError(f"{where}: 'expires' must be a number (seconds since the epoch, or -1 for a session cookie)")
    if "sameSite" in cookie and cookie["sameSite"] not in _SAMESITE_VALUES:
        raise ConfigError(f"{where}: 'sameSite' must be one of {', '.join(_SAMESITE_VALUES)}")
    if "path" in cookie and not isinstance(cookie["path"], str):
        raise ConfigError(f"{where}: 'path' must be a string")
    for flag in ("httpOnly", "secure"):
        if flag in cookie and not isinstance(cookie[flag], bool):
            raise ConfigError(f"{where}: '{flag}' must be true or false")


def describe_state(state: dict[str, Any]) -> str:
    """``"3 cookies, 1 origin with localStorage"``: counts only, safe to log."""
    cookies = len(state.get("cookies", []))
    stored = sum(1 for o in state.get("origins", []) if o.get("localStorage") or o.get("indexedDB"))
    return f"{cookies} cookie{'s' if cookies != 1 else ''}, {stored} origin{'s' if stored != 1 else ''} with stored data"


# ------------------------------------------------------------------------------------------------------ tier 1
def _cookie_scope(cookie: dict[str, Any]) -> tuple[str, bool, str]:
    """``(domain, host_only, path)`` of a state cookie. Playwright writes ``.example.com`` for a domain cookie and
    ``example.com`` for a host-only one; a hand-written cookie with only a ``url`` is host-only for that URL."""
    domain = cookie.get("domain")
    if isinstance(domain, str) and domain:
        raw_path = cookie.get("path")
        path = raw_path if isinstance(raw_path, str) and raw_path.startswith("/") else "/"
        return domain.lower().lstrip("."), not domain.startswith("."), path
    parts = urlsplit(str(cookie.get("url") or ""))
    return (parts.hostname or "").lower(), True, _default_path(parts.path)


def _path_matches(cookie_path: str, request_path: str) -> bool:
    """RFC 6265 path-match: equal, or a prefix that ends at a ``/`` boundary."""
    if cookie_path == request_path:
        return True
    if not request_path.startswith(cookie_path):
        return False
    return cookie_path.endswith("/") or request_path[len(cookie_path)] == "/"


def matching_state_cookies(cookies: list[dict[str, Any]], url: str, *, now: Optional[float] = None) -> list[dict[str, Any]]:
    """The cookies of a state that a browser would send to ``url``, as whole cookie dicts (scope and flags intact).

    * domain: a ``.example.com`` cookie matches ``example.com`` and every subdomain; a host-only cookie matches that exact
      host (and an IP address only ever matches exactly). A domain cookie for a bare TLD (``.com``) matches nothing but
      itself as a host: there is no public-suffix list, so a multi-label suffix such as ``co.uk`` is *not* caught;
    * path: the cookie's path must be a prefix of the request path on a ``/`` boundary;
    * ``secure`` cookies are sent only over ``https``;
    * a cookie whose ``expires`` is in the past is dropped (``-1`` / ``0`` / missing means a session cookie, which a person
      saved while it was alive).

    Ordered least specific path first, so that when two share a name the most specific one comes last."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if not host:
        return []
    request_path = parts.path or "/"
    https = parts.scheme.lower() == "https"
    now = time.time() if now is None else now
    ip = _is_ip(host)
    picked: list[tuple[int, dict[str, Any]]] = []
    for cookie in cookies:
        name, value = cookie.get("name"), cookie.get("value")
        if not name or not isinstance(name, str) or not isinstance(value, str):
            continue
        expires = cookie.get("expires")
        if isinstance(expires, (int, float)) and not isinstance(expires, bool) and expires > 0 and expires <= now:
            continue
        if cookie.get("secure") and not https:
            continue
        domain, host_only, path = _cookie_scope(cookie)
        if not domain:
            continue
        if host_only or ip:
            if host != domain:
                continue
        elif host == domain:
            pass
        elif "." not in domain or not host.endswith("." + domain):   # a domain cookie for a bare TLD ("com") covers every site
            continue
        if not _path_matches(path, request_path):
            continue
        picked.append((len(path), cookie))
    return [cookie for _, cookie in sorted(picked, key=lambda item: item[0])]


def cookies_for_url(cookies: list[dict[str, Any]], url: str, *, now: Optional[float] = None) -> dict[str, str]:
    """The ``name -> value`` cookies of a state that a browser would send to ``url`` (see ``matching_state_cookies`` for the
    rules). When two cookies share a name, the one with the longest (most specific) path wins, as in a browser's ``Cookie``
    header. Tier 1 uses ``matching_state_cookies`` instead, to keep each cookie's real scope across redirects."""
    return {cookie["name"]: cookie["value"] for cookie in matching_state_cookies(cookies, url, now=now)}


# ------------------------------------------------------------------------------------------------------ browser tiers
def playwright_cookies(state: dict[str, Any], *, now: Optional[float] = None) -> list[dict[str, Any]]:
    """The state's cookies as ``context.add_cookies`` takes them, minus the ones that have already expired."""
    now = time.time() if now is None else now
    out = []
    for cookie in state.get("cookies", []):
        expires = cookie.get("expires")
        if isinstance(expires, (int, float)) and expires > 0 and expires <= now:
            continue
        out.append({k: cookie[k] for k in _PLAYWRIGHT_KEYS if k in cookie})
    return out


def supports_indexed_db(api: Any) -> bool:
    """Whether the Playwright (or patchright) module ``api`` can save IndexedDB with a storage state (Playwright >= 1.51)."""
    try:
        return "indexed_db" in inspect.signature(api.BrowserContext.storage_state).parameters
    except (AttributeError, TypeError, ValueError):
        return False


def state_for_context(state: dict[str, Any], *, indexed_db: bool) -> dict[str, Any]:
    """``state`` as ``new_context(storage_state=...)`` takes it; the ``indexedDB`` entries are left out where the installed
    Playwright does not know them (< 1.51)."""
    if indexed_db or not any("indexedDB" in o for o in state.get("origins", [])):
        return state
    return {**state, "origins": [{k: v for k, v in o.items() if k != "indexedDB"} for o in state["origins"]]}


def _cookie_slot(cookie: dict[str, Any]) -> tuple[str, str, str]:
    """``(name, domain, path)``: how a browser tells two cookies apart (the domain compared without a leading dot)."""
    domain, _host_only, path = _cookie_scope(cookie)
    return str(cookie.get("name")), domain, path


async def _not_held(context: Any, cookies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``cookies`` without those the context already holds (same name, domain and path)."""
    if not cookies:
        return []
    try:
        held = {_cookie_slot(c) for c in await context.cookies()}
    except Exception:                                   # an odd context: seed everything, as a first launch would
        return cookies
    return [c for c in cookies if _cookie_slot(c) not in held]


async def cookies_for_context(context: Any, cookies: Optional[dict[str, str]], session_cookies: Optional[list[dict[str, Any]]],
                              url: str, *, persistent: bool) -> list[dict[str, Any]]:
    """What a browser tier adds to ``context`` before a fetch of ``url``: ``browser_cookies(cookies, session_cookies, url)``.

    A **persistent profile** keeps its own, newer copy of every cookie (the site rotated it during an earlier run), so the
    cookies carried from the previous tier (``session_cookies``, and their plain ``cookies`` entries) only seed names the
    profile lacks and never overwrite one. ``cookies`` the caller passed themselves are an explicit choice and still win."""
    if not persistent:
        return browser_cookies(cookies, session_cookies, url)
    carried = {c["name"] for c in session_cookies or []}
    explicit = {k: v for k, v in (cookies or {}).items() if k not in carried}
    return browser_cookies(explicit, await _not_held(context, list(session_cookies or [])), url)


async def apply_state_to_persistent(context: Any, state: dict[str, Any]) -> None:
    """Seed a persistent profile from a state. Playwright's ``launch_persistent_context`` takes no ``storage_state`` and
    ``set_storage_state`` would wipe the profile, so only cookies are added, and **only the ones the profile does not already
    hold** (same name, domain and path): the profile's own copy is newer than the saved file (the site rotated it during an
    earlier run), so the state seeds the profile and never overwrites it. localStorage / IndexedDB need a regular
    (non-persistent) context, and a state that has some says so once on stderr."""
    cookies = await _not_held(context, playwright_cookies(state))
    if cookies:
        await context.add_cookies(cookies)
    stored = sum(1 for o in state.get("origins", []) if o.get("localStorage") or o.get("indexedDB"))
    if stored:
        logger.warning(f"storage_state has localStorage/IndexedDB for {stored} origin(s), which a persistent profile "
                       "(user_data_dir) cannot load: only the cookies were applied. Use a regular context to load all of it")


# ------------------------------------------------------------------------------------------------------ saving
async def capture_state(context: Any) -> dict[str, Any]:
    """``context.storage_state()`` with IndexedDB where Playwright (>= 1.51) supports it, without it on older versions."""
    try:
        has_flag = "indexed_db" in inspect.signature(context.storage_state).parameters
    except (TypeError, ValueError):
        has_flag = False
    if has_flag:
        try:
            return dict(await context.storage_state(indexed_db=True))
        except TypeError:
            pass
    return dict(await context.storage_state())


def check_state_target(path: Union[str, "os.PathLike[str]"]) -> tuple[Path, bool]:
    """Check, before anything is written, that ``path`` can take a session state. Returns ``(target, replaces)``, where
    ``replaces`` says an earlier valid state is there and will be replaced.

    Raises ``ConfigError`` when the target is a symlink (it would silently write somewhere else), a directory, a file that is
    not a storage state (a ``--save pyproject.toml`` typo must not destroy it; an empty file is fine), or a place that
    cannot be written (probed with a throwaway file in the same folder). Called before a browser opens, so a login is not
    lost at save time."""
    target = Path(os.fspath(path)).expanduser()
    if target.is_symlink():
        raise ConfigError(f"{target} is a symbolic link; pass the path it points to, so the session is not written somewhere "
                          "unexpected")
    if target.is_dir():
        raise ConfigError(f"{target} is a directory; give a file name such as {target / 'state.json'}")
    replaces = False
    if target.exists():
        try:
            empty = target.stat().st_size == 0
        except OSError:
            empty = False
        if not empty:
            try:
                load_storage_state(target)
            except ConfigError as exc:
                raise ConfigError(f"{target} already exists and is not a session state ({exc}); refusing to overwrite it. "
                                  "Pick another file name") from None
            replaces = True
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        probe_fd, probe = tempfile.mkstemp(prefix=".omniscrape-probe-", dir=target.parent)
        os.close(probe_fd)
        os.unlink(probe)
    except OSError as exc:
        raise ConfigError(f"cannot write to {target.parent} ({type(exc).__name__}); choose a writable folder for --save") from None
    return target, replaces


def write_state_file(path: Union[str, "os.PathLike[str]"], state: dict[str, Any]) -> Path:
    """Write ``state`` as JSON, atomically and readable by its owner only.

    The document goes to a temporary file in the same folder (mode ``0o600`` on POSIX), is flushed and fsynced, then moved
    over ``path`` with ``os.replace``, so a crash never leaves half a file. Refuses (``ConfigError``) to overwrite a file that
    is not a storage state or to follow a symlink (see ``check_state_target``); replacing an earlier valid state is allowed
    and said on stderr. On Windows the file keeps the access rights of its folder, so keep it in a folder only you can read
    (and not one that syncs to the cloud: it holds every cookie of the session)."""
    target, replaces = check_state_target(path)
    if replaces:
        logger.warning(f"replacing the earlier session state in {target}")
    fd, tmp_name = tempfile.mkstemp(prefix=".omniscrape-state-", suffix=".tmp", dir=target.parent)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1
            json.dump(state, handle, indent=2, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        if fd != -1:
            os.close(fd)
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return target


async def save_context_state(context: Any, path: Union[str, "os.PathLike[str]"]) -> Path:
    """Save the storage state of a live ``context`` to ``path`` (owner-only, see ``write_state_file``)."""
    return write_state_file(path, await capture_state(context))
