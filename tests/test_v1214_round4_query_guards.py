"""Regression tests for v1.21.4 Round 4: query parameter bool safety and clamping."""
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
os.environ.setdefault("MUSE2API_API_KEY", "test-key-v1214-r4")

import app as muse_app


class TestClampQueryInt(unittest.TestCase):
    def test_clamp_query_int_behavior(self):
        fn = muse_app._clamp_query_int
        self.assertEqual(fn(True, 50, 1, 200), 50)
        self.assertEqual(fn(False, 50, 1, 200), 50)
        self.assertEqual(fn(None, 50, 1, 200), 50)
        self.assertEqual(fn("abc", 50, 1, 200), 50)
        self.assertEqual(fn(float("inf"), 50, 1, 200), 50)
        self.assertEqual(fn(float("nan"), 50, 1, 200), 50)
        self.assertEqual(fn(-10, 50, 1, 200), 1)
        self.assertEqual(fn(0, 50, 0, 200), 0)
        self.assertEqual(fn(0, 50, 1, 200), 1)
        self.assertEqual(fn(999, 50, 1, 200), 200)
        self.assertEqual(fn("25", 50, 1, 200), 25)
        self.assertEqual(fn(15, 50, 1, 200), 15)


class TestQueryHandlersBoolSafety(unittest.TestCase):
    def test_usage_history_bool_days_uses_default_7(self):
        for bad in (True, False):
            res = muse_app.get_v1_usage_history(days=bad, principal={"is_master": True})
            self.assertEqual(len(res["days"]), 7)

    def test_filter_tasks_bool_limit_uses_default_20(self):
        tasks = [
            {"id": f"t{i}", "kind": "image", "status": "completed", "created_at": i}
            for i in range(30)
        ]
        with mock.patch.object(muse_app.store, "snapshot_tasks", return_value=tasks):
            for bad in (True, False):
                res = muse_app._filter_tasks_for_principal("image", {"is_master": True}, limit=bad)
                self.assertEqual(len(res), 20)

    def test_summarize_batches_bool_limit_uses_default_20(self):
        tasks = [
            {"id": f"t{i}", "batch_id": f"b{i}", "status": "completed", "created_at": i}
            for i in range(30)
        ]
        for bad in (True, False):
            res = muse_app._summarize_batches(tasks, limit=bad)
            self.assertEqual(len(res), 20)

    def test_admin_audit_logs_deliveries_requests_bool_limit(self):
        with muse_app._AUDIT_LOCK:
            muse_app._AUDIT_LOG.clear()
            for i in range(120):
                muse_app._AUDIT_LOG.append({"event": "e", "target": str(i), "detail": ""})
        with muse_app._LOG_BUFFER_LOCK:
            muse_app._LOG_BUFFER.clear()
            for i in range(120):
                muse_app._LOG_BUFFER.append({"level": "INFO", "message": str(i)})
        with muse_app._WEBHOOK_DELIVERIES_LOCK:
            muse_app._WEBHOOK_DELIVERIES.clear()
            for i in range(30):
                muse_app._WEBHOOK_DELIVERIES.append({"id": f"d{i}", "event": "e"})
        with muse_app._REQ_TRACE_LOCK:
            muse_app._REQ_TRACE.clear()
            for i in range(70):
                muse_app._REQ_TRACE.append({"status": 200, "path": f"/p{i}"})

        for bad in (True, False):
            self.assertEqual(len(muse_app.admin_audit(limit=bad)["events"]), 50)
            self.assertEqual(len(muse_app.admin_logs(limit=bad)["logs"]), 100)
            self.assertEqual(len(muse_app.list_webhook_deliveries(limit=bad)["deliveries"]), 20)
            self.assertEqual(len(muse_app.admin_requests(limit=bad)["requests"]), 50)

    def test_admin_tasks_and_export_bool_limit(self):
        captured = []
        with mock.patch.object(muse_app.store, "list_tasks", side_effect=lambda lim: captured.append(lim) or []), \
             mock.patch.object(muse_app.store, "task_count", return_value=0):
            muse_app.admin_tasks(limit=True)
            muse_app.admin_tasks(limit=False)
            muse_app.export_tasks_report(format="json", limit=True)
            muse_app.export_tasks_report(format="json", limit=False)
        self.assertEqual(captured, [50, 50, 5000, 5000])


if __name__ == "__main__":
    unittest.main()
