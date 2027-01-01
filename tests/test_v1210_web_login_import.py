"""v1.21.0 Option 4 (Web Login Import via isolated Chromium CDP Screencast) tests."""
from __future__ import annotations

import base64
import http.server
import json
import os
import queue
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import websocket
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

os.environ.setdefault("MUSE2API_KEY", "v1210-master-key")

import app as app_mod  # noqa: E402
import login_import as li  # noqa: E402
from engine import MuseAuthError, MuseSessionUnavailable  # noqa: E402
from store import Store  # noqa: E402
from _browser_env import find_chromium, stop_process_tree  # noqa: E402


def _make_store(tmp: str) -> Store:
    data = Path(tmp) / "data"
    (data / "media").mkdir(parents=True, exist_ok=True)
    (data / "downloads").mkdir(parents=True, exist_ok=True)
    (data / "thumbnails").mkdir(parents=True, exist_ok=True)
    cfg = SimpleNamespace(
        base_dir=tmp,
        data_dir=str(data),
        media_dir=str(data / "media"),
        download_dir=str(data / "downloads"),
        accounts_file=str(data / "accounts.json"),
        tasks_file=str(data / "tasks.json"),
        max_tasks=500,
    )
    return Store(cfg)


class _FakeEngine:
    def __init__(self, cdp_port: int = 19999, site_url: str = "https://muse.ai/"):
        self.cfg = SimpleNamespace(cdp_port=cdp_port, site_url=site_url)
        self._contexts_lock = threading.Lock()
        self._active_contexts: set[str] = set()
        self._proxy_relays: set = set()
        self._last_http_renew: dict = {}
        self.browser = SimpleNamespace(send=self._send)
        self.sent: list[tuple[str, dict]] = []
        self._ctx_seq = 0

    def start(self):
        return None

    def _send(self, method: str, params: dict | None = None, timeout: float = 15.0):
        self.sent.append((method, params or {}))
        if method == "Target.createBrowserContext":
            self._ctx_seq += 1
            return {"result": {"browserContextId": f"ctx-{self._ctx_seq}"}}
        if method == "Target.createTarget":
            return {"result": {"targetId": f"tgt-{self._ctx_seq}"}}
        return {"result": {}}


class _QueueFakeWS:
    """In-memory bidirectional CDP socket mock for multiplexed reader/cmd tests."""

    def __init__(self, handler=None):
        self._in_q: queue.Queue = queue.Queue()
        self._closed = False
        self.sent: list[dict] = []
        self._lock = threading.Lock()
        self._handler = handler

    def settimeout(self, _timeout: float):
        return None

    def push(self, msg: dict):
        self._in_q.put(json.dumps(msg))

    def send(self, payload: str):
        if self._closed:
            raise ConnectionError("closed")
        obj = json.loads(payload)
        with self._lock:
            self.sent.append(obj)
        if self._handler:
            replies = self._handler(obj)
            for item in replies or []:
                self.push(item)

    def recv(self):
        if self._closed and self._in_q.empty():
            raise ConnectionError("closed")
        try:
            item = self._in_q.get(timeout=0.1)
        except queue.Empty:
            raise TimeoutError("timed out")
        if item is None:
            raise ConnectionError("closed")
        return item

    def close(self):
        self._closed = True
        self._in_q.put(None)


