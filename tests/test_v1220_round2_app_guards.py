"""Regression tests for v1.22.0 Round 2: app.py EstimateRequest, analytics, summary, media, contact-sheet guards."""
from __future__ import annotations

import asyncio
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
os.environ.setdefault("MUSE2API_API_KEY", "test-key-v1220-r2")

from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

import app as muse_app


class TestV1220Round2AppGuards(unittest.TestCase):
    def test_estimate_request_rejects_bool(self):
        for field in ("n", "duration"):
            for bad in (True, False):
                with self.assertRaises(ValidationError):
                    muse_app.EstimateRequest(**{field: bad})
        ok = muse_app.EstimateRequest(model="muse-image", n=2, duration=None)
        self.assertEqual(ok.n, 2)
        client = TestClient(muse_app.app)
        hdrs = {"Authorization": f"Bearer {os.environ['MUSE2API_API_KEY']}"}
        r = client.post("/v1/estimate", json={"model": "muse-image", "n": True}, headers=hdrs)
        self.assertEqual(r.status_code, 422)

    def test_analytics_and_export_guards(self):
        seen = []
        with mock.patch.object(muse_app.store, "get_analytics", side_effect=lambda days: seen.append(days) or {"days": days, "daily_series": []}):
            res1 = muse_app.admin_analytics(days=True)
            res2 = muse_app.export_analytics(days=False, format="json")
        self.assertEqual(res1["days"], 7)
        self.assertEqual(res2["days"], 7)
        self.assertEqual(seen, [7, 7])
        with self.assertRaises(HTTPException) as ctx:
            muse_app.export_analytics(days=7, format="xml")
        self.assertEqual(ctx.exception.status_code, 400)

    def test_admin_summary_survives_corrupt_key_expires_at(self):
        bad_keys = [
            {"id": "k1", "enabled": True, "expires_at": "bad"},
            {"id": "k2", "enabled": True, "expires_at": True},
            {"id": "k3", "enabled": True, "expires_at": float("inf")},
            {"id": "k4", "enabled": True, "expires_at": 1},
        ]
        with mock.patch.object(muse_app.store, "list_api_keys", return_value=bad_keys):
            summary = muse_app.admin_summary(_="viewer")
        self.assertEqual(summary["api_keys"]["expired"], 1)

    def test_admin_media_survives_corrupt_s3_updated_at(self):
        meta = {
            "a.png": {"external_url": "https://cdn.example.com/a.png", "updated_at": "bad"},
            "b.png": {"external_url": "https://cdn.example.com/b.png", "updated_at": True},
            "c.png": {"external_url": "https://cdn.example.com/c.png", "updated_at": float("inf")},
        }
        with mock.patch.object(muse_app, "_storage_entries", return_value=([], [])), \
             mock.patch.object(muse_app.store, "all_media_meta", return_value=meta), \
             mock.patch.object(muse_app.store, "favorite_media_names", return_value=set()):
            res = muse_app.admin_media(_="viewer")
        self.assertEqual(res["count"], 3)
        self.assertTrue(all(item["mtime"] == 0 for item in res["media"]))

    def test_contact_sheet_for_media_bool_dims_fall_back_to_defaults(self):
        captured = []

        def fake_gen(media_dir, name, cols, rows):
            captured.append((cols, rows))
            out = Path(media_dir) / "sheet.png"
            out.write_bytes(b"png")
            return out

        with tempfile.TemporaryDirectory() as tmp:
            old_dir = muse_app.CFG.base_dir
            muse_app.CFG.base_dir = tmp
            Path(muse_app.CFG.media_dir).mkdir(parents=True, exist_ok=True)
            (Path(muse_app.CFG.media_dir) / "v.mp4").write_bytes(b"mp4")
            try:
                with mock.patch.object(muse_app, "generate_contact_sheet", side_effect=fake_gen), \
                     mock.patch.object(muse_app.store, "set_media_info", return_value={}), \
                     mock.patch.object(muse_app, "_maybe_sync_media_to_s3", return_value=""):
                    res = asyncio.run(muse_app._contact_sheet_for_media("v.mp4", cols=True, rows=False))
                self.assertEqual(captured, [(3, 2)])
                self.assertEqual(res["cols"], 3)
                self.assertEqual(res["rows"], 2)
            finally:
                muse_app.CFG.base_dir = old_dir


if __name__ == "__main__":
    unittest.main()
