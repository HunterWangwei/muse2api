"""Small, on-demand video previews. Never send video bytes as a fallback."""
from __future__ import annotations

import hashlib
from pathlib import Path
import subprocess
import tempfile
import threading

VIDEO_FORMATS = {".mp4": "mov", ".mov": "mov", ".webm": "matroska"}
_workers = threading.BoundedSemaphore(2)
_locks = [threading.Lock() for _ in range(32)]


class ThumbnailUnavailable(Exception):
    pass


def source_version(stat) -> str:
    return f"{stat.st_mtime_ns:x}-{stat.st_ctime_ns:x}-{stat.st_size:x}"


def _prefix(name: str) -> str:
    return hashlib.sha256(name.encode()).hexdigest()


def _lock(name: str):
    return _locks[int(_prefix(name)[:8], 16) % len(_locks)]


def clear_thumbnail(cache_dir: str, name: str):
    with _lock(name):
        for path in Path(cache_dir).glob(f"{_prefix(name)}-*.jpg"):
            path.unlink(missing_ok=True)


def video_thumbnail(media_dir: str, cache_dir: str, name: str) -> Path:
    if not name or name in (".", "..") or name.startswith(".") or "/" in name or "\\" in name or ":" in name:
        raise ValueError("Invalid media name")
    media_root = Path(media_dir).resolve()
    source = (media_root / name).resolve()
    if source.parent != media_root:
        raise ValueError("Invalid media name")
    if (media_root / name).is_symlink() or not source.is_file():
        raise FileNotFoundError(name)
    fmt = VIDEO_FORMATS.get(source.suffix.lower())
    if fmt is None:
        raise ValueError("Unsupported video format")
    with _lock(name):
        version = source_version(source.stat())
        cache = Path(cache_dir)
        target = cache / f"{_prefix(name)}-{version}.jpg"
        if target.is_file():
            return target
        cache.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with _workers:
                with tempfile.NamedTemporaryFile(dir=cache, suffix=".jpg", delete=False) as f:
                    temporary = Path(f.name)
                subprocess.run([
                    "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                    # Force a local video container, never a playlist or remote URL.
                    "-protocol_whitelist", "file", "-f", fmt, "-threads", "1",
                    "-i", str(source), "-map", "0:v:0", "-frames:v", "1",
                    "-an", "-sn", "-vf",
                    "scale=w='min(480,iw)':h='min(300,ih)':force_original_aspect_ratio=decrease",
                    "-threads", "1", "-q:v", "5", str(temporary),
                ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=20)
            if not source.is_file():
                raise FileNotFoundError(name)
            if not temporary.stat().st_size or source_version(source.stat()) != version:
                raise ThumbnailUnavailable("Video changed or produced no frame")
            temporary.replace(target)
            temporary = None
            for old in cache.glob(f"{_prefix(name)}-*.jpg"):
                if old != target:
                    old.unlink(missing_ok=True)
            return target
        except FileNotFoundError as exc:
            if not source.is_file():
                raise
            raise ThumbnailUnavailable("Video preview unavailable") from exc
        except (OSError, subprocess.SubprocessError) as exc:
            raise ThumbnailUnavailable("Video preview unavailable") from exc
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def extract_video_frame(media_dir: str, name: str, mode: str = "last",
                        at_sec: float | None = None) -> Path:
    """Extract first, last, or specific-second video frame into media_dir as PNG."""
    import secrets
    if not name or name in (".", "..") or name.startswith(".") or "/" in name or "\\" in name or ":" in name:
        raise ValueError("Invalid media name")
    mode_norm = (mode or "last").strip().lower()
    if mode_norm not in ("first", "last", "at"):
        raise ValueError("mode must be first, last, or at")
    media_root = Path(media_dir).resolve()
    source = (media_root / name).resolve()
    if source.parent != media_root:
        raise ValueError("Invalid media name")
    if (media_root / name).is_symlink() or not source.is_file():
        raise FileNotFoundError(name)
    fmt = VIDEO_FORMATS.get(source.suffix.lower())
    if fmt is None:
        raise ValueError("Unsupported video format")
    stem = source.stem[:48]
    out_name = f"{stem}_frame_{mode_norm}_{secrets.token_hex(3)}.png"
    target = media_root / out_name
    temporary = None
    try:
        with _workers:
            with tempfile.NamedTemporaryFile(dir=media_root, suffix=".png", delete=False) as f:
                temporary = Path(f.name)
            if mode_norm == "first":
                cmd_opts = ["-f", fmt, "-i", str(source), "-map", "0:v:0", "-frames:v", "1"]
            elif mode_norm == "at":
                sec = max(0.0, min(float(at_sec or 0.0), 3600.0))
                cmd_opts = ["-ss", f"{sec:.2f}", "-f", fmt, "-i", str(source), "-map", "0:v:0", "-frames:v", "1"]
            else:
                cmd_opts = ["-sseof", "-0.5", "-f", fmt, "-i", str(source), "-map", "0:v:0", "-update", "1"]
            base_cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                        "-protocol_whitelist", "file", "-threads", "1"]
            proc = subprocess.run([*base_cmd, *cmd_opts, str(temporary)],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=30)
            if (proc.returncode != 0 or not temporary.is_file() or temporary.stat().st_size == 0) and mode_norm == "last":
                for fallback_opts in (
                    ["-sseof", "-1.5", "-f", fmt, "-i", str(source), "-map", "0:v:0", "-update", "1"],
                    ["-f", fmt, "-i", str(source), "-map", "0:v:0", "-frames:v", "1"],
                ):
                    proc = subprocess.run([*base_cmd, *fallback_opts, str(temporary)],
                                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=30)
                    if proc.returncode == 0 and temporary.is_file() and temporary.stat().st_size > 0:
                        break
            if proc.returncode != 0 or not temporary.is_file() or not temporary.stat().st_size:
                raise ThumbnailUnavailable("Could not extract video frame")
            temporary.replace(target)
            temporary = None
            return target
    except (OSError, subprocess.SubprocessError) as exc:
        raise ThumbnailUnavailable("Video frame extraction unavailable") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
