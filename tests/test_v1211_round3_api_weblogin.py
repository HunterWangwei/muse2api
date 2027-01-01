"""Round 3 (v1.21.1) regression tests: core API headers & web login import WS/routes."""
from __future__ import annotations

import queue
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app as app_mod  # noqa: E402
import login_import as li  # noqa: E402
from store import Store  # noqa: E402


def _make_store(tmp: str) -> Store:
    data = Path(tmp) / "data"
    (data / "media").mkdir(parents=True, exist_ok=True)
    (data / "downloads").mkdir(parents=True, exist_ok=True)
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


def test_ws_origin_default_port_normalization():
    def _ws(origin: str, host: str):
        return SimpleNamespace(headers={"origin": origin, "host": host})

    with patch.object(app_mod, "_origins", ["https://muse.ai"]):
        assert app_mod._ws_origin_allowed(_ws("https://example.com", "example.com:443")) is True
        assert app_mod._ws_origin_allowed(_ws("https://example.com:443", "example.com")) is True
        assert app_mod._ws_origin_allowed(_ws("http://example.com", "example.com:80")) is True
        assert app_mod._ws_origin_allowed(_ws("http://example.com:80", "example.com")) is True
        assert app_mod._ws_origin_allowed(_ws("https://example.com:8443", "example.com")) is False
        assert app_mod._ws_origin_allowed(_ws("https://evil.example", "example.com")) is False
    print("PASS: _ws_origin_allowed default port normalization")


def test_disabled_proxy_default_ttl_superseded_ws_and_html_fixes():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        px_item = st.add_proxy("disabled-px", {"server": "http://127.0.0.1:8080"}, enabled=False)
        eng = SimpleNamespace(cfg=SimpleNamespace(cdp_port=19999, site_url="https://muse.ai/"))
        mgr = li.LoginImportManager(eng, max_sessions=2, default_ttl_sec=180)
        hdr = {"Authorization": "Bearer r3-master"}

        with patch.object(app_mod, "store", st), \
             patch.object(app_mod, "LOGIN_IMPORT_MANAGER", mgr), \
             patch.object(app_mod.CFG, "api_key", "r3-master"), \
             patch.object(app_mod.CFG, "viewer_key", ""), \
             patch.object(li.LoginImportSession, "start", lambda self, _e: setattr(self, "status", "ready")):
            client = TestClient(app_mod.app)

            # Disabled proxy_id rejected with 400
            r_bad = client.post("/admin/login-sessions", json={"proxy_id": px_item["id"]}, headers=hdr)
            assert r_bad.status_code == 400, (r_bad.status_code, r_bad.text)

            # Default TTL inherited from manager.default_ttl_sec
            r_ok = client.post("/admin/login-sessions", json={"label": "ttl-check"}, headers=hdr)
            assert r_ok.status_code == 200, r_ok.text
            tok = r_ok.json()["token"]
            sess = mgr.get_by_token(tok)
            assert sess is not None and sess.ttl_sec == 180

            # HTML contains 4409 handler, drawSeq guard, metaKey Cmd+V & isComposing
            html = client.get(f"/login-import/{tok}").text
            for marker in ("ev.code===4409", "superseded", "drawSeq", "ev.metaKey", "ev.isComposing"):
                assert marker in html, f"missing marker in login import HTML: {marker}"

            # Two concurrent WebSockets: WS2 supersedes WS1 and closes WS1 with 4409 promptly
            closed_codes: list[int | None] = []
            ws1_ready = threading.Event()
            t0 = time.monotonic()

            with client.websocket_connect(f"/ws/login-import/{tok}", headers={"origin": "http://testserver"}) as ws1:
                # Consume initial status
                msg1 = ws1.receive_json()
                assert msg1["type"] == "status"
                ws1_ready.set()

                def _open_ws2():
                    ws1_ready.wait(timeout=2.0)
                    with client.websocket_connect(f"/ws/login-import/{tok}", headers={"origin": "http://testserver"}) as ws2:
                        m2 = ws2.receive_json()
                        assert m2["type"] == "status"

                t2 = threading.Thread(target=_open_ws2, daemon=True)
                t2.start()
                try:
                    ws1.receive_text()
                except Exception as exc:
                    closed_codes.append(getattr(exc, "code", None))
                t2.join(timeout=3.0)
            elapsed = time.monotonic() - t0
            assert 4409 in closed_codes, f"expected 4409 close code on superseded WS, got {closed_codes}"
            assert elapsed < 5.0, f"superseded WS took too long to close: {elapsed:.2f}s"

            mgr.close_all()
    print("PASS: disabled proxy 400, default TTL, superseded WS 4409 & login HTML UX fixes")


def test_video_content_nosniff_header():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        vid = Path(tmp) / "data" / "media" / "sample.mp4"
        vid.write_bytes(b"\x00\x00\x00\x18ftypmp42")
        t = st.create_task("video", "sample prompt")
        tid = t["id"]
        st.update_task(tid, status="completed", result={"filename": "sample.mp4", "url": "/v1/media/sample.mp4"})
        with patch.object(app_mod, "store", st), \
             patch.object(app_mod.CFG, "base_dir", tmp), \
             patch.object(app_mod.CFG, "api_key", "r3-master"):
            client = TestClient(app_mod.app)
            r = client.get(f"/v1/videos/{tid}/content", headers={"Authorization": "Bearer r3-master"})
            assert r.status_code == 200, (r.status_code, r.text)
            assert r.headers.get("x-content-type-options") == "nosniff"
            assert r.headers.get("cache-control") == "private, no-store"
    print("PASS: GET /v1/videos/{id}/content returns nosniff & no-store")


if __name__ == "__main__":
    test_ws_origin_default_port_normalization()
    test_disabled_proxy_default_ttl_superseded_ws_and_html_fixes()
    test_video_content_nosniff_header()
    print("ALL v1.21.1 ROUND 3 TESTS PASSED")
