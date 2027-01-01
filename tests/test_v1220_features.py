"""Integration tests for v1.22.0 new features:
1. Smart Web Re-Login Inheritance (POST /admin/login-sessions with account_id) & active session UI
2. Real-Time Pool Capacity & 24h Video Slot Forecast (GET /admin/pool/capacity)
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault("MUSE2API_DATA_DIR", _TMP.name)
os.environ.setdefault("MUSE2API_API_KEY", "test-key-v1220-feat")

from fastapi.testclient import TestClient

import app as muse_app


class _FakeSession:
    def __init__(self, **kw):
        self.id = "li_fake01"
        self.token = "tok_fake_v1220"
        self.kw = kw

    def public_info(self):
        return {
            "id": self.id,
            "label": self.kw.get("label", ""),
            "account_id": self.kw.get("account_id"),
            "proxy_label": self.kw.get("proxy_label", ""),
            "groups": list(self.kw.get("groups") or []),
            "status": "ready",
            "ttl_left": 295,
        }


class TestSmartWebReloginInheritance(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(muse_app.app)
        self.hdrs = {"Authorization": f"Bearer {os.environ['MUSE2API_API_KEY']}"}
        self.target_acc = {
            "id": "acc_relogin_01",
            "label": "VIP-Main",
            "groups": ["vip", "us"],
            "proxy": {"server": "http://127.0.0.1:8888", "username": "u", "password": "secret"},
        }

    def test_inherits_label_groups_and_proxy(self):
        captured = {}

        def fake_create(**kw):
            captured.update(kw)
            return _FakeSession(**kw)

        with mock.patch.object(muse_app.store, "get_account", return_value=self.target_acc), \
             mock.patch.object(muse_app.LOGIN_IMPORT_MANAGER, "create_session", side_effect=fake_create):
            r = self.client.post("/admin/login-sessions", json={"account_id": "acc_relogin_01"}, headers=self.hdrs)
        self.assertEqual(r.status_code, 200, r.text)
        data = r.json()
        self.assertTrue(data["inherited_proxy"])
        self.assertEqual(data["target_account_id"], "acc_relogin_01")
        self.assertEqual(captured["label"], "VIP-Main")
        self.assertEqual(captured["groups"], ["vip", "us"])
        self.assertEqual(captured["proxy"]["server"], "http://127.0.0.1:8888")
        self.assertNotIn("secret", data["session"]["proxy_label"])

    def test_direct_proxy_mode_and_explicit_proxy_id_override(self):
        captured = {}

        def fake_create(**kw):
            captured.update(kw)
            return _FakeSession(**kw)

        with mock.patch.object(muse_app.store, "get_account", return_value=self.target_acc), \
             mock.patch.object(muse_app.LOGIN_IMPORT_MANAGER, "create_session", side_effect=fake_create):
            r = self.client.post(
                "/admin/login-sessions",
                json={"account_id": "acc_relogin_01", "proxy_mode": "direct", "groups": ["custom"]},
                headers=self.hdrs,
            )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertFalse(r.json()["inherited_proxy"])
        self.assertIsNone(captured["proxy"])
        self.assertEqual(captured["groups"], ["custom"])

        px_entry = {"id": "px_1", "name": "JP-Proxy", "enabled": True, "proxy": {"server": "http://10.0.0.2:8080"}}
        with mock.patch.object(muse_app.store, "get_account", return_value=self.target_acc), \
             mock.patch.object(muse_app.store, "get_proxy", return_value=px_entry), \
             mock.patch.object(muse_app.LOGIN_IMPORT_MANAGER, "create_session", side_effect=fake_create):
            r2 = self.client.post(
                "/admin/login-sessions",
                json={"account_id": "acc_relogin_01", "proxy_id": "px_1"},
                headers=self.hdrs,
            )
        self.assertEqual(r2.status_code, 200, r2.text)
        self.assertFalse(r2.json()["inherited_proxy"])
        self.assertEqual(captured["proxy"]["server"], "http://10.0.0.2:8080")


class TestPoolCapacityForecast(unittest.TestCase):
    def test_pool_capacity_endpoint_aggregates_accurately(self):
        now = int(time.time())
        accs = [
            # Healthy with 10 videos used in last 24h -> 20 remaining
            {"id": "a1", "enabled": True, "ok": True, "cookie_count": 3, "expires_at": now + 86400,
             "video_24h_count": 10, "video_next_slot_at": now + 3600, "groups": ["vip"]},
            # Video cooling -> chat/image ready, not video ready
            {"id": "a2", "enabled": True, "ok": True, "cookie_count": 3, "expires_at": now + 86400,
             "video_cooldown_left": 600, "video_cooldown_until": now + 600, "video_24h_count": 30,
             "video_next_slot_at": now + 1800, "groups": ["vip", "std"]},
            # Circuit open -> not ready
            {"id": "a3", "enabled": True, "ok": True, "cookie_count": 3, "expires_at": now + 86400,
             "circuit_open_left": 300, "circuit_open_until": now + 300, "groups": ["std"]},
            # Expired
            {"id": "a4", "enabled": True, "ok": True, "cookie_count": 3, "expires_at": now - 10, "groups": ["std"]},
            # Error
            {"id": "a5", "enabled": True, "ok": False, "cookie_count": 0, "groups": []},
            # Disabled
            {"id": "a6", "enabled": False, "ok": True, "cookie_count": 3, "expires_at": now + 86400, "groups": ["vip"]},
        ]
        client = TestClient(muse_app.app)
        hdrs = {"Authorization": f"Bearer {os.environ['MUSE2API_API_KEY']}"}
        with mock.patch.object(muse_app.store, "list_accounts", return_value=accs), \
             mock.patch.object(muse_app.ACCOUNT_POOL, "busy_accounts", {"a1"}):
            r = client.get("/admin/pool/capacity", headers=hdrs)
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertEqual(d["total"], 6)
        self.assertEqual(d["enabled"], 5)
        self.assertEqual(d["busy"], 1)
        self.assertEqual(d["chat_ready"], 2)
        self.assertEqual(d["image_ready"], 2)
        self.assertEqual(d["video_ready"], 1)
        self.assertEqual(d["video_cooldown_count"], 1)
        self.assertEqual(d["circuit_open_count"], 1)
        self.assertEqual(d["expired_count"], 1)
        self.assertEqual(d["error_count"], 1)
        self.assertEqual(d["video_24h_used"], 10)
        self.assertEqual(d["video_slots_total"], 30)
        self.assertEqual(d["video_slots_remaining"], 20)
        self.assertEqual(d["next_recovery_at"], now + 300)
        self.assertEqual(d["next_video_slot_at"], now + 1800)
        by_grp = {g["group"]: g for g in d["groups"]}
        self.assertEqual(by_grp["vip"]["chat_ready"], 2)
        self.assertEqual(by_grp["vip"]["video_ready"], 1)
        self.assertEqual(by_grp["vip"]["video_slots_remaining"], 20)
        self.assertEqual(by_grp["std"]["chat_ready"], 1)
        self.assertEqual(by_grp["std"]["video_ready"], 0)


class TestFrontendFeatureMarkers(unittest.TestCase):
    def test_admin_html_markers_and_js_syntax(self):
        admin_b = (ROOT / "admin.html").read_bytes()
        self.assertNotIn(b"\r\n", admin_b)
        for marker in (b"wlAccountSel", b"wlActiveSessionsBox", b"poolCapacityStrip"):
            self.assertIn(marker, admin_b)
        chk = subprocess.run([sys.executable, str(ROOT / "tools" / "build_admin.py"), "--check"], capture_output=True, text=True)
        self.assertEqual(chk.returncode, 0, chk.stdout + chk.stderr)
        for js in ("weblogin.js", "pool.js", "core.js"):
            r = subprocess.run(["node", "--check", str(ROOT / "web" / "js" / js)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, f"{js}: {r.stderr}")


if __name__ == "__main__":
    unittest.main()
