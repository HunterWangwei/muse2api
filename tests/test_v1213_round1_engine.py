"""Round 1 (v1.21.3) regression tests: engine.py env & URL parsing safety."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import engine as eng_mod  # noqa: E402


def test_parse_first_nav_wait():
    assert eng_mod._parse_first_nav_wait("") == 12.0
    assert eng_mod._parse_first_nav_wait(None) == 12.0
    assert eng_mod._parse_first_nav_wait("abc") == 12.0
    assert eng_mod._parse_first_nav_wait("nan") == 12.0
    assert eng_mod._parse_first_nav_wait("inf") == 12.0
    assert eng_mod._parse_first_nav_wait("-5") == 12.0
    assert eng_mod._parse_first_nav_wait("3") == 8.0
    assert eng_mod._parse_first_nav_wait("15") == 15.0
    assert eng_mod._parse_first_nav_wait("999") == 60.0
    print("PASS: _parse_first_nav_wait handles blank, invalid, NaN/Inf, negative & clamps [8,60]")


def test_pick_ext_and_malformed_urls():
    assert eng_mod.MuseEngine._pick_ext("", "http://[::1/bad.png", "image") == ".png"
    assert eng_mod.MuseEngine._pick_ext("", "http://[::1/bad.mp4", "video") == ".mp4"
    assert eng_mod.MuseEngine._pick_ext("", "https://cdn.example.com/a.webp?x=1", "image") == ".webp"

    # _normalize_image handles malformed URL cleanly (no unhandled ValueError)
    eng = object.__new__(eng_mod.MuseEngine)
    eng.cfg = SimpleNamespace(ref_image_private_fetch=True, ref_image_local_files=False)
    try:
        eng._normalize_image("http://[::1/a.png")
        raise AssertionError("expected MuseGenerationError")
    except eng_mod.MuseGenerationError:
        pass
    print("PASS: _pick_ext & _normalize_image handle malformed IPv6 URLs cleanly")


if __name__ == "__main__":
    test_parse_first_nav_wait()
    test_pick_ext_and_malformed_urls()
    print("ALL v1.21.3 ROUND 1 TESTS PASSED")