def test_extract_muse_cookies():
    now = 1_800_000_000
    raw = [
        {"name": "hatch_sess", "value": "root_val", "domain": ".muse.ai", "path": "/", "expires": now + 3600},
        {"name": "hatch_sess", "value": "api_val", "domain": "muse.ai", "path": "/api", "expires": now + 7200},
        {"name": "hatch_sess", "value": "evil_sub", "domain": ".sub.muse.ai", "path": "/", "expires": now + 3600},
        {"name": "hatch_sess", "value": "evil_dom", "domain": "evil-muse.ai", "path": "/", "expires": now + 3600},
        {"name": "hatch_sess", "value": "wrong_path", "domain": "muse.ai", "path": "/other", "expires": now + 3600},
        {"name": "hatch_sess", "value": "partial_path", "domain": "muse.ai", "path": "/api2", "expires": now + 3600},
        {"name": "__Host-hatch_one_tap", "value": "ot_ok", "domain": "muse.ai", "path": "/", "expires": -1},
        {"name": "expired_c", "value": "old", "domain": "muse.ai", "path": "/", "expires": now - 10},
        {"name": "empty_c", "value": "", "domain": "muse.ai", "path": "/", "expires": now + 3600},
        {"name": "bad_exp", "value": "keep_session", "domain": "muse.ai", "path": "/", "expires": "nope"},
        {"name": "exact_path", "value": "exact_ok", "domain": "muse.ai", "path": "/api/session", "expires": now + 500},
    ]
    cookies, exps = li._extract_muse_cookies(raw, domain_hint="muse.ai", target_path="/api/session", now=now)
    assert cookies["hatch_sess"] == "api_val", cookies
    assert cookies["__Host-hatch_one_tap"] == "ot_ok"
    assert cookies["bad_exp"] == "keep_session"
    assert cookies["exact_path"] == "exact_ok"
    assert "expired_c" not in cookies and "empty_c" not in cookies
    assert exps["hatch_sess"] == now + 7200
    assert exps["exact_path"] == now + 500
    assert "__Host-hatch_one_tap" not in exps and "bad_exp" not in exps
    print("PASS: _extract_muse_cookies domain/path/expiry/longest-path precedence")


def test_manager_cap_ttl_and_lookup():
    eng = _FakeEngine()
    mgr = li.LoginImportManager(eng, max_sessions=2)
    with patch.object(li.LoginImportSession, "start", lambda self, engine: setattr(self, "status", "ready")):
        s1 = mgr.create_session(label="a1", ttl_sec=120)
        s2 = mgr.create_session(label="a2", ttl_sec=120)
        try:
            mgr.create_session(label="a3", ttl_sec=120)
            raise AssertionError("expected max_sessions RuntimeError")
        except RuntimeError as exc:
            assert "并发上限" in str(exc), exc

        assert mgr.get_by_token(s1.token) is s1
        assert mgr.get_by_token(s2.token) is s2
        assert mgr.get_by_token(s1.token + "x") is None
        assert mgr.get_by_token("") is None

        items = mgr.list_sessions()
        assert len(items) == 2
        for item in items:
            assert "token" not in item and "cookies" not in item

        info = mgr.cancel_session(s1.id)
        assert info is not None and info["status"] == "cancelled"
        assert "token" not in info and "cookies" not in info

        # Now slot opened for a new session
        s3 = mgr.create_session(label="a3", ttl_sec=120)
        assert s3.id in {x["id"] for x in mgr.list_sessions()}

        # Expire s2 and purge old finished s1
        s2.expires_mono = time.monotonic() - 5
        s1.finished_at = time.monotonic() - (li.FINISHED_RETENTION_SEC + 10)
        mgr.reap_expired()
        assert s2.status == "expired"
        assert mgr.get_by_id(s1.id) is None
        mgr.close_all()
        assert s3.status == "cancelled"
    print("PASS: LoginImportManager cap, TTL reaping, constant-time lookup & cleanup")


