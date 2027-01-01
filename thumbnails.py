"""Small, on-demand video previews. Never send video bytes as a fallback."""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time

VIDEO_FORMATS = {".mp4": "mov", ".mov": "mov", ".webm": "matroska"}
_workers = threading.BoundedSemaphore(2)
_locks = [threading.Lock() for _ in range(32)]


def _atomic_replace(src: Path, dst: Path) -> None:
    """Replace dst with src, retrying transient Windows sharing violations."""
    for attempt in range(5):
        try:
            src.replace(dst)
            return
        except PermissionError:
            if os.name != "nt" or attempt == 4:
                raise
            time.sleep(0.02 * (attempt + 1))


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
                with tempfile.NamedTemporaryFile(dir=cache, prefix=".tmp-", suffix=".jpg", delete=False) as f:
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
            _atomic_replace(temporary, target)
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
    sec = 0.0
    if mode_norm == "at":
        if isinstance(at_sec, bool):
            raise ValueError("at_sec must be a finite number")
        try:
            sec = float(0.0 if at_sec is None else at_sec)
        except (TypeError, ValueError) as exc:
            raise ValueError("at_sec must be a finite number") from exc
        if not math.isfinite(sec):
            raise ValueError("at_sec must be a finite number")
        sec = max(0.0, min(sec, 3600.0))
    out_name = f"{stem}_frame_{mode_norm}_{secrets.token_hex(3)}.png"
    target = media_root / out_name
    temporary = None
    try:
        with _workers:
            with tempfile.NamedTemporaryFile(dir=media_root, prefix=".tmp-", suffix=".png", delete=False) as f:
                temporary = Path(f.name)
            if mode_norm == "first":
                cmd_opts = ["-f", fmt, "-i", str(source), "-map", "0:v:0", "-frames:v", "1"]
            elif mode_norm == "at":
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
            _atomic_replace(temporary, target)
            temporary = None
            return target
    except (OSError, subprocess.SubprocessError) as exc:
        raise ThumbnailUnavailable("Video frame extraction unavailable") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def probe_video(media_dir: str, name: str) -> dict:
    """Inspect video metadata using ffprobe with strict local path validation."""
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
    try:
        with _workers:
            proc = subprocess.run([
                "ffprobe", "-v", "error",
                "-protocol_whitelist", "file",
                "-print_format", "json",
                "-show_format", "-show_streams",
                "-f", fmt,
                str(source),
            ], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
        if proc.returncode != 0:
            raise ThumbnailUnavailable("Video probe failed")
        data = json.loads(proc.stdout or "{}")
        if not isinstance(data, dict):
            raise ThumbnailUnavailable("Video probe returned invalid JSON")
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise ThumbnailUnavailable("Video probe unavailable") from exc
    streams = data.get("streams") if isinstance(data.get("streams"), list) else []
    fmt_info = data.get("format") if isinstance(data.get("format"), dict) else {}
    v_stream = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"), {})
    a_stream = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "audio"), None)
    fps = 0.0
    for cand_fps in (v_stream.get("avg_frame_rate"), v_stream.get("r_frame_rate")):
        raw_fps = str(cand_fps or "").strip()
        if not raw_fps or raw_fps.upper() == "N/A":
            continue
        try:
            if "/" in raw_fps:
                num, den = raw_fps.split("/", 1)
                f_num, f_den = float(num), float(den)
                if math.isfinite(f_num) and math.isfinite(f_den) and f_den > 0 and f_num > 0:
                    val = f_num / f_den
                    if math.isfinite(val) and val > 0:
                        fps = round(val, 2)
                        break
            else:
                val = float(raw_fps)
                if math.isfinite(val) and val > 0:
                    fps = round(val, 2)
                    break
        except (TypeError, ValueError):
            continue
    duration = 0.0
    for cand_dur in (fmt_info.get("duration"), v_stream.get("duration")):
        raw_str = str(cand_dur or "").strip()
        if not raw_str or raw_str.upper() == "N/A":
            continue
        try:
            raw_dur = float(raw_str)
            if math.isfinite(raw_dur) and raw_dur >= 0:
                duration = round(raw_dur, 2)
                break
        except (TypeError, ValueError):
            continue

    def _safe_nonneg_int(val) -> int:
        if isinstance(val, bool) or val is None:
            return 0
        try:
            fv = float(val)
            if not math.isfinite(fv) or fv < 0:
                return 0
            return int(fv)
        except (TypeError, ValueError, OverflowError):
            return 0

    return {
        "name": name,
        "width": _safe_nonneg_int(v_stream.get("width")),
        "height": _safe_nonneg_int(v_stream.get("height")),
        "codec": str(v_stream.get("codec_name") or ""),
        "audio_codec": str(a_stream.get("codec_name") or "") if isinstance(a_stream, dict) else "",
        "fps": fps,
        "duration": duration,
        "bitrate": _safe_nonneg_int(fmt_info.get("bit_rate")),
        "size_bytes": source.stat().st_size,
    }


