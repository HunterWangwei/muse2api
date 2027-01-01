"""Regression tests for v1.24.0 Round 2: store maintenance deep-copy/sanitization & backup queue restore."""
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

_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault("MUSE2API_DATA_DIR", _TMP.name)
os.environ.setdefault("MUSE2API_API_KEY", "test-key-v1240-r2")

from fastapi.testclient import TestClient

import app as muse_app
from config import Config
from generation_timing import QueuePolicy
from store import Store


class TestMaintenanceDeepCopyAndSanitize(unittest.TestCase):
    def test_deep_copy_and_corrupt_weights(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = Store(Config(base_dir=tmp))
            m1 = st.get_maintenance()
            m1["credit_weights"]["video"] = 9999
            self.assertEqual(st.get_maintenance()["credit_weights"]["video"], 20)

            st.maintenance = {
                "keepalive_interval_min": True,
                "credit_weights": {"chat": True, "image": float("inf"), "video": -5},
            }
            m2 = st.get_maintenance()
            self.assertEqual(m2["keepalive_interval_min"], 15)
            self.assertEqual(m2["credit_weights"], {"chat": 1, "image": 5, "video": 0})

            saved = st.save_maintenance({"credit_weights": {"chat": "3.8", "image": True, "video": float("nan")}})
            self.assertEqual(saved["credit_weights"], {"chat": 3, "image": 5, "video": 0})


class TestBackupImportQueueSettings(unittest.TestCase):
    def test_backup_import_restores_valid_queue_and_rejects_bool(self):
        with tempfile.TemporaryDirectory() as tmp:
            policy = QueuePolicy(os.path.join(tmp, "q.json"))
            lock = muse_app.ConcurrencyLock(limit=2)
            client = TestClient(muse_app.app)
            hdrs = {"Authorization": f"Bearer {os.environ['MUSE2API_API_KEY']}"}
            with mock.patch.object(muse_app, "QUEUE_POLICY", policy), \
                 mock.patch.object(muse_app, "GEN_LOCK", lock), \
                 mock.patch.object(muse_app.store, "import_backup", return_value={"accounts": 0}):
                r = client.post(
                    "/admin/backup/import",
                    json={"mode": "merge", "backup": {"format": "muse2api-backup-v1", "queue_settings": {"queue_timeout": 1200, "max_concurrency": 5}}},
                    headers=hdrs,
                )
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual(policy.settings(), {"queue_timeout": 1200, "max_concurrency": 5})
                self.assertEqual(lock.limit, 5)

                # Boolean must NOT be coerced to 1
                r2 = client.post(
                    "/admin/backup/import",
                    json={"mode": "merge", "backup": {"format": "muse2api-backup-v1", "queue_settings": {"queue_timeout": True, "max_concurrency": True}}},
                    headers=hdrs,
                )
                self.assertEqual(r2.status_code, 200, r2.text)
                self.assertEqual(policy.settings(), {"queue_timeout": 1200, "max_concurrency": 5})
                self.assertEqual(lock.limit, 5)


if __name__ == "__main__":
    unittest.main()
