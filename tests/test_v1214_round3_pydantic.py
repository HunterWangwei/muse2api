"""Regression tests for v1.21.4 Round 3: Pydantic request models reject bool in int fields."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault("MUSE2API_DATA_DIR", _TMP.name)
os.environ.setdefault("MUSE2API_API_KEY", "test-key-v1214-r3")

from fastapi.testclient import TestClient
from pydantic import ValidationError

import app as muse_app


class TestPydanticBoolRejection(unittest.TestCase):
    def test_image_request_rejects_bool(self):
        for field in ("n", "timeout"):
            for bad in (True, False):
                with self.assertRaises(ValidationError):
                    muse_app.ImageRequest(prompt="cat", **{field: bad})
        ok = muse_app.ImageRequest(prompt="cat", n=2, timeout=None)
        self.assertEqual(ok.n, 2)
        self.assertIsNone(ok.timeout)

    def test_video_request_rejects_bool_timeout(self):
        for bad in (True, False):
            with self.assertRaises(ValidationError):
                muse_app.VideoRequest(prompt="dog", timeout=bad)
        ok = muse_app.VideoRequest(prompt="dog", timeout=30)
        self.assertEqual(ok.timeout, 30)
        self.assertIsNone(muse_app.VideoRequest(prompt="dog", timeout=None).timeout)

    def test_chat_request_rejects_bool(self):
        for field in ("max_tokens", "timeout"):
            for bad in (True, False):
                with self.assertRaises(ValidationError):
                    muse_app.ChatRequest(prompt="hi", **{field: bad})
        ok = muse_app.ChatRequest(prompt="hi", max_tokens=256, timeout=60)
        self.assertEqual(ok.max_tokens, 256)
        self.assertEqual(ok.timeout, 60)

    def test_responses_request_rejects_bool(self):
        for field in ("max_output_tokens", "timeout"):
            for bad in (True, False):
                with self.assertRaises(ValidationError):
                    muse_app.ResponsesRequest(input="hi", **{field: bad})
        ok = muse_app.ResponsesRequest(input="hi", max_output_tokens=128, timeout=None)
        self.assertEqual(ok.max_output_tokens, 128)
        self.assertIsNone(ok.timeout)

    def test_account_patch_rejects_bool_priority(self):
        for bad in (True, False):
            with self.assertRaises(ValidationError):
                muse_app.AccountPatch(priority=bad)
        self.assertEqual(muse_app.AccountPatch(priority=5).priority, 5)
        self.assertIsNone(muse_app.AccountPatch(priority=None).priority)

    def test_anthropic_messages_request_rejects_bool(self):
        for field in ("max_tokens", "timeout"):
            for bad in (True, False):
                with self.assertRaises(ValidationError):
                    muse_app.AnthropicMessagesRequest(messages=[], **{field: bad})
        ok = muse_app.AnthropicMessagesRequest(messages=[], max_tokens=1024, timeout=45)
        self.assertEqual(ok.max_tokens, 1024)
        self.assertEqual(ok.timeout, 45)

    def test_http_422_on_bool_priority_and_timeout(self):
        client = TestClient(muse_app.app)
        headers = {"Authorization": f"Bearer {os.environ['MUSE2API_API_KEY']}"}
        r1 = client.patch("/admin/accounts/does-not-exist", json={"priority": True}, headers=headers)
        self.assertEqual(r1.status_code, 422)
        r2 = client.post("/v1/chat/completions", json={"prompt": "hi", "timeout": True}, headers=headers)
        self.assertEqual(r2.status_code, 422)


if __name__ == "__main__":
    unittest.main()
