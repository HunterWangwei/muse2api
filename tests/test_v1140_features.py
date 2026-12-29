"""Offline regression tests for v1.14.0 (backup merge crash fix, multi-image billing, S3 media catalog, orphan meta pruning, task cancel/delete, account bulk cleanup, ops summary & MCP v2.2)."""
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

_tmp = tempfile.mkdtemp(prefix="muse2api-v1140-")
os.environ["MUSE2API_HOME"] = _tmp
os.environ["MUSE2API_PROFILE_ROOT"] = _tmp
os.environ["MUSE2API_KEY"] = "master-secret-v1140"
os.environ["MUSE2API_VIEWER_KEY"] = "viewer-secret-v1140"

import app  # noqa: E402
from fastapi import HTTPException  # noqa: E402


async def _asgi_req(method: str, path: str, headers: dict | None = None, body: bytes = b""):
    hdrs = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in (headers or {}).items()]
    path_only, _, qs = path.partition("?")
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method.upper(),
        "scheme": "http",
        "path": path_only,
        "raw_path": path.encode("latin-1"),
        "query_string": qs.encode("latin-1"),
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
    chunks = []

    async def send(msg):
        nonlocal status
        if msg["type"] == "http.response.start":
            status = msg["status"]
        elif msg["type"] == "http.response.body":
            chunks.append(msg.get("body") or b"")

    await app.app(scope, receive, send)
    return status, b"".join(chunks)


def _reset():
    app.CFG.api_key = "master-secret-v1140"
    app.CFG.viewer_key = "viewer-secret-v1140"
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
    os.makedirs(app.CFG.media_dir, exist_ok=True)
    for f in Path(app.CFG.media_dir).glob("*"):
        if f.is_file():
            f.unlink()


def test_bug1_backup_merge_nodes_no_keyerror():
    _reset()
    bundle = {
        "format": "muse2api-backup-v1",
        "include_secrets": True,
        "nodes": [{"id": "n1", "name": "worker", "base_url": "https://peer.example.com/v1", "api_key": "m2a_peer_1"}],
        "s3": {"enabled": False, "bucket": "test-bkt"},
        "templates": [{"id": "tpl1", "kind": "image", "name": "t", "prompt": "cat"}],
    }
    counts = app.store.import_backup(bundle, mode="merge")
    assert counts["nodes"] == 1
    assert counts["s3"] == 1
    assert counts["templates"] == 1
    print("PASS: Bug 1 - import_backup(merge) handles nodes/s3/templates without KeyError")


def test_bug2_multi_image_credit_billing():
    _reset()
    # default image credit weight is 5; n=3 should require 15 credits
    sub = app.store.add_api_key("img-sub", "m2a_img_bill_001", credit_limit=10)
    p = {"is_master": False, "id": sub["id"], "allowed_accounts": [], "allowed_groups": [], "allowed_models": [], "allowed_endpoints": []}
    app.store.add_account({"hatch_sess": "s1"}, label="a1")

    # Sync n=3 needs 15 > 10 -> 429
    try:
        asyncio.run(app.images_generations(app.ImageRequest(prompt="cats", n=3), principal=p))
        raise AssertionError("Expected 429 when credits < unit_cost * n")
    except HTTPException as exc:
        assert exc.status_code == 429

    # Async task charges 1x (5 <= 10) inside _queue_image admission
    with patch.object(app, "_run_generation", return_value=({"filename": "a.png", "path": str(Path(app.CFG.media_dir) / "a.png"), "size": 1, "kind": "image"}, "a1")), \
         patch.object(app, "_maybe_sync_media_to_s3", return_value=""):
        r = asyncio.run(app.images_generations(app.ImageRequest(prompt="cat", n=3, **{"async": True}), principal=p))
    assert r.status_code == 202
    assert app.store.get_api_key(sub["id"])["credits_used"] == 5
    print("PASS: Bug 2 - multi-image sync credit billing vs async 1x")


