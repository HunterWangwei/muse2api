"""Per-account HTTP proxies and a loopback authentication relay for Chromium."""
from __future__ import annotations

import base64
from contextlib import contextmanager
import ipaddress
import selectors
import socket
import socketserver
import threading
import time
from urllib.parse import quote, unquote, urlsplit


def normalize_server(value: str) -> str:
    """Accept HTTP or SOCKS5 proxy origins; credentials use separate fields."""
    if not isinstance(value, str):
        raise ValueError("Use http://host:port, socks5://host:port or socks5h://host:port")
    try:
        parsed = urlsplit(value.strip())
        port = parsed.port if parsed.port is not None else (1080 if parsed.scheme in ("socks5", "socks5h") else 80)
        host = parsed.hostname
        if (parsed.scheme not in ("http", "socks5", "socks5h") or not host or parsed.username is not None
                or parsed.password is not None or parsed.path not in ("", "/")
                or parsed.query or parsed.fragment or not 1 <= port <= 65535
                or any(c.isspace() or ord(c) < 32 for c in value)
                or any(c in host for c in "/\\@%")):
            raise ValueError
        if ":" in host:
            host = f"[{ipaddress.IPv6Address(host)}]"
        else:
            host = host.encode("idna").decode("ascii")
        return f"{parsed.scheme}://{host}:{port}"
    except (ValueError, UnicodeError):
        raise ValueError("Use http://host:port, socks5://host:port or socks5h://host:port") from None


def split_proxy_url(value: dict) -> dict:
    """Normalize a pasted proxy URL before field validation; URL credentials take precedence."""
    raw = value.get("server")
    if not isinstance(raw, str):
        return value
    if any(ord(c) < 32 or ord(c) == 127 for c in raw):
        raise ValueError("代理地址包含非法控制字符")
    try:
        parsed = urlsplit(raw.strip())
        if parsed.username is None and parsed.password is None:
            return value
        origin = parsed._replace(netloc=parsed.netloc.rsplit("@", 1)[-1]).geturl()
        return {**value, "server": normalize_server(origin),
                "username": unquote(parsed.username or "", errors="strict"),
                "password": unquote(parsed.password or "", errors="strict")}
    except (ValueError, UnicodeError):
        raise ValueError("Invalid proxy URL; use http://user:password@host:port or socks5://user:password@host:port") from None


def public_proxy(proxy: dict | None) -> dict | None:
    if not isinstance(proxy, dict) or not proxy.get("server"):
        return None
    return {"server": proxy["server"], "username": proxy.get("username", ""),
            "has_password": bool(proxy.get("password"))}


def request_proxies(proxy: dict | None) -> dict:
    if not proxy:
        return {}
    parsed = urlsplit(proxy["server"])
    auth = ""
    if proxy.get("username") or proxy.get("password"):
        auth = quote(str(proxy.get("username") or ""), safe="") + ":" + quote(str(proxy.get("password") or ""), safe="") + "@"
    url = f"http://{auth}{parsed.netloc}"
    return {"proxies": {"http": url, "https": url}}


@contextmanager
def request_proxy_context(proxy: dict | None):
    """requests uses its native HTTP path or a short-lived local SOCKS adapter."""
    if proxy and urlsplit(proxy["server"]).scheme in ("socks5", "socks5h"):
        relay = HTTPProxyRelay(proxy)
        try:
            yield {"proxies": {"http": relay.url, "https": relay.url}}
        finally:
            relay.close()
    else:
        yield request_proxies(proxy)


class _RelayServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    block_on_close = False

    def handle_error(self, request, client_address):
        # Socket errors must never print headers or credentials.
        pass


_TOKEN_CHARS = frozenset(b"!#$%&'*+-.^_`|~0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz")


def _parse_connect_authority(target_text: str) -> tuple[str, int]:
    if not target_text or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in target_text):
        raise ValueError("invalid CONNECT target")
    if any(c in target_text for c in "/\\?#@"):
        raise ValueError("invalid CONNECT target")
    parsed = urlsplit("//" + target_text)
    host = parsed.hostname
    if not host or parsed.username is not None or parsed.password is not None or parsed.port is None:
        raise ValueError("invalid CONNECT target")
    port = parsed.port
    if not 1 <= port <= 65535:
        raise ValueError("invalid CONNECT port")
    return host, port


def _rewrite_http_response_head(buf: bytes) -> tuple[bytes, bool]:
    """Rewrite the first plain-HTTP response header to enforce Connection: close."""
    sep = buf.find(b"\r\n\r\n")
    if sep != -1:
        hdr_raw = buf[:sep]
        body_head = buf[sep + 4:]
        r_lines = hdr_raw.split(b"\r\n")
        if r_lines and r_lines[0].startswith(b"HTTP/"):
            kept = [r_lines[0]]
            for ln in r_lines[1:]:
                name = ln.split(b":", 1)[0].strip().lower()
                if name in (b"connection", b"proxy-connection", b"keep-alive"):
                    continue
                kept.append(ln)
            kept.append(b"Connection: close")
            return b"\r\n".join(kept) + b"\r\n\r\n" + body_head, True
        return buf, True
    if len(buf) >= 65536:
        return buf, True
    return b"", False


