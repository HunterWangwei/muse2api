"""Offline regression tests for v1.6.41 security hardening, bug fixes, and new features."""
from __future__ import annotations

import asyncio
import base64
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_tmp = tempfile.mkdtemp(prefix="muse2api-v1641-")
os.environ["MUSE2API_HOME"] = _tmp
os.environ["MUSE2API_PROFILE_ROOT"] = _tmp
os.environ["MUSE2API_KEY"] = "master-secret-v1641"

import app  # noqa: E402
from fastapi import HTTPException  # noqa: E402

_PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _reset():
    app.store.accounts = []
    app.store.tasks = {}
    app.store.api_keys = []
    app.store.proxies = []
    app.store.media_meta = {}
    app.store.maintenance = {}
    app.store.webhook = {}
    app._TASK_STOP_EVENTS.clear()
    app.CFG.trust_proxy = False
    app.CFG.trusted_proxies = ""


def _fake_request(peer: str, headers: dict[str, str]):
    norm_hdrs = {k.lower(): v for k, v in headers.items()}
    return SimpleNamespace(client=SimpleNamespace(host=peer), headers=norm_hdrs)


def test_trusted_proxy_client_ip():
    _reset()
    req = _fake_request("203.0.113.9", {"CF-Connecting-IP": "1.2.3.4", "X-Forwarded-For": "5.6.7.8"})
    # Untrusted by default -> ignore spoofed headers
    assert app._client_ip(req) == "203.0.113.9"

    # Enable trust_proxy -> trust private/loopback peers only
    app.CFG.trust_proxy = True
    assert app._client_ip(req) == "203.0.113.9"
    proxy_req = _fake_request("127.0.0.1", {"CF-Connecting-IP": "198.51.100.7"})
    assert app._client_ip(proxy_req) == "198.51.100.7"
    xff_req = _fake_request("10.0.0.5", {"X-Forwarded-For": "1.1.1.1, 198.51.100.42, 172.16.0.1"})
    assert app._client_ip(xff_req) == "198.51.100.42"
    xri_req = _fake_request("192.168.1.1", {"X-Real-IP": "203.0.113.55"})
    assert app._client_ip(xri_req) == "203.0.113.55"

    # Explicit trusted_proxies overrides default private ranges
    app.CFG.trusted_proxies = "10.10.0.0/16"
    assert app._client_ip(_fake_request("127.0.0.1", {"X-Real-IP": "1.2.3.4"})) == "127.0.0.1"
    assert app._client_ip(_fake_request("10.10.1.2", {"X-Real-IP": "1.2.3.4"})) == "1.2.3.4"
    print("PASS: trusted reverse-proxy client IP extraction & spoofing guard")


def test_backup_import_security_and_redacted_replace_guard():
    _reset()
    # Redacted backup must not allow mode=replace
    app.store.add_account({"hatch_sess": "s1"}, label="keep-me")
    redacted = app.export_config_backup({"include_secrets": False}, _=True)
    try:
        app.import_config_backup({"backup": redacted, "mode": "replace"}, _=True)
        raise AssertionError("Redacted backup replace must be rejected")
    except HTTPException as exc:
        assert exc.status_code == 400
    assert len(app.store.accounts) == 1

    # SSRF webhook URL blocked on backup import
    try:
        app.import_config_backup({
            "backup": {"format": "muse2api-backup-v1", "webhook": {"enabled": True, "url": "http://127.0.0.1:9999/hook", "format": "generic"}},
            "mode": "merge",
        }, _=True)
        raise AssertionError("Private webhook URL in backup must be rejected")
    except HTTPException as exc:
        assert exc.status_code == 400

    # Malformed proxy config rejected
    try:
        app.import_config_backup({
            "backup": {"format": "muse2api-backup-v1", "proxies": [{"id": "px1", "proxy": {"server": "ftp://bad"}}]},
            "mode": "merge",
        }, _=True)
        raise AssertionError("Invalid proxy server in backup must be rejected")
    except HTTPException as exc:
        assert exc.status_code == 400

    # Malformed subkey IP CIDR rejected
    try:
        app.import_config_backup({
            "backup": {"format": "muse2api-backup-v1", "api_keys": [{"id": "k1", "key": "m2a_12345678", "allowed_ips": ["not-an-ip"]}]},
            "mode": "merge",
        }, _=True)
        raise AssertionError("Invalid allowed_ips in backup must be rejected")
    except HTTPException as exc:
        assert exc.status_code == 400
    print("PASS: backup import SSRF/proxy/IP validation and redacted replace guard")


