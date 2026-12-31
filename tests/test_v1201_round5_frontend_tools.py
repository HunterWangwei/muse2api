"""Round 5 (v1.20.1) frontend, /portal, i18n, theme, extension, tools, deploy & CI tests."""
from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import socket
import sys
import time
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("MUSE2API_KEY", "r5-test-key")

import app as app_mod  # noqa: E402


def _load_tool(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_portal_and_admin_html_markers():
    portal = app_mod._portal_html()
    assert "onclick=" not in portal.lower()
    assert "_qSeq=0" in portal
    assert "document.title=tr('title');" in portal
    assert "tx.onabort=function(){db.close();go();};" in portal
    assert "if(e.key==='Enter'&&!$('qBtn').disabled)q();" in portal
    for btn_id in ("estBtn", "batchCheckBtn", "batchCancelBtn"):
        assert f"$('{btn_id}')" in portal

    admin_bytes = (ROOT / "admin.html").read_bytes()
    assert b"\r\n" not in admin_bytes, "admin.html must use pure LF"
    admin = admin_bytes.decode("utf-8")
    assert "let KEY = _urlKey || _lsGet(KEY_STORE) || '';" in admin
    assert "_poolRenderDeferred = false;" in admin
    assert "$('poolAdvisorBody')" in admin
    assert "buf.split(/\\r?\\n\\r?\\n/)" in admin
    assert "res.body?.cancel?.().catch(() => {})" in admin
    assert 'repeat(auto-fit,minmax(120px,1fr))' in admin
    for token in ("--link-hover", "--cyan", "--placeholder-fg", "--switch-bg",
                  "--switch-knob", "--check-tag-bg", "--thumb-badge-vid-bg",
                  "--thumb-badge-img-bg", "--scrollbar-thumb-hover", "--nav-group-fg"):
        assert token in admin, f"missing theme token {token}"
    print("PASS: /portal race/abort guards & admin.html LF/session/SSE/theme markers")


def test_i18n_dedup_and_pattern_ordering():
    src = (ROOT / "web" / "js" / "i18n.js").read_text(encoding="utf-8")
    en_block = src.split("const I18N_EN = {", 1)[1].split("const I18N_EN_HTML = {", 1)[0]
    seen: dict[str, int] = {}
    dups: list[str] = []
    for idx, ln in enumerate(en_block.splitlines(), 1):
        m = re.match(r'^\s*"((?:[^"\\]|\\.)+)"\s*:', ln)
        if m:
            k = m.group(1)
            if k in seen:
                dups.append(f"{k} (lines {seen[k]}, {idx})")
            seen[k] = idx
    assert not dups, f"duplicate I18N_EN keys: {dups}"
    pat_block = src.split("const I18N_EN_PATTERNS = ([", 1)[1].split("]).map(", 1)[0]
    pats = re.findall(r'\["((?:[^"\\]|\\.)+)",\s*"((?:[^"\\]|\\.)+)"\]', pat_block)
    assert pats[-1][0] == r"([✓✗] )(.*)", f"catch-all must be last, got {pats[-1]}"
    for dead in ("✓ 会话有效，可正常生成；额度已刷新：", "✓ 会话有效，可正常生成；额度读取失败：", "✓ 已成功更新至最新版本"):
        assert not any(p[0].startswith(dead) for p in pats), f"dead shadowed pattern still present: {dead}"
    print("PASS: i18n deduplicated, dead patterns removed & catch-all last")


def test_extension_and_userscript():
    popup = (ROOT / "extension" / "popup.js").read_text(encoding="utf-8")
    assert "s = s.split(/[?#]/)[0];" in popup
    assert "typeof AbortController === 'function' && typeof setTimeout === 'function'" in popup
    manifest = json.loads((ROOT / "extension" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["version"] == "1.0.4"

    us = (ROOT / "tools" / "muse2api_cookie_importer.user.js").read_text(encoding="utf-8")
    assert "@version      1.1.3" in us
    assert "s = s.split(/[?#]/)[0];" in us
    assert r"100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\." in us
    assert "white-space:pre-line;" in us
    print("PASS: extension & userscript normBase/CGNAT/pre-line/AbortController guards")


def test_cli_tools():
    gmc = _load_tool("get_muse_cookie")
    now = time.time()
    fake_ws = SimpleNamespace(call=lambda method, params, timeout=20: {
        "cookies": [
            {"name": "hatch_sess", "value": "sub-bad", "domain": ".docs.muse.ai", "path": "/", "expires": now + 3600},
            {"name": "hatch_sess", "value": "wrong-path", "domain": ".muse.ai", "path": "/other", "expires": now + 3600},
            {"name": "hatch_sess", "value": "expired", "domain": ".muse.ai", "path": "/", "expires": now - 60},
            {"name": "hatch_sess", "value": "root-ok", "domain": ".muse.ai", "path": "/", "expires": now + 3600},
            {"name": "hatch_sess", "value": "api-specific", "domain": "muse.ai", "path": "/api", "expires": now + 3600},
        ]
    })
    got = gmc.read_cookies(fake_ws)
    assert got["hatch_sess"]["value"] == "api-specific"
    assert gmc._normalize_base("https://host.example/v1/?foo=bar#baz") == "https://host.example"

    # WS.__init__ rejects >64 KiB header buffer and closes socket
    closed = {"n": 0}
    class _FakeSock:
        def settimeout(self, _t): pass
        def sendall(self, _d): pass
        def recv(self, _n): return b"X-Big: " + b"A" * 4096
        def close(self): closed["n"] += 1
    with patch.object(socket, "create_connection", return_value=_FakeSock()):
        try:
            gmc.WS("ws://127.0.0.1:9999/devtools/browser/x")
            raise AssertionError("expected ConnectionError")
        except ConnectionError:
            pass
    assert closed["n"] == 1

    # mailtm_otp HTML fallback & immediate abort on AuthError (401)
    otp = _load_tool("mailtm_otp")
    def fake_req_auth(path, method="GET", token=None, body=None):
        raise otp.AuthError("HTTP 401")
    with patch.object(otp, "req", side_effect=fake_req_auth), patch.object(otp.time, "sleep") as mock_sleep:
        assert otp.poll("tok", 30) is None
        mock_sleep.assert_not_called()

    msgs_seq = [
        [{"id": "m1"}],
        {"from": {"address": "noreply@muse.ai"}, "subject": "Login", "text": "", "intro": "", "html": ["<p>Your code is <b>482913</b></p>"]},
    ]
    with patch.object(otp, "req", side_effect=msgs_seq):
        assert otp.poll("tok", 30) == "482913"

    # prune_ghcr_versions transient retry & HTTPError close
    pruner_src = (ROOT / "tools" / "prune_ghcr_versions.py").read_text(encoding="utf-8")
    assert "except (urllib.error.URLError, TimeoutError, OSError)" in pruner_src
    assert "exc.close()" in pruner_src

    # verify_engine_selectors truthy -1 guard & optional chaining
    ves_src = (ROOT / "tools" / "verify_engine_selectors.py").read_text(encoding="utf-8")
    assert "isinstance(img, int) and img > 0" in ves_src
    assert "ov?.closest('form')" in ves_src
    print("PASS: CLI tools read_cookies, WS 64KiB cap, mailtm_otp, pruner retry & selector check")


def test_deploy_and_ci():
    nginx = (ROOT / "deploy" / "nginx.example.conf").read_text(encoding="utf-8")
    assert "map $http_upgrade $connection_upgrade" in nginx
    assert "proxy_set_header Connection $connection_upgrade;" in nginx
    assert 'proxy_set_header Connection "upgrade";' not in nginx

    ps1 = (ROOT / "deploy" / "windows" / "muse2api.ps1").read_text(encoding="utf-8")
    assert "$ConnectHost" in ps1
    assert "function Get-DisplayPanelUrl" in ps1
    for ln in ps1.splitlines():
        if "Write-Host" in ln:
            assert "Get-PanelUrl" not in ln, f"Write-Host must not print secret URL: {ln}"

    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "ProxyHandler({})" in compose

    ghcr = (ROOT / ".github" / "workflows" / "docker-ghcr.yml").read_text(encoding="utf-8")
    assert "with urllib.request.urlopen(req, timeout=30) as r:" in ghcr
    print("PASS: nginx map, muse2api.ps1 ConnectHost/redaction, compose ProxyHandler & GHCR timeout")


if __name__ == "__main__":
    test_portal_and_admin_html_markers()
    test_i18n_dedup_and_pattern_ordering()
    test_extension_and_userscript()
    test_cli_tools()
    test_deploy_and_ci()
    print("ALL v1.20.1 ROUND 5 FRONTEND & TOOLS TESTS PASSED")
