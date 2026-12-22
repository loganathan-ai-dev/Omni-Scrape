"""Local origin site and authenticating forwarding proxies (HTTP CONNECT and absolute-form) for the proxy tests.

Everything listens on 127.0.0.1 in daemon threads. The proxies send every request to the local origin, whatever host
it names, so a made-up host such as ``site.test`` works offline. The credentials are invented.
"""

import base64
import select
import socket
import socketserver
import threading
import time
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, urlsplit

USER = "tester"
PASSWORD = "Zk9#pw q/7@x:y%z"              # every character a proxy password might trip over
SITE = "http://site.test"


def spellings(user: str = USER, password: str = PASSWORD) -> list[str]:
    """The ways the password can show up in text."""
    return [password, quote(password, safe=""), quote(password), base64.b64encode(f"{user}:{password}".encode()).decode()]


class _Site(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        status, body = 200, ""
        if path == "/robots.txt":
            status, body = 404, "none"
        elif path.startswith("/page/"):
            number = int(path.rsplit("/", 1)[1])
            total = self.server.pages
            links = "".join(f'<a href="/page/{n}">p{n}</a> ' for n in (2 * number + 1, 2 * number + 2) if n < total)
            body = f"<html><title>Page {number}</title><body><h1>Page {number}</h1><p>{'words here. ' * 20}</p>{links}</body></html>"
        elif path == "/forbidden":
            status, body = 403, "<html><body>Access denied</body></html>"
        else:
            body = "<html><title>Home</title><body><h1>Home</h1><p>Hello from the local origin site.</p></body></html>"
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args) -> None:
        pass


class Origin:
    def __init__(self, pages: int = 200):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Site)
        self.server.daemon_threads = True
        self.server.pages = pages
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class _Proxy(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        proxy: Proxy = self.server.owner
        line = self.rfile.readline().decode("latin-1").split()
        headers = {}
        while True:
            header = self.rfile.readline().decode("latin-1").strip()
            if not header:
                break
            name, _, value = header.partition(":")
            headers[name.lower()] = value.strip()
        if len(line) < 3:
            return
        method, target = line[0], line[1]
        with proxy.lock:
            proxy.requests.append(f"{method} {target}")
            proxy.active += 1
            proxy.peak = max(proxy.peak, proxy.active)
        try:
            self._serve(proxy, method, target, headers)
        except OSError:
            pass
        finally:
            with proxy.lock:
                proxy.active -= 1

    def _serve(self, proxy: "Proxy", method: str, target: str, headers: dict) -> None:
        if proxy.mode == "drop":
            return
        if proxy.delay:
            time.sleep(proxy.delay)
        sent = headers.get("proxy-authorization", "")
        wanted = "Basic " + base64.b64encode(f"{proxy.user}:{proxy.password}".encode()).decode()
        if proxy.mode == "deny" or sent != wanted:
            # a rude proxy: echoes the credentials it was sent, which must never reach the caller's logs or results
            echo = base64.b64decode(sent[6:]).decode() if sent.startswith("Basic ") else ""
            self._reply(407, f"<html><body>auth required {echo} {sent}</body></html>".encode(),
                        {"Proxy-Authenticate": 'Basic realm="local"'})
            return
        with proxy.lock:
            proxy.served.append(f"{method} {target}")
        if method == "CONNECT":
            upstream = socket.create_connection(("127.0.0.1", proxy.origin_port), timeout=10)
            self.wfile.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            with upstream:
                pair = [self.connection, upstream]
                while True:
                    ready, _, _ = select.select(pair, [], [], 10)
                    if not ready:
                        return
                    for source in ready:
                        data = source.recv(65536)
                        if not data:
                            return
                        pair[1 - pair.index(source)].sendall(data)
        parts = urlsplit(target)
        upstream_http = HTTPConnection("127.0.0.1", proxy.origin_port, timeout=10)
        try:
            upstream_http.request(method, (parts.path or "/") + (f"?{parts.query}" if parts.query else ""),
                                  headers={"Host": parts.netloc})
            response = upstream_http.getresponse()
            self._reply(response.status, response.read(), {"Content-Type": response.getheader("Content-Type", "")})
        finally:
            upstream_http.close()

    def _reply(self, status: int, body: bytes, headers: dict) -> None:
        head = [f"HTTP/1.1 {status} X", f"Content-Length: {len(body)}", "Connection: close",
                *(f"{k}: {v}" for k, v in headers.items() if v)]
        self.wfile.write(("\r\n".join(head) + "\r\n\r\n").encode("latin-1") + body)


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:     # a client that gave up is not a test failure
        pass


class Proxy:
    """One local proxy. ``mode``: ``"ok"``, ``"deny"`` (407) or ``"drop"`` (closes without answering); it can be changed
    while running. ``delay`` seconds are waited before answering."""

    def __init__(self, origin_port: int, *, mode: str = "ok", delay: float = 0.0, user: str = USER,
                 password: str = PASSWORD):
        self.origin_port, self.mode, self.delay, self.user, self.password = origin_port, mode, delay, user, password
        self.requests: list[str] = []
        self.served: list[str] = []          # requests that passed authentication
        self.active = self.peak = 0
        self.lock = threading.Lock()
        self.server = _Server(("127.0.0.1", 0), _Proxy)
        self.server.owner = self
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    @property
    def line(self) -> str:
        """As in a provider's list file."""
        return f"127.0.0.1:{self.port}:{self.user}:{self.password}"

    @property
    def url(self) -> str:
        return f"http://{self.user}:{quote(self.password, safe='')}@127.0.0.1:{self.port}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class _Socks(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        proxy: SocksProxy = self.server.owner
        read = self.rfile.read
        _, count = read(2)
        read(count)
        self.wfile.write(b"\x05\x02")                          # username / password only
        _, length = read(2)
        user = read(length).decode()
        password = read(read(1)[0]).decode()
        if (user, password) != (proxy.user, proxy.password):
            self.wfile.write(b"\x01\x01")
            return
        self.wfile.write(b"\x01\x00")
        _, _, _, kind = read(4)
        host = read(read(1)[0]).decode() if kind == 3 else socket.inet_ntoa(read(4))
        read(2)
        proxy.hosts.append(host)
        self.wfile.write(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00")
        with socket.create_connection(("127.0.0.1", proxy.origin_port), timeout=10) as upstream:
            pair = [self.connection, upstream]
            while True:
                ready, _, _ = select.select(pair, [], [], 10)
                if not ready:
                    return
                for source in ready:
                    data = source.recv(65536)
                    if not data:
                        return
                    pair[1 - pair.index(source)].sendall(data)


class SocksProxy:
    """A local SOCKS5 proxy with username / password, forwarding everything to the origin."""

    def __init__(self, origin_port: int, user: str = USER, password: str = PASSWORD):
        self.origin_port, self.user, self.password = origin_port, user, password
        self.hosts: list[str] = []           # the target names the client asked for (socks5h sends names)
        self.server = _Server(("127.0.0.1", 0), _Socks)
        self.server.owner = self
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def closed_port_line() -> str:
    """A proxy line whose port nothing listens on: a dead proxy."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    return f"127.0.0.1:{port}:{USER}:{PASSWORD}"
