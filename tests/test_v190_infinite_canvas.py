"""Offline regression tests for v1.9.0 (built-in infinite-canvas host, auto-bridge & multimodal fixes)."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_tmp = tempfile.mkdtemp(prefix="muse2api-v190-")
_canvas_tmp = Path(_tmp) / "canvas_dist"
os.environ["MUSE2API_HOME"] = _tmp
os.environ["MUSE2API_PROFILE_ROOT"] = _tmp
os.environ["MUSE2API_KEY"] = "master-secret-v190"
os.environ["MUSE2API_VIEWER_KEY"] = "viewer-secret-v190"
os.environ["MUSE2API_CANVAS_DIR"] = str(_canvas_tmp)

import app  # noqa: E402
import config  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from starlette.datastructures import FormData, Headers, UploadFile  # noqa: E402
from io import BytesIO  # noqa: E402


def _setup_canvas_fixture():
    if _canvas_tmp.exists():
        shutil.rmtree(_canvas_tmp)
    (_canvas_tmp / "assets").mkdir(parents=True)
    (_canvas_tmp / "icons").mkdir(parents=True)
    (_canvas_tmp / "agents").mkdir(parents=True)
    (_canvas_tmp / "index.html").write_text("<!doctype html><title>canvas</title><script src='/config.js'></script>", encoding="utf-8")
    (_canvas_tmp / "logo.svg").write_text("<svg></svg>", encoding="utf-8")
    (_canvas_tmp / "plugin-files-sw.js").write_text("// sw", encoding="utf-8")
    (_canvas_tmp / "assets" / "app.js").write_text("console.log('ok');", encoding="utf-8")
    (_canvas_tmp / "icons" / "openai.svg").write_text("<svg></svg>", encoding="utf-8")
    (_canvas_tmp / "agents" / "guide.txt").write_text("agent", encoding="utf-8")


def test_canvas_discovery_and_fallback():
    shutil.rmtree(_canvas_tmp, ignore_errors=True)
    app.CFG.canvas_dir = str(_canvas_tmp)
    app.CFG.canvas_url = ""
    info = app.admin_canvas_info(_="viewer")
    assert info["available"] is False and info["mode"] == "unavailable"
    r503 = app._canvas_index_response()
    assert r503.status_code == 503

    app.CFG.canvas_url = "https://canvas.example.com"
    info_ext = app.admin_canvas_info(_="admin")
    assert info_ext["available"] is True and info_ext["mode"] == "external"
    r302 = app._canvas_index_response()
    assert r302.status_code == 302 and r302.headers["location"] == "https://canvas.example.com"

    # Helper fallback discovery when MUSE2API_CANVAS_DIR is empty
    fake_base = Path(_tmp) / "fake_root"
    (fake_base / "canvas").mkdir(parents=True)
    (fake_base / "canvas" / "index.html").write_text("ok", encoding="utf-8")
    old_env = os.environ.pop("MUSE2API_CANVAS_DIR", None)
    try:
        assert config._detect_canvas_dir(str(fake_base)) == str(fake_base / "canvas")
    finally:
        if old_env is not None:
            os.environ["MUSE2API_CANVAS_DIR"] = old_env
    app.CFG.canvas_url = ""
    print("PASS: canvas discovery, unavailable 503, and external redirect 302")


def test_safe_canvas_file_security():
    _setup_canvas_fixture()
    assert app._safe_canvas_file("index.html") is not None
    assert app._safe_canvas_file("assets/app.js") is not None
    for bad in ("../secret", "assets/../../app.py", r"assets\app.js", "/etc/passwd", "C:/Windows/win.ini", "a\x00b"):
        assert app._safe_canvas_file(bad) is None, f"Should block: {bad!r}"

    # Missing asset -> 404
    try:
        app.canvas_assets("does-not-exist.js")
        raise AssertionError("Missing asset must return 404")
    except HTTPException as exc:
        assert exc.status_code == 404
    print("PASS: _safe_canvas_file traversal guards & missing asset 404")


def test_canvas_routes_and_config_js():
    _setup_canvas_fixture()
    for p in ("", "proj-1"):
        resp = app.canvas_spa_page(subpath=p)
        assert resp.path.endswith("index.html")
        assert "no-store" in resp.headers.get("cache-control", "")

    assert app.canvas_logo().path.endswith("logo.svg")
    assert app.canvas_plugin_sw().path.endswith("plugin-files-sw.js")
    assert app.canvas_assets("app.js").path.endswith("app.js")
    assert app.canvas_icons("openai.svg").path.endswith("openai.svg")
    assert app.canvas_agents("guide.txt").path.endswith("guide.txt")

    js_resp = app.canvas_runtime_config()
    js = js_resp.body.decode("utf-8")
    assert "MUSE2API_INTEGRATED: true" in js
    assert "infinite-canvas-v1" in js
    assert "openai-multimodal-video" in js
    assert "muse2api_canvas_bridge" in js
    assert "master-secret-v190" not in js, "Server secret must NEVER leak into /config.js"
    assert "viewer-secret-v190" not in js, "Viewer secret must NEVER leak into /config.js"

    info = app.admin_canvas_info(_="viewer")
    assert info["available"] is True and info["mode"] == "embedded"
    assert info["canvas_url"] == "/canvas"
    assert len(info["models"]) == 5 and all("credit_cost" in m for m in info["models"])
    print("PASS: canvas SPA/static routes, secret-free /config.js, and /admin/canvas/info")


def test_multimodal_video_request_dedup():
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"0" * 32
    mp4_bytes = b"\x00\x00\x00\x18ftypmp42" + b"0" * 32
    mp3_bytes = b"ID3" + b"0" * 32

    def _uf(name, content, ct):
        return UploadFile(filename=name, file=BytesIO(content), headers=Headers({"content-type": ct}))

    class FakeRequest:
        headers = {"content-type": "multipart/form-data; boundary=xyz"}

        async def form(self, **_kw):
            return FormData([
                ("prompt", "animate both frames"),
                ("model", "muse-video-2.0"),
                ("mode", "frames"),
                ("first_frame", _uf("f1.png", png_bytes, "image/png")),
                ("last_frame", _uf("f2.png", png_bytes, "image/png")),
                # Duplicate copies sent by infinite-canvas openai-multimodal-video
                ("images", _uf("f1.png", png_bytes, "image/png")),
                ("images", _uf("f2.png", png_bytes, "image/png")),
                ("video[]", _uf("v.mp4", mp4_bytes, "video/mp4")),
                ("audio[]", _uf("a.mp3", mp3_bytes, "audio/mpeg")),
            ])

    vreq = asyncio.run(app._parse_video_request(FakeRequest()))
    assert len(vreq.images) == 2, f"Expected deduplicated 2 images, got {len(vreq.images)}"
    assert len(vreq.videos) == 1
    assert len(vreq.audios) == 1
    assert vreq.video_mode is None  # mode="frames" must not force edit/extend

    class EditRequest:
        headers = {"content-type": "multipart/form-data; boundary=xyz"}

        async def form(self, **_kw):
            return FormData([
                ("prompt", "change sky"),
                ("mode", "edit"),
                ("images", _uf("fallback.png", png_bytes, "image/png")),
            ])

    ereq = asyncio.run(app._parse_video_request(EditRequest()))
    assert ereq.video_mode == "edit"
    assert len(ereq.images) == 1
    print("PASS: _parse_video_request openai-multimodal-video dedup & mode mapping")


def test_build_image_prompt_arbitrary_wxh():
    for sz, expected in (
        ("1536x1024", "3:2"),
        ("1024x1536", "2:3"),
        ("1280x960", "4:3"),
        ("960x1280", "3:4"),
        ("2048x2048", "1:1"),
        ("2560x1440", "16:9"),
    ):
        txt = app.build_image_prompt(app.ImageRequest(prompt="mountain", size=sz))
        assert expected in txt, f"Expected {expected} for size {sz}, got: {txt}"
    print("PASS: build_image_prompt arbitrary WxH aspect ratio mapping")


def test_admin_ui_and_deploy_markers():
    html = (ROOT / "admin.html").read_text(encoding="utf-8")
    for marker in (
        "topCanvasBtn",
        "tab-canvas",
        "canvasApiKey",
        "canvasFrame",
        "canvasUnavailableBox",
        "syncMuse2apiToCanvasIdb",
        "openCanvasFullscreen",
        "openCanvasRoute",
        "openai-multimodal-video",
    ):
        assert marker in html, f"Missing UI marker in admin.html: {marker}"

    df = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "ghcr.io/hetun925/infinite-canvas:v1.1.2" in df
    assert "COPY --from=canvas-dist /usr/share/nginx/html /app/canvas" in df
    dc = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "MUSE2API_CANVAS_DIR=" in dc and "MUSE2API_CANVAS_URL=" in dc
    print("PASS: admin.html UI markers & Dockerfile/Compose canvas wiring")


if __name__ == "__main__":
    try:
        test_canvas_discovery_and_fallback()
        test_safe_canvas_file_security()
        test_canvas_routes_and_config_js()
        test_multimodal_video_request_dedup()
        test_build_image_prompt_arbitrary_wxh()
        test_admin_ui_and_deploy_markers()
        print("ALL v1.9.0 INFINITE CANVAS TESTS PASSED")
    finally:
        shutil.rmtree(_tmp, ignore_errors=True)
