"""Offline regression tests for v1.12.0 (6 audit fixes, MCP v2, self-check, S3 backfill, batch grouping & analytics export)."""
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

_tmp = tempfile.mkdtemp(prefix="muse2api-v1120-")
os.environ["MUSE2API_HOME"] = _tmp
os.environ["MUSE2API_PROFILE_ROOT"] = _tmp
os.environ["MUSE2API_KEY"] = "master-secret-v1120"
os.environ["MUSE2API_VIEWER_KEY"] = "viewer-secret-v1120"

import app  # noqa: E402
from fastapi import HTTPException  # noqa: E402


def _reset():
    app.CFG.api_key = "master-secret-v1120"
    app.CFG.viewer_key = "viewer-secret-v1120"
    app.CFG.media_retention_days = 0
    app.store.accounts = []
    app.store.tasks = {}
    app.store.api_keys = []
    app.store.media_meta = {}
    app.store.maintenance = {}
    app.store.s3 = {}
    app.store.nodes = []
    app.store.templates = []
    app.store.analytics = {"daily": {}, "hourly": {}}
    app._AUDIT_LOG.clear()


def test_bug1_backup_merge_preserves_routing_and_credits():
    _reset()
    acc = app.store.add_account({"hatch_sess": "s1"}, label="a1")
    sub = app.store.add_api_key("k1", "m2a_key_merge_001", credit_limit=50)
    bundle = {
        "format": "muse2api-backup-v1",
        "accounts": [{"id": acc["id"], "priority": 42, "preferred_kinds": ["video", "bogus"]}],
        "api_keys": [{"id": sub["id"], "credit_limit": 999}],
    }
    app.store.import_backup(bundle, mode="merge")
    a_after = app.store.get_account(acc["id"])
    assert a_after["priority"] == 42 and a_after["preferred_kinds"] == ["video"]
    assert app.store.get_api_key(sub["id"])["credit_limit"] == 999
    print("PASS: Bug 1 - backup merge updates priority, preferred_kinds & credit_limit")


def test_bug2_images_edits_enhance_callback_and_overflow():
    _reset()
    app.store.add_node("p1", "https://peer.example.com/v1", "m2a_peer")
    expected = {"created": 1, "data": [{"url": "https://peer.example.com/out.png"}]}

    class FakeJsonReq:
        headers = {"content-type": "application/json"}

        async def json(self):
            return {
                "prompt": "sun",
                "enhance_prompt": True,
                "callback_url": "https://example.com/cb",
                "images": ["data:image/png;base64,iVBORw0KGgo="],
            }

    captured = {}

    def fake_fwd(ep, body, _timeout):
        captured["ep"] = ep
        captured["body"] = body
        return expected

    with patch.object(app, "_enhance_prompt_sync", return_value="enhanced sun"), \
         patch.object(app, "_forward_to_peer_sync", side_effect=fake_fwd):
        res = asyncio.run(app.images_edits(FakeJsonReq(), principal=app._master_principal()))
    assert res == expected
    assert captured["ep"] == "/images/edits"
    assert captured["body"]["prompt"] == "enhanced sun"
    assert captured["body"]["callback_url"] == "https://example.com/cb"
    print("PASS: Bug 2 - images_edits enhance_prompt, callback_url & peer overflow")


def test_bug3_retry_preserves_callback_url():
    _reset()
    app.store.tasks["t_fail_img"] = {
        "id": "t_fail_img", "kind": "image", "status": "failed",
        "prompt": "retry me", "model": "muse-image-2.0", "callback_url": "https://example.com/hook",
    }
    captured = {}

    def fake_queue(req, *_a, **_kw):
        captured["cb"] = req.callback_url
        return app.JSONResponse(status_code=202, content={"id": "t_new", "status": "queued"})

    with patch.object(app, "_queue_image", side_effect=fake_queue):
        res = asyncio.run(app.retry_admin_task("t_fail_img", _=True))
    assert res["ok"] is True and captured["cb"] == "https://example.com/hook"
    print("PASS: Bug 3 - retry_admin_task preserves callback_url")


def test_bug4_cleanup_removes_stale_media_meta():
    _reset()
    os.makedirs(app.CFG.media_dir, exist_ok=True)
    old_file = Path(app.CFG.media_dir) / "old_gen.png"
    old_file.write_bytes(b"old")
    old_ts = time.time() - 10 * 86400
    os.utime(old_file, (old_ts, old_ts))
    app.store.set_media_info("old_gen.png", prompt="old prompt", model="muse-image-2.0")
    app.CFG.media_retention_days = 1
    res = app._cleanup_storage_sync(include_media=True)
    assert res["removed_media"] == 1
    assert app.store.get_media_meta("old_gen.png") == {}
    print("PASS: Bug 4 - cleanup removes stale media_meta")


def test_bug5_portal_waits_for_idb():
    _reset()
    html = app._portal_html()
    assert "infinite-canvas-v1" in html and "tx.oncomplete" in html
    assert "channels" in html and "openCanvasWithKey" in html
    print("PASS: Bug 5 - Portal commits IndexedDB before redirecting to /canvas")