def test_multiplexed_cdp_and_input_clamping():
    eng = _FakeEngine()
    sess = li.LoginImportSession(label="mux")
    sess.status = "ready"
    sess._engine = eng

    def _cdp_handler(obj):
        mid = obj["id"]
        method = obj["method"]
        if method == "Network.getCookies":
            # Interleave a screencast frame BEFORE responding to getCookies!
            return [
                {"method": "Page.screencastFrame", "params": {"sessionId": 77, "data": "ZmFrZWpwZWc="}},
                {"method": "Page.frameNavigated", "params": {"frame": {"url": "https://muse.ai/login"}}},
                {"id": mid, "result": {"cookies": [{"name": "hatch_sess", "value": "s1", "domain": "muse.ai", "path": "/"}]}},
            ]
        if method == "Page.captureScreenshot":
            return [{"id": mid, "result": {"data": "ZmFsbGJhY2s="}}]
        return [{"id": mid, "result": {}}]

    fake_ws = _QueueFakeWS(handler=_cdp_handler)
    sess._ws = fake_ws
    t = threading.Thread(target=sess._reader_loop, daemon=True)
    t.start()
    try:
        res = sess.cmd("Network.getCookies", {"urls": ["https://muse.ai/"]}, timeout=5.0)
        assert res["result"]["cookies"][0]["name"] == "hatch_sess"
        # Wait briefly for ack and frame publication
        deadline = time.time() + 2.0
        while time.time() < deadline:
            if any(m.get("method") == "Page.screencastFrameAck" for m in fake_ws.sent):
                break
            time.sleep(0.02)
        acks = [m for m in fake_ws.sent if m.get("method") == "Page.screencastFrameAck"]
        assert acks and acks[0]["params"]["sessionId"] == 77, fake_ws.sent
        frame = sess.latest_frame()
        assert frame is not None and frame["data"] == "ZmFrZWpwZWc=" and frame["seq"] >= 1
        assert sess.current_url == "https://muse.ai/login"

        # Input clamping & sanitization
        sess.dispatch_mouse({"type": "mousePressed", "x": -99, "y": 9999, "button": "bogus", "clickCount": 9, "modifiers": 99})
        sess.dispatch_mouse({"type": "mouseWheel", "x": 10, "y": 20, "deltaX": -9999, "deltaY": 9999})
        sess.dispatch_mouse({"type": "invalidType", "x": 10, "y": 20})
        mouse_cmds = [m for m in fake_ws.sent if m.get("method") == "Input.dispatchMouseEvent"]
        assert len(mouse_cmds) == 2
        p0, p1 = mouse_cmds[0]["params"], mouse_cmds[1]["params"]
        assert (p0["x"], p0["y"], p0["button"], p0["clickCount"], p0["modifiers"]) == (0.0, 800.0, "none", 3, 15)
        assert (p1["deltaX"], p1["deltaY"]) == (-2000.0, 2000.0)

        sess.dispatch_key({"type": "keyDown", "key": "Enter"})
        sess.dispatch_key({"type": "keyDown", "key": "bad\x00key"})
        sess.dispatch_key({"type": "keyDown", "key": "A" * 80})
        key_cmds = [m for m in fake_ws.sent if m.get("method") == "Input.dispatchKeyEvent"]
        assert len(key_cmds) == 2
        assert key_cmds[0]["params"]["windowsVirtualKeyCode"] == 13 and key_cmds[0]["params"]["text"] == "\r"
        assert len(key_cmds[1]["params"]["key"]) == 32

        sess.insert_text("")
        sess.insert_text("a\x00b")
        sess.insert_text("X" * 3000)
        txt_cmds = [m for m in fake_ws.sent if m.get("method") == "Input.insertText"]
        assert len(txt_cmds) == 1 and len(txt_cmds[0]["params"]["text"]) == 2000

        # Actions
        sess.perform_action("reload")
        sess.perform_action("back")
        sess.perform_action("home")
        sess._last_frame_mono = 0.0
        sess.perform_action("refresh_frame")
        methods = [m.get("method") for m in fake_ws.sent]
        assert "Page.reload" in methods and "Runtime.evaluate" in methods and "Page.navigate" in methods and "Page.captureScreenshot" in methods
        info = sess.perform_action("cancel")
        assert info["status"] == "cancelled"
    finally:
        sess.close()
        t.join(timeout=2.0)
    print("PASS: multiplexed CDP screencast/ack, input clamping & actions")


def _attach_cookie_ws(sess: li.LoginImportSession, raw_cookies_ref: list):
    def _h(obj):
        if obj["method"] == "Network.getCookies":
            return [{"id": obj["id"], "result": {"cookies": list(raw_cookies_ref)}}]
        return [{"id": obj["id"], "result": {}}]

    ws = _QueueFakeWS(handler=_h)
    sess._ws = ws
    t = threading.Thread(target=sess._reader_loop, daemon=True)
    t.start()
    return t


