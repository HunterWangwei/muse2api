"""Regression tests for v1.21.4 Round 1: login_import and engine numeric/cookie hardening."""
from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import engine
import login_import


class TestLoginImportCookieAndBounds(unittest.TestCase):
    def test_extract_muse_cookies_handles_non_finite_bool_and_invalid_expires(self):
        now = 1_700_000_000.0
        raw = [
            {"domain": "muse.ai", "path": "/", "name": "c_inf", "value": "1", "expires": float("inf")},
            {"domain": "muse.ai", "path": "/", "name": "c_ninf", "value": "2", "expires": float("-inf")},
            {"domain": "muse.ai", "path": "/", "name": "c_nan", "value": "3", "expires": float("nan")},
            {"domain": "muse.ai", "path": "/", "name": "c_true", "value": "4", "expires": True},
            {"domain": "muse.ai", "path": "/", "name": "c_false", "value": "5", "expires": False},
            {"domain": "muse.ai", "path": "/", "name": "c_bad", "value": "6", "expires": "not-a-number"},
            {"domain": "muse.ai", "path": "/", "name": "c_none", "value": "7", "expires": None},
            {"domain": "muse.ai", "path": "/", "name": "c_expired", "value": "8", "expires": now - 10},
            {"domain": "muse.ai", "path": "/", "name": "c_future", "value": "9", "expires": now + 3600},
        ]
        cookies, expires = login_import._extract_muse_cookies(raw, now=now)
        for name in ("c_inf", "c_ninf", "c_nan", "c_true", "c_false", "c_bad", "c_none", "c_future"):
            self.assertIn(name, cookies, f"expected {name} to be retained")
        self.assertNotIn("c_expired", cookies)
        for name in ("c_inf", "c_ninf", "c_nan", "c_true", "c_false", "c_bad", "c_none"):
            self.assertNotIn(name, expires)
        self.assertEqual(expires["c_future"], int(now + 3600))

    def test_safe_bounded_int(self):
        fn = login_import._safe_bounded_int
        self.assertEqual(fn(True, 300, 60, 900), 300)
        self.assertEqual(fn(False, 300, 60, 900), 300)
        self.assertEqual(fn(None, 300, 60, 900), 300)
        self.assertEqual(fn("invalid", 300, 60, 900), 300)
        self.assertEqual(fn(float("inf"), 300, 60, 900), 300)
        self.assertEqual(fn(float("-inf"), 300, 60, 900), 300)
        self.assertEqual(fn(float("nan"), 300, 60, 900), 300)
        self.assertEqual(fn(10, 300, 60, 900), 60)
        self.assertEqual(fn(5000, 300, 60, 900), 900)
        self.assertEqual(fn("180.9", 300, 60, 900), 180)
        self.assertEqual(fn(240, 300, 60, 900), 240)

    def test_session_and_manager_init_reject_bool_and_bad_values(self):
        for bad in (True, False, None, "abc", float("inf"), float("nan")):
            sess = login_import.LoginImportSession(ttl_sec=bad)
            self.assertEqual(sess.ttl_sec, login_import.DEFAULT_TTL_SEC)
            mgr = login_import.LoginImportManager(engine=None, max_sessions=bad, default_ttl_sec=bad)
            self.assertEqual(mgr.max_sessions, login_import.DEFAULT_MAX_SESSIONS)
            self.assertEqual(mgr.default_ttl_sec, login_import.DEFAULT_TTL_SEC)

        sess_low = login_import.LoginImportSession(ttl_sec=5)
        self.assertEqual(sess_low.ttl_sec, 60)
        sess_high = login_import.LoginImportSession(ttl_sec=99999)
        self.assertEqual(sess_high.ttl_sec, 900)

        mgr_bounds = login_import.LoginImportManager(engine=None, max_sessions=99, default_ttl_sec=10)
        self.assertEqual(mgr_bounds.max_sessions, 4)
        self.assertEqual(mgr_bounds.default_ttl_sec, 60)


class TestEngineLoginWaitParsing(unittest.TestCase):
    def test_parse_login_wait(self):
        fn = engine._parse_login_wait
        self.assertEqual(fn(None), 60.0)
        self.assertEqual(fn(True), 60.0)
        self.assertEqual(fn(False), 60.0)
        self.assertEqual(fn("bad"), 60.0)
        self.assertEqual(fn(float("nan")), 60.0)
        self.assertEqual(fn(float("inf")), 60.0)
        self.assertEqual(fn(float("-inf")), 60.0)
        self.assertEqual(fn(-5), 60.0)
        self.assertEqual(fn(0), 0.0)
        self.assertEqual(fn(35), 35.0)
        self.assertEqual(fn("42.5"), 42.5)
        self.assertTrue(math.isfinite(fn(1e500)))
        self.assertEqual(fn(1e500), 60.0)


if __name__ == "__main__":
    unittest.main()
