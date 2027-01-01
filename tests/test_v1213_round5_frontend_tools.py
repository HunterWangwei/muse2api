"""Round 5 (v1.21.3) regression tests: HTML attrs EN i18n, build_admin symlink guard & GHCR pruner."""
from __future__ import annotations

import html
import importlib.util
import os
import re
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _load_tool(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_i18n_html_attrs_and_no_dups():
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

    han_re = re.compile(r"[\u3400-\u9fff]")
    uncovered = []
    for p in sorted((ROOT / "web" / "partials").glob("*.html")):
        txt = p.read_text(encoding="utf-8")
        for m in re.finditer(r'\b(placeholder|title|aria-label)="([^"]*[\u4e00-\u9fff][^"]*)"', txt):
            val = html.unescape(m.group(2)).strip()
            if val in seen or any(cp.match(val) for cp in compiled):
                continue
            # Multi-line values are translated line-by-line by t()
            if "\n" in val:
                lines = [ln.strip() for ln in val.splitlines() if ln.strip() and han_re.search(ln)]
                if all(ln in seen or any(cp.match(ln) for cp in compiled) for ln in lines):
                    continue
                uncovered.append((p.name, [ln for ln in lines if ln not in seen and not any(cp.match(ln) for cp in compiled)]))
            else:
                uncovered.append((p.name, val))
    assert not uncovered, f"uncovered HTML attrs: {uncovered}"

    admin_b = (ROOT / "admin.html").read_bytes()
    assert b"\r\n" not in admin_b, "admin.html must use pure LF"
    print(f"PASS: HTML attrs EN coverage & zero duplicates ({len(seen)} exact, {len(pats)} patterns)")


def test_build_admin_symlink_guard_and_ghcr_pruner():
    ba = _load_tool("build_admin")
    with patch.object(Path, "is_symlink", lambda self: str(self).endswith("evil.html")):
        try:
            ba._read_part("partials/evil.html")
            raise AssertionError("expected ValueError for symlink part")
        except ValueError as exc:
            assert "Symlink" in str(exc)

    pr = _load_tool("prune_ghcr_versions")
    assert pr.parse_time("not-a-timestamp") == 0.0
    assert pr.parse_time("") == 0.0
    versions = [
        {"name": "sha256:9", "created_at": "2027-01-01T00:00:00Z", "metadata": {"container": {"tags": ["1.9.0"]}}},
        {"name": "sha256:10", "created_at": "2027-01-01T01:00:00Z", "metadata": {"container": {"tags": ["1.10.0"]}}},
        {"name": "sha256:11", "created_at": "2027-01-01T02:00:00Z", "metadata": {"container": {"tags": ["1.11.0"]}}},
    ]
    roots, labels = pr.choose_protected_roots(versions, keep_releases=2)
    assert roots == {"sha256:11", "sha256:10"}, roots
    assert labels == ["1.10.0", "1.11.0"], labels
    print("PASS: build_admin symlink guard & prune_ghcr_versions parse_time/SemVer label ordering")


if __name__ == "__main__":
    test_i18n_html_attrs_and_no_dups()
    test_build_admin_symlink_guard_and_ghcr_pruner()
    print("ALL v1.21.3 ROUND 5 TESTS PASSED")
