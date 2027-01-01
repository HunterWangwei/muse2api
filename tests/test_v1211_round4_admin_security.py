"""Round 4 (v1.21.1) regression tests: media zip, share links, diagnostics & extension symlinks."""
from __future__ import annotations

import io
import os
import sys
import tempfile
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app as app_mod  # noqa: E402
import login_import as li  # noqa: E402
from store import Store  # noqa: E402


def _make_store(tmp: str) -> Store:
    data = Path(tmp) / "data"
    (data / "media").mkdir(parents=True, exist_ok=True)
    (data / "downloads").mkdir(parents=True, exist_ok=True)
    (data / "thumbnails").mkdir(parents=True, exist_ok=True)
    cfg = SimpleNamespace(
        base_dir=tmp,
        data_dir=str(data),
        media_dir=str(data / "media"),
        download_dir=str(data / "downloads"),
        accounts_file=str(data / "accounts.json"),
        tasks_file=str(data / "tasks.json"),
        max_tasks=500,
    )
    return Store(cfg)


def test_download_media_zip_and_share_link_hardening():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        media_dir = Path(tmp) / "data" / "media"
        dl_dir = Path(tmp) / "data" / "downloads"
        (media_dir / "ok.png").write_bytes(b"\x89PNG\r\n\x1a\nokdata")
        # Inject malicious external_url with newline/userinfo into media_meta
        st.media_meta["evil_s3.png"] = {"external_url": "https://user:pass@cdn.example.com/a\nb.png"}
        st.media_meta["good_s3.png"] = {"external_url": "https://cdn.example.com/good.png"}
        hdr = {"Authorization": "Bearer r4-master"}
        with patch.object(app_mod, "store", st), \
             patch.object(app_mod.CFG, "base_dir", tmp), \
             patch.object(app_mod.CFG, "api_key", "r4-master"):
            client = TestClient(app_mod.app)

            # Malicious external_url must NOT be accepted into s3_links.txt -> 404
            r_evil = client.post("/admin/media/download-zip", json={"names": ["ok.png", "evil_s3.png"]}, headers=hdr)
            assert r_evil.status_code == 404, (r_evil.status_code, r_evil.text)

            # Valid local + safe S3 link succeeds with no-store + nosniff & cleans up temp zip in download_dir
            r_ok = client.post("/admin/media/download-zip", json={"names": ["ok.png", "good_s3.png"]}, headers=hdr)
            assert r_ok.status_code == 200, (r_ok.status_code, r_ok.text)
            assert r_ok.headers.get("cache-control") == "no-store"
            assert r_ok.headers.get("x-content-type-options") == "nosniff"
            assert r_ok.headers.get("x-muse2api-s3-skipped") == "1"
            with zipfile.ZipFile(io.BytesIO(r_ok.content)) as zf:
                assert "ok.png" in zf.namelist()
                assert "s3_links.txt" in zf.namelist()
                txt = zf.read("s3_links.txt").decode("utf-8")
                assert "https://cdn.example.com/good.png" in txt and "user:pass" not in txt
            assert not list(dl_dir.glob(".m2a-media-*.zip")), "temp zip was not cleaned up"

            # Share link rejects non-bool download
            r_bad_dl = client.post("/admin/media/ok.png/share", json={"download": "false"}, headers=hdr)
            assert r_bad_dl.status_code == 400, (r_bad_dl.status_code, r_bad_dl.text)
            r_ok_dl = client.post("/admin/media/ok.png/share", json={"download": True, "ttl_sec": 120}, headers=hdr)
            assert r_ok_dl.status_code == 200, (r_ok_dl.status_code, r_ok_dl.text)
    print("PASS: download_media_zip (safe S3, download_dir temp, headers) & share link bool validation")


def test_diagnostics_and_extension_symlink_skip():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        t1 = st.create_task("video", "cancelled task")
        st.update_task(t1["id"], status="cancelled")
        t2 = st.create_task("video", "completed task")
        st.update_task(t2["id"], status="completed")
        eng = SimpleNamespace(cfg=SimpleNamespace(cdp_port=19999, site_url="https://muse.ai/"), proc=None)
        mgr = li.LoginImportManager(eng, max_sessions=3, default_ttl_sec=240)
        with patch.object(li.LoginImportSession, "start", lambda self, _e: setattr(self, "status", "ready")):
            sess = mgr.create_session(label="diag-active")
            tok = sess.token
            with patch.object(app_mod, "store", st), \
                 patch.object(app_mod, "LOGIN_IMPORT_MANAGER", mgr), \
                 patch.object(app_mod.CFG, "base_dir", tmp), \
                 patch.object(app_mod.CFG, "api_key", "r4-master"):
                client = TestClient(app_mod.app)
                r = client.get("/admin/diagnostics", headers={"Authorization": "Bearer r4-master"})
                assert r.status_code == 200, r.text
                snap = r.json()
                assert snap["tasks"]["cancelled"] == 1
                assert snap["tasks"]["completed"] == 1
                assert snap["login_import_active"] == 1
                assert snap["config"]["login_import_max_sessions"] == 3
                assert snap["config"]["login_import_ttl"] == 240
                assert tok not in r.text
            mgr.close_all()

        # Extension zip & listing skip symlinks
        orig_islink = os.path.islink

        def _fake_islink(path):
            if str(path).replace("\\", "/").endswith("/popup.js"):
                return True
            return orig_islink(path)

        with patch.object(app_mod.os.path, "islink", side_effect=_fake_islink):
            flist = app_mod.extension_files()["files"]
            assert "popup.js" not in flist and "manifest.json" in flist
            zresp = app_mod.extension_zip()
            with zipfile.ZipFile(io.BytesIO(zresp.body)) as zf:
                names = zf.namelist()
                assert not any(n.endswith("/popup.js") for n in names), names
                assert any(n.endswith("/manifest.json") for n in names), names
    print("PASS: diagnostics cancelled/login_import stats & extension symlink skipping")


if __name__ == "__main__":
    test_download_media_zip_and_share_link_hardening()
    test_diagnostics_and_extension_symlink_skip()
    print("ALL v1.21.1 ROUND 4 TESTS PASSED")
