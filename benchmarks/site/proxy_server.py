"""A minimal forwarding HTTP proxy for the ``crawl_proxy`` suite (plain ``http://`` targets only, stdlib asyncio).

It checks Basic ``Proxy-Authorization`` against made-up credentials, forwards the request to the target, marks it with an
``X-Bench-Proxy`` header (so the site's log shows which proxy delivered it) and closes the connection after each reply. A
"drop" proxy accepts the connection and closes it at once; a refused one is simply a port nobody listens on.
"""

import asyncio
import base64
from typing import Optional
from urllib.parse import urlsplit

VIA_HEADER = "X-Bench-Proxy"


def basic(user: str, password: str) -> str:
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


class ForwardingProxy:
    def __init__(self, proxy_id: int, user: str, password: str, delay: float = 0.0, drop: bool = False):
        self.id = proxy_id
        self.expected = basic(user, password)
        self.delay = delay
        self.drop = drop
        self._server: Optional[asyncio.AbstractServer] = None

    async def start(self, port: int) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", port)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            if self.drop:
                return
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=20)
            lines = head.decode("latin-1").split("\r\n")
            method, target, _ = lines[0].split(" ", 2)
            headers = [ln for ln in lines[1:] if ln]
            named = {ln.split(":", 1)[0].strip().lower(): ln.split(":", 1)[1].strip() for ln in headers if ":" in ln}
            if named.get("proxy-authorization") != self.expected:
                writer.write(b'HTTP/1.1 407 Proxy Authentication Required\r\nProxy-Authenticate: Basic realm="bench"\r\n'
                             b"Content-Length: 0\r\nConnection: close\r\n\r\n")
                await writer.drain()
                return
            parts = urlsplit(target)
            if parts.scheme != "http" or not parts.hostname:
                writer.write(b"HTTP/1.1 501 Not Implemented\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                await writer.drain()
                return
            length = int(named.get("content-length") or 0)
            body = await reader.readexactly(length) if length else b""
            if self.delay:
                await asyncio.sleep(self.delay)
            path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
            skip = ("proxy-authorization", "proxy-connection", "connection", "keep-alive", VIA_HEADER.lower())
            out = [f"{method} {path} HTTP/1.1"]
            out += [ln for ln in headers if ln.split(":", 1)[0].strip().lower() not in skip]
            out += [f"{VIA_HEADER}: {self.id}", "Connection: close", "", ""]
            up_reader, up_writer = await asyncio.open_connection(parts.hostname, parts.port or 80)
            try:
                up_writer.write("\r\n".join(out).encode("latin-1") + body)
                await up_writer.drain()
                while chunk := await up_reader.read(65536):
                    writer.write(chunk)
                    await writer.drain()
            finally:
                up_writer.close()
        except (TimeoutError, asyncio.IncompleteReadError, ConnectionError, ValueError, OSError):
            pass
        finally:
            writer.close()
