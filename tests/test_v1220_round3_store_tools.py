"""Regression tests for v1.22.0 Round 3: store analytics hardening and mailtm_otp monotonic countdown."""
from __future__ import annotations

import importlib.util
import io
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import Config
from store import Store


def _load_mailtm():
    spec = importlib.util.spec_from_file_location("mailtm_otp", ROOT / "tools" / "mailtm_otp.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


class TestStoreAnalyticsHardening(unittest.TestCase):
    def test_get_analytics_handles_corrupted_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = Store(Config(base_dir=tmp))
            today = time.strftime("%Y-%m-%d", time.localtime())
            hour = time.strftime("%Y-%m-%d %H", time.localtime())
            st.analytics = {
                "daily": {
                    today: {
                        "calls": "bad",
                        "ok": True,
                        "fail": float("inf"),
                        "latency_ms_sum": float("nan"),
                        "latency_count": -3,
                        "latency_samples": [100, True, False, float("inf"), float("-inf"), float("nan"), -5, 200],
                        "fail_by_reason": {"timeout": "bad", "auth": True, "quota": 2},
                        "by_model": {
                            "muse-image": {
                                "calls": 2,
                                "ok": "x",
                                "fail": True,
                                "latency_ms_sum": 300,
                                "latency_count": 2,
                                "latency_samples": [100, True, float("inf"), 200],
                            },
                            "corrupt": "not-a-dict",
                        },
                        "by_kind": "not-a-dict",
                    }
                },
                "hourly": {
                    hour: {"calls": "bad", "ok": True, "fail": float("inf")},
                },
            }
            out = st.get_analytics(days=7)
            self.assertEqual(out["totals"]["calls"], 0)
            self.assertEqual(out["totals"]["ok"], 0)
            self.assertEqual(out["totals"]["fail"], 0)
            self.assertEqual(out["totals"]["p50_ms"], 150)
            self.assertEqual(out["failure_reasons"]["quota"], 2)
            self.assertEqual(out["failure_reasons"]["timeout"], 0)
            self.assertEqual(out["failure_reasons"]["auth"], 0)
            model_row = next(r for r in out["by_model"] if r["id"] == "muse-image")
            self.assertEqual(model_row["avg_latency_ms"], 150)
            self.assertEqual(model_row["p50_ms"], 150)
            cur_hr = next(h for h in out["hourly_24h"] if h["label"] == hour)
            self.assertEqual(cur_hr["calls"], 0)
            self.assertEqual(cur_hr["ok"], 0)
            self.assertEqual(cur_hr["fail"], 0)


class TestMailTmOtpCountdown(unittest.TestCase):
    def test_poll_countdown_uses_monotonic_not_wall_clock(self):
        mod = _load_mailtm()
        mono_vals = iter([1000.0, 1000.5, 1001.0, 1020.0])

        def fake_monotonic():
            return next(mono_vals, 1020.0)

        buf = io.StringIO()
        with mock.patch.object(mod, "req", return_value=[]), \
             mock.patch.object(mod.time, "monotonic", side_effect=fake_monotonic), \
             mock.patch.object(mod.time, "time", return_value=1_800_000_000.0), \
             mock.patch.object(mod.time, "sleep", return_value=None), \
             redirect_stdout(buf):
            code = mod.poll("tok", 10)
        self.assertIsNone(code)
        text = buf.getvalue()
        self.assertIn("剩余 9s", text)
        self.assertNotIn("-", text.split("剩余 ", 1)[1].split("s", 1)[0])

    def test_extract_otp_code(self):
        mod = _load_mailtm()
        self.assertEqual(mod.extract_otp_code("Copyright 2027. Your code is 482910"), "482910")


if __name__ == "__main__":
    unittest.main()
