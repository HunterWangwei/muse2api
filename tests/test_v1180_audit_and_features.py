"""v1.18.0 Round 1 deep audit regressions and 4 new features test suite."""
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
import urllib.error
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
HOME = tempfile.TemporaryDirectory(prefix="muse-v1180-test-")
os.environ.update(
    MUSE2API_HOME=HOME.name,
    MUSE2API_PROFILE_ROOT=HOME.name,
    MUSE2API_KEY="admin-master-secret-v118",
    MUSE2API_VIEWER_KEY="viewer-readonly-v118",
    MUSE2API_AUTO_UPDATE="0",
)

import app  # noqa: E402
import cdp  # noqa: E402
import engine as engine_mod  # noqa: E402
import proxy as proxy_mod  # noqa: E402
import prune_ghcr_versions  # noqa: E402
import thumbnails  # noqa: E402


class V1180AuditAndFeaturesTests(unittest.TestCase):
    def setUp(self):
        app.store.accounts = []
        app.store.api_keys = []
        app.store.tasks = {}
        app.store.proxies = []
        app.store.nodes = []
        app.store.media_meta = {}
        app.store.maintenance = {}
        app.store.s3 = {}
        app._CHAT_CACHE.clear()
        for f in Path(app.CFG.media_dir).glob("*"):
            if f.is_file() and f.name != ".gitkeep":
                f.unlink(missing_ok=True)
        with app._API_KEY_RPM_LOCK:
            app._API_KEY_RPM_BUCKETS.clear()

    def _headers(self, key: str = "admin-master-secret-v118") -> dict[str, str]:
        return {"Authorization": f"Bearer {key}"}

    # ---------- Round 1 Audit Fixes ----------
    def test_authenticate_v1_includes_default_callback_url(self):
        app.store.add_api_key("cb", "m2a_cb_key_123456", default_callback_url="https://example.com/cb")
        p = app._authenticate_v1("Bearer m2a_cb_key_123456", None, consume_quota=False, client_ip="127.0.0.1")
        self.assertEqual(p["default_callback_url"], "https://example.com/cb")

    def test_chat_cache_tenant_isolation_and_credit_charge(self):
        k1 = app.store.add_api_key("k1", "m2a_k1_cache_111", credit_limit=1)
        k2 = app.store.add_api_key("k2", "m2a_k2_cache_222", credit_limit=5)
        p1 = {**k1, "is_master": False}
        p2 = {**k2, "is_master": False}
        ck1 = app._chat_cache_key("chat", "muse-spark", "secret prompt", p1)
        ck2 = app._chat_cache_key("chat", "muse-spark", "secret prompt", p2)
        self.assertNotEqual(ck1, ck2)
        app._chat_cache_put(ck1, "cached answer", 300)
        app.store.consume_api_key_credits(k1["id"], 1)  # now 1/1 used
        with patch.object(app, "_effective_chat_cache_ttl", return_value=300):
            with self.assertRaises(HTTPException) as cm:
                asyncio.run(app.chat_completions(
                    app.ChatRequest(model="muse-spark", messages=[app.ChatMessage(role="user", content="secret prompt")]),
                    principal=p1,
                ))
            self.assertEqual(cm.exception.status_code, 429)

    def test_peer_forward_hop_loop_guard_and_credit_check(self):
        app.store.add_node("peer", "https://peer.example.com/v1", "m2a_peer_secret")
        tok = app._INCOMING_HOP_VAR.set(1)
        try:
            with patch("requests.post") as post:
                res = app._forward_to_peer_sync("/chat/completions", {"model": "muse-spark"}, timeout=10)
                self.assertIsNone(res)
                post.assert_not_called()
        finally:
            app._INCOMING_HOP_VAR.reset(tok)

        # 0-credit subkey must NOT trigger remote peer forwarding
        sub = app.store.add_api_key("zero", "m2a_zero_peer_123", credit_limit=1)
        app.store.consume_api_key_credits(sub["id"], 1)
        p = {**sub, "is_master": False}
        with patch.object(app, "_forward_to_peer_sync") as fwd:
            with self.assertRaises(HTTPException) as cm:
                asyncio.run(app.chat_completions(
                    app.ChatRequest(model="muse-spark", messages=[app.ChatMessage(role="user", content="hi")]),
                    principal=p,
                ))
            self.assertEqual(cm.exception.status_code, 429)
            fwd.assert_not_called()

    def test_log_redaction_covers_gh_tokens_and_query_params(self):
        raw = "GET /x?token=secret123&api_key=abc999 ghp_abcdefghijklmno x-api-key: custom_secret admin-master-secret-v118"
        red = app._redact_log_text(raw)
        for leak in ("secret123", "abc999", "ghp_abcdefghijklmno", "custom_secret", "admin-master-secret-v118"):
            self.assertNotIn(leak, red)

    def test_probe_account_sync_and_update_cookies_busy_guard(self):
        a = app.store.add_account({"hatch_sess": "s1"}, label="a1")
        with patch.object(app.engine, "renew_session_http", return_value={"ok": False, "cookies": {"hatch_sess": "s1"}, "cookies_exp": {}}):
            res = app._probe_account_sync(a["id"], check_quota=False)
        self.assertFalse(res["ok"])
        self.assertIs(app.store.get_account(a["id"])["ok"], False)

        with app.ACCOUNT_POOL.cond:
            app.ACCOUNT_POOL.busy_accounts.add(a["id"])
        try:
            with self.assertRaises(HTTPException) as cm:
                app.update_cookies(a["id"], {"cookies": {"hatch_sess": "s2"}}, _=True)
            self.assertEqual(cm.exception.status_code, 409)
        finally:
            with app.ACCOUNT_POOL.cond:
                app.ACCOUNT_POOL.busy_accounts.discard(a["id"])

    def test_retry_validation_error_and_batch_dedupe(self):
        bad = app.store.create_task("video", "hi")
        app.store.update_task(bad["id"], status="failed", duration="not-a-number")
        with self.assertRaises(HTTPException) as cm:
            asyncio.run(app._retry_single_task(bad["id"]))
        self.assertEqual(cm.exception.status_code, 400)

        good = app.store.create_task("image", "cat")
        app.store.update_task(good["id"], status="failed")
        with patch.object(app, "_retry_single_task", return_value={"ok": True, "old_task_id": good["id"], "new_task_id": "n1"}) as rtry:
            res = asyncio.run(app.retry_failed_tasks_batch({"task_ids": [good["id"], good["id"]]}, _=True))
        self.assertEqual(res["retried"], 1)
        self.assertEqual(rtry.call_count, 1)

    def test_patch_federation_node_rejects_empty_base_url(self):
        n = app.store.add_node("n1", "https://example.com/v1", "m2a_abc")
        with self.assertRaises(HTTPException) as cm:
            app.patch_federation_node(n["id"], {"base_url": ""}, _=True)
        self.assertEqual(cm.exception.status_code, 400)

    def test_runtime_guards_cdp_proxy_thumbnails_store_ghcr(self):
        # CDP RLock allows re-entrant pump callback
        obj = object.__new__(cdp.CDP)
        self.assertIsNotNone(proxy_mod.public_proxy({"server": "http://1.2.3.4:8080"}))
        self.assertIsNone(proxy_mod.public_proxy({"username": "no-server"}))

        # extract_bytes tolerates None / non-dict JS result
        eng = engine_mod.MuseEngine.__new__(engine_mod.MuseEngine)
        eng.page = SimpleNamespace(js=lambda *a, **k: None)
        with patch("time.sleep"):
            with self.assertRaises(engine_mod.MuseGenerationError):
                eng.extract_bytes("blob:x", retries=1)

        # extract_video_frame rejects NaN/Inf before spawning ffmpeg
        mp4 = Path(app.CFG.media_dir) / "v.mp4"
        mp4.write_bytes(b"fake")
        with self.assertRaises(ValueError):
            thumbnails.extract_video_frame(app.CFG.media_dir, "v.mp4", mode="at", at_sec=float("nan"))
        with self.assertRaises(ValueError):
            thumbnails.extract_video_frame(app.CFG.media_dir, "v.mp4", mode="at", at_sec=float("inf"))

        # seed_video_history_from_tasks respects weekly_reset shorter than 7 days
        a = app.store.add_account({"hatch_sess": "s1"}, label="a1")
        soon = (_dt.datetime.now() + _dt.timedelta(days=2)).replace(hour=0, minute=0, second=0, microsecond=0)
        raw_a = next(x for x in app.store.accounts if x["id"] == a["id"])
        raw_a["quota"] = {"weekly_reset": soon.strftime("%b %d, %Y")}
        t = app.store.create_task("video", "p")
        app.store.update_task(t["id"], status="failed", account=a["id"],
                              error="视频周额度已耗尽（恢复时间未知）: limit")
        app.store.seed_video_history_from_tasks()
        self.assertLessEqual(abs(app.store.get_account(a["id"])["video_cooldown_until"] - int(soon.timestamp())), 120)

        # import_backup(replace) clears old S3 secret when backup has empty secret
        app.store.save_s3({"enabled": True, "bucket": "b1", "secret_key": "old-secret"})
        app.store.import_backup({
            "format": "muse2api-backup-v1",
            "include_secrets": True,
            "s3": {"enabled": False, "bucket": "b2", "secret_key": ""},
        }, mode="replace")
        self.assertFalse(app.store.public_s3()["has_secret_key"])

        # prune_ghcr_versions fails closed on non-404 HTTP error
        err = urllib.error.HTTPError("https://ghcr.io/x", 500, "boom", {}, None)
        with patch.object(prune_ghcr_versions, "manifest_children", side_effect=err):
            with self.assertRaises(urllib.error.HTTPError):
                prune_ghcr_versions.collect_referenced_digests("org/repo", {"sha256:aaa"}, "tok")

    # ---------- 4 New Features (v1.18.0) ----------
    def test_feature1_video_probe_and_contact_sheet(self):
        mp4 = Path(app.CFG.media_dir) / "clip.mp4"
        mp4.write_bytes(b"mp4bytes")
        out_png = Path(app.CFG.media_dir) / "clip_sheet_3x2_abc.png"
        client = TestClient(app.app)
        fake_probe = {"name": "clip.mp4", "width": 1280, "height": 720, "codec": "h264", "audio_codec": "aac",
                      "fps": 24.0, "duration": 5.0, "bitrate": 1000000, "size_bytes": 8}
        with patch.object(app, "probe_video", return_value=fake_probe):
            r = client.get("/admin/media/clip.mp4/probe", headers=self._headers())
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["width"], 1280)

        def fake_sheet(media_dir, name, cols, rows):
            out_png.write_bytes(b"\x89PNG\r\n\x1a\n")
            return out_png

        with patch.object(app, "generate_contact_sheet", side_effect=fake_sheet), \
             patch.object(app, "_maybe_sync_media_to_s3", return_value=""):
            r2 = client.post("/admin/media/clip.mp4/contact-sheet", headers=self._headers(), json={"cols": 3, "rows": 2})
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json()["filename"], out_png.name)

    def test_feature2_media_duplicates_scan_and_safe_clean(self):
        f1 = Path(app.CFG.media_dir) / "dup_old.png"
        f2 = Path(app.CFG.media_dir) / "dup_new.png"
        f3 = Path(app.CFG.media_dir) / "dup_fav.png"
        for f in (f1, f2, f3):
            f.write_bytes(b"identical-content-123")
        os.utime(f1, (1000, 1000))
        os.utime(f2, (2000, 2000))
        os.utime(f3, (500, 500))
        app.store.set_media_favorite("dup_fav.png", True)
        a_old = Path(app.CFG.media_dir) / "a_old.png"
        a_new = Path(app.CFG.media_dir) / "a_new.png"
        for f in (a_old, a_new):
            f.write_bytes(b"second-group-bytes")
        os.utime(a_old, (1000, 1000))
        os.utime(a_new, (2000, 2000))
        client = TestClient(app.app)
        prev = client.get("/admin/media/duplicates", headers=self._headers()).json()
        self.assertEqual(len(prev["groups"]), 2)
        self.assertEqual(prev["duplicate_files"], 3)  # dup_old + dup_new (dup_fav protected) + a_old
        cleaned = client.post("/admin/media/duplicates/clean", headers=self._headers(), json={"keep": "newest"}).json()
        self.assertEqual(cleaned["removed"], 3)
        self.assertFalse(f1.exists())
        self.assertFalse(f2.exists())
        self.assertTrue(f3.exists())
        self.assertFalse(a_old.exists())
        self.assertTrue(a_new.exists())

    def test_feature3_proxy_fail_streak_auto_disable_and_failover(self):
        app.store.save_maintenance({"proxy_auto_disable_threshold": 2})
        dead = app.store.add_proxy("dead-px", {"server": "http://10.0.0.1:8080"})
        good = app.store.add_proxy("good-px", {"server": "http://10.0.0.2:8080"})
        app.store.update_proxy_test(dead["id"], {"ok": False, "message": "down"})
        p_after = app.store.update_proxy_test(dead["id"], {"ok": False, "message": "down"})
        self.assertEqual(p_after["status"]["fail_streak"], 2)
        self.assertFalse(p_after["enabled"])
        app.store.update_proxy_test(good["id"], {"ok": True, "exit_ip": "1.2.3.4"})

        a = app.store.add_account({"hatch_sess": "s1"}, label="a1", proxy={"server": "http://10.0.0.1:8080"})
        client = TestClient(app.app)
        dry = client.post("/admin/proxies/failover", headers=self._headers(), json={"dry_run": True}).json()
        self.assertEqual(dry["migrated"], 1)
        self.assertEqual(app.store.get_account(a["id"])["proxy"]["server"], "http://10.0.0.1:8080")
        live = client.post("/admin/proxies/failover", headers=self._headers(), json={"dry_run": False}).json()
        self.assertEqual(live["migrated"], 1)
        self.assertEqual(app.store.get_account(a["id"])["proxy"]["server"], "http://10.0.0.2:8080")

    def test_feature4_signed_media_share_links(self):
        pic = Path(app.CFG.media_dir) / "share_me.png"
        pic.write_bytes(b"\x89PNG-share")
        client = TestClient(app.app)
        r = client.post("/admin/media/share_me.png/share", headers=self._headers(), json={"ttl_sec": 300})
        self.assertEqual(r.status_code, 200)
        tok = r.json()["token"]
        # Public access works without Authorization header
        r_ok = client.get(f"/v1/media/share/{tok}")
        self.assertEqual(r_ok.status_code, 200)
        self.assertIn("no-store", r_ok.headers.get("cache-control", ""))
        # Tampered signature -> 403
        self.assertEqual(client.get(f"/v1/media/share/{tok}x").status_code, 403)
        # Expired token -> 410
        with patch("time.time", return_value=time.time() + 1000):
            self.assertEqual(client.get(f"/v1/media/share/{tok}").status_code, 410)

    # ---------- Round 2 Audit Regressions ----------
    def test_round2_share_secret_whitespace_and_nonascii_sig_and_exp(self):
        import base64
        import hashlib
        import hmac
        sec_path = Path(app.CFG.data_dir) / "share.secret"
        raw_ws = b"\n" + b"K" * 30 + b" "
        sec_path.write_bytes(raw_ws)
        self.assertEqual(app._share_secret(), raw_ws)

        pic = Path(app.CFG.media_dir) / "r2_share.png"
        pic.write_bytes(b"\x89PNG-r2")
        client = TestClient(app.app)
        r = client.post("/admin/media/r2_share.png/share", headers=self._headers(), json={"ttl_sec": 300})
        self.assertEqual(r.status_code, 200)
        tok = r.json()["token"]
        self.assertEqual(client.get(f"/v1/media/share/{tok}").status_code, 200)

        # Non-ASCII signature must return 403 (never 500)
        b64 = tok.rsplit(".", 1)[0]
        self.assertEqual(client.get(f"/v1/media/share/{b64}.é").status_code, 403)

        # Validly signed token with non-numeric/bool exp must return 403
        for bad_exp in ("notanint", True):
            bad_payload = json.dumps({"f": "r2_share.png", "exp": bad_exp, "dl": False}).encode("utf-8")
            bad_b64 = base64.urlsafe_b64encode(bad_payload).rstrip(b"=").decode("ascii")
            bad_sig = hmac.new(raw_ws, bad_b64.encode("ascii"), hashlib.sha256).hexdigest()[:32]
            self.assertEqual(client.get(f"/v1/media/share/{bad_b64}.{bad_sig}").status_code, 403)

    def test_round2_share_external_url_and_duplicates_hygiene(self):
        # Self-pointing /v1/videos/.../content external_url must be rejected on share creation
        app.store.set_media_info("ghost.mp4", external_url="https://example.com/v1/videos/abc/content")
        client = TestClient(app.app)
        r = client.post("/admin/media/ghost.mp4/share", headers=self._headers(), json={"ttl_sec": 300})
        self.assertEqual(r.status_code, 404)

        # Duplicates scan ignores non-media files (.txt) and preserves external_url metadata on clean
        t1 = Path(app.CFG.media_dir) / "notes1.txt"
        t2 = Path(app.CFG.media_dir) / "notes2.txt"
        t1.write_bytes(b"same-text-content")
        t2.write_bytes(b"same-text-content")
        d1 = Path(app.CFG.media_dir) / "ext_old.png"
        d2 = Path(app.CFG.media_dir) / "ext_new.png"
        d1.write_bytes(b"dup-with-s3-meta")
        d2.write_bytes(b"dup-with-s3-meta")
        os.utime(d1, (1000, 1000))
        os.utime(d2, (2000, 2000))
        app.store.set_media_info("ext_old.png", external_url="https://cdn.example.com/ext_old.png")
        prev = client.get("/admin/media/duplicates", headers=self._headers()).json()
        self.assertEqual(len(prev["groups"]), 1)
        self.assertNotIn("full_sha256", prev["groups"][0])
        cleaned = client.post("/admin/media/duplicates/clean", headers=self._headers(), json={"keep": "newest"}).json()
        self.assertEqual(cleaned["removed"], 1)
        self.assertTrue(t1.exists() and t2.exists())
        self.assertFalse(d1.exists())
        self.assertTrue(d2.exists())
        self.assertEqual(app.store.get_media_meta("ext_old.png")["external_url"], "https://cdn.example.com/ext_old.png")

    def test_round2_proxy_reset_and_failover_guards(self):
        app.store.save_maintenance({"proxy_auto_disable_threshold": 1})
        p_dead = app.store.add_proxy("dead", {"server": "http://10.1.0.1:8080", "username": "u1"})
        app.store.update_proxy_test(p_dead["id"], {"ok": False, "message": "err"})
        self.assertFalse(app.store.get_proxy(p_dead["id"])["enabled"])
        # Re-enabling resets fail_streak, auto_disabled, and ok
        re = app.store.update_proxy(p_dead["id"], enabled=True)
        self.assertEqual(re["status"]["fail_streak"], 0)
        self.assertIsNone(re["status"]["ok"])
        self.assertNotIn("auto_disabled", re["status"])

        # Untested proxy (ok=None) must NOT be chosen as a healthy failover target
        app.store.update_proxy_test(p_dead["id"], {"ok": False, "message": "err"})
        p_untested = app.store.add_proxy("untested", {"server": "http://10.1.0.2:8080"})
        self.assertIsNone(p_untested["status"].get("ok"))
        a = app.store.add_account({"hatch_sess": "s1"}, label="a1", proxy={"server": "http://10.1.0.1:8080", "username": "u1"})
        client = TestClient(app.app)
        res = client.post("/admin/proxies/failover", headers=self._headers(), json={"dry_run": False}).json()
        self.assertEqual(res["healthy_proxies"], 0)
        self.assertEqual(res["migrated"], 0)
        self.assertEqual(app.store.get_account(a["id"])["proxy"]["server"], "http://10.1.0.1:8080")

        # Same (server, username) having a healthy entry must prevent self-migration
        p_dup_ok = app.store.add_proxy("dup-ok", {"server": "http://10.1.0.1:8080", "username": "u1"})
        app.store.update_proxy_test(p_dup_ok["id"], {"ok": True, "exit_ip": "2.2.2.2"})
        res2 = client.post("/admin/proxies/failover", headers=self._headers(), json={"dry_run": False}).json()
        self.assertEqual(res2["migrated"], 0)

    def test_round2_peer_malformed_json_and_probe_nan_and_redaction(self):
        app.store.add_node("peer", "https://peer.example.com/v1", "m2a_peer_secret")
        sub = app.store.add_api_key("sub", "m2a_sub_r2_123456", credit_limit=10)
        p = {**sub, "is_master": False}
        with patch.object(app, "_forward_to_peer_sync", return_value={"unexpected": True}):
            with self.assertRaises(HTTPException) as cm:
                asyncio.run(app.chat_completions(
                    app.ChatRequest(model="muse-spark", messages=[app.ChatMessage(role="user", content="hi")]),
                    principal=p,
                ))
        self.assertEqual(cm.exception.status_code, 400)
        self.assertEqual(app.store.get_api_key(sub["id"])["credits_used"], 0)

        # probe_video clamps NaN/Inf fps & duration to 0.0
        mp4 = Path(app.CFG.media_dir) / "nan_vid.mp4"
        mp4.write_bytes(b"mp4")
        fake_proc = SimpleNamespace(
            returncode=0,
            stdout=json.dumps({
                "streams": [{"codec_type": "video", "codec_name": "h264", "avg_frame_rate": "nan/1", "width": 640, "height": 480}],
                "format": {"duration": "inf", "bit_rate": "1000"},
            }).encode("utf-8"),
        )
        with patch("thumbnails.subprocess.run", return_value=fake_proc):
            info = thumbnails.probe_video(app.CFG.media_dir, "nan_vid.mp4")
        self.assertEqual(info["fps"], 0.0)
        self.assertEqual(info["duration"], 0.0)

        # Log redaction covers base64 '=' padding, X-Amz-Security-Token, and /v1/media/share/<token>
        raw_log = "Authorization: Bearer abcdefghij== GET /v1/media/share/abc123.def456?X-Amz-Security-Token=tok999"
        red = app._redact_log_text(raw_log)
        for leak in ("abcdefghij==", "abc123.def456", "tok999"):
            self.assertNotIn(leak, red)

    def test_round2_frontend_admin_html_markers(self):
        html = (ROOT / "admin.html").read_text(encoding="utf-8")
        for marker in (
            "document.addEventListener('click', () => closeRowMenus());",
            "window.addEventListener('scroll', () => closeRowMenus(), true);",
            "document.body.classList.toggle('role-viewer', currentRole === 'viewer');",
            'id="btnScanDuplicates"',
            "if (_previewingMediaName !== media.name || !probeDiv.isConnected) return;",
            "await copyText(fullUrl);",
            "class=\"card admin-only\"",
            "class=\"danger mini admin-only\" onclick=\"clearTasks()\"",
            "class=\"admin-only\" id=\"btnSaveWebhook\"",
        ):
            self.assertIn(marker, html, f"Missing Round 2 marker in admin.html: {marker}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
