"""Regression tests for v1.23.0: one-click account web re-login, identity fingerprint dedup, and GHA cache."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault("MUSE2API_DATA_DIR", _TMP.name)
os.environ.setdefault("MUSE2API_API_KEY", "test-key-v1230")

import app as muse_app
import engine
import login_import
from config import Config
from store import Store


class TestExtractSessionUid(unittest.TestCase):
    def test_extracts_hashed_uid_without_plaintext_email(self):
        uid1 = engine._extract_session_uid({"user_id": "User_ABC", "vm_id": "vm-1"})
        uid2 = engine._extract_session_uid({"user_id": "user_abc", "vm_id": "vm-2"})
        self.assertTrue(uid1.startswith("usr:"))
        self.assertEqual(uid1, uid2)

        uid_email = engine._extract_session_uid({"email": "Alice@Example.com"})
        self.assertTrue(uid_email.startswith("usr:"))
        self.assertNotIn("alice", uid_email.lower())
        self.assertNotIn("example.com", uid_email.lower())

        uid_nested = engine._extract_session_uid({"user": {"id": 12345}})
        self.assertTrue(uid_nested.startswith("usr:"))

        uid_vm = engine._extract_session_uid({"vm_id": "VM-XYZ"})
        self.assertTrue(uid_vm.startswith("vm:"))

        self.assertEqual(engine._extract_session_uid({}), "")
        self.assertEqual(engine._extract_session_uid(None), "")


class TestStoreFindMatchingAccount(unittest.TestCase):
    def test_matches_uid_then_hatch_sess_and_respects_exclude_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = Store(Config(base_dir=tmp))
            a1 = st.add_account({"hatch_sess": "sess_a"}, label="A", muse_uid="usr:aaa")
            a2 = st.add_account({"hatch_sess": "sess_b"}, label="B", muse_uid="usr:bbb")
            self.assertEqual(st.find_matching_account(muse_uid="usr:aaa")["id"], a1["id"])
            self.assertIsNone(st.find_matching_account(muse_uid="usr:aaa", exclude_id=a1["id"]))
            self.assertEqual(st.find_matching_account(muse_uid="usr:new", hatch_sess="sess_b")["id"], a2["id"])
            self.assertIsNone(st.find_matching_account(muse_uid="usr:none", hatch_sess="sess_none"))
            pub = st.list_accounts()
            self.assertTrue(all(item["has_muse_uid"] for item in pub))


class TestFinalizeLoginImportDedupAndConflict(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.st = Store(Config(base_dir=self._tmp.name))
        self.a1 = self.st.add_account({"hatch_sess": "old_sess_a"}, label="Acc-A", groups=["vip"], muse_uid="usr:uid_a")
        self.a2 = self.st.add_account({"hatch_sess": "old_sess_b"}, label="Acc-B", groups=["std"], muse_uid="usr:uid_b")

    def tearDown(self):
        self._tmp.cleanup()

    def _run_finalize(self, *, account_id=None, muse_uid="", hatch_sess="new_sess", label="", groups=None):
        sess = login_import.LoginImportSession(account_id=account_id, label=label, groups=groups)
        sess.muse_uid = muse_uid
        with mock.patch.object(muse_app, "store", self.st), \
             mock.patch.object(muse_app.ACCOUNT_POOL, "busy_accounts", set()):
            return muse_app._finalize_login_import_account(
                sess,
                {"hatch_sess": hatch_sess},
                {"hatch_sess": 1_900_000_000},
                True,
                "网页登录自动导入（会话已验证）",
            )

    def test_relogin_same_account_updates_in_place(self):
        res = self._run_finalize(account_id=self.a1["id"], muse_uid="usr:uid_a", hatch_sess="fresh_a")
        self.assertEqual(res["mode"], "updated")
        self.assertFalse(res["deduplicated"])
        self.assertEqual(res["id"], self.a1["id"])
        self.assertEqual(len(self.st.accounts), 2)
        updated = self.st.get_account(self.a1["id"])
        self.assertEqual(updated["cookies"]["hatch_sess"], "fresh_a")
        self.assertEqual(updated["muse_uid"], "usr:uid_a")

    def test_relogin_cross_account_conflict_raises_value_error_and_sets_error_status(self):
        with self.assertRaises(ValueError) as ctx:
            self._run_finalize(account_id=self.a1["id"], muse_uid="usr:uid_b", hatch_sess="fresh_b")
        self.assertIn("为防串号已取消覆盖", str(ctx.exception))
        # Ensure Acc-A was NOT overwritten
        self.assertEqual(self.st.get_account(self.a1["id"])["cookies"]["hatch_sess"], "old_sess_a")

        # Also test via LoginImportSession.check_and_import surfaces exact ValueError message
        sess = login_import.LoginImportSession(
            account_id=self.a1["id"],
            verify_fn=lambda c, e, p: {"cookies": c, "cookies_exp": e, "muse_uid": "usr:uid_b"},
            import_fn=lambda s, c, e, v, n: muse_app._finalize_login_import_account(s, c, e, v, n),
        )
        fake_msg = {"result": {"cookies": [{"domain": "muse.ai", "path": "/", "name": "hatch_sess", "value": "fresh_b", "expires": 1_900_000_000}]}}
        with mock.patch.object(muse_app, "store", self.st), \
             mock.patch.object(muse_app.ACCOUNT_POOL, "busy_accounts", set()), \
             mock.patch.object(sess, "cmd", return_value=fake_msg):
            ok = sess.check_and_import(force_on_transient=True)
        self.assertFalse(ok)
        self.assertEqual(sess.status, "error")
        self.assertIn("为防串号已取消覆盖", sess.error)

    def test_new_import_matching_existing_account_auto_deduplicates(self):
        res = self._run_finalize(account_id=None, muse_uid="usr:uid_a", hatch_sess="fresh_a_dup", label="DupLabel", groups=["other"])
        self.assertEqual(res["mode"], "updated")
        self.assertTrue(res["deduplicated"])
        self.assertEqual(res["id"], self.a1["id"])
        self.assertEqual(len(self.st.accounts), 2)
        updated = self.st.get_account(self.a1["id"])
        self.assertEqual(updated["label"], "Acc-A")
        self.assertEqual(updated["groups"], ["vip"])
        self.assertEqual(updated["cookies"]["hatch_sess"], "fresh_a_dup")

    def test_new_import_unique_account_creates_new_with_muse_uid(self):
        res = self._run_finalize(account_id=None, muse_uid="usr:uid_c", hatch_sess="sess_c", label="Acc-C")
        self.assertEqual(res["mode"], "created")
        self.assertFalse(res["deduplicated"])
        self.assertEqual(len(self.st.accounts), 3)
        created = self.st.get_account(res["id"])
        self.assertEqual(created["muse_uid"], "usr:uid_c")


class TestFrontendAndWorkflowMarkers(unittest.TestCase):
    def test_admin_html_js_syntax_and_gha_cache(self):
        admin_b = (ROOT / "admin.html").read_bytes()
        self.assertNotIn(b"\r\n", admin_b)
        for marker in (b"poolReloginStrip", b"cookieUpdateDialog", b'data-pool-act="webrelogin"', b"startAccountWebRelogin"):
            self.assertIn(marker, admin_b)
        chk = subprocess.run([sys.executable, str(ROOT / "tools" / "build_admin.py"), "--check"], capture_output=True, text=True)
        self.assertEqual(chk.returncode, 0, chk.stdout + chk.stderr)
        for js in ("pool.js", "weblogin.js", "i18n.js"):
            r = subprocess.run(["node", "--check", str(ROOT / "web" / "js" / js)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, f"{js}: {r.stderr}")
        yml = (ROOT / ".github" / "workflows" / "docker-ghcr.yml").read_text(encoding="utf-8")
        self.assertIn("cache-from: type=gha", yml)
        self.assertIn("cache-to: type=gha,mode=max", yml)


if __name__ == "__main__":
    unittest.main()