def test_bug3_s3_media_catalog_and_delete():
    _reset()
    local_img = Path(app.CFG.media_dir) / "local_pic.png"
    local_img.write_bytes(b"png")
    app.store.set_media_info("cloud_only.mp4", external_url="https://cdn.example.com/muse2api/cloud_only.mp4",
                             prompt="sunset", model="muse-video-2.0")

    res = app.admin_media(_="viewer")
    by_name = {m["name"]: m for m in res["media"]}
    assert by_name["local_pic.png"]["storage"] == "local"
    assert by_name["cloud_only.mp4"]["storage"] == "s3"
    assert by_name["cloud_only.mp4"]["kind"] == "video"
    assert by_name["cloud_only.mp4"]["url"] == "https://cdn.example.com/muse2api/cloud_only.mp4"

    d_res = app.delete_single_media("cloud_only.mp4", _=True)
    assert d_res["deleted"] == "cloud_only.mp4" and d_res["storage"] == "s3"
    assert app.store.get_media_meta("cloud_only.mp4") == {}
    print("PASS: Bug 3 - S3-offloaded media visible in admin_media & cleanly deletable")


def test_bug4_cleanup_prunes_orphan_meta_preserves_s3():
    _reset()
    (Path(app.CFG.media_dir) / "alive.png").write_bytes(b"ok")
    app.store.set_media_info("alive.png", prompt="keep")
    app.store.set_media_info("orphan_no_s3.png", prompt="stale")
    app.store.set_media_info("s3_only.png", external_url="https://cdn.example.com/s3_only.png", prompt="cloud")

    dry = app._cleanup_storage_sync(preview=True, include_media=False)
    assert dry["orphan_meta"] == 1
    assert app.store.get_media_meta("orphan_no_s3.png") != {}

    real = app._cleanup_storage_sync(preview=False, include_media=False)
    assert real["orphan_meta"] == 1
    assert app.store.get_media_meta("orphan_no_s3.png") == {}
    assert app.store.get_media_meta("alive.png") != {}
    assert app.store.get_media_meta("s3_only.png") != {}
    print("PASS: Bug 4 - _cleanup_storage_sync prunes orphan media_meta and preserves S3 entries")


def test_feature1_image_cancel_and_task_delete():
    _reset()
    app.store.tasks["ti_act"] = {"id": "ti_act", "kind": "image", "status": "processing", "prompt": "p", "api_key_id": "ak1"}
    app.store.tasks["tv_done"] = {"id": "tv_done", "kind": "video", "status": "completed", "prompt": "p", "api_key_id": "ak1"}

    # Foreign sub-key blocked
    for fn in (app.cancel_image_task, app.delete_image_task):
        try:
            fn("ti_act", principal={"is_master": False, "id": "ak_other"})
            raise AssertionError("Expected 403")
        except HTTPException as exc:
            assert exc.status_code == 403

    # Active image cannot be deleted before cancel
    try:
        app.delete_image_task("ti_act", principal={"is_master": False, "id": "ak1"})
        raise AssertionError("Expected 409")
    except HTTPException as exc:
        assert exc.status_code == 409

    # Cancel then delete succeeds
    rc = app.cancel_image_task("ti_act", principal={"is_master": False, "id": "ak1"})
    assert rc["ok"] is True and rc["status"] == "cancelled"
    rd_i = app.delete_image_task("ti_act", principal={"is_master": False, "id": "ak1"})
    assert rd_i["deleted"] is True and rd_i["object"] == "image.task.deleted"
    rd_v = app.delete_video_task("tv_done", principal={"is_master": False, "id": "ak1"})
    assert rd_v["deleted"] is True and rd_v["object"] == "video.deleted"
    print("PASS: Feature 1 - image task cancel & video/image task DELETE with isolation")