def test_auto_cookie_detection_and_import_flows():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        pool = SimpleNamespace(cond=threading.RLock(), busy_accounts=set())
        events = []
        raw_secret = "super_secret_hatch_sess_value_123"
        raw_cookies = [
            {"name": "hatch_sess", "value": raw_secret, "domain": "muse.ai", "path": "/", "expires": int(time.time()) + 3600},
            {"name": "__Host-hatch_one_tap", "value": "ot_secret_456", "domain": "muse.ai", "path": "/", "expires": -1},
        ]

        with patch.object(app_mod, "store", st), \
             patch.object(app_mod, "ACCOUNT_POOL", pool), \
             patch.object(app_mod, "_record_audit", lambda *a, **k: events.append(a)), \
             patch.object(app_mod, "_publish_admin_event", lambda *a, **k: None):
            # 1) AuthError keeps polling + respects cooldown
            calls = []
            def _auth_fail(c, e, p):
                calls.append(1)
                raise MuseAuthError("401 expired")

            s1 = li.LoginImportSession(label="auth-retry", verify_fn=_auth_fail, import_fn=app_mod._finalize_login_import_account)
            s1.status = "ready"
            t1 = _attach_cookie_ws(s1, raw_cookies)
            try:
                assert s1.check_and_import(force_on_transient=False) is False  # first-seen settle cycle
                assert len(calls) == 0
                assert s1.check_and_import(force_on_transient=False) is False  # calls verify -> AuthError
                assert len(calls) == 1 and s1.status == "ready"
                assert s1.check_and_import(force_on_transient=False) is False  # cooldown
                assert len(calls) == 1
            finally:
                s1.close(); t1.join(timeout=2.0)

            # 2) Verify success creates account with proxy + groups, never leaks cookies
            px = {"server": "http://127.0.0.1:8080"}
            s2 = li.LoginImportSession(
                label="ok-acc", proxy=px, groups=["vip"],
                verify_fn=lambda c, e, p: {"cookies": dict(c, extra_k="ev"), "cookies_exp": e},
                import_fn=app_mod._finalize_login_import_account,
            )
            s2.status = "ready"
            t2 = _attach_cookie_ws(s2, raw_cookies)
            try:
                assert s2.check_and_import(force_on_transient=False) is False
                assert s2.check_and_import(force_on_transient=False) is True
                assert s2.status == "imported"
                pub = s2.public_info()
                pub_s = json.dumps(pub)
                assert raw_secret not in pub_s and "ot_secret_456" not in pub_s and "ev" not in pub_s
                assert pub["result"]["one_tap_ready"] is True
                assert pub["result"]["verified_ok"] is True
                acc = st.get_account(pub["result"]["id"])
                assert acc is not None and acc["proxy"]["server"] == "http://127.0.0.1:8080"
                assert "vip" in acc["groups"] and acc["cookies"]["hatch_sess"] == raw_secret
                assert acc["cookies"]["extra_k"] == "ev"
            finally:
                s2.close(); t2.join(timeout=2.0)

            # 3) MuseSessionUnavailable (200 unassigned) still auto-imports
            def _unavail(c, e, p):
                exc = MuseSessionUnavailable("unassigned")
                exc.cookies = {**c, "__Host-hatch_one_tap": "ot_updated"}
                exc.cookies_exp = dict(e)
                raise exc

            s3 = li.LoginImportSession(
                label="unassigned-acc", verify_fn=_unavail, import_fn=app_mod._finalize_login_import_account,
            )
            s3.status = "ready"
            t3 = _attach_cookie_ws(s3, raw_cookies)
            try:
                assert s3.check_and_import(force_on_transient=True) is True
                assert s3.status == "imported"
                assert s3.result["verified_ok"] is None
                acc3 = st.get_account(s3.result["id"])
                assert acc3["cookies"]["__Host-hatch_one_tap"] == "ot_updated"
            finally:
                s3.close(); t3.join(timeout=2.0)

            # 4) Transient error stays ready on auto-poll, imports on force_on_transient=True
            s4 = li.LoginImportSession(
                label="transient-acc",
                verify_fn=lambda c, e, p: (_ for _ in ()).throw(RuntimeError("net blip")),
                import_fn=app_mod._finalize_login_import_account,
            )
            s4.status = "ready"
            t4 = _attach_cookie_ws(s4, raw_cookies)
            try:
                assert s4.check_and_import(force_on_transient=False) is False
                assert s4.check_and_import(force_on_transient=False) is False and s4.status == "ready"
                assert s4.check_and_import(force_on_transient=True) is True and s4.status == "imported"
                assert s4.result["verified_ok"] is None
            finally:
                s4.close(); t4.join(timeout=2.0)

            # 5) Updating existing account_id clears receipt/breaker and blocks busy accounts
            existing = st.add_account({"hatch_sess": "old"}, label="existing-lbl")
            eid = existing["id"]
            app_mod._PROXY_TEST_RECEIPTS[eid] = {"ok": True}
            for _a in st.accounts:
                if _a["id"] == eid:
                    _a["consecutive_failures"] = 5
                    _a["circuit_open_until"] = int(time.time()) + 60
                    _a["circuit_reason"] = "test"
            s5_secret = "s5_fresh_secret_123"
            s5_cookies = [dict(c, value=s5_secret) if c.get("name") == "hatch_sess" else dict(c) for c in raw_cookies]
            s5 = li.LoginImportSession(account_id=eid, label="ignored", verify_fn=None, import_fn=app_mod._finalize_login_import_account)
            s5.status = "ready"
            t5 = _attach_cookie_ws(s5, s5_cookies)
            try:
                assert s5.check_and_import(force_on_transient=True) is True
                assert s5.result["mode"] == "updated" and s5.result["id"] == eid
                assert eid not in app_mod._PROXY_TEST_RECEIPTS
                updated = st.get_account(eid)
                assert updated["cookies"]["hatch_sess"] == s5_secret
                assert updated["circuit_open_until"] == 0
                assert updated["consecutive_failures"] == 0
            finally:
                s5.close(); t5.join(timeout=2.0)

            pool.busy_accounts.add(eid)
            try:
                try:
                    app_mod._finalize_login_import_account(
                        SimpleNamespace(label="x", proxy=None, groups=[], account_id=eid),
                        {"hatch_sess": "new"}, {}, True, "note",
                    )
                    raise AssertionError("expected busy account error")
                except RuntimeError as exc:
                    assert "正在执行任务" in str(exc)
            finally:
                pool.busy_accounts.discard(eid)
    print("PASS: auto cookie detection, AuthError retry, SessionUnavailable, transient, update & busy guard")


