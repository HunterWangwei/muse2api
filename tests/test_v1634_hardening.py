"""Offline regression suite for v1.6.34 round-9 security, reliability & performance hardening."""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
import urllib.error
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

HOME = tempfile.TemporaryDirectory(prefix="m2a-v1634-")
os.environ.update(
    MUSE2API_HOME=HOME.name,
    MUSE2API_PROFILE_ROOT=HOME.name,
    MUSE2API_KEY="v1634-master-key",
    MUSE2API_AUTO_UPDATE="0",
    MUSE2API_DOCKER="0",
)

import app  # noqa: E402
from engine import MuseEngine  # noqa: E402
from store import Store  # noqa: E402
import thumbnails  # noqa: E402
from tools import prune_ghcr_versions  # noqa: E402


async def _req(method: str, path: str, headers: dict[str, str] | None = None,
               body: bytes = b"") -> tuple[int, dict[str, str], bytes]:
    hdrs = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in (headers or {}).items()]
    sent = False

    async def receive():
        nonlocal sent
        if sent:
            return {"type": "http.request", "body": b"", "more_body": False}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    status = 0
    resp_headers: dict[str, str] = {}
    chunks: list[bytes] = []

    async def send(msg):
        nonlocal status
        if msg["type"] == "http.response.start":
            status = msg["status"]
            resp_headers.update({
                k.decode("latin-1").lower(): v.decode("latin-1")
                for k, v in msg.get("headers", [])
            })
        elif msg["type"] == "http.response.body":
            chunks.append(msg.get("body", b""))

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": method, "path": path, "raw_path": path.encode("ascii"),
        "query_string": b"", "headers": hdrs,
        "client": ("127.0.0.1", 1234), "server": ("127.0.0.1", 18610), "scheme": "http",
    }
    await app.app(scope, receive, send)
    return status, resp_headers, b"".join(chunks)


def _auth(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}


