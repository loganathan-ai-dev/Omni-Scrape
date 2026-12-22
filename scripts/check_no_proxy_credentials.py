#!/usr/bin/env python
"""Fail when a git-tracked text file holds proxy credentials.

    python scripts/check_no_proxy_credentials.py            # every file git tracks
    python scripts/check_no_proxy_credentials.py FILE ...   # just these

Looks for ``scheme://user:pass@host``, ``user:pass@host:port`` and ``host:port:user:pass``. Only the file and line are
printed, never the match: CI logs are often public. Documentation examples pass: placeholder passwords (``pass``,
``<password>``, ``{password}``, ``$PROXY_PASS``), reserved example hosts (``example.com``, ``*.test``, ``127.0.0.1``,
203.0.113.0/24 and the other documentation networks), or a line marked ``proxy-example``. Stdlib only.
"""

import ipaddress
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MARKER = "proxy-example"
ALLOWED = ("us%3Aer:p%40ss%2Fword@10.0.0.1",)       # made-up examples already in the repository (matched exactly)

_HOST = r"(?P<host>\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*)"
_DOTTED = r"(?P<host>\[[0-9A-Fa-f:.]+\]|(?:\d{1,3}\.){3}\d{1,3}|(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})"
PATTERNS = (
    re.compile(r"(?i:https?|socks4a?|socks5h?)://(?P<user>[^\s/'\"`<>@:]*):(?P<password>[^\s/'\"`]+)@" + _HOST),
    re.compile(r"(?<![\w./%+-])(?P<user>[A-Za-z0-9._%+-]+):(?P<password>[^\s:/'\"`@]+)@" + _DOTTED + r":\d{2,5}(?!\d)"),
    re.compile(r"(?<![\w.:-])" + _DOTTED + r":\d{2,5}:(?P<user>[^\s:'\"`,|]+):(?P<password>[^\s'\"`,|]+)"),
)
_PLACEHOLDERS = {"pass", "password", "passwd", "pwd", "pw", "secret", "xxx", "xxxx", "changeme", "yourpassword",
                 "your_password", "proxypass", "proxy_password"}
_EXAMPLE_SUFFIXES = (".example", ".test", ".invalid", ".localhost", "example.com", "example.org", "example.net")
_DOC_NETWORKS = tuple(ipaddress.ip_network(n) for n in
                      ("127.0.0.0/8", "::1/128", "192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "2001:db8::/32"))


def _example_host(host: str) -> bool:
    host = host.strip("[]").lower()
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host == "localhost" or host.endswith(_EXAMPLE_SUFFIXES)
    return any(address in network for network in _DOC_NETWORKS)


_VARIABLE = re.compile(r"<[^<>]*>|\$\{?[A-Za-z_]\w*\}?|%[A-Za-z_]\w*%|%s|\{[^{}]*\}")


def _placeholder(password: str) -> bool:
    """A stand-in: a usual word, ``<name>``, ``$NAME``, ``%NAME%``, ``{name}`` or ``***``."""
    return (password.lower().strip(".)]") in _PLACEHOLDERS or "***" in password
            or _VARIABLE.fullmatch(password.rstrip(".)]")) is not None)


def findings(text: str) -> list[int]:
    """The line numbers of ``text`` that hold what looks like a real proxy credential."""
    found = []
    for number, line in enumerate(text.split("\n"), 1):
        if MARKER in line or ":" not in line:
            continue
        for allowed in ALLOWED:
            line = line.replace(allowed, "")
        for pattern in PATTERNS:
            if any(not (_placeholder(m["password"]) or _example_host(m["host"])) for m in pattern.finditer(line)):
                found.append(number)
                break
    return found


def read_text(path: Path) -> str:
    """The text of a file, ``""`` for a binary one."""
    data = path.read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    return "" if b"\0" in data[:8192] else data.decode("utf-8", "replace")


def tracked_files() -> list[Path]:
    listed = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
    return [ROOT / name for name in listed.decode("utf-8", "replace").split("\0") if name]


def main(argv: list[str]) -> int:
    files = [Path(a) for a in argv] or tracked_files()
    bad = [f"{path}:{line}" for path in files if path.is_file() for line in findings(read_text(path))]
    if not bad:
        return 0
    print("proxy credentials found (the content is not shown):", file=sys.stderr)
    for place in bad:
        print(f"  {place}", file=sys.stderr)
    print(f"Remove them and change the password. For a made-up example use a placeholder, or mark the line '{MARKER}'.",
          file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
