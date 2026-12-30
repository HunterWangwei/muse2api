"""v1.18.2 final 3-round audit regression tests."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
HOME = tempfile.TemporaryDirectory(prefix="muse-v1182-test-")
os.environ.update(
    MUSE2API_HOME=HOME.name,
    MUSE2API_PROFILE_ROOT=HOME.name,
    MUSE2API_KEY="admin-master-secret-v1182",
    MUSE2API_VIEWER_KEY="viewer-readonly-v1182",
    MUSE2API_AUTO_UPDATE="0",
)

import app  # noqa: E402
import engine as engine_mod  # noqa: E402
import prune_ghcr_versions  # noqa: E402


class V1182AuditFixesTests(unittest.TestCase):
    def setUp(self):
        app.store.accounts = []
        app.store.api_keys = []
        app.store.tasks = {}
        app.store.proxies = []
        app.store.nodes = []
        app.store.webhook = {}
        app.store.s3 = {}
        app.CFG.trust_proxy = False
        app.CFG.trusted_proxies = ""
        with app._AUTH_FAIL_LOCK:
            app._AUTH_FAIL_BUCKETS.clear()
        with app._API_KEY_RPM_LOCK:
            app._API_KEY_RPM_BUCKETS.clear()
        with app._WEBHOOK_DELIVERIES_LOCK:
            app._WEBHOOK_DELIVERIES.clear()

    def _headers(self, key: str = "admin-master-secret-v1182") -> dict[str, str]:
        return {"Authorization": f"Bearer {key}"}

    # ---------- Round 1 Backend Fixes ----------
    def test_client_ip_prefers_xff_over_cf_connecting_ip(self):
        app.CFG.trust_proxy = True
        req = SimpleNamespace(
            client=SimpleNamespace(host="127.0.0.1"),
            headers={"cf-connecting-ip": "1.2.3.4", "x-forwarded-for": "198.51.100.22, 10.0.0.2"},
        )
        self.assertEqual(app._client_ip(req), "198.51.100.22")
        scope = {
            "client": ("127.0.0.1", 12345),
            "headers": [
                (b"cf-connecting-ip", b"1.2.3.4"),
                (b"x-forwarded-for", b"198.51.100.22, 10.0.0.2"),
            ],
        }
        self.assertEqual(app._client_ip_from_scope(scope), "198.51.100.22")

    def test_ip_in_networks_unwraps_ipv4_mapped_ipv6(self):
        nets = app._parse_ip_networks("203.0.113.0/24")
        self.assertTrue(app._ip_in_networks("::ffff:203.0.113.7", nets))
        self.assertFalse(app._ip_in_networks("::ffff:198.51.100.7", nets))

    def test_webhook_3xx_fails_and_empty_events_stays_empty(self):
        wh_cfg = {"enabled": True, "url": "https://example.com/hook", "format": "generic", "events": []}
        self.assertEqual(app._public_webhook(wh_cfg)["events"], [])
        app.store.webhook = wh_cfg
        with patch.object(app, "_send_webhook_sync") as snd:
            app._emit_webhook("task_completed", {"task_id": "t1"})
            snd.assert_not_called()

        fake_resp = SimpleNamespace(status_code=302)
        with patch("requests.post", return_value=fake_resp), \
             patch.object(app, "_validate_webhook_url", return_value="https://example.com/hook"):
            with self.assertRaises(HTTPException) as cm:
                app._send_webhook_sync(wh_cfg, "webhook_test", {})
        self.assertEqual(cm.exception.status_code, 502)
        self.assertFalse(list(app._WEBHOOK_DELIVERIES)[-1]["ok"])

    def test_verify_share_token_nonascii_payload_returns_403(self):
        client = TestClient(app.app)
        self.assertEqual(client.get("/v1/media/share/测试.0000").status_code, 403)

    def test_mcp_notifications_return_202_not_method_not_found(self):
        client = TestClient(app.app)
        r = client.post("/mcp", headers=self._headers(), json={
            "jsonrpc": "2.0",
            "method": "notifications/initialized",
        })
        self.assertEqual(r.status_code, 202)

    def test_auth_fail_and_rpm_buckets_are_bounded(self):
        for i in range(4200):
            app._record_auth_fail(f"198.51.{i // 256}.{i % 256}")
        self.assertLessEqual(len(app._AUTH_FAIL_BUCKETS), 4096)

        for i in range(2150):
            app._check_apikey_rpm(f"k_{i}", 10)
        self.assertLessEqual(len(app._API_KEY_RPM_BUCKETS), 2048)

    def test_s3_sigv4_canonical_host_lowercase_default_port_and_test_400(self):
        captured = {}

        def fake_put(url, data=None, headers=None, **_kw):
            captured["url"] = url
            captured["headers"] = headers
            return SimpleNamespace(status_code=200, text="")

        with patch("requests.put", side_effect=fake_put), \
             patch.object(app, "_s3_validate_endpoint", return_value="https://S3.EXAMPLE.COM:443"):
            app._s3_sigv4_put(
                {
                    "endpoint_url": "https://S3.EXAMPLE.COM:443",
                    "bucket": "mybucket",
                    "region": "us-east-1",
                    "access_key": "AKIA",
                    "secret_key": "SECRET",
                },
                "a.txt",
                b"ok",
                "text/plain",
            )
        # Signature succeeds with normalized lowercase host without :443
        self.assertIn("Authorization", captured["headers"])
        self.assertIn("s3.example.com", captured["url"].lower())

        # Incomplete S3 creds in /admin/storage/s3/test must return 400 (not 502)
        app.store.s3 = {"enabled": True, "bucket": "mybucket", "endpoint_url": "https://s3.example.com"}
        client = TestClient(app.app)
        self.assertEqual(client.post("/admin/storage/s3/test", headers=self._headers()).status_code, 400)

    # ---------- Round 1 Engine, Tools & Frontend ----------
    def test_engine_quota_exhausted_per_sentence_negation(self):
        msg_zh = "本周视频额度已耗尽。图片额度尚未用完，可以继续生图。"
        self.assertTrue(engine_mod.MuseEngine._media_quota_exhausted(msg_zh))
        msg_en = "Your weekly video quota is exhausted. Your image credits haven't been used up yet."
        self.assertTrue(engine_mod.MuseEngine._media_quota_exhausted(msg_en))
        # Pure negation remains False
        self.assertFalse(engine_mod.MuseEngine._media_quota_exhausted("您的视频额度尚未耗尽，可以继续生成。"))

    def test_engine_download_fallback_sniffs_video_bytes(self):
        eng = engine_mod.MuseEngine.__new__(engine_mod.MuseEngine)
        eng.cfg = SimpleNamespace(media_dir=app.CFG.media_dir, data_dir=app.CFG.data_dir)
        eng.page = SimpleNamespace(js=lambda *a, **k: "[]")
        eng.attachments = lambda: []
        eng._agent_count = lambda: 0
        eng._send = lambda _p: "clicked"
        eng._close_viewer = lambda: None
        eng._debug_dump = lambda *a, **k: None
        eng._wait_attachment = lambda *a, **k: {"tid": "t1", "vSrc": "blob:x", "w": 640, "h": 360}
        eng.extract_bytes = lambda *a, **k: (None, "", "")

        dl_png = Path(app.CFG.media_dir) / "fake_vid.mp4"
        dl_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
        eng._download_fallback = lambda *a, **k: str(dl_png)
        with self.assertRaises(engine_mod.MuseGenerationError):
            eng._generate_attached("fixture", "video", float("inf"), None, None, set())
        self.assertFalse(dl_png.exists())

    def test_ghcr_pruner_lowercases_package(self):
        called_pkgs = []

        def fake_list(_base, _scope, _owner, pkg, _tok):
            called_pkgs.append(pkg)
            return []

        with patch.object(prune_ghcr_versions, "list_versions", side_effect=fake_list), \
             patch.object(prune_ghcr_versions, "get_bearer", return_value="tok"), \
             patch.object(prune_ghcr_versions, "collect_referenced_digests", return_value=set()), \
             patch("sys.argv", ["prune_ghcr_versions.py", "--owner", "MyOrg", "--package", "Muse2API", "--token", "t"]):
            prune_ghcr_versions.main()
        self.assertEqual(called_pkgs, ["muse2api"])

    def test_frontend_and_userscript_markers(self):
        wf = (ROOT / ".github" / "workflows" / "docker-ghcr.yml").read_text(encoding="utf-8")
        self.assertIn("tr '[:upper:]' '[:lower:]'", wf)

        us = (ROOT / "tools" / "muse2api_cookie_importer.user.js").read_text(encoding="utf-8")
        self.assertIn("timeout: 30000", us)
        self.assertIn("_pushInFlight", us)
        self.assertIn("String(res.responseText ?? '')", us)

        html = (ROOT / "admin.html").read_text(encoding="utf-8")
        for marker in (
            "let _repoSeq = 0;",
            "document.querySelectorAll('dialog[open]')",
            "cleanPath === '/admin/status' || cleanPath === '/admin/accounts'",
            "--hover-bg:",
            "--zebra-bg:",
            "let _failoverInFlight = false;",
            "let _s3SyncInFlight = false;",
            "let _selfCheckInFlight = false;",
            "正在截取首帧…",
            "✓ 已生成帧图片：(.*)",
        ):
            self.assertIn(marker, html, f"Missing marker in admin.html: {marker}")

    # ---------- Round 2 Audit Regressions ----------
    def test_round2_ip_mapped_ipv6_network_and_mcp_notification_with_id(self):
        v6_nets = app._parse_ip_networks("::ffff:0:0/96")
        self.assertTrue(app._ip_in_networks("::ffff:10.0.0.1", v6_nets))

        client = TestClient(app.app)
        # Request with explicit id must return JSON-RPC error, not empty 202
        r = client.post("/mcp", headers=self._headers(), json={
            "jsonrpc": "2.0",
            "id": 7,
            "method": "notifications/initialized",
        })
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["id"], 7)
        self.assertEqual(r.json()["error"]["code"], -32601)

    def test_round2_quota_mixed_clause_and_pick_ext_and_image_dl_guard(self):
        # Mixed clauses inside a single sentence
        self.assertTrue(engine_mod.MuseEngine._media_quota_exhausted("你的视频额度尚未耗尽，但图片额度已耗尽"))
        self.assertTrue(engine_mod.MuseEngine._media_quota_exhausted("本周视频额度已耗尽，但图片额度尚未用完。"))
        self.assertTrue(engine_mod.MuseEngine._media_quota_exhausted("Your weekly video quota is exhausted, but your image quota has not reached its limit."))
        self.assertFalse(engine_mod.MuseEngine._media_quota_exhausted("Your weekly video quota hasn't been exhausted yet."))

        # Extended video extensions in _pick_ext
        self.assertEqual(engine_mod.MuseEngine._pick_ext("video/x-msvideo", "/tmp/a.avi", "video"), ".avi")
        self.assertEqual(engine_mod.MuseEngine._pick_ext("video/x-flv", "/tmp/a.flv", "video"), ".flv")
        self.assertEqual(engine_mod.MuseEngine._pick_ext("video/3gpp", "/tmp/a.3gp", "video"), ".3gp")
        self.assertEqual(engine_mod.MuseEngine._pick_ext("video/mp2t", "/tmp/a.ts", "video"), ".ts")

        # Download fallback rejects HTML masquerading as image
        eng = engine_mod.MuseEngine.__new__(engine_mod.MuseEngine)
        eng.cfg = SimpleNamespace(media_dir=app.CFG.media_dir, data_dir=app.CFG.data_dir)
        eng.page = SimpleNamespace(js=lambda *a, **k: "[]")
        eng.attachments = lambda: []
        eng._agent_count = lambda: 0
        eng._send = lambda _p: "clicked"
        eng._close_viewer = lambda: None
        eng._debug_dump = lambda *a, **k: None
        eng._wait_attachment = lambda *a, **k: {"tid": "t1", "src": "blob:x", "w": 640, "h": 360}
        eng.extract_bytes = lambda *a, **k: (None, "", "")
        dl_pdf = Path(app.CFG.media_dir) / "fake_img.png"
        dl_pdf.write_bytes(b"%PDF-1.7\nfake")
        eng._download_fallback = lambda *a, **k: str(dl_pdf)
        with self.assertRaises(engine_mod.MuseGenerationError):
            eng._generate_attached("fixture", "image", float("inf"), None, None, set())
        self.assertFalse(dl_pdf.exists())

    def test_round2_frontend_api_method_and_repo_reset_and_css_markers(self):
        html = (ROOT / "admin.html").read_text(encoding="utf-8")
        for marker in (
            "const method = String(opts.method || 'GET').toUpperCase();",
            "const cleanPath = String(path || '').split('?')[0];",
            "if (typeof _repoSeq !== 'undefined') ++_repoSeq;",
            "if (typeof _repoInFlight !== 'undefined') _repoInFlight = false;",
            ".notice-close:hover{background:var(--hover-bg);",
            "a.badge.mute:hover{background:var(--hover-bg);",
            ".media-seg .seg-btn:hover{color:var(--text);background:var(--hover-bg)}",
        ):
            self.assertIn(marker, html, f"Missing Round 2 marker in admin.html: {marker}")

    # ---------- Round 3 Audit Regressions ----------
    def test_round3_pick_ext_url_path_and_video_exts_and_reset_and_quota(self):
        # _pick_ext matches only parsed URL path extension (not *.ts.net / .tsx / .ts.png)
        self.assertEqual(engine_mod.MuseEngine._pick_ext("application/octet-stream", "https://cdn.ts.net/photo", "image"), ".png")
        self.assertEqual(engine_mod.MuseEngine._pick_ext("", "https://example.com/a.tsx", "image"), ".png")
        self.assertEqual(engine_mod.MuseEngine._pick_ext("", "https://example.com/a.ts.png", "image"), ".png")
        self.assertEqual(engine_mod.MuseEngine._pick_ext("", "https://example.com/clip.ts?x=1", "video"), ".ts")

        # Blob path accepts valid sniffed AVI video via shared _VIDEO_EXTS
        eng = engine_mod.MuseEngine.__new__(engine_mod.MuseEngine)
        eng.cfg = SimpleNamespace(media_dir=app.CFG.media_dir, data_dir=app.CFG.data_dir)
        eng.page = SimpleNamespace(js=lambda *a, **k: "[]")
        eng.attachments = lambda: []
        eng._agent_count = lambda: 0
        eng._send = lambda _p: "clicked"
        eng._close_viewer = lambda: None
        eng._debug_dump = lambda *a, **k: None
        eng._wait_attachment = lambda *a, **k: {"tid": "t1", "vSrc": "blob:x", "w": 640, "h": 360}
        eng.extract_bytes = lambda *a, **k: (b"RIFF\x00\x00\x00\x00AVI " + b"\x00" * 16, "video/x-msvideo", "blob:x")
        res = eng._generate_attached("fixture", "video", float("inf"), None, None, set())
        self.assertEqual(res["ext"], ".avi")
        self.assertEqual(res["kind"], "video")
        Path(res["path"]).unlink(missing_ok=True)

        # reset_thread(for_chat=True) navigates when video lightbox remains stuck
        nav_calls = []
        eng2 = engine_mod.MuseEngine.__new__(engine_mod.MuseEngine)
        eng2.page = SimpleNamespace(
            js=lambda _s: "close-viewer",
            send=lambda m, p=None: nav_calls.append((m, p)),
        )
        eng2._close_viewer = lambda: None
        eng2._wait_ws_ready = lambda *a, **k: True
        with patch("engine.time.sleep"):
            eng2.reset_thread(for_chat=True)
        self.assertTrue(any(m == "Page.navigate" for m, _ in nav_calls))

        # Trailing "暂未达到恢复时间" clause does not suppress exhaustion
        self.assertTrue(engine_mod.MuseEngine._media_quota_exhausted("本周视频额度已耗尽，暂未达到恢复时间。"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