def _forward_http_response_close(upstream: socket.socket, client: socket.socket,
                                 deadline: float = 15.0) -> None:
    """Rewrite the first plain-HTTP response header to enforce Connection: close."""
    buf = bytearray()
    while True:
        out, done = _rewrite_http_response_head(bytes(buf))
        if done:
            client.sendall(out)
            return
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise TimeoutError("upstream HTTP header timeout")
        upstream.settimeout(max(0.05, rem))
        chunk = upstream.recv(4096)
        if not chunk:
            if buf:
                client.sendall(bytes(buf))
            return
        buf.extend(chunk)


class _RelayHandler(socketserver.BaseRequestHandler):
    def handle(self):
        relay = self.server.relay
        client = self.request
        upstream = None
        tunnel_established = False
        try:
            if not relay.track(client):
                return
            header_deadline = time.monotonic() + 15.0
            # Read exactly through the header boundary: TLS bytes after CONNECT
            # must remain available for the bidirectional tunnel.
            head = bytearray()
            while not head.endswith(b"\r\n\r\n"):
                rem = header_deadline - time.monotonic()
                if rem <= 0:
                    return
                client.settimeout(max(0.05, rem))
                byte = client.recv(1)
                if not byte:
                    return
                head.extend(byte)
                if len(head) > 65536:
                    return
            lines = bytes(head[:-4]).split(b"\r\n")
            if not lines or any(b"\r" in ln or b"\n" in ln for ln in lines):
                return
            parts = lines[0].split(b" ")
            if len(parts) != 3:
                return
            method, target, version = parts
            if not method or any(b not in _TOKEN_CHARS for b in method):
                return
            if version not in (b"HTTP/1.0", b"HTTP/1.1"):
                return
            target_text = target.decode("ascii")
            if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in target_text):
                return
            if method == b"CONNECT":
                connect_host, connect_port = _parse_connect_authority(target_text)
            else:
                if urlsplit(target_text).scheme != "http":
                    return
                connect_host, connect_port = None, None
            raw_headers = []
            hop_names = {b"proxy-authorization", b"proxy-connection", b"connection", b"keep-alive"}
            for line in lines[1:]:
                if b":" not in line:
                    return
                if any((b < 32 and b != 9) or b == 127 for b in line):
                    return
                h_name, h_val = line.split(b":", 1)
                h_low = h_name.strip().lower()
                if not h_low or any(b not in _TOKEN_CHARS for b in h_low):
                    return
                if h_low == b"connection":
                    for tok in h_val.split(b","):
                        tok_low = tok.strip().lower()
                        if tok_low:
                            hop_names.add(tok_low)
                raw_headers.append((h_low, line))
            headers = [line for h_low, line in raw_headers if h_low not in hop_names]
            if relay.scheme in ("socks5", "socks5h"):
                if method == b"CONNECT":
                    host, port = connect_host, connect_port
                else:
                    parsed = urlsplit(target_text)
                    host = parsed.hostname
                    port = parsed.port if parsed.port is not None else 80
                    if not host or parsed.username is not None or parsed.password is not None or not 1 <= port <= 65535:
                        return
                upstream = relay.connect_socks(host, port)
                if not relay.track(upstream):
                    return
                if method == b"CONNECT":
                    client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                    tunnel_established = True
                else:
                    path = parsed.path or "/"
                    if parsed.query:
                        path += "?" + parsed.query
                    request_line = b" ".join((method, path.encode("ascii"), version))
                    headers.append(b"Connection: close")
                    upstream.sendall(b"\r\n".join([request_line, *headers]) + b"\r\n\r\n")
                    tunnel_established = True
            else:
                upstream = socket.create_connection(relay.address, timeout=15)
                if not relay.track(upstream):
                    return
                if relay.authorization:
                    headers.append(b"Proxy-Authorization: " + relay.authorization)
                if method != b"CONNECT":
                    headers.append(b"Connection: close")
                upstream.sendall(b"\r\n".join([lines[0], *headers]) + b"\r\n\r\n")
                tunnel_established = True
            client.settimeout(30)
            upstream.settimeout(30)
            rewrite_resp_head = method != b"CONNECT"
            resp_head_buf = bytearray()
            idle_timeout = 300.0
            last_activity = time.monotonic()
            with selectors.DefaultSelector() as sel:
                sel.register(client, selectors.EVENT_READ, upstream)
                sel.register(upstream, selectors.EVENT_READ, client)
                while not relay.closed and sel.get_map():
                    events = sel.select(timeout=1.0)
                    if not events:
                        if time.monotonic() - last_activity >= idle_timeout:
                            return
                        continue
                    for key, _ in events:
                        source = key.fileobj
                        dest = key.data
                        data = source.recv(65536)
                        if not data:
                            if source is upstream and rewrite_resp_head and resp_head_buf:
                                dest.sendall(bytes(resp_head_buf))
                                resp_head_buf.clear()
                                rewrite_resp_head = False
                            sel.unregister(source)
                            try:
                                dest.shutdown(socket.SHUT_WR)
                            except OSError:
                                pass
                            continue
                        if source is upstream and rewrite_resp_head:
                            resp_head_buf.extend(data)
                            out, done = _rewrite_http_response_head(bytes(resp_head_buf))
                            if done:
                                rewrite_resp_head = False
                                resp_head_buf.clear()
                                dest.sendall(out)
                        else:
                            dest.sendall(data)
                        last_activity = time.monotonic()
        except (OSError, ValueError, UnicodeError):
            # A failed proxy must never trigger a direct connection.
            if not tunnel_established:
                try:
                    client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
                except OSError:
                    pass
        finally:
            for sock in (client, upstream):
                if sock:
                    relay.untrack(sock)
                    sock.close()


