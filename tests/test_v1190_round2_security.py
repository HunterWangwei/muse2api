"""Round 2 (v1.19.0) security, protocol & validation hardening tests."""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ["MUSE2API_KEY"] = "test-master-key-123456"

from fastapi.testclient import TestClient  # noqa: E402
import app as app_mod  # noqa: E402
from store import Store  # noqa: E402
from types import SimpleNamespace  # noqa: E402


def _make_store(tmp: str) -> Store:
    data = Path(tmp) / "data"
    media = data / "media"
    media.mkdir(parents=True, exist_ok=True)
    (data / "downloads").mkdir(parents=True, exist_ok=True)
    cfg = SimpleNamespace(
        data_dir=str(data),
        media_dir=str(media),
        download_dir=str(data / "downloads"),
        accounts_file=str(data / "accounts.json"),
        tasks_file=str(data / "tasks.json"),
        max_tasks=500,
    )
    return Store(cfg)


def test_media_security_headers_and_xhtml():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        old_base = app_mod.CFG.base_dir
        old_store = app_mod.store
        app_mod.CFG.base_dir = tmp
        app_mod.store = st
        try:
            (Path(st.cfg.media_dir) / "pic.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            (Path(st.cfg.media_dir) / "evil.xhtml").write_text("<html/>", encoding="utf-8")
            client = TestClient(app_mod.app)
            r_png = client.get("/v1/media/pic.png")
            assert r_png.status_code == 200
            assert r_png.headers.get("x-content-type-options") == "nosniff"
            assert "sandbox" in (r_png.headers.get("content-security-policy") or "")
            assert "max-age=604800" in (r_png.headers.get("cache-control") or "")

            r_xhtml = client.get("/v1/media/evil.xhtml")
            assert r_xhtml.status_code == 200
            assert r_xhtml.headers.get("content-type", "").startswith("application/octet-stream")
            assert r_xhtml.headers.get("x-content-type-options") == "nosniff"
            assert "sandbox" in (r_xhtml.headers.get("content-security-policy") or "")
        finally:
            app_mod.CFG.base_dir = old_base
            app_mod.store = old_store
    print("PASS: media security headers & .xhtml forced download")


def test_share_link_rejects_symlink():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        old_base = app_mod.CFG.base_dir
        old_store = app_mod.store
        app_mod.CFG.base_dir = tmp
        app_mod.store = st
        try:
            real_path = os.path.join(st.cfg.media_dir, "link.png")
            client = TestClient(app_mod.app)
            hdr = {"Authorization": f"Bearer {app_mod.CFG.api_key}"}
            with patch("os.path.isfile", return_value=True), patch("os.path.islink", side_effect=lambda p: p == real_path):
                r = client.post("/admin/media/link.png/share", json={"ttl_sec": 300}, headers=hdr)
                assert r.status_code == 404, r.text
                tok, _ = app_mod._sign_share_token("link.png", 300)
                r2 = client.get(f"/v1/media/share/{tok}")
                assert r2.status_code == 404, r2.text
        finally:
            app_mod.CFG.base_dir = old_base
            app_mod.store = old_store
    print("PASS: share link rejects symlinks")


def test_mcp_protocol_hardening():
    client = TestClient(app_mod.app)
    hdr = {"Authorization": f"Bearer {app_mod.CFG.api_key}"}

    r_list = client.post("/mcp", json=[{"jsonrpc": "2.0"}], headers=hdr)
    assert r_list.status_code == 200 and r_list.json()["error"]["code"] == -32600, r_list.text

    r_empty = client.post("/mcp", json={}, headers=hdr)
    assert r_empty.status_code == 200 and r_empty.json()["error"]["code"] == -32600, r_empty.text

    r_notif = client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=hdr)
    assert r_notif.status_code == 202, r_notif.text

    r_bool_dur = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
              "params": {"name": "muse_generate_video", "arguments": {"prompt": "cat", "duration": True}}},
        headers=hdr,
    )
    assert r_bool_dur.status_code == 200
    res_dur = r_bool_dur.json()["result"]
    assert res_dur.get("isError") is True, r_bool_dur.text

    r_bool_at = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
              "params": {"name": "muse_extract_frame", "arguments": {"task_id": "t1", "mode": "at", "at_sec": True}}},
        headers=hdr,
    )
    assert r_bool_at.status_code == 200
    assert r_bool_at.json()["result"].get("isError") is True, r_bool_at.text
    print("PASS: MCP protocol hardening (non-dict, empty, notification, bool args)")


def test_estimate_subkey_enabled_expired_and_active_tasks():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        old_store = app_mod.store
        app_mod.store = st
        try:
            k_exp = st.add_api_key("expired", "sk_expired_123456", expires_at=int(time.time()) - 60)
            k_dis = st.add_api_key("disabled", "sk_disabled_123456", enabled=False)
            assert k_exp["id"] and k_dis["id"]
            # Call estimate_request directly with synthetic subkey principal (auth rejects expired/disabled on HTTP)
            res_exp = app_mod.estimate_request(app_mod.EstimateRequest(model="muse-spark"), principal={"is_master": False, "id": k_exp["id"]})
            assert res_exp["expired"] is True and res_exp["enabled_ok"] is True and res_exp["can_afford"] is False
            assert "active_tasks" in res_exp and res_exp["reason"]

            res_dis = app_mod.estimate_request(app_mod.EstimateRequest(model="muse-spark"), principal={"is_master": False, "id": k_dis["id"]})
            assert res_dis["enabled_ok"] is False and res_dis["can_afford"] is False and res_dis["reason"]

            res_m = app_mod.estimate_request(app_mod.EstimateRequest(model="muse-spark"), principal={"is_master": True})
            assert res_m["enabled_ok"] is True and res_m["expired"] is False and "active_tasks" in res_m
        finally:
            app_mod.store = old_store
    print("PASS: /v1/estimate enabled_ok, expired & active_tasks")


