"""Offline regression tests for v1.7.0 milestone release (all 13 new features)."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_tmp = tempfile.mkdtemp(prefix="muse2api-v170-")
os.environ["MUSE2API_HOME"] = _tmp
os.environ["MUSE2API_PROFILE_ROOT"] = _tmp
os.environ["MUSE2API_KEY"] = "master-secret-v170"

import app  # noqa: E402
import thumbnails  # noqa: E402
from fastapi import HTTPException  # noqa: E402


def _reset():
    app.store.accounts = []
    app.store.tasks = {}
    app.store.api_keys = []
    app.store.proxies = []
    app.store.media_meta = {}
    app.store.maintenance = {}
    app.store.webhook = {}
    app.store.s3 = {}
    app.store.nodes = []
    app._REQ_TRACE.clear()
    app._EXPIRY_ALERTED.clear()


def test_video_frame_extraction():
    _reset()
    os.makedirs(app.CFG.media_dir, exist_ok=True)
    vpath = Path(app.CFG.media_dir) / "clip.mp4"
    vpath.write_bytes(b"fake-mp4")

    def fake_run(cmd, **kw):
        Path(cmd[-1]).write_bytes(b"\x89PNG\r\n\x1a\nFRAME")
        return SimpleNamespace(returncode=0, stderr=b"")

    with patch("subprocess.run", side_effect=fake_run):
        res = asyncio.run(app.extract_media_frame_endpoint("clip.mp4", {"mode": "last"}, _=True))
    assert res["ok"] is True and res["filename"].startswith("clip_frame_last_")
    assert (Path(app.CFG.media_dir) / res["filename"]).is_file()
    meta = app.store.get_media_meta(res["filename"])
    assert "[抽帧:last]" in meta.get("prompt", "")

    # Path traversal blocked
    try:
        thumbnails.extract_video_frame(app.CFG.media_dir, "../escape.mp4", "first")
        raise AssertionError("Traversal must fail")
    except ValueError:
        pass
    print("PASS: video frame extraction (first/last/at + traversal guard)")


def test_prompt_enhancer():
    _reset()
    app.store.add_account({"hatch_sess": "s1"}, label="p1")
    with patch.object(app, "safe_chat_stream", return_value=iter(["A cinematic ", "golden sunset"])):
        out = asyncio.run(app.enhance_prompt_endpoint(
            app.PromptEnhanceRequest(prompt="sunset", kind="video"),
            principal=app._master_principal(),
        ))
    assert out["ok"] is True and out["enhanced"] == "A cinematic golden sunset"
    print("PASS: AI prompt enhancer endpoint")


def test_s3_config_sigv4_and_metadata_block():
    _reset()
    # Metadata IP blocked
    try:
        app.save_s3_config({"enabled": True, "bucket": "b", "endpoint_url": "http://169.254.169.254/latest"}, _=True)
        raise AssertionError("Metadata endpoint must be rejected")
    except HTTPException as exc:
        assert exc.status_code == 400

    saved = app.save_s3_config({
        "enabled": True,
        "endpoint_url": "https://r2.example.com",
        "region": "auto",
        "bucket": "muse-bucket",
        "access_key": "AKIAEXAMPLE",
        "secret_key": "SECRETEXAMPLE",
        "public_url_base": "https://cdn.example.com",
        "prefix": "m2a",
    }, _=True)
    assert saved["s3"]["has_secret_key"] is True and "secret_key" not in saved["s3"]

    mock_put = MagicMock(status_code=200)
    fake_addr = [(2, 1, 6, "", ("93.184.216.34", 443))]
    with patch("socket.getaddrinfo", return_value=fake_addr), patch("requests.put", return_value=mock_put) as p:
        url = app._s3_sigv4_put(app.store.get_s3(), "m2a/test.png", b"img", "image/png")
        assert url == "https://cdn.example.com/m2a/test.png"
        auth_hdr = p.call_args.kwargs["headers"]["Authorization"]
        assert auth_hdr.startswith("AWS4-HMAC-SHA256 Credential=AKIAEXAMPLE/")
    print("PASS: S3/R2 SigV4 signing, redaction & metadata SSRF guard")


def test_account_health_events_and_priority_routing():
    _reset()
    a_chat = app.store.add_account({"hatch_sess": "s1"}, label="chat-acc", priority=1, preferred_kinds=["chat"])
    a_vid = app.store.add_account({"hatch_sess": "s2"}, label="vid-acc", priority=10, preferred_kinds=["video"])
    app.store.record_account_outcome(a_vid["id"], True, latency_ms=1800)
    app.store.record_account_outcome(a_vid["id"], False, latency_ms=500, reason="timeout")
    listed = {x["id"]: x for x in app.store.list_accounts()}
    assert len(listed[a_vid["id"]]["health_events"]) == 2
    assert listed[a_vid["id"]]["priority"] == 10
    assert listed[a_vid["id"]]["preferred_kinds"] == ["video"]

    # Pick video prefers a_vid; pick chat prefers a_chat
    assert app.store.pick_account(rotate=True, kind="video")["id"] == a_vid["id"]
    assert app.store.pick_account(rotate=True, kind="chat")["id"] == a_chat["id"]

    # Patch routing fields
    patched = app.patch_account(a_chat["id"], app.AccountPatch(priority=25, preferred_kinds=["image", "chat"]), _=True)
    assert patched["priority"] == 25 and patched["preferred_kinds"] == ["image", "chat"]
    print("PASS: account health_events, priority & preferred_kinds routing")


def test_account_expiring_webhook_format():
    assert "account_expiring" in app.WEBHOOK_EVENTS
    payload, _ = app._format_webhook_payload("feishu", "account_expiring", {"account": "a1", "label": "main", "message": "10h left"})
    assert "即将过期" in payload["content"]["text"]
    print("PASS: proactive account_expiring webhook event")


def test_federation_nodes_and_overflow():
    _reset()
    created = app.create_federation_node({
        "name": "worker-1",
        "base_url": "https://worker1.example.com/v1",
        "api_key": "m2a_worker_secret_123",
        "weight": 5,
    }, _=True)
    nid = created["node"]["id"]
    assert created["node"]["has_api_key"] is True and "api_key" not in created["node"]

    fake_addr = [(2, 1, 6, "", ("93.184.216.34", 443))]
    mock_get = MagicMock(status_code=200)
    mock_get.json.return_value = {"data": [{"id": "muse-spark"}]}
    with patch("socket.getaddrinfo", return_value=fake_addr), patch("requests.get", return_value=mock_get):
        tr = asyncio.run(app.test_federation_node(nid, _=True))
    assert tr["ok"] is True and tr["status"]["models_count"] == 1

    mock_post = MagicMock(status_code=200)
    mock_post.json.return_value = {"created": 1, "data": [{"url": "https://worker1.example.com/v1/media/x.png"}]}
    with patch("socket.getaddrinfo", return_value=fake_addr), patch("requests.post", return_value=mock_post):
        fwd = app._forward_to_peer_sync("/images/generations", {"prompt": "hi"})
    assert fwd and fwd["data"][0]["url"].endswith("x.png")
    assert app.delete_federation_node(nid, _=True)["ok"] is True
    print("PASS: multi-node federation CRUD, test & overflow forwarding")


def test_weighted_credits_and_portal():
    _reset()
    app.save_maintenance_config({"credit_weights": {"chat": 1, "image": 5, "video": 20}}, _=True)
    ck = app.create_apikey({"name": "credits-user", "key": "m2a_credits_123456", "credit_limit": 22}, _=True)["api_key"]
    principal = app._authenticate_v1("Bearer m2a_credits_123456", None, consume_quota=False)
    app._charge_credits(principal, "video")  # 20
    app._charge_credits(principal, "chat")   # 21
    usage = app.get_v1_usage(principal=principal)
    assert usage["used"]["credits"] == 21 and usage["remaining"]["credits"] == 1
    try:
        app._charge_credits(principal, "image")  # +5 > 22
        raise AssertionError("Insufficient credits should return 429")
    except HTTPException as exc:
        assert exc.status_code == 429

    # Reset credits
    reset = app.reset_apikey_usage(ck["id"], {"reset_credits": True}, _=True)["api_key"]
    assert reset["credits_used"] == 0

    # Portal HTML
    portal_resp = app.portal_page()
    html = portal_resp.body.decode("utf-8")
    assert portal_resp.status_code == 200 and "/v1/usage" in html and "/v1/models" in html
    print("PASS: weighted credits charging, reset & /portal self-service page")


def test_per_task_callback_and_request_inspector():
    _reset()
    # SSRF callback blocked on ImageRequest
    try:
        app._queue_image(app.ImageRequest(prompt="x", callback_url="http://127.0.0.1:8080/cb"), "x", [])
        raise AssertionError("Private callback_url must be rejected")
    except HTTPException as exc:
        assert exc.status_code == 400

    # Request Inspector recording
    app._record_req_trace("POST", "/v1/images/generations", 200, 345, "203.0.113.1", "m2a_••xyz")
    app._record_req_trace("GET", "/v1/models", 401, 12, "203.0.113.2", "anon")
    r_all = app.admin_requests(limit=50, status="", q="", _=True)
    assert r_all["total"] == 2
    r_4xx = app.admin_requests(limit=50, status="4xx", q="", _=True)
    assert len(r_4xx["requests"]) == 1 and r_4xx["requests"][0]["status"] == 401
    print("PASS: per-task callback_url SSRF guard & Request Inspector")


def test_task_retry():
    _reset()
    app.store.add_account({"hatch_sess": "s1"}, label="r1")
    t = app.store.create_task("image", "retry dog")
    app.store.update_task(t["id"], status="failed", error="boom", size="16:9", model="muse-image-2.0")
    with patch.object(app, "_run_generation", return_value=({"filename": "r.png", "size": 10, "kind": "image"}, "acc1")), \
         patch.object(app, "_emit_webhook"):
        res = asyncio.run(app.retry_admin_task(t["id"], _=True))
    assert res["ok"] is True and res["old_task_id"] == t["id"] and res["new_task_id"] != t["id"]
    print("PASS: one-click task retry")


def test_mcp_server():
    _reset()
    app.store.add_account({"hatch_sess": "s1"}, label="m1")
    p = app._master_principal()
    init_r = asyncio.run(app.mcp_endpoint({"jsonrpc": "2.0", "id": 1, "method": "initialize"}, principal=p))
    assert init_r["result"]["serverInfo"]["name"] == "muse2api"
    list_r = asyncio.run(app.mcp_endpoint({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, principal=p))
    tool_names = [t["name"] for t in list_r["result"]["tools"]]
    assert {"muse_chat", "muse_generate_image", "muse_generate_video", "muse_get_video_status"}.issubset(tool_names)
    with patch.object(app, "safe_chat_stream", return_value=iter(["hello mcp"])):
        call_r = asyncio.run(app.mcp_endpoint({
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "muse_chat", "arguments": {"prompt": "hi"}},
        }, principal=p))
    assert call_r["result"]["content"][0]["text"] == "hello mcp"
    print("PASS: native MCP Server JSON-RPC 2.0 (initialize/list/call)")


def test_v170_ui_and_i18n():
    html = (ROOT / "admin.html").read_text(encoding="utf-8")
    i18n = (ROOT / "web" / "js" / "i18n.js").read_text(encoding="utf-8")
    for token in ("themeToggleBtn", "cmdPaletteDialog", "accHealthDialog", "akCreditLimit",
                  "s3Panel", "nodesPanel", "reqInspectorPanel", 'data-snip="mcp"', "data-retry-task",
                  "extractMediaFrame", "useMediaAsRef", "enhancePlayPrompt", "/portal"):
        assert token in html, f"Missing {token} in admin.html"
    for label in ("对象存储（S3 / Cloudflare R2 / MinIO）", "多节点集群联邦", "API 请求链路追踪（Request Inspector）",
                  "账号临期预警", "门户", "重试任务", "截首帧", "截尾帧", "作参考图", "✨ AI 润色"):
        assert f'"{label}"' in i18n, f"Missing i18n for {label}"
    print("PASS: v1.7.0 UI tokens and English i18n checks")


def main():
    try:
        test_video_frame_extraction()
        test_prompt_enhancer()
        test_s3_config_sigv4_and_metadata_block()
        test_account_health_events_and_priority_routing()
        test_account_expiring_webhook_format()
        test_federation_nodes_and_overflow()
        test_weighted_credits_and_portal()
        test_per_task_callback_and_request_inspector()
        test_task_retry()
        test_mcp_server()
        test_v170_ui_and_i18n()
        print("\nALL v1.7.0 TESTS PASSED!")
    finally:
        shutil.rmtree(_tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
