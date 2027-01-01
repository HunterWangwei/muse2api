"""Offline regression tests for v1.15.0 (S3-safe ZIP download, webhook retry/channels, full task export, session deduplication & docs sync)."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_tmp = tempfile.mkdtemp(prefix="muse2api-v1150-")
os.environ["MUSE2API_HOME"] = _tmp
os.environ["MUSE2API_PROFILE_ROOT"] = _tmp
os.environ["MUSE2API_KEY"] = "master-secret-v1150"
os.environ["MUSE2API_VIEWER_KEY"] = "viewer-secret-v1150"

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
    app.CFG.api_key = "master-secret-v1150"
    app.CFG.viewer_key = "viewer-secret-v1150"
    app.store.accounts = []
    app.store.tasks = {}
    app.store.api_keys = []
    app.store.media_meta = {}
    app.store.webhook = {}
    app._AUDIT_LOG.clear()
    with app._WEBHOOK_DELIVERIES_LOCK:
        app._WEBHOOK_DELIVERIES.clear()
    os.makedirs(app.CFG.media_dir, exist_ok=True)
    for f in Path(app.CFG.media_dir).glob("*"):
        if f.is_file():
            f.unlink()


def test_bug1_s3_safe_zip_download():
    _reset()
    (Path(app.CFG.media_dir) / "local_ok.png").write_bytes(b"png-bytes")
    app.store.set_media_info("cloud_item.mp4", external_url="https://cdn.example.com/cloud_item.mp4")

    # Mixed local + S3 succeeds with s3_links.txt and header
    resp = app.download_media_zip({"names": ["local_ok.png", "cloud_item.mp4"]}, _=True)
    assert resp.headers.get("X-Muse2api-S3-Skipped") == "1"
    with zipfile.ZipFile(resp.path, "r") as zf:
        names = set(zf.namelist())
        assert "local_ok.png" in names and "s3_links.txt" in names
        txt = zf.read("s3_links.txt").decode("utf-8")
        assert "cloud_item.mp4\thttps://cdn.example.com/cloud_item.mp4" in txt
    os.unlink(resp.path)

    # All-S3 returns 400
    try:
        app.download_media_zip({"names": ["cloud_item.mp4"]}, _=True)
        raise AssertionError("Expected 400 for all-S3 selection")
    except HTTPException as exc:
        assert exc.status_code == 400

    # Unknown missing file still returns 404
    try:
        app.download_media_zip({"names": ["nope.png"]}, _=True)
        raise AssertionError("Expected 404 for unknown file")
    except HTTPException as exc:
        assert exc.status_code == 404
    print("PASS: Bug 1 - S3-safe batch ZIP download")


def test_bug2_webhook_retry_on_502():
    _reset()
    app.store.save_webhook({"enabled": True, "url": "https://hooks.example.com/test", "format": "generic", "events": ["task_completed"]})
    calls = []
    done = threading.Event()

    def flaky_send(_cfg, _ev, _data):
        calls.append(time.monotonic())
        if len(calls) == 1:
            raise HTTPException(502, "transient")
        done.set()
        return {"ok": True, "status_code": 200}

    with patch.object(app, "_send_webhook_sync", side_effect=flaky_send), patch.object(time, "sleep", return_value=None):
        app._emit_webhook("task_completed", {"task_id": "t1"})
        assert done.wait(timeout=3.0), "Webhook retry did not succeed"
    assert len(calls) == 2
    print("PASS: Bug 2 - background webhook retries once on transient 502")


def test_feature1_webhook_formats_and_clear():
    _reset()
    for fmt in ("wecom", "dingtalk"):
        pl, _ = app._format_webhook_payload(fmt, "task_completed", {"task_id": "t9"})
        assert pl["msgtype"] == "text" and "t9" in pl["text"]["content"]
    pl_dc, _ = app._format_webhook_payload("discord", "task_failed", {"error": "boom"})
    assert "boom" in pl_dc["content"]

    app._record_webhook_delivery("task_completed", "discord", "discord.com", 204, True, 45)
    assert len(app.list_webhook_deliveries(limit=10, _="viewer")["deliveries"]) == 1
    cr = app.clear_webhook_deliveries(_=True)
    assert cr["ok"] is True and cr["cleared"] == 1
    assert app.list_webhook_deliveries(limit=10, _="viewer")["total"] == 0
    print("PASS: Feature 1 - WeCom/DingTalk/Discord formats & clear deliveries")


def test_feature2_tasks_export():
    _reset()
    app.store.tasks["t_ok"] = {"id": "t_ok", "kind": "image", "status": "succeeded", "prompt": "line1\nline2", "model": "muse-image-2.0"}
    app.store.tasks["t_bad"] = {"id": "t_bad", "kind": "video", "status": "failed", "prompt": "clip", "error": "err1\nerr2"}

    st_j, _, raw_j = asyncio.run(_asgi_req(
        "GET", "/admin/tasks/export?format=json&status=completed&kind=image",
        headers={"Authorization": "Bearer viewer-secret-v1150"},
    ))
    assert st_j == 200
    dj = json.loads(raw_j)
    assert dj["count"] == 1 and dj["tasks"][0]["id"] == "t_ok"

    st_c, hdrs_c, raw_c = asyncio.run(_asgi_req(
        "GET", "/admin/tasks/export?format=csv",
        headers={"Authorization": "Bearer viewer-secret-v1150"},
    ))
    assert st_c == 200 and "text/csv" in hdrs_c.get("content-type", "")
    csv_text = raw_c.decode("utf-8-sig")
    assert "id,kind,status,model,account,api_key_id,elapsed,created_at,url,error,prompt" in csv_text
    assert "line1 line2" in csv_text and "err1 err2" in csv_text
    print("PASS: Feature 2 - GET /admin/tasks/export (csv & json, viewer)")


def test_feature3_deduplicate_and_hygiene():
    _reset()
    a_low = app.store.add_account({"hatch_sess": "dup_val"}, label="low")
    app.store.update_account(a_low["id"], priority=1, ok=False)
    a_high = app.store.add_account({"hatch_sess": "dup_val"}, label="high")
    app.store.update_account(a_high["id"], priority=50, ok=True)
    a_uniq = app.store.add_account({"hatch_sess": "uniq_val"}, label="uniq")

    sc = app.admin_self_check(_="viewer")
    hyg = next(c for c in sc["checks"] if c["id"] == "hygiene")
    assert hyg["status"] == "warn" and "重复会话账号 1 个" in hyg["detail"]

    r = app.deduplicate_accounts({"mode": "disable"}, _=True)
    assert r["duplicate_groups"] == 1 and r["affected"] == 1
    assert r["kept_ids"] == [a_high["id"]] and r["affected_ids"] == [a_low["id"]]
    assert app.store.get_account(a_high["id"])["enabled"] is True
    assert app.store.get_account(a_low["id"])["enabled"] is False
    assert app.store.get_account(a_uniq["id"])["enabled"] is True

    r_del = app.deduplicate_accounts({"mode": "delete"}, _=True)
    assert r_del["affected"] == 1 and app.store.get_account(a_low["id"]) is None
    print("PASS: Feature 3 - POST /admin/accounts/deduplicate & hygiene warning")


def test_ui_markers():
    html = (ROOT / "admin.html").read_text(encoding="utf-8")
    for marker in (
        "/v1/estimate",
        "/v1/templates",
        "/v1/prompts/enhance",
        "/v1/videos/{task_id}/frame",
        "/mcp",
        "/admin/summary",
        'value="wecom"',
        'value="dingtalk"',
        'value="discord"',
        "clearWebhookDeliveries",
        "exportTasksCsv",
        "deduplicateAccounts",
    ):
        assert marker in html, f"Missing UI marker: {marker}"
    print("PASS: v1.15.0 admin.html UI markers")


if __name__ == "__main__":
    try:
        test_bug1_s3_safe_zip_download()
        test_bug2_webhook_retry_on_502()
        test_feature1_webhook_formats_and_clear()
        test_feature2_tasks_export()
        test_feature3_deduplicate_and_hygiene()
        test_ui_markers()
        print("ALL v1.15.0 TESTS PASSED")
    finally:
        shutil.rmtree(_tmp, ignore_errors=True)
