"""Offline regression tests for v1.6.40 features and Infinite Canvas compatibility."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_tmp = tempfile.mkdtemp(prefix="muse2api-v1640-")
os.environ["MUSE2API_HOME"] = _tmp
os.environ["MUSE2API_PROFILE_ROOT"] = _tmp
os.environ["MUSE2API_KEY"] = "master-secret-v1640"

import app  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from store import Store  # noqa: E402

_PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _reset_store():
    app.store.accounts = []
    app.store.tasks = {}
    app.store.api_keys = []
    app.store.proxies = []
    app.store.analytics = {"daily": {}, "hourly": {}}
    app.store.media_meta = {}
    app.store.maintenance = {}
    app.store.webhook = {}
    app._API_KEY_IN_FLIGHT.clear()
    app._API_KEY_RPM_BUCKETS.clear()
    app.CFG.ip_allowlist = ""
    app.CFG.ip_denylist = ""
    app.CFG.metrics_public = False


def test_analytics_and_endpoint():
    _reset_store()
    a = app.store.add_account({"hatch_sess": "s1"}, label="acc-a")
    k = app.store.add_api_key("canvas", "m2a_canvas_12345678")
    app.store.record_usage_event("image", "muse-image-2.0", k["id"], a["id"], True, latency_ms=1200)
    app.store.record_usage_event("video", "muse-video-2.0", k["id"], a["id"], False, latency_ms=3000)
    rep = app.admin_analytics(days=7, _=True)
    assert rep["totals"]["calls"] == 2
    assert rep["totals"]["ok"] == 1 and rep["totals"]["fail"] == 1
    assert rep["totals"]["success_rate"] == 50.0
    assert rep["totals"]["avg_latency_ms"] == 2100
    assert len(rep["hourly_24h"]) == 24
    assert len(rep["daily_series"]) == 7
    assert rep["by_model"][0]["calls"] == 1
    assert rep["by_key"][0]["name"] == "canvas"
    assert rep["by_account"][0]["name"] == "acc-a"
    print("PASS: analytics recording and /admin/analytics")


def test_subkey_controls_and_usage_endpoint():
    _reset_store()
    created = app.create_apikey({
        "name": "sub-1",
        "key": "m2a_sub1_secret_999",
        "allowed_endpoints": ["image"],
        "allowed_ips": ["10.0.0.0/8", "203.0.113.5"],
        "monthly_limit": 2,
        "total_limit": 3,
        "max_concurrency": 1,
    }, _=True)
    kid = created["api_key"]["id"]
    assert created["api_key"]["allowed_endpoints"] == ["image"]
    assert created["api_key"]["monthly_limit"] == 2
    assert created["api_key"]["max_concurrency"] == 1

    # Disallowed IP blocked
    try:
        app._authenticate_v1("Bearer m2a_sub1_secret_999", None, consume_quota=False, client_ip="198.51.100.7")
        raise AssertionError("Should reject disallowed IP")
    except HTTPException as exc:
        assert exc.status_code == 403

    # Allowed IP succeeds
    p = app._authenticate_v1("Bearer m2a_sub1_secret_999", None, consume_quota=True, client_ip="10.1.2.3")
    assert p["id"] == kid and p["max_concurrency"] == 1

    # Endpoint enforcement
    app._enforce_endpoint_access(p, "image")
    try:
        app._enforce_endpoint_access(p, "chat")
        raise AssertionError("Should reject disallowed endpoint")
    except HTTPException as exc:
        assert exc.status_code == 403

    # Self-service /v1/usage
    usage = app.get_v1_usage(principal=p)
    assert usage["used"]["monthly"] == 1 and usage["remaining"]["monthly"] == 1
    assert usage["remaining"]["total"] == 2

    # Concurrency cap
    with app._apikey_slot(p):
        try:
            with app._apikey_slot(p):
                raise AssertionError("Should block concurrent slot beyond max_concurrency=1")
        except HTTPException as exc:
            assert exc.status_code == 429

    # Monthly limit hits 429 on 3rd call
    app._authenticate_v1("Bearer m2a_sub1_secret_999", None, consume_quota=True, client_ip="203.0.113.5")
    try:
        app._authenticate_v1("Bearer m2a_sub1_secret_999", None, consume_quota=True, client_ip="203.0.113.5")
        raise AssertionError("Should reject over monthly_limit")
    except HTTPException as exc:
        assert exc.status_code == 429

    # Global IP denylist/allowlist
    app.CFG.ip_denylist = "203.0.113.99"
    try:
        app._authenticate_v1("Bearer master-secret-v1640", None, consume_quota=False, client_ip="203.0.113.99")
        raise AssertionError("Should block global denylist IP")
    except HTTPException as exc:
        assert exc.status_code == 403
    app.CFG.ip_denylist = ""
    app.CFG.ip_allowlist = "127.0.0.1/32"
    try:
        app._authenticate_v1("Bearer master-secret-v1640", None, consume_quota=False, client_ip="198.51.100.1")
        raise AssertionError("Should block IP outside global allowlist")
    except HTTPException as exc:
        assert exc.status_code == 403
    app._authenticate_v1("Bearer master-secret-v1640", None, consume_quota=False, client_ip="127.0.0.1")
    app.CFG.ip_allowlist = ""

    # None principal (legacy tests) passes cleanly
    app._enforce_endpoint_access(None, "video")
    with app._apikey_slot(None):
        pass
    print("PASS: sub-key limits, concurrency, IP allow/deny, and /v1/usage")


def test_circuit_breaker_and_health_score():
    _reset_store()
    a1 = app.store.add_account({"hatch_sess": "s1"}, label="a1")
    a2 = app.store.add_account({"hatch_sess": "s2"}, label="a2")
    app.store.record_account_outcome(a1["id"], False, latency_ms=2000, reason="err1")
    app.store.record_account_outcome(a1["id"], False, latency_ms=2000, reason="err2")
    app.store.record_account_outcome(a1["id"], False, latency_ms=2000, reason="err3")
    listed = {x["id"]: x for x in app.store.list_accounts()}
    assert listed[a1["id"]]["circuit_open_left"] > 0
    assert listed[a1["id"]]["health_score"] == 0
    assert listed[a2["id"]]["health_score"] == 100

    # pick_account must skip circuit-open a1
    for _ in range(5):
        picked = app.store.pick_account(rotate=True)
        assert picked["id"] == a2["id"]

    # Manual clear restores a1
    app.clear_account_circuit(a1["id"], _=True)
    listed2 = {x["id"]: x for x in app.store.list_accounts()}
    assert listed2[a1["id"]]["circuit_open_left"] == 0

    # If all accounts are circuit-open, fallback picks soonest-expiring
    app.store.record_account_outcome(a1["id"], False, reason="e1")
    app.store.record_account_outcome(a1["id"], False, reason="e2")
    app.store.record_account_outcome(a1["id"], False, reason="e3")
    app.store.record_account_outcome(a2["id"], False, reason="e1")
    app.store.record_account_outcome(a2["id"], False, reason="e2")
    app.store.record_account_outcome(a2["id"], False, reason="e3")
    fallback = app.store.pick_account(rotate=True)
    assert fallback is not None
    app.clear_all_circuits(_=True)
    print("PASS: account circuit breaker and health score")


def test_proxy_pool_and_assign():
    _reset_store()
    a1 = app.store.add_account({"hatch_sess": "s1"}, label="a1", groups=["vip"])
    a2 = app.store.add_account({"hatch_sess": "s2"}, label="a2", groups=["free"])
    res = app.create_proxy_entry({
        "batch": "us-1 | http://127.0.0.1:18080\njp-1 | socks5h://user:pw@127.0.0.1:18081",
        "tags": ["fast"],
    }, _=True)
    assert res["count"] == 2
    pxs = app.list_proxy_pool(_=True)["proxies"]
    assert len(pxs) == 2
    assert pxs[1]["proxy"]["has_password"] is True and "password" not in pxs[1]["proxy"]

    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = {"ip": "203.0.113.42"}
    with patch("requests.Session.get", return_value=mock_resp):
        tr = asyncio.run(app.test_proxy_entry(pxs[0]["id"], _=True))
        assert tr["ok"] is True and tr["result"]["exit_ip"] == "203.0.113.42"

    # Assign single proxy to group vip
    asg = app.assign_proxy_pool({"proxy_id": pxs[0]["id"], "group": "vip"}, _=True)
    assert asg["assigned"] == 1
    assert app.store.get_account(a1["id"])["proxy"]["server"] == "http://127.0.0.1:18080"
    assert not app.store.get_account(a2["id"]).get("proxy")

    # Round-robin assign all
    rr = app.assign_proxy_pool({"mode": "round_robin"}, _=True)
    assert rr["assigned"] == 2
    assert app.delete_proxy_entry(pxs[0]["id"], _=True)["ok"] is True
    print("PASS: proxy pool CRUD, test, and bulk/group assignment")


def test_backup_export_import():
    _reset_store()
    app.store.add_account({"hatch_sess": "secret-cookie"}, label="acc1", groups=["g1"])
    app.store.add_api_key("k1", "m2a_backup_secret_123456")
    app.store.add_proxy("px1", {"server": "http://127.0.0.1:8080", "password": "pw1"})
    app.store.set_media_favorite("fav.png", True)
    app.store.save_maintenance({"keepalive_interval_min": 30, "daily_digest_enabled": True, "daily_digest_hour": 8})

    redacted = app.export_config_backup({"include_secrets": False}, _=True)
    assert "cookies" not in redacted["accounts"][0]
    assert "key" not in redacted["api_keys"][0]
    assert "password" not in redacted["proxies"][0]["proxy"]

    full = app.export_config_backup({"include_secrets": True}, _=True)
    assert full["accounts"][0]["cookies"]["hatch_sess"] == "secret-cookie"
    assert full["api_keys"][0]["key"] == "m2a_backup_secret_123456"

    _reset_store()
    imp = app.import_config_backup({"backup": full, "mode": "replace"}, _=True)
    assert imp["imported"]["accounts"] == 1
    assert imp["imported"]["api_keys"] == 1
    assert imp["imported"]["proxies"] == 1
    assert app.store.is_media_favorite("fav.png") is True
    assert app.store.get_maintenance()["keepalive_interval_min"] == 30
    print("PASS: config backup export/import (redacted and full)")


def test_maintenance_and_digest():
    _reset_store()
    app.save_maintenance_config({"keepalive_interval_min": 20, "daily_digest_enabled": True, "daily_digest_hour": 10}, _=True)
    cfg = app.get_maintenance_config(_=True)
    assert cfg["keepalive_interval_min"] == 20 and cfg["daily_digest_hour"] == 10
    app.store.save_webhook({"enabled": True, "url": "https://example.com/hook", "format": "generic", "events": ["daily_digest"]})
    with patch.object(app, "_send_webhook_sync", return_value={"ok": True, "status_code": 200}) as mock_send:
        res = asyncio.run(app.send_digest_now(_=True))
        assert res["ok"] is True
        mock_send.assert_called_once()
        assert mock_send.call_args.args[1] == "daily_digest"
    print("PASS: maintenance config and daily digest webhook")


def test_media_favorites_and_cleanup_protection():
    _reset_store()
    os.makedirs(app.CFG.media_dir, exist_ok=True)
    old_fav = os.path.join(app.CFG.media_dir, "old_fav.png")
    old_tmp = os.path.join(app.CFG.media_dir, "old_tmp.png")
    with open(old_fav, "wb") as f:
        f.write(_PNG_1X1)
    with open(old_tmp, "wb") as f:
        f.write(_PNG_1X1)
    old_ts = time.time() - 40 * 86400
    os.utime(old_fav, (old_ts, old_ts))
    os.utime(old_tmp, (old_ts, old_ts))

    t = app.store.create_task("image", "cyber shiba")
    app.store.update_task(t["id"], status="completed", model="muse-image-2.0", result={"filename": "old_fav.png"})

    app.toggle_media_favorite({"name": "old_fav.png", "favorite": True}, _=True)
    listing = app.admin_media(_=True)
    by_name = {m["name"]: m for m in listing["media"]}
    assert by_name["old_fav.png"]["favorite"] is True
    assert by_name["old_fav.png"]["prompt"] == "cyber shiba"
    assert by_name["old_fav.png"]["model"] == "muse-image-2.0"

    old_ret = app.CFG.media_retention_days
    app.CFG.media_retention_days = 7
    try:
        prev = app._cleanup_storage_sync(preview=True, include_media=True)
        assert prev["eligible_media"] == 1 and prev["protected_favorites"] == 1
        done = app._cleanup_storage_sync(preview=False, include_media=True)
        assert done["removed_media"] == 1 and done["protected_favorites"] == 1
        assert os.path.isfile(old_fav) and not os.path.isfile(old_tmp)
    finally:
        app.CFG.media_retention_days = old_ret
    print("PASS: media prompt/model linkage and favorite cleanup protection")


def test_prometheus_metrics():
    _reset_store()
    app.CFG.metrics_public = False
    try:
        app.prometheus_metrics(request=None, authorization=None, x_api_key=None)
        raise AssertionError("Metrics should require auth when MUSE2API_METRICS_PUBLIC=0")
    except HTTPException as exc:
        assert exc.status_code == 401
    resp = app.prometheus_metrics(request=None, authorization="Bearer master-secret-v1640", x_api_key=None)
    body = resp.body.decode("utf-8")
    assert "muse2api_up 1" in body
    assert "muse2api_accounts_total" in body
    assert "muse2api_media_bytes_total" in body
    app.CFG.metrics_public = True
    resp2 = app.prometheus_metrics(request=None, authorization=None, x_api_key=None)
    assert resp2.status_code == 200
    app.CFG.metrics_public = False
    print("PASS: Prometheus /metrics auth and exposition format")


def test_images_n_parallel_and_size_auto():
    _reset_store()
    req = app.ImageRequest(prompt="test auto", size="auto", n=2)
    built = app.build_image_prompt(req)
    assert "尺寸/比例：auto" not in built

    os.makedirs(app.CFG.media_dir, exist_ok=True)
    f1 = os.path.join(app.CFG.media_dir, "n1.png")
    with open(f1, "wb") as f:
        f.write(_PNG_1X1)

    call_cnt = {"n": 0}
    lock = threading.Lock()

    def fake_gen(*args, **kwargs):
        with lock:
            call_cnt["n"] += 1
        return {"filename": "n1.png", "kind": "image", "size": len(_PNG_1X1), "path": f1}, "acc1"

    with patch.object(app, "_run_generation", side_effect=fake_gen):
        out = asyncio.run(app.images_generations(req, principal=app._master_principal()))
    assert call_cnt["n"] == 2
    assert len(out["data"]) == 2
    print("PASS: /v1/images/generations n>1 parallel and size=auto")


def test_infinite_canvas_video_compat():
    _reset_store()
    app.store.add_account({"hatch_sess": "s1"}, label="v1")

    # JSON grok2api-style payload: ratio, resolution_name, reference_images[{url}]
    data_url = "data:image/png;base64," + base64.b64encode(_PNG_1X1).decode()
    vr = app.VideoRequest.model_validate({
        "model": "muse-video-2.0",
        "prompt": "ocean wave",
        "duration": 6,
        "ratio": "16:9",
        "resolution_name": "1080p",
        "reference_images": [{"url": data_url}],
    })
    refs = app._video_references(vr)
    assert len(refs) == 1 and refs[0] == data_url
    vp = app.build_video_prompt(vr, ["image"])
    assert "16:9" in vp and "1080p" in vp

    # Multipart openai-video payload with input_reference
    class _FakeUpload:
        content_type = "image/png"
        async def read(self, n=-1):
            return _PNG_1X1

    class _FakeForm(dict):
        def getlist(self, k):
            v = self.get(k)
            if v is None:
                return []
            return v if isinstance(v, list) else [v]

    class _FakeReq:
        headers = {"content-type": "multipart/form-data; boundary=abc"}
        async def form(self, **kw):
            return _FakeForm({
                "model": "muse-video-2.0",
                "prompt": "cat walking",
                "seconds": "5",
                "input_reference": _FakeUpload(),
            })

    parsed = asyncio.run(app._parse_video_request(_FakeReq()))
    assert parsed.prompt == "cat walking" and parsed.seconds == 5 and len(parsed.images) == 1

    # create_video returns id, task_id, and request_id
    with patch.object(app, "_run_generation", return_value=({"filename": "v.mp4", "size": 100, "kind": "video"}, "acc1")), \
         patch.object(app, "_emit_webhook"):
        res = asyncio.run(app.create_video(parsed, principal=app._master_principal()))
    assert res["id"] == res["task_id"] == res["request_id"]
    print("PASS: Infinite Canvas video multipart/JSON compatibility and request_id")


def main():
    try:
        test_analytics_and_endpoint()
        test_subkey_controls_and_usage_endpoint()
        test_circuit_breaker_and_health_score()
        test_proxy_pool_and_assign()
        test_backup_export_import()
        test_maintenance_and_digest()
        test_media_favorites_and_cleanup_protection()
        test_prometheus_metrics()
        test_images_n_parallel_and_size_auto()
        test_infinite_canvas_video_compat()
        print("\nALL v1.6.40 TESTS PASSED!")
    finally:
        shutil.rmtree(_tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
