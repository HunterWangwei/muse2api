"""Round 4 (v1.21.3) regression tests: app.py admin validation guards."""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app as app_mod  # noqa: E402


def test_admin_url_and_requests_guards():
    # _s3_validate_fields rejects malformed IPv6 public_url_base with 400
    try:
        app_mod._s3_validate_fields({"public_url_base": "http://[::1/"})
        raise AssertionError("expected 400 for malformed public_url_base")
    except HTTPException as exc:
        assert exc.status_code == 400, (exc.status_code, exc.detail)

    # _validate_node_base_url rejects malformed IPv6 with 400
    try:
        app_mod._validate_node_base_url("http://[::1/")
        raise AssertionError("expected 400 for malformed node base_url")
    except HTTPException as exc:
        assert exc.status_code == 400, (exc.status_code, exc.detail)

    # POST /admin/nodes returns 400 on malformed IPv6 base_url
    with patch.object(app_mod.CFG, "api_key", "r4-key"):
        client = TestClient(app_mod.app)
        r = client.post(
            "/admin/nodes",
            json={"name": "bad", "base_url": "http://[::1/", "api_key": "m2a_node"},
            headers={"Authorization": "Bearer r4-key"},
        )
        assert r.status_code == 400, (r.status_code, r.text)

    # admin_requests handles bool limit safely
    out = app_mod.admin_requests(limit=True, _=True)
    assert "requests" in out
    print("PASS: _s3_validate_fields, _validate_node_base_url, POST /admin/nodes & admin_requests guards")


if __name__ == "__main__":
    test_admin_url_and_requests_guards()
    print("ALL v1.21.3 ROUND 4 TESTS PASSED")
