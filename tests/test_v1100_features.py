"""Offline regression tests for v1.10.0 (audit fixes, canvas asset sync, portal v2, batch keys, SSE & ops)."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_tmp = tempfile.mkdtemp(prefix="muse2api-v1100-")
os.environ["MUSE2API_HOME"] = _tmp
os.environ["MUSE2API_PROFILE_ROOT"] = _tmp
os.environ["MUSE2API_KEY"] = "master-secret-v1100"
os.environ["MUSE2API_VIEWER_KEY"] = "viewer-secret-v1100"

import app  # noqa: E402
from fastapi import HTTPException, Response  # noqa: E402


def _reset():
    app.CFG.api_key = "master-secret-v1100"
    app.CFG.viewer_key = "viewer-secret-v1100"
    app.CFG.chat_cache_ttl = 0
    app.store.accounts = []
    app.store.tasks = {}
    app.store.api_keys = []
    app.store.maintenance = {}
    app.store.nodes = []
    app._chat_cache_clear()
    app._CHAT_CACHE_STATS["hits"] = 0
    app._CHAT_CACHE_STATS["misses"] = 0
    app._AUDIT_LOG.clear()
    with app._EVENT_BUS_LOCK:
        app._EVENT_SUBSCRIBERS.clear()


def test_portal_v2_and_recommended_script():
    _reset()
    html = app._portal_html()
    assert "openai-chat" not in html, "Broken openai-chat scriptId must be removed"
    assert "openai-text" in html
    assert "openai-multimodal-video" in html
    assert "openCanvasWithKey" in html
    assert "curlCmd" in html

    lst = app.models(principal=app._master_principal())["data"]
    by_id = {m["id"]: m for m in lst}
    assert by_id["muse-spark"]["recommended_script"] == "openai-text"
    assert by_id["muse-image-2.0"]["recommended_script"] == "openai-image"
    assert by_id["muse-video"]["recommended_script"] == "openai-video"
    assert by_id["muse-video-2.0"]["recommended_script"] == "openai-multimodal-video"
    assert "recommended_script" not in app.MODELS[0]
    print("PASS: Portal v2 fixes & /v1/models recommended_script")


def test_viewer_readonly_endpoints():
    _reset()
    assert app.get_generation_queue(_="viewer") is not None
    assert app.get_maintenance_config(_="viewer") is not None
    assert app.get_keepalive_status(_="viewer") is not None
    assert asyncio.run(app.preview_storage_cleanup(include_media=False, _="viewer")) is not None
    print("PASS: Viewer key allowed on queue/maintenance/keepalive/cleanup-preview GET routes")


def test_responses_cache_and_peer_overflow():
    _reset()
    app.store.add_account({"hatch_sess": "s1"}, label="a1")
    app.store.save_maintenance({"chat_cache_ttl": 120})
    calls = {"n": 0}

    def fake_stream(*_a, **_kw):
        calls["n"] += 1
        return iter(["resp cached"])

    with patch.object(app, "safe_chat_stream", side_effect=fake_stream):
        r1 = Response()
        o1 = asyncio.run(app.responses_api(app.ResponsesRequest(model="muse-spark", input="hello", stream=False), response=r1, principal=app._master_principal()))
        r2 = Response()
        o2 = asyncio.run(app.responses_api(app.ResponsesRequest(model="muse-spark", input="hello", stream=False), response=r2, principal=app._master_principal()))
    assert calls["n"] == 1
    assert r1.headers["X-Muse2api-Cache"] == "MISS"
    assert r2.headers["X-Muse2api-Cache"] == "HIT"
    assert o1["output"][0]["content"][0]["text"] == o2["output"][0]["content"][0]["text"] == "resp cached"

    # Peer overflow when pool empty
    _reset()
    app.store.add_node("n1", "https://peer.example.com/v1", "m2a_peer")
    expected = {"id": "resp_peer", "object": "response", "status": "completed", "output": []}
    with patch.object(app, "_forward_to_peer_sync", return_value=expected) as mock_fwd:
        out = asyncio.run(app.responses_api(app.ResponsesRequest(model="muse-spark", input="overflow", stream=False), principal=app._master_principal()))
    assert out == expected and mock_fwd.called
    print("PASS: /v1/responses LRU cache & peer-node overflow")


def test_caller_scoped_task_lists():
    _reset()
    app.store.tasks = {
        "tv1": {"id": "tv1", "kind": "video", "status": "succeeded", "prompt": "v1", "api_key_id": "k1", "created_at": 100, "url": "/v1/media/v1.mp4"},
        "tv2": {"id": "tv2", "kind": "video", "status": "failed", "prompt": "v2", "api_key_id": "k2", "created_at": 101},
        "ti1": {"id": "ti1", "kind": "image", "status": "completed", "prompt": "i1", "api_key_id": "k1", "created_at": 102},
    }
    p_k1 = {"is_master": False, "id": "k1"}
    p_master = app._master_principal()

    m_vids = app.list_video_tasks(principal=p_master)["data"]
    assert len(m_vids) == 2
    k1_vids = app.list_video_tasks(principal=p_k1)["data"]
    assert len(k1_vids) == 1 and k1_vids[0]["id"] == "tv1" and k1_vids[0]["status"] == "completed" and k1_vids[0]["request_id"] == "tv1"
    k1_fail = app.list_video_tasks(status="failed", principal=p_k1)["data"]
    assert len(k1_fail) == 0
    k1_imgs = app.list_image_tasks(principal=p_k1)["data"]
    assert len(k1_imgs) == 1 and k1_imgs[0]["id"] == "ti1"
    print("PASS: Caller-scoped GET /v1/videos & GET /v1/images/tasks")


def test_batch_apikeys_creation():
    _reset()
    res = app.create_apikeys_batch({"prefix": "studio", "count": 3, "daily_limit": 50, "credit_limit": 200, "allowed_models": ["muse-image-2.0"]}, _=True)
    assert res["ok"] is True and res["count"] == 3
    names = [k["name"] for k in res["api_keys"]]
    assert names == ["studio-01", "studio-02", "studio-03"]
    assert len({k["key"] for k in res["api_keys"]}) == 3
    assert all(k["daily_limit"] == 50 and k["credit_limit"] == 200 for k in res["api_keys"])
    assert any(e["event"] == "subkey_batch_created" for e in app._AUDIT_LOG)

    for bad_count in (0, 51):
        try:
            app.create_apikeys_batch({"prefix": "x", "count": bad_count}, _=True)
            raise AssertionError("Out-of-range count must fail")
        except HTTPException as exc:
            assert exc.status_code == 400
    print("PASS: POST /admin/apikeys/batch & bounds validation")


def test_recover_error_accounts():
    _reset()
    a_err1 = app.store.add_account({"hatch_sess": "s1"}, label="e1")
    a_err2 = app.store.add_account({"hatch_sess": "s2"}, label="e2")
    a_ok = app.store.add_account({"hatch_sess": "s3"}, label="ok")
    app.store.update_account(a_err1["id"], ok=False)
    app.store.update_account(a_err2["id"], ok=False)
    app.store.update_account(a_ok["id"], ok=True)

    probed = []
    def fake_probe(aid, _q=False):
        probed.append(aid)
        return {"ok": aid == a_err1["id"], "id": aid}

    with patch.object(app, "_probe_account_sync", side_effect=fake_probe):
        res = asyncio.run(app.recover_error_accounts(_=True))
    assert set(probed) == {a_err1["id"], a_err2["id"]}
    assert res["tested"] == 2 and res["recovered"] == 1 and res["still_failed"] == 1
    assert any(e["event"] == "account_recover_errors" for e in app._AUDIT_LOG)
    print("PASS: POST /admin/accounts/recover-errors")


def test_sse_event_bus_and_ui_markers():
    _reset()

    async def _check():
        loop = asyncio.get_running_loop()
        q = asyncio.Queue(maxsize=10)
        with app._EVENT_BUS_LOCK:
            app._EVENT_SUBSCRIBERS.add((loop, q))
        try:
            app._record_audit("subkey_created", "hello", target="k1")
            await asyncio.sleep(0.05)
            ev = q.get_nowait()
            assert ev["type"] == "audit" and ev["data"]["event"] == "subkey_created"
        finally:
            with app._EVENT_BUS_LOCK:
                app._EVENT_SUBSCRIBERS.discard((loop, q))

        class FakeReq:
            async def is_disconnected(self):
                return True

        resp = await app.admin_events_sse(FakeReq(), _="viewer")
        assert resp.media_type == "text/event-stream"

    asyncio.run(_check())

    html = (ROOT / "admin.html").read_text(encoding="utf-8")
    for marker in (
        "pushMediaAssetsToCanvasIdb",
        "btnBatchCanvasMedia",
        "btnRecoverErrorAccs",
        "batchApiKeyDialog",
        "templatesPanel",
        "tplTableBody",
        "renderCanvasKeySelect",
        "submitBatchApiKeys",
    ):
        assert marker in html, f"Missing UI marker in admin.html: {marker}"
    # Verify default 2.0 ordering in both _CANVAS_CONFIG_JS and admin.html
    idx_img2 = app._CANVAS_CONFIG_JS.index("muse-image-2.0")
    idx_img1 = app._CANVAS_CONFIG_JS.index('"muse-image"')
    assert idx_img2 < idx_img1, "muse-image-2.0 must precede muse-image"
    idx_vid2 = app._CANVAS_CONFIG_JS.index("muse-video-2.0")
    idx_vid1 = app._CANVAS_CONFIG_JS.index('"muse-video"')
    assert idx_vid2 < idx_vid1, "muse-video-2.0 must precede muse-video"
    print("PASS: SSE event bus, 2.0 default ordering & admin.html UI markers")


if __name__ == "__main__":
    try:
        test_portal_v2_and_recommended_script()
        test_viewer_readonly_endpoints()
        test_responses_cache_and_peer_overflow()
        test_caller_scoped_task_lists()
        test_batch_apikeys_creation()
        test_recover_error_accounts()
        test_sse_event_bus_and_ui_markers()
        print("ALL v1.10.0 TESTS PASSED")
    finally:
        shutil.rmtree(_tmp, ignore_errors=True)
