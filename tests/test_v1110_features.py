"""Offline regression tests for v1.11.0 (Canvas iframe X-Frame-Options fix, X-Request-Id, Anthropic cache, Webhook history, diagnostics download, apikey export, /v1/estimate)."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_tmp = tempfile.mkdtemp(prefix="muse2api-v1110-")
os.environ["MUSE2API_HOME"] = _tmp
os.environ["MUSE2API_PROFILE_ROOT"] = _tmp
os.environ["MUSE2API_KEY"] = "master-secret-v1110"
os.environ["MUSE2API_VIEWER_KEY"] = "viewer-secret-v1110"

import app  # noqa: E402
from fastapi import HTTPException, Response  # noqa: E402


def _reset():
    app.CFG.api_key = "master-secret-v1110"
    app.CFG.viewer_key = "viewer-secret-v1110"
    app.CFG.trust_proxy = False
    app.CFG.trusted_proxies = ""
    app.CFG.chat_cache_ttl = 0
    app.store.accounts = []
    app.store.tasks = {}
    app.store.api_keys = []
    app.store.maintenance = {}
    app.store.nodes = []
    app._chat_cache_clear()
    app._CHAT_CACHE_STATS["hits"] = 0
    app._CHAT_CACHE_STATS["misses"] = 0
    app._REQ_TRACE.clear()
    with app._WEBHOOK_DELIVERIES_LOCK:
        app._WEBHOOK_DELIVERIES.clear()


async def _call_mw(path: str, headers: list[tuple[bytes, bytes]] | None = None, client=("127.0.0.1", 12345)):
    captured = {}

    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    mw = app._SecurityHeadersMiddleware(inner)
    scope = {"type": "http", "method": "GET", "path": path, "headers": headers or [], "client": client}

    async def send(msg):
        if msg["type"] == "http.response.start":
            captured["headers"] = {k.lower().decode(): v.decode() for k, v in msg["headers"]}

    await mw(scope, lambda: None, send)
    return captured["headers"]


def test_canvas_iframe_headers_and_request_id():
    _reset()
    # Canvas SPA paths MUST allow same-origin iframe embedding
    for p in ("/canvas", "/canvas/proj-1", "/create", "/prompts", "/assets", "/extensions/foo"):
        hdrs = asyncio.run(_call_mw(p))
        assert hdrs.get("x-frame-options") == "SAMEORIGIN", f"{p}: {hdrs}"
        assert "frame-ancestors 'self'" in hdrs.get("content-security-policy", ""), f"{p}: {hdrs}"
        assert hdrs.get("x-request-id", "").startswith("req_")

    # All non-canvas routes MUST keep DENY
    for p in ("/healthz", "/admin", "/portal", "/v1/models"):
        hdrs = asyncio.run(_call_mw(p, headers=[(b"x-request-id", b"trace-abc.123")]))
        assert hdrs.get("x-frame-options") == "DENY", f"{p}: {hdrs}"
        assert hdrs.get("x-request-id") == "trace-abc.123"

    # Trusted proxy IP recorded in _REQ_TRACE
    app.CFG.trust_proxy = True
    asyncio.run(_call_mw("/v1/models", headers=[(b"x-forwarded-for", b"203.0.113.55, 10.0.0.1")], client=("127.0.0.1", 8080)))
    assert app._REQ_TRACE[-1]["client_ip"] == "203.0.113.55"
    assert app._REQ_TRACE[-1]["request_id"].startswith("req_")
    print("PASS: Canvas SAMEORIGIN iframe headers, non-canvas DENY, X-Request-Id & trusted-proxy trace IP")


def test_anthropic_cache_and_peer_overflow():
    _reset()
    app.store.add_account({"hatch_sess": "s1"}, label="a1")
    app.store.save_maintenance({"chat_cache_ttl": 120})
    calls = {"n": 0}

    def fake_stream(*_a, **_kw):
        calls["n"] += 1
        return iter(["claude cached"])

    with patch.object(app, "safe_chat_stream", side_effect=fake_stream):
        r1 = Response()
        o1 = asyncio.run(app.anthropic_messages(
            app.AnthropicMessagesRequest(model="claude-3-5-sonnet-20241022", messages=[{"role": "user", "content": "hi"}], stream=False),
            response=r1, principal=app._master_principal(),
        ))
        r2 = Response()
        o2 = asyncio.run(app.anthropic_messages(
            app.AnthropicMessagesRequest(model="claude-3-5-sonnet-20241022", messages=[{"role": "user", "content": "hi"}], stream=False),
            response=r2, principal=app._master_principal(),
        ))
    assert calls["n"] == 1
    assert r1.headers["X-Muse2api-Cache"] == "MISS"
    assert r2.headers["X-Muse2api-Cache"] == "HIT"
    assert o1["content"][0]["text"] == o2["content"][0]["text"] == "claude cached"

    # Peer overflow when empty
    _reset()
    app.store.add_node("n1", "https://peer.example.com/v1", "m2a_peer")
    expected = {"id": "msg_peer", "type": "message", "content": [{"type": "text", "text": "peer"}]}
    with patch.object(app, "_forward_to_peer_sync", return_value=expected) as mock_fwd:
        out = asyncio.run(app.anthropic_messages(
            app.AnthropicMessagesRequest(model="claude-3-5-sonnet-20241022", messages=[{"role": "user", "content": "hi"}], stream=False),
            principal=app._master_principal(),
        ))
    assert out == expected and mock_fwd.called
    print("PASS: /v1/messages LRU cache & peer-node overflow")


def test_media_cache_headers_and_svg_guard():
    _reset()
    os.makedirs(app.CFG.media_dir, exist_ok=True)
    (Path(app.CFG.media_dir) / "pic.png").write_bytes(b"\x89PNG")
    (Path(app.CFG.media_dir) / "vec.svg").write_text("<svg/>", encoding="utf-8")
    r_png = app.get_media("pic.png")
    assert "max-age=604800" in r_png.headers.get("cache-control", "")
    r_svg = app.get_media("vec.svg")
    assert r_svg.media_type == "application/octet-stream"
    print("PASS: /v1/media cache header on images & SVG octet-stream guard")


def test_webhook_deliveries_and_diagnostics_download():
    _reset()
    with patch.object(app, "_validate_webhook_url", return_value="https://hooks.example.com/secret-token-xyz"), \
         patch("requests.post", return_value=SimpleNamespace(status_code=200)):
        app._send_webhook_sync({"url": "https://hooks.example.com/secret-token-xyz", "format": "generic"}, "webhook_test", {"message": "ok"})
    with patch.object(app, "_validate_webhook_url", return_value="https://hooks.example.com/secret-token-xyz"), \
         patch("requests.post", return_value=SimpleNamespace(status_code=500)):
        try:
            app._send_webhook_sync({"url": "https://hooks.example.com/secret-token-xyz", "format": "generic"}, "task_failed", {"error": "boom"})
            raise AssertionError("HTTP 500 must raise 502")
        except HTTPException as exc:
            assert exc.status_code == 502

    d_list = app.list_webhook_deliveries(limit=10, _="viewer")
    assert d_list["total"] == 2
    assert "secret-token-xyz" not in json.dumps(d_list), "Webhook URL token must never appear in deliveries"
    assert d_list["deliveries"][0]["ok"] is False and d_list["deliveries"][0]["status_code"] == 500
    assert d_list["deliveries"][1]["ok"] is True and d_list["deliveries"][1]["target_host"] == "hooks.example.com"

    snap = app.admin_diagnostics(download=False, _="viewer")
    assert snap["webhook_recent_failures"] == 1 and "canvas" in snap
    dl = app.admin_diagnostics(download=True, _="viewer")
    assert "attachment" in dl.headers.get("content-disposition", "")
    assert "muse2api-diagnostics.json" in dl.headers.get("content-disposition", "")
    print("PASS: Webhook delivery history (redacted) & diagnostics download")


def test_apikeys_export_and_estimate_preflight():
    _reset()
    sub = app.store.add_api_key("team-a", "m2a_super_secret_raw_key_999", credit_limit=10, daily_limit=50)
    app.store.save_maintenance({"credit_weights": {"chat": 1, "image": 5, "video": 20}})
    a1 = app.store.add_account({"hatch_sess": "s1"}, label="ok1", cookies_exp={"hatch_vml": int(time.time()) + 86400})
    app.store.update_account(a1["id"], ok=True)

    csv_resp = app.export_apikeys_report(format="csv", _="viewer")
    csv_txt = csv_resp.body.decode("utf-8")
    assert "team-a" in csv_txt and "m2a_super_secret_raw_key_999" not in csv_txt
    j_resp = app.export_apikeys_report(format="json", _="viewer")
    assert j_resp["count"] == 1 and "m2a_super_secret_raw_key_999" not in json.dumps(j_resp)

    principal = {"is_master": False, "id": sub["id"], "allowed_accounts": [], "allowed_groups": []}
    e_img = app.estimate_request(app.EstimateRequest(model="muse-image-2.0", n=2), principal=principal)
    assert e_img["total_credits"] == 10 and e_img["can_afford"] is True and e_img["available_accounts"] == 1
    e_vid = app.estimate_request(app.EstimateRequest(model="muse-video-2.0", duration=25), principal=principal)
    assert e_vid["total_credits"] == 20 and e_vid["can_afford"] is False and e_vid["estimated_timeout_sec"] >= 840
    assert e_vid["recommended_script"] == "openai-multimodal-video"
    # Verify estimate never consumes quota
    assert app.store.get_api_key(sub["id"]).get("credits_used", 0) == 0
    print("PASS: Redacted apikey export & quota-free POST /v1/estimate")


def test_admin_ui_markers():
    html = (ROOT / "admin.html").read_text(encoding="utf-8")
    for marker in (
        "startAdminEventStream",
        "whDeliveriesBody",
        "loadWebhookDeliveries",
        "exportApiKeysCsv",
        "downloadDiagnostics",
        "useTemplateInPlay",
        "editTemplateItem",
        "request_id",
    ):
        assert marker in html, f"Missing UI marker in admin.html: {marker}"
    print("PASS: v1.11.0 admin.html UI markers")


if __name__ == "__main__":
    try:
        test_canvas_iframe_headers_and_request_id()
        test_anthropic_cache_and_peer_overflow()
        test_media_cache_headers_and_svg_guard()
        test_webhook_deliveries_and_diagnostics_download()
        test_apikeys_export_and_estimate_preflight()
        test_admin_ui_markers()
        print("ALL v1.11.0 TESTS PASSED")
    finally:
        shutil.rmtree(_tmp, ignore_errors=True)