def test_fastapi_http_and_ws_integration():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        pool = SimpleNamespace(cond=threading.RLock(), busy_accounts=set())
        eng = _FakeEngine()
        mgr = li.LoginImportManager(eng, max_sessions=1, verify_fn=None, import_fn=app_mod._finalize_login_import_account)
        raw_secret = "ws_secret_cookie_999"
        raw_cookies = [{"name": "hatch_sess", "value": raw_secret, "domain": "muse.ai", "path": "/", "expires": int(time.time()) + 3600}]
        fake_ws_list: list[_QueueFakeWS] = []
        threads: list[threading.Thread] = []

        def _fake_start(self, _engine):
            self._engine = _engine
            self.status = "ready"
            self._publish_frame("dGVzdGZyYW1l")
            t = _attach_cookie_ws(self, raw_cookies)
            fake_ws_list.append(self._ws)
            threads.append(t)

        with patch.object(app_mod, "store", st), \
             patch.object(app_mod, "ACCOUNT_POOL", pool), \
             patch.object(app_mod, "LOGIN_IMPORT_MANAGER", mgr), \
             patch.object(app_mod.CFG, "api_key", "v1210-master-key"), \
             patch.object(app_mod.CFG, "viewer_key", "v1210-viewer-key"), \
             patch.object(app_mod, "_public_base", lambda: "https://demo.example"), \
             patch.object(li.LoginImportSession, "start", _fake_start):
            app_mod._AUTH_FAIL_BUCKETS.clear()
            client = TestClient(app_mod.app)

            # Auth checks
            assert client.post("/admin/login-sessions", json={}).status_code == 401
            assert client.post("/admin/login-sessions", json={}, headers={"Authorization": "Bearer v1210-viewer-key"}).status_code == 403

            # Missing proxy/account & busy account checks
            hdr = {"Authorization": "Bearer v1210-master-key"}
            assert client.post("/admin/login-sessions", json={"proxy_id": "missing"}, headers=hdr).status_code == 404
            assert client.post("/admin/login-sessions", json={"account_id": "missing"}, headers=hdr).status_code == 404
            existing = st.add_account({"hatch_sess": "old"}, label="busy-one")
            pool.busy_accounts.add(existing["id"])
            assert client.post("/admin/login-sessions", json={"account_id": existing["id"]}, headers=hdr).status_code == 409
            pool.busy_accounts.discard(existing["id"])

            # Create session
            r = client.post("/admin/login-sessions", json={"label": "web-01", "groups": ["g1"]}, headers=hdr)
            assert r.status_code == 200, r.text
            data = r.json()
            sid = data["session"]["id"]
            tok = data["token"]
            assert data["import_path"] == f"/login-import/{tok}"
            assert data["import_url"] == f"https://demo.example/login-import/{tok}"
            assert raw_secret not in r.text

            # Concurrency cap -> 429
            assert client.post("/admin/login-sessions", json={"label": "web-02"}, headers=hdr).status_code == 429

            # List & get
            assert any(s["id"] == sid for s in client.get("/admin/login-sessions", headers=hdr).json()["sessions"])
            assert client.get(f"/admin/login-sessions/{sid}", headers=hdr).json()["session"]["label"] == "web-01"
            assert client.get("/admin/login-sessions/nonexistent", headers=hdr).status_code == 404

            # GET /login-import/{token} headers & security
            pg = client.get(f"/login-import/{tok}")
            assert pg.status_code == 200
            assert pg.headers.get("cache-control") == "no-store"
            assert pg.headers.get("x-frame-options") == "DENY"
            assert "onclick=" not in pg.text.lower()

            # Bad token -> 404 and increments auth fail bucket
            app_mod._AUTH_FAIL_BUCKETS.clear()
            bad_pg = client.get("/login-import/not_a_real_token")
            assert bad_pg.status_code == 404
            assert len(app_mod._AUTH_FAIL_BUCKETS) >= 1

            def _expect_ws_close(path: str, code: int, headers: dict | None = None):
                try:
                    with client.websocket_connect(path, headers=headers or {}) as ws:
                        ws.receive_text()
                    raise AssertionError(f"expected close {code} for {path}")
                except Exception as exc:
                    assert getattr(exc, "code", None) == code, f"expected {code}, got {exc!r} (code={getattr(exc, 'code', None)})"

            # WS rejects bad token (4404) and evil origin (4403)
            _expect_ws_close("/ws/login-import/bad_tok", 4404)
            _expect_ws_close(f"/ws/login-import/{tok}", 4403, headers={"origin": "https://evil.example"})

            # Valid WS streams status & frame, accepts controls, emits imported without cookies
            with client.websocket_connect(f"/ws/login-import/{tok}", headers={"origin": "http://testserver"}) as ws:
                seen_types = []
                imported_msg = None
                for _ in range(3):
                    msg = ws.receive_json()
                    seen_types.append(msg["type"])
                    if msg["type"] == "frame":
                        break
                assert "status" in seen_types and "frame" in seen_types, seen_types
                ws.send_json({"type": "mouse", "action": "mousePressed", "x": 100, "y": 100, "button": "left"})
                ws.send_json({"type": "key", "action": "keyDown", "key": "Enter"})
                ws.send_json({"type": "text", "text": "hello@example.com"})
                ws.send_json({"type": "action", "action": "check_now"})
                for _ in range(10):
                    msg = ws.receive_json()
                    assert raw_secret not in json.dumps(msg)
                    if msg.get("type") == "status" and (msg.get("session") or {}).get("status") == "imported":
                        imported_msg = msg
                        break
                assert imported_msg is not None, "did not receive imported WS event"
                assert imported_msg["session"]["result"]["cookie_count"] >= 1

            # Cancelled session returns 410 on HTML and closes WS with 4410
            r_cancel = client.post("/admin/login-sessions", json={"label": "cancel-me"}, headers=hdr)
            assert r_cancel.status_code == 200
            sid2 = r_cancel.json()["session"]["id"]
            tok2 = r_cancel.json()["token"]
            assert client.delete(f"/admin/login-sessions/{sid2}", headers=hdr).status_code == 200
            assert client.delete("/admin/login-sessions/nonexistent", headers=hdr).status_code == 404
            assert client.get(f"/login-import/{tok2}").status_code == 410
            _expect_ws_close(f"/ws/login-import/{tok2}", 4410)

            # Log redaction
            redacted = app_mod._redact_log_text(f"GET /login-import/{tok} and /ws/login-import/{tok2}")
            assert tok not in redacted and tok2 not in redacted
            assert "/login-import/***" in redacted and "/ws/login-import/***" in redacted

            mgr.close_all()
            for t in threads:
                t.join(timeout=2.0)
    print("PASS: FastAPI HTTP/WS integration, auth/origin/410/429/4404/4410 & log redaction")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _MiniCDPBrowser:
    def __init__(self, ws_url: str):
        self._ws = websocket.create_connection(ws_url, timeout=15.0, max_size=64 << 20)
        self._id = 0
        self._lock = threading.Lock()

    def send(self, method: str, params: dict | None = None, timeout: float = 15.0) -> dict:
        with self._lock:
            self._id += 1
            mid = self._id
            self._ws.settimeout(timeout)
            self._ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                msg = json.loads(self._ws.recv())
                if msg.get("id") == mid:
                    if "error" in msg:
                        raise RuntimeError(f"{method}: {msg['error']}")
                    return msg
        raise TimeoutError(f"Browser CDP {method} timed out")

    def close(self):
        try:
            self._ws.close()
        except Exception:
            pass


