"""Round 5 (v1.21.1) regression tests: weblogin.js, i18n coverage, admin.html & CLI monotonic timers."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def test_weblogin_js_guards_and_syntax():
    js = (ROOT / "web" / "js" / "weblogin.js").read_text(encoding="utf-8")
    proc = subprocess.run(
        ["node", "-e", "const fs=require('fs'); new Function(fs.readFileSync('web/js/weblogin.js','utf8'));"],
        cwd=str(ROOT), capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "errCount = 0" in js
    assert "HTTP (401|403|404|410)" in js
    assert "nextErr >= 5" in js
    assert "if (btn && btn.disabled) return;" in js
    assert "LANG === 'en' ? '✓ Auto-imported' : '✓ 已自动导入'" in js
    print("PASS: weblogin.js syntax, error cutoff, cancel guard & EN badge")


def test_i18n_no_dups_and_all_toasts_covered():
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
    raw_pats = re.findall(r'\["((?:[^"\\]|\\.)+)",\s*"((?:[^"\\]|\\.)+)"\]', pat_block)
    assert raw_pats[-1][0] == r"([✓✗] )(.*)", f"catch-all must be last, got {raw_pats[-1]}"
    compiled = [re.compile("^" + p + "$", re.S) for p, _ in raw_pats[:-1]]

    uncovered = []
    for p in sorted((ROOT / "web" / "js").glob("*.js")):
        if p.name == "i18n.js":
            continue
        txt = p.read_text(encoding="utf-8")
        for m in re.finditer(r"toast\(\s*(['\"])([^'\"]*[\u4e00-\u9fff][^'\"]*)\1(\s*\+)?", txt):
            s, has_plus = m.group(2), bool(m.group(3))
            sample = (s + "err") if has_plus else s
            if sample not in seen and not any(cp.match(sample) for cp in compiled):
                uncovered.append((p.name, s))
    assert not uncovered, f"uncovered toast Chinese strings: {uncovered}"
    print(f"PASS: i18n zero duplicates & all web/js toast strings covered ({len(seen)} exact, {len(raw_pats)} patterns)")


def test_admin_html_lf_and_cli_monotonic():
    b = (ROOT / "admin.html").read_bytes()
    assert b"\r\n" not in b, "admin.html must use pure LF"
    assert b"HTTP (401|403|404|410)" in b
    gmc = (ROOT / "tools" / "get_muse_cookie.py").read_text(encoding="utf-8")
    assert "deadline = time.monotonic() + timeout" in gmc
    assert "while time.monotonic() < deadline:" in gmc
    assert "deadline = time.monotonic() + args.timeout" in gmc
    mtm = (ROOT / "tools" / "mailtm_otp.py").read_text(encoding="utf-8")
    assert "seen, deadline = set(), time.monotonic() + timeout" in mtm
    assert "while time.monotonic() < deadline:" in mtm
    print("PASS: admin.html pure LF & CLI tools monotonic deadlines")


if __name__ == "__main__":
    test_weblogin_js_guards_and_syntax()
    test_i18n_no_dups_and_all_toasts_covered()
    test_admin_html_lf_and_cli_monotonic()
    print("ALL v1.21.1 ROUND 5 TESTS PASSED")
