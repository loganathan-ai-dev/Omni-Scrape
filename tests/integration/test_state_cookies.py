"""Tier-1 session-state cookies across redirects, against local servers (no browser, no internet).

``OmniClient(state=...)`` hands the HTTP tier the matching state cookies with their real scope (host-only / domain, path,
``Secure``). libcurl then applies the usual cookie rules on every redirect hop: a ``/account`` cookie is not re-sent to
``/other``, and a ``Secure`` cookie never goes out on an ``http://`` hop. Before, they became a plain name->value dict that
libcurl re-sent on every same-host hop.
"""

import socket
import ssl
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from omniscrape.client import OmniClient


def _lan_ip():
    """This machine's non-loopback address (found without sending anything), or ``None`` on a host with no network."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("10.255.255.255", 1))
        ip = probe.getsockname()[0]
    except OSError:
        return None
    finally:
        probe.close()
    return None if ip.startswith("127.") or ip == "0.0.0.0" else ip


def _server(host, redirects, seen, tls=None):
    """An HTTP(S) server that records ``(path, Cookie)`` and answers ``redirects[path]`` with a 302, else 200."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):  # noqa: N802
            seen.append((self.path, self.headers.get("Cookie", "")))
            if self.path in redirects:
                self.send_response(302)
                self.send_header("Location", redirects[self.path]())
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = b"<!doctype html><html><head><title>ok</title></head><body><p>" + b"plain text " * 80 + b"</p></body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer((host, 0), Handler)
    if tls is not None:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(*tls)
        server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _cookie(name, value, domain, path="/", secure=False):
    return {"name": name, "value": value, "domain": domain, "path": path, "expires": -1, "httpOnly": True,
            "secure": secure, "sameSite": "Lax"}


def _names(cookie_header):
    return sorted(part.split("=")[0].strip() for part in cookie_header.split(";") if part.strip())


async def test_a_path_scoped_state_cookie_is_not_sent_to_the_redirect_target_on_the_same_host():
    seen = []
    server = _server("127.0.0.1", {"/account/x": lambda: "/other"}, seen)
    try:
        port = server.server_address[1]
        state = {"cookies": [_cookie("acct", "A", "localhost", "/account"), _cookie("root", "R", "localhost")], "origins": []}
        async with OmniClient(retries=0, state=state) as client:
            result = await client.fetch(f"http://localhost:{port}/account/x", tier=1)
        assert result.url.endswith("/other") and result.status_code == 200
        assert [(path, _names(cookie)) for path, cookie in seen] == [("/account/x", ["acct", "root"]), ("/other", ["root"])]
    finally:
        server.shutdown()
        server.server_close()


async def test_a_state_cookie_for_localhost_is_sent_at_tier_1():
    """curl_cffi maps a dict cookie's host to ``localhost.local``: a cookie for a dotless host was never sent."""
    seen = []
    server = _server("127.0.0.1", {}, seen)
    try:
        port = server.server_address[1]
        state = {"cookies": [_cookie("lh", "L", "localhost")], "origins": []}
        async with OmniClient(retries=0, state=state) as client:
            await client.fetch(f"http://localhost:{port}/page", tier=1)
            await client.fetch(f"http://localhost:{port}/page", tier=1, cookies={"mine": "M"})
        assert _names(seen[0][1]) == ["lh"] and _names(seen[1][1]) == ["lh", "mine"]       # caller cookies reach a dotless host too
    finally:
        server.shutdown()
        server.server_close()


async def test_a_host_only_state_cookie_does_not_follow_a_redirect_to_another_host():
    seen_a, seen_b = [], []
    other = _server("127.0.0.1", {}, seen_b)
    server = _server("127.0.0.1", {"/hop": lambda: f"http://127.0.0.1:{other.server_address[1]}/echo"}, seen_a)
    try:
        state = {"cookies": [_cookie("sid", "S", "localhost")], "origins": []}
        async with OmniClient(retries=0, state=state) as client:
            await client.fetch(f"http://localhost:{server.server_address[1]}/hop", tier=1)
        assert _names(seen_a[0][1]) == ["sid"] and seen_b == [("/echo", "")]       # 127.0.0.1 is another host than localhost
    finally:
        for s in (server, other):
            s.shutdown()
            s.server_close()


def _self_signed(directory, ip):
    cryptography = pytest.importorskip("cryptography")
    del cryptography
    import datetime
    import ipaddress

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, ip)])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1)
            .not_valid_before(datetime.datetime(2020, 1, 1)).not_valid_after(datetime.datetime(2040, 1, 1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(ip))]), False)
            .sign(key, hashes.SHA256()))
    cert_path, key_path = f"{directory}/cert.pem", f"{directory}/key.pem"
    with open(cert_path, "wb") as handle:
        handle.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(key_path, "wb") as handle:
        handle.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                       serialization.NoEncryption()))
    return cert_path, key_path


async def test_a_secure_state_cookie_is_never_sent_on_an_http_hop_after_an_https_request():
    """https -> redirect to http on the same host. libcurl treats loopback as a secure context, so this uses this machine's
    LAN address; it is skipped on a host without one."""
    ip = _lan_ip()
    if ip is None:
        pytest.skip("this machine has no non-loopback address, and libcurl sends Secure cookies to loopback over http")
    seen_http, seen_https = [], []
    plain = _server(ip, {}, seen_http)
    with tempfile.TemporaryDirectory() as tmp:
        tls = _self_signed(tmp, ip)
        secure = _server(ip, {"/down": lambda: f"http://{ip}:{plain.server_address[1]}/echo"}, seen_https, tls=tls)
        try:
            state = {"cookies": [_cookie("sec", "S", ip, secure=True), _cookie("plain", "P", ip)], "origins": []}
            async with OmniClient(retries=0, state=state, fetcher_options={1: {"verify": False}}) as client:
                result = await client.fetch(f"https://{ip}:{secure.server_address[1]}/down", tier=1)
            assert result.status_code == 200
            assert _names(seen_https[0][1]) == ["plain", "sec"]               # over https both go
            assert _names(seen_http[0][1]) == ["plain"]                         # the Secure one never goes out in cleartext
        finally:
            for s in (secure, plain):
                s.shutdown()
                s.server_close()
