"""Regression tests for v1.21.4 Round 2: store deep-copy isolation and config Chromium detection."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config
from config import Config
from store import Store


class TestStoreDeepCopyIsolation(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cfg = Config(base_dir=self._tmp.name)
        self.store = Store(self.cfg)

    def tearDown(self):
        self._tmp.cleanup()

    def test_api_key_returns_are_deep_copies(self):
        created = self.store.add_api_key(
            "k1",
            "sk-test-round2-key-001",
            allowed_accounts=["acc1"],
            allowed_groups=["g1"],
            allowed_models=["muse-image"],
            allowed_endpoints=["image"],
            allowed_ips=["1.2.3.4"],
        )
        created["allowed_accounts"].append("mutated")
        created["allowed_groups"].append("mutated")
        created["allowed_models"].append("mutated")
        created["allowed_endpoints"].append("chat")
        created["allowed_ips"].append("9.9.9.9")

        kid = created["id"]
        internal = next(k for k in self.store.api_keys if k["id"] == kid)
        self.assertEqual(internal["allowed_accounts"], ["acc1"])
        self.assertEqual(internal["allowed_groups"], ["g1"])
        self.assertEqual(internal["allowed_models"], ["muse-image"])
        self.assertEqual(internal["allowed_endpoints"], ["image"])
        self.assertEqual(internal["allowed_ips"], ["1.2.3.4"])

        updated = self.store.update_api_key(kid, note="updated")
        updated["allowed_accounts"].append("mutated2")
        self.assertEqual(internal["allowed_accounts"], ["acc1"])

        reset = self.store.reset_api_key_daily(kid)
        reset["allowed_groups"].append("mutated3")
        self.assertEqual(internal["allowed_groups"], ["g1"])

        topped = self.store.topup_api_key_credits(kid, add_credits=10)
        topped["allowed_models"].append("mutated4")
        self.assertEqual(internal["allowed_models"], ["muse-image"])

    def test_public_proxy_and_node_status_are_deep_copies(self):
        proxy_item = {
            "id": "p1",
            "name": "P1",
            "proxy": {"server": "http://127.0.0.1:8080"},
            "tags": ["t1"],
            "enabled": True,
            "status": {"ok": True, "detail": {"region": "us"}},
        }
        pub_p = Store.public_proxy_item(proxy_item)
        pub_p["status"]["detail"]["region"] = "hacked"
        self.assertEqual(proxy_item["status"]["detail"]["region"], "us")

        node_item = {
            "id": "n1",
            "name": "N1",
            "base_url": "http://127.0.0.1:9000",
            "api_key": "sk-1234567890abcdef",
            "enabled": True,
            "weight": 1,
            "status": {"ok": True, "meta": {"load": 1}},
        }
        pub_n = Store.public_node(node_item)
        pub_n["status"]["meta"]["load"] = 999
        self.assertEqual(node_item["status"]["meta"]["load"], 1)

    def test_set_media_favorite_deep_copies_tags(self):
        self.store.media_meta["a.png"] = {"tags": ["cat"], "favorite": False}
        saved_ref = self.store.media_meta["a.png"]
        self.store.set_media_favorite("a.png", True)
        self.store.media_meta["a.png"]["tags"].append("dog")
        self.assertEqual(saved_ref["tags"], ["cat"])


class TestConfigDetectChromium(unittest.TestCase):
    def test_detects_64bit_edge(self):
        target = r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"
        with mock.patch.dict(os.environ, {"MUSE2API_CHROMIUM": "", "LOCALAPPDATA": ""}, clear=False), \
             mock.patch("config.shutil.which", return_value=None), \
             mock.patch("config.os.path.isfile", side_effect=lambda p: p == target):
            self.assertEqual(config._detect_chromium(), target)

    def test_detects_localappdata_chrome(self):
        local = r"C:\Users\tester\AppData\Local"
        target = os.path.join(local, "Google", "Chrome", "Application", "chrome.exe")
        with mock.patch.dict(os.environ, {"MUSE2API_CHROMIUM": "", "LOCALAPPDATA": local}, clear=False), \
             mock.patch("config.shutil.which", return_value=None), \
             mock.patch("config.os.path.isfile", side_effect=lambda p: p == target):
            self.assertEqual(config._detect_chromium(), target)


if __name__ == "__main__":
    unittest.main()
