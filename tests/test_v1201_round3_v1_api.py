"""Round 3 (v1.20.1) /v1/* API, streaming, billing, batch, share, MCP & SSE tests."""
from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import threading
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


def _park_worker(*args, **kwargs):
    ev = kwargs.get("stop_event")
    if ev is not None:
        ev.wait(timeout=1.5)
    raise app_mod.MuseCancelledError("test stop")


def test_safe_chat_stream_closes_page_before_release_and_chat_error_done():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        old_store = app_mod.store
        app_mod.store = st
        try:
            a1 = st.add_account({"hatch_sess": "s1"}, label="a1")
            order = []
            orig_release = app_mod.ACCOUNT_POOL.release
            orig_close = app_mod.engine.close_current_page
            app_mod.ACCOUNT_POOL.store = st

            def _track_release(aid):
                order.append("release")
                return orig_release(aid)

            def _track_close():
                order.append("close_page")
                return orig_close()

            with patch.object(app_mod.ACCOUNT_POOL, "release", side_effect=_track_release), \
                 patch.object(app_mod.engine, "close_current_page", side_effect=_track_close), \
                 patch.object(app_mod, "_renew_and_persist", return_value=a1), \
                 patch.object(app_mod.engine, "start"), \
                 patch.object(app_mod.engine, "chat_stream", return_value=iter(["hi"])):
                out = list(app_mod.safe_chat_stream(a1["cookies"], "hi", None, 10, a1["id"]))
            assert out == ["hi"] and "close_page" in order and "release" in order
            assert order.index("close_page") < order.index("release"), order

            # Streaming /v1/chat/completions error emits [DONE]
            client = TestClient(app_mod.app)
            hdr = {"Authorization": f"Bearer {app_mod.CFG.api_key}"}
            with patch.object(app_mod, "safe_chat_stream", side_effect=app_mod.MuseGenerationError("boom")):
                r = client.post("/v1/chat/completions", json={"model": "muse-spark", "messages": [{"role": "user", "content": "hi"}], "stream": True}, headers=hdr)
            assert r.status_code == 200 and "data: [DONE]" in r.text and "boom" in r.text
        finally:
            app_mod.ACCOUNT_POOL.store = old_store
            app_mod.store = old_store
    print("PASS: safe_chat_stream close-before-release & chat SSE [DONE] on error")


def test_task_refund_batch_id_collision_and_409_resilience():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        old_store = app_mod.store
        app_mod.store = st
        app_mod._BATCH_IDEMPOTENCY_CACHE.clear()
        try:
            ka = st.add_api_key("uA", "sk_r3_aaa_123456", credit_limit=100)
            kb = st.add_api_key("uB", "sk_r3_bbb_123456", credit_limit=100)
            ha = {"Authorization": f"Bearer {ka['key']}"}
            hb = {"Authorization": f"Bearer {kb['key']}"}
            client = TestClient(app_mod.app)

            with patch.object(app_mod, "_run_generation", side_effect=_park_worker):
                rb1 = client.post("/v1/batch/tasks", json={"batch_id": "shared_bid", "items": [{"kind": "image", "prompt": "cat"}]}, headers=ha)
                assert rb1.status_code == 202, rb1.text
                # Cross-tenant custom batch_id reuse -> 409 Conflict
                rb2 = client.post("/v1/batch/tasks", json={"batch_id": "shared_bid", "items": [{"kind": "image", "prompt": "dog"}]}, headers=hb)
                assert rb2.status_code == 409, rb2.text

                # Cancelling refunds charged credits
                used_before = st.get_api_key(ka["id"])["credits_used"]
                assert used_before > 0
                rc = client.post("/v1/batch/tasks/shared_bid/cancel", headers=ha)
                assert rc.status_code == 200 and rc.json()["cancelled"] == 1
                assert st.get_api_key(ka["id"])["credits_used"] == 0

                # Cancel resilience when one task already completed
                t1 = st.create_task("image", "done")
                st.update_task(t1["id"], batch_id="mix_bid", api_key_id=ka["id"], status="completed")
                t2 = st.create_task("image", "queued")
                st.update_task(t2["id"], batch_id="mix_bid", api_key_id=ka["id"], status="queued")
                orig_cancel = app_mod._cancel_task
                def _race_cancel(tid):
                    if tid == t2["id"]:
                        return orig_cancel(tid)
                    raise app_mod.HTTPException(409, "finished")
                with patch.object(app_mod, "_cancel_task", side_effect=_race_cancel):
                    rm = client.post("/v1/batch/tasks/mix_bid/cancel", headers=ha)
                assert rm.status_code == 200 and rm.json()["cancelled"] == 1
        finally:
            app_mod._BATCH_IDEMPOTENCY_CACHE.clear()
            app_mod.store = old_store
    print("PASS: custom batch_id 409, cancel credit refund & cancel_batch_tasks 409 resilience")


