"""Regression tests for v1.22.0 Round 1: proxy IPv6, CDP timeout safety, and thumbnails grid dims."""
from __future__ import annotations

import json
import math
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cdp
import proxy
import thumbnails


class TestProxyNormalizeServer(unittest.TestCase):
    def test_rejects_non_str_and_malformed_ipv6(self):
        for bad in (None, 123, ["http://127.0.0.1:8080"], "http://[bad:host:name]:8080", "http://[::1%eth0]:8080"):
            with self.assertRaises(ValueError, msg=f"expected ValueError for {bad!r}"):
                proxy.normalize_server(bad)

    def test_canonicalizes_valid_ipv6(self):
        self.assertEqual(
            proxy.normalize_server("http://[0:0:0:0:0:0:0:1]:8080"),
            "http://[::1]:8080",
        )
        self.assertEqual(
            proxy.normalize_server("socks5h://[2001:0db8:0000:0000:0000:0000:0000:0001]:1080"),
            "socks5h://[2001:db8::1]:1080",
        )


class _FakeWS:
    def __init__(self):
        self.timeouts = []
        self.sent = []

    def settimeout(self, t):
        self.timeouts.append(t)

    def send(self, data):
        self.sent.append(json.loads(data))

    def recv(self):
        if self.sent:
            return json.dumps({"id": self.sent[-1]["id"], "result": {}})
        raise TimeoutError()

    def close(self):
        pass


class TestCdpTimeoutSafety(unittest.TestCase):
    def test_safe_timeout(self):
        fn = cdp._safe_timeout
        self.assertEqual(fn(None, 90.0), 90.0)
        self.assertEqual(fn(True, 90.0), 90.0)
        self.assertEqual(fn(False, 90.0), 90.0)
        self.assertEqual(fn(float("inf"), 90.0), 90.0)
        self.assertEqual(fn(float("-inf"), 90.0), 90.0)
        self.assertEqual(fn(float("nan"), 90.0), 90.0)
        self.assertEqual(fn(-5, 90.0), 90.0)
        self.assertEqual(fn(0, 90.0), 90.0)
        self.assertEqual(fn(0, 90.0, allow_zero=True), 0.0)
        self.assertEqual(fn("bad", 90.0), 90.0)
        self.assertEqual(fn("12.5", 90.0), 12.5)
        self.assertTrue(math.isfinite(fn(1e500, 90.0)))

    def test_send_and_pump_ignore_bool_inf_nan_negative(self):
        fake = _FakeWS()
        with mock.patch("cdp.websocket.create_connection", return_value=fake):
            client = cdp.CDP("ws://127.0.0.1/dummy", timeout=True)
            self.assertEqual(client.timeout, 90.0)
            for bad in (True, False, float("inf"), float("nan"), -5):
                res = client.send("Runtime.evaluate", {}, timeout=bad)
                self.assertIn("id", res)
                self.assertEqual(fake.timeouts[-1], 90.0)
                client.pump(bad, sock_timeout=bad)


class TestThumbnailsContactSheetDims(unittest.TestCase):
    def test_rejects_bool_nan_inf_and_invalid_strings(self):
        with tempfile.TemporaryDirectory() as tmp:
            for bad in (True, False, float("inf"), float("-inf"), float("nan"), "bad"):
                with self.assertRaises(ValueError, msg=f"expected ValueError for cols={bad!r}"):
                    thumbnails.generate_contact_sheet(tmp, "demo.mp4", cols=bad, rows=2)
                with self.assertRaises(ValueError, msg=f"expected ValueError for rows={bad!r}"):
                    thumbnails.generate_contact_sheet(tmp, "demo.mp4", cols=3, rows=bad)


if __name__ == "__main__":
    unittest.main()