def test_feature2_delete_disabled_accounts():
    _reset()
    a_en = app.store.add_account({"hatch_sess": "s1"}, label="enabled")
    a_dis_ok = app.store.add_account({"hatch_sess": "s2"}, label="dis-ok")
    a_dis_exp = app.store.add_account({"hatch_sess": "s3"}, label="dis-exp")
    app.store.update_account(a_dis_ok["id"], enabled=False)
    app.store.update_account(a_dis_exp["id"], enabled=False, expires_at=int(time.time()) - 100)

    r1 = app.delete_disabled_accounts({"only_expired": True}, _=True)
    assert r1["deleted"] == 1 and r1["ids"] == [a_dis_exp["id"]]
    assert app.store.get_account(a_dis_ok["id"]) is not None
    assert app.store.get_account(a_en["id"]) is not None

    r2 = app.delete_disabled_accounts({}, _=True)
    assert r2["deleted"] == 1 and r2["ids"] == [a_dis_ok["id"]]
    assert app.store.get_account(a_en["id"]) is not None
    print("PASS: Feature 2 - POST /admin/accounts/delete-disabled")


def test_feature3_summary_and_readyz_detail():
    _reset()
    app.store.add_account({"hatch_sess": "s1"}, label="a1")
    st, raw = asyncio.run(_asgi_req("GET", "/admin/summary", headers={"Authorization": "Bearer viewer-secret-v1140"}))
    assert st == 200
    s = json.loads(raw)
    for k in ("version", "uptime_sec", "browser_running", "accounts", "tasks", "api_keys", "federation", "analytics_24h", "cache", "self_check"):
        assert k in s, f"missing summary key: {k}"
    assert s["version"] == app._runtime_app_version()

    r_plain = app.readyz()
    assert set(r_plain.keys()) == {"status", "accounts", "browser_running"}
    r_det = app.readyz(detail=1)
    assert r_det["status"] == "ready" and r_det["version"] == app._runtime_app_version() and "active_tasks" in r_det
    print("PASS: Feature 3 - GET /admin/summary (viewer) & GET /readyz?detail=1")


def test_feature4_mcp_v22_cancel_task():
    _reset()
    app.store.tasks["tv_mcp"] = {"id": "tv_mcp", "kind": "video", "status": "queued", "prompt": "p", "api_key_id": "ak_m"}
    disc = app.mcp_discovery()
    assert len(disc["tools"]) >= 10 and "muse_cancel_task" in disc["tools"]

    # Foreign key gets isError=True
    r_bad = asyncio.run(app.mcp_endpoint(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
         "params": {"name": "muse_cancel_task", "arguments": {"task_id": "tv_mcp"}}},
        principal={"is_master": False, "id": "ak_other"},
    ))
    assert r_bad["result"].get("isError") is True

    # Owner cancels cleanly
    r_ok = asyncio.run(app.mcp_endpoint(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
         "params": {"name": "muse_cancel_task", "arguments": {"task_id": "tv_mcp"}}},
        principal={"is_master": False, "id": "ak_m"},
    ))
    assert not r_ok["result"].get("isError")
    assert app.store.get_task("tv_mcp")["status"] == "cancelled"
    print("PASS: Feature 4 - MCP v2.2 (10 tools) muse_cancel_task")


def test_ui_markers():
    html = (ROOT / "admin.html").read_text(encoding="utf-8")
    for marker in ("deleteDisabledAccounts", "batchApiKeyAction", "akBatchBar", "akSelectAll", "toggleSelectAllApiKeys"):
        assert marker in html, f"Missing UI marker: {marker}"
    print("PASS: v1.14.0 admin.html UI markers")


if __name__ == "__main__":
    try:
        test_bug1_backup_merge_nodes_no_keyerror()
        test_bug2_multi_image_credit_billing()
        test_bug3_s3_media_catalog_and_delete()
        test_bug4_cleanup_prunes_orphan_meta_preserves_s3()
        test_feature1_image_cancel_and_task_delete()
        test_feature2_delete_disabled_accounts()
        test_feature3_summary_and_readyz_detail()
        test_feature4_mcp_v22_cancel_task()
        test_ui_markers()
        print("ALL v1.14.0 TESTS PASSED")
    finally:
        shutil.rmtree(_tmp, ignore_errors=True)