class V1634HardeningTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.cfg = type("Cfg", (), {
            "accounts_file": os.path.join(self.td.name, "accounts.json"),
            "tasks_file": os.path.join(self.td.name, "tasks.json"),
            "api_keys_file": os.path.join(self.td.name, "api_keys.json"),
            "base_dir": self.td.name,
            "data_dir": self.td.name,
            "media_dir": os.path.join(self.td.name, "media"),
            "max_tasks": 2000,
        })()
        os.makedirs(self.cfg.media_dir, exist_ok=True)
        self.store = Store(self.cfg)
        self.orig_store = app.store
        self.orig_key = app.CFG.api_key
        app.store = self.store
        app.ACCOUNT_POOL.store = self.store
        app.CFG.api_key = "v1634-master-key"

    def tearDown(self):
        app.store = self.orig_store
        app.ACCOUNT_POOL.store = self.orig_store
        app.CFG.api_key = self.orig_key
        self.td.cleanup()

    def test_subkey_cannot_access_master_task_or_video_content(self):
        sub = self.store.add_api_key("restricted", "sub-idor-check-1234")
        img_task = self.store.create_task("image", "master secret prompt")
        vid_task = self.store.create_task("video", "master secret video")
        self.store.update_task(vid_task["id"], status="completed", result={"filename": "clip.mp4"})

        # Sub-key must receive 403 on all master-owned (api_key_id=None) tasks
        for path in (
            f"/v1/images/tasks/{img_task['id']}",
            f"/v1/videos/{vid_task['id']}",
            f"/v1/videos/{vid_task['id']}/content",
        ):
            st, _, _ = asyncio.run(_req("GET", path, _auth(sub["key"])))
            self.assertEqual(st, 403, path)

        # Master key can still read its own tasks
        st_m, _, _ = asyncio.run(_req("GET", f"/v1/images/tasks/{img_task['id']}", _auth("v1634-master-key")))
        self.assertEqual(st_m, 200)

    def test_subkey_quota_not_consumed_on_403_or_idempotent_replay(self):
        self.store.add_account({"hatch_sess": "s1"}, "a1")
        sub = self.store.add_api_key(
            "limited", "sub-quota-check-123",
            allowed_models=["muse-image"], rpm_limit=1, daily_limit=1,
        )
        # 403 disallowed model must not burn quota
        st403, _, _ = asyncio.run(_req(
            "POST", "/v1/videos", _auth(sub["key"]),
            json.dumps({"model": "muse-video", "prompt": "cat"}).encode(),
        ))
        self.assertEqual(st403, 403)
        self.assertEqual(self.store.get_api_key(sub["id"])["daily_count"], 0)

        # First image task consumes 1; idempotent replay must return 202 without burning quota again
        with patch.object(app.threading, "Thread"):
            hdrs = {**_auth(sub["key"]), "Idempotency-Key": "idem-v1634"}
            body = json.dumps({"model": "muse-image", "prompt": "cat"}).encode()
            st1, _, _ = asyncio.run(_req("POST", "/v1/images/tasks", hdrs, body))
            st2, _, _ = asyncio.run(_req("POST", "/v1/images/tasks", hdrs, body))
        self.assertEqual(st1, 202)
        self.assertEqual(st2, 202)
        self.assertEqual(self.store.get_api_key(sub["id"])["daily_count"], 1)

    def test_touch_api_key_fails_closed_when_deleted(self):
        sub = self.store.add_api_key("ephemeral", "sub-ephemeral-1234")
        self.assertTrue(self.store.delete_api_key(sub["id"]))
        allowed, limit = self.store.touch_api_key(sub["id"])
        self.assertFalse(allowed)
        self.assertEqual(limit, -1)

    def test_git_auth_does_not_mutate_os_environ(self):
        os.environ.pop("MUSE2API_GIT_TOKEN", None)
        with app._git_auth("ghp_v1634_secret_token"):
            self.assertIsNone(os.environ.get("MUSE2API_GIT_TOKEN"))
            self.assertEqual(getattr(app._GIT_TOKEN_LOCAL, "token", ""), "ghp_v1634_secret_token")
        self.assertEqual(getattr(app._GIT_TOKEN_LOCAL, "token", ""), "")

    def test_thumbnails_missing_source_raises_file_not_found(self):
        media_dir = Path(self.cfg.media_dir)
        cache_dir = Path(self.td.name) / "thumbs"
        src = media_dir / "vanish.mp4"
        src.write_bytes(b"fake-mp4")

        def fake_run(cmd, **kwargs):
            Path(cmd[-1]).write_bytes(b"jpg-bytes")
            src.unlink()  # Source disappears during ffmpeg execution

        with patch.object(thumbnails.subprocess, "run", side_effect=fake_run):
            with self.assertRaises(FileNotFoundError):
                thumbnails.video_thumbnail(str(media_dir), str(cache_dir), "vanish.mp4")

    def test_media_quota_exhausted_handles_newline_before_question(self):
        msg = "今日视频额度已耗尽\n需要我先帮你写分镜脚本吗？"
        self.assertTrue(MuseEngine._media_quota_exhausted(msg))
        self.assertFalse(MuseEngine._media_quota_exhausted("需要我先帮你写分镜脚本吗？"))

    def test_weekly_reset_same_day_not_treated_as_expired(self):
        today = dt.datetime.now().strftime("%Y-%m-%d")
        ts = Store._weekly_reset_ts({"quota": {"weekly_reset": today}})
        self.assertGreater(ts, int(time.time()))

    def test_anthropic_images_filters_assistant_and_enforces_limit(self):
        msgs = [
            {"role": "assistant", "content": [{"type": "image", "source": {"type": "url", "url": "https://a.example/ignored.png"}}]},
            {"role": "user", "content": [
                {"type": "image", "source": {"type": "url", "url": "https://a.example/1.png"}},
                {"type": "image", "source": {"type": "url", "url": "https://a.example/1.png"}},
            ]},
        ]
        refs = app._extract_anthropic_images(msgs)
        self.assertEqual(refs, ["https://a.example/1.png"])

        too_many = [{"role": "user", "content": [
            {"type": "image", "source": {"type": "url", "url": f"https://a.example/{i}.png"}}
            for i in range(app.MAX_REFERENCE_IMAGES + 1)
        ]}]
        with self.assertRaises(app.HTTPException) as cm:
            app._extract_anthropic_images(too_many)
        self.assertEqual(cm.exception.status_code, 400)

    def test_create_video_zero_accounts_returns_503(self):
        st, _, _ = asyncio.run(_req(
            "POST", "/v1/videos", _auth("v1634-master-key"),
            json.dumps({"model": "muse-video", "prompt": "cat"}).encode(),
        ))
        self.assertEqual(st, 503)
        self.assertEqual(self.store.task_count(), 0)

    def test_readyz_returns_503_without_healthy_accounts(self):
        st0, _, _ = asyncio.run(_req("GET", "/readyz"))
        self.assertEqual(st0, 503)
        self.store.add_account({"hatch_sess": "ok"}, "healthy")
        st1, _, _ = asyncio.run(_req("GET", "/readyz"))
        self.assertEqual(st1, 200)

    def test_prune_ghcr_aborts_on_manifest_http_error(self):
        err = urllib.error.HTTPError("https://ghcr.io/v2/x", 500, "boom", {}, None)
        with patch.object(prune_ghcr_versions, "manifest_children", side_effect=err):
            with self.assertRaises(RuntimeError):
                prune_ghcr_versions.collect_referenced_digests("owner/repo", {"sha256:abc"}, "tok")

    def test_gitignore_covers_root_installed_sha_and_no_wildcard_cdp_origins(self):
        gi = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn(".installed_sha", gi)
        eng_src = (ROOT / "engine.py").read_text(encoding="utf-8")
        self.assertNotIn("--remote-allow-origins=*", eng_src)

    def test_tarball_fallback_exception_returns_502(self):
        fake_check = {
            "remote_commit": "a" * 40,
            "local_version": "1.6.33",
            "remote_version": "1.6.34",
        }
        with patch.object(app, "MANAGED_DEPLOYMENT", False), \
             patch.object(app, "_check_update_sync", return_value=fake_check), \
             patch.object(app, "_ensure_git_repo", side_effect=RuntimeError("no git")), \
             patch.object(app, "_github_update_get", side_effect=ConnectionError("net down")):
            with self.assertRaises(app.HTTPException) as cm:
                app._upgrade_from_github_sync()
        self.assertEqual(cm.exception.status_code, 502)


if __name__ == "__main__":
    unittest.main(verbosity=2)
