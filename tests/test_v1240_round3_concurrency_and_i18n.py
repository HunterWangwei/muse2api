"""Regression tests for v1.24.0 Round 3: runtime-adjustable concurrency (default 2) & static HTML i18n."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault("MUSE2API_DATA_DIR", _TMP.name)
os.environ.setdefault("MUSE2API_API_KEY", "test-key-v1240-r3")

from fastapi.testclient import TestClient
from pydantic import ValidationError

import app as muse_app
from config import Config
from generation_timing import QueuePolicy, QueueSettings


class TestDynamicConcurrencyLock(unittest.TestCase):
    def test_config_default_concurrency_is_2(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MUSE2API_CONCURRENCY", None)
            self.assertEqual(Config().max_concurrency, 2)

    def test_set_limit_wakes_waiter_and_scales_down_safely(self):
        lock = muse_app.ConcurrencyLock(limit=2)
        self.assertTrue(lock.acquire(blocking=False))
        self.assertTrue(lock.acquire(blocking=False))
        self.assertFalse(lock.acquire(blocking=False))

        acquired_event = threading.Event()

        def waiter():
            if lock.acquire(timeout=3.0):
                acquired_event.set()

        t = threading.Thread(target=waiter, daemon=True)
        t.start()
        time.sleep(0.05)
        self.assertFalse(acquired_event.is_set())

        # Raise limit from 2 -> 3: waiter must wake up immediately
        lock.set_limit(3)
        self.assertTrue(acquired_event.wait(timeout=1.5))
        self.assertEqual(lock.in_use, 3)

        # Lower limit while 3 tasks are active: existing tasks finish naturally
        lock.set_limit(1)
        self.assertFalse(lock.acquire(blocking=False))
        lock.release()
        lock.release()
        self.assertFalse(lock.acquire(blocking=False))  # still 1 in use == limit 1
        lock.release()
        self.assertEqual(lock.in_use, 0)
        self.assertTrue(lock.acquire(blocking=False))
        self.assertFalse(lock.acquire(blocking=False))
        lock.release()

        with self.assertRaises(ValueError):
            lock.set_limit(True)

    def test_queue_settings_validation_and_endpoints(self):
        with self.assertRaises(ValidationError):
            QueueSettings(max_concurrency=True)
        with self.assertRaises(ValidationError):
            QueueSettings(max_concurrency=0)
        with self.assertRaises(ValidationError):
            QueueSettings(max_concurrency=33)

        with tempfile.TemporaryDirectory() as tmp:
            policy = QueuePolicy(os.path.join(tmp, "generation-queue.json"))
            lock = muse_app.ConcurrencyLock(limit=2)
            client = TestClient(muse_app.app)
            hdrs = {"Authorization": f"Bearer {os.environ['MUSE2API_API_KEY']}"}
            with mock.patch.object(muse_app, "QUEUE_POLICY", policy), \
                 mock.patch.object(muse_app, "GEN_LOCK", lock):
                r_get = client.get("/admin/generation-queue", headers=hdrs)
                self.assertEqual(r_get.status_code, 200)
                self.assertEqual(r_get.json()["effective_max_concurrency"], 2)

                r_put = client.put(
                    "/admin/generation-queue",
                    json={"queue_timeout": 1800, "max_concurrency": 6},
                    headers=hdrs,
                )
                self.assertEqual(r_put.status_code, 200, r_put.text)
                self.assertEqual(lock.limit, 6)
                self.assertEqual(r_put.json()["effective_max_concurrency"], 6)
                self.assertEqual(muse_app._effective_video_queue_limit(), 24)

                # Reload from disk preserves max_concurrency
                reloaded = QueuePolicy(os.path.join(tmp, "generation-queue.json"))
                self.assertEqual(reloaded.settings()["max_concurrency"], 6)

                r_cap = client.get("/admin/pool/capacity", headers=hdrs)
                self.assertEqual(r_cap.status_code, 200)
                self.assertEqual(r_cap.json()["concurrency"]["limit"], 6)


class TestV1240FrontendAndI18n(unittest.TestCase):
    def test_admin_html_markers_js_and_index_i18n(self):
        admin_b = (ROOT / "admin.html").read_bytes()
        self.assertNotIn(b"\r\n", admin_b)
        for marker in (b"generationMaxConcurrency", b"fillConcurrencyByAccounts"):
            self.assertIn(marker, admin_b)
        chk = subprocess.run([sys.executable, str(ROOT / "tools" / "build_admin.py"), "--check"], capture_output=True, text=True)
        self.assertEqual(chk.returncode, 0, chk.stdout + chk.stderr)
        for js in ("updater.js", "pool.js", "i18n.js"):
            r = subprocess.run(["node", "--check", str(ROOT / "web" / "js" / js)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, f"{js}: {r.stderr}")

        # Verify web/index.html static Chinese UI strings (excluding language switcher labels) are covered
        js_code = """
