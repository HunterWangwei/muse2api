"""Round 4 (v1.20.0) Sub-key Self-Service Portal v3 checks."""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ["MUSE2API_KEY"] = "test-master-key-123456"

from fastapi.testclient import TestClient  # noqa: E402
import app as app_mod  # noqa: E402


def test_portal_v3_html_and_js_syntax():
    client = TestClient(app_mod.app)
    r = client.get("/portal")
    assert r.status_code == 200, r.status_code
    html = r.text
    for marker in (
        "/v1/usage/history",
        "/v1/estimate",
        "/v1/batch/tasks",
        "execCommand",
        "portalLang",
        "portalToast",
        "mRes.ok",
        "recommended_script",
        "mappedModels",
        "data-batch-id",
    ):
        assert marker in html, f"Missing Portal v3 marker: {marker}"

    # Zero unsafe inline onclick attributes in Portal v3
    assert "onclick=" not in html, "Portal v3 should use event listeners, not inline onclick"

    m = re.search(r"<script>([\s\S]*?)</script>", html)
    assert m, "Missing inline <script> in /portal"
    js_code = m.group(1)
    nr = subprocess.run(["node", "-e", "new Function(process.argv[1]); console.log('PORTAL_JS_OK');", js_code],
                        capture_output=True, text=True, encoding="utf-8")
    assert nr.returncode == 0, f"Portal JS syntax error: {nr.stderr or nr.stdout}"
    print(f"PASS: /portal v3 markers, no inline onclick & {nr.stdout.strip()}")


if __name__ == "__main__":
    test_portal_v3_html_and_js_syntax()
    print("ALL v1.20.0 ROUND 4 PORTAL V3 TESTS PASSED")
