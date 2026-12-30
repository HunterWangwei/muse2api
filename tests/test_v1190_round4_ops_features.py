"""Round 4 (v1.19.0) smart pool advisor, webhook replay & template pack tests."""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ["MUSE2API_KEY"] = "test-master-key-123456"

from fastapi.testclient import TestClient  # noqa: E402
import app as app_mod  # noqa: E402
from store import Store  # noqa: E402


def _make_store(tmp: str) -> Store:
    data = Path(tmp) / "data"
    (data / "media").mkdir(parents=True, exist_ok=True)
    (data / "downloads").mkdir(parents=True, exist_ok=True)
    cfg = SimpleNamespace(
        data_dir=str(data),
        media_dir=str(data / "media"),
        download_dir=str(data / "downloads"),
        accounts_file=str(data / "accounts.json"),
        tasks_file=str(data / "tasks.json"),
        max_tasks=500,
    )
    return Store(cfg)


def test_pool_advisor_scoring_and_recommendations():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        old_store = app_mod.store
        old_base = app_mod.CFG.base_dir
        app_mod.store = st
        app_mod.CFG.base_dir = tmp
        try:
            client = TestClient(app_mod.app)
            hdr = {"Authorization": f"Bearer {app_mod.CFG.api_key}"}

            # 1. Empty pool -> critical score <= 40
            r0 = client.get("/admin/pool/advisor", headers=hdr)
            assert r0.status_code == 200, r0.text
            d0 = r0.json()
            assert d0["grade"] == "critical" and d0["score"] <= 40
            assert any(x["code"] == "no_enabled_accounts" for x in d0["recommendations"])

            # 2. One healthy account -> score 100, healthy
            now = int(time.time())
            a1 = st.add_account({"hatch_sess": "s1", "hatch_vml": "v1"}, label="acc1", cookies_exp={"hatch_vml": now + 7 * 86400})
            st.update_account(a1["id"], ok=True)
            r1 = client.get("/admin/pool/advisor", headers=hdr)
            assert r1.status_code == 200
            d1 = r1.json()
            assert d1["score"] == 100 and d1["grade"] == "healthy" and d1["recommendations"] == [], d1

            # 3. Multiple issues: expired, circuit open, video cooldown saturated, proxy concentration, subkey near limit
            a2 = st.add_account({"hatch_sess": "s2", "hatch_vml": "v2"}, label="acc2", cookies_exp={"hatch_vml": now - 60})
            st.update_account(a2["id"], ok=True, expires_at=now - 60)
            st.update_account(a1["id"], circuit_open_until=now + 600, video_cooldown_until=now + 3600)
            for i in range(4):
                ax = st.add_account({"hatch_sess": f"sx{i}", "hatch_vml": f"vx{i}"}, label=f"extra{i}", cookies_exp={"hatch_vml": now + 7 * 86400})
                st.update_account(ax["id"], ok=True, video_cooldown_until=now + 3600)
            k = st.add_api_key("nearlim", "sk_near_limit_123456", credit_limit=100)
            st.consume_api_key_credits(k["id"], 90)

            r2 = client.get("/admin/pool/advisor", headers=hdr)
            assert r2.status_code == 200
            d2 = r2.json()
            codes = {x["code"] for x in d2["recommendations"]}
            assert "accounts_expired" in codes, codes
            assert "accounts_circuit_open" in codes, codes
            assert "video_quota_saturated" in codes, codes
            assert "proxy_concentration" in codes, codes
            assert "subkey_near_limit" in codes, codes
            assert d2["grade"] == "critical" and d2["score"] < 60, d2
        finally:
            app_mod.store = old_store
            app_mod.CFG.base_dir = old_base
    print("PASS: /admin/pool/advisor healthy, degraded/critical & all key recommendations")


