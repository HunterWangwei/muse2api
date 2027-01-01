"""Round 1 (v1.21.1) regression tests: login_import.py, proxy.py & thumbnails.py."""
from __future__ import annotations

import asyncio
import os
import queue
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import login_import as li  # noqa: E402
import proxy as px  # noqa: E402
import thumbnails as tn  # noqa: E402


class _FakeWS:
    def __init__(self, handler=None, fail_immediately: bool = False):
        self._in_q: queue.Queue = queue.Queue()
        self._closed = False
        self.sent: list[dict] = []
        self._handler = handler
        if fail_immediately:
            self._in_q.put(None)

    def settimeout(self, _t):
        return None

    def send(self, payload: str):
        import json
        obj = json.loads(payload)
        self.sent.append(obj)
        if self._handler:
            for item in self._handler(obj) or []:
                self._in_q.put(json.dumps(item))

    def recv(self):
        try:
            item = self._in_q.get(timeout=0.05)
        except queue.Empty:
            raise TimeoutError("timeout")
        if item is None:
            raise ConnectionError("peer dropped")
        return item

    def close(self):
        self._closed = True
        self._in_q.put(None)


def test_login_import_cancel_during_verify_and_ws_disconnect():
    # 1) Cancelling while verify_fn is running must NOT call import_fn or overwrite status
    entered = threading.Event()
    proceed = threading.Event()
    imported = []

    def _slow_verify(_c, _e, _p):
        entered.set()
        proceed.wait(timeout=3.0)
        return {"cookies": {"hatch_sess": "abc"}, "cookies_exp": {}}

    sess = li.LoginImportSession(
        label="cancel-race",
        verify_fn=_slow_verify,
        import_fn=lambda *a, **k: imported.append(a) or {},
    )
    sess.status = "ready"

    def _h(obj):
        if obj["method"] == "Network.getCookies":
            return [{"id": obj["id"], "result": {"cookies": [
                {"name": "hatch_sess", "value": "abc", "domain": "muse.ai", "path": "/"}
            ]}}]
        return [{"id": obj["id"], "result": {}}]

    ws = _FakeWS(handler=_h)
    sess._ws = ws
    rt = threading.Thread(target=sess._reader_loop, daemon=True)
    rt.start()
    wt = threading.Thread(target=lambda: sess.check_and_import(force_on_transient=True), daemon=True)
    wt.start()
    assert entered.wait(timeout=2.0), "verify_fn did not start"
    sess.close(final_status="cancelled", error="user cancelled")
    proceed.set()
    wt.join(timeout=2.0)
    rt.join(timeout=2.0)
    assert sess.status == "cancelled", sess.status
    assert not imported, "import_fn must not run after cancel"

    # 2) Unexpected CDP WS disconnect sets status='error' instead of staying 'ready'
    sess2 = li.LoginImportSession(label="drop-cdp")
    sess2.status = "ready"
    sess2._ws = _FakeWS(fail_immediately=True)
    rt2 = threading.Thread(target=sess2._reader_loop, daemon=True)
    rt2.start()
    rt2.join(timeout=2.0)
    assert sess2.status == "error" and "断开" in sess2.error, (sess2.status, sess2.error)

    # 3) refresh_frame bypasses <0.8s debounce
    sess3 = li.LoginImportSession(label="force-refresh")
    sess3.status = "ready"
    sess3._last_frame_mono = time.monotonic()  # just updated
    ws3 = _FakeWS(handler=lambda obj: [{"id": obj["id"], "result": {"data": "Zm9yY2Vk"}}] if obj["method"] == "Page.captureScreenshot" else [{"id": obj["id"], "result": {}}])
    sess3._ws = ws3
    rt3 = threading.Thread(target=sess3._reader_loop, daemon=True)
    rt3.start()
    try:
        sess3.perform_action("refresh_frame")
        assert sess3.latest_frame() is not None and sess3.latest_frame()["data"] == "Zm9yY2Vk"
    finally:
        sess3.close()
        rt3.join(timeout=2.0)

    # 4) claim_ws_slot immediately notifies listeners
    loop = asyncio.new_event_loop()
    try:
        ev = asyncio.Event()
        sess4 = li.LoginImportSession(label="slot-notify")
        sess4.add_listener(loop, ev)

        async def _wait_ev():
            t = threading.Thread(target=sess4.claim_ws_slot, daemon=True)
            t.start()
            await asyncio.wait_for(ev.wait(), timeout=1.0)
            t.join(timeout=1.0)

        loop.run_until_complete(_wait_ev())
    finally:
        loop.close()

    # 5) LoginImportManager default_ttl_sec flows into create_session
    fake_eng = SimpleNamespace(cfg=SimpleNamespace(site_url="https://muse.ai/"))
    mgr = li.LoginImportManager(fake_eng, max_sessions=2, default_ttl_sec=180)
    with patch.object(li.LoginImportSession, "start", lambda self, _e: setattr(self, "status", "ready")):
        s5 = mgr.create_session(label="ttl-default")
        assert s5.ttl_sec == 180, s5.ttl_sec
        mgr.close_all()
    print("PASS: login_import cancel race, CDP drop error, force refresh_frame, slot notify & default_ttl_sec")


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        ch = sock.recv(n - len(buf))
        if not ch:
            raise EOFError("closed")
        buf.extend(ch)
    return bytes(buf)


