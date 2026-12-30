"""v1.18.1 Round 1 full-site audit regression tests."""
from __future__ import annotations

import asyncio
import copy
import json
import os
from pathlib import Path
import socket
import struct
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
HOME = tempfile.TemporaryDirectory(prefix="muse-v1181-test-")
os.environ.update(
    MUSE2API_HOME=HOME.name,
    MUSE2API_PROFILE_ROOT=HOME.name,
    MUSE2API_KEY="admin-master-secret-v1181",
    MUSE2API_VIEWER_KEY="viewer-readonly-v1181",
    MUSE2API_AUTO_UPDATE="0",
)

import app  # noqa: E402
import cdp  # noqa: E402
import engine as engine_mod  # noqa: E402
import get_muse_cookie  # noqa: E402
import thumbnails  # noqa: E402
import verify_engine_selectors  # noqa: E402


class V1181AuditFixesTests(unittest.TestCase):
    def setUp(self):
        app.store.accounts = []
        app.store.api_keys = []
        app.store.tasks = {}
        app.store.proxies = []
        app.store.nodes = []
        app.store.media_meta = {}
        app.store.webhook = {}
        app.store.maintenance = {}
        app.store.s3 = {}
        app._CHAT_CACHE.clear()
        for f in Path(app.CFG.media_dir).glob("*"):
            if f.is_file() and f.name != ".gitkeep":
                f.unlink(missing_ok=True)
        with app._API_KEY_RPM_LOCK:
            app._API_KEY_RPM_BUCKETS.clear()

    def _headers(self, key: str = "admin-master-secret-v1181") -> dict[str, str]:
        return {"Authorization": f"Bearer {key}"}

    # ---------- Backend Credit Charging & Streaming ----------
    def test_nonstream_credits_not_charged_on_failure(self):
        app.store.add_account({"hatch_sess": "s1"}, label="a1")
        sub = app.store.add_api_key("sub", "m2a_fail_img_123", credit_limit=10)
        p = {**sub, "is_master": False}

        # Failing images_generations must NOT deduct credits
        with patch.object(app, "_generate_images_batch", side_effect=app.MuseGenerationError("upstream boom")):
            with self.assertRaises(HTTPException) as cm:
                asyncio.run(app.images_generations(app.ImageRequest(prompt="cat", n=1), principal=p))
        self.assertEqual(cm.exception.status_code, 502)
        self.assertEqual(app.store.get_api_key(sub["id"])["credits_used"], 0)

        # Failing non-streaming chat_completions must NOT deduct credits
        with patch.object(app, "safe_chat_stream", side_effect=app.MuseGenerationError("chat boom")):
            with self.assertRaises(HTTPException) as cm2:
                asyncio.run(app.chat_completions(
                    app.ChatRequest(model="muse-spark", messages=[app.ChatMessage(role="user", content="hi")]),
                    principal=p,
                ))
        self.assertEqual(cm2.exception.status_code, 502)
        self.assertEqual(app.store.get_api_key(sub["id"])["credits_used"], 0)

        # Successful non-streaming chat_completions deducts exactly once
        with patch.object(app, "safe_chat_stream", return_value=iter(["hello", " world"])):
            out = asyncio.run(app.chat_completions(
                app.ChatRequest(model="muse-spark", messages=[app.ChatMessage(role="user", content="hi")]),
                principal=p,
            ))
        self.assertEqual(out["choices"][0]["message"]["content"], "hello world")
        self.assertEqual(app.store.get_api_key(sub["id"])["credits_used"], 1)

    def test_streaming_chat_no_charge_on_failure_and_charge_once_on_chunk(self):
        app.store.add_account({"hatch_sess": "s1"}, label="a1")
        sub = app.store.add_api_key("sub", "m2a_stream_123", credit_limit=10)
        client = TestClient(app.app)

        # Failure before any content chunk -> 0 credits charged
        with patch.object(app, "safe_chat_stream", side_effect=app.MuseGenerationError("fail early")):
            r_fail = client.post("/v1/chat/completions", headers=self._headers("m2a_stream_123"),
                                 json={"model": "muse-spark", "stream": True,
                                       "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(r_fail.status_code, 200)
        self.assertEqual(app.store.get_api_key(sub["id"])["credits_used"], 0)

        # Normal stream with 2 chunks -> charged once
        with patch.object(app, "safe_chat_stream", return_value=iter(["part1", "part2"])):
            r_ok = client.post("/v1/chat/completions", headers=self._headers("m2a_stream_123"),
                               json={"model": "muse-spark", "stream": True,
                                     "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(r_ok.status_code, 200)
        self.assertEqual(app.store.get_api_key(sub["id"])["credits_used"], 1)

    def test_enhance_prompt_no_charge_on_failure_and_cache_isolated(self):
        sub1 = app.store.add_api_key("s1", "m2a_enh_1", credit_limit=10)
        sub2 = app.store.add_api_key("s2", "m2a_enh_2", credit_limit=10)
        p1 = {**sub1, "is_master": False}
        p2 = {**sub2, "is_master": False}

        # No accounts -> ok=False and 0 credits charged
        res = asyncio.run(app.enhance_prompt_endpoint(app.PromptEnhanceRequest(prompt="sunset"), principal=p1))
        self.assertFalse(res["ok"])
        self.assertEqual(app.store.get_api_key(sub1["id"])["credits_used"], 0)

        # Tenant-isolated enhance cache keys
        self.assertNotEqual(
            app._chat_cache_key("enhance", "image", "sunset", p1),
            app._chat_cache_key("enhance", "image", "sunset", p2),
        )

    # ---------- Backup Validation, Merge & S3 Retention ----------
    def test_backup_import_validates_account_proxy_and_apikey_fields_and_merges_webhook(self):
        client = TestClient(app.app)
        # Invalid accounts[].proxy must be rejected 400
        r_px = client.post("/admin/backup/import", headers=self._headers(), json={
            "format": "muse2api-backup-v1",
            "accounts": [{"id": "a1", "proxy": {"server": "ftp://bad:21"}}],
        })
        self.assertEqual(r_px.status_code, 400)

        # Invalid api_keys daily_limit / expires_at must be rejected 400
        r_ak = client.post("/admin/backup/import", headers=self._headers(), json={
            "format": "muse2api-backup-v1",
            "api_keys": [{"id": "k1", "daily_limit": "not-int"}],
        })
        self.assertEqual(r_ak.status_code, 400)
        r_exp = client.post("/admin/backup/import", headers=self._headers(), json={
            "format": "muse2api-backup-v1",
            "api_keys": [{"id": "k1", "expires_at": True}],
        })
        self.assertEqual(r_exp.status_code, 400)

        # Merge mode preserves existing webhook fields and strips has_secret
        app.store.webhook = {"enabled": True, "url": "https://example.com/hook", "format": "feishu", "secret": "s123"}
        app.store.import_backup({
            "format": "muse2api-backup-v1",
            "webhook": {"quiet_hours_enabled": True, "has_secret": True},
        }, mode="merge")
        self.assertEqual(app.store.webhook["url"], "https://example.com/hook")
        self.assertEqual(app.store.webhook["format"], "feishu")
        self.assertEqual(app.store.webhook["secret"], "s123")
        self.assertTrue(app.store.webhook["quiet_hours_enabled"])
        self.assertNotIn("has_secret", app.store.webhook)

    def test_parsers_reject_bool_and_nonfinite(self):
        for fn, args in (
            (app._parse_strict_int, (float("inf"), "x", 1)),
            (app._parse_strict_int, (True, "x", 1)),
            (app._parse_nonneg_int, (float("nan"), "x")),
            (app._parse_expires_at, (True,)),
            (app._parse_expires_at, (float("inf"),)),
        ):
            with self.assertRaises(HTTPException) as cm:
                fn(*args)
            self.assertEqual(cm.exception.status_code, 400)

    def test_store_mutators_return_copies_and_snapshot_accounts(self):
        a = app.store.add_account({"hatch_sess": "s1"}, label="orig")
        upd = app.store.update_account(a["id"], label="changed")
        upd["label"] = "mutated_externally"
        self.assertEqual(app.store.get_account(a["id"])["label"], "changed")

        snap = app.store.snapshot_accounts()
        snap[0]["label"] = "mutated_snap"
        self.assertEqual(app.store.get_account(a["id"])["label"], "changed")

        t = app.store.create_task("image", "p")
        t["prompt"] = "mutated"
        self.assertEqual(app.store.get_task(t["id"])["prompt"], "p")
        tu = app.store.update_task(t["id"], status="processing")
        tu["status"] = "failed"
        self.assertEqual(app.store.get_task(t["id"])["status"], "processing")

    def test_image_item_uses_external_url_or_https_url(self):
        req = app.ImageRequest(prompt="hi")
        it = app._image_item(req, {"filename": "a.png", "kind": "image", "size": 10,
                                   "url": "https://cdn.example.com/a.png"})
        self.assertEqual(it["url"], "https://cdn.example.com/a.png")

    def test_shutdown_calls_flush_api_keys(self):
        with patch.object(app.store, "flush_analytics") as fa, \
             patch.object(app.store, "flush_api_keys") as fk, \
             patch.object(app.engine, "stop"):
            asyncio.run(app._shutdown())
        fa.assert_called_once()
        fk.assert_called_once()

    # ---------- Runtime, Engine, CDP, Thumbnails & Tools ----------
    def test_thumbnails_probe_uses_f_and_contact_sheet_trims_long_video(self):
        mp4 = Path(app.CFG.media_dir) / "long.mp4"
        mp4.write_bytes(b"mp4")
        captured_cmds = []

        def fake_run(cmd, **_kw):
            captured_cmds.append(cmd)
            if cmd[0] == "ffprobe":
                return SimpleNamespace(
                    returncode=0,
                    stdout=json.dumps({
                        "streams": [{"codec_type": "video", "codec_name": "h264", "avg_frame_rate": "24/1", "width": 640, "height": 360}],
                        "format": {"duration": "300.0", "bit_rate": "500000"},
                    }),
                )
            # ffmpeg writes output file
            Path(cmd[-1]).write_bytes(b"\x89PNG\r\n\x1a\n")
            return SimpleNamespace(returncode=0, stderr=b"")

        with patch("thumbnails.subprocess.run", side_effect=fake_run):
            out = thumbnails.generate_contact_sheet(app.CFG.media_dir, "long.mp4", cols=2, rows=2)
        self.assertTrue(out.is_file())
        out.unlink(missing_ok=True)
        ffprobe_cmd = next(c for c in captured_cmds if c[0] == "ffprobe")
        self.assertIn("-f", ffprobe_cmd)
        ffmpeg_cmd = next(c for c in captured_cmds if c[0] == "ffmpeg")
        fc = ffmpeg_cmd[ffmpeg_cmd.index("-filter_complex") + 1]
        self.assertIn("trim=end_frame=1,setpts=PTS-STARTPTS,", fc)

    def test_engine_pick_ext_mov_and_generate_attached_sniffs_video(self):
        self.assertEqual(engine_mod.MuseEngine._pick_ext("video/quicktime", "blob:x", "video"), ".mov")
        self.assertEqual(engine_mod.MuseEngine._pick_ext("", "https://x/a.mov", "video"), ".mov")

        eng = engine_mod.MuseEngine.__new__(engine_mod.MuseEngine)
        eng.cfg = SimpleNamespace(media_dir=app.CFG.media_dir, data_dir=app.CFG.data_dir)
        eng.page = SimpleNamespace(js=lambda *a, **k: "[]")
        eng.attachments = lambda: []
        eng._agent_count = lambda: 0
        eng._send = lambda _p: "clicked"
        eng._wait_attachment = lambda *a, **k: {"tid": "t1", "vSrc": "blob:https://muse.ai/fake", "w": 640, "h": 360}
        eng._close_viewer = lambda: None
        eng._debug_dump = lambda *a, **k: None
        # Return PNG bytes masquerading with empty mime for a video request
        eng.extract_bytes = lambda *a, **k: (b"\x89PNG\r\n\x1a\n" + b"\x00" * 32, "", "blob:https://muse.ai/fake")
        with self.assertRaises(engine_mod.MuseGenerationError):
            eng._generate_attached("fixture", "video", float("inf"), None, None, set())

    def test_cdp_timeout_error_does_not_close_connection(self):
        obj = object.__new__(cdp.CDP)
        obj._lock = __import__("threading").RLock()
        obj._id = 0
        obj.timeout = 1.0
        obj.closed = False
        obj.ws = SimpleNamespace(settimeout=lambda _t: None, recv=lambda: (_ for _ in ()).throw(TimeoutError("raw timeout")))
        res = obj._recv_until(9e18, 0.5)
        self.assertIsNone(res)
        self.assertFalse(obj.closed)

    def test_get_muse_cookie_ws_buffers_partial_frames(self):
        ws = object.__new__(get_muse_cookie.WS)
        payload = b'{"id":1,"result":{"ok":true}}'
        frame = bytes([0x81, len(payload)]) + payload
        chunks = iter([frame[:1], frame[1:5], frame[5:12], frame[12:]])
        calls = {"n": 0}

        class FakeSock:
            def recv(self, _n):
                calls["n"] += 1
                if calls["n"] == 2:
                    raise socket.timeout("mid-frame")
                return next(chunks)

        ws.sock = FakeSock()
        ws._recv_buf = bytearray()
        with self.assertRaises(socket.timeout):
            ws.recv_text()
        # Next call finishes the frame cleanly without corrupting framing
        self.assertEqual(ws.recv_text(), payload.decode("utf-8"))

    def test_verify_engine_selectors_fake_engine_has_js_constants(self):
        self.assertEqual(verify_engine_selectors.FakeEngine._ATT_JS, engine_mod.MuseEngine._ATT_JS)
        self.assertEqual(verify_engine_selectors.FakeEngine._COMPOSER_ROOTS_JS, engine_mod.MuseEngine._COMPOSER_ROOTS_JS)

    def test_userscript_and_ci_and_frontend_markers(self):
        us = (ROOT / "tools" / "muse2api_cookie_importer.user.js").read_text(encoding="utf-8")
        self.assertNotIn("!(n in cookies)", us)
        self.assertEqual(us.count("!String(cookies[n] || '').trim()"), 2)

        wf = (ROOT / ".github" / "workflows" / "docker-ghcr.yml").read_text(encoding="utf-8")
        self.assertIn('--package "${GH_REPOSITORY#*/}"', wf)
        self.assertNotIn("--package muse2api", wf)

        html = (ROOT / "admin.html").read_text(encoding="utf-8")
        for marker in (
            "let _statusSeq = 0;",
            "let _statusInFlightGen = null;",
            "let _adminEventForbiddenKey = null;",
            "const mySeq = ++_statusSeq;",
            "if (typeof taskLoadSequence !== 'undefined') ++taskLoadSequence;",
            "$('btnLoadMoreTasks').disabled = false;",
            "if (res.status === 401 || res.status === 403)",
            "_adminEventForbiddenKey = reqKey;",
            "if (reader) { try { reader.cancel().catch(() => {}); } catch(_) {} }",
            "if (typeof loadWebhookDeliveries === 'function') loadWebhookDeliveries();",
            "toast('操作失败：' + e.message, 'bad'); loadPool();",
            'id="btnBannerUpgrade"',
            'class="admin-only" onclick="upgradeNow()" id="btnRepoPull"',
            'class="card admin-only" id="backupPanel"',
            'class="card admin-only" id="s3Panel"',
            'class="nodes-add-grid admin-only"',
            'id="btnSelectAllMedia"',
            'class="add-acc-grid admin-only"',
            "$('ahPriority').disabled = isViewer;",
        ):
            self.assertIn(marker, html, f"Missing marker in admin.html: {marker}")

    # ---------- Round 2 Audit Regressions ----------
    def test_round2_partial_batch_charge_and_b64_read_failure_no_charge(self):
        app.store.add_account({"hatch_sess": "s1"}, label="a1")
        sub = app.store.add_api_key("sub", "m2a_r2_img_123", credit_limit=100)
        p = {**sub, "is_master": False}

        # Request n=4, only 1 image returned -> charge 1x image weight (5), NOT 4x (20)
        img_file = Path(app.CFG.media_dir) / "one_ok.png"
        img_file.write_bytes(b"\x89PNG\r\n\x1a\n")
        one_res = [{"filename": "one_ok.png", "path": str(img_file), "kind": "image", "size": 8}]
        with patch.object(app, "_generate_images_batch", return_value=(one_res, "a1")):
            resp = asyncio.run(app.images_generations(app.ImageRequest(prompt="cat", n=4), principal=p))
        self.assertEqual(len(resp["data"]), 1)
        self.assertEqual(app.store.get_api_key(sub["id"])["credits_used"], 5)

        # b64_json where file disappears before _image_response -> 404 and NO extra charge
        missing_res = [{"filename": "gone.png", "path": str(Path(app.CFG.media_dir) / "gone.png"), "kind": "image", "size": 8}]
        with patch.object(app, "_generate_images_batch", return_value=(missing_res, "a1")):
            with self.assertRaises(HTTPException) as cm:
                asyncio.run(app.images_generations(
                    app.ImageRequest(prompt="cat", n=1, response_format="b64_json"),
                    principal=p,
                ))
        self.assertEqual(cm.exception.status_code, 404)
        self.assertEqual(app.store.get_api_key(sub["id"])["credits_used"], 5)

    def test_round2_credit_reservation_prevents_concurrent_overcommit(self):
        sub = app.store.add_api_key("r2res", "m2a_r2_res_123", credit_limit=5)
        p = {**sub, "is_master": False}
        with app._reserve_credits(p, "image", count=1) as st:
            self.assertIsNotNone(st)
            with self.assertRaises(HTTPException) as cm:
                app._check_credits_available(p, "chat")
            self.assertEqual(cm.exception.status_code, 429)
        # Released cleanly after context exit without committing
        app._check_credits_available(p, "chat")
        self.assertEqual(app.store.get_api_key(sub["id"])["credits_used"], 0)

    def test_round2_backup_strict_validation_and_counters(self):
        client = TestClient(app.app)
        app.store.webhook = {"enabled": True, "url": "https://example.com/hook", "format": "generic"}
        # Empty webhook url while existing webhook enabled must fail 400
        self.assertEqual(client.post("/admin/backup/import", headers=self._headers(), json={
            "format": "muse2api-backup-v1",
            "webhook": {"url": ""},
        }).status_code, 400)
        # Non-dict webhook must fail 400
        self.assertEqual(client.post("/admin/backup/import", headers=self._headers(), json={
            "format": "muse2api-backup-v1",
            "webhook": "bad",
        }).status_code, 400)
        # Negative credits_used must fail 400
        self.assertEqual(client.post("/admin/backup/import", headers=self._headers(), json={
            "format": "muse2api-backup-v1",
            "api_keys": [{"id": "k1", "key": "m2a_k1_12345678", "credits_used": -5}],
        }).status_code, 400)
        # Replace mode with malformed api_keys entry fails closed (400)
        self.assertEqual(client.post("/admin/backup/import", headers=self._headers(), json={
            "format": "muse2api-backup-v1",
            "mode": "replace",
            "include_secrets": True,
            "api_keys": [{"id": "k1"}],
        }).status_code, 400)

    def test_round2_sniff_video_formats_and_ws_length_limit_and_external_url(self):
        self.assertEqual(engine_mod._sniff_mime(b"RIFF\x00\x00\x00\x00AVI \x00\x00"), "video/x-msvideo")
        self.assertEqual(engine_mod._sniff_mime(b"FLV\x01\x05\x00\x00\x00\x09"), "video/x-flv")
        ts_pkt = (b"\x47" + b"\x00" * 187) * 3
        self.assertEqual(engine_mod._sniff_mime(ts_pkt), "video/mp2t")
        self.assertEqual(engine_mod._sniff_mime(b"OggS\x00\x02" + b"\x00" * 22 + b"\x80theora"), "video/ogg")

        # _image_item validates scheme of external_url
        req = app.ImageRequest(prompt="hi")
        it = app._image_item(req, {"filename": "a.png", "kind": "image", "size": 10,
                                   "external_url": "javascript:alert(1)"})
        self.assertTrue(it["url"].endswith("/v1/media/a.png"))

        # WS rejects >64 MiB frame length header
        ws = object.__new__(get_muse_cookie.WS)
        ws._recv_buf = bytearray(bytes([0x81, 0x7F]) + struct.pack(">Q", 100 * 1024 * 1024))
        with self.assertRaises(ConnectionError):
            ws._try_parse_frame()

        # Negative expires_at & empty topup string rejected 400
        with self.assertRaises(HTTPException):
            app._parse_expires_at(-1)
        sub = app.store.add_api_key("tp", "m2a_tp_123", credit_limit=10)
        with self.assertRaises(HTTPException):
            app.topup_apikey(sub["id"], {"add_credits": ""}, _=True)

    # ---------- Round 3 Audit Regressions ----------
    def test_round3_atomic_credit_handoff_and_charge_respects_reserved(self):
        sub = app.store.add_api_key("r3res", "m2a_r3_res_123", credit_limit=5)
        p = {**sub, "is_master": False}
        with app._reserve_credits(p, "image", count=1) as st:
            # Concurrent unreserved _charge_credits must NOT steal reserved credits
            with self.assertRaises(HTTPException) as cm:
                app._charge_credits(p, "chat")
            self.assertEqual(cm.exception.status_code, 429)
            # Atomic commit succeeds using the reserved slot
            app._commit_reserved_credits(p, st, "image", count=1)
            self.assertFalse(st["active"])
        self.assertEqual(app.store.get_api_key(sub["id"])["credits_used"], 5)
        self.assertEqual(app._CREDITS_RESERVED.get(sub["id"], 0), 0)

    def test_round3_backup_no_partial_overwrite_and_replace_webhook_url(self):
        app.store.add_account({"hatch_sess": "orig"}, label="orig-acc")
        app.store.webhook = {"enabled": True, "url": "https://example.com/hook", "format": "generic"}
        # Invalid api_keys must fail BEFORE overwriting accounts
        with self.assertRaises(ValueError):
            app.store.import_backup({
                "format": "muse2api-backup-v1",
                "mode": "replace",
                "include_secrets": True,
                "accounts": [{"id": "new1", "cookies": {"hatch_sess": "new"}}],
                "api_keys": [{"id": "bad-no-key"}],
            }, mode="replace")
        self.assertEqual(len(app.store.accounts), 1)
        self.assertEqual(app.store.accounts[0]["label"], "orig-acc")

        # replace mode webhook enabled without url must NOT fall back to existing url
        client = TestClient(app.app)
        r = client.post("/admin/backup/import", headers=self._headers(), json={
            "format": "muse2api-backup-v1",
            "mode": "replace",
            "include_secrets": True,
            "webhook": {"enabled": True},
        })
        self.assertEqual(r.status_code, 400)

        # merge mode new account normalizes priority & preferred_kinds
        app.store.import_backup({
            "format": "muse2api-backup-v1",
            "accounts": [{"id": "mnew", "cookies": {"hatch_sess": "s2"}, "priority": 999, "preferred_kinds": ["IMAGE", "bad"]}],
        }, mode="merge")
        acc_new = app.store.get_account("mnew")
        self.assertEqual(acc_new["priority"], 100)
        self.assertEqual(acc_new["preferred_kinds"], ["image"])

    def test_round3_sniff_quicktime_atom_size_and_frontend_markers(self):
        # Text/HTML accidentally containing 'free' at offset 4 must NOT sniff as QuickTime
        self.assertIsNone(engine_mod._sniff_mime(b"<!--free--><html>"))
        self.assertIsNone(engine_mod._sniff_mime(b"the free software"))
        # Valid minimal QuickTime atom size
        self.assertEqual(engine_mod._sniff_mime(b"\x00\x00\x00\x10free" + b"\x00" * 8), "video/quicktime")

        html = (ROOT / "admin.html").read_text(encoding="utf-8")
        for marker in (
            "if ($('analyticsFailReasons')) $('analyticsFailReasons').innerHTML = '';",
            "if ($('analyticsDailyChart')) $('analyticsDailyChart').innerHTML = '';",
            "if ($('anAccBody')) $('anAccBody').innerHTML = '';",
            "if (!_canvasInfo || _canvasInfo.mode !== 'embedded') {",
        ):
            self.assertIn(marker, html, f"Missing Round 3 marker in admin.html: {marker}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
