"""Round 3 (v1.19.0) API reliability & power workflow tests."""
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


def _fake_run_generation(*args, **kwargs):
    # Park worker briefly so tasks stay queued/processing during test assertions
    stop_ev = kwargs.get("stop_event")
    if stop_ev is not None:
        stop_ev.wait(timeout=1.5)
    raise app_mod.MuseCancelledError("test stop")


def test_idempotency_key_video_and_image_isolation_and_retry_after_cancel():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        old_store = app_mod.store
        app_mod.store = st
        app_mod._IDEMPOTENCY_CACHE.clear()
        try:
            ka = st.add_api_key("keyA", "sk_idem_aaa_123456", credit_limit=100)
            kb = st.add_api_key("keyB", "sk_idem_bbb_123456", credit_limit=100)
            ha = {"Authorization": f"Bearer {ka['key']}"}
            hb = {"Authorization": f"Bearer {kb['key']}"}
            client = TestClient(app_mod.app)

            with patch.object(app_mod, "_run_generation", side_effect=_fake_run_generation):
                # Invalid Idempotency-Key rejected
                r_bad = client.post("/v1/videos", json={"prompt": "cat"}, headers={**ha, "Idempotency-Key": "bad key with spaces"})
                assert r_bad.status_code == 400, r_bad.text

                # Video create + replay (same task_id, X-Idempotency-Replayed: true, no double credit charge)
                r1 = client.post("/v1/videos", json={"prompt": "sunset"}, headers={**ha, "Idempotency-Key": "vid-idem-1"})
                assert r1.status_code == 200, r1.text
                tid1 = r1.json()["id"]
                used_after_1 = st.get_api_key(ka["id"])["credits_used"]
                assert used_after_1 > 0

                r2 = client.post("/v1/videos", json={"prompt": "sunset"}, headers={**ha, "Idempotency-Key": "vid-idem-1"})
                assert r2.status_code == 200, r2.text
                assert r2.headers.get("x-idempotency-replayed") == "true"
                assert r2.json()["id"] == tid1
                assert st.get_api_key(ka["id"])["credits_used"] == used_after_1

                # Tenant isolation: keyB gets a distinct task with the same Idempotency-Key
                rb = client.post("/v1/videos", json={"prompt": "sunset"}, headers={**hb, "Idempotency-Key": "vid-idem-1"})
                assert rb.status_code == 200 and rb.json()["id"] != tid1

                # After cancelling tid1, re-submitting with same Idempotency-Key creates a fresh task
                rc = client.post(f"/v1/videos/{tid1}/cancel", headers=ha)
                assert rc.status_code == 200, rc.text
                r3 = client.post("/v1/videos", json={"prompt": "sunset"}, headers={**ha, "Idempotency-Key": "vid-idem-1"})
                assert r3.status_code == 200 and r3.json()["id"] != tid1
                assert not r3.headers.get("x-idempotency-replayed")

                # Image replay header
                ri1 = client.post("/v1/images/tasks", json={"prompt": "flower"}, headers={**ha, "Idempotency-Key": "img-idem-1"})
                assert ri1.status_code == 202, ri1.text
                ri2 = client.post("/v1/images/tasks", json={"prompt": "flower"}, headers={**ha, "Idempotency-Key": "img-idem-1"})
                assert ri2.status_code == 202 and ri2.headers.get("x-idempotency-replayed") == "true"
                assert ri2.json()["id"] == ri1.json()["id"]

                # Clean up active test tasks so daemon threads exit fast
                for t in st.list_tasks(50):
                    if t.get("status") in ("queued", "processing"):
                        app_mod._cancel_task(t["id"])
        finally:
            app_mod.store = old_store
            app_mod._IDEMPOTENCY_CACHE.clear()
    print("PASS: Idempotency-Key video/image replay, isolation, invalid 400 & retry after cancel")


