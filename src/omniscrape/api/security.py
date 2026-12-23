"""Who may talk to the monitoring API: the ``Host`` header, the token and the method, checked before any route runs.

The server usually listens on localhost, where a web page can reach it through DNS rebinding (the attacker's own host name
resolves to 127.0.0.1), so a request is only answered when its ``Host`` is an expected one. No CORS header is ever sent.
Standard library only: ``omniscrape serve`` imports this before it knows whether the ``api`` extra is installed."""

import hashlib
import ipaddress
import json
import os
import re
import secrets
from collections.abc import Iterable, Mapping
from typing import Any, Optional

from omniscrape.exceptions import ConfigError
from omniscrape.observability.logging import get_logger

logger = get_logger("omniscrape.api")

TOKEN_ENV = "OMNISCRAPE_API_TOKEN"
LOOPBACK_NAMES = ("localhost", "127.0.0.1", "::1")
PATHS = ("/api/defense/status", "/api/defense/domains", "/api/defense/events", "/api/defense/diagnostics")
_HOST_NAME = re.compile(r"[a-z0-9_-]+(?:\.[a-z0-9_-]+)*")
_METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
_SECURITY_HEADERS = [(b"cache-control", b"no-store"), (b"x-content-type-options", b"nosniff")]


def token_from_env(env: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """The configured token, or ``None``. A blank value counts as not set."""
    return (os.environ if env is None else env).get(TOKEN_ENV, "").strip() or None


def token_digest(token: str) -> bytes:
    """SHA-256 of the token as a client sends it. ``ConfigError`` for text that has no bytes."""
    try:
        return hashlib.sha256(token.encode("utf-8", "surrogateescape")).digest()    # undecodable bytes come back as they were
    except UnicodeError:
        raise ConfigError("the API token is not valid text") from None


def is_loopback(host: str) -> bool:
    """Whether listening on ``host`` can only be reached from this computer. An empty host means every interface."""
    name = host.strip().strip("[]").lower()
    if name == "localhost":
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def host_of(value: str) -> Optional[str]:
    """The host name of a ``Host`` header (``name``, ``name:port``, ``[v6]:port``) without its port, or ``None``."""
    if value.startswith("["):
        name, closed, rest = value[1:].partition("]")
        if not closed or (rest and not (rest[0] == ":" and rest[1:].isdigit())):
            return None
        try:
            return ipaddress.IPv6Address(name).compressed
        except ValueError:
            return None
    name, colon, port = value.partition(":")
    if colon and not port.isdigit():
        return None
    name = name.lower().rstrip(".")
    return name if len(name) <= 253 and _HOST_NAME.fullmatch(name) else None


def allowed_hosts(host: str, extra: Iterable[str] = ()) -> frozenset[str]:
    """The loopback names, the host that is listened on (unless it means "every interface") and ``extra`` (the public name
    of a reverse proxy, or this machine's address when listening on the network). ``ConfigError`` for a bad entry."""
    names = set(LOOPBACK_NAMES)
    for position, value in enumerate((host, *extra)):
        text = value.strip()
        if text.count(":") > 1 and not text.startswith("["):
            text = f"[{text}]"
        name = host_of(text)
        if name in ("0.0.0.0", "::"):
            name = None
        elif name is None and position:
            raise ConfigError("an allowed host must be a host name or an IP address (no scheme, path or wildcard)")
        if name:
            names.add(name)
    return frozenset(names)


class Guard:
    """ASGI middleware: Host, then token, then method. It also writes the access log (stderr, no query string, unknown
    paths not repeated) and turns any unexpected failure into a plain 500 that names only the exception's class."""

    def __init__(self, app: Any, *, digest: Optional[bytes], hosts: frozenset[str]):
        """``digest``: ``token_digest`` of the required token, so that the application never holds the token itself."""
        self.app = app
        self.hosts = hosts
        self._digest = digest

    def _refusal(self, scope: Mapping[str, Any]) -> Optional[tuple[int, str, list[tuple[bytes, bytes]]]]:
        headers = scope.get("headers") or []
        hosts = [value for name, value in headers if name == b"host"]
        if len(hosts) != 1 or host_of(hosts[0].decode("latin-1")) not in self.hosts:
            return 400, "Invalid Host header", []
        if self._digest is not None and not self._authorised([v for n, v in headers if n == b"authorization"]):
            return 401, "Unauthorized", [(b"www-authenticate", b"Bearer")]
        if scope["method"] != "GET":
            return 405, "Method Not Allowed", [(b"allow", b"GET")]
        return None

    def _authorised(self, values: list[bytes]) -> bool:
        scheme, _, given = (values[0] if len(values) == 1 else b"").partition(b" ")
        matches = secrets.compare_digest(hashlib.sha256(given.strip()).digest(), self._digest or b"")
        return scheme.lower() == b"bearer" and matches

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            await send({"type": "websocket.close", "code": 1008})
            return
        status = 0

        async def send_checked(message: dict[str, Any]) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message = {**message, "headers": [*message.get("headers", []), *_SECURITY_HEADERS]}
            await send(message)

        refusal = self._refusal(scope)
        if refusal:
            await _reply(send_checked, *refusal)
        else:
            try:
                await self.app(scope, receive, send_checked)
            except Exception as exc:          # the message may hold anything (a path, stored data): class name only
                logger.error("request failed", extra={"extra": {"error": type(exc).__name__}})
                if not status:
                    await _reply(send_checked, 500, "Internal Server Error", [])
        client = scope.get("client")
        logger.info("request", extra={"extra": {
            "method": scope["method"] if scope["method"] in _METHODS else "OTHER",
            "path": scope["path"] if scope["path"] in PATHS else "(other)",
            "status": status, "client": client[0] if client else None}})


async def _reply(send: Any, status: int, detail: str, headers: list[tuple[bytes, bytes]]) -> None:
    body = json.dumps({"detail": detail}).encode()
    await send({"type": "http.response.start", "status": status, "headers": [
        (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()), *headers]})
    await send({"type": "http.response.body", "body": body})
