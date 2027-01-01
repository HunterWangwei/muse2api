"""Round 1 (v1.21.2) regression tests: engine.py SSRF, cookie fallback & download_fallback."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import engine as eng_mod  # noqa: E402


def test_open_public_ref_image_url_guards():
    bad_urls = [
        "https://user:pass@example.com/img.png",
        "https://example.com/a\nb.png",
        "https://example.com/a b.png",
        "http://[::1/",
        "https://example.com:99999/img.png",
        "https://example.com:0/img.png",
    ]
    for u in bad_urls:
        try:
            eng_mod._open_public_ref_image(u)
            raise AssertionError(f"expected RefImageSafetyError for {u!r}")
        except eng_mod.RefImageSafetyError:
            pass
    print("PASS: _open_public_ref_image rejects userinfo, ctrl/ws, malformed IPv6 & invalid ports")


def test_harvest_response_cookies_fallback_jar():
    import time as _t
    now = int(_t.time())
    jar = [
        SimpleNamespace(name="hatch_sess", value="new_ok", expires=now + 3600),
        SimpleNamespace(name="expired_tok", value="old", expires=now - 60),
        SimpleNamespace(name="empty_tok", value="", expires=now + 3600),
        SimpleNamespace(name="nan_exp", value="keep_nan", expires=float("nan")),
        SimpleNamespace(name="inf_exp", value="keep_inf", expires=float("inf")),
        SimpleNamespace(name="bool_exp", value="keep_bool", expires=True),
        SimpleNamespace(name="", value="ignored", expires=now + 3600),
    ]
    resp = SimpleNamespace(raw=SimpleNamespace(headers=None), cookies=jar)
    cookies = {"expired_tok": "stale", "empty_tok": "gone"}
    exps = {"expired_tok": now - 10, "empty_tok": now + 100}
    deleted: set[str] = set()
    rotated = eng_mod.MuseEngine._harvest_response_cookies(resp, cookies, exps, deleted_keys=deleted)
    assert rotated is True
    assert cookies["hatch_sess"] == "new_ok" and exps["hatch_sess"] >= now + 3500
    assert "expired_tok" not in cookies and "expired_tok" in deleted
    assert "empty_tok" not in cookies and "empty_tok" in deleted
    assert cookies["nan_exp"] == "keep_nan" and "nan_exp" not in exps
    assert cookies["inf_exp"] == "keep_inf" and "inf_exp" not in exps
    assert cookies["bool_exp"] == "keep_bool" and "bool_exp" not in exps
    assert "" not in cookies
    print("PASS: _harvest_response_cookies fallback jar handles empty, expired, NaN/Inf & bool expires")


def test_download_fallback_skips_dirs():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        eng = object.__new__(eng_mod.MuseEngine)
        eng.page = SimpleNamespace(js=lambda _expr: "ok")
        sub = Path(tmp) / "subdir"

        def _fake_sleep(_s):
            sub.mkdir(exist_ok=True)
            (Path(tmp) / "real.png").write_bytes(b"pngdata")

        with patch.object(eng_mod.MuseEngine, "download_dir", property(lambda _self: tmp)), \
             patch.object(eng_mod.time, "sleep", _fake_sleep):
            out = eng._download_fallback("https://muse.ai/x.png", timeout=5)
        assert out is not None and os.path.basename(out) == "real.png", out
    print("PASS: _download_fallback ignores directories and returns real file")


if __name__ == "__main__":
    test_open_public_ref_image_url_guards()
    test_harvest_response_cookies_fallback_jar()
    test_download_fallback_skips_dirs()
    print("ALL v1.21.2 ROUND 1 TESTS PASSED")