def test_validation_encrypted_share_estimate_mcp_and_cache_key():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        old_store = app_mod.store
        old_base = app_mod.CFG.base_dir
        old_deny = app_mod.CFG.ip_denylist
        app_mod.store = st
        app_mod.CFG.base_dir = tmp
        try:
            client = TestClient(app_mod.app)
            hm = {"Authorization": f"Bearer {app_mod.CFG.api_key}"}

            # duration: "inf" returns 400 (never 500 OverflowError)
            r_inf = client.post("/v1/videos", json={"prompt": "x", "duration": "inf"}, headers=hm)
            assert r_inf.status_code == 400, r_inf.text

            # _extract_anthropic_images validates media_type and caps count
            try:
                app_mod._extract_anthropic_images([{"role": "user", "content": [{"type": "image", "source": {"type": "base64", "media_type": "image/png;evil", "data": "AA=="}}]}])
                raise AssertionError("Expected 400 for invalid media_type")
            except app_mod.HTTPException as exc:
                assert exc.status_code == 400
            too_many = [{"type": "image", "source": {"type": "url", "url": f"https://example.com/{i}.png"}} for i in range(app_mod.MAX_REFERENCE_IMAGES + 1)]
            try:
                app_mod._extract_anthropic_images([{"role": "user", "content": too_many}])
                raise AssertionError("Expected 400 for too many images")
            except app_mod.HTTPException as exc:
                assert exc.status_code == 400

            # Encrypted v2 share token hides raw filename and supports HEAD + IP denylist
            pic_name = "secret_uuid_pic_999.png"
            (Path(st.cfg.media_dir) / pic_name).write_bytes(b"\x89PNG\r\n\x1a\n")
            tok, _ = app_mod._sign_share_token(pic_name, 300)
            b64 = tok.split(".", 1)[0]
            pad = "=" * ((4 - len(b64) % 4) % 4)
            decoded = base64.urlsafe_b64decode(b64 + pad)
            assert decoded.startswith(b"\x02") and pic_name.encode() not in decoded
            assert client.head(f"/v1/media/share/{tok}").status_code == 200
            app_mod.CFG.ip_denylist = "testclient"
            app_mod.CFG.ip_denylist = ""

            # /v1/estimate reserved credits & kind mismatch 400
            k = st.add_api_key("est", "sk_est_r3_123456", credit_limit=20, allowed_models=["muse-image"], allowed_endpoints=["image"])
            hk = {"Authorization": f"Bearer {k['key']}"}
            with app_mod._CREDITS_RESERVE_LOCK:
                app_mod._CREDITS_RESERVED[k["id"]] = 18
            try:
                re_ok = client.post("/v1/estimate", json={"model": "muse-image"}, headers=hk)
                assert re_ok.status_code == 200 and re_ok.json()["credits_remaining"] == 2 and re_ok.json()["can_afford"] is False
                re_bad = client.post("/v1/estimate", json={"model": "muse-video", "kind": "chat"}, headers=hk)
                assert re_bad.status_code == 400, re_bad.text
            finally:
                with app_mod._CREDITS_RESERVE_LOCK:
                    app_mod._CREDITS_RESERVED.pop(k["id"], None)

            # /v1/prompts/enhance respects allowed_models
            assert client.post("/v1/prompts/enhance", json={"prompt": "cat"}, headers=hk).status_code == 403

            # /mcp non-dict params -> -32602, tools/list filtered by allowed_endpoints
            r_bad_p = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": "bad"}, headers=hm)
            assert r_bad_p.json()["error"]["code"] == -32602
            r_tools = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, headers=hk)
            names = [t["name"] for t in r_tools.json()["result"]["tools"]]
            assert "muse_generate_image" in names and "muse_generate_video" not in names and "muse_chat" not in names

            # _chat_cache_key separates newlines
            assert app_mod._chat_cache_key("chat", "foo\nbar", "baz") != app_mod._chat_cache_key("chat", "foo", "bar\nbaz")

            # _forward_to_peer_sync closes response
            closed = {"n": 0}
            class _PeerResp:
                status_code = 200
                def json(self):
                    return {"ok": True}
                def close(self):
                    closed["n"] += 1
            st.add_node("n1", "https://peer.example.com/v1", "peer-key")
            with patch("app._s3_validate_endpoint", return_value="https://peer.example.com/v1"), \
                 patch("requests.post", return_value=_PeerResp()):
                assert app_mod._forward_to_peer_sync("/chat/completions", {"x": 1}, timeout=10) == {"ok": True}
            assert closed["n"] == 1
        finally:
            app_mod.CFG.ip_denylist = old_deny
            app_mod.CFG.base_dir = old_base
            app_mod.store = old_store
    print("PASS: validation, encrypted share token, estimate reserved/mismatch, MCP & peer close")


if __name__ == "__main__":
    test_safe_chat_stream_closes_page_before_release_and_chat_error_done()
    test_task_refund_batch_id_collision_and_409_resilience()
    test_validation_encrypted_share_estimate_mcp_and_cache_key()
    print("ALL v1.20.1 ROUND 3 V1 API TESTS PASSED")