def test_batch_tasks_and_mcp_status():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        old_store = app_mod.store
        app_mod.store = st
        try:
            weights = app_mod._credit_weights()
            need_total = weights["image"] + weights["video"]
            k_low = st.add_api_key("low", "sk_batch_low_123456", credit_limit=max(1, need_total - 1))
            ka = st.add_api_key("a", "sk_batch_aaa_123456", credit_limit=need_total + 50)
            kb = st.add_api_key("b", "sk_batch_bbb_123456", credit_limit=need_total + 50)
            client = TestClient(app_mod.app)

            payload = {
                "batch_id": "my_batch_01",
                "items": [
                    {"kind": "image", "prompt": "a cat"},
                    {"kind": "video", "prompt": "a dog running", "duration": 5},
                ],
            }
            with patch.object(app_mod, "_run_generation", side_effect=_fake_run_generation):
                # Insufficient credits rejects entire batch atomically (0 tasks created)
                r_low = client.post("/v1/batch/tasks", json=payload, headers={"Authorization": f"Bearer {k_low['key']}"})
                assert r_low.status_code == 429, r_low.text
                assert len(st.list_tasks(50)) == 0

                # Bad batch_id rejected
                r_bad = client.post("/v1/batch/tasks", json={**payload, "batch_id": "bad id!"}, headers={"Authorization": f"Bearer {ka['key']}"})
                assert r_bad.status_code == 400

                # Mixed batch succeeds
                r_ok = client.post("/v1/batch/tasks", json=payload, headers={"Authorization": f"Bearer {ka['key']}"})
                assert r_ok.status_code == 202, r_ok.text
                body = r_ok.json()
                assert body["batch_id"] == "my_batch_01" and body["total"] == 2
                assert len(body["tasks"]) == 2

                # Status visible to owner
                r_st = client.get("/v1/batch/tasks/my_batch_01", headers={"Authorization": f"Bearer {ka['key']}"})
                assert r_st.status_code == 200, r_st.text
                assert r_st.json()["total"] == 2 and r_st.json()["done"] == 0

                # Tenant isolation: keyB gets 404
                r_other = client.get("/v1/batch/tasks/my_batch_01", headers={"Authorization": f"Bearer {kb['key']}"})
                assert r_other.status_code == 404

                # MCP muse_batch_status
                r_mcp = client.post(
                    "/mcp",
                    json={"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                          "params": {"name": "muse_batch_status", "arguments": {"batch_id": "my_batch_01"}}},
                    headers={"Authorization": f"Bearer {ka['key']}"},
                )
                assert r_mcp.status_code == 200 and not r_mcp.json()["result"].get("isError")
                assert "my_batch_01" in r_mcp.json()["result"]["content"][0]["text"]

                # Cancel batch
                r_can = client.post("/v1/batch/tasks/my_batch_01/cancel", headers={"Authorization": f"Bearer {ka['key']}"})
                assert r_can.status_code == 200 and r_can.json()["cancelled"] == 2

                r_st2 = client.get("/v1/batch/tasks/my_batch_01", headers={"Authorization": f"Bearer {ka['key']}"})
                assert r_st2.status_code == 200 and r_st2.json()["cancelled"] == 2 and r_st2.json()["progress_pct"] == 100
        finally:
            app_mod.store = old_store
    print("PASS: /v1/batch/tasks atomic pre-check, tracking, isolation, cancel & MCP muse_batch_status")


def test_usage_history_caller_isolation():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        old_store = app_mod.store
        app_mod.store = st
        try:
            ka = st.add_api_key("userA", "sk_hist_aaa_123456")
            kb = st.add_api_key("userB", "sk_hist_bbb_123456")
            t1 = st.create_task("image", "img for A")
            st.update_task(t1["id"], status="completed", api_key_id=ka["id"])
            t2 = st.create_task("video", "vid for B")
            st.update_task(t2["id"], status="failed", api_key_id=kb["id"])
            st.record_usage_event("chat", "muse-spark", ka["id"], None, True, 120)
            st.record_usage_event("image", "muse-image", ka["id"], None, True, 450)
            st.record_usage_event("video", "muse-video", kb["id"], None, False, 300)

            client = TestClient(app_mod.app)
            ra = client.get("/v1/usage/history?days=7", headers={"Authorization": f"Bearer {ka['key']}"})
            assert ra.status_code == 200, ra.text
            da = ra.json()
            assert da["key_type"] == "subkey" and da["period_days"] == 7 and len(da["days"]) == 7
            today_row = da["days"][-1]
            assert today_row["image"] == 1 and today_row["video"] == 0 and today_row["completed"] == 1
            assert today_row["api_calls"] == 2 and today_row["chat"] == 1
            assert len(da["recent_tasks"]) == 1 and da["recent_tasks"][0]["id"] == t1["id"]

            rm = client.get("/v1/usage/history?days=3", headers={"Authorization": f"Bearer {app_mod.CFG.api_key}"})
            assert rm.status_code == 200
            dm = rm.json()
            assert dm["key_type"] == "master" and len(dm["days"]) == 3 and len(dm["recent_tasks"]) == 2
        finally:
            app_mod.store = old_store
    print("PASS: /v1/usage/history daily aggregation & caller isolation")


if __name__ == "__main__":
    test_idempotency_key_video_and_image_isolation_and_retry_after_cancel()
    test_batch_tasks_and_mcp_status()
    test_usage_history_caller_isolation()
    print("ALL ROUND 3 API FEATURE TESTS PASSED")
