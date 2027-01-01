"""Round 2 (v1.20.0) Batch API v2, MCP v2.5 & task callback retry/HMAC tests."""
from __future__ import annotations

import hashlib
import hmac
import os
import sys
import tempfile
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


def _park_worker(*args, **kwargs):
    ev = kwargs.get("stop_event")
    if ev is not None:
        ev.wait(timeout=1.5)
    raise app_mod.MuseCancelledError("test stop")


def test_batch_api_v2_bool_idempotency_list_and_mcp():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        old_store = app_mod.store
        app_mod.store = st
        app_mod._BATCH_IDEMPOTENCY_CACHE.clear()
        try:
            ka = st.add_api_key("batchA", "sk_b2_aaa_123456", credit_limit=100)
            kb = st.add_api_key("batchB", "sk_b2_bbb_123456", credit_limit=100)
            ha = {"Authorization": f"Bearer {ka['key']}"}
            hb = {"Authorization": f"Bearer {kb['key']}"}
            hm = {"Authorization": f"Bearer {app_mod.CFG.api_key}"}
            client = TestClient(app_mod.app)

            # Boolean rejection on n and duration
            assert client.post("/v1/batch/tasks", json={"items": [{"kind": "image", "prompt": "cat", "n": True}]}, headers=ha).status_code == 422
            assert client.post("/v1/batch/tasks", json={"items": [{"kind": "video", "prompt": "dog", "duration": True}]}, headers=ha).status_code == 422

            payload = {"items": [{"kind": "image", "prompt": "red apple"}, {"kind": "video", "prompt": "blue sky", "duration": 5}]}
            with patch.object(app_mod, "_run_generation", side_effect=_park_worker):
                r1 = client.post("/v1/batch/tasks", json=payload, headers={**ha, "Idempotency-Key": "batch-idem-1"})
                assert r1.status_code == 202, r1.text
                bid1 = r1.json()["batch_id"]
                used1 = st.get_api_key(ka["id"])["credits_used"]

                # Replay returns same batch_id with X-Idempotency-Replayed: true and zero extra charge
                r2 = client.post("/v1/batch/tasks", json=payload, headers={**ha, "Idempotency-Key": "batch-idem-1"})
                assert r2.status_code == 202 and r2.headers.get("x-idempotency-replayed") == "true"
                assert r2.json()["batch_id"] == bid1
                assert st.get_api_key(ka["id"])["credits_used"] == used1

                # Different payload with same Idempotency-Key -> 409 Conflict
                diff = {"items": [{"kind": "image", "prompt": "green pear"}]}
                r_conf = client.post("/v1/batch/tasks", json=diff, headers={**ha, "Idempotency-Key": "batch-idem-1"})
                assert r_conf.status_code == 409, r_conf.text

                # List batches caller isolation
                la = client.get("/v1/batch/tasks", headers=ha)
                assert la.status_code == 200 and len(la.json()["data"]) == 1 and la.json()["data"][0]["batch_id"] == bid1
                lb = client.get("/v1/batch/tasks", headers=hb)
                assert lb.status_code == 200 and lb.json()["data"] == []

                # Admin batch overview includes owner key name
                adm = client.get("/admin/batches", headers=hm)
                assert adm.status_code == 200 and adm.json()["total"] == 1
                assert adm.json()["batches"][0]["key_name"] == "batchA"

                # MCP v2.5 muse_list_batches (13 tools total)
                disc = client.get("/mcp").json()
                assert len(disc["tools"]) == 13 and "muse_list_batches" in disc["tools"], disc["tools"]
                rm = client.post(
                    "/mcp",
                    json={"jsonrpc": "2.0", "id": 12, "method": "tools/call",
                          "params": {"name": "muse_list_batches", "arguments": {"limit": 5}}},
                    headers=ha,
                )
                assert rm.status_code == 200 and not rm.json()["result"].get("isError")
                assert bid1 in rm.json()["result"]["content"][0]["text"]

                for t in st.list_tasks(50):
                    if t.get("status") in ("queued", "processing"):
                        app_mod._cancel_task(t["id"])
        finally:
            app_mod._BATCH_IDEMPOTENCY_CACHE.clear()
            app_mod.store = old_store
    print("PASS: Batch API v2 bool guard, idempotency replay/409, listing, admin overview & MCP v2.5")


def test_task_callback_retry_hmac_and_delivery_recording():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        old_store = app_mod.store
        app_mod.store = st
        with app_mod._WEBHOOK_DELIVERIES_LOCK:
            app_mod._WEBHOOK_DELIVERIES.clear()
        try:
            secret = "cb-hmac-secret-999"
            st.save_webhook({"enabled": True, "url": "https://hooks.example.com/wh", "secret": secret})
            calls = []

            class _Resp:
                def __init__(self, code):
                    self.status_code = code
                def __enter__(self):
                    return self
                def __exit__(self, *a):
                    return False

            def _fake_post(url, data=None, timeout=None, allow_redirects=None, headers=None):
                calls.append({"url": url, "data": data, "headers": headers, "allow_redirects": allow_redirects})
                return _Resp(502 if len(calls) == 1 else 200)

            payload = {"task_id": "t_cb_1", "kind": "video", "status": "completed", "url": "/v1/media/v.mp4"}
            with patch("app._validate_webhook_url", return_value="https://cb.example.com/done"), \
                 patch("requests.post", side_effect=_fake_post), \
                 patch("time.sleep"):
                ok = app_mod._send_task_callback_sync("https://cb.example.com/done", payload)
            assert ok is True and len(calls) == 2, calls
            assert calls[0]["allow_redirects"] is False
            expected_sig = "sha256=" + hmac.new(secret.encode("utf-8"), calls[0]["data"], hashlib.sha256).hexdigest()
            assert calls[0]["headers"].get("X-Muse2api-Signature") == expected_sig

            with app_mod._WEBHOOK_DELIVERIES_LOCK:
                dels = list(app_mod._WEBHOOK_DELIVERIES)
            assert len(dels) == 1 and dels[0]["event"] == "task_callback" and dels[0]["ok"] is True and dels[0]["replayable"] is True
        finally:
            with app_mod._WEBHOOK_DELIVERIES_LOCK:
                app_mod._WEBHOOK_DELIVERIES.clear()
            app_mod.store = old_store
    print("PASS: task callback retry (502->200), HMAC-SHA256 signature & delivery recording")


if __name__ == "__main__":
    test_batch_api_v2_bool_idempotency_list_and_mcp()
    test_task_callback_retry_hmac_and_delivery_recording()
    print("ALL v1.20.0 ROUND 2 TESTS PASSED")
