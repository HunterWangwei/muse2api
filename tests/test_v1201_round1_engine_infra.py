"""Round 1 (v1.20.1) engine, CDP, proxy & thumbnails bug-fix regression tests."""
from __future__ import annotations

import email.utils
import http.client
import io
import json
import os
import socket
import sys
import tempfile
import threading
import time
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import websocket

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cdp as cdp_mod  # noqa: E402
import engine as engine_mod  # noqa: E402
import proxy as proxy_mod  # noqa: E402
import thumbnails as thumb_mod  # noqa: E402


def test_cdp_protocol_exception_send_timeout_and_http_json_close():
    closed = {"ws": 0}

    class _FakeWS:
        def __init__(self, mode):
            self.mode = mode
            self.timeouts = []

        def settimeout(self, val):
            self.timeouts.append(val)

        def send(self, _data):
            if self.mode == "send_timeout":
                raise websocket.WebSocketTimeoutException("timeout")

        def recv(self):
            if self.mode == "proto":
                raise websocket.WebSocketProtocolException("bad frame")
            return ""

        def close(self):
            closed["ws"] += 1

    # WebSocketProtocolException marks closed, closes ws, and raises CDPConnectionClosed
    c = cdp_mod.CDP.__new__(cdp_mod.CDP)
    c.ws = _FakeWS("proto")
    c.timeout = 30.0
    c.closed = False
    c._id = 0
    c._lock = threading.RLock()
    try:
        c.send("Runtime.evaluate")
        raise AssertionError("Expected CDPConnectionClosed")
    except cdp_mod.CDPConnectionClosed:
        pass
    assert c.closed is True and closed["ws"] == 1

    # Send timeout closes socket to prevent partial-frame desync
    c2 = cdp_mod.CDP.__new__(cdp_mod.CDP)
    c2.ws = _FakeWS("send_timeout")
    c2.timeout = 55.0
    c2.closed = False
    c2._id = 0
    c2._lock = threading.RLock()
    try:
        c2.send("Runtime.evaluate")
        raise AssertionError("Expected TimeoutError")
    except TimeoutError:
        pass
    assert c2.closed is True and closed["ws"] == 2 and c2.ws.timeouts[-1] == 55.0

    # http_json closes response
    resp_closed = {"n": 0}

    class _Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"ok": True}

        def close(self):
            resp_closed["n"] += 1

    with patch.object(cdp_mod.requests, "get", return_value=_Resp()):
        assert cdp_mod.http_json("http://example.com/json") == {"ok": True}
    assert resp_closed["n"] == 1
    print("PASS: CDP protocol exception, send-timeout close & http_json close")


def test_proxy_control_chars_header_injection_and_response_close():
    # Control char check before strip()
    for bad in ("http://u:p@host:8080\n", "http://u\n:p@host:8080", "http://host:8080\r"):
        try:
            proxy_mod.split_proxy_url({"server": bad})
            raise AssertionError(f"Expected ValueError for {bad!r}")
        except ValueError:
            pass

    # Upstream plain-HTTP mock that omits Connection: close
    upstream_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    upstream_srv.bind(("127.0.0.1", 0))
    upstream_srv.listen(5)
    up_port = upstream_srv.getsockname()[1]
    received = []

    def _up_worker():
        while True:
            try:
                conn, _ = upstream_srv.accept()
            except OSError:
                return
            try:
                data = conn.recv(4096)
                received.append(data)
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: keep-alive\r\n\r\nOK")
            except OSError:
                pass
            finally:
                conn.close()

    t = threading.Thread(target=_up_worker, daemon=True)
    t.start()
    relay = proxy_mod.HTTPProxyRelay({"server": f"http://127.0.0.1:{up_port}"})
    try:
        r_host, r_port = "127.0.0.1", relay.server.server_address[1]
        # Bare LF injection must be rejected (never forwarded to upstream)
        with socket.create_connection((r_host, r_port), timeout=5) as s:
            s.sendall(b"GET http://example.com/a HTTP/1.1\nX-Evil: 1\r\nHost: example.com\r\n\r\n")
            _ = s.recv(1024)
        assert len(received) == 0, f"Injected request reached upstream: {received}"

        # Plain HTTP response gets rewritten to Connection: close
        with socket.create_connection((r_host, r_port), timeout=5) as s:
            s.sendall(b"GET http://example.com/ok HTTP/1.1\r\nHost: example.com\r\n\r\n")
            resp = b""
            s.settimeout(3)
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                resp += chunk
        low = resp.lower()
        assert b"connection: close" in low and b"keep-alive" not in low and resp.endswith(b"OK"), resp
    finally:
        relay.close()
        upstream_srv.close()
    print("PASS: proxy control chars, bare LF rejection & HTTP Connection: close rewrite")