const fs = require('fs');
const vm = require('vm');
const src = fs.readFileSync(process.argv[1], 'utf8');
const noop = () => {};
const el = () => ({ value: 'zh', textContent: '', innerHTML: '', setAttribute: noop, getAttribute: () => null, addEventListener: noop, querySelectorAll: () => [], children: [] });
const ctx = {
  document: { getElementById: el, querySelectorAll: () => [], documentElement: { lang: 'zh' }, title: '', body: {}, createTreeWalker: () => ({ nextNode: () => null }) },
  navigator: { language: 'zh-CN' },
  NodeFilter: { SHOW_TEXT: 4 },
  localStorage: { getItem: () => null, setItem: noop },
  location: { search: '' },
  MutationObserver: class { observe(){} disconnect(){} },
  console
};
vm.createContext(ctx);
vm.runInContext(src + '\\nthis.__OUT__ = Object.keys(I18N_EN);', ctx);
console.log(JSON.stringify(ctx.__OUT__));
"""
        out = subprocess.check_output(["node", "-e", js_code, str(ROOT / "web" / "js" / "i18n.js")], text=True, encoding="utf-8")
        en_keys = set(json.loads(out))

        class Sc(HTMLParser):
            def __init__(self):
                super().__init__()
                self.stack = []
                self.skip_tag = 0
                self.skip_i18n = 0
                self.miss = []
            def handle_starttag(self, tag, attrs):
                ad = dict(attrs)
                has_i = bool(ad.get("data-i18n"))
                if tag in ("script", "style", "code", "pre"):
                    self.skip_tag += 1
                if has_i:
                    self.skip_i18n += 1
                for k in ("placeholder", "title", "aria-label"):
                    v = (ad.get(k) or "").strip()
                    if v and re.search(r"[\u4e00-\u9fff]", v) and v != "Language / 语言" and v not in en_keys:
                        self.miss.append((f"@{k}", v))
                self.stack.append((tag, has_i))
            def handle_endtag(self, tag):
                for i in range(len(self.stack) - 1, -1, -1):
                    t, has_i = self.stack[i]
                    if t == tag:
                        self.stack.pop(i)
                        if t in ("script", "style", "code", "pre"):
                            self.skip_tag = max(0, self.skip_tag - 1)
                        if has_i:
                            self.skip_i18n = max(0, self.skip_i18n - 1)
                        break
            def handle_data(self, data):
                t = data.strip()
                if not self.skip_tag and not self.skip_i18n and t and re.search(r"[\u4e00-\u9fff]", t) and t != "中文" and t not in en_keys:
                    self.miss.append(("text", t))

        sc = Sc()
        sc.feed((ROOT / "web" / "index.html").read_text(encoding="utf-8"))
        self.assertEqual(sc.miss, [], f"uncovered strings in web/index.html: {sc.miss}")


if __name__ == "__main__":
    unittest.main()
