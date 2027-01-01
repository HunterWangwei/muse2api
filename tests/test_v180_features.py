"""Offline regression tests for v1.8.0 (6 audit bug fixes + 8 new feature groups + UI checks)."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_tmp = tempfile.mkdtemp(prefix="muse2api-v180-")
os.environ["MUSE2API_HOME"] = _tmp
os.environ["MUSE2API_PROFILE_ROOT"] = _tmp
os.environ["MUSE2API_KEY"] = "master-secret-v180"
os.environ["MUSE2API_VIEWER_KEY"] = "viewer-secret-v180"

import app  # noqa: E402
from fastapi import HTTPException, Response  # noqa: E402
from starlette.datastructures import FormData  # noqa: E402
from store import Store  # noqa: E402


def _reset():
    app.CFG.api_key = "master-secret-v180"
    app.CFG.viewer_key = "viewer-secret-v180"
    app.CFG.chat_cache_ttl = 0
    app.store.accounts = []
    app.store.tasks = {}
    app.store.api_keys = []
    app.store.proxies = []
    app.store.media_meta = {}
    app.store.maintenance = {}
    app.store.webhook = {}
    app.store.s3 = {}
    app.store.nodes = []
    app.store.templates = []
    app._chat_cache_clear()
    app._CHAT_CACHE_STATS["hits"] = 0
    app._CHAT_CACHE_STATS["misses"] = 0
    app._SUBKEY_QUOTA_ALERT_SENT.clear()
    app._API_KEY_RPM_BUCKETS.clear()
    app._AUTH_FAIL_BUCKETS.clear()
    app._REQ_TRACE.clear()
    app._AUDIT_LOG.clear()


def test_bug1_mcp_quota_enforcement():
    _reset()
    sub = app.store.add_api_key("mcp-key", "m2a_mcp_test_key_001", daily_limit=1)
    principal = {
        "is_master": False,
        "id": sub["id"],
        "name": sub["name"],
        "rpm_limit": 0,
        "allowed_accounts": [],
        "allowed_groups": [],
        "allowed_models": [],
        "allowed_endpoints": [],
        "allowed_ips": [],
        "max_concurrency": 0,
    }
    # tools/list & muse_get_video_status do NOT consume quota
    r_list = asyncio.run(app.mcp_endpoint({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, principal=principal))
    assert "tools" in r_list["result"]
    assert app.store.get_api_key(sub["id"]).get("daily_count", 0) == 0

    app.store.tasks["task_v1"] = {"id": "task_v1", "kind": "video", "status": "queued", "prompt": "p", "api_key_id": sub["id"]}
    r_stat = asyncio.run(app.mcp_endpoint(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
         "params": {"name": "muse_get_video_status", "arguments": {"task_id": "task_v1"}}},
        principal=principal,
    ))
    assert not r_stat["result"].get("isError")
    assert app.store.get_api_key(sub["id"]).get("daily_count", 0) == 0

    # First generation tool call consumes daily quota (1/1)
    app.store.add_account({"hatch_sess": "s1"}, label="a1")
    with patch.object(app, "safe_chat_stream", return_value=iter(["hello"])):
        r1 = asyncio.run(app.mcp_endpoint(
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "muse_chat", "arguments": {"prompt": "hi"}}},
            principal=principal,
        ))
    assert not r1["result"].get("isError")
    assert app.store.get_api_key(sub["id"])["daily_count"] == 1

    # Second call must be rejected with isError=True
    r2 = asyncio.run(app.mcp_endpoint(
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
         "params": {"name": "muse_chat", "arguments": {"prompt": "hi again"}}},
        principal=principal,
    ))
    assert r2["result"].get("isError") is True
    assert "上限" in r2["result"]["content"][0]["text"]
    print("PASS: Bug 1 - MCP quota enforcement")


def test_bug2_backup_import_ssrf_validation():
    _reset()
    try:
        app.import_config_backup({"s3": {"endpoint_url": "http://169.254.169.254/latest/meta-data"}})
        raise AssertionError("SSRF S3 endpoint should be blocked")
    except HTTPException as exc:
        assert exc.status_code == 400

    try:
        app.import_config_backup({"nodes": [{"id": "n1", "base_url": "http://169.254.169.254/v1", "api_key": "k"}]})
        raise AssertionError("SSRF node base_url should be blocked")
    except HTTPException as exc:
        assert exc.status_code == 400
    print("PASS: Bug 2 - Backup import SSRF validation for S3 & nodes")


def test_bug3_s3_external_url_persistence():
    _reset()
    os.makedirs(app.CFG.media_dir, exist_ok=True)
    fpath = Path(app.CFG.media_dir) / "persist.png"
    fpath.write_bytes(b"PNGDATA")
    app.store.save_s3({"enabled": True, "bucket": "bkt", "access_key": "ak", "secret_key": "sk", "delete_local": False})
    with patch.object(app, "_s3_sigv4_put", return_value="https://cdn.example.com/muse2api/persist.png"):
        ext = app._maybe_sync_media_to_s3("persist.png", str(fpath))
    assert ext == "https://cdn.example.com/muse2api/persist.png"

    # Reload from disk and verify external_url survived
    reloaded = Store(app.CFG)
    assert reloaded.get_media_meta("persist.png")["external_url"] == ext

    # Tag + unfavorite must preserve external_url and tags
    app.store.set_media_tags(["persist.png"], ["hero", "banner"], mode="set")
    app.store.set_media_favorite("persist.png", True)
    app.store.set_media_favorite("persist.png", False)
    meta = app.store.get_media_meta("persist.png")
    assert meta["external_url"] == ext
    assert meta["tags"] == ["hero", "banner"]
    print("PASS: Bug 3 - S3 external_url persistence & unfavorite retention")


def test_bug4_b64_json_with_s3_delete_local():
    _reset()
    os.makedirs(app.CFG.media_dir, exist_ok=True)
    fpath = Path(app.CFG.media_dir) / "gen_b64.png"
    fpath.write_bytes(b"\x89PNG-BODY")
    app.store.add_account({"hatch_sess": "s1"}, label="a1")
    app.store.save_s3({"enabled": True, "bucket": "bkt", "access_key": "ak", "secret_key": "sk", "delete_local": True})

    fake_res = [{"filename": "gen_b64.png", "path": str(fpath), "size": 9, "kind": "image"}]
    with patch.object(app, "_generate_images_batch", return_value=(fake_res, "acc1")), \
         patch.object(app, "_s3_sigv4_put", return_value="https://cdn.example.com/gen_b64.png"):
        resp = asyncio.run(app.images_generations(
            app.ImageRequest(prompt="test", response_format="b64_json"),
            principal=app._master_principal(),
        ))
    assert resp["data"][0]["b64_json"]
    assert not fpath.exists(), "Local file should be removed AFTER b64 encoding"
    print("PASS: Bug 4 - b64_json succeeds with S3 delete_local=True and deletes afterward")


def test_bug5_chat_nonstream_peer_overflow():
    _reset()
    app.store.add_node("peer1", "https://peer.example.com/v1", "m2a_peer", weight=1)
    expected = {"id": "chatcmpl-peer", "object": "chat.completion", "choices": [{"message": {"role": "assistant", "content": "from-peer"}}]}
    with patch.object(app, "_forward_to_peer_sync", return_value=expected) as mock_fwd:
        res = asyncio.run(app.chat_completions(
            app.ChatRequest(model="muse-spark", messages=[app.ChatMessage(role="user", content="hello")], stream=False),
            principal=app._master_principal(),
        ))
    assert res == expected
    assert mock_fwd.called
    print("PASS: Bug 5 - Non-stream chat peer-node overflow")


def test_bug6_multipart_video_enhance_and_callback():
    _reset()

    class FakeRequest:
        headers = {"content-type": "multipart/form-data; boundary=xyz"}

        async def form(self, **_kw):
            return FormData([
                ("prompt", "a cat walking"),
                ("model", "muse-video-2.0"),
                ("enhance_prompt", "true"),
                ("callback_url", "https://example.com/cb"),
            ])

    vreq = asyncio.run(app._parse_video_request(FakeRequest()))
    assert vreq.enhance_prompt is True
    assert vreq.callback_url == "https://example.com/cb"
    assert vreq.model == "muse-video-2.0"
    print("PASS: Bug 6 - Multipart video parses enhance_prompt & callback_url")


def test_feature1_prompt_templates_and_backup():
    _reset()
    all_tpl = app.admin_list_templates(kind="", _="admin")["templates"]
    assert len(all_tpl) == 6 and all(t["builtin"] for t in all_tpl)

    created = app.admin_create_template(
        {"name": "My Cam", "kind": "video", "prompt": "Drone shot", "model": "muse-video-2.0", "size": "16:9", "duration": 6, "tags": "drone,sky"},
        _=True,
    )["template"]
    assert created["id"].startswith("tpl_") and created["tags"] == ["drone", "sky"]

    # /v1/templates filters by kind
    v1_vid = app.get_v1_templates(kind="video", principal=app._master_principal())["data"]
    assert any(t["id"] == created["id"] for t in v1_vid)
    assert all(t["kind"] == "video" for t in v1_vid)

    # Built-in protection
    try:
        app.admin_delete_template("tpl_builtin_chat_review", _=True)
        raise AssertionError("Built-in template deletion must fail")
    except HTTPException as exc:
        assert exc.status_code == 400

    # Update & backup roundtrip
    upd = app.admin_update_template(created["id"], {"name": "Drone v2"}, _=True)["template"]
    assert upd["name"] == "Drone v2"
    bundle = app.store.export_backup(include_secrets=False)
    assert len(bundle["templates"]) == 1
    app.store.templates = []
    counts = app.store.import_backup(bundle, mode="merge")
    assert counts["templates"] == 1
    assert app.store.templates[0]["name"] == "Drone v2"

    app.admin_delete_template(created["id"], _=True)
    assert len(app.store.templates) == 0
    print("PASS: Feature 1 - Prompt template CRUD, built-in protection & backup")


def test_feature2_chat_lru_cache_and_metrics():
    _reset()
    app.store.add_account({"hatch_sess": "s1"}, label="a1")
    app.store.save_maintenance({"chat_cache_ttl": 120})
    calls = {"n": 0}

    def fake_stream(*_a, **_kw):
        calls["n"] += 1
        return iter(["cached reply"])

    with patch.object(app, "safe_chat_stream", side_effect=fake_stream):
        r1 = Response()
        out1 = asyncio.run(app.chat_completions(
            app.ChatRequest(model="muse-spark", messages=[app.ChatMessage(role="user", content="same prompt")], stream=False),
            response=r1, principal=app._master_principal(),
        ))
        r2 = Response()
        out2 = asyncio.run(app.chat_completions(
            app.ChatRequest(model="muse-spark", messages=[app.ChatMessage(role="user", content="same prompt")], stream=False),
            response=r2, principal=app._master_principal(),
        ))
        assert calls["n"] == 1
        assert r1.headers["X-Muse2api-Cache"] == "MISS"
        assert r2.headers["X-Muse2api-Cache"] == "HIT"
        assert out1["choices"][0]["message"]["content"] == out2["choices"][0]["message"]["content"] == "cached reply"

        # Enhance cache hit
        e1 = app._enhance_prompt_sync("tiny cat", "image")
        e2 = app._enhance_prompt_sync("tiny cat", "image")
        assert e1 == e2 == "cached reply" and calls["n"] == 2

    diag = app.admin_diagnostics(_="admin")
    assert diag["cache"]["entries"] == 2 and diag["cache"]["hits"] == 2
    metrics_txt = app.prometheus_metrics(authorization="Bearer master-secret-v180", x_api_key=None).body.decode("utf-8")
    assert "muse2api_cache_hits_total 2" in metrics_txt
    assert "muse2api_cache_entries 2" in metrics_txt

    clr = app.clear_chat_cache(_=True)
    assert clr["cleared"] == 2 and app._chat_cache_info()["entries"] == 0
    print("PASS: Feature 2 - Opt-in chat/enhance LRU cache, /metrics & clear")


def test_feature3_media_tags_and_batch_favorite():
    _reset()
    os.makedirs(app.CFG.media_dir, exist_ok=True)
    for fn in ("m1.png", "m2.png"):
        (Path(app.CFG.media_dir) / fn).write_bytes(b"img")

    r_tag = app.tag_media_batch({"names": ["m1.png", "m2.png"], "tags": "poster, 2026", "mode": "add"}, _=True)
    assert r_tag["updated"] == 2
    r_fav = app.favorite_media_batch({"names": ["m1.png"], "favorite": True}, _=True)
    assert r_fav["updated"] == 1

    listing = app.admin_media(_="admin")["media"]
    by_name = {m["name"]: m for m in listing}
    assert by_name["m1.png"]["tags"] == ["poster", "2026"] and by_name["m1.png"]["favorite"] is True
    assert by_name["m2.png"]["tags"] == ["poster", "2026"] and by_name["m2.png"]["favorite"] is False

    app.tag_media_batch({"names": ["m2.png"], "tags": ["2026"], "mode": "remove"}, _=True)
    assert app.store.get_media_meta("m2.png")["tags"] == ["poster"]

    # Path traversal blocked
    try:
        app.tag_media_batch({"names": ["../bad.png"], "tags": ["x"]}, _=True)
        raise AssertionError("Traversal must fail")
    except HTTPException as exc:
        assert exc.status_code == 400
    print("PASS: Feature 3 - Media tags & batch favorite")


def test_feature4_disable_expired_and_export():
    _reset()
    past = int(time.time()) - 3600
    future = int(time.time()) + 86400
    a_exp = app.store.add_account({"hatch_sess": "s1", "hatch_vml": "v1"}, label="exp-free", cookies_exp={"hatch_vml": past, "hatch_sess": past})
    a_busy = app.store.add_account({"hatch_sess": "s2", "hatch_vml": "v2"}, label="exp-busy", cookies_exp={"hatch_vml": past, "hatch_sess": past})
    a_ok = app.store.add_account({"hatch_sess": "s3", "hatch_vml": "v3"}, label="healthy", cookies_exp={"hatch_vml": future, "hatch_sess": future})
    app.store.update_account(a_exp["id"], expires_at=past, ok=False)
    app.store.update_account(a_busy["id"], expires_at=past, ok=True)
    app.store.update_account(a_ok["id"], expires_at=future, ok=True, proxy={"server": "http://1.2.3.4:8080", "password": "SUPER_SECRET_PASSWORD"})

    with app.ACCOUNT_POOL.cond:
        app.ACCOUNT_POOL.busy_accounts.add(a_busy["id"])
    try:
        res = app.disable_expired_accounts(_=True)
    finally:
        with app.ACCOUNT_POOL.cond:
            app.ACCOUNT_POOL.busy_accounts.discard(a_busy["id"])

    assert res["disabled"] == 1 and res["skipped_busy"] == 1
    assert app.store.get_account(a_exp["id"])["enabled"] is False
    assert app.store.get_account(a_busy["id"])["enabled"] is True
    assert app.store.get_account(a_ok["id"])["enabled"] is True

    csv_resp = app.export_accounts_report(format="csv", _="viewer")
    csv_txt = csv_resp.body.decode("utf-8")
    assert "exp-free" in csv_txt and "healthy" in csv_txt
    assert "SUPER_SECRET_PASSWORD" not in csv_txt
    assert "hatch_sess" not in csv_txt
    j_resp = app.export_accounts_report(format="json", _="viewer")
    assert j_resp["count"] == 3 and "cookies" not in json.dumps(j_resp)
    print("PASS: Feature 4 - Disable expired (skips busy) & redacted CSV/JSON export")


def test_feature5_subkey_quota_low_webhook():
    _reset()
    assert "subkey_quota_low" in app.WEBHOOK_EVENTS
    sub = app.store.add_api_key("low-q", "m2a_lowq_test_key_001", daily_limit=5)
    emitted = []
    with patch.object(app, "_emit_webhook", side_effect=lambda ev, data: emitted.append((ev, data))):
        for _ in range(4):
            ok, _ = app.store.consume_api_key_quota(sub["id"])
            assert ok
            app._maybe_alert_subkey_quota_low(sub["id"])
        # 4/5 = 80% triggers once
        assert len(emitted) == 1 and emitted[0][0] == "subkey_quota_low" and emitted[0][1]["level"] == 80
        # Calling again at 80% is deduplicated
        app._maybe_alert_subkey_quota_low(sub["id"])
        assert len(emitted) == 1
        # 5/5 = 100% triggers level 100 once
        app.store.consume_api_key_quota(sub["id"])
        app._maybe_alert_subkey_quota_low(sub["id"])
        assert len(emitted) == 2 and emitted[1][1]["level"] == 100
    print("PASS: Feature 5 - subkey_quota_low webhook deduplicated at 80% & 100%")


def test_feature6_models_dynamic_credit_cost():
    _reset()
    app.store.save_maintenance({"credit_weights": {"chat": 2, "image": 7, "video": 25}})
    lst = app.models(principal=app._master_principal())["data"]
    by_id = {m["id"]: m for m in lst}
    assert by_id["muse-spark"]["credit_cost"] == 2
    assert by_id["muse-image-2.0"]["credit_cost"] == 7
    assert by_id["muse-video-2.0"]["credit_cost"] == 25
    single = app.get_model("muse-video-2.0", principal=app._master_principal())
    assert single["credit_cost"] == 25
    assert "credit_cost" not in app.MODELS[0], "MODELS constant must not be mutated"
    print("PASS: Feature 6 - Dynamic credit_cost on /v1/models without mutating MODELS")


def test_feature7_viewer_key_rbac():
    _reset()
    # Read-only returns "viewer"
    role = app.auth_readonly(authorization="Bearer viewer-secret-v180", x_api_key=None)
    assert role == "viewer"
    st = app.admin_status(role=role)
    assert st["role"] == "viewer"

    # Master returns "admin"
    assert app.auth_readonly(authorization="Bearer master-secret-v180", x_api_key=None) == "admin"

    # Viewer hitting mutation auth() must raise 403 WITHOUT recording auth fail
    try:
        app.auth(authorization="Bearer viewer-secret-v180", x_api_key=None)
        raise AssertionError("Viewer key must be rejected by master auth()")
    except HTTPException as exc:
        assert exc.status_code == 403
    assert not app._AUTH_FAIL_BUCKETS
    print("PASS: Feature 7 - MUSE2API_VIEWER_KEY read-only access & 403 on mutations")


def test_feature8_healthz_detail_and_ui():
    _reset()
    basic = app.healthz(detail=False)
    assert set(basic.keys()) == {"status", "time"}
    detail = app.healthz(detail=True)
    assert detail["version"] == app._runtime_app_version()
    for k in ("uptime_sec", "accounts_healthy", "active_tasks", "cache_entries"):
        assert k in detail

    html = (ROOT / "admin.html").read_text(encoding="utf-8")
    for marker in ("roleViewerPill", "chatMultiTurn", "tplSelectChat", "mediaTagFilter", "btnBatchFavMedia", "btnDisableExpiredAccs", "btnExportAccountsCsv", "mtAutoDisableExpired", "mtChatCacheTtl", "subkey_quota_low", "extendFromVideoResult"):
        assert marker in html, f"Missing UI marker: {marker}"
    print("PASS: Feature 8 - /healthz?detail=1 & rebuilt admin.html UI markers")


if __name__ == "__main__":
    try:
        test_bug1_mcp_quota_enforcement()
        test_bug2_backup_import_ssrf_validation()
        test_bug3_s3_external_url_persistence()
        test_bug4_b64_json_with_s3_delete_local()
        test_bug5_chat_nonstream_peer_overflow()
        test_bug6_multipart_video_enhance_and_callback()
        test_feature1_prompt_templates_and_backup()
        test_feature2_chat_lru_cache_and_metrics()
        test_feature3_media_tags_and_batch_favorite()
        test_feature4_disable_expired_and_export()
        test_feature5_subkey_quota_low_webhook()
        test_feature6_models_dynamic_credit_cost()
        test_feature7_viewer_key_rbac()
        test_feature8_healthz_detail_and_ui()
        print("ALL v1.8.0 TESTS PASSED")
    finally:
        shutil.rmtree(_tmp, ignore_errors=True)
