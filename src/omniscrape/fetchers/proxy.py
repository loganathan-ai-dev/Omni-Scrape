"""Proxy strings: one parser, one masked form, and the removal of proxy passwords from error text.

``parse_proxy`` accepts ``host:port``, ``host:port:user:pass``, ``user:pass@host:port`` and ``scheme://`` URLs (http, https,
socks4, socks4a, socks5, socks5h); an IPv6 host goes in brackets. The ``host:port:user:pass`` list format is taken
literally; the URL-style forms are percent-decoded, as curl does. The result is a ``ProxyURL``: a ``str`` holding the
canonical URL (safe to hand to curl or httpx) whose ``repr`` never shows the password.

Errors name what is wrong and where, never the text that was given: it usually holds a password.
"""

import base64
import re
from typing import Any, Optional
from urllib.parse import quote, unquote

from omniscrape.exceptions import ConfigError

SCHEMES = ("http", "https", "socks4", "socks4a", "socks5", "socks5h")

_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\Z")
_IPV6 = re.compile(r"[0-9A-Fa-f.]*:[0-9A-Fa-f:.]*(?:%[A-Za-z0-9_.-]+)?\Z")
_PORT = re.compile(r"[0-9]{1,5}\Z")
_COLON_FORM = re.compile(r"(\[[^\]]*\]|[^:\[\]@/]+):([0-9]{1,5}):([^:]*):(.*)\Z")
# the userinfo of any URL inside free text (an error message, a log line)
_USERINFO = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)[^\s/?#'\"<>]+@")
_MIN_SECRET = 4        # a shorter password is only masked next to its username: replacing "a" everywhere destroys the message


class ProxyURL(str):
    """A parsed proxy. The string value is the canonical URL *with* the password; ``repr`` and ``masked`` hide it."""

    scheme: str
    host: str               # without brackets
    port: Optional[int]
    username: str           # decoded
    password: str           # decoded

    def __new__(cls, scheme: str, host: str, port: Optional[int], username: str = "", password: str = "") -> "ProxyURL":
        auth = ""
        if username or password:
            auth = quote(username, safe="") + (":" + quote(password, safe="") if password else "") + "@"
        self = super().__new__(cls, f"{scheme}://{auth}{_netloc(host, port)}")
        self.scheme, self.host, self.port, self.username, self.password = scheme, host, port, username, password
        return self

    def __reduce__(self) -> tuple[Any, ...]:
        return ProxyURL, (self.scheme, self.host, self.port, self.username, self.password)

    def __repr__(self) -> str:
        if not (self.username or self.password):
            return str.__repr__(self)
        return f"<proxy {self.masked}>"

    @property
    def id(self) -> str:
        """``host:port`` (IPv6 in brackets), for records and keys: no scheme, no credentials. A URL without a port gets
        curl's default for a proxy (443 for https, else 1080)."""
        return _netloc(self.host, self.port or (443 if self.scheme == "https" else 1080))

    @property
    def masked(self) -> str:
        """``http://203.0.113.5:8080 (user u***)``: safe to log. Without credentials it is the proxy URL itself."""
        base = f"{self.scheme}://{_netloc(self.host, self.port)}"
        if not (self.username or self.password):
            return base
        return f"{base} (user {self.username[0] if len(self.username) >= 3 else ''}***)"

    def secrets(self) -> list[str]:
        """Every spelling of this proxy's credentials that must not appear in text, longest first."""
        user, password = self.username, self.password
        found: set[str] = set()
        if password:
            encoded = quote(password, safe="")
            found |= {f"{user}:{password}", f"{quote(user, safe='')}:{encoded}", _basic(user, password)}
            found |= {s for s in (password, encoded, quote(password)) if len(s) >= _MIN_SECRET}
        elif len(user) >= 6:            # a token given as the username
            found |= {user, quote(user, safe=""), _basic(user, "")}
        return sorted(found, key=len, reverse=True)

    def playwright(self) -> dict[str, str]:
        """Playwright's proxy dict (credentials split out). Chromium cannot authenticate to a SOCKS proxy."""
        scheme = {"socks5h": "socks5", "socks4a": "socks4"}.get(self.scheme, self.scheme)
        if scheme.startswith("socks") and (self.username or self.password):
            raise ConfigError(f"the browser tiers cannot use {self.masked}: Chromium cannot authenticate to a SOCKS proxy. "
                              "Use an http or https proxy, or the HTTP tier (tier=1)")
        config = {"server": f"{scheme}://{_netloc(self.host, self.port)}"}
        if self.username or self.password:
            config["username"] = self.username
        if self.password:
            config["password"] = self.password
        return config


def parse_proxy(value: str, *, line: Optional[int] = None, where: str = "") -> ProxyURL:
    """Parse one proxy string (see the module docstring). ``ConfigError`` for bad input; it names ``line`` (or ``where``),
    never the content."""
    if isinstance(value, ProxyURL):
        return value
    parsed = _parse(value)
    if isinstance(parsed, ProxyURL):
        return parsed
    place = f" on line {line}" if line is not None else f" ({where})" if where else ""
    raise ConfigError(f"invalid proxy{place}: {parsed}")


def proxy_id(proxy: str, pool: Optional[Any] = None) -> str:
    """The stable, credential-free id of a proxy: ``host:port``, or ``host:port#n`` for the n-th proxy of ``pool`` (a
    ``ProxyPoolManager``) on one ``host:port``. ``ConfigError`` for something that is not a proxy."""
    return pool.proxy_id(proxy) if pool is not None else parse_proxy(proxy).id


def _parse(value: Any) -> "ProxyURL | str":
    """The proxy, or the reason it is not one. Reasons are fixed texts: they never quote the input."""
    if not isinstance(value, str):
        return "a proxy must be a string"
    text = value.strip()
    if not text:
        return "it is empty"
    if any(ord(c) < 32 or ord(c) == 127 for c in text):
        return "it contains control characters"
    scheme, sep, rest = text.partition("://")
    if sep:
        scheme = scheme.lower()
        if scheme not in SCHEMES:
            return f"unsupported scheme (use one of {', '.join(SCHEMES)})"
        rest = rest[:-1] if rest.endswith("/") else rest
        colon = _COLON_FORM.match(rest)
        userinfo, at, hostport = rest.rpartition("@")
        if colon and _two_readings(colon, userinfo, hostport):
            return _AMBIGUOUS
        if colon:
            return _from_colon_form(scheme, colon)
        return _from_userinfo(scheme, userinfo if at else "", hostport, port_required=False)
    colon = _COLON_FORM.match(text)
    userinfo, at, hostport = text.rpartition("@")
    if (colon or at) and _two_readings(colon, userinfo, hostport):
        return _AMBIGUOUS
    if colon:
        return _from_colon_form("http", colon)
    if at:
        return _from_userinfo("http", userinfo, hostport, port_required=True)
    return _from_userinfo("http", "", text, port_required=True)


_AMBIGUOUS = ("it can be read in two ways; write it as scheme://user:pass@host:port with the special characters of the user "
              "and password percent-encoded (@ is %40, : is %3A)")


def _hostlike(host: str) -> bool:
    return host.startswith("[") or "." in host or host.lower() == "localhost"


def _ends_in_port(hostport: str) -> bool:
    return not isinstance(_split_hostport(hostport, port_required=True), str)


def _two_readings(colon: "Optional[re.Match[str]]", userinfo: str, hostport: str) -> bool:
    """A wrong guess would look up part of a password or a username as a host name, so an unclear line is refused: a line that
    fits both ``host:port:user:pass`` and ``user:pass@host:port``, and the reversed ``user:pass:host:port`` / ``host:port@user:pass``
    lists whose password is a number."""
    if colon is not None:
        if colon.group(1).startswith("[") or re.fullmatch(r"[0-9.]+", colon.group(1)):
            return False                          # an IP address comes first: that is no username
        if userinfo and _ends_in_port(hostport):
            return True
        return _hostlike(colon.group(3)) and _PORT.match(colon.group(4)) is not None
    host = hostport.partition(":")[0]
    return not _hostlike(host) and _hostlike(userinfo.partition(":")[0]) and _ends_in_port(userinfo)


def _from_colon_form(scheme: str, match: "re.Match[str]") -> "ProxyURL | str":
    hostport = _split_hostport(f"{match.group(1)}:{match.group(2)}", port_required=True)
    if isinstance(hostport, str):
        return hostport
    return ProxyURL(scheme, hostport[0], hostport[1], match.group(3), match.group(4))


def _from_userinfo(scheme: str, userinfo: str, hostport: str, *, port_required: bool) -> "ProxyURL | str":
    split = _split_hostport(hostport, port_required=port_required)
    if isinstance(split, str):
        return split
    user, _, password = userinfo.partition(":")
    return ProxyURL(scheme, split[0], split[1], unquote(user), unquote(password))


def _split_hostport(text: str, *, port_required: bool) -> "tuple[str, Optional[int]] | str":
    expected = "expected host:port, host:port:user:pass, user:pass@host:port or scheme://user:pass@host:port"
    if text.startswith("["):
        host, bracket, rest = text[1:].partition("]")
        if not bracket or not _IPV6.match(host) or (rest and not rest.startswith(":")):
            return "bad IPv6 address (write it as [address]:port)"
        port = rest[1:] if rest else None
    else:
        if text.count(":") > 1:
            return f"{expected}; write an IPv6 address in brackets"
        host, colon, port_text = text.partition(":")
        port = port_text if colon else None
        if not _NAME.match(host):
            return f"bad host name; {expected}"
    if port is None:
        return f"the port is missing; {expected}" if port_required else (host, None)
    if not _PORT.match(port) or not 0 < int(port) < 65536:
        return "the port must be a number from 1 to 65535"
    return host, int(port)


def _netloc(host: str, port: Optional[int]) -> str:
    host = f"[{host}]" if ":" in host else host
    return host if port is None else f"{host}:{port}"


def _basic(user: str, password: str) -> str:
    return base64.b64encode(f"{user}:{password}".encode()).decode()


# ------------------------------------------------------------------------------------------------ scrubbing
def scrub(text: str, proxy: Optional[str] = None) -> str:
    """``text`` without the userinfo of any URL in it, and without the credentials of ``proxy``."""
    text = _USERINFO.sub(r"\1***@", text)
    if proxy:
        parsed = proxy if isinstance(proxy, ProxyURL) else _parse(proxy)
        if isinstance(parsed, ProxyURL):
            for secret in parsed.secrets():
                text = text.replace(secret, "***")
    return text


def scrub_exception(exc: BaseException, proxy: Optional[str] = None) -> None:
    """``scrub`` every message held by ``exc``, its causes and its context, in place. Libraries quote the proxy they were
    given in their errors, and the chain travels with the wrapped error into tracebacks and logs."""
    pending: list[Any] = [exc]
    seen: set[int] = set()

    def clean(value: Any) -> Any:
        if isinstance(value, str):
            return scrub(value, proxy)
        if isinstance(value, bytes):
            text = value.decode("utf-8", "replace")
            cleaned = scrub(text, proxy)
            return value if cleaned == text else cleaned.encode()
        if type(value) in (tuple, list):
            items = type(value)(clean(v) for v in value)
            return value if items == value else items
        return value

    while pending:
        item = pending.pop()
        if not isinstance(item, BaseException) or id(item) in seen:
            continue
        seen.add(id(item))
        try:
            item.args = clean(item.args)
            attributes = getattr(item, "__dict__", {})
            for key, value in list(attributes.items()):
                cleaned = clean(value)
                if cleaned is not value and cleaned != value:
                    attributes[key] = cleaned
            if isinstance(item, OSError) and isinstance(item.strerror, str):
                item.strerror = scrub(item.strerror, proxy)
        except Exception:  # pragma: no cover - an exception type that refuses changes keeps its text
            pass
        pending.extend([item.__cause__, item.__context__])
