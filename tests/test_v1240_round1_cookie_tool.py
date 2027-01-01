"""Regression tests for v1.24.0 Round 1: get_muse_cookie monotonic countdown & expires hardening."""
from __future__ import annotations

import importlib.util
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


def _load_tool():
    spec = importlib.util.spec_from_file_location("get_muse_cookie", ROOT / "tools" / "get_muse_cookie.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


class _FakeWS:
    def __init__(self, cookies):
        self._cookies = cookies

    def call(self, method, params, timeout=20):
        return {"cookies": self._cookies}


class TestGetMuseCookieHardening(unittest.TestCase):
    def test_parse_cookie_expires(self):
        mod = _load_tool()
        fn = mod._parse_cookie_expires
        self.assertEqual(fn(True), -1)
        self.assertEqual(fn(False), -1)
        self.assertEqual(fn(None), -1)
        self.assertEqual(fn("bad"), -1)
        self.assertEqual(fn(float("inf")), -1)
        self.assertEqual(fn(float("-inf")), -1)
        self.assertEqual(fn(float("nan")), -1)
        self.assertEqual(fn(1_800_000_000.9), 1_800_000_000)

    def test_read_cookies_retains_non_finite_and_bool_expires_and_drops_expired(self):
        mod = _load_tool()
        now = 1_700_000_000.0
        raw = [
            {"domain": "muse.ai", "path": "/", "name": "c_inf", "value": "1", "expires": float("inf")},
            {"domain": "muse.ai", "path": "/", "name": "c_true", "value": "2", "expires": True},
            {"domain": "muse.ai", "path": "/", "name": "c_nan", "value": "3", "expires": float("nan")},
            {"domain": "muse.ai", "path": "/", "name": "c_old", "value": "4", "expires": now - 10},
            {"domain": "muse.ai", "path": "/", "name": "c_ok", "value": "5", "expires": now + 3600},
        ]
        with mock.patch.object(mod.time, "time", return_value=now):
            got = mod.read_cookies(_FakeWS(raw))
        for k in ("c_inf", "c_true", "c_nan", "c_ok"):
            self.assertIn(k, got)
        self.assertNotIn("c_old", got)
        self.assertEqual(got["c_inf"]["expires"], -1)
        self.assertEqual(got["c_true"]["expires"], -1)
        self.assertEqual(got["c_ok"]["expires"], int(now + 3600))

    def test_countdown_uses_monotonic_not_wall_clock(self):
        src = (ROOT / "tools" / "get_muse_cookie.py").read_text(encoding="utf-8")
        self.assertIn("deadline = time.monotonic() + args.timeout", src)
        self.assertIn("while time.monotonic() < deadline:", src)
        self.assertIn("left = max(0, int(deadline - now_m))", src)
        self.assertNotIn("left = int(deadline - now)", src)


if __name__ == "__main__":
    unittest.main()
