"""Round 5 (v1.20.0) light-theme tokens, batch filter UI, JS syntax, EN i18n & docs checks."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_theme_tokens_and_admin_bundle():
    base_css = (ROOT / "web" / "styles" / "base.css").read_text(encoding="utf-8")
    comp_css = (ROOT / "web" / "styles" / "components.css").read_text(encoding="utf-8")
    for tok in ("--surface-subtle", "--surface-subtle-strong", "--surface-subtle-border"):
        assert base_css.count(tok) >= 2, f"Token {tok} must be defined in both dark and light themes"
        assert f"var({tok})" in comp_css, f"Token {tok} not used in components.css"
    assert "button.ghost{background:rgba(255,255,255,.02)" not in comp_css

    r = subprocess.run([sys.executable, str(ROOT / "tools" / "build_admin.py"), "--check"],
                       cwd=str(ROOT), capture_output=True, text=True)
    assert r.returncode == 0, f"build_admin --check failed: {r.stderr or r.stdout}"
    raw = (ROOT / "admin.html").read_bytes()
    assert b"\r\n" not in raw, "admin.html must use pure LF"
    html = raw.decode("utf-8")
    for marker in (
        "btnAdvisorAutofix",
        "data-advisor-autofix",
        "data-filter-batch",
        "muse_list_batches",
        "/admin/pool/advisor/auto-fix",
        "/admin/batches",
        "搜索任务 ID、批次 ID、提示词…",
    ):
        assert marker in html, f"Missing v1.20.0 marker in admin.html: {marker}"
    print("PASS: light-theme surface tokens, pure-LF admin.html & v1.20.0 UI/docs markers")


def test_js_syntax_and_v1200_i18n():
    js_files = [
        *[str(p) for p in sorted((ROOT / "web" / "js").glob("*.js"))],
        str(ROOT / "extension" / "popup.js"),
        str(ROOT / "tools" / "muse2api_cookie_importer.user.js"),
    ]
    node_script = r"""
const fs = require('fs');
const path = require('path');
const files = JSON.parse(process.argv[1]);
for (const f of files) {
  new Function(fs.readFileSync(f, 'utf8'));
}
const i18nSrc = fs.readFileSync(path.join(process.cwd(), 'web/js/i18n.js'), 'utf8');
const fakeEl = () => ({ textContent: '', innerHTML: '', value: '', style: {}, classList: { add(){}, remove(){}, toggle(){}, contains(){return false;} }, setAttribute(){}, querySelectorAll(){return [];}, addEventListener(){} });
const fakeDoc = { documentElement: fakeEl(), body: fakeEl(), title: '', getElementById: () => fakeEl(), querySelector: () => fakeEl(), querySelectorAll: () => [], createTreeWalker: () => ({ nextNode: () => false }) };
const fakeWin = { location: { search: '' }, localStorage: { getItem: () => 'en', setItem: () => {} }, alert(){}, confirm(){}, prompt(){} };
class FakeMO { observe(){} }
const ctx = new Function('window', 'document', 'localStorage', 'navigator', 'MutationObserver', 'NodeFilter', i18nSrc + '; return { t };')(fakeWin, fakeDoc, fakeWin.localStorage, { language: 'en-US' }, FakeMO, { SHOW_TEXT: 4 });
const HAN = /[\u4e00-\u9fff]/;
const required = [
  '一键巡检修复',
  '✓ 当前无需自动修复的项目',
  '点击按批次筛选',
  '批次 ID',
  '搜索任务 ID、批次 ID、提示词…',
  '检测到可自动修复项（共 3 个账号）：禁用已过期 2 个，解除熔断 1 个。确定执行？',
  '✓ 已自动修复 3 个账号，当前评分 95/100',
  '自动修复失败：network error',
  'MCP v2.5（13 工具）',
  '智能巡检一键修复',
  '全站批量任务总览',
  '子密钥自助门户 v3',
];
const missing = required.filter(s => HAN.test(ctx.t(s)));
if (missing.length) {
  console.error('MISSING EN TRANSLATIONS:', missing);
  process.exit(1);
}
console.log('JS_OK=' + files.length + ' I18N_V1200_CHECKED=' + required.length);
"""
    r = subprocess.run(["node", "-e", node_script, json.dumps(js_files)],
                       cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, f"node check failed: {r.stderr or r.stdout}"
    print(f"PASS: {r.stdout.strip()}")


if __name__ == "__main__":
    test_theme_tokens_and_admin_bundle()
    test_js_syntax_and_v1200_i18n()
    print("ALL v1.20.0 ROUND 5 TESTS PASSED")
