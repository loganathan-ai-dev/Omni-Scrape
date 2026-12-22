"""Structured cookies: what a response's ``Set-Cookie`` lines say, and how they reach a browser context.

Tier 1 reads the *final* response's ``Set-Cookie`` lines, so the cookie jar it hands to the browser tiers has the scope the
server gave each cookie (path, ``Secure``, ``HttpOnly``) and leaves out what that response deleted. The browser tiers
fill the same jar from ``context.cookies()``. ``FetchResult.cookies`` (a plain ``name -> value`` dict) is unchanged.
"""

import ipaddress
import time
from email.utils import parsedate_to_datetime
from typing import Any, Iterable, Optional
from urllib.parse import urlsplit

# The keys Playwright's ``add_cookies`` accepts next to name/value.
_PLAYWRIGHT_KEYS = ("name", "value", "domain", "path", "expires", "httpOnly", "secure", "sameSite", "url")
_SAMESITE = {"strict": "Strict", "lax": "Lax", "none": "None"}


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def _default_path(url_path: str) -> str:
    """RFC 6265 default-path: the directory of the request path (``/a/b/page`` -> ``/a/b``, ``/page`` -> ``/``)."""
    if not url_path.startswith("/") or url_path.count("/") <= 1:
        return "/"
    return url_path[: url_path.rindex("/")] or "/"


def parse_set_cookies(lines: Iterable[str], url: str, *, now: Optional[float] = None) -> tuple[list[dict[str, Any]], set[str]]:
    """``(cookies, deleted_names)`` from the ``Set-Cookie`` lines of the response of ``url``.

    ``cookies`` are Playwright-style dicts (name, value, domain, path, secure, httpOnly, expires, sameSite) in the order
    the server sent them, minus everything a later line deleted (``Max-Age <= 0`` or an ``Expires`` in the past).
    ``deleted_names`` are the names that ended up deleted and not set again. A ``Domain`` that does not cover the host is
    ignored (a browser would reject that cookie)."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    now = time.time() if now is None else now
    jar: dict[tuple[str, str, str], dict[str, Any]] = {}
    deleted: set[str] = set()
    for line in lines:
        pieces = [p.strip() for p in line.split(";")]
        name, sep, value = pieces[0].partition("=")
        name = name.strip()
        if not sep or not name:
            continue
        attrs: dict[str, Optional[str]] = {}
        for piece in pieces[1:]:
            key, eq, val = piece.partition("=")
            attrs[key.strip().lower()] = val.strip().strip('"') if eq else None
        domain_attr = (attrs.get("domain") or "").lstrip(".").lower()
        if domain_attr and not (host == domain_attr or host.endswith("." + domain_attr)):
            continue
        host_only = not domain_attr or _is_ip(host)
        domain = host if host_only else "." + domain_attr
        path = attrs.get("path") or ""
        path = path if path.startswith("/") else _default_path(parts.path)
        expires = -1.0
        gone = False
        max_age = attrs.get("max-age")
        if max_age is not None:
            try:
                seconds = int(max_age)
                gone, expires = seconds <= 0, now + max(seconds, 0)
            except ValueError:
                pass
        elif attrs.get("expires"):
            try:
                stamp = parsedate_to_datetime(attrs["expires"] or "").timestamp()
                gone, expires = stamp <= now, stamp
            except (TypeError, ValueError, IndexError):
                pass
        slot = (name, domain.lstrip("."), path)
        if gone:
            jar.pop(slot, None)
            deleted.add(name)
            continue
        cookie: dict[str, Any] = {"name": name, "value": value.strip('"'), "domain": domain, "path": path,
                                  "expires": expires, "httpOnly": "httponly" in attrs, "secure": "secure" in attrs}
        same_site = _SAMESITE.get((attrs.get("samesite") or "").lower())
        if same_site and (same_site != "None" or cookie["secure"]):
            cookie["sameSite"] = same_site
        jar[slot] = cookie
        deleted.discard(name)
    return list(jar.values()), deleted - {c["name"] for c in jar.values()}


def jar_from_browser(raw_cookies: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The cookies of a Playwright context (``context.cookies()``), reduced to what ``add_cookies`` accepts."""
    return [{k: c[k] for k in _PLAYWRIGHT_KEYS if k in c} for c in raw_cookies]


def synthesized_jar(cookies: dict[str, str], final_url: str) -> list[dict[str, Any]]:
    """A jar for a plain ``name -> value`` dict (a custom fetcher): host-only cookies for ``/`` of the final URL's host, so
    the scope is the whole site and ``Secure`` follows the final URL's scheme (an http -> https redirect is not repeated)."""
    parts = urlsplit(final_url)
    root = f"{parts.scheme or 'https'}://{parts.netloc}/"
    return [{"name": k, "value": v, "url": root} for k, v in cookies.items()]


def browser_cookies(cookies: Optional[dict[str, str]], jar: Optional[list[dict[str, Any]]], url: str) -> list[dict[str, Any]]:
    """What a browser tier hands to ``context.add_cookies``: the carried ``jar`` as it is, plus ``cookies`` (host-only, ``/`` of
    the requested URL's host) for the names the jar does not already cover."""
    out = [dict(c) for c in (jar or [])]
    covered = {c["name"] for c in out}
    parts = urlsplit(url)
    root = f"{parts.scheme}://{parts.netloc}/"
    out.extend({"name": k, "value": v, "url": root} for k, v in (cookies or {}).items() if k not in covered)
    return out
