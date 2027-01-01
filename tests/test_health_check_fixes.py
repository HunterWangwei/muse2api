"""Offline regression tests for bugs fixed during the full-site health check."""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

HOME = tempfile.TemporaryDirectory()
os.environ.update(
    MUSE2API_HOME=HOME.name,
    MUSE2API_PROFILE_ROOT=HOME.name,
    MUSE2API_KEY="hc-test-key",
    MUSE2API_AUTO_UPDATE="0",
)

import app  # noqa: E402
import engine as E  # noqa: E402
import proxy as proxy_mod  # noqa: E402
from store import Store  # noqa: E402


async def _asgi_request(method: str, path: str, headers: dict[str, str] | None = None,
                        body: bytes = b"") -> tuple[int, dict[str, str], bytes]:
    hdrs = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in (headers or {}).items()]
    sent = False
    done_ev = asyncio.Event()

    async def receive():
        nonlocal sent
        if sent:
            await done_ev.wait()
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    status = 0
    resp_headers: dict[str, str] = {}
    chunks: list[bytes] = []

    async def send(msg):
        nonlocal status
        if msg["type"] == "http.response.start":
            status = msg["status"]
            for k, v in msg.get("headers", []):
                resp_headers[k.decode("latin-1").lower()] = v.decode("latin-1")
        elif msg["type"] == "http.response.body":
            chunks.append(msg.get("body", b""))
            if not msg.get("more_body", False):
                done_ev.set()

    raw_path, _, qs = path.partition("?")
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "path": raw_path,
        "raw_path": raw_path.encode("ascii"),
        "query_string": qs.encode("ascii"),
        "headers": hdrs,
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 18610),
        "scheme": "http",
    }
    await app.app(scope, receive, send)
    return status, resp_headers, b"".join(chunks)


