"""Round 3 (v1.21.3) regression tests: app.py startup env parsing, overload seed & WS Origin safety."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app as app_mod  # noqa: E402
import login_import as li  # noqa: E402


def test_env_helpers_and_overload_seed():
    for bad in ("", "abc", "-5"):
        with patch.dict(os.environ, {"MUSE2API_TEST_INT": bad}, clear=False):
            got = app_mod._env_int_safe("MUSE2API_TEST_INT", 7, min_val=0)
            assert got == (7 if bad in ("", "abc") else 0), (bad, got)
    for bad in ("", "abc", "nan", "inf", "-inf", "-2.5"):
        with patch.dict(os.environ, {"MUSE2API_TEST_FLT": bad}, clear=False):
            got = app_mod._env_float_safe("MUSE2API_TEST_FLT", 9.0, min_val=0.5)
            expected = 0.5 if bad == "-2.5" else 9.0
            assert got == expected, (bad, got)

    orig = app_mod._last_overload
    try:
        app_mod._last_overload = 0.0
        app_mod._seed_overload_from_tasks([
            {"error": "媒体服务暂时不可用", "updated_at": float("nan")},
            {"error": "媒体服务暂时不可用", "updated_at": float("inf")},
            {"error": "媒体服务暂时不可用", "updated_at": True},
        ], now=1_800_000_000.0)
        assert app_mod._last_overload == 0.0
    finally:
        app_mod._last_overload = orig
    print("PASS: _env_int_safe, _env_float_safe & _seed_overload_from_tasks safety")


def test_ws_origin_malformed_and_ctrl_rejected():
    def _ws(origin: str, host: str = "example.com"):
        return SimpleNamespace(headers={"origin": origin, "host": host})

    assert app_mod._ws_origin_allowed(_ws("http://[::1/")) is False
    assert app_mod._ws_origin_allowed(_ws("https://evil.com\n")) is False
    assert app_mod._ws_origin_allowed(_ws("https://example.com/a b")) is False

    eng = SimpleNamespace(cfg=SimpleNamespace(cdp_port=19999, site_url="https://muse.ai/"))
    mgr = li.LoginImportManager(eng, max_sessions=1)
    with patch.object(app_mod, "LOGIN_IMPORT_MANAGER", mgr), \
         patch.object(app_mod.CFG, "api_key", "r3-key"), \
         patch.object(li.LoginImportSession, "start", lambda self, _e: setattr(self, "status", "ready")):
        s = mgr.create_session(label="ws-orig")
        client = TestClient(app_mod.app)
        for bad_origin in ("http://[::1/", "https://evil.com\r\nX: 1"):
            try:
                with client.websocket_connect(f"/ws/login-import/{s.token}", headers={"origin": bad_origin}) as ws:
                    ws.receive_text()
                raise AssertionError(f"expected close 4403 for {bad_origin!r}")
            except Exception as exc:
                assert getattr(exc, "code", None) == 4403, (bad_origin, exc)
        mgr.close_all()
    print("PASS: _ws_origin_allowed & WS reject malformed/control-char origins with 4403")


if __name__ == "__main__":
    test_env_helpers_and_overload_seed()
    test_ws_origin_malformed_and_ctrl_rejected()
    print("ALL v1.21.3 ROUND 3 TESTS PASSED")