def test_real_headless_chromium_e2e():
    chrome = find_chromium()
    if not chrome:
        print("SKIP: no Chromium binary found for real E2E test")
        return

    class _LoginHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return None

        def do_GET(self):
            if self.path.startswith("/do-login"):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Set-Cookie", "hatch_sess=real_httponly_e2e; HttpOnly; Path=/")
                self.end_headers()
                self.wfile.write(b"<!doctype html><html><body style='background:#065f46;color:#fff;font-size:40px;padding:60px'>LOGGED IN</body></html>")
                return
            if self.path.startswith("/api/session"):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"ok":true}')
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                b"<!doctype html><html><body style='margin:0;background:#111827'>"
                b"<a href='/do-login' style='position:fixed;left:40px;top:40px;width:400px;height:140px;"
                b"display:flex;align-items:center;justify-content:center;background:#2563eb;color:#fff;"
                b"font-size:36px;text-decoration:none;border-radius:12px'>Sign In E2E</a>"
                b"</body></html>"
            )

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _LoginHandler)
    http_port = httpd.server_address[1]
    http_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    http_thread.start()

    cdp_port = _free_port()
    proc = None
    browser = None
    mgr = None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        try:
            st = _make_store(tmp)
            profile_dir = Path(tmp) / "profile"
            profile_dir.mkdir(parents=True, exist_ok=True)
            args = [
                chrome,
                f"--remote-debugging-port={cdp_port}",
                f"--user-data-dir={profile_dir}",
                "--headless=new",
                "--disable-gpu",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-background-networking",
                "--disable-extensions",
                "--no-sandbox",
                "about:blank",
            ]
            kwargs: dict = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
            if os.name == "nt":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            else:
                kwargs["start_new_session"] = True
            proc = subprocess.Popen(args, **kwargs)

            ws_url = None
            deadline = time.monotonic() + 20.0
            while time.monotonic() < deadline:
                try:
                    with opener.open(f"http://127.0.0.1:{cdp_port}/json/version", timeout=2) as resp:
                        info = json.loads(resp.read().decode("utf-8"))
                        ws_url = info.get("webSocketDebuggerUrl")
                        if ws_url:
                            break
                except Exception:
                    time.sleep(0.2)
            assert ws_url, "Chromium CDP /json/version did not come up"
            browser = _MiniCDPBrowser(ws_url)

            class _RealEngine:
                def __init__(self):
                    self.cfg = SimpleNamespace(cdp_port=cdp_port, site_url=f"http://127.0.0.1:{http_port}/")
                    self.browser = browser
                    self._contexts_lock = threading.Lock()
                    self._active_contexts = set()
                    self._proxy_relays = set()
                    self._last_http_renew = {}

                def start(self):
                    return None

            eng = _RealEngine()
            pool = SimpleNamespace(cond=threading.RLock(), busy_accounts=set())
            with patch.object(app_mod, "store", st), \
                 patch.object(app_mod, "ACCOUNT_POOL", pool), \
                 patch.object(app_mod, "_record_audit", lambda *a, **k: None), \
                 patch.object(app_mod, "_publish_admin_event", lambda *a, **k: None):
                mgr = li.LoginImportManager(
                    eng,
                    max_sessions=1,
                    verify_fn=lambda c, e, p: {"cookies": c, "cookies_exp": e},
                    import_fn=app_mod._finalize_login_import_account,
                )
                sess = mgr.create_session(label="e2e-real", site_url=f"http://127.0.0.1:{http_port}/", ttl_sec=120)

                # Wait for real JPEG frame
                deadline = time.monotonic() + 15.0
                frame = None
                while time.monotonic() < deadline:
                    frame = sess.latest_frame()
                    if frame and frame.get("data"):
                        break
                    time.sleep(0.1)
                assert frame is not None, "no real JPEG frame received from Chromium"
                jpg = base64.b64decode(frame["data"])
                assert jpg[:2] == b"\xff\xd8", f"frame is not JPEG: {jpg[:4]!r}"

                # Click the Sign In link inside the isolated Chromium page
                sess.dispatch_mouse({"type": "mousePressed", "x": 200, "y": 110, "button": "left", "clickCount": 1})
                sess.dispatch_mouse({"type": "mouseReleased", "x": 200, "y": 110, "button": "left", "clickCount": 1})

                # Wait for automatic HttpOnly cookie capture & import
                deadline = time.monotonic() + 15.0
                while time.monotonic() < deadline:
                    if sess.status == "imported":
                        break
                    time.sleep(0.2)
                assert sess.status == "imported", f"expected imported, got status={sess.status} url={sess.current_url} err={sess.error}"
                assert "real_httponly_e2e" not in json.dumps(sess.public_info())
                acc_id = sess.result["id"]
                acc = st.get_account(acc_id)
                assert acc is not None and acc["cookies"].get("hatch_sess") == "real_httponly_e2e"
                assert acc["label"] == "e2e-real"
        finally:
            if mgr is not None:
                mgr.close_all()
            if browser is not None:
                browser.close()
            if proc is not None:
                stop_process_tree(proc)
            httpd.shutdown()
            httpd.server_close()
    print("PASS: real headless Chromium E2E screencast + mouse click + HttpOnly cookie auto-import")


