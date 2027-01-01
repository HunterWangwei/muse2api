"""Regression tests for v1.21.4 Round 5: static HTML chrome EN i18n coverage and admin.html rebuild."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_i18n_data():
    src = (ROOT / "web" / "js" / "i18n.js").read_text(encoding="utf-8")

    # Duplicate key checks in raw source
    en_block = src.split("const I18N_EN = {", 1)[1].split("const I18N_EN_HTML = {", 1)[0]
    seen_en: dict[str, int] = {}
    dups_en: list[str] = []
    for idx, ln in enumerate(en_block.splitlines(), 1):
        m = re.match(r'^\s*"((?:[^"\\]|\\.)+)"\s*:', ln)
        if m:
            k = m.group(1)
            if k in seen_en:
                dups_en.append(f"{k} ({seen_en[k]}, {idx})")
            seen_en[k] = idx
    assert not dups_en, f"duplicate I18N_EN keys: {dups_en}"

    html_block = src.split("const I18N_EN_HTML = {", 1)[1].split("const I18N_EN_PATTERNS = ([", 1)[0]
    seen_html: dict[str, int] = {}
    dups_html: list[str] = []
    for idx, ln in enumerate(html_block.splitlines(), 1):
        m = re.match(r'^\s*"((?:[^"\\]|\\.)+)"\s*:', ln)
        if m:
            k = m.group(1)
            if k in seen_html:
                dups_html.append(f"{k} ({seen_html[k]}, {idx})")
            seen_html[k] = idx
    assert not dups_html, f"duplicate I18N_EN_HTML keys: {dups_html}"

    pat_block = src.split("const I18N_EN_PATTERNS = ([", 1)[1].split("]).map(", 1)[0]
    pats = re.findall(r'\["((?:[^"\\]|\\.)+)",\s*"((?:[^"\\]|\\.)+)"\]', pat_block)
    assert pats and pats[-1][0] == r"([✓✗] )(.*)", f"catch-all must be last: {pats[-1] if pats else None}"

    js = """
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
vm.runInContext(src + '\\nthis.__OUT__ = { en: Object.keys(I18N_EN), html: I18N_EN_HTML, patterns: I18N_EN_PATTERNS.map(p => [p[0].toString(), p[1]]) };', ctx);
console.log(JSON.stringify(ctx.__OUT__));
"""
    out = subprocess.check_output(["node", "-e", js, str(ROOT / "web" / "js" / "i18n.js")], text=True, encoding="utf-8")
    return json.loads(out)


class _TextScanner(HTMLParser):
    def __init__(self, en_keys: set[str], html_keys: set[str], patterns: list[tuple[re.Pattern, str]]):
        super().__init__()
        self.en_keys = en_keys
        self.html_keys = html_keys
        self.patterns = patterns
        self.stack: list[tuple[str, bool]] = []
        self.skip_i18n = 0
        self.skip_tag = 0
        self.uncovered: list[tuple[str, str]] = []

    def _covered(self, txt: str) -> bool:
        t = txt.strip()
        if not t or not re.search(r"[\u4e00-\u9fff]", t):
            return True
        if t in self.en_keys:
            return True
        for rx, _ in self.patterns:
            if rx.pattern == r"([✓✗] )(.*)":
                continue
            if rx.fullmatch(t):
                return True
        return False

    def handle_starttag(self, tag, attrs):
        ad = dict(attrs)
        i18n_id = ad.get("data-i18n")
        if tag in ("script", "style", "code"):
            self.skip_tag += 1
        if i18n_id:
            self.skip_i18n += 1
            if i18n_id not in self.html_keys:
                self.uncovered.append((f"MISSING data-i18n={i18n_id}", tag))
        self.stack.append((tag, bool(i18n_id)))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            t, has_i = self.stack[i]
            if t == tag:
                self.stack.pop(i)
                if t in ("script", "style", "code"):
                    self.skip_tag = max(0, self.skip_tag - 1)
                if has_i:
                    self.skip_i18n = max(0, self.skip_i18n - 1)
                break

    def handle_data(self, data):
        if self.skip_tag or self.skip_i18n:
            return
        t = data.strip()
        if t and not self._covered(t):
            self.uncovered.append((self.stack[-1][0] if self.stack else "root", t))


def test_canvas_and_partials_i18n():
    data = _load_i18n_data()
    en_keys = set(data["en"])
    html_map = data["html"]
    html_keys = set(html_map.keys())
    patterns = []
    for p_src, repl in data["patterns"]:
        m = re.match(r"^/(.*)/([a-z]*)$", p_src)
        if m:
            flags = re.I if "i" in m.group(2) else 0
            patterns.append((re.compile(m.group(1), flags), repl))

    # Required canvas data-i18n entries
    canvas_html = (ROOT / "web" / "partials" / "tab-canvas.html").read_text(encoding="utf-8")
    for key in ("canvas-external-hint", "canvas-unavailable-hint"):
        assert f'data-i18n="{key}"' in canvas_html, f"missing data-i18n={key} in tab-canvas.html"
        assert key in html_map and html_map[key].strip(), f"missing {key} in I18N_EN_HTML"

    # Zero uncovered static Chinese text nodes across all 6 audited partials
    for name in ("tab-canvas.html", "tab-media.html", "tab-tasks.html", "tab-play.html", "tab-pool.html", "tab-settings.html"):
        sc = _TextScanner(en_keys, html_keys, patterns)
        sc.feed((ROOT / "web" / "partials" / name).read_text(encoding="utf-8"))
        assert not sc.uncovered, f"uncovered static Chinese text in {name}: {sc.uncovered}"

    # Verify admin.html is up-to-date and pure LF
    res = subprocess.run([sys.executable, str(ROOT / "tools" / "build_admin.py"), "--check"], capture_output=True, text=True)
    assert res.returncode == 0, f"build_admin --check failed: {res.stdout}\n{res.stderr}"
    admin_b = (ROOT / "admin.html").read_bytes()
    assert b"\r\n" not in admin_b, "admin.html must use pure LF"
    assert b'data-i18n="canvas-external-hint"' in admin_b
    assert b'data-i18n="canvas-unavailable-hint"' in admin_b
    print(f"PASS: v1.21.4 Round 5 static HTML i18n coverage ({len(en_keys)} exact, {len(html_keys)} HTML, {len(patterns)} patterns)")


if __name__ == "__main__":
    test_canvas_and_partials_i18n()
    print("ALL v1.21.4 ROUND 5 TESTS PASSED")