class HealthCheckRegressionTests(unittest.TestCase):
    def test_persist_env_rejects_newline_and_invalid_key(self):
        with self.assertRaises(ValueError):
            app._persist_env("GITHUB_TOKEN", "ghp_ok\nMUSE2API_KEY=evil")
        with self.assertRaises(ValueError):
            app._persist_env("GITHUB_TOKEN", "ghp_ok\r\nMUSE2API_KEY=evil")
        with self.assertRaises(ValueError):
            app._persist_env("GITHUB_TOKEN", "ghp_ok\x00evil")
        with self.assertRaises(ValueError):
            app._persist_env("BAD-KEY", "value")

    def test_update_check_and_repo_status_require_auth(self):
        for ep in ("/admin/update/check", "/admin/repo/status"):
            status, _, _ = asyncio.run(_asgi_request("GET", ep))
            self.assertEqual(status, 401, ep)

    def test_repo_push_rejects_newline_token(self):
        body = json.dumps({"github_token": "ghp_abc\nMUSE2API_KEY=hacked"}).encode()
        status, _, _ = asyncio.run(_asgi_request(
            "POST", "/admin/repo/push",
            headers={"Authorization": "Bearer hc-test-key", "Content-Type": "application/json"},
            body=body,
        ))
        self.assertEqual(status, 400)

    def test_tarball_upgrade_blocks_case_variant_protected_paths(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            for member_name in (
                "repo-main/.ENV",
                "repo-main/.env.production",
                "repo-main/Data/accounts.json",
                "repo-main/.GIT/config",
                "repo-main/.env.example",
                "repo-main/version.json",
            ):
                data = b"payload"
                ti = tarfile.TarInfo(member_name)
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
        tar_bytes = buf.getvalue()

        class FakeResp:
            status_code = 200
            content = tar_bytes

        with tempfile.TemporaryDirectory() as td:
            upgrade_dir = Path(td)
            with patch.object(app, "MANAGED_DEPLOYMENT", False), \
                 patch.object(app, "BASE_DIR", str(upgrade_dir)), \
                 patch.object(app.store, "has_active_tasks", return_value=False), \
                 patch.object(app.GEN_LOCK, "locked", return_value=False), \
                 patch.object(app, "_ensure_git_repo", side_effect=RuntimeError("force tarball")), \
                 patch.object(app, "_git", side_effect=RuntimeError("force tarball")), \
                 patch.object(app, "_check_update_sync", return_value={
                     "remote_commit": "a" * 40, "remote_version": "1.6.23",
                     "local_version": "1.6.22", "remote_sha": "a" * 7,
                 }), \
                 patch.object(app, "_github_update_get", return_value=FakeResp()):
                res = app._upgrade_from_github_sync()
            self.assertEqual(res["via"], "tarball")
            self.assertTrue((upgrade_dir / "version.json").is_file())
            self.assertTrue((upgrade_dir / ".env.example").is_file())
            self.assertFalse((upgrade_dir / ".ENV").exists())
            self.assertFalse((upgrade_dir / ".env.production").exists())
            self.assertFalse((upgrade_dir / "Data" / "accounts.json").exists())
            self.assertFalse((upgrade_dir / ".GIT" / "config").exists())

    def test_anthropic_messages_error_uses_anthropic_schema(self):
        status, _, body = asyncio.run(_asgi_request(
            "POST", "/v1/messages",
            headers={"Content-Type": "application/json"},
            body=b'{"model":"muse-spark","messages":[]}',
        ))
        self.assertEqual(status, 401)
        data = json.loads(body)
        self.assertEqual(data.get("type"), "error")
        self.assertEqual(data["error"].get("type"), "authentication_error")

    def test_timeout_bounds_on_video_chat_responses(self):
        for cls in (app.VideoRequest, app.ChatRequest, app.ResponsesRequest):
            kw = {"prompt": "hi"} if cls is app.VideoRequest else {}
            with self.assertRaises(Exception):
                cls(**kw, timeout=0)
            with self.assertRaises(Exception):
                cls(**kw, timeout=999999)

    def test_b64_json_missing_file_returns_404(self):
        req = app.ImageRequest(prompt="test", response_format="b64_json")
        with self.assertRaises(app.HTTPException) as ctx:
            app._image_response(req, {
                "filename": "does-not-exist-xyz.png",
                "path": os.path.join(HOME.name, "does-not-exist-xyz.png"),
                "kind": "image",
                "size": 123,
            })
        self.assertEqual(ctx.exception.status_code, 404)

    def test_multipart_file_timeout_returns_400(self):
        boundary = "----m2aboundary"
        raw_body = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="prompt"\r\n\r\nhello\r\n'
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="timeout"; filename="t.txt"\r\n'
            "Content-Type: text/plain\r\n\r\n10\r\n"
            f"--{boundary}--\r\n"
        ).encode()
        status, _, _ = asyncio.run(_asgi_request(
            "POST", "/v1/images/edits",
            headers={
                "Authorization": "Bearer hc-test-key",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
            },
            body=raw_body,
        ))
        self.assertEqual(status, 400)

    def test_store_stats_does_not_double_count_expired(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = type("Cfg", (), {
                "accounts_file": os.path.join(td, "accounts.json"),
                "tasks_file": os.path.join(td, "tasks.json"),
            })()
            st = Store(cfg)
            now = int(time.time())
            a1 = st.add_account({"hatch_sess": "s1", "hatch_vml": "v1"}, "expired",
                                cookies_exp={"hatch_vml": now - 3600})
            a2 = st.add_account({"hatch_sess": "s2", "hatch_vml": "v2"}, "soon",
                                cookies_exp={"hatch_vml": now + 3600})
            self.assertIsNotNone(a1)
            self.assertIsNotNone(a2)
            stats = st.stats()
            self.assertEqual(stats["expired"], 1)
            self.assertEqual(stats["expiring"], 1)

    def test_store_weekly_reset_handles_leap_day(self):
        ts = Store._weekly_reset_ts({"quota": {"weekly_reset": "Feb 29"}})
        self.assertGreater(ts, 0)

    def test_proxy_request_proxies_handles_none_credentials(self):
        p = proxy_mod.request_proxies({"server": "http://127.0.0.1:8080", "username": None, "password": None})
        self.assertEqual(p["proxies"]["http"], "http://127.0.0.1:8080")

    def test_engine_quota_exhausted_with_trailing_question(self):
        msg = "本周视频额度已耗尽，明天恢复。需要我先写脚本吗？"
        self.assertTrue(E.MuseEngine._media_quota_exhausted(msg))
        self.assertFalse(E.MuseEngine._media_quota_exhausted("我的视频额度已耗尽了吗？"))

    def test_engine_refusal_text_long_line_matches_region(self):
        long_line = "视频生成失败：" + ("当前任务因" * 40) + "您所在地区不支持该视频功能"
        out = E.MuseEngine._media_refusal_text(long_line, "video")
        self.assertTrue(out.startswith("视频生成失败："), out)

    def test_tasks_js_has_no_inline_deltask_onclick(self):
        tasks_js = (ROOT / "web" / "js" / "tasks.js").read_text(encoding="utf-8")
        self.assertNotIn("onclick=\"delTask(", tasks_js)
        self.assertIn("data-del-task=", tasks_js)
        self.assertIn("encodeURIComponent(id)", tasks_js)

    def test_build_admin_path_escape_prefix_blocked(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("build_admin", ROOT / "tools" / "build_admin.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with self.assertRaises(ValueError):
            mod._read_part("../web-secret/secret.html")

    def test_anthropic_image_extraction_and_timeout_bounds(self):
        refs = app._extract_anthropic_images([
            {"role": "user", "content": [
                {"type": "text", "text": "describe"},
                {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}},
                {"type": "image", "source": {"type": "url", "url": "https://example.com/a.png"}},
                {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": ""}},
            ]},
        ])
        self.assertEqual(refs, ["data:image/png;base64,AAAA", "https://example.com/a.png"])
        with self.assertRaises(Exception):
            app.AnthropicMessagesRequest(timeout=0)
        with self.assertRaises(Exception):
            app.AnthropicMessagesRequest(timeout=9999)
        req = app.AnthropicMessagesRequest(timeout=120)
        self.assertEqual(req.timeout, 120)

    def test_admin_tasks_returns_total_and_truncated(self):
        with patch.object(app.store, "list_tasks", return_value=[{"id": "t1"}]), \
             patch.object(app.store, "task_count", return_value=5):
            status, _, body = asyncio.run(_asgi_request(
                "GET", "/admin/tasks",
                headers={"Authorization": "Bearer hc-test-key"},
            ))
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["total"], 5)
        self.assertTrue(data["truncated"])
        self.assertEqual(len(data["tasks"]), 1)

    def test_runtime_version_matches_metadata(self):
        ver = json.loads((ROOT / "version.json").read_text(encoding="utf-8"))["version"]
        self.assertRegex(ver, r"^[0-9]+[.][0-9]+[.][0-9]+$")
        self.assertEqual(app._runtime_app_version(), ver)

    def test_clear_all_video_cooldowns_endpoint(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = type("Cfg", (), {
                "accounts_file": os.path.join(td, "accounts.json"),
                "tasks_file": os.path.join(td, "tasks.json"),
            })()
            st = Store(cfg)
            a1 = st.add_account({"hatch_sess": "s1"}, "a1")
            a2 = st.add_account({"hatch_sess": "s2"}, "a2")
            a1["video_cooldown_until"] = int(time.time()) + 3600
            a2["video_cooldown_until"] = int(time.time()) - 10
            with patch.object(app, "store", st):
                status, _, body = asyncio.run(_asgi_request(
                    "POST", "/admin/accounts/clear-cooldowns",
                    headers={"Authorization": "Bearer hc-test-key"},
                ))
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), {"ok": True, "cleared": 1})
            self.assertEqual(a1["video_cooldown_until"], 0)

    def test_admin_status_includes_runtime_metrics(self):
        status, _, body = asyncio.run(_asgi_request(
            "GET", "/admin/status",
            headers={"Authorization": "Bearer hc-test-key"},
        ))
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["version"], app._runtime_app_version())
        self.assertIn("uptime_sec", data)
        self.assertIn("concurrency", data)
        self.assertIn("active_tasks", data)
        self.assertIn("media_bytes", data)

    def test_harvest_cookies_handles_malformed_max_age_and_tracks_deletions(self):
        class FakeRawHeaders:
            def getlist(self, name):
                return [
                    "foo=bar; Max-Age=--1",
                    "old_tok=; Max-Age=0",
                ]
        fake_resp = type("Resp", (), {"raw": type("Raw", (), {"headers": FakeRawHeaders()})()})()
        cur = {"old_tok": "stale"}
        exp = {"old_tok": 9999999999}
        deleted: set[str] = set()
        E.MuseEngine._harvest_response_cookies(fake_resp, cur, exp, deleted_keys=deleted)
        self.assertEqual(cur.get("foo"), "bar")
        self.assertNotIn("old_tok", cur)
        self.assertIn("old_tok", deleted)

    def test_mailtm_extract_otp_prefers_non_year_code(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("mailtm_otp", ROOT / "tools" / "mailtm_otp.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertEqual(mod.extract_otp_code("Copyright 2026 - Your code is 482913"), "482913")
        self.assertEqual(mod.extract_otp_code("Your code is 2026"), "2026")

    def test_cdp_http_json_raises_on_http_error(self):
        import cdp as cdp_mod
        class BadResp:
            def raise_for_status(self):
                raise RuntimeError("500 error")
            def json(self):
                return {}
        with patch("requests.get", return_value=BadResp()):
            with self.assertRaises(RuntimeError):
                cdp_mod.http_json("http://127.0.0.1:9/json/version")

    def test_thumbnails_allows_double_dot_inside_filename(self):
        import thumbnails as th
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(FileNotFoundError):
                th.video_thumbnail(td, td, "clip..final.mp4")
            with self.assertRaises(ValueError):
                th.video_thumbnail(td, td, "..")
            with self.assertRaises(ValueError):
                th.video_thumbnail(td, td, ".hidden.mp4")

    def test_round2_ui_features_present(self):
        play_html = (ROOT / "web" / "partials" / "tab-play.html").read_text(encoding="utf-8")
        pool_html = (ROOT / "web" / "partials" / "tab-pool.html").read_text(encoding="utf-8")
        settings_html = (ROOT / "web" / "partials" / "tab-settings.html").read_text(encoding="utf-8")
        self.assertIn('id="chatPrompt"', play_html)
        self.assertIn('id="poolSearch"', pool_html)
        self.assertIn('id="poolFilter"', pool_html)
        self.assertIn('id="btnClearAllCooldowns"', pool_html)
        self.assertIn('id="rtUptime"', settings_html)

    def test_clear_only_failed_tasks_preserves_other_states(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = type("Cfg", (), {
                "accounts_file": os.path.join(td, "accounts.json"),
                "tasks_file": os.path.join(td, "tasks.json"),
            })()
            st = Store(cfg)
            t_ok = st.create_task("image", "ok")
            st.update_task(t_ok["id"], status="completed")
            t_run = st.create_task("video", "run")
            st.update_task(t_run["id"], status="processing")
            t_fail = st.create_task("image", "fail")
            st.update_task(t_fail["id"], status="failed")
            with patch.object(app, "store", st):
                status, _, body = asyncio.run(_asgi_request(
                    "POST", "/admin/tasks/clear",
                    headers={"Authorization": "Bearer hc-test-key", "Content-Type": "application/json"},
                    body=json.dumps({"only_failed": True}).encode(),
                ))
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), {"removed": 1})
            self.assertNotIn(t_fail["id"], st.tasks)
            self.assertIn(t_ok["id"], st.tasks)
            self.assertIn(t_run["id"], st.tasks)

    def test_storage_cleanup_endpoint(self):
        with patch.object(app, "_cleanup_storage_sync", return_value={"removed_temp": 2, "removed_media": 1}) as cleanup:
            status, _, body = asyncio.run(_asgi_request(
                "POST", "/admin/storage/cleanup?include_media=false",
                headers={"x-api-key": os.environ["MUSE2API_KEY"]},
            ))
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"ok": True, "removed_temp": 2, "removed_media": 1})
        cleanup.assert_called_once_with(include_media=False)

    def test_storage_preview_auth_and_read_only_mode(self):
        route = "/admin/storage/cleanup/preview?include_media=true"
        with patch.object(app, "_cleanup_storage_sync", return_value={"eligible_media": 1}) as cleanup:
            self.assertEqual(asyncio.run(_asgi_request("GET", route))[0], 401)
            cleanup.assert_not_called()
            status, _, body = asyncio.run(_asgi_request(
                "GET", route, headers={"x-api-key": os.environ["MUSE2API_KEY"]},
            ))
        self.assertEqual((status, json.loads(body)), (200, {"eligible_media": 1}))
        cleanup.assert_called_once_with(preview=True, include_media=True)

    def test_storage_cleanup_preserves_active_downloads_and_counts_real_removals(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            downloads, media, thumbs = (root / name for name in ("downloads", "media", "thumbnails"))
            for path in (downloads, media, thumbs):
                path.mkdir()
            cfg = SimpleNamespace(download_dir=str(downloads), media_dir=str(media), data_dir=td,
                                  download_temp_ttl=7200, media_retention_days=1)
            old = time.time() - 3 * 86400
            active = downloads / "context-active"
            abandoned = downloads / "context-abandoned"
            blocked = downloads / "context-blocked"
            for path in (active, abandoned, blocked):
                path.mkdir()
                os.utime(path, (old, old))
            original = media / "老视频.mp4"
            hidden = media / ".metadata"
            recent = media / "recent.mp4"
            linked = thumbs / (hashlib.sha256(original.name.encode()).hexdigest() + "-1-2-3.jpg")
            orphan = thumbs / ("a" * 64 + "-1-2-3.jpg")
            loose = thumbs / ("b" * 64 + "-unrelated.jpg")
            for path in (original, hidden, recent, linked, orphan, loose):
                path.write_bytes(b"fixture")
                if path != recent:
                    os.utime(path, (old, old))
            rmtree = app.shutil.rmtree

            def remove(path):
                if Path(path) == blocked:
                    raise PermissionError("fixture access denied")
                return rmtree(path)

            with patch.object(app, "CFG", cfg), patch.object(app.engine, "active_download_dirs", return_value={str(active)}):
                scoped = app._cleanup_storage_sync(preview=True, include_media=False)
                self.assertEqual((scoped["eligible_temp"], scoped["eligible_media"], scoped["eligible_thumbs"]), (2, 0, 1))
                preview = app._cleanup_storage_sync(preview=True)
                self.assertEqual(preview["eligible_media"], 1)
                self.assertTrue(all(path.exists() for path in (abandoned, original, orphan)))
                with patch.object(app.shutil, "rmtree", side_effect=remove):
                    result = app._cleanup_storage_sync(include_media=False)
                self.assertEqual(result, {"removed_temp": 1, "removed_media": 0, "removed_thumbs": 1, "protected_favorites": 0, "failures": 1})
                self.assertTrue(all(path.exists() for path in (active, blocked, original, linked, hidden, recent, loose)))
                result = app._cleanup_storage_sync()
                self.assertEqual(result, {"removed_temp": 1, "removed_media": 1, "removed_thumbs": 0, "protected_favorites": 0, "failures": 0})
                self.assertTrue(all(path.exists() for path in (active, hidden, recent, loose)))
                self.assertFalse(any(path.exists() for path in (abandoned, blocked, original, linked, orphan)))

    def test_storage_listing_tolerates_files_removed_during_scan(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td, "keep.mp4")
            path.write_bytes(b"fixture")
            vanished = SimpleNamespace(name="gone.mp4", path=str(Path(td, "gone.mp4")),
                                      stat=unittest.mock.Mock(side_effect=FileNotFoundError))
            with os.scandir(td) as entries:
                kept = next(entries)
                scan = unittest.mock.MagicMock()
                scan.__enter__.return_value = iter([vanished, kept])
                cfg = SimpleNamespace(media_dir=td, api_key=app.CFG.api_key, public_base="")
                with patch.object(app, "CFG", cfg), patch.object(app.os, "scandir", return_value=scan):
                    status, _, body = asyncio.run(_asgi_request(
                        "GET", "/admin/media", headers={"x-api-key": os.environ["MUSE2API_KEY"]},
                    ))
            self.assertEqual(status, 200)
            self.assertEqual([item["name"] for item in json.loads(body)["media"]], [path.name])

    def test_delete_busy_account_returns_409(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = type("Cfg", (), {
                "accounts_file": os.path.join(td, "accounts.json"),
                "tasks_file": os.path.join(td, "tasks.json"),
            })()
            st = Store(cfg)
            acc = st.add_account({"hatch_sess": "s1"}, "busy")
            with patch.object(app, "store", st):
                with app.ACCOUNT_POOL.cond:
                    app.ACCOUNT_POOL.busy_accounts.add(acc["id"])
                try:
                    status, _, _ = asyncio.run(_asgi_request(
                        "DELETE", f"/admin/accounts/{acc['id']}",
                        headers={"Authorization": "Bearer hc-test-key"},
                    ))
                finally:
                    with app.ACCOUNT_POOL.cond:
                        app.ACCOUNT_POOL.busy_accounts.discard(acc["id"])
            self.assertEqual(status, 409)

    def test_clear_tasks_preserves_active_tasks(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = type("Cfg", (), {
                "accounts_file": os.path.join(td, "accounts.json"),
                "tasks_file": os.path.join(td, "tasks.json"),
            })()
            st = Store(cfg)
            t_done = st.create_task("image", "done")
            st.update_task(t_done["id"], status="completed")
            t_fail = st.create_task("image", "fail")
            st.update_task(t_fail["id"], status="failed")
            t_queue = st.create_task("video", "queued")
            t_run = st.create_task("video", "running")
            st.update_task(t_run["id"], status="processing")
            removed = st.clear_tasks(keep=0)
            self.assertEqual(removed, 2)
            self.assertNotIn(t_done["id"], st.tasks)
            self.assertNotIn(t_fail["id"], st.tasks)
            self.assertIn(t_queue["id"], st.tasks)
            self.assertIn(t_run["id"], st.tasks)

    def test_delete_task_never_removes_active_records(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = type("Cfg", (), {
                "accounts_file": os.path.join(td, "accounts.json"),
                "tasks_file": os.path.join(td, "tasks.json"),
            })()
            st = Store(cfg)
            with patch.object(app, "store", st), patch.object(app, "_record_audit") as audit:
                for task_status in ("queued", "processing", "pending", "running", "completed"):
                    tid = st.create_task("video", "test")["id"]
                    st.update_task(tid, status=task_status)
                    path = f"/admin/tasks/{tid}"
                    headers = {"x-api-key": os.environ["MUSE2API_KEY"]}
                    status, _, _ = asyncio.run(_asgi_request("DELETE", path, headers=headers))
                    if task_status != "completed":
                        self.assertEqual(status, 409)
                        self.assertEqual(Store(cfg).get_task(tid)["status"], task_status)
                    else:
                        self.assertEqual(status, 200)
                        self.assertIsNone(Store(cfg).get_task(tid))
                        status, _, _ = asyncio.run(_asgi_request("DELETE", path, headers=headers))
                        self.assertEqual(status, 404)
                        audit.assert_called_once_with("task_deleted", "删除任务记录", target=tid)

    def test_round5_ui_features_present(self):
        admin_html = (ROOT / "admin.html").read_text(encoding="utf-8")
        for needle in (
            "mediaSearch",
            "data-preview-image",
            "playApiKey",
            "imgModel",
            "vidModel",
            "fmtDateLocal",
        ):
            self.assertIn(needle, admin_html)

    def test_safe_media_path_allows_double_dot_and_blocks_traversal(self):
        with tempfile.TemporaryDirectory() as td:
            fake_cfg = type("Cfg", (), {"media_dir": td, "api_key": "hc-test-key"})()
            with patch.object(app, "CFG", fake_cfg):
                ok_path = app._safe_media_path("clip..final.mp4")
                self.assertTrue(ok_path.endswith("clip..final.mp4"))
                for bad in ("..", "../a.mp4", ".hidden.mp4", "a/b.mp4", "a\\b.mp4"):
                    with self.assertRaises(app.HTTPException) as ctx:
                        app._safe_media_path(bad)
                    self.assertEqual(ctx.exception.status_code, 400, bad)

    def test_delete_account_clears_proxy_receipt(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = type("Cfg", (), {
                "accounts_file": os.path.join(td, "accounts.json"),
                "tasks_file": os.path.join(td, "tasks.json"),
            })()
            st = Store(cfg)
            acc = st.add_account({"hatch_sess": "s1"}, "del-me")
            app._PROXY_TEST_RECEIPTS[acc["id"]] = {"ts": time.time()}
            with patch.object(app, "store", st):
                status, _, _ = asyncio.run(_asgi_request(
                    "DELETE", f"/admin/accounts/{acc['id']}",
                    headers={"Authorization": "Bearer hc-test-key"},
                ))
            self.assertEqual(status, 200)
            self.assertNotIn(acc["id"], app._PROXY_TEST_RECEIPTS)

    def test_round6_ui_features_present(self):
        admin_html = (ROOT / "admin.html").read_text(encoding="utf-8")
        for needle in (
            "btnQuotaAll",
            "queryAllQuotas",
            "resetApiKeyUsage",
            "_poolRenderDeferred",
        ):
            self.assertIn(needle, admin_html)

    def test_video_queue_admission_cap_returns_429(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = type("Cfg", (), {
                "accounts_file": os.path.join(td, "accounts.json"),
                "tasks_file": os.path.join(td, "tasks.json"),
            })()
            st = Store(cfg)
            st.add_account({"hatch_sess": "s1"}, "v-acc")
            for i in range(app.MAX_VIDEO_QUEUE):
                st.create_task("video", f"queued-{i}")
            with patch.object(app, "store", st):
                status, _, _ = asyncio.run(_asgi_request(
                    "POST", "/v1/videos",
                    headers={"Authorization": "Bearer hc-test-key", "Content-Type": "application/json"},
                    body=json.dumps({"prompt": "overflow", "model": "muse-video"}).encode(),
                ))
            self.assertEqual(status, 429)

    def test_round7_ui_features_present(self):
        admin_html = (ROOT / "admin.html").read_text(encoding="utf-8")
        for needle in (
            "data-copy-media",
            "data-reuse-task",
            "Copy link",
            "Batch check quotas",
            "Reset quota",
        ):
            self.assertIn(needle, admin_html)

    def test_env_int_handles_blank_and_invalid_values(self):
        import config
        with patch.dict(os.environ, {"TEST_INT_VAR": ""}, clear=False):
            self.assertEqual(config._env_int("TEST_INT_VAR", 42), 42)
        with patch.dict(os.environ, {"TEST_INT_VAR": "abc"}, clear=False):
            self.assertEqual(config._env_int("TEST_INT_VAR", 42), 42)
        with patch.dict(os.environ, {"TEST_INT_VAR": "100"}, clear=False):
            self.assertEqual(config._env_int("TEST_INT_VAR", 42), 100)
        with patch.dict(os.environ, {"TEST_INT_VAR": "0"}, clear=False):
            self.assertEqual(config._env_int("TEST_INT_VAR", 42, min_val=5), 5)

    def test_admin_diagnostics_endpoint_redacts_secrets(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = type("Cfg", (), {
                "accounts_file": os.path.join(td, "accounts.json"),
                "tasks_file": os.path.join(td, "tasks.json"),
                "api_keys_file": os.path.join(td, "api_keys.json"),
            })()
            st = Store(cfg)
            st.add_account({"hatch_sess": "super-secret-cookie"}, "diag-acc")
            st.add_api_key("diag-sub", "super-secret-subkey-1234")
            with patch.object(app, "store", st):
                status, _, body = asyncio.run(_asgi_request(
                    "GET", "/admin/diagnostics",
                    headers={"Authorization": "Bearer hc-test-key"},
                ))
            self.assertEqual(status, 200)
            text = body.decode("utf-8")
            self.assertNotIn("super-secret-cookie", text)
            self.assertNotIn("super-secret-subkey-1234", text)
            data = json.loads(text)
            for key in ("version", "accounts", "api_keys", "tasks", "storage"):
                self.assertIn(key, data)
            self.assertEqual(data["api_keys"]["total"], 1)

    def test_chat_model_access_checked_before_image_download(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = type("Cfg", (), {
                "accounts_file": os.path.join(td, "accounts.json"),
                "tasks_file": os.path.join(td, "tasks.json"),
                "api_keys_file": os.path.join(td, "api_keys.json"),
            })()
            st = Store(cfg)
            st.add_api_key("img-only", "img-only-secret-9999", allowed_models=["muse-image"])
            payload = {
                "model": "muse-spark",
                "messages": [{
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "describe"},
                        {"type": "image_url", "image_url": {"url": "https://example.com/a.png"}},
                    ],
                }],
            }
            with patch.object(app, "store", st), patch.object(app, "_prepare_reference_images") as mock_prep:
                status, _, _ = asyncio.run(_asgi_request(
                    "POST", "/v1/chat/completions",
                    headers={"Authorization": "Bearer img-only-secret-9999", "Content-Type": "application/json"},
                    body=json.dumps(payload).encode(),
                ))
                mock_prep.assert_not_called()
            self.assertEqual(status, 403)

    def test_round8_ui_features_present(self):
        admin_html = (ROOT / "admin.html").read_text(encoding="utf-8")
        for needle in (
            "taskDetailDialog",
            "btnExportTasks",
            "btnTestAll",
            "btnCopyDiag",
            "copyDiagnostics",
        ):
            self.assertIn(needle, admin_html)

    def test_cdp_send_wraps_closed_socket_error(self):
        import cdp
        import threading
        fake = object.__new__(cdp.CDP)
        fake._id = 0
        fake._lock = threading.Lock()
        fake.timeout = 5.0
        class BrokenWS:
            def send(self, _):
                raise OSError("broken pipe")
        fake.ws = BrokenWS()
        with self.assertRaises(cdp.CDPConnectionClosed):
            fake.send("Runtime.evaluate", {"expression": "1"})

    def test_proxy_relay_accepts_utf8_credentials(self):
        from proxy import HTTPProxyRelay
        relay = HTTPProxyRelay({"server": "http://127.0.0.1:8080", "username": "用户", "password": "密码"})
        try:
            self.assertEqual(relay.username, "用户".encode("utf-8"))
            self.assertEqual(relay.password, "密码".encode("utf-8"))
            self.assertTrue(relay.url.startswith("http://127.0.0.1:"))
        finally:
            relay.close()

    def test_responses_and_messages_check_model_before_image_download(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = type("Cfg", (), {
                "accounts_file": os.path.join(td, "accounts.json"),
                "tasks_file": os.path.join(td, "tasks.json"),
                "api_keys_file": os.path.join(td, "api_keys.json"),
            })()
            st = Store(cfg)
            st.add_api_key("img-only", "img-only-r10-9999", allowed_models=["muse-image"])
            resp_payload = {
                "model": "muse-spark",
                "input": [{
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": "hi"},
                        {"type": "input_image", "image_url": "https://example.com/a.png"},
                    ],
                }],
            }
            msg_payload = {
                "model": "muse-spark",
                "messages": [{
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "hi"},
                        {"type": "image", "source": {"type": "url", "url": "https://example.com/a.png"}},
                    ],
                }],
            }
            with patch.object(app, "store", st), patch.object(app, "_prepare_reference_images") as mock_prep:
                st_r, _, _ = asyncio.run(_asgi_request(
                    "POST", "/v1/responses",
                    headers={"Authorization": "Bearer img-only-r10-9999", "Content-Type": "application/json"},
                    body=json.dumps(resp_payload).encode(),
                ))
                st_m, _, _ = asyncio.run(_asgi_request(
                    "POST", "/v1/messages",
                    headers={"Authorization": "Bearer img-only-r10-9999", "Content-Type": "application/json"},
                    body=json.dumps(msg_payload).encode(),
                ))
                mock_prep.assert_not_called()
            self.assertEqual(st_r, 403)
            self.assertEqual(st_m, 403)

    def test_disable_error_accounts_endpoint(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = type("Cfg", (), {
                "accounts_file": os.path.join(td, "accounts.json"),
                "tasks_file": os.path.join(td, "tasks.json"),
            })()
            st = Store(cfg)
            a_ok = st.add_account({"hatch_sess": "s1"}, "ok-acc")
            st.mark(a_ok["id"], True, "ok")
            a_bad = st.add_account({"hatch_sess": "s2"}, "bad-acc")
            st.mark(a_bad["id"], False, "expired")
            with patch.object(app, "store", st):
                status, _, body = asyncio.run(_asgi_request(
                    "POST", "/admin/accounts/disable-error",
                    headers={"Authorization": "Bearer hc-test-key"},
                ))
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), {"ok": True, "disabled": 1})
            self.assertTrue(st.get_account(a_ok["id"])["enabled"])
            self.assertFalse(st.get_account(a_bad["id"])["enabled"])

    def test_round10_ui_features_present(self):
        admin_html = (ROOT / "admin.html").read_text(encoding="utf-8")
        for needle in ("rotateApiKey", "btnDisableErrorAccs", "disableErrorAccounts"):
            self.assertIn(needle, admin_html)

    def test_security_headers_and_media_svg_sandbox(self):
        status, headers, _ = asyncio.run(_asgi_request(
            "GET", "/admin/status",
            headers={"Authorization": "Bearer hc-test-key"},
        ))
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(headers.get("x-frame-options"), "DENY")
        self.assertEqual(headers.get("referrer-policy"), "no-referrer")
        self.assertEqual(headers.get("cache-control"), "no-store")

        with tempfile.TemporaryDirectory() as td:
            Path(td, "evil.svg").write_text("<svg><script>alert(1)</script></svg>", encoding="utf-8")
            fake_cfg = type("Cfg", (), {"media_dir": td, "api_key": "hc-test-key"})()
            with patch.object(app, "CFG", fake_cfg):
                st_m, hdr_m, _ = asyncio.run(_asgi_request("GET", "/v1/media/evil.svg"))
            self.assertEqual(st_m, 200)
            self.assertEqual(hdr_m.get("content-security-policy"), "default-src 'none'; sandbox")
            self.assertIn("application/octet-stream", hdr_m.get("content-type", ""))

    def test_auth_bruteforce_rate_limit_returns_429(self):
        orig_limit = app.CFG.auth_fail_limit
        app._AUTH_FAIL_BUCKETS.clear()
        try:
            with patch.object(app.CFG, "auth_fail_limit", 2):
                st1, _, _ = asyncio.run(_asgi_request("GET", "/admin/status", headers={"Authorization": "Bearer bad-1"}))
                st2, _, _ = asyncio.run(_asgi_request("GET", "/admin/status", headers={"Authorization": "Bearer bad-2"}))
                st3, hdr3, _ = asyncio.run(_asgi_request("GET", "/admin/status", headers={"Authorization": "Bearer bad-3"}))
                self.assertEqual(st1, 401)
                self.assertEqual(st2, 401)
                self.assertEqual(st3, 429)
                self.assertTrue(hdr3.get("retry-after"))
        finally:
            app._AUTH_FAIL_BUCKETS.clear()
            app.CFG.auth_fail_limit = orig_limit

    def test_admin_audit_log_records_events_without_secrets(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = type("Cfg", (), {
                "accounts_file": os.path.join(td, "accounts.json"),
                "tasks_file": os.path.join(td, "tasks.json"),
                "api_keys_file": os.path.join(td, "api_keys.json"),
            })()
            st = Store(cfg)
            app._AUDIT_LOG.clear()
            with patch.object(app, "store", st):
                st_c, _, body_c = asyncio.run(_asgi_request(
                    "POST", "/admin/apikeys",
                    headers={"Authorization": "Bearer hc-test-key", "Content-Type": "application/json"},
                    body=json.dumps({"name": "AuditKey", "key": "audit-secret-xyz-123"}).encode(),
                ))
                self.assertEqual(st_c, 200)
                kid = json.loads(body_c)["api_key"]["id"]
                st_r, _, _ = asyncio.run(_asgi_request(
                    "POST", f"/admin/apikeys/{kid}/rotate",
                    headers={"Authorization": "Bearer hc-test-key"},
                ))
                self.assertEqual(st_r, 200)
                st_a, _, body_a = asyncio.run(_asgi_request(
                    "GET", "/admin/audit?limit=10",
                    headers={"Authorization": "Bearer hc-test-key"},
                ))
            self.assertEqual(st_a, 200)
            text = body_a.decode("utf-8")
            self.assertNotIn("audit-secret-xyz-123", text)
            events = [e["event"] for e in json.loads(text)["events"]]
            self.assertIn("subkey_created", events)
            self.assertIn("subkey_rotated", events)

    def test_round11_ui_features_present(self):
        admin_html = (ROOT / "admin.html").read_text(encoding="utf-8")
        for needle in ("auditLogPanel", "loadAuditLog", "auditBody"):
            self.assertIn(needle, admin_html)

    def test_server_logs_endpoint_redacts_secrets_and_filters(self):
        with app._LOG_BUFFER_LOCK:
            app._LOG_BUFFER.clear()
        try:
            app.log.info("token=m2a_secretkey123456789 Bearer abcdefghijkl hatch_sess=sess_secret_999 http://user:pass@proxy:8080")
            app.log.warning("warning marker alpha")
            app.log.error("error marker beta")
            st, _, body = asyncio.run(_asgi_request(
                "GET", "/admin/logs?limit=20",
                headers={"Authorization": "Bearer hc-test-key"},
            ))
            self.assertEqual(st, 200)
            text = body.decode("utf-8")
            for secret in ("m2a_secretkey123456789", "abcdefghijkl", "sess_secret_999", "user:pass@"):
                self.assertNotIn(secret, text)
            st_w, _, body_w = asyncio.run(_asgi_request(
                "GET", "/admin/logs?level=WARNING&q=alpha",
                headers={"Authorization": "Bearer hc-test-key"},
            ))
            self.assertEqual(st_w, 200)
            logs_w = json.loads(body_w)["logs"]
            self.assertEqual(len(logs_w), 1)
            self.assertIn("alpha", logs_w[0]["message"])
        finally:
            with app._LOG_BUFFER_LOCK:
                app._LOG_BUFFER.clear()

    def test_account_note_patch_and_enable_all_endpoint(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = type("Cfg", (), {
                "accounts_file": os.path.join(td, "accounts.json"),
                "tasks_file": os.path.join(td, "tasks.json"),
            })()
            st = Store(cfg)
            a1 = st.add_account({"hatch_sess": "s1"}, "a1")
            a2 = st.add_account({}, "empty")
            st.update_account(a1["id"], enabled=False)
            st.update_account(a2["id"], enabled=False)
            with patch.object(app, "store", st):
                st_p, _, body_p = asyncio.run(_asgi_request(
                    "PATCH", f"/admin/accounts/{a1['id']}",
                    headers={"Authorization": "Bearer hc-test-key", "Content-Type": "application/json"},
                    body=json.dumps({"note": "US proxy node 1"}).encode(),
                ))
                self.assertEqual(st_p, 200)
                self.assertEqual(json.loads(body_p)["note"], "US proxy node 1")
                st_e, _, body_e = asyncio.run(_asgi_request(
                    "POST", "/admin/accounts/enable-all",
                    headers={"Authorization": "Bearer hc-test-key"},
                ))
                self.assertEqual(st_e, 200)
                self.assertEqual(json.loads(body_e), {"ok": True, "enabled": 1})
                self.assertTrue(st.get_account(a1["id"])["enabled"])
                self.assertFalse(st.get_account(a2["id"])["enabled"])

    def test_round12_ui_features_present(self):
        admin_html = (ROOT / "admin.html").read_text(encoding="utf-8")
        for needle in (
            "serverLogPanel",
            "loadServerLogs",
            "imgRefs",
            "vidRefs",
            "auditCategoryFilter",
            "btnEnableAllAccs",
            "editNote",
        ):
            self.assertIn(needle, admin_html)

    def test_webhook_config_ssrf_guard_and_test_delivery(self):
        import socket
        import types
        with tempfile.TemporaryDirectory() as td:
            cfg = type("Cfg", (), {
                "accounts_file": os.path.join(td, "accounts.json"),
                "tasks_file": os.path.join(td, "tasks.json"),
                "api_keys_file": os.path.join(td, "api_keys.json"),
                "webhook_file": os.path.join(td, "webhook.json"),
            })()
            st = Store(cfg)
            with patch.object(app, "store", st), patch.object(app.CFG, "webhook_allow_private", False):
                # Loopback URL blocked
                with patch.object(socket, "getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]):
                    st_bad, _, _ = asyncio.run(_asgi_request(
                        "PUT", "/admin/webhook",
                        headers={"Authorization": "Bearer hc-test-key", "Content-Type": "application/json"},
                        body=json.dumps({"enabled": True, "url": "https://evil.test/hook"}).encode(),
                    ))
                self.assertEqual(st_bad, 400)

                # Public URL saves cleanly and secret is redacted
                pub_info = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
                with patch.object(socket, "getaddrinfo", return_value=pub_info):
                    st_ok, _, body_ok = asyncio.run(_asgi_request(
                        "PUT", "/admin/webhook",
                        headers={"Authorization": "Bearer hc-test-key", "Content-Type": "application/json"},
                        body=json.dumps({
                            "enabled": True,
                            "format": "feishu",
                            "url": "https://open.feishu.cn/hook/abc",
                            "secret": "wh-secret-do-not-echo",
                            "events": ["task_completed", "account_error"],
                        }).encode(),
                    ))
                    self.assertEqual(st_ok, 200)
                    self.assertNotIn("wh-secret-do-not-echo", body_ok.decode("utf-8"))
                    st_get, _, body_get = asyncio.run(_asgi_request(
                        "GET", "/admin/webhook",
                        headers={"Authorization": "Bearer hc-test-key"},
                    ))
                    self.assertEqual(st_get, 200)
                    self.assertNotIn("wh-secret-do-not-echo", body_get.decode("utf-8"))
                    self.assertTrue(json.loads(body_get)["has_secret"])

                    with patch("requests.post", return_value=types.SimpleNamespace(status_code=200)) as mock_post:
                        st_t, _, body_t = asyncio.run(_asgi_request(
                            "POST", "/admin/webhook/test",
                            headers={"Authorization": "Bearer hc-test-key"},
                        ))
                        self.assertEqual(st_t, 200)
                        self.assertEqual(json.loads(body_t), {"ok": True, "status_code": 200})
                        sent_payload = json.loads(mock_post.call_args.kwargs["data"].decode("utf-8"))
                        self.assertEqual(sent_payload["msg_type"], "text")

    def test_media_download_zip_endpoint_and_traversal_guard(self):
        import zipfile
        with tempfile.TemporaryDirectory() as td:
            Path(td, "a.png").write_bytes(b"PNGDATA1")
            Path(td, "b.mp4").write_bytes(b"MP4DATA2")
            fake_cfg = type("Cfg", (), {"media_dir": td, "api_key": "hc-test-key"})()
            with patch.object(app, "CFG", fake_cfg):
                st_bad, _, _ = asyncio.run(_asgi_request(
                    "POST", "/admin/media/download-zip",
                    headers={"Authorization": "Bearer hc-test-key", "Content-Type": "application/json"},
                    body=json.dumps({"names": ["../secret.txt"]}).encode(),
                ))
                self.assertEqual(st_bad, 400)

                st_ok, hdrs, body = asyncio.run(_asgi_request(
                    "POST", "/admin/media/download-zip",
                    headers={"Authorization": "Bearer hc-test-key", "Content-Type": "application/json"},
                    body=json.dumps({"names": ["a.png", "b.mp4"]}).encode(),
                ))
                self.assertEqual(st_ok, 200)
                self.assertIn("application/zip", hdrs.get("content-type", ""))
                with zipfile.ZipFile(io.BytesIO(body), "r") as zf:
                    self.assertEqual(sorted(zf.namelist()), ["a.png", "b.mp4"])
                    self.assertEqual(zf.read("a.png"), b"PNGDATA1")
                    self.assertEqual(zf.read("b.mp4"), b"MP4DATA2")

    def test_round13_ui_features_present(self):
        admin_html = (ROOT / "admin.html").read_text(encoding="utf-8")
        for needle in (
            "webhookPanel",
            "btnDownloadZipMedia",
            "poolGroupFilter",
            "akGroupsBox",
            "chatRefs",
            "playHistoryList",
        ):
            self.assertIn(needle, admin_html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
