"""Round 5 (v1.19.0) frontend bundle, JS syntax, XSS & EN i18n checks."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_admin_bundle_lf_and_markers():
    r = subprocess.run(
        ["python" if Path("python").exists() else __import__("sys").executable, str(ROOT / "tools" / "build_admin.py"), "--check"],
        cwd=str(ROOT), capture_output=True, text=True,
    )
    assert r.returncode == 0, f"build_admin --check failed: {r.stderr or r.stdout}"
    raw = (ROOT / "admin.html").read_bytes()
    assert b"\r\n" not in raw, "admin.html must use pure LF line endings"
    html = raw.decode("utf-8")
    for marker in ("poolAdvisorCard", "poolAdvisorScore", "data-advisor-refresh", "data-wh-replay", "data-tpl-export", "data-tpl-import", "tplImportFile", "data-copy-target"):
        assert marker in html, f"Missing Round 4/5 UI marker in admin.html: {marker}"
    assert "onclick=\"copyText($( '" not in html, "Found legacy dynamic inline copyText onclick in tasks.js"
    for doc_marker in ("Idempotency-Key", "/v1/batch/tasks", "/v1/usage/history", "muse_batch_status", "/admin/pool/advisor", "/admin/templates/export"):
        assert doc_marker in html, f"Missing v1.19.0 doc marker: {doc_marker}"
    print("PASS: admin.html LF, Round 4/5 UI markers, no legacy inline copyText, docs synced")


def test_js_syntax_and_en_i18n():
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
  '智能巡检建议', '刷新巡检', '正在分析账号池健康状态…', '✓ 账号池状态健康，暂无需要处理的告警或优化项。',
  '严重', '警告', '建议', '重放', '导出模板包', '导入模板包', '模板包文件格式无效或为空',
  '点击「确定」合并导入（同名更新），点击「取消」取消操作？',
  '没有已启用的账号', '当前无可用账号，所有生成请求都会失败。',
  '代理出口较为集中', '可用视频账号额度已全部进入冷却',
  '巡检加载失败：test', '✓ 重放成功 (HTTP 200)', '重放失败：err',
  '✓ 已导出 3 条自定义模板', '导出模板包失败：err',
  '✓ 导入完成：新增 1，更新 2，跳过 0', '导入模板包失败：err',
  '2 个启用账号已过期', '1 个账号将于 24 小时内过期', '1 个账号处于熔断保护中',
  '1 个启用账号状态异常', '1 个子密钥额度接近上限', '本地媒体占用 2.50 GiB',
  '子密钥自助查询门户', '打开内置无限画布', '主密钥', '全部模型', '全部账号',
];
const missing = required.filter(s => HAN.test(ctx.t(s)));
if (missing.length) {
  console.error('MISSING EN TRANSLATIONS:', missing);
  process.exit(1);
}
console.log('JS_OK=' + files.length + ' I18N_CHECKED=' + required.length);
"""
    r = subprocess.run(["node", "-e", node_script, json.dumps(js_files)], cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, f"node check failed: {r.stderr or r.stdout}"
    print(f"PASS: {r.stdout.strip()}")


if __name__ == "__main__":
    test_admin_bundle_lf_and_markers()
    test_js_syntax_and_en_i18n()
    print("ALL ROUND 5 FRONTEND & I18N TESTS PASSED")