def test_feature1_mcp_v2_eight_tools():
    _reset()
    disc = app.mcp_discovery()
    assert len(disc["tools"]) >= 8
    for name in ("muse_enhance_prompt", "muse_list_templates", "muse_estimate", "muse_list_tasks"):
        assert name in disc["tools"]

    sub = app.store.add_api_key("mcp-v2", "m2a_mcp_v2_key_001", daily_limit=1)
    p = {"is_master": False, "id": sub["id"], "rpm_limit": 0, "allowed_accounts": [], "allowed_groups": []}

    # Read-only tools do NOT consume quota
    for tool_name, args in (
        ("muse_list_templates", {"kind": "video"}),
        ("muse_estimate", {"model": "muse-image-2.0", "n": 2}),
        ("muse_list_tasks", {"kind": "video", "limit": 5}),
    ):
        r = asyncio.run(app.mcp_endpoint(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool_name, "arguments": args}},
            principal=p,
        ))
        assert not r["result"].get("isError"), f"{tool_name} failed: {r}"
    assert app.store.get_api_key(sub["id"]).get("daily_count", 0) == 0

    # Enhance consumes quota (1/1), second fails with isError=True
    with patch.object(app, "_enhance_prompt_sync_ex", return_value=("shiny prompt", True)):
        r1 = asyncio.run(app.mcp_endpoint(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "muse_enhance_prompt", "arguments": {"prompt": "cat", "kind": "image"}}},
            principal=p,
        ))
    assert not r1["result"].get("isError") and "shiny prompt" in r1["result"]["content"][0]["text"]
    r2 = asyncio.run(app.mcp_endpoint(
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "muse_enhance_prompt", "arguments": {"prompt": "dog"}}},
        principal=p,
    ))
    assert r2["result"].get("isError") is True
    print("PASS: Feature 1 - GET /mcp discovery & 8-tool MCP v2 with quota enforcement")


def test_feature2_batch_group_accounts():
    _reset()
    a1 = app.store.add_account({"hatch_sess": "s1"}, label="a1", groups=["g1"])
    a2 = app.store.add_account({"hatch_sess": "s2"}, label="a2")
    r = app.batch_group_accounts({"account_ids": [a1["id"], a2["id"]], "groups": "vip, video", "mode": "add"}, _=True)
    assert r["updated"] == 2
    assert set(app.store.get_account(a1["id"])["groups"]) == {"g1", "vip", "video"}
    app.batch_group_accounts({"account_ids": [a1["id"]], "groups": ["vip"], "mode": "remove"}, _=True)
    assert "vip" not in app.store.get_account(a1["id"])["groups"]
    print("PASS: Feature 2 - POST /admin/accounts/groups-batch")


def test_feature3_s3_backfill():
    _reset()
    os.makedirs(app.CFG.media_dir, exist_ok=True)
    (Path(app.CFG.media_dir) / "already.png").write_bytes(b"1")
    (Path(app.CFG.media_dir) / "need_up.png").write_bytes(b"2")
    app.store.set_media_info("already.png", external_url="https://cdn.example.com/already.png")
    app.store.save_s3({"enabled": True, "bucket": "bkt", "access_key": "ak", "secret_key": "sk"})

    with patch.object(app, "_maybe_sync_media_to_s3", return_value="https://cdn.example.com/need_up.png") as mock_up:
        r = asyncio.run(app.sync_all_media_to_s3({"limit": 10, "force": False}, _=True))
    assert r["synced"] == 1 and r["skipped"] == 1 and r["failed"] == 0
    assert mock_up.call_count == 1
    print("PASS: Feature 3 - POST /admin/storage/s3/sync-all")


def test_feature4_self_check_and_analytics_export():
    _reset()
    a1 = app.store.add_account({"hatch_sess": "s1"}, label="ok1")
    app.store.update_account(a1["id"], ok=True)
    sc = app.admin_self_check(_="viewer")
    assert len(sc["checks"]) >= 8 and 0 <= sc["score"] <= 100

    app.store.record_usage_event("image", "muse-image-2.0", None, a1["id"], True, latency_ms=1200)
    csv_r = app.export_analytics(days=7, format="csv", _="viewer")
    assert "date,calls,ok,fail,avg_latency_ms" in csv_r.body.decode("utf-8")
    j_r = app.export_analytics(days=7, format="json", _="viewer")
    assert j_r["totals"]["calls"] == 1
    print("PASS: Feature 4 - GET /admin/self-check & GET /admin/analytics/export")


def test_ui_markers():
    html = (ROOT / "admin.html").read_text(encoding="utf-8")
    for marker in (
        "stopAdminEventStream",
        "runSelfCheck",
        "selfCheckBox",
        "syncAllMediaToS3",
        "exportAnalyticsCsv",
        "batchGroupFilteredAccounts",
        "saveMediaAsTemplate",
    ):
        assert marker in html, f"Missing UI marker: {marker}"
    print("PASS: v1.12.0 admin.html UI markers")


if __name__ == "__main__":
    try:
        test_bug1_backup_merge_preserves_routing_and_credits()
        test_bug2_images_edits_enhance_callback_and_overflow()
        test_bug3_retry_preserves_callback_url()
        test_bug4_cleanup_removes_stale_media_meta()
        test_bug5_portal_waits_for_idb()
        test_feature1_mcp_v2_eight_tools()
        test_feature2_batch_group_accounts()
        test_feature3_s3_backfill()
        test_feature4_self_check_and_analytics_export()
        test_ui_markers()
        print("ALL v1.12.0 TESTS PASSED")
    finally:
        shutil.rmtree(_tmp, ignore_errors=True)
