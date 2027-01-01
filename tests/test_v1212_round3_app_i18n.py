"""Round 3 (v1.21.2) regression tests: app.py URL/bool guards & dialog EN i18n coverage."""
from __future__ import annotations

import re
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app as app_mod  # noqa: E402
from store import Store  # noqa: E402


def _make_store(tmp: str) -> Store:
    data = Path(tmp) / "data"
    (data / "media").mkdir(parents=True, exist_ok=True)
    (data / "downloads").mkdir(parents=True, exist_ok=True)
    cfg = SimpleNamespace(
        base_dir=tmp,
        data_dir=str(data),
        media_dir=str(data / "media"),
        download_dir=str(data / "downloads"),
        accounts_file=str(data / "accounts.json"),
        tasks_file=str(data / "tasks.json"),
        max_tasks=500,
    )
    return Store(cfg)


def test_app_url_and_bool_guards():
    # _safe_canvas_url rejects ctrl/whitespace/userinfo/malformed/invalid port
    for bad in (
        "https://user:pass@canvas.example.com",
        "https://canvas.example.com/a\nb",
        "http://[::1/",
        "https://canvas.example.com:99999",
        "javascript:alert(1)",
    ):
        assert app_mod._safe_canvas_url(bad) == "", f"expected reject for {bad!r}"
    assert app_mod._safe_canvas_url("https://canvas.example.com:8443/app") == "https://canvas.example.com:8443/app"

    # _s3_validate_endpoint & _validate_webhook_url return 400 (not 500 ValueError) on malformed IPv6 URL
    for fn in (app_mod._s3_validate_endpoint, app_mod._validate_webhook_url):
        try:
            fn("http://[::1/")
            raise AssertionError(f"expected HTTPException 400 from {fn.__name__}")
        except HTTPException as exc:
            assert exc.status_code == 400, (fn.__name__, exc.status_code, exc.detail)

    # _disable_expired_accounts_sync skips bool / invalid expires_at
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        a_bool = st.add_account({"hatch_sess": "s1"}, label="bool-exp")
        a_bad = st.add_account({"hatch_sess": "s2"}, label="bad-exp")
        a_ok = st.add_account({"hatch_sess": "s3"}, label="real-exp")
        for a in st.accounts:
            if a["id"] == a_bool["id"]:
                a["expires_at"] = True
            elif a["id"] == a_bad["id"]:
                a["expires_at"] = "not-a-timestamp"
            elif a["id"] == a_ok["id"]:
                a["expires_at"] = 1_000_000_000
        with patch.object(app_mod, "store", st):
            res = app_mod._disable_expired_accounts_sync()
        assert res["disabled"] == 1 and res["ids"] == [a_ok["id"]], res

    # admin_logs handles bool limit safely
    out = app_mod.admin_logs(limit=True, _=True)
    assert "logs" in out and "total" in out
    print("PASS: _safe_canvas_url, malformed IPv6 400, _disable_expired_accounts_sync & admin_logs guards")


def test_dialog_i18n_coverage_and_no_dups():
    src = (ROOT / "web" / "js" / "i18n.js").read_text(encoding="utf-8")
    en_block = src.split("const I18N_EN = {", 1)[1].split("const I18N_EN_HTML = {", 1)[0]
    seen: dict[str, int] = {}
    dups: list[str] = []
    for idx, ln in enumerate(en_block.splitlines(), 1):
        m = re.match(r'^\s*"((?:[^"\\]|\\.)+)"\s*:', ln)
        if m:
            k = m.group(1)
            if k in seen:
                dups.append(f"{k} ({seen[k]}, {idx})")
            seen[k] = idx
    assert not dups, f"duplicate I18N_EN keys: {dups}"
    pat_block = src.split("const I18N_EN_PATTERNS = ([", 1)[1].split("]).map(", 1)[0]
    pats = re.findall(r'\["((?:[^"\\]|\\.)+)",\s*"((?:[^"\\]|\\.)+)"\]', pat_block)
    assert pats[-1][0] == r"([✓✗] )(.*)", f"catch-all must be last: {pats[-1]}"
    compiled = [re.compile("^" + p + "$", re.S) for p, _ in pats[:-1]]

    uncovered = []
    for p in sorted((ROOT / "web" / "js").glob("*.js")):
        if p.name == "i18n.js":
            continue
        txt = p.read_text(encoding="utf-8")
        for m in re.finditer(r"\b(confirm|alert|prompt)\(\s*(['\"`])([^'\"`]*[\u4e00-\u9fff][^'\"`]*)\2", txt):
            s = m.group(3)
            if "${" in s:
                continue
            if s not in seen and not any(cp.match(s) for cp in compiled):
                uncovered.append((p.name, s))
    assert not uncovered, f"uncovered confirm/alert/prompt Chinese strings: {uncovered}"
    print(f"PASS: all confirm/alert/prompt dialogs covered in EN ({len(seen)} exact, {len(pats)} patterns)")


if __name__ == "__main__":
    test_app_url_and_bool_guards()
    test_dialog_i18n_coverage_and_no_dups()
    print("ALL v1.21.2 ROUND 3 TESTS PASSED")