def test_webhook_delivery_replay_and_ssrf_guard():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        old_store = app_mod.store
        app_mod.store = st
        with app_mod._WEBHOOK_DELIVERIES_LOCK:
            app_mod._WEBHOOK_DELIVERIES.clear()
        try:
            client = TestClient(app_mod.app)
            hdr = {"Authorization": f"Bearer {app_mod.CFG.api_key}"}

            # Unknown ID -> 404
            assert client.post("/admin/webhook/deliveries/wh_missing/replay", headers=hdr).status_code == 404

            # Configure webhook (mock SSRF validation)
            st.save_webhook({"enabled": True, "url": "https://hooks.example.com/hook", "format": "generic", "secret": "topsecret"})
            fake_ok = SimpleNamespace(status_code=200)
            with patch("app._validate_webhook_url", return_value="https://hooks.example.com/hook"), \
                 patch("requests.post", return_value=fake_ok):
                app_mod._send_webhook_sync(
                    st.get_webhook(),
                    "task_completed",
                    {"task_id": "t123", "kind": "image", "api_key": "must-strip", "prompt": "hello"},
                )

            r_list = client.get("/admin/webhook/deliveries", headers=hdr)
            assert r_list.status_code == 200
            dels = r_list.json()["deliveries"]
            assert len(dels) == 1
            entry = dels[0]
            assert entry["id"].startswith("wh_") and entry["replayable"] is True
            assert "_data" not in entry

            # Ensure secret key stripped from stored snapshot
            with app_mod._WEBHOOK_DELIVERIES_LOCK:
                raw_snap = app_mod._WEBHOOK_DELIVERIES[-1]["_data"]
            assert "api_key" not in raw_snap and raw_snap["task_id"] == "t123"

            # Replay succeeds and appends a second delivery record
            with patch("app._validate_webhook_url", return_value="https://hooks.example.com/hook"), \
                 patch("requests.post", return_value=fake_ok):
                r_rep = client.post(f"/admin/webhook/deliveries/{entry['id']}/replay", headers=hdr)
            assert r_rep.status_code == 200 and r_rep.json()["ok"] is True
            assert len(client.get("/admin/webhook/deliveries", headers=hdr).json()["deliveries"]) == 2

            # SSRF guard still enforced during replay
            with patch("app._validate_webhook_url", side_effect=app_mod.HTTPException(400, "blocked private")):
                r_ssrf = client.post(f"/admin/webhook/deliveries/{entry['id']}/replay", headers=hdr)
            assert r_ssrf.status_code == 400
        finally:
            with app_mod._WEBHOOK_DELIVERIES_LOCK:
                app_mod._WEBHOOK_DELIVERIES.clear()
            app_mod.store = old_store
    print("PASS: webhook delivery IDs, secret stripping, replay & SSRF guard")


def test_template_pack_export_and_import():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        old_store = app_mod.store
        app_mod.store = st
        try:
            client = TestClient(app_mod.app)
            hdr = {"Authorization": f"Bearer {app_mod.CFG.api_key}"}

            st.add_template("Hero Shot", "image", "cinematic {{subject}}", model="muse-image", size="16:9")

            # Export custom only vs with built-in
            r_exp = client.get("/admin/templates/export", headers=hdr)
            assert r_exp.status_code == 200
            pack = r_exp.json()
            assert pack["format"] == "muse2api-templates-v1" and pack["count"] == 1
            r_exp_all = client.get("/admin/templates/export?include_builtin=1", headers=hdr)
            assert r_exp_all.status_code == 200 and r_exp_all.json()["count"] > 1

            # Invalid imports rejected
            assert client.post("/admin/templates/import", json={"templates": []}, headers=hdr).status_code == 400
            assert client.post("/admin/templates/import", json={"templates": [{"kind": "bad", "name": "x", "prompt": "y"}]}, headers=hdr).status_code == 400
            assert client.post("/admin/templates/import", json={"mode": "wipe", "templates": [{"kind": "image", "name": "x", "prompt": "y"}]}, headers=hdr).status_code == 400

            # Merge: update existing (case-insensitive kind+name) and insert 1 new, skip 1 invalid
            r_merge = client.post("/admin/templates/import", json={
                "mode": "merge",
                "templates": [
                    {"kind": "image", "name": "hero shot", "prompt": "updated {{subject}}"},
                    {"kind": "video", "name": "Drone Fly", "prompt": "fly over ocean", "duration": 6},
                    {"kind": "bad", "name": "skip", "prompt": "skip"},
                ],
            }, headers=hdr)
            assert r_merge.status_code == 200, r_merge.text
            dm = r_merge.json()
            assert dm["imported"] == 1 and dm["updated"] == 1 and dm["skipped"] == 1 and dm["total_custom"] == 2

            # Replace: keeps built-in templates untouched, replaces custom
            builtins_before = len([t for t in st.list_templates(include_builtin=True) if t.get("builtin")])
            r_rep = client.post("/admin/templates/import", json={
                "mode": "replace",
                "templates": [{"kind": "chat", "name": "Only One", "prompt": "hello world"}],
            }, headers=hdr)
            assert r_rep.status_code == 200 and r_rep.json()["total_custom"] == 1
            builtins_after = len([t for t in st.list_templates(include_builtin=True) if t.get("builtin")])
            assert builtins_after == builtins_before
        finally:
            app_mod.store = old_store
    print("PASS: template pack export/import (merge, replace, builtin preserve & validation)")


if __name__ == "__main__":
    test_pool_advisor_scoring_and_recommendations()
    test_webhook_delivery_replay_and_ssrf_guard()
    test_template_pack_export_and_import()
    print("ALL ROUND 4 OPS FEATURE TESTS PASSED")
