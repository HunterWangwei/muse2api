"""Round 3 (v1.20.0) pool advisor auto-fix & Prometheus metrics v2 tests."""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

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


def test_advisor_autofix_dry_run_and_apply():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        old_store = app_mod.store
        old_base = app_mod.CFG.base_dir
        app_mod.store = st
        app_mod.CFG.base_dir = tmp
        try:
            now = int(time.time())
            a_exp = st.add_account({"hatch_sess": "s1"}, label="exp", cookies_exp={"hatch_vml": now - 100})
            st.update_account(a_exp["id"], expires_at=now - 100, ok=True)
            a_cir = st.add_account({"hatch_sess": "s2"}, label="cir", cookies_exp={"hatch_vml": now + 86400})
            st.update_account(a_cir["id"], ok=False, circuit_open_until=now + 600, consecutive_failures=5, video_cooldown_until=now + 3600)

            client = TestClient(app_mod.app)
            hdr = {"Authorization": f"Bearer {app_mod.CFG.api_key}"}

            # Invalid action -> 400
            assert client.post("/admin/pool/advisor/auto-fix", json={"actions": ["drop_all"]}, headers=hdr).status_code == 400

            # Default dry_run=True preview makes NO mutation
            r_pre = client.post("/admin/pool/advisor/auto-fix", json={}, headers=hdr)
            assert r_pre.status_code == 200, r_pre.text
            d_pre = r_pre.json()
            assert d_pre["dry_run"] is True and d_pre["total_affected"] == 2
            score_before = d_pre["advisor"]["score"]
            assert st.get_account(a_exp["id"])["enabled"] is True

            # Apply all 4 safe actions
            r_fix = client.post(
                "/admin/pool/advisor/auto-fix",
                json={"dry_run": False, "actions": ["disable_expired", "clear_circuits", "recover_errors", "clear_cooldowns"]},
                headers=hdr,
            )
            assert r_fix.status_code == 200, r_fix.text
            d_fix = r_fix.json()
            assert d_fix["dry_run"] is False and d_fix["total_affected"] >= 4
            assert st.get_account(a_exp["id"])["enabled"] is False
            acc_cir = st.get_account(a_cir["id"])
            assert acc_cir["circuit_open_until"] == 0 and acc_cir["video_cooldown_until"] == 0 and acc_cir["ok"] is None
            assert d_fix["advisor"]["score"] > score_before, (score_before, d_fix["advisor"]["score"])
        finally:
            app_mod.store = old_store
            app_mod.CFG.base_dir = old_base
    print("PASS: /admin/pool/advisor/auto-fix dry-run, apply all 4 actions, score improvement & 400 validation")


def test_metrics_v2_and_admin_summary_advisor():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        old_store = app_mod.store
        old_base = app_mod.CFG.base_dir
        app_mod.store = st
        app_mod.CFG.base_dir = tmp
        try:
            t = st.create_task("image", "cancelled test")
            st.update_task(t["id"], status="cancelled")
            with app_mod._WEBHOOK_DELIVERIES_LOCK:
                app_mod._WEBHOOK_DELIVERIES.clear()
            app_mod._record_webhook_delivery("task_callback", "callback", "cb.example.com", 502, False, 10, "HTTP 502", payload_data={"task_id": "x"})

            client = TestClient(app_mod.app)
            hdr = {"Authorization": f"Bearer {app_mod.CFG.api_key}"}

            rm = client.get("/metrics", headers=hdr)
            assert rm.status_code == 200, rm.text
            body = rm.text
            for tok in (
                'muse2api_tasks_total{status="cancelled"} 1',
                "muse2api_pool_advisor_score ",
                "muse2api_idempotency_cache_entries ",
                "muse2api_chat_cache_entries ",
                "muse2api_chat_cache_hit_ratio ",
                "muse2api_webhook_deliveries_total 1",
                "muse2api_webhook_deliveries_failed 1",
            ):
                assert tok in body, f"Missing metric {tok!r} in:\n{body}"

            rs = client.get("/admin/summary", headers=hdr)
            assert rs.status_code == 200, rs.text
            adv = rs.json().get("advisor")
            assert isinstance(adv, dict) and "score" in adv and "grade" in adv and "recommendations" in adv
        finally:
            with app_mod._WEBHOOK_DELIVERIES_LOCK:
                app_mod._WEBHOOK_DELIVERIES.clear()
            app_mod.store = old_store
            app_mod.CFG.base_dir = old_base
    print("PASS: /metrics v2 gauges (cancelled/advisor/idempotency/cache/webhook) & /admin/summary advisor")


if __name__ == "__main__":
    test_advisor_autofix_dry_run_and_apply()
    test_metrics_v2_and_admin_summary_advisor()
    print("ALL v1.20.0 ROUND 3 TESTS PASSED")