def generate_contact_sheet(media_dir: str, name: str, cols: int = 3, rows: int = 2) -> Path:
    """Generate a tiled storyboard contact sheet PNG for a local video."""
    import secrets
    if not name or name in (".", "..") or name.startswith(".") or "/" in name or "\\" in name or ":" in name:
        raise ValueError("Invalid media name")
    def _validate_grid_dim(val, default: int) -> int:
        if val is None:
            return default
        if isinstance(val, bool):
            raise ValueError("cols and rows must be integers")
        try:
            fv = float(val)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("cols and rows must be integers") from exc
        if not math.isfinite(fv):
            raise ValueError("cols and rows must be integers")
        iv = int(fv)
        return max(2, min(4, iv))

    c = _validate_grid_dim(cols, 3)
    r = _validate_grid_dim(rows, 2)
    total_frames = c * r
    media_root = Path(media_dir).resolve()
    source = (media_root / name).resolve()
    if source.parent != media_root:
        raise ValueError("Invalid media name")
    if (media_root / name).is_symlink() or not source.is_file():
        raise FileNotFoundError(name)
    fmt = VIDEO_FORMATS.get(source.suffix.lower())
    if fmt is None:
        raise ValueError("Unsupported video format")
    duration = 0.0
    try:
        info = probe_video(media_dir, name)
        duration = float(info.get("duration") or 0.0)
    except ThumbnailUnavailable:
        duration = 0.0
    stem = source.stem[:42]
    out_name = f"{stem}_sheet_{c}x{r}_{secrets.token_hex(3)}.png"
    target = media_root / out_name
    temporary = None
    if duration > 0.2:
        fps_expr = max(0.05, total_frames / duration)
        vf = f"fps={fps_expr:.4f},scale=w=320:h=-2:force_original_aspect_ratio=decrease,tile={c}x{r}:padding=4:margin=4"
    else:
        vf = f"thumbnail,scale=w=320:h=-2:force_original_aspect_ratio=decrease,tile={c}x{r}:padding=4:margin=4"
    try:
        with _workers:
            with tempfile.NamedTemporaryFile(dir=media_root, prefix=".tmp-", suffix=".png", delete=False) as f:
                temporary = Path(f.name)
            if duration > 180.0:
                safe_dur = max(1.0, duration - 1.0)
                step = safe_dur / (total_frames + 1)
                cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
                for idx in range(total_frames):
                    ts = min(safe_dur, max(0.0, round(step * (idx + 1), 3)))
                    cmd.extend(["-protocol_whitelist", "file", "-threads", "1", "-ss", f"{ts:.3f}", "-f", fmt, "-i", str(source)])
                scales = "".join(
                    f"[{i}:v:0]trim=end_frame=1,setpts=PTS-STARTPTS,"
                    f"scale=w=320:h=-2:force_original_aspect_ratio=decrease[v{i}];"
                    for i in range(total_frames)
                )
                concat_in = "".join(f"[v{i}]" for i in range(total_frames))
                fc = f"{scales}{concat_in}concat=n={total_frames}:v=1:a=0,tile={c}x{r}:padding=4:margin=4[out]"
                cmd.extend(["-filter_complex", fc, "-map", "[out]", "-an", "-sn", "-frames:v", "1", str(temporary)])
            else:
                cmd = [
                    "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                    "-protocol_whitelist", "file", "-f", fmt, "-threads", "1",
                    "-i", str(source), "-map", "0:v:0", "-an", "-sn",
                    "-vf", vf, "-frames:v", "1", str(temporary),
                ]
            proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=45)
            if (proc.returncode != 0 or not temporary.is_file() or not temporary.stat().st_size) and duration > 180.0:
                # Fallback if any seek landed past video stream EOF.
                fb_cmd = [
                    "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                    "-protocol_whitelist", "file", "-f", fmt, "-threads", "1",
                    "-i", str(source), "-map", "0:v:0", "-an", "-sn",
                    "-vf", vf, "-frames:v", "1", str(temporary),
                ]
                proc = subprocess.run(fb_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=45)
            if proc.returncode != 0 or not temporary.is_file() or not temporary.stat().st_size:
                raise ThumbnailUnavailable("Could not generate contact sheet")
            _atomic_replace(temporary, target)
            temporary = None
            return target
    except (OSError, subprocess.SubprocessError) as exc:
        raise ThumbnailUnavailable("Contact sheet generation unavailable") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