def test_thumbnails_probe_fallbacks_and_hidden_tmp():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        vid = Path(tmp) / "clip.mp4"
        vid.write_bytes(b"\x00\x00\x00\x18ftypmp42")

        fake_json = json.dumps({
            "streams": [{
                "codec_type": "video",
                "codec_name": "h264",
                "avg_frame_rate": "0/0",
                "r_frame_rate": "24/1",
                "duration": "12.5",
                "width": "N/A",
                "height": 720,
            }],
            "format": {"duration": "N/A", "bit_rate": "bad"},
        })
        with patch.object(thumb_mod.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=fake_json, stderr="")):
            info = thumb_mod.probe_video(tmp, "clip.mp4")
        assert info["fps"] == 24.0 and info["duration"] == 12.5 and info["width"] == 0 and info["height"] == 720 and info["bitrate"] == 0, info

        # Non-dict JSON returns ThumbnailUnavailable instead of AttributeError
        with patch.object(thumb_mod.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="null", stderr="")):
            try:
                thumb_mod.probe_video(tmp, "clip.mp4")
                raise AssertionError("Expected ThumbnailUnavailable")
            except thumb_mod.ThumbnailUnavailable:
                pass

        seen_names = []

        def _fake_ffmpeg(cmd, **_kw):
            out = Path(cmd[-1])
            seen_names.append(out.name)
            out.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 16)
            return SimpleNamespace(returncode=0)

        with patch.object(thumb_mod.subprocess, "run", side_effect=_fake_ffmpeg):
            thumb_mod.extract_video_frame(tmp, "clip.mp4", mode="first")
        assert seen_names and seen_names[0].startswith(".tmp-"), seen_names
    print("PASS: thumbnails probe fallbacks, non-dict JSON guard & hidden .tmp- files")