def test_proxy_relay_plain_http_post_no_deadlock():
    body_payload = b"hello=world&count=42"
    got_requests: list[bytes] = []

    def _run_http_upstream(srv: socket.socket):
        conn, _ = srv.accept()
        try:
            conn.settimeout(5.0)
            data = bytearray()
            while b"\r\n\r\n" not in data:
                data.extend(conn.recv(4096))
            sep = data.index(b"\r\n\r\n")
            hdr = bytes(data[:sep])
            rem = data[sep + 4:]
            cl = 0
            for ln in hdr.split(b"\r\n")[1:]:
                if ln.lower().startswith(b"content-length:"):
                    cl = int(ln.split(b":", 1)[1].strip())
            while len(rem) < cl:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                rem.extend(chunk)
            got_requests.append(bytes(rem[:cl]))
            conn.sendall(
                b"HTTP/1.1 200 OK\r\nConnection: keep-alive\r\nKeep-Alive: timeout=60\r\n"
                b"Content-Length: 2\r\n\r\nOK"
            )
        finally:
            conn.close()

    # 1) Plain HTTP upstream POST via HTTPProxyRelay
    up_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    up_srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    up_srv.bind(("127.0.0.1", 0))
    up_srv.listen(1)
    up_port = up_srv.getsockname()[1]
    t = threading.Thread(target=_run_http_upstream, args=(up_srv,), daemon=True)
    t.start()
    relay = px.HTTPProxyRelay({"server": f"http://127.0.0.1:{up_port}"})
    try:
        r_port = int(relay.url.rsplit(":", 1)[1])
        with socket.create_connection(("127.0.0.1", r_port), timeout=5.0) as c:
            c.settimeout(5.0)
            c.sendall(
                f"POST http://example.test/upload HTTP/1.1\r\nHost: example.test\r\n"
                f"Content-Length: {len(body_payload)}\r\n\r\n".encode()
                + body_payload
            )
            resp = b""
            while True:
                chunk = c.recv(4096)
                if not chunk:
                    break
                resp += chunk
        t.join(timeout=3.0)
        assert got_requests == [body_payload], got_requests
        assert b"Connection: close" in resp and b"keep-alive" not in resp.lower() and resp.endswith(b"\r\n\r\nOK"), resp
    finally:
        relay.close()
        up_srv.close()

    # 2) SOCKS5 upstream plain-HTTP POST via HTTPProxyRelay
    got_socks: list[bytes] = []

    def _run_socks_upstream(srv: socket.socket):
        conn, _ = srv.accept()
        try:
            conn.settimeout(5.0)
            assert _recv_exact(conn, 3) == b"\x05\x01\x00"
            conn.sendall(b"\x05\x00")
            hdr4 = _recv_exact(conn, 4)
            assert hdr4[:3] == b"\x05\x01\x00"
            atyp = hdr4[3]
            if atyp == 1:
                _recv_exact(conn, 6)
            elif atyp == 3:
                dlen = _recv_exact(conn, 1)[0]
                _recv_exact(conn, dlen + 2)
            elif atyp == 4:
                _recv_exact(conn, 18)
            conn.sendall(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x50")
            data = bytearray()
            while b"\r\n\r\n" not in data:
                data.extend(conn.recv(4096))
            sep = data.index(b"\r\n\r\n")
            hdr = bytes(data[:sep])
            rem = data[sep + 4:]
            cl = 0
            for ln in hdr.split(b"\r\n")[1:]:
                if ln.lower().startswith(b"content-length:"):
                    cl = int(ln.split(b":", 1)[1].strip())
            while len(rem) < cl:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                rem.extend(chunk)
            got_socks.append(bytes(rem[:cl]))
            conn.sendall(
                b"HTTP/1.1 200 OK\r\nConnection: keep-alive\r\nContent-Length: 4\r\n\r\nDONE"
            )
        finally:
            conn.close()

    sk_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sk_srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sk_srv.bind(("127.0.0.1", 0))
    sk_srv.listen(1)
    sk_port = sk_srv.getsockname()[1]
    t2 = threading.Thread(target=_run_socks_upstream, args=(sk_srv,), daemon=True)
    t2.start()
    relay2 = px.HTTPProxyRelay({"server": f"socks5h://127.0.0.1:{sk_port}"})
    try:
        r_port2 = int(relay2.url.rsplit(":", 1)[1])
        with socket.create_connection(("127.0.0.1", r_port2), timeout=5.0) as c:
            c.settimeout(5.0)
            c.sendall(
                f"POST http://example.test/socks HTTP/1.1\r\nHost: example.test\r\n"
                f"Content-Length: {len(body_payload)}\r\n\r\n".encode()
                + body_payload
            )
            resp2 = b""
            while True:
                chunk = c.recv(4096)
                if not chunk:
                    break
                resp2 += chunk
        t2.join(timeout=3.0)
        assert got_socks == [body_payload], got_socks
        assert b"Connection: close" in resp2 and b"keep-alive" not in resp2.lower() and resp2.endswith(b"\r\n\r\nDONE"), resp2
    finally:
        relay2.close()
        sk_srv.close()
    print("PASS: proxy.py plain-HTTP POST (HTTP & SOCKS5h) no deadlock & Connection: close rewrite")


def test_thumbnails_bool_guards_and_atomic_replace():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        mp4 = Path(tmp) / "clip.mp4"
        mp4.write_bytes(b"fake")
        try:
            tn.extract_video_frame(tmp, "clip.mp4", mode="at", at_sec=True)
            raise AssertionError("expected ValueError for bool at_sec")
        except ValueError:
            pass
        try:
            tn.generate_contact_sheet(tmp, "clip.mp4", cols=True, rows=2)
            raise AssertionError("expected ValueError for bool cols")
        except ValueError:
            pass
        try:
            tn.generate_contact_sheet(tmp, "clip.mp4", cols=2, rows=False)
            raise AssertionError("expected ValueError for bool rows")
        except ValueError:
            pass

        src = Path(tmp) / "a.tmp"
        dst = Path(tmp) / "b.jpg"
        src.write_bytes(b"ok")
        attempts = {"n": 0}
        orig_replace = Path.replace

        def _flaky_replace(self, target):
            if os.name == "nt" and self == src and attempts["n"] < 2:
                attempts["n"] += 1
                raise PermissionError("sharing violation")
            return orig_replace(self, target)

        with patch.object(Path, "replace", _flaky_replace):
            tn._atomic_replace(src, dst)
        assert dst.read_bytes() == b"ok"
        if os.name == "nt":
            assert attempts["n"] == 2
    print("PASS: thumbnails.py bool guards & _atomic_replace retry")


if __name__ == "__main__":
    test_login_import_cancel_during_verify_and_ws_disconnect()
    test_proxy_relay_plain_http_post_no_deadlock()
    test_thumbnails_bool_guards_and_atomic_replace()
    print("ALL v1.21.1 ROUND 1 TESTS PASSED")