def test_frontend_i18n_docker_tracked_paths():
    admin_bytes = (ROOT / "admin.html").read_bytes()
    assert b"\r\n" not in admin_bytes, "admin.html must use pure LF"
    admin = admin_bytes.decode("utf-8")
    for marker in ('data-copt="weblogin"', 'id="wlLinkBox"', 'startWebLoginImport', 'renderWebLoginProxySelect', 'POST /admin/login-sessions'):
        assert marker in admin, f"missing marker in admin.html: {marker}"

    proc = subprocess.run(
        ["node", "-e", "const fs=require('fs'); new Function(fs.readFileSync('web/js/weblogin.js','utf8'));"],
        cwd=str(ROOT), capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 0, f"weblogin.js syntax error: {proc.stderr}"

    i18n = (ROOT / "web" / "js" / "i18n.js").read_text(encoding="utf-8")
    assert '"方式四：网页直接登录导入": "Option 4: Web Login Import"' in i18n
    assert '"weblogin-hint":' in i18n

    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "login_import.py" in dockerfile
    assert "login_import.py" in app_mod.TRACKED_REPO_PATHS
    print("PASS: admin.html markers, pure LF, weblogin.js syntax, EN i18n, Dockerfile & TRACKED_REPO_PATHS")


if __name__ == "__main__":
    test_extract_muse_cookies()
    test_manager_cap_ttl_and_lookup()
    test_multiplexed_cdp_and_input_clamping()
    test_auto_cookie_detection_and_import_flows()
    test_fastapi_http_and_ws_integration()
    test_real_headless_chromium_e2e()
    test_frontend_i18n_docker_tracked_paths()
    print("ALL v1.21.0 WEB LOGIN IMPORT TESTS PASSED")