def test_engine_ssrf_6to4_port0_and_httperror_close():
    # 6to4 embedding 127.0.0.1 must be blocked
    with patch.object(engine_mod.socket, "getaddrinfo", return_value=[(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2002:7f00:0001::1", 80, 0, 0))]):
        try:
            engine_mod._open_public_ref_image("http://sixtofour.example/a.png")
            raise AssertionError("Expected RefImageSafetyError for 6to4 loopback")
        except engine_mod.RefImageSafetyError:
            pass

    # Port 0 must be blocked
    try:
        engine_mod._open_public_ref_image("http://example.com:0/a.png")
        raise AssertionError("Expected RefImageSafetyError for port 0")
    except engine_mod.RefImageSafetyError:
        pass

    # Non-redirect HTTPError must be closed
    err_fp = io.BytesIO(b"nope")
    err = urllib.error.HTTPError("http://example.com/x.png", 404, "Not Found", http.client.HTTPMessage(), err_fp)
    with patch.object(engine_mod.socket, "getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 80))]), \
         patch.object(engine_mod.urllib.request.OpenerDirector, "open", side_effect=err):
        try:
            engine_mod._open_public_ref_image("http://example.com/x.png")
            raise AssertionError("Expected HTTPError")
        except urllib.error.HTTPError:
            pass
    assert err_fp.closed is True
    print("PASS: engine 6to4 SSRF block, port-0 block & HTTPError close")


def test_engine_response_close_cookie_utc_hatch_sess_and_image_guards():
    # Naive Expires parsed as UTC (mock parsedate_to_datetime returning a naive datetime)
    import datetime as _dt
    naive_future = int(time.time()) + 3600
    naive_dt = _dt.datetime.utcfromtimestamp(naive_future)
    jar, exp = {}, {}
    hdrs = SimpleNamespace(get_all=lambda _k: ["hatch_sess=abc123; Expires=Thu, 31 Dec 2026 15:00:00 GMT; Path=/"], getlist=lambda _k: ["hatch_sess=abc123; Expires=Thu, 31 Dec 2026 15:00:00 GMT; Path=/"])
    raw = SimpleNamespace(headers=hdrs)
    with patch("email.utils.parsedate_to_datetime", return_value=naive_dt):
        engine_mod.MuseEngine._harvest_response_cookies(SimpleNamespace(raw=raw, cookies=[]), jar, exp)
    assert abs(exp["hatch_sess"] - naive_future) <= 2, (exp.get("hatch_sess"), naive_future)

    # _renew_one_tap_with_proxy closes all responses and drops stale hatch_sess expiry
    closed = []

    class _MockResp:
        def __init__(self, status_code, body, set_cookies=None):
            self.status_code = status_code
            self._body = body
            self.cookies = []
            sc = set_cookies or []
            self.raw = SimpleNamespace(headers=SimpleNamespace(get_all=lambda _k: sc, getlist=lambda _k: sc))

        def json(self):
            return self._body

        def close(self):
            closed.append(self.status_code)

    seq = [
        _MockResp(200, {"csrf_token": "tok", "saved_accounts": [{"saved_account_id": "sa1"}]}),
        _MockResp(200, {"ok": True}, ["hatch_sess=new_sess; Path=/"]),
    ]
    with patch("requests.post", side_effect=seq):
        res = engine_mod.MuseEngine._renew_one_tap_with_proxy(
            {"hatch_sess": "old", "__Host-hatch_one_tap": "ot1"},
            {"hatch_sess": int(time.time()) - 10, "__Host-hatch_one_tap": int(time.time()) + 86400},
            None,
            {},
        )
    assert len(closed) == 2 and res["cookies"]["hatch_sess"] == "new_sess"
    assert "hatch_sess" not in res["cookies_exp"], res["cookies_exp"]

    # _generate_attached rejects HTML/non-image for expect == "image" (blob + download)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        eng = engine_mod.MuseEngine.__new__(engine_mod.MuseEngine)
        eng.cfg = SimpleNamespace(media_dir=tmp, data_dir=tmp)
        eng.page = SimpleNamespace(js=lambda *a, **k: "[]")
        eng.attachments = lambda: []
        eng._agent_count = lambda: 0
        eng._send = lambda _p: "clicked"
        eng._close_viewer = lambda: None
        eng._debug_dump = lambda *a, **k: None
        eng._wait_attachment = lambda *a, **k: {"tid": "t1", "src": "blob:img", "w": 640, "h": 480}

        eng.extract_bytes = lambda *a, **k: (b"<html>err</html>", "text/html", "blob:img")
        try:
            eng._generate_attached("cat", "image", float("inf"), None, None, set())
            raise AssertionError("Expected MuseGenerationError for HTML blob")
        except engine_mod.MuseGenerationError:
            pass

        eng.extract_bytes = lambda *a, **k: (None, "", "")
        bad_dl = Path(tmp) / "err.html"
        bad_dl.write_bytes(b"<html>bad</html>")
        eng._download_fallback = lambda *a, **k: str(bad_dl)
        try:
            eng._generate_attached("cat", "image", float("inf"), None, None, set())
            raise AssertionError("Expected MuseGenerationError for HTML download")
        except engine_mod.MuseGenerationError:
            pass
        assert not bad_dl.exists()

    # _close_page still deletes download_dir even if relay.close() raises
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        dl = Path(tmp) / "ctx-dl"
        dl.mkdir()
        eng = engine_mod.MuseEngine.__new__(engine_mod.MuseEngine)
        eng._local = threading.local()
        eng._contexts_lock = threading.Lock()
        eng._active_contexts = set()
        eng._proxy_relays = set()
        eng._download_dirs = {str(dl)}
        eng.browser = None
        class _BadRelay:
            def close(self):
                raise OSError("boom")
        bad_relay = _BadRelay()
        eng._proxy_relays.add(bad_relay)
        eng._local.proxy_relay = bad_relay
        eng._local.download_dir = str(dl)
        eng._close_page()
        assert not dl.exists() and not eng._proxy_relays and eng._local.proxy_relay is None
    print("PASS: engine response close, naive UTC cookie, hatch_sess expiry drop, image guards & relay cleanup")


def test_download_fallback_skips_dotfiles_and_non_ok():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        eng = engine_mod.MuseEngine.__new__(engine_mod.MuseEngine)
        eng._local = threading.local()
        eng._local.download_dir = tmp
        eng.page = SimpleNamespace(js=lambda _s: None)
        assert eng._download_fallback("blob:x", timeout=1) is None

        # Dotfile temp is ignored
        def _js_ok(_s):
            (Path(tmp) / ".com.google.Chrome.ABC").write_bytes(b"partial")
            return "ok"

        eng.page = SimpleNamespace(js=_js_ok)
        with patch.object(engine_mod.time, "sleep", return_value=None):
            assert eng._download_fallback("blob:x", timeout=0.05) is None
    print("PASS: _download_fallback rejects non-'ok' and skips hidden dotfiles")


if __name__ == "__main__":
    test_cdp_protocol_exception_send_timeout_and_http_json_close()
    test_proxy_control_chars_header_injection_and_response_close()
    test_thumbnails_probe_fallbacks_and_hidden_tmp()
    test_engine_ssrf_6to4_port0_and_httperror_close()
    test_engine_response_close_cookie_utc_hatch_sess_and_image_guards()
    test_download_fallback_skips_dotfiles_and_non_ok()
    print("ALL v1.20.1 ROUND 1 ENGINE & INFRA TESTS PASSED")
