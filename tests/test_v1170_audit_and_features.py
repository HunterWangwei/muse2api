"""Round 1 full-site audit regression tests and v1.17 candidate feature tests."""
from __future__ import annotations

import asyncio
import datetime as _dt
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
HOME = tempfile.TemporaryDirectory(prefix="muse-v1170-test-")
os.environ.update(
    MUSE2API_HOME=HOME.name,
    MUSE2API_PROFILE_ROOT=HOME.name,
    MUSE2API_KEY="admin-master-secret-key",
    MUSE2API_VIEWER_KEY="viewer-readonly-secret",
    MUSE2API_AUTO_UPDATE="0",
)

import app  # noqa: E402
import cdp  # noqa: E402
import store as store_mod  # noqa: E402
import thumbnails  # noqa: E402


class Round1AuditAndFeaturesTests(unittest.TestCase):
    def setUp(self):
        app.store.accounts = []
        app.store.api_keys = []
        app.store.tasks = {}
        app.store.webhook = {}
        app.store.s3 = {}
        app.store.nodes = []
        app.store.templates = []
        app.store.analytics = {}
        app.CFG.ip_allowlist = ""
        app.CFG.ip_denylist = ""
        with app._AUTH_FAIL_LOCK:
            app._AUTH_FAIL_BUCKETS.clear()
        with app._API_KEY_RPM_LOCK:
            app._API_KEY_RPM_BUCKETS.clear()
        with app._EVENT_BUS_LOCK:
            app._EVENT_SUBSCRIBERS.clear()
        with app._TASK_STOP_LOCK:
            app._TASK_STOP_EVENTS.clear()

    def _headers(self, key: str = "admin-master-secret-key") -> dict[str, str]:
        return {"Authorization": f"Bearer {key}"}

    # ---------- Security & Validation ----------
    def test_admin_enforces_global_ip_denylist_and_allowlist(self):
        client = TestClient(app.app)
        app.CFG.ip_denylist = "testclient,127.0.0.1"
        r = client.get("/admin/status", headers=self._headers())
        # testclient host is not an IP literal; verify via explicit CIDR on _enforce_ip_access mock
        app.CFG.ip_denylist = "198.51.100.0/24"
        with patch.object(app, "_client_ip", return_value="198.51.100.42"):
            with self.assertRaises(HTTPException) as cm1:
                app.auth(None, authorization="Bearer admin-master-secret-key", x_api_key=None)
            self.assertEqual(cm1.exception.status_code, 403)
            with self.assertRaises(HTTPException) as cm2:
                app.auth_readonly(None, authorization="Bearer viewer-readonly-secret", x_api_key=None)
            self.assertEqual(cm2.exception.status_code, 403)
        app.CFG.ip_denylist = ""
        app.CFG.ip_allowlist = "10.0.0.0/8"
        with patch.object(app, "_client_ip", return_value="203.0.113.10"):
            with self.assertRaises(HTTPException) as cm3:
                app.auth(None, authorization="Bearer admin-master-secret-key", x_api_key=None)
            self.assertEqual(cm3.exception.status_code, 403)
        self.assertEqual(r.status_code, 200)

    def test_s3_bucket_region_and_public_url_validation(self):
        client = TestClient(app.app)
        bad_bucket = client.put("/admin/storage/s3", headers=self._headers(),
                                json={"enabled": True, "bucket": "evil@169.254.169.254/#", "region": "us-east-1"})
        self.assertEqual(bad_bucket.status_code, 400)
        bad_region = client.put("/admin/storage/s3", headers=self._headers(),
                                json={"enabled": True, "bucket": "valid-bucket", "region": "us-east-1?x=1"})
        self.assertEqual(bad_region.status_code, 400)
        bad_pub = client.put("/admin/storage/s3", headers=self._headers(),
                             json={"enabled": True, "bucket": "valid-bucket", "region": "auto",
                                   "public_url_base": "javascript:alert(1)"})
        self.assertEqual(bad_pub.status_code, 400)
        with self.assertRaises(HTTPException):
            app._s3_sigv4_put({"bucket": "bad@host", "region": "auto", "access_key": "a", "secret_key": "b"},
                              "k.png", b"x", "image/png")

    def test_parse_nonneg_int_rejects_bool(self):
        with self.assertRaises(HTTPException) as cm:
            app._parse_nonneg_int(True, "credit_limit")
        self.assertEqual(cm.exception.status_code, 400)

    def test_patch_template_and_node_whitelist_payload(self):
        tpl = app.store.add_template("t1", "chat", "hello")
        node = app.store.add_node("n1", "https://example.com/v1", "m2a_secret")
        client = TestClient(app.app)
        r1 = client.patch(f"/admin/templates/{tpl['id']}", headers=self._headers(),
                          json={"name": "t1-new", "tid": "collision", "self": "bad"})
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json()["template"]["name"], "t1-new")
        r2 = client.patch(f"/admin/nodes/{node['id']}", headers=self._headers(),
                          json={"name": "n1-new", "nid": "collision", "self": "bad"})
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json()["node"]["name"], "n1-new")

    # ---------- Billing, Subkey & Core Runtime Fixes ----------
    def test_store_deleted_subkey_fails_closed(self):
        ok_c, msg_c = app.store.consume_api_key_credits("key_missing", 5)
        self.assertFalse(ok_c)
        self.assertTrue(msg_c)
        ok_q, msg_q = app.store.consume_api_key_quota("key_missing")
        self.assertFalse(ok_q)
        self.assertTrue(msg_q)
        ok_t, _ = app.store.touch_api_key("key_missing")
        self.assertFalse(ok_t)

    def test_enhance_prompt_sync_uses_allowed_accounts_kwarg(self):
        app.store.add_account({"hatch_sess": "s1"}, label="a1")
        acc_id = app.store.accounts[0]["id"]
        seen_kwargs = {}

        def fake_stream(cookies, prompt, expires, timeout, **kw):
            seen_kwargs.update(kw)
            yield "enhanced prompt"

        with patch.object(app, "safe_chat_stream", side_effect=fake_stream):
            out = app._enhance_prompt_sync("cat", "image", allowed_ids={acc_id})
        self.assertEqual(out, "enhanced prompt")
        self.assertEqual(seen_kwargs.get("allowed_accounts"), {acc_id})
        self.assertNotIn("allowed_ids", seen_kwargs)

    def test_create_image_task_idempotent_retry_does_not_double_charge(self):
        key_rec = app.store.add_api_key("sub", "m2a_sub_idem_test", credit_limit=100)
        principal = {**key_rec, "is_master": False}
        req = app.ImageRequest(prompt="test cat", model="muse-image-2.0")
        ev = threading.Event()

        def fake_gen(*args, **kwargs):
            ev.wait(timeout=2.0)
            return {"filename": "x.png", "path": os.path.join(app.CFG.media_dir, "x.png"), "size": 10, "kind": "image"}, "a1"

        with patch.object(app, "_run_generation", side_effect=fake_gen), \
             patch.object(app, "_maybe_sync_media_to_s3", return_value=""):
            r1 = app.create_image_task(req, idempotency_key="idem-1", principal=principal)
            r2 = app.create_image_task(req, idempotency_key="idem-1", principal=principal)
            ev.set()
        self.assertEqual(r1.status_code, 202)
        self.assertEqual(r2.status_code, 202)
        self.assertEqual(json.loads(r1.body)["id"], json.loads(r2.body)["id"])
        updated = app.store.get_api_key(key_rec["id"])
        self.assertEqual(updated["credits_used"], 5)

    def test_create_video_cooldown_and_validation_do_not_charge_credits(self):
        key_rec = app.store.add_api_key("sub-vid", "m2a_sub_vid_test", credit_limit=100)
        principal = {**key_rec, "is_master": False}
        a = app.store.add_account({"hatch_sess": "s1"}, label="a1")
        app.store.mark_video_cooldown(a["id"], "quota exhausted", mode="quota")
        with self.assertRaises(HTTPException) as cm:
            asyncio.run(app.create_video(app.VideoRequest(prompt="hello"), principal=principal))
        self.assertEqual(cm.exception.status_code, 503)
        self.assertEqual(app.store.get_api_key(key_rec["id"])["credits_used"], 0)

    def test_cdp_js_undefined_returns_none_and_closed_raises(self):
        obj = object.__new__(cdp.CDP)
        obj._lock = threading.Lock()
        obj._id = 0
        obj.closed = False
        obj.timeout = 5.0
        obj.send = lambda *a, **kw: {"result": {"result": {"type": "undefined"}}}
        self.assertIsNone(obj.js("void 0"))
        obj.closed = True
        with self.assertRaises(cdp.CDPConnectionClosed):
            cdp.CDP.send(obj, "Runtime.evaluate", {})

    def test_thumbnails_preserves_file_not_found(self):
        with self.assertRaises(FileNotFoundError):
            thumbnails.video_thumbnail(HOME.name, HOME.name, "does_not_exist.mp4")

    def test_backup_import_guards(self):
        app.store.add_account({"hatch_sess": "keep"}, label="existing")
        with self.assertRaises(ValueError):
            app.store.import_backup({"format": "muse2api-backup-v1", "accounts": []}, mode="replace")
        counts = app.store.import_backup({
            "format": "muse2api-backup-v1",
            "include_secrets": False,
            "accounts": [{"id": "new_empty", "label": "empty", "cookies": {}}],
        }, mode="merge")
        self.assertEqual(counts["accounts"], 0)
        self.assertIsNone(app.store.get_account("new_empty"))

    def test_weekly_reset_today_uses_end_of_day(self):
        today_label = _dt.datetime.now().strftime("%b %d, %Y")
        ts = app.store._weekly_reset_ts({"quota": {"weekly_reset": today_label}})
        self.assertGreater(ts, int(time.time()) - 1)

    def test_batch_delete_and_dedupe_skip_busy_accounts(self):
        a1 = app.store.add_account({"hatch_sess": "same_sess"}, label="a1")
        a2 = app.store.add_account({"hatch_sess": "same_sess"}, label="a2")
        app.store.update_account(a1["id"], enabled=False)
        app.store.update_account(a2["id"], enabled=False)
        with app.ACCOUNT_POOL.cond:
            app.ACCOUNT_POOL.busy_accounts.add(a1["id"])
        try:
            res = app.delete_disabled_accounts({}, _=True)
            self.assertEqual(res["deleted"], 1)
            self.assertEqual(res["skipped_busy"], 1)
            self.assertIsNotNone(app.store.get_account(a1["id"]))
            self.assertIsNone(app.store.get_account(a2["id"]))
        finally:
            with app.ACCOUNT_POOL.cond:
                app.ACCOUNT_POOL.busy_accounts.discard(a1["id"])

    def test_pick_account_preferred_respects_circuit_and_returns_copy(self):
        a1 = app.store.add_account({"hatch_sess": "s1"}, label="a1")
        a2 = app.store.add_account({"hatch_sess": "s2"}, label="a2")
        app.store.accounts[0]["circuit_open_until"] = int(time.time()) + 300
        picked = app.store.pick_account(preferred_id=a1["id"], rotate=False)
        self.assertEqual(picked["id"], a2["id"])
        picked["label"] = "mutated"
        self.assertEqual(app.store.get_account(a2["id"])["label"], "a2")

    # ---------- New Features (v1.17 candidate) ----------
    def test_feature1_task_sse_events_terminal_snapshot_and_isolation(self):
        t = app.store.create_task("video", "sunset")
        app.store.update_task(t["id"], status="completed", progress=100, url="/v1/media/out.mp4", api_key_id="k_owner")
        client = TestClient(app.app)
        r = client.get(f"/v1/videos/{t['id']}/events", headers=self._headers())
        self.assertEqual(r.status_code, 200)
        self.assertIn("event: completed", r.text)
        self.assertIn("/v1/media/out.mp4", r.text)

        app.store.add_api_key("other", "m2a_other_key_123456")
        r_forbid = client.get(f"/v1/videos/{t['id']}/events", headers=self._headers("m2a_other_key_123456"))
        self.assertEqual(r_forbid.status_code, 403)

    def test_feature2_template_variables_render_and_mcp_v23(self):
        tpl = app.store.add_template("hero", "image", "Photo of {{subject}}, {{style|cinematic}}, {{mood}}")
        vars_found = store_mod.extract_template_vars(tpl["prompt"])
        self.assertEqual([v["name"] for v in vars_found], ["subject", "style", "mood"])
        client = TestClient(app.app)
        r = client.post(f"/v1/templates/{tpl['id']}/render", headers=self._headers(),
                        json={"variables": {"subject": "shiba"}})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["prompt"], "Photo of shiba, cinematic, {{mood}}")
        self.assertEqual(body["missing_variables"], ["mood"])

        mcp_disc = client.get("/mcp").json()
        self.assertIn("muse_render_template", mcp_disc["tools"])
        mcp_call = client.post("/mcp", headers=self._headers(), json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "muse_render_template",
                       "arguments": {"template_id": tpl["id"], "variables": {"subject": "cat", "mood": "calm"}}},
        })
        self.assertEqual(mcp_call.status_code, 200)
        inner = json.loads(mcp_call.json()["result"]["content"][0]["text"])
        self.assertEqual(inner["prompt"], "Photo of cat, cinematic, calm")
        self.assertEqual(inner["missing_variables"], [])

    def test_feature3_subkey_default_callback_and_webhook_quiet_hours(self):
        client = TestClient(app.app)
        with patch.object(app, "_validate_webhook_url", side_effect=lambda u: u):
            rk = client.post("/admin/apikeys", headers=self._headers(), json={
                "name": "cb-key",
                "default_callback_url": "https://example.com/hook",
            })
            self.assertEqual(rk.status_code, 200, rk.text)
            self.assertEqual(rk.json()["api_key"]["default_callback_url"], "https://example.com/hook")

            rw = client.put("/admin/webhook", headers=self._headers(), json={
                "enabled": True,
                "url": "https://example.com/wh",
                "format": "generic",
                "quiet_hours_enabled": True,
                "quiet_start": "23:00",
                "quiet_end": "08:00",
                "quiet_allow_critical": True,
            })
        self.assertEqual(rw.status_code, 200, rw.text)
        wh = rw.json()["webhook"]
        self.assertTrue(wh["quiet_hours_enabled"])
        t_2330 = time.mktime((2026, 12, 29, 23, 30, 0, 0, 0, -1))
        t_1200 = time.mktime((2026, 12, 29, 12, 0, 0, 0, 0, -1))
        self.assertTrue(app._in_quiet_hours(wh, t_2330))
        self.assertFalse(app._in_quiet_hours(wh, t_1200))
        with patch.object(app, "_in_quiet_hours", return_value=True), \
             patch.object(app.threading, "Thread") as th:
            app._emit_webhook("task_completed", {"task_id": "t1"})
            th.assert_not_called()
            app._emit_webhook("account_error", {"account": "a1"})
            th.assert_called_once()

    def test_feature4_analytics_percentiles_and_failure_reasons(self):
        for ms in (100, 200, 300, 400, 1000):
            app.store.record_usage_event("chat", "muse-spark", None, "a1", True, latency_ms=ms)
        app.store.record_usage_event("video", "muse-video", None, "a1", False, latency_ms=500, error_category="quota_exhausted")
        app.store.record_usage_event("image", "muse-image", None, "a1", False, latency_ms=400, error_category="proxy_error")
        an = app.store.get_analytics(days=7)
        self.assertGreaterEqual(an["totals"]["p50_ms"], 300)
        self.assertGreaterEqual(an["totals"]["p95_ms"], 800)
        self.assertEqual(an["failure_reasons"]["quota_exhausted"], 1)
        self.assertEqual(an["failure_reasons"]["proxy_error"], 1)

        client = TestClient(app.app)
        metrics = client.get("/metrics", headers=self._headers()).text
        self.assertIn('muse2api_failures_by_reason_total{reason="quota_exhausted"} 1', metrics)
        summary = client.get("/admin/summary", headers=self._headers()).json()
        self.assertEqual(summary["failure_reasons_24h"]["quota_exhausted"], 1)

    # ---------- Round 2 Audit Regressions ----------
    def test_round2_task_sse_separate_cap_and_503(self):
        t = app.store.create_task("video", "cap-test")
        app.store.update_task(t["id"], status="queued", progress=0)
        dummy_loop = object()
        with app._EVENT_BUS_LOCK:
            app._TASK_EVENT_SUBSCRIBERS.clear()
            app._TASK_EVENT_SUB_COUNT = 0
            for i in range(40):
                app._TASK_EVENT_SUBSCRIBERS.setdefault(f"t_cap_{i}", set()).add((dummy_loop, object(), f"owner_{i}"))
            app._TASK_EVENT_SUB_COUNT = 40
        try:
            client = TestClient(app.app)
            r_task = client.get(f"/v1/videos/{t['id']}/events", headers=self._headers())
            self.assertEqual(r_task.status_code, 503)
            # Admin SSE cap must remain completely unaffected by task SSE saturation
            self.assertEqual(len(app._EVENT_SUBSCRIBERS), 0)
        finally:
            with app._EVENT_BUS_LOCK:
                app._TASK_EVENT_SUBSCRIBERS.clear()
                app._TASK_EVENT_SUB_COUNT = 0

    def test_round2_batch_apikeys_default_callback_url(self):
        client = TestClient(app.app)
        with patch.object(app, "_validate_webhook_url", side_effect=lambda u: u):
            r = client.post("/admin/apikeys/batch", headers=self._headers(), json={
                "prefix": "batch",
                "count": 2,
                "default_callback_url": "https://example.com/cb",
            })
        self.assertEqual(r.status_code, 200, r.text)
        keys = r.json()["api_keys"]
        self.assertEqual(len(keys), 2)
        self.assertTrue(all(k["default_callback_url"] == "https://example.com/cb" for k in keys))

    def test_round2_add_update_template_include_variables(self):
        created = app.store.add_template("vtpl", "image", "draw {{object}} in {{style|anime}}")
        self.assertEqual([v["name"] for v in created["variables"]], ["object", "style"])
        updated = app.store.update_template(created["id"], prompt="draw {{subject}}")
        self.assertEqual([v["name"] for v in updated["variables"]], ["subject"])

    def test_round2_backup_import_rejects_invalid_quiet_hours(self):
        client = TestClient(app.app)
        r = client.post("/admin/backup/import", headers=self._headers(), json={
            "format": "muse2api-backup-v1",
            "webhook": {"enabled": False, "quiet_start": "25:99"},
        })
        self.assertEqual(r.status_code, 400)

    def test_round2_images_and_stream_chat_credit_ordering(self):
        key_rec = app.store.add_api_key("zero", "m2a_zero_credit_key", credit_limit=1)
        principal = {**key_rec, "is_master": False}
        # images_generations with no accounts must fail 400 WITHOUT charging credits
        with self.assertRaises(HTTPException) as cm_img:
            asyncio.run(app.images_generations(app.ImageRequest(prompt="hi"), principal=principal))
        self.assertEqual(cm_img.exception.status_code, 400)
        self.assertEqual(app.store.get_api_key(key_rec["id"])["credits_used"], 0)

        # Streaming chat with exhausted credits must return HTTP 429 (not HTTP 200 + SSE error)
        app.store.add_account({"hatch_sess": "s1"}, label="a1")
        app.store.consume_api_key_credits(key_rec["id"], 1)  # now 1/1 used
        client = TestClient(app.app)
        r_stream = client.post("/v1/chat/completions", headers=self._headers("m2a_zero_credit_key"),
                               json={"model": "muse-spark", "stream": True,
                                     "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(r_stream.status_code, 429)


if __name__ == "__main__":
    unittest.main(verbosity=2)
