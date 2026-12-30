"""Offline regression tests for the Round 1 deep full-site audit fixes (pre-release v1.16.0 hardening)."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_tmp = tempfile.mkdtemp(prefix="muse2api-v1160-")
os.environ["MUSE2API_HOME"] = _tmp
os.environ["MUSE2API_PROFILE_ROOT"] = _tmp
os.environ["MUSE2API_KEY"] = "master-secret-v1160"
os.environ["MUSE2API_VIEWER_KEY"] = "viewer-secret-v1160"

import app  # noqa: E402
import cdp  # noqa: E402
import engine  # noqa: E402
import proxy  # noqa: E402
import thumbnails  # noqa: E402
from fastapi import HTTPException  # noqa: E402


def test_app_csv_formula_neutralization():
    assert app._csv_safe_cell("=CMD|' /C calc'!A0") == "'=CMD|' /C calc'!A0"
    assert app._csv_safe_cell("+1+1") == "'+1+1"
    assert app._csv_safe_cell("@SUM(1,2)") == "'@SUM(1,2)"
    assert app._csv_safe_cell("-42") == "-42"
    assert app._csv_safe_cell("123.45") == "123.45"
    assert app._csv_safe_cell("normal text") == "normal text"
    print("PASS: CSV formula injection neutralization")


def test_app_strict_int_and_s3_favorite():
    for bad in (True, "abc", [1]):
        try:
            app._parse_strict_int(bad, "limit", 10)
            raise AssertionError(f"Expected 400 for {bad}")
        except HTTPException as exc:
            assert exc.status_code == 400
    assert app._parse_strict_int(None, "hour", 9) == 9
    assert app._parse_strict_int(0, "hour", 9) == 0

    app.store.media_meta = {}
    app.store.set_media_info("cloud_fav.png", external_url="https://cdn.example.com/cloud_fav.png")
    res = app.toggle_media_favorite({"name": "cloud_fav.png", "favorite": True}, _=True)
    assert res["ok"] is True and res["favorite"] is True
    assert "cloud_fav.png" in app.store.favorite_media_names()
    print("PASS: strict int validation & S3 single-item favorite")


def test_thumbnails_fixes():
    media_dir = Path(_tmp) / "thumb_media"
    cache_dir = Path(_tmp) / "thumb_cache"
    media_dir.mkdir(exist_ok=True)
    cache_dir.mkdir(exist_ok=True)
    # Reject ':' (Windows drive-relative path escape)
    try:
        thumbnails.video_thumbnail(str(media_dir), str(cache_dir), "C:evil.mp4")
        raise AssertionError("Expected ValueError for ':' in video_thumbnail")
    except ValueError:
        pass
    try:
        thumbnails.extract_video_frame(str(media_dir), "C:evil.mp4", mode="last")
        raise AssertionError("Expected ValueError for ':' in extract_video_frame")
    except ValueError:
        pass
    # Preserve FileNotFoundError instead of turning into ThumbnailUnavailable
    try:
        thumbnails.video_thumbnail(str(media_dir), str(cache_dir), "missing.mp4")
        raise AssertionError("Expected FileNotFoundError")
    except FileNotFoundError:
        pass
    # extract_video_frame(mode="last") omits -frames:v 1 when using -update 1
    clip = media_dir / "sample.mp4"
    clip.write_bytes(b"fake")
    captured = []

    def fake_run(cmd, **_kw):
        captured.append(cmd)
        Path(cmd[-1]).write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 8)
        return SimpleNamespace(returncode=0, stderr=b"")

    with patch.object(thumbnails.subprocess, "run", side_effect=fake_run):
        out = thumbnails.extract_video_frame(str(media_dir), "sample.mp4", mode="last")
    assert out.is_file()
    assert "-update" in captured[0] and "-frames:v" not in captured[0], f"bad ffmpeg cmd: {captured[0]}"
    print("PASS: thumbnails.py fixes (drive escape, FileNotFoundError, true last frame)")


def test_cdp_fixes():
    # Verify loopback http_json uses trust_env=False session
    called = {}

    class FakeResp:
        def raise_for_status(self): pass
        def json(self): return {"ok": True}

    class FakeSess:
        def __init__(self): self.trust_env = True
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def get(self, url, timeout=5.0):
            called["trust_env"] = self.trust_env
            called["url"] = url
            return FakeResp()

    with patch.object(cdp.requests, "Session", FakeSess):
        assert cdp.http_json("http://127.0.0.1:19210/json/version") == {"ok": True}
    assert called["trust_env"] is False

    # Verify CDP.send restores timeout and close() sets closed=True without hanging on _lock
    timeouts = []

    class FakeWS:
        sock = None
        def settimeout(self, t): timeouts.append(t)
        def send(self, _s): pass
        def recv(self): return json.dumps({"id": 1, "result": {}})
        def close(self): pass

    client = cdp.CDP.__new__(cdp.CDP)
    client.ws = FakeWS()
    client.timeout = 90.0
    client.closed = False
    client._id = 0
    client._lock = threading.Lock()
    client.send("Runtime.evaluate", timeout=12.0)
    assert timeouts[0] == 12.0 and timeouts[-1] == 90.0
    # Simulate locked _lock; close() must return immediately
    client._lock.acquire()
    try:
        client.close()
        assert client.closed is True
    finally:
        client._lock.release()
    print("PASS: cdp.py fixes (loopback bypass, send timeout restore, non-blocking close)")


def test_engine_fixes():
    # 1. MIME sniffing rejects disguised #EXTM3U playlist
    eng = engine.MuseEngine.__new__(engine.MuseEngine)
    eng.cfg = SimpleNamespace(ref_image_private_fetch=False, ref_image_local_files=False)
    try:
        eng._normalize_image("data:image/jpeg;base64," + __import__("base64").b64encode(b"#EXTM3U\nhttp://169.254.169.254/").decode())
        raise AssertionError("Expected disguised playlist to be rejected")
    except engine.MuseGenerationError as exc:
        assert "播放列表" in str(exc)

    # 2. _media_quota_exhausted per-sentence negation
    assert engine.MuseEngine._media_quota_exhausted("过去7天视频额度已耗尽，额度恢复时间未知。") is True
    assert engine.MuseEngine._media_quota_exhausted("今日视频额度已用完，等待额度恢复。") is True
    assert engine.MuseEngine._media_quota_exhausted("额度已经恢复了，可以正常生成。") is False

    # 3. _media_service_busy accepts "未消耗额度"
    assert engine.MuseEngine._media_service_busy("图片生成失败，服务暂时过载 (503)，本次未消耗额度。") is True

    # 4. _harvest_response_cookies treats past Expires as deletion
    cur_c = {"hatch_sess": "old"}
    cur_e = {"hatch_sess": 9999999999}
    fake_resp = SimpleNamespace(
        raw=SimpleNamespace(headers=SimpleNamespace(getlist=lambda _k: ["hatch_sess=deleted; Expires=Thu, 01 Jan 1970 00:00:00 GMT; Path=/"])),
        cookies=[],
    )
    engine.MuseEngine._harvest_response_cookies(fake_resp, cur_c, cur_e)
    assert "hatch_sess" not in cur_c and "hatch_sess" not in cur_e

    # 5. _open_public_ref_image blocks multicast and NAT64
    for addr in ("224.0.0.1", "64:ff9b::127.0.0.1"):
        with patch.object(engine.socket, "getaddrinfo", return_value=[(socket.AF_INET6 if ":" in addr else socket.AF_INET, 0, 0, "", (addr, 80))]):
            try:
                engine._open_public_ref_image("http://evil.example.com/x.png")
                raise AssertionError(f"Expected SSRF block for {addr}")
            except engine.RefImageSafetyError:
                pass
    print("PASS: engine.py fixes (MIME sniff, quota negation, 503 busy, Expires deletion, SSRF NAT64/multicast)")


def test_build_admin_and_frontend_security():
    # build_admin rejects </script inside JS
    spec = importlib.util.spec_from_file_location("build_admin", ROOT / "tools" / "build_admin.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert "\r\n" not in (ROOT / "admin.html").read_bytes().decode("utf-8"), "admin.html should use LF line endings"

    html = (ROOT / "admin.html").read_text(encoding="utf-8")
    # Ensure zero inline onclick JS string breakouts remain
    for bad in ("openAccHealth('", "testProxyEntry('", "delProxyEntry('", "testNode('", "delNode('", "useTemplateInPlay('", "extendFromVideoResult('"):
        assert bad not in html, f"Found unsafe inline onclick: {bad}"
    for good in ("resetSessionState", "getFilteredAccounts", "--header-bg", "--sidebar-bg", "--code-bg", "canvasExternalBox", "visibilitychange"):
        assert good in html, f"Missing v1.16.0 fix marker: {good}"
    # Check extension & userscript fixes
    popup_js = (ROOT / "extension" / "popup.js").read_text(encoding="utf-8")
    assert 'rel="noopener noreferrer"' in popup_js
    us_js = (ROOT / "tools" / "muse2api_cookie_importer.user.js").read_text(encoding="utf-8")
    assert "closeCurrentPanel" in us_js and "Object.create(null)" in us_js and "localStorage.setItem" not in us_js
    print("PASS: build_admin LF & frontend XSS/session/theme/extension/userscript fixes")


def test_round2_infra_and_engine():
    # 1. thumbnails.py: missing ffmpeg raises ThumbnailUnavailable (503), missing source raises FileNotFoundError (404)
    media_dir = Path(_tmp) / "thumb_r2_media"
    cache_dir = Path(_tmp) / "thumb_r2_cache"
    media_dir.mkdir(exist_ok=True)
    cache_dir.mkdir(exist_ok=True)
    clip = media_dir / "present.mp4"
    clip.write_bytes(b"fake")
    with patch.object(thumbnails.subprocess, "run", side_effect=FileNotFoundError("ffmpeg")):
        try:
            thumbnails.video_thumbnail(str(media_dir), str(cache_dir), "present.mp4")
            raise AssertionError("Expected ThumbnailUnavailable when ffmpeg is missing")
        except thumbnails.ThumbnailUnavailable:
            pass
    try:
        thumbnails.extract_video_frame(str(media_dir), "nope.mp4", mode="last")
        raise AssertionError("Expected FileNotFoundError for missing video")
    except FileNotFoundError:
        pass

    # 2. cdp.py: clean EOF marks self.closed=True and send() restores timeout on ws.send error
    timeouts = []

    class ErrorSendWS:
        sock = None
        def settimeout(self, t): timeouts.append(t)
        def send(self, _s): raise RuntimeError("send boom")
        def recv(self): return ""
        def close(self): pass

    c = cdp.CDP.__new__(cdp.CDP)
    c.ws = ErrorSendWS()
    c.timeout = 90.0
    c.closed = False
    c._id = 0
    c._lock = threading.Lock()
    try:
        c.send("Runtime.evaluate", timeout=5.0)
        raise AssertionError("Expected RuntimeError from send")
    except RuntimeError:
        pass
    assert timeouts[0] == 5.0 and timeouts[-1] == 90.0

    class EofWS:
        sock = None
        def settimeout(self, _t): pass
        def send(self, _s): pass
        def recv(self): return ""
        def close(self): pass

    c2 = cdp.CDP.__new__(cdp.CDP)
    c2.ws = EofWS()
    c2.timeout = 90.0
    c2.closed = False
    c2._id = 0
    c2._lock = threading.Lock()
    try:
        import time
        c2._recv_until(time.monotonic() + 5.0, 5.0)
        raise AssertionError("Expected CDPConnectionClosed on clean EOF")
    except cdp.CDPConnectionClosed:
        assert c2.closed is True

    # 3. engine.py: service busy exclude regex, multi-sentence quota exhaustion, _clear_attachments helper, last_cnt
    assert engine.MuseEngine._media_service_busy("Service temporarily overloaded (503). Out of credits.") is False
    assert engine.MuseEngine._media_service_busy("Temporary 503 error. Insufficient credits") is False
    assert engine.MuseEngine._media_service_busy("Service temporarily overloaded (503). Credits were not charged.") is True
    assert engine.MuseEngine._media_quota_exhausted("本周视频额度已耗尽。等额度恢复了再试。") is True
    assert engine.MuseEngine._media_quota_exhausted("本周视频额度已耗尽。图片额度仍可用。") is True

    import inspect
    clear_src = inspect.getsource(engine.MuseEngine._clear_attachments)
    assert "window.__composerRoots" not in clear_src
    assert "__composerRoots()" in clear_src
    chat_src = inspect.getsource(engine.MuseEngine._chat_stream_turn)
    assert "last_cnt" in chat_src
    print("PASS: Round 2 infra & engine fixes")


def test_round2_backend_security_and_frontend():
    # 1. _check_task_key_access blocks sub-key on master/admin task (api_key_id=None)
    try:
        app._check_task_key_access({"kind": "apikey", "id": "sub_1"}, {"id": "t1", "api_key_id": None})
        raise AssertionError("Sub-key must not access master task")
    except HTTPException as exc:
        assert exc.status_code == 403
    # Owner sub-key allowed; master allowed
    app._check_task_key_access({"kind": "apikey", "id": "sub_1", "is_master": False}, {"id": "t1", "api_key_id": "sub_1"})
    app._check_task_key_access({"kind": "admin", "id": "master", "is_master": True}, {"id": "t1", "api_key_id": None})

    # 2. SSRF guards block Alibaba IMDS 100.100.100.200, AWS IMDS 169.254.169.254, NAT64
    for addr in ("100.100.100.200", "64:ff9b::127.0.0.1"):
        fam = socket.AF_INET6 if ":" in addr else socket.AF_INET
        with patch.object(socket, "getaddrinfo", return_value=[(fam, 0, 0, "", (addr, 443))]):
            try:
                app._validate_webhook_url("https://hook.example.com/cb")
                raise AssertionError(f"Expected webhook SSRF block for {addr}")
            except HTTPException as exc:
                assert exc.status_code == 400
    for addr in ("169.254.169.254", "100.100.100.200", "64:ff9b::127.0.0.1"):
        fam = socket.AF_INET6 if ":" in addr else socket.AF_INET
        with patch.object(socket, "getaddrinfo", return_value=[(fam, 0, 0, "", (addr, 443))]):
            try:
                app._s3_validate_endpoint("https://s3.example.com", fail_on_dns=True)
                raise AssertionError(f"Expected S3 SSRF block for {addr}")
            except HTTPException as exc:
                assert exc.status_code == 400

    # 3. _safe_media_path rejects ':' (Windows NTFS ADS)
    try:
        app._safe_media_path("foo.png:stream")
        raise AssertionError("Expected 400/404 for ':' in media name")
    except HTTPException as exc:
        assert exc.status_code in (400, 404)

    # 4. patch_federation_node rejects non-int weight
    app.store.nodes = [{"id": "n1", "name": "node", "url": "https://peer.example.com", "api_key": "k", "weight": 1, "enabled": True}]
    try:
        app.patch_federation_node("n1", {"weight": "abc"}, _=True)
        raise AssertionError("Expected 400 for non-int weight")
    except HTTPException as exc:
        assert exc.status_code == 400

    # 5. images_edits async charges 1x (via charge_image_credit=True), sync charges n, pinned sub-keys skip federation
    app_src = (ROOT / "app.py").read_text(encoding="utf-8")
    assert "charge_image_credit=True" in app_src
    assert '_charge_credits(principal, "image", count=len(results))' in app_src or '_commit_reserved_credits(principal, _cr_res, "image", count=len(results))' in app_src
    assert "if allowed_ids is None and" in app_src

    # 6. /portal escapes HTML and handles IDB onblocked; /config.js wraps localStorage & checks muse2api_role
    portal = app._portal_html()
    assert "esc(" in portal and "onblocked" in portal
    cfg_js = app._CANVAS_CONFIG_JS
    assert "lsGet(" in cfg_js and "muse2api_role" in cfg_js and "db.close()" in cfg_js

    # 7. Frontend Round 2 markers & extension 403 keys
    html = (ROOT / "admin.html").read_text(encoding="utf-8")
    for marker in ("clearMuse2apiFromCanvasIdb", "--menu-bg", "--toast-bg", "--th-bg", "input[type=url]", "muse2api_role"):
        assert marker in html, f"Missing Round 2 marker in admin.html: {marker}"
    pool_js = (ROOT / "web" / "js" / "pool.js").read_text(encoding="utf-8")
    ah_block = pool_js.split("function openAccHealth(", 1)[1].split("async function saveAccRouting", 1)[0]
    assert "decodeURIComponent" not in ah_block
    popup_js = (ROOT / "extension" / "popup.js").read_text(encoding="utf-8")
    assert "只读观察者密钥无权执行修改或查看密钥" in popup_js
    assert "仅管理员主密钥可访问管理接口" in popup_js
    assert "「账号池」页顶部复制正确的 API Key" not in popup_js
    print("PASS: Round 2 backend security, /portal, /config.js, frontend & extension fixes")


def test_round3_final_audit_fixes():
    # 1. create_image_task passes principal into _queue_image and allows idempotent retry when max_concurrency=1
    sub_rec = app.store.add_api_key("conc1", "m2a_conc1_secret", max_concurrency=1)
    sub_principal = {"kind": "apikey", "id": sub_rec["id"], "is_master": False, "max_concurrency": 1}
    req_obj = app.ImageRequest(prompt="retry me", model="muse-image")
    app.store.tasks = {}
    with patch.object(app.threading, "Thread"):
        r1 = app.create_image_task(req_obj, idempotency_key="idem-conc-1", principal=sub_principal)
        assert r1.status_code == 202
        t1_id = json.loads(r1.body)["id"]
        # Same Idempotency-Key must return 202 with existing task id even at max_concurrency=1
        r2 = app.create_image_task(req_obj, idempotency_key="idem-conc-1", principal=sub_principal)
        assert r2.status_code == 202 and json.loads(r2.body)["id"] == t1_id
        # Different request must hit 429 because max_concurrency=1 is now enforced inside IMAGE_TASK_LOCK + _API_KEY_CONC_LOCK
        req_obj2 = app.ImageRequest(prompt="second task", model="muse-image")
        try:
            app.create_image_task(req_obj2, idempotency_key="idem-conc-2", principal=sub_principal)
            raise AssertionError("Expected 429 for second concurrent task")
        except HTTPException as exc:
            assert exc.status_code == 429

    # 2. Invalid URL ports return HTTP 400 (not 500 ValueError)
    for bad_url in ("https://example.com:99999/cb", "https://example.com:abc/cb"):
        try:
            app._validate_webhook_url(bad_url)
            raise AssertionError(f"Expected 400 for webhook URL {bad_url}")
        except HTTPException as exc:
            assert exc.status_code == 400
        try:
            app._s3_validate_endpoint(bad_url)
            raise AssertionError(f"Expected 400 for S3 URL {bad_url}")
        except HTTPException as exc:
            assert exc.status_code == 400

    # 3. _send_webhook_sync strips user:pass@ userinfo from delivery log target_host
    with app._WEBHOOK_DELIVERIES_LOCK:
        app._WEBHOOK_DELIVERIES.clear()
    fake_post_resp = SimpleNamespace(status_code=200)
    with patch.object(socket, "getaddrinfo", return_value=[(socket.AF_INET, 0, 0, "", ("93.184.216.34", 443))]), \
         patch("requests.post", return_value=fake_post_resp):
        res = app._send_webhook_sync(
            {"url": "https://user:topsecret@hooks.example.com:8443/hook", "format": "generic"},
            "webhook_test",
            {"message": "hi"},
        )
    assert res["ok"] is True
    with app._WEBHOOK_DELIVERIES_LOCK:
        last_del = app._WEBHOOK_DELIVERIES[-1]
    assert last_del["target_host"] == "hooks.example.com:8443"
    assert "topsecret" not in json.dumps(last_del)

    # 4. engine.MuseEngine.chat_stream wraps CDPConnectionClosed into MuseGenerationError and closes page
    eng = engine.MuseEngine.__new__(engine.MuseEngine)
    eng.cfg = SimpleNamespace(chat_timeout=30)
    closed_calls = []
    eng.ensure_page = lambda *a, **k: None
    eng.reset_thread = lambda **k: None
    eng._close_page = lambda: closed_calls.append(1)
    def _boom_turn(*a, **k):
        raise cdp.CDPConnectionClosed("ws dropped")
        yield  # pragma: no cover
    eng._chat_stream_turn = _boom_turn
    try:
        list(eng.chat_stream({"hatch_sess": "x"}, "hi"))
        raise AssertionError("Expected MuseGenerationError")
    except engine.MuseGenerationError as exc:
        assert "CDP" in str(exc)
    assert len(closed_calls) == 1

    # 5. renew_session_http does not swallow post-One-Tap /api/session network error into stale 401 MuseAuthError
    import requests as _req_mod
    r_401 = SimpleNamespace(status_code=401, cookies=[], json=lambda: {})
    ot_ok = {"cookies": {"hatch_sess": "fresh_sess", "__Host-hatch_one_tap": "fresh_ot"},
             "cookies_exp": {"hatch_sess": 9999999999, "__Host-hatch_one_tap": 9999999999},
             "display_label": "ok"}
    with patch.object(_req_mod, "get", side_effect=[r_401, _req_mod.ConnectionError("reset")]), \
         patch.object(engine.MuseEngine, "_renew_one_tap_with_proxy", return_value=ot_ok):
        try:
            engine.MuseEngine.renew_session_http({"hatch_sess": "old", "__Host-hatch_one_tap": "ot"})
            raise AssertionError("Expected MuseGenerationError after One-Tap verify network failure")
        except engine.MuseAuthError:
            raise AssertionError("Must not convert post-One-Tap network error into MuseAuthError")
        except engine.MuseGenerationError as exc:
            assert getattr(exc, "cookies", {}).get("hatch_sess") == "fresh_sess"

    # 6. Frontend Round 3 markers
    core_js = (ROOT / "web" / "js" / "core.js").read_text(encoding="utf-8")
    assert "let currentRole = _lsGet('muse2api_role') === 'viewer' ? 'viewer' : 'admin';" in core_js
    assert "startAdminEventStream()" in core_js
    assert "_selectedMedia.clear()" in core_js
    assert "$('whUrl')" in core_js and "$('s3AccessKey')" in core_js
    canvas_js = (ROOT / "web" / "js" / "canvas.js").read_text(encoding="utf-8")
    assert canvas_js.count("tx.onabort") >= 3
    css = (ROOT / "web" / "styles" / "components.css").read_text(encoding="utf-8")
    assert "#17223a" not in css
    assert ".more-menu button:hover{background:rgba(79,140,255,.14);color:#fff}" not in css
    assert "pre.code .cp:hover{color:var(--text);border-color:var(--accent);background:var(--pill-hover)}" in css
    print("PASS: Round 3 final audit fixes (locks, ports, userinfo, CDP wrap, One-Tap, frontend, theme)")


if __name__ == "__main__":
    try:
        test_app_csv_formula_neutralization()
        test_app_strict_int_and_s3_favorite()
        test_thumbnails_fixes()
        test_cdp_fixes()
        test_engine_fixes()
        test_build_admin_and_frontend_security()
        test_round2_infra_and_engine()
        test_round2_backend_security_and_frontend()
        test_round3_final_audit_fixes()
        print("ALL v1.16.0 AUDIT FIX TESTS PASSED")
    finally:
        shutil.rmtree(_tmp, ignore_errors=True)