class HTTPProxyRelay:
    """Forward Chrome's requests to one authenticated HTTP proxy, never direct."""
    def __init__(self, proxy: dict):
        parsed = urlsplit(normalize_server(proxy["server"]))
        self.address = (parsed.hostname, parsed.port)
        self.scheme = parsed.scheme
        username = str(proxy.get("username") or "")
        password = str(proxy.get("password") or "")
        self.username = username.encode("utf-8")
        self.password = password.encode("utf-8")
        if self.scheme in ("socks5", "socks5h") and (len(self.username) > 255 or len(self.password) > 255):
            raise ValueError("SOCKS5 credentials must not exceed 255 bytes")
        self.authorization = None
        if username or password:
            credentials = (username + ":" + password).encode("utf-8")
            self.authorization = b"Basic " + base64.b64encode(credentials)
        self.closed = False
        self._sockets = set()
        self._lock = threading.Lock()
        self.server = _RelayServer(("127.0.0.1", 0), _RelayHandler)
        self.server.relay = self
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": 0.1}, daemon=True)
        self.thread.start()

    @staticmethod
    def _read_exact(sock, size, deadline: float | None = None):
        data = bytearray()
        while len(data) < size:
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise TimeoutError("SOCKS5 handshake timed out")
                sock.settimeout(max(0.05, rem))
            chunk = sock.recv(size - len(data))
            if not chunk:
                raise OSError("SOCKS5 proxy closed the connection")
            data.extend(chunk)
        return bytes(data)

    def connect_socks(self, host, port):
        deadline = time.monotonic() + 15.0
        sock = socket.create_connection(self.address, timeout=15)
        try:
            method = 2 if self.username or self.password else 0
            sock.sendall(bytes((5, 1, method)))
            if self._read_exact(sock, 2, deadline) != bytes((5, method)):
                raise OSError("SOCKS5 authentication method rejected")
            if method == 2:
                sock.sendall(bytes((1, len(self.username))) + self.username
                             + bytes((len(self.password),)) + self.password)
                if self._read_exact(sock, 2, deadline) != bytes((1, 0)):
                    raise OSError("SOCKS5 authentication failed")
            try:
                address = ipaddress.ip_address(host)
            except ValueError:
                domain = host.encode("idna")
                if not 1 <= len(domain) <= 255:
                    raise OSError("SOCKS5 hostname is invalid")
                destination = bytes((3, len(domain))) + domain
            else:
                destination = bytes((1 if address.version == 4 else 4,)) + address.packed
            sock.sendall(bytes((5, 1, 0)) + destination + int(port).to_bytes(2, "big"))
            reply = self._read_exact(sock, 4, deadline)
            if reply[:3] != bytes((5, 0, 0)):
                raise OSError("SOCKS5 connection rejected")
            length = {1: 4, 4: 16}.get(reply[3])
            if reply[3] == 3:
                length = self._read_exact(sock, 1, deadline)[0]
            if length is None:
                raise OSError("SOCKS5 response is invalid")
            self._read_exact(sock, length + 2, deadline)
            return sock
        except Exception:
            sock.close()
            raise

    def track(self, sock):
        with self._lock:
            if self.closed:
                sock.close()
                return False
            self._sockets.add(sock)
            return True

    def untrack(self, sock):
        with self._lock:
            self._sockets.discard(sock)

    def close(self):
        with self._lock:
            if self.closed:
                return
            self.closed = True
            for sock in self._sockets:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            self._sockets.clear()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