def test_federation_url_and_non_json_and_request_search():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        old_store = app_mod.store
        app_mod.store = st
        try:
            client = TestClient(app_mod.app)
            hdr = {"Authorization": f"Bearer {app_mod.CFG.api_key}"}

            r_creds = client.post("/admin/nodes", json={"name": "bad", "base_url": "https://user:pass@example.com/v1", "api_key": "k1"}, headers=hdr)
            assert r_creds.status_code == 400, r_creds.text

            r_ctrl = client.post("/admin/nodes", json={"name": "bad2", "base_url": "https://example.com/v1\n", "api_key": "k1"}, headers=hdr)
            assert r_ctrl.status_code == 400, r_ctrl.text

            r_ok = client.post("/admin/nodes", json={"name": "n1", "base_url": "https://example.com/v1///", "api_key": "k1"}, headers=hdr)
            assert r_ok.status_code == 200, r_ok.text
            nid = r_ok.json()["node"]["id"]
            assert r_ok.json()["node"]["base_url"] == "https://example.com/v1"

            r_patch_bad = client.patch(f"/admin/nodes/{nid}", json={"base_url": "https://u:p@example.com/v1"}, headers=hdr)
            assert r_patch_bad.status_code == 400

            fake_resp = SimpleNamespace(status_code=200, json=lambda: (_ for _ in ()).throw(ValueError("not json")))
            with patch("app._s3_validate_endpoint", return_value="https://example.com/v1"), patch("requests.get", return_value=fake_resp):
                t_res = app_mod._test_node_sync(nid)
                assert t_res["ok"] is False and "JSON" in t_res["status"]["message"]

            with app_mod._REQ_TRACE_LOCK:
                app_mod._REQ_TRACE.append({
                    "ts": int(time.time()), "request_id": "req_trace_xyz99", "method": "PATCH",
                    "path": "/v1/custom-test", "status": 200, "client_ip": "127.0.0.1", "key_hint": "master", "latency_ms": 5,
                })
            r_q1 = client.get("/admin/requests?q=req_trace_xyz99", headers=hdr)
            assert r_q1.status_code == 200 and any(x["request_id"] == "req_trace_xyz99" for x in r_q1.json()["requests"])
            r_q2 = client.get("/admin/requests?q=patch", headers=hdr)
            assert r_q2.status_code == 200 and any(x["request_id"] == "req_trace_xyz99" for x in r_q2.json()["requests"])
        finally:
            app_mod.store = old_store
    print("PASS: federation URL creds/control, non-JSON 200, requests search")


def test_backup_import_hardening():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        bundle = {
            "format": "muse2api-backup-v1",
            "include_secrets": True,
            "media_meta": {
                "good.png": {"favorite": True, "tags": ["hero", "hero"], "prompt": "p" * 5000},
                "x" * 300: {"favorite": True},
                "bad_val.png": "not-a-dict",
                "bad_tags.png": {"favorite": True, "tags": {"nested": "bad"}},
            },
            "templates": [
                "not-a-dict",
                {"id": "tpl_bad_kind", "kind": "audio", "name": "n", "prompt": "p"},
                {"id": "tpl_ok_1", "kind": "image", "name": "N" * 120, "prompt": "P" * 5000,
                 "duration": True, "tags": ["a", "b"], "builtin": False},
                {"id": "tpl_ok_2", "kind": "video", "name": "vid", "prompt": "run",
                 "duration": 6, "tags": "tag1,tag2", "builtin": False},
            ],
        }
        counts = st.import_backup(bundle, mode="replace")
        assert counts["media_meta"] == 2, counts
        assert "good.png" in st.media_meta and len(st.media_meta["good.png"]["prompt"]) == 4000
        assert st.media_meta["bad_tags.png"]["tags"] == []
        assert counts["templates"] == 2, counts
        t1 = next(t for t in st.templates if t["id"] == "tpl_ok_1")
        t2 = next(t for t in st.templates if t["id"] == "tpl_ok_2")
        assert len(t1["name"]) == 80 and len(t1["prompt"]) == 4000 and t1["duration"] is None and t1["builtin"] is False
        assert t2["duration"] == 6 and t2["tags"] == ["tag1", "tag2"]
    print("PASS: backup import hardening (media_meta & templates)")


if __name__ == "__main__":
    test_media_security_headers_and_xhtml()
    test_share_link_rejects_symlink()
    test_mcp_protocol_hardening()
    test_estimate_subkey_enabled_expired_and_active_tasks()
    test_federation_url_and_non_json_and_request_search()
    test_backup_import_hardening()
    print("ALL ROUND 2 SECURITY TESTS PASSED")