def test_sync_media_metadata_persistence():
    _reset()
    os.makedirs(app.CFG.media_dir, exist_ok=True)
    fname = "sync_meta_test.png"
    fpath = os.path.join(app.CFG.media_dir, fname)
    with open(fpath, "wb") as f:
        f.write(_PNG_1X1)
    req = app.ImageRequest(prompt="sunset mountain", model="muse-image-2.0", size="16:9", n=1)
    with patch.object(app, "_run_generation", return_value=({"filename": fname, "kind": "image", "size": len(_PNG_1X1), "path": fpath}, "acc-sync")):
        out = asyncio.run(app.images_generations(req, principal=app._master_principal()))
    assert len(out["data"]) == 1

    # Favorite then unfavorite must NOT erase prompt/model metadata
    app.toggle_media_favorite({"name": fname, "favorite": True}, _=True)
    app.toggle_media_favorite({"name": fname, "favorite": False}, _=True)

    # Even with empty store.tasks, /admin/media returns prompt/model/account
    app.store.tasks = {}
    listing = app.admin_media(_=True)
    hit = next(x for x in listing["media"] if x["name"] == fname)
    assert hit["prompt"] == "sunset mountain"
    assert hit["model"] == "muse-image-2.0"
    assert hit["account"] == "acc-sync"
    assert hit["favorite"] is False
    print("PASS: sync media metadata persistence across unfavorite & empty tasks")


def test_video_request_duration_coercion():
    assert app.VideoRequest(prompt="x", duration="5s").duration == 5
    assert app.VideoRequest(prompt="x", seconds="6.0").seconds == 6
    assert app.VideoRequest(prompt="x", duration="10秒").duration == 10
    assert app.VideoRequest(prompt="x", duration="").duration is None
    assert app.VideoRequest(prompt="x", seconds=" 12 sec ").seconds == 12
    print("PASS: VideoRequest string duration coercion")


def test_active_task_cancellation():
    _reset()
    t = app.store.create_task("video", "cancel me")
    tid = t["id"]
    app.store.update_task(tid, api_key_id="key_owner")
    ev = threading.Event()
    app._TASK_STOP_EVENTS[tid] = ev

    # Cross-key cancel rejected with 403
    other_principal = {"is_master": False, "id": "key_other"}
    try:
        app.cancel_video_task(tid, principal=other_principal)
        raise AssertionError("Cross-key cancel must return 403")
    except HTTPException as exc:
        assert exc.status_code == 403
    assert not ev.is_set()

    # Admin cancel sets stop_event and marks cancelled
    res = app.cancel_admin_task(tid, _=True)
    assert res["ok"] is True and res["status"] == "cancelled"
    assert ev.is_set()
    assert app.store.get_task(tid)["status"] == "cancelled"

    # Cancelling again returns 409
    try:
        app.cancel_admin_task(tid, _=True)
        raise AssertionError("Cancelling already-cancelled task must return 409")
    except HTTPException as exc:
        assert exc.status_code == 409

    # _run_generation respects pre-set stop_event
    try:
        app._run_generation("p", "image", 10, stop_event=ev)
        raise AssertionError("_run_generation should abort when stop_event is set")
    except app.MuseCancelledError:
        pass
    print("PASS: active task cancellation (admin + v1 + cross-key 403 + stop_event)")


def test_maintenance_quota_refresh_and_ui_checks():
    _reset()
    app.save_maintenance_config({"daily_quota_refresh": True, "last_quota_refresh_date": "2026-12-28"}, _=True)
    mt = app.get_maintenance_config(_=True)
    assert mt["daily_quota_refresh"] is True and mt["last_quota_refresh_date"] == "2026-12-28"

    html = (ROOT / "admin.html").read_text(encoding="utf-8")
    i18n = (ROOT / "web" / "js" / "i18n.js").read_text(encoding="utf-8")
    for snippet in ("mtQuotaRefresh", 'value="circuit"', 'value="cancelled"', 'data-snip="canvas-video"', "data-cancel-task"):
        assert snippet in html, f"Missing {snippet} in admin.html"
    for label in ("代理池管理", "用量统计与调用分析", "定时维护与每日日报", "配置备份与恢复", "无限画布 Video 2.0 脚本", "取消任务"):
        assert f'"{label}"' in i18n, f"Missing i18n EN translation for {label}"
    print("PASS: maintenance daily_quota_refresh & v1.6.41 UI/i18n checks")


def main():
    try:
        test_trusted_proxy_client_ip()
        test_backup_import_security_and_redacted_replace_guard()
        test_sync_media_metadata_persistence()
        test_video_request_duration_coercion()
        test_active_task_cancellation()
        test_maintenance_quota_refresh_and_ui_checks()
        print("\nALL v1.6.41 AUDIT & FEATURE TESTS PASSED!")
    finally:
        shutil.rmtree(_tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
