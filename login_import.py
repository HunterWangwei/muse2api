"""Interactive server-side web login import via isolated Chromium CDP Screencast.

Creates a dedicated BrowserContext (with optional per-session proxy), streams live
JPEG frames over WebSocket, forwards clamped mouse/keyboard/text input, polls
httpOnly cookies via CDP, verifies the session, and auto-imports the account.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import math
import os
import secrets
import threading
import time
from typing import Any, Callable
from urllib.parse import urlsplit

import websocket

from engine import ESSENTIAL_COOKIES, MuseAuthError, MuseSessionUnavailable
from proxy import HTTPProxyRelay

log = logging.getLogger("muse2api.login_import")

VIEWPORT_WIDTH = 1280
VIEWPORT_HEIGHT = 800
COOKIE_POLL_INTERVAL = 1.5
MAX_WS_MSG_BYTES = 16384
FINISHED_RETENTION_SEC = 180.0
REJECTED_RETRY_SEC = 6.0


def _env_int(name: str, default: int, min_val: int, max_val: int) -> int:
    raw = str(os.environ.get(name, "") or "").strip()
    if not raw:
        return default
    try:
        val = int(raw)
    except ValueError:
        return default
    return max(min_val, min(max_val, val))


DEFAULT_MAX_SESSIONS = _env_int("MUSE2API_LOGIN_IMPORT_MAX_SESSIONS", 2, 1, 4)
DEFAULT_TTL_SEC = _env_int("MUSE2API_LOGIN_IMPORT_TTL", 300, 60, 900)

TERMINAL_STATUSES = frozenset({"imported", "cancelled", "expired", "error"})

# key -> (key, code, windowsVirtualKeyCode, text)
KEY_MAP: dict[str, tuple[str, str, int, str]] = {
    "Enter": ("Enter", "Enter", 13, "\r"),
    "Backspace": ("Backspace", "Backspace", 8, ""),
    "Tab": ("Tab", "Tab", 9, ""),
    "Escape": ("Escape", "Escape", 27, ""),
    "Delete": ("Delete", "Delete", 46, ""),
    "ArrowUp": ("ArrowUp", "ArrowUp", 38, ""),
    "ArrowDown": ("ArrowDown", "ArrowDown", 40, ""),
    "ArrowLeft": ("ArrowLeft", "ArrowLeft", 37, ""),
    "ArrowRight": ("ArrowRight", "ArrowRight", 39, ""),
    "Home": ("Home", "Home", 36, ""),
    "End": ("End", "End", 35, ""),
    "PageUp": ("PageUp", "PageUp", 33, ""),
    "PageDown": ("PageDown", "PageDown", 34, ""),
    " ": (" ", "Space", 32, " "),
}


def _extract_muse_cookies(
    raw_cookies: list[dict] | None,
    *,
    domain_hint: str = "muse.ai",
    target_path: str = "/api/session",
    now: float | None = None,
) -> tuple[dict[str, str], dict[str, int]]:
    """Filter CDP cookies to exact domain + path prefix, drop expired, longest path wins."""
    hint = str(domain_hint or "muse.ai").strip().lower().lstrip(".")
    cur = time.time() if now is None else now
    t_path = str(target_path or "/")
    if not t_path.startswith("/"):
        t_path = "/" + t_path
    matched: list[tuple[int, int, str, str, int]] = []
    for idx, c in enumerate(raw_cookies or []):
        if not isinstance(c, dict):
            continue
        dom = str(c.get("domain") or "").strip().lower().lstrip(".")
        if dom != hint:
            continue
        name = str(c.get("name") or "").strip()
        val = str(c.get("value") or "")
        if not name or not val:
            continue
        raw_path = str(c.get("path") or "/")
        if not raw_path.startswith("/"):
            raw_path = "/" + raw_path
        norm_path = raw_path.rstrip("/") or "/"
        if not (norm_path == "/" or t_path == norm_path or t_path.startswith(norm_path + "/")):
            continue
        raw_exp = c.get("expires", -1)
        if raw_exp is None or isinstance(raw_exp, bool):
            exp = -1
        else:
            try:
                exp_f = float(raw_exp)
                exp = int(exp_f) if math.isfinite(exp_f) else -1
            except (TypeError, ValueError, OverflowError):
                exp = -1
        if exp > 0 and exp <= cur:
            continue
        matched.append((-len(raw_path), idx, name, val, exp))
    matched.sort(key=lambda item: (item[0], item[1]))
    cookies: dict[str, str] = {}
    expires: dict[str, int] = {}
    for _, _, name, val, exp in matched:
        if name in cookies:
            continue
        cookies[name] = val
        if exp > 0:
            expires[name] = exp
    return cookies, expires


def _clamp_float(val: Any, lo: float, hi: float, default: float = 0.0) -> float:
    if isinstance(val, bool):
        return default
    try:
        fv = float(val)
    except (TypeError, ValueError):
        return default
    if fv != fv or fv == float("inf") or fv == float("-inf"):
        return default
    return max(lo, min(hi, fv))


def _clamp_int(val: Any, lo: int, hi: int, default: int = 0) -> int:
    if isinstance(val, bool):
        return default
    try:
        iv = int(val)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, iv))


def _safe_bounded_int(val: Any, default: int, lo: int, hi: int) -> int:
    if isinstance(val, bool) or val is None:
        return default
    try:
        fv = float(val)
        if not math.isfinite(fv):
            return default
        iv = int(fv)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(lo, min(hi, iv))


class LoginImportSession:
    """One isolated interactive Chromium login session backed by multiplexed CDP."""

    def __init__(
        self,
        *,
        label: str = "",
        proxy: dict | None = None,
        proxy_label: str = "",
        groups: list[str] | None = None,
        account_id: str | None = None,
        site_url: str = "https://muse.ai/",
        ttl_sec: int = DEFAULT_TTL_SEC,
        verify_fn: Callable[[dict, dict, dict | None], dict] | None = None,
        import_fn: Callable[["LoginImportSession", dict, dict, bool | None, str], dict] | None = None,
        on_finish: Callable[["LoginImportSession"], None] | None = None,
    ):
        self.id = "li_" + secrets.token_hex(6)
        self.token = secrets.token_urlsafe(24)
        self.label = str(label or "").strip()[:80]
        self.proxy = dict(proxy) if isinstance(proxy, dict) and proxy.get("server") else None
        self.proxy_label = str(proxy_label or "").strip()[:80]
        if not self.proxy_label and self.proxy:
            srv = str(self.proxy.get("server") or "")
            self.proxy_label = srv.split("://")[-1].split("@")[-1][:48]
        self.groups = list(groups or [])
        self.account_id = str(account_id).strip() if account_id else None
        self.site_url = str(site_url or "https://muse.ai/").strip()
        parsed_site = urlsplit(self.site_url)
        self._domain_hint = (parsed_site.hostname or "muse.ai").lower().lstrip(".")
        self._session_url = f"{parsed_site.scheme or 'https'}://{parsed_site.netloc or 'muse.ai'}/api/session"

        safe_ttl = _safe_bounded_int(ttl_sec, DEFAULT_TTL_SEC, 60, 900)
        now_u = int(time.time())
        self.ttl_sec = safe_ttl
        self.created_at = now_u
        self.expires_at = now_u + safe_ttl
        self.expires_mono = time.monotonic() + safe_ttl
        self.finished_at: float | None = None

        self.status = "starting"
        self.error = ""
        self.current_url = self.site_url
        self.muse_uid = ""
        self.result: dict | None = None

        self._verify_fn = verify_fn
        self._import_fn = import_fn
        self._on_finish = on_finish

        self._engine = None
        self._ctx_id: str | None = None
        self._target_id: str | None = None
        self._relay: HTTPProxyRelay | None = None
        self._ws = None
        self._closed = False
        self._state_lock = threading.RLock()
        self._send_lock = threading.Lock()
        self._import_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._pending: dict[int, tuple[threading.Event, list]] = {}
        self._cmd_id = 0

        self._frame_seq = 0
        self._latest_frame: dict | None = None
        self._last_frame_mono = 0.0
        self._fallback_inflight = False

        self._first_seen_sess: str | None = None
        self._last_rejected_sess: str | None = None
        self._last_rejected_mono = 0.0

        self._listeners_lock = threading.Lock()
        self._listeners: set[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = set()
        self._reader_thread: threading.Thread | None = None
        self._watcher_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._active_ws_id: int = 0

    @property
    def is_terminal(self) -> bool:
        with self._state_lock:
            return self.status in TERMINAL_STATUSES

    def claim_ws_slot(self) -> int:
        with self._state_lock:
            self._active_ws_id += 1
            ws_id = self._active_ws_id
        self._notify_listeners()
        return ws_id

    def is_active_ws(self, ws_id: int) -> bool:
        with self._state_lock:
            return self._active_ws_id == ws_id and not self._closed

    def add_listener(self, loop: asyncio.AbstractEventLoop, ev: asyncio.Event) -> None:
        with self._listeners_lock:
            self._listeners.add((loop, ev))

    def remove_listener(self, loop: asyncio.AbstractEventLoop, ev: asyncio.Event) -> None:
        with self._listeners_lock:
            self._listeners.discard((loop, ev))

    def _notify_listeners(self) -> None:
        with self._listeners_lock:
            items = list(self._listeners)
        for loop, ev in items:
            try:
                if not loop.is_closed():
                    loop.call_soon_threadsafe(ev.set)
            except RuntimeError:
                pass

    def latest_frame(self) -> dict | None:
        with self._state_lock:
            return dict(self._latest_frame) if self._latest_frame else None

    def public_info(self, *, include_token: bool = False) -> dict[str, Any]:
        with self._state_lock:
            ttl_left = 0 if self.status in TERMINAL_STATUSES else max(0, int(round(self.expires_mono - time.monotonic())))
            out: dict[str, Any] = {
                "id": self.id,
                "status": self.status,
                "label": self.label,
                "proxy_label": self.proxy_label,
                "groups": list(self.groups),
                "account_id": self.account_id,
                "current_url": self.current_url,
                "created_at": self.created_at,
                "expires_at": self.expires_at,
                "ttl_left": ttl_left,
                "error": self.error,
                "result": dict(self.result) if isinstance(self.result, dict) else None,
            }
            if include_token:
                out["token"] = self.token
            return out

    # ---------------- Multiplexed CDP ----------------
    def _send_nowait(self, method: str, params: dict | None = None) -> int:
        ws = self._ws
        if ws is None or self._closed:
            raise ConnectionError("CDP session closed")
        with self._send_lock:
            self._cmd_id += 1
            mid = self._cmd_id
            payload = json.dumps({"id": mid, "method": method, "params": params or {}})
            ws.send(payload)
            return mid

    def cmd(self, method: str, params: dict | None = None, timeout: float = 15.0) -> dict:
        ev = threading.Event()
        holder: list = []
        with self._pending_lock:
            ws = self._ws
            if ws is None or self._closed:
                raise ConnectionError("CDP session closed")
            with self._send_lock:
                self._cmd_id += 1
                mid = self._cmd_id
                self._pending[mid] = (ev, holder)
                try:
                    ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
                except Exception:
                    self._pending.pop(mid, None)
                    raise
        if not ev.wait(timeout=timeout):
            with self._pending_lock:
                self._pending.pop(mid, None)
            raise TimeoutError(f"CDP {method} timed out")
        if not holder:
            raise ConnectionError("CDP session closed")
        msg = holder[0]
        if "error" in msg:
            raise RuntimeError(f"{method}: {msg['error']}")
        return msg

    def _publish_frame(self, b64_data: str) -> None:
        if not b64_data:
            return
        with self._state_lock:
            self._frame_seq += 1
            self._last_frame_mono = time.monotonic()
            self._latest_frame = {
                "seq": self._frame_seq,
                "data": b64_data,
                "width": VIEWPORT_WIDTH,
                "height": VIEWPORT_HEIGHT,
                "ts": int(time.time() * 1000),
            }
        self._notify_listeners()

    def _capture_fallback_frame(self, *, force: bool = False) -> None:
        with self._state_lock:
            if self._fallback_inflight or self._closed:
                return
            if not force and time.monotonic() - self._last_frame_mono < 0.8:
                return
            self._fallback_inflight = True
        try:
            res = self.cmd("Page.captureScreenshot", {"format": "jpeg", "quality": 72}, timeout=10.0)
            data = (res.get("result") or {}).get("data") or ""
            if data:
                self._publish_frame(data)
        except Exception:
            pass
        finally:
            with self._state_lock:
                self._fallback_inflight = False

    def _reader_loop(self) -> None:
        while not self._closed and not self._stop_event.is_set():
            ws = self._ws
            if ws is None:
                break
            try:
                raw = ws.recv()
            except (websocket.WebSocketTimeoutException, TimeoutError):
                continue
            except Exception:
                break
            if raw is None or raw == "" or raw == b"":
                break
            try:
                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8")
                msg = json.loads(raw)
            except (UnicodeDecodeError, ValueError):
                continue
            if not isinstance(msg, dict):
                continue
            if "id" in msg:
                mid = msg["id"]
                with self._pending_lock:
                    waiter = self._pending.pop(mid, None)
                if waiter is not None:
                    ev, holder = waiter
                    holder.append(msg)
                    ev.set()
                continue
            method = msg.get("method")
            params = msg.get("params") or {}
            if method == "Page.screencastFrame":
                sid = params.get("sessionId")
                if sid is not None:
                    try:
                        self._send_nowait("Page.screencastFrameAck", {"sessionId": sid})
                    except Exception:
                        pass
                data = params.get("data") or ""
                if data:
                    self._publish_frame(data)
            elif method == "Page.frameNavigated":
                frame = params.get("frame") or {}
                if not frame.get("parentId") and frame.get("url"):
                    with self._state_lock:
                        self.current_url = str(frame["url"])[:500]
                    self._notify_listeners()
            elif method == "Page.navigatedWithinDocument":
                if params.get("url"):
                    with self._state_lock:
                        self.current_url = str(params["url"])[:500]
                    self._notify_listeners()
            elif method == "Page.loadEventFired":
                if time.monotonic() - self._last_frame_mono >= 0.8:
                    threading.Thread(target=self._capture_fallback_frame, daemon=True).start()
        # Wake any pending waiters on exit
        with self._pending_lock:
            pending = list(self._pending.values())
            self._pending.clear()
        for ev, _ in pending:
            ev.set()
        unexpected = not self._closed and not self.is_terminal
        if unexpected:
            self.close(final_status="error", error="浏览器登录页面已断开，请重新生成导入链接")

    # ---------------- Lifecycle ----------------
    def start(self, engine) -> None:
        self._engine = engine
        try:
            engine.start()
            browser = engine.browser
            if not browser:
                raise RuntimeError("浏览器未连接")
            if self.proxy:
                relay = HTTPProxyRelay(self.proxy)
                self._relay = relay
                with engine._contexts_lock:
                    engine._proxy_relays.add(relay)
                res = browser.send("Target.createBrowserContext", {
                    "proxyServer": relay.url,
                    "proxyBypassList": "<-loopback>",
                })
            else:
                res = browser.send("Target.createBrowserContext")
            ctx_id = (res.get("result") or {}).get("browserContextId")
            if not ctx_id:
                raise RuntimeError("Chromium 未返回独立上下文 ID")
            self._ctx_id = ctx_id
            with engine._contexts_lock:
                engine._active_contexts.add(ctx_id)

            t_res = browser.send("Target.createTarget", {
                "url": "about:blank",
                "browserContextId": ctx_id,
            })
            target_id = (t_res.get("result") or {}).get("targetId")
            if not target_id:
                raise RuntimeError("Chromium 未返回独立页面 ID")
            self._target_id = target_id

            ws_url = f"ws://127.0.0.1:{engine.cfg.cdp_port}/devtools/page/{target_id}"
            self._ws = websocket.create_connection(ws_url, timeout=15.0, max_size=64 << 20)
            self._ws.settimeout(0.5)
            self._reader_thread = threading.Thread(target=self._reader_loop, name=f"login-cdp-{self.id}", daemon=True)
            self._reader_thread.start()

            self.cmd("Page.enable", timeout=15.0)
            self.cmd("Network.enable", timeout=15.0)
            self.cmd("Runtime.enable", timeout=15.0)
            self.cmd("Emulation.setDeviceMetricsOverride", {
                "width": VIEWPORT_WIDTH,
                "height": VIEWPORT_HEIGHT,
                "deviceScaleFactor": 1,
                "mobile": False,
            }, timeout=15.0)
            self.cmd("Page.startScreencast", {
                "format": "jpeg",
                "quality": 72,
                "maxWidth": VIEWPORT_WIDTH,
                "maxHeight": VIEWPORT_HEIGHT,
                "everyNthFrame": 1,
            }, timeout=15.0)
            self.cmd("Page.navigate", {"url": self.site_url}, timeout=20.0)
            with self._state_lock:
                self.status = "ready"
            self._notify_listeners()
            threading.Thread(target=self._capture_fallback_frame, daemon=True).start()
            self._watcher_thread = threading.Thread(target=self._watcher_loop, name=f"login-watch-{self.id}", daemon=True)
            self._watcher_thread.start()
        except Exception as exc:
            self.close(final_status="error", error=f"启动登录会话失败: {type(exc).__name__}: {str(exc)[:180]}")
            raise

    def _watcher_loop(self) -> None:
        while not self._stop_event.is_set() and not self.is_terminal:
            if time.monotonic() >= self.expires_mono:
                self.close(final_status="expired", error="登录会话已超时，请重新生成导入链接")
                return
            try:
                self.check_and_import(force_on_transient=False)
            except Exception as exc:
                log.warning("login-import poll error (%s): %s", self.id, type(exc).__name__)
            if self.is_terminal:
                return
            self._stop_event.wait(timeout=COOKIE_POLL_INTERVAL)

    # ---------------- Input Forwarding ----------------
    def dispatch_mouse(self, payload: dict) -> None:
        if self.is_terminal or self._closed:
            return
        mtype = str(payload.get("type") or "")
        if mtype not in ("mousePressed", "mouseReleased", "mouseMoved", "mouseWheel"):
            return
        x = _clamp_float(payload.get("x"), 0.0, float(VIEWPORT_WIDTH), 0.0)
        y = _clamp_float(payload.get("y"), 0.0, float(VIEWPORT_HEIGHT), 0.0)
        button = str(payload.get("button") or "none")
        if button not in ("left", "middle", "right", "none"):
            button = "none"
        params: dict[str, Any] = {
            "type": mtype,
            "x": x,
            "y": y,
            "button": button,
            "modifiers": _clamp_int(payload.get("modifiers"), 0, 15, 0),
        }
        if mtype in ("mousePressed", "mouseReleased"):
            params["clickCount"] = _clamp_int(payload.get("clickCount"), 1, 3, 1)
        elif mtype == "mouseWheel":
            params["deltaX"] = _clamp_float(payload.get("deltaX"), -2000.0, 2000.0, 0.0)
            params["deltaY"] = _clamp_float(payload.get("deltaY"), -2000.0, 2000.0, 0.0)
        try:
            self.cmd("Input.dispatchMouseEvent", params, timeout=5.0)
        except Exception:
            pass

    def dispatch_key(self, payload: dict) -> None:
        if self.is_terminal or self._closed:
            return
        ktype = str(payload.get("type") or "")
        if ktype not in ("keyDown", "keyUp", "char"):
            return
        raw_key = str(payload.get("key") or "")
        if "\x00" in raw_key:
            return
        modifiers = _clamp_int(payload.get("modifiers"), 0, 15, 0)
        params: dict[str, Any] = {"type": ktype, "modifiers": modifiers}
        if raw_key in KEY_MAP:
            k_name, k_code, vk, k_text = KEY_MAP[raw_key]
            params["key"] = k_name
            params["code"] = k_code
            params["windowsVirtualKeyCode"] = vk
            if ktype in ("keyDown", "char") and k_text:
                params["text"] = k_text
                params["unmodifiedText"] = k_text
        else:
            raw_key = raw_key[:32]
            params["key"] = raw_key
            code = str(payload.get("code") or "")[:32]
            if code:
                params["code"] = code
            raw_text = str(payload.get("text") or "")
            if "\x00" not in raw_text and raw_text and ktype in ("keyDown", "char"):
                params["text"] = raw_text[:8]
            elif len(raw_key) == 1 and ktype in ("keyDown", "char"):
                params["text"] = raw_key
            vk_in = payload.get("keyCode")
            if isinstance(vk_in, int) and not isinstance(vk_in, bool) and 0 < vk_in < 256:
                params["windowsVirtualKeyCode"] = vk_in
        try:
            self.cmd("Input.dispatchKeyEvent", params, timeout=5.0)
        except Exception:
            pass

    def insert_text(self, text: str) -> None:
        if self.is_terminal or self._closed:
            return
        s = str(text or "")
        if not s or "\x00" in s:
            return
        s = s[:2000]
        try:
            self.cmd("Input.insertText", {"text": s}, timeout=5.0)
        except Exception:
            pass

    def perform_action(self, action: str) -> dict:
        act = str(action or "").strip().lower()
        if act == "cancel":
            self.close(final_status="cancelled", error="已取消登录导入")
            return self.public_info()
        if self.is_terminal or self._closed:
            return self.public_info()
        if act == "reload":
            try:
                self.cmd("Page.reload", {}, timeout=10.0)
            except Exception:
                pass
        elif act == "back":
            try:
                self.cmd("Runtime.evaluate", {"expression": "history.back()"}, timeout=5.0)
            except Exception:
                pass
        elif act == "home":
            try:
                self.cmd("Page.navigate", {"url": self.site_url}, timeout=15.0)
            except Exception:
                pass
        elif act == "refresh_frame":
            self._capture_fallback_frame(force=True)
        elif act == "check_now":
            self.check_and_import(force_on_transient=True)
        return self.public_info()

    # ---------------- Cookie Polling & Auto Import ----------------
    def check_and_import(self, *, force_on_transient: bool = False) -> bool:
        if not self._import_lock.acquire(blocking=False):
            return False
        try:
            if self.is_terminal or self._closed:
                return False
            try:
                msg = self.cmd(
                    "Network.getCookies",
                    {"urls": [self._session_url, self.site_url]},
                    timeout=10.0,
                )
            except Exception:
                return False
            raw_cookies = (msg.get("result") or {}).get("cookies") or []
            cookies, expires = _extract_muse_cookies(
                raw_cookies, domain_hint=self._domain_hint, target_path="/api/session",
            )
            sess_val = str(cookies.get("hatch_sess") or "").strip()
            if not sess_val or any(not str(cookies.get(n) or "").strip() for n in ESSENTIAL_COOKIES):
                return False

            # Wait one poll cycle on auto-poll so companion cookies settle after login redirect.
            if not force_on_transient and self._first_seen_sess != sess_val:
                self._first_seen_sess = sess_val
                return False

            if (not force_on_transient
                    and self._last_rejected_sess == sess_val
                    and time.monotonic() - self._last_rejected_mono < REJECTED_RETRY_SEC):
                return False

            with self._state_lock:
                self.status = "importing"
            self._notify_listeners()

            verified_ok: bool | None = None
            note = "网页登录自动导入"
            final_cookies = cookies
            final_exp = expires

            if self._verify_fn is not None:
                try:
                    ver = self._verify_fn(cookies, expires, self.proxy)
                    if isinstance(ver, dict):
                        if isinstance(ver.get("cookies"), dict) and ver["cookies"]:
                            final_cookies = ver["cookies"]
                        if isinstance(ver.get("cookies_exp"), dict):
                            final_exp = ver["cookies_exp"]
                        if ver.get("muse_uid"):
                            self.muse_uid = str(ver["muse_uid"]).strip()[:64]
                    verified_ok = True
                    note = "网页登录自动导入（会话已验证）"
                except MuseSessionUnavailable as exc:
                    if exc.cookies:
                        final_cookies = exc.cookies
                        final_exp = exc.cookies_exp or {}
                    if getattr(exc, "muse_uid", ""):
                        self.muse_uid = str(exc.muse_uid).strip()[:64]
                    verified_ok = None
                    note = "网页登录自动导入（工作区待分配）"
                except MuseAuthError:
                    self._last_rejected_sess = sess_val
                    self._last_rejected_mono = time.monotonic()
                    with self._state_lock:
                        if not self._closed:
                            self.status = "ready"
                    self._notify_listeners()
                    return False
                except Exception as exc:
                    if not force_on_transient:
                        with self._state_lock:
                            if not self._closed:
                                self.status = "ready"
                        self._notify_listeners()
                        return False
                    verified_ok = None
                    note = f"网页登录导入（未验证，请手动测试：{type(exc).__name__}）"

            with self._state_lock:
                if self.is_terminal or self._closed:
                    return False

            summary: dict[str, Any] = {}
            if self._import_fn is not None:
                summary = self._import_fn(self, final_cookies, final_exp, verified_ok, note) or {}

            with self._state_lock:
                if self.is_terminal or self._closed:
                    return False
                self.status = "imported"
                self.result = summary
                self.finished_at = time.monotonic()
            self._notify_listeners()
            self.close()
            return True
        except ValueError as exc:
            log.warning("login-import conflict/validation (%s): %s", self.id, exc)
            with self._state_lock:
                if self.status == "importing":
                    self.status = "error"
                    self.error = str(exc)[:240]
                    self.finished_at = time.monotonic()
            self._notify_listeners()
            self.close()
            return False
        except Exception as exc:
            log.warning("login-import finalize failed (%s): %s", self.id, type(exc).__name__)
            with self._state_lock:
                if self.status == "importing":
                    self.status = "error"
                    self.error = f"导入失败: {type(exc).__name__}"
                    self.finished_at = time.monotonic()
            self._notify_listeners()
            self.close()
            return False
        finally:
            self._import_lock.release()

    def close(self, final_status: str | None = None, error: str = "") -> None:
        with self._state_lock:
            if final_status and self.status not in TERMINAL_STATUSES:
                self.status = final_status
                self.finished_at = time.monotonic()
                if error:
                    self.error = str(error)[:240]
            if self._closed:
                return
            self._closed = True
            if self.status not in TERMINAL_STATUSES:
                self.status = "cancelled"
                self.finished_at = time.monotonic()
            self._stop_event.set()
            ws = self._ws
            self._ws = None
            ctx_id = self._ctx_id
            self._ctx_id = None
            relay = self._relay
            self._relay = None
            engine = self._engine

        if ws is not None:
            try:
                with self._send_lock:
                    ws.send(json.dumps({"id": 999999, "method": "Page.stopScreencast", "params": {}}))
            except Exception:
                pass
            try:
                sock = getattr(ws, "sock", None)
                if sock is not None:
                    import socket
                    try:
                        sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
            except Exception:
                pass
            try:
                ws.close()
            except Exception:
                pass

        with self._pending_lock:
            pending = list(self._pending.values())
            self._pending.clear()
        for ev, _ in pending:
            ev.set()

        if ctx_id and engine is not None:
            browser = getattr(engine, "browser", None)
            if browser is not None:
                try:
                    browser.send("Target.disposeBrowserContext", {"browserContextId": ctx_id}, timeout=5)
                except Exception:
                    pass
            try:
                with engine._contexts_lock:
                    engine._active_contexts.discard(ctx_id)
            except Exception:
                pass

        if relay is not None:
            try:
                relay.close()
            except Exception:
                pass
            if engine is not None:
                try:
                    with engine._contexts_lock:
                        engine._proxy_relays.discard(relay)
                except Exception:
                    pass

        self._notify_listeners()
        if self._on_finish is not None:
            try:
                self._on_finish(self)
            except Exception:
                pass


class LoginImportManager:
    """Thread-safe registry for interactive web login import sessions."""

    def __init__(
        self,
        engine,
        *,
        max_sessions: int = DEFAULT_MAX_SESSIONS,
        default_ttl_sec: int = DEFAULT_TTL_SEC,
        verify_fn: Callable[[dict, dict, dict | None], dict] | None = None,
        import_fn: Callable[[LoginImportSession, dict, dict, bool | None, str], dict] | None = None,
    ):
        self._engine = engine
        self.max_sessions = _safe_bounded_int(max_sessions, DEFAULT_MAX_SESSIONS, 1, 4)
        self.default_ttl_sec = _safe_bounded_int(default_ttl_sec, DEFAULT_TTL_SEC, 60, 900)
        self._verify_fn = verify_fn
        self._import_fn = import_fn
        self._lock = threading.Lock()
        self._sessions: dict[str, LoginImportSession] = {}

    def reap_expired(self) -> None:
        now_m = time.monotonic()
        to_close: list[LoginImportSession] = []
        with self._lock:
            stale_ids: list[str] = []
            for sid, sess in self._sessions.items():
                if not sess.is_terminal and now_m >= sess.expires_mono:
                    to_close.append(sess)
                elif sess.is_terminal and sess.finished_at is not None and (now_m - sess.finished_at) > FINISHED_RETENTION_SEC:
                    stale_ids.append(sid)
            for sid in stale_ids:
                self._sessions.pop(sid, None)
        for sess in to_close:
            sess.close(final_status="expired", error="登录会话已超时，请重新生成导入链接")

    def create_session(
        self,
        *,
        label: str = "",
        proxy: dict | None = None,
        proxy_label: str = "",
        groups: list[str] | None = None,
        account_id: str | None = None,
        site_url: str | None = None,
        ttl_sec: int | None = None,
    ) -> LoginImportSession:
        self.reap_expired()
        eff_ttl = self.default_ttl_sec if ttl_sec is None else ttl_sec
        with self._lock:
            active = sum(1 for s in self._sessions.values() if not s.is_terminal)
            if active >= self.max_sessions:
                raise RuntimeError(f"当前登录会话已达并发上限 ({self.max_sessions})，请先完成或取消已有会话")
            eff_url = site_url or getattr(self._engine.cfg, "site_url", "https://muse.ai/")
            sess = LoginImportSession(
                label=label,
                proxy=proxy,
                proxy_label=proxy_label,
                groups=groups,
                account_id=account_id,
                site_url=eff_url,
                ttl_sec=eff_ttl,
                verify_fn=self._verify_fn,
                import_fn=self._import_fn,
            )
            self._sessions[sess.id] = sess
        try:
            sess.start(self._engine)
        except Exception:
            with self._lock:
                self._sessions.pop(sess.id, None)
            raise
        return sess

    def get_by_id(self, sid: str) -> LoginImportSession | None:
        self.reap_expired()
        with self._lock:
            return self._sessions.get(str(sid or "").strip())

    def get_by_token(self, token: str) -> LoginImportSession | None:
        self.reap_expired()
        tok = str(token or "")
        if not tok:
            return None
        tok_b = tok.encode("utf-8")
        matched: LoginImportSession | None = None
        with self._lock:
            for sess in self._sessions.values():
                if hmac.compare_digest(sess.token.encode("utf-8"), tok_b):
                    matched = sess
        return matched

    def list_sessions(self) -> list[dict[str, Any]]:
        self.reap_expired()
        with self._lock:
            items = list(self._sessions.values())
        items.sort(key=lambda s: s.created_at, reverse=True)
        return [s.public_info() for s in items]

    def cancel_session(self, sid: str) -> dict[str, Any] | None:
        with self._lock:
            sess = self._sessions.get(str(sid or "").strip())
        if not sess:
            return None
        sess.close(final_status="cancelled", error="已取消登录导入")
        return sess.public_info()

    def close_all(self) -> None:
        with self._lock:
            items = list(self._sessions.values())
        for sess in items:
            try:
                sess.close(final_status="cancelled", error="服务正在关闭")
            except Exception:
                pass
