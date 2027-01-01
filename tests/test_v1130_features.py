"""Offline regression tests for v1.13.0 (6 audit fixes, frame API, MCP v2.1, batch retry, subkey topup/batch-action, cluster test-all & hygiene check)."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_tmp = tempfile.mkdtemp(prefix="muse2api-v1130-")
os.environ["MUSE2API_HOME"] = _tmp
os.environ["MUSE2API_PROFILE_ROOT"] = _tmp
os.environ["MUSE2API_KEY"] = "master-secret-v1130"
os.environ["MUSE2API_VIEWER_KEY"] = "viewer-secret-v1130"

import app  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from fastapi.responses import RedirectResponse  # noqa: E402


async def _asgi_req(method: str, path: str, headers: dict | None = None, body: bytes = b""):
    hdrs = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in (headers or {}).items()]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method.upper(),
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("latin-1"),
        "query_string": b"",
        "headers": hdrs,
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 18610),
    }
    sent = False

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.request", "body": b"", "more_body": False}

    status = 0
    resp_headers = {}
    chunks = []

    async def send(msg):
        nonlocal status
        if msg["type"] == "http.response.start":
            status = msg["status"]
            for k, v in msg.get("headers") or []:
                resp_headers[k.decode("latin-1").lower()] = v.decode("latin-1")
        elif msg["type"] == "http.response.body":
            chunks.append(msg.get("body") or b"")

    await app.app(scope, receive, send)
    return status, resp_headers, b"".join(chunks)


def _reset():
    app.CFG.api_key = "master-secret-v1130"
    app.CFG.viewer_key = "viewer-secret-v1130"
    app.store.accounts = []
    app.store.tasks = {}
    app.store.api_keys = []
    app.store.media_meta = {}
    app.store.maintenance = {}
    app.store.s3 = {}
    app.store.nodes = []
    app.store.templates = []
    app._AUDIT_LOG.clear()
    with app._API_KEY_RPM_LOCK:
        app._API_KEY_RPM_BUCKETS.clear()
    os.makedirs(app.CFG.media_dir, exist_ok=True)
    thumb_dir = Path(app.CFG.data_dir) / "thumbnails"
    if thumb_dir.exists():
        shutil.rmtree(thumb_dir, ignore_errors=True)
    for f in Path(app.CFG.media_dir).glob("*"):
        if f.is_file():
            f.unlink()


def test_bug1_s3_redirect_and_anti_loop():
    _reset()
    app.store.set_media_info("gone.png", external_url="https://cdn.example.com/muse2api/gone.png")
    r = app.get_media("gone.png")
    assert isinstance(r, RedirectResponse) and r.status_code == 302
    assert r.headers["location"] == "https://cdn.example.com/muse2api/gone.png"

    # Anti-loop on /v1/media/{name}
    app.store.set_media_info("loop.png", external_url="https://muse.example.com/v1/media/loop.png")
    try:
        app.get_media("loop.png")
        raise AssertionError("Expected 404 for self-looping media redirect")
    except HTTPException as exc:
        assert exc.status_code == 404

    # /v1/videos/{task_id}/content redirects to S3 external_url when local file deleted
    app.store.tasks["tv_s3"] = {
        "id": "tv_s3",
        "kind": "video",
        "status": "completed",
        "url": "https://cdn.example.com/muse2api/clip_s3.mp4",
        "result": {"filename": "clip_s3.mp4", "url": "https://cdn.example.com/muse2api/clip_s3.mp4"},
    }
    app.store.set_media_info("clip_s3.mp4", external_url="https://cdn.example.com/muse2api/clip_s3.mp4")
    rv = app.get_video_content("tv_s3", principal=app._master_principal())
    assert isinstance(rv, RedirectResponse) and rv.status_code == 302
    assert rv.headers["location"] == "https://cdn.example.com/muse2api/clip_s3.mp4"

    # Anti-loop on /v1/videos/{task_id}/content
    app.store.tasks["tv_loop"] = {
        "id": "tv_loop",
        "kind": "video",
        "status": "completed",
        "url": "https://gw.example.com/v1/videos/tv_loop/content",
        "result": {},
    }
    try:
        app.get_video_content("tv_loop", principal=app._master_principal())
        raise AssertionError("Expected 404 for self-looping /content redirect")
    except HTTPException as exc:
        assert exc.status_code == 404
    print("PASS: Bug 1 - S3 delete_local 302 redirect and anti-loop protection")


def test_bug2_head_media_and_thumbnail():
    _reset()
    (Path(app.CFG.media_dir) / "sample.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 16)
    st, hdrs, body = asyncio.run(_asgi_req("HEAD", "/v1/media/sample.png"))
    assert st == 200 and body == b""
    assert hdrs.get("cache-control") == "public, max-age=604800"
    assert hdrs.get("content-security-policy") == "default-src 'none'; sandbox"

    # HEAD thumbnail route exists (returns 404 for non-existent file rather than 405)
    st_t, _, _ = asyncio.run(_asgi_req("HEAD", "/v1/media/missing.mp4/thumbnail"))
    assert st_t == 404
    print("PASS: Bug 2 - HEAD /v1/media/{name} and HEAD /v1/media/{name}/thumbnail")


def test_bug3_viewer_can_check_updates():
    _reset()
    fake_status = {"version": "1.13.0", "has_update": False}
    with patch.object(app, "_check_update_sync", return_value=fake_status):
        for ep in ("/admin/update/check", "/admin/repo/status"):
            st, _, raw = asyncio.run(_asgi_req(
                "GET", ep, headers={"Authorization": "Bearer viewer-secret-v1130"}
            ))
            assert st == 200, f"{ep} returned {st}: {raw}"
            assert json.loads(raw)["version"] == "1.13.0"
    print("PASS: Bug 3 - viewer key allowed on /admin/update/check and /admin/repo/status")


def test_bug4_and_5_estimate_full_preflight():
    _reset()
    sub = app.store.add_api_key(
        "preflight", "m2a_preflight_001",
        allowed_models=["muse-image-2.0"],
        allowed_endpoints=["image"],
        daily_limit=1,
        credit_limit=10,
    )
    p = {"is_master": False, "id": sub["id"], "allowed_accounts": [], "allowed_groups": []}

    # Allowed model & endpoint & quota
    r_ok = app.estimate_request(app.EstimateRequest(model="muse-image-2.0", n=1), principal=p)
    assert r_ok["can_afford"] is True and r_ok["model_allowed"] is True
    assert r_ok["endpoint_allowed"] is True and r_ok["quota_ok"] is True and r_ok["reason"] is None

    # Disallowed model
    r_m = app.estimate_request(app.EstimateRequest(model="muse-video-2.0"), principal=p)
    assert r_m["can_afford"] is False and r_m["model_allowed"] is False and r_m["reason"]

    # Credits insufficient
    r_c = app.estimate_request(app.EstimateRequest(model="muse-image-2.0", n=3), principal=p)
    assert r_c["can_afford"] is False and "积分" in (r_c["reason"] or "")

    # Daily quota exhausted
    ok_q, _ = app.store.consume_api_key_quota(sub["id"])
    assert ok_q is True
    r_q = app.estimate_request(app.EstimateRequest(model="muse-image-2.0", n=1), principal=p)
    assert r_q["can_afford"] is False and r_q["quota_ok"] is False and r_q["reason"]
    print("PASS: Bug 4/5 - POST /v1/estimate checks models, endpoints, quota & credits")


def test_bug6_retry_preserves_n_enhance_and_apikey():
    _reset()
    app.store.tasks["t_img_v113"] = {
        "id": "t_img_v113",
        "kind": "image",
        "status": "failed",
        "prompt": "aurora",
        "model": "muse-image-2.0",
        "n": 3,
        "enhance_prompt": True,
        "callback_url": "https://example.com/cb",
        "api_key_id": "ak_owner_1",
    }
    captured = {}

    def fake_queue(req, _prompt, _refs, api_key_id=None, **_kw):
        captured["n"] = req.n
        captured["enhance"] = req.enhance_prompt
        captured["cb"] = req.callback_url
        captured["ak"] = api_key_id
        t = app.store.create_task("image", req.prompt)
        if api_key_id:
            app.store.update_task(t["id"], api_key_id=api_key_id)
        return app.JSONResponse(status_code=202, content={"id": t["id"], "status": "queued"})

    with patch.object(app, "_queue_image", side_effect=fake_queue):
        res = asyncio.run(app.retry_admin_task("t_img_v113", _=True))
    assert res["ok"] is True
    assert captured == {"n": 3, "enhance": True, "cb": "https://example.com/cb", "ak": "ak_owner_1"}
    assert app.store.get_task(res["new_task_id"])["api_key_id"] == "ak_owner_1"
    print("PASS: Bug 6 - retry preserves n, enhance_prompt, callback_url & api_key_id")


def test_feature1_and_2_frame_api_and_mcp_v21():
    _reset()
    clip = Path(app.CFG.media_dir) / "vid_ok.mp4"
    clip.write_bytes(b"fake-mp4")
    frame = Path(app.CFG.media_dir) / "vid_ok_last.jpg"
    app.store.tasks["tv_frame"] = {
        "id": "tv_frame",
        "kind": "video",
        "status": "completed",
        "api_key_id": "ak_owner",
        "result": {"filename": "vid_ok.mp4", "url": "/v1/media/vid_ok.mp4"},
    }

    def fake_extract(_media_dir, _fname, mode, _at):
        frame.write_bytes(b"\xff\xd8\xff\xd9")
        return frame

    # Sub-key isolation: other key gets 403
    try:
        asyncio.run(app.extract_video_task_frame(
            "tv_frame", {"mode": "last"}, principal={"is_master": False, "id": "ak_other"}
        ))
        raise AssertionError("Expected 403 for foreign sub-key")
    except HTTPException as exc:
        assert exc.status_code == 403

    with patch.object(app, "extract_video_frame", side_effect=fake_extract):
        r = asyncio.run(app.extract_video_task_frame(
            "tv_frame", {"mode": "last"}, principal={"is_master": False, "id": "ak_owner"}
        ))
    assert r["ok"] is True and r["filename"] == "vid_ok_last.jpg" and r["mode"] == "last"

    # MCP discovery has 9 tools including muse_extract_frame
    disc = app.mcp_discovery()
    assert len(disc["tools"]) >= 9 and "muse_extract_frame" in disc["tools"]
    with patch.object(app, "extract_video_frame", side_effect=fake_extract):
        mr = asyncio.run(app.mcp_endpoint(
            {"jsonrpc": "2.0", "id": 11, "method": "tools/call",
             "params": {"name": "muse_extract_frame", "arguments": {"task_id": "tv_frame", "mode": "last"}}},
            principal=app._master_principal(),
        ))
    assert not mr["result"].get("isError")
    assert "vid_ok_last.jpg" in mr["result"]["content"][0]["text"]
    print("PASS: Feature 1/2 - POST /v1/videos/{task_id}/frame & MCP v2.1 (9 tools)")


def test_feature3_batch_retry_failed():
    _reset()
    app.store.tasks["f1"] = {"id": "f1", "kind": "image", "status": "failed", "prompt": "p1"}
    app.store.tasks["f2"] = {"id": "f2", "kind": "image", "status": "cancelled", "prompt": "p2"}
    app.store.tasks["f3"] = {"id": "f3", "kind": "video", "status": "failed", "prompt": "p3"}
    app.store.tasks["ok1"] = {"id": "ok1", "kind": "image", "status": "completed", "prompt": "ok"}

    def fake_queue(req, *_a, **_kw):
        t = app.store.create_task("image", req.prompt)
        return app.JSONResponse(status_code=202, content={"id": t["id"], "status": "queued"})

    with patch.object(app, "_queue_image", side_effect=fake_queue):
        res = asyncio.run(app.retry_failed_tasks_batch({"limit": 10, "kind": "image"}, _=True))
    assert res["ok"] is True and res["retried"] == 2 and res["skipped"] == 0
    assert any(e["event"] == "tasks_batch_retried" for e in app._AUDIT_LOG)
    print("PASS: Feature 3 - POST /admin/tasks/retry-failed")


def test_feature4_topup_and_batch_action():
    _reset()
    k1 = app.store.add_api_key("k1", "m2a_topup_001", credit_limit=20)
    k2 = app.store.add_api_key("k2", "m2a_topup_002")
    r_top = app.topup_apikey(k1["id"], {"add_credits": 80, "extend_days": 7}, _=True)
    assert r_top["ok"] is True and r_top["api_key"]["credit_limit"] == 100
    assert r_top["api_key"]["expires_at"] > int(time.time()) + 6 * 86400

    # Validation rejects 0/0 and bool
    for bad in ({"add_credits": 0, "extend_days": 0}, {"add_credits": True}):
        try:
            app.topup_apikey(k1["id"], bad, _=True)
            raise AssertionError(f"Expected 400 for {bad}")
        except HTTPException as exc:
            assert exc.status_code == 400

    # Batch disable, enable, reset_daily, delete
    rb1 = app.batch_action_apikeys({"ids": [k1["id"], k2["id"], "missing"], "action": "disable"}, _=True)
    assert rb1["affected"] == 2 and rb1["not_found"] == ["missing"]
    assert app.store.get_api_key(k1["id"])["enabled"] is False
    rb2 = app.batch_action_apikeys({"ids": [k1["id"]], "action": "enable"}, _=True)
    assert rb2["affected"] == 1 and app.store.get_api_key(k1["id"])["enabled"] is True
    rb3 = app.batch_action_apikeys({"ids": [k1["id"]], "action": "reset_daily"}, _=True)
    assert rb3["affected"] == 1
    rb4 = app.batch_action_apikeys({"ids": [k2["id"]], "action": "delete"}, _=True)
    assert rb4["affected"] == 1 and app.store.get_api_key(k2["id"]) is None
    print("PASS: Feature 4 - topup & batch-action for sub-keys")


def test_feature5_nodes_test_all():
    _reset()
    n1 = app.store.add_node("n1", "https://n1.example.com/v1", "m2a_n1")
    n2 = app.store.add_node("n2", "https://n2.example.com/v1", "m2a_n2")

    def fake_test(nid: str):
        ok = nid == n1["id"]
        return {"ok": ok, "status": {"ok": ok, "latency_ms": 25, "message": "在线" if ok else "HTTP 502"}}

    with patch.object(app, "_test_node_sync", side_effect=fake_test):
        res = asyncio.run(app.test_all_federation_nodes(_=True))
    assert res["ok"] is True and res["total"] == 2 and res["online"] == 1 and res["offline"] == 1
    print("PASS: Feature 5 - POST /admin/nodes/test-all")


def test_feature6_self_check_hygiene():
    _reset()
    app.store.add_api_key("expired-k", "m2a_exp_001", expires_at=int(time.time()) - 3600)
    thumb_dir = Path(app.CFG.data_dir) / "thumbnails"
    thumb_dir.mkdir(parents=True, exist_ok=True)
    (thumb_dir / "ghost_thumb.jpg").write_bytes(b"\xff\xd8")
    sc = app.admin_self_check(_="viewer")
    assert len(sc["checks"]) == 9
    hyg = next(c for c in sc["checks"] if c["id"] == "hygiene")
    assert hyg["status"] == "warn" and "1 个" in hyg["detail"] and "1 张" in hyg["detail"]
    print("PASS: Feature 6 - self-check 9th hygiene check")


def test_ui_markers():
    html = (ROOT / "admin.html").read_text(encoding="utf-8")
    for marker in ("retryFailedTasks", "estimatePlay", "imgEstimateInfo", "vidEstimateInfo", "topupApiKey", "testAllNodes"):
        assert marker in html, f"Missing UI marker: {marker}"
    print("PASS: v1.13.0 admin.html UI markers")


if __name__ == "__main__":
    try:
        test_bug1_s3_redirect_and_anti_loop()
        test_bug2_head_media_and_thumbnail()
        test_bug3_viewer_can_check_updates()
        test_bug4_and_5_estimate_full_preflight()
        test_bug6_retry_preserves_n_enhance_and_apikey()
        test_feature1_and_2_frame_api_and_mcp_v21()
        test_feature3_batch_retry_failed()
        test_feature4_topup_and_batch_action()
        test_feature5_nodes_test_all()
        test_feature6_self_check_hygiene()
        test_ui_markers()
        print("ALL v1.13.0 TESTS PASSED")
    finally:
        shutil.rmtree(_tmp, ignore_errors=True)
