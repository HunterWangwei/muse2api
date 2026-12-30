"""Round 1 (v1.20.0) persistent video idempotency, S3/media/canvas hardening & Node 24 CI tests."""
from __future__ import annotations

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


def test_persistent_video_idempotency_and_409_conflict():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        old_store = app_mod.store
        app_mod.store = st
        app_mod._IDEMPOTENCY_CACHE.clear()
        try:
            ka = st.add_api_key("vuser", "sk_vid_idem_123456", credit_limit=100)
            hdr = {"Authorization": f"Bearer {ka['key']}", "Idempotency-Key": "persist-vid-1"}
            client = TestClient(app_mod.app)

            with patch.object(app_mod, "_run_generation", side_effect=_park_worker):
                r1 = client.post("/v1/videos", json={"prompt": "ocean wave", "duration": 5}, headers=hdr)
                assert r1.status_code == 200, r1.text
                tid1 = r1.json()["id"]
                used1 = st.get_api_key(ka["id"])["credits_used"]

                # Simulate process restart by clearing in-memory cache
                app_mod._IDEMPOTENCY_CACHE.clear()

                # Same payload replays from persisted store task record
                r2 = client.post("/v1/videos", json={"prompt": "ocean wave", "duration": 5}, headers=hdr)
                assert r2.status_code == 200, r2.text
                assert r2.headers.get("x-idempotency-replayed") == "true"
                assert r2.json()["id"] == tid1
                assert st.get_api_key(ka["id"])["credits_used"] == used1

                # Different prompt or duration with same Idempotency-Key -> 409 Conflict
                r_diff_prompt = client.post("/v1/videos", json={"prompt": "mountain snow", "duration": 5}, headers=hdr)
                assert r_diff_prompt.status_code == 409, r_diff_prompt.text
                r_diff_dur = client.post("/v1/videos", json={"prompt": "ocean wave", "duration": 8}, headers=hdr)
                assert r_diff_dur.status_code == 409, r_diff_dur.text

                # Cancel allows re-use of the same Idempotency-Key with new payload
                assert client.post(f"/v1/videos/{tid1}/cancel", headers={"Authorization": f"Bearer {ka['key']}"}).status_code == 200
                r3 = client.post("/v1/videos", json={"prompt": "mountain snow", "duration": 8}, headers=hdr)
                assert r3.status_code == 200 and r3.json()["id"] != tid1
                assert not r3.headers.get("x-idempotency-replayed")

                for t in st.list_tasks(50):
                    if t.get("status") in ("queued", "processing"):
                        app_mod._cancel_task(t["id"])
        finally:
            app_mod._IDEMPOTENCY_CACHE.clear()
            app_mod.store = old_store
    print("PASS: persistent video idempotency survives cache clear, enforces 409 & retries after cancel")


def test_s3_validation_and_response_close():
    for bad in ("https://s3.example.com\n", "https://s3.example.com\r\n", "https://user:pass@s3.example.com", "https://s3.example.com/a b"):
        try:
            app_mod._s3_validate_endpoint(bad)
            raise AssertionError(f"Expected 400 for {bad!r}")
        except app_mod.HTTPException as exc:
            assert exc.status_code == 400

    closed = {"count": 0}
    seen_fail_on_dns = []

    class _FakeResp:
        status_code = 200
        def close(self):
            closed["count"] += 1

    orig_validate = app_mod._s3_validate_endpoint

    def _spy_validate(url, *, fail_on_dns=False):
        seen_fail_on_dns.append(fail_on_dns)
        return "https://s3.example.com"

    with patch("app._s3_validate_endpoint", side_effect=_spy_validate), \
         patch("requests.put", return_value=_FakeResp()):
        out = app_mod._s3_sigv4_put(
            {"bucket": "bkt", "region": "auto", "access_key": "ak", "secret_key": "sk", "endpoint_url": "https://s3.example.com"},
            "prefix/a.png", b"data", "image/png",
        )
    assert out.endswith("/bkt/prefix/a.png")
    assert seen_fail_on_dns and all(seen_fail_on_dns), seen_fail_on_dns
    assert closed == {"count": 1}, closed
    assert orig_validate("https://s3.example.com/") == "https://s3.example.com"
    print("PASS: S3 endpoint validation (ctrl/ws/creds), fail_on_dns & PUT context close")


def test_media_delete_symlink_guard_and_canvas_nosniff():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        old_store = app_mod.store
        old_base = app_mod.CFG.base_dir
        app_mod.store = st
        app_mod.CFG.base_dir = tmp
        try:
            sym_path = os.path.join(st.cfg.media_dir, "sym.png")
            client = TestClient(app_mod.app)
            hdr = {"Authorization": f"Bearer {app_mod.CFG.api_key}"}
            with patch("os.path.islink", side_effect=lambda p: p == sym_path), \
                 patch("os.path.isfile", return_value=True), \
                 patch("os.remove") as mock_rm:
                r1 = client.post("/admin/media/delete", json={"names": ["sym.png"]}, headers=hdr)
                assert r1.status_code == 200 and r1.json()["removed"] == 0 and r1.json()["errors"]
                r2 = client.delete("/admin/media/sym.png", headers=hdr)
                assert r2.status_code in (400, 404), r2.text
                mock_rm.assert_not_called()

            canvas_dir = Path(tmp) / "canvas"
            canvas_dir.mkdir(parents=True, exist_ok=True)
            (canvas_dir / "app.js").write_text("console.log(1);", encoding="utf-8")
            with patch.object(app_mod, "_canvas_root", return_value=str(canvas_dir)):
                resp = app_mod._canvas_static_response("app.js", "public, max-age=60")
                assert resp.headers.get("x-content-type-options") == "nosniff"
        finally:
            app_mod.store = old_store
            app_mod.CFG.base_dir = old_base
    print("PASS: media delete symlink guard & canvas static nosniff header")


def test_node24_github_actions():
    ghcr = (ROOT / ".github" / "workflows" / "docker-ghcr.yml").read_text(encoding="utf-8")
    rel = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    for tok in ("actions/checkout@v7", "docker/setup-buildx-action@v4", "docker/login-action@v4", "docker/build-push-action@v7"):
        assert tok in ghcr, f"Missing {tok} in docker-ghcr.yml"
    assert "actions/checkout@v7" in rel
    print("PASS: GitHub Actions workflows upgraded to Node 24 native versions")


if __name__ == "__main__":
    test_persistent_video_idempotency_and_409_conflict()
    test_s3_validation_and_response_close()
    test_media_delete_symlink_guard_and_canvas_nosniff()
    test_node24_github_actions()
    print("ALL v1.20.0 ROUND 1 HARDENING TESTS PASSED")
