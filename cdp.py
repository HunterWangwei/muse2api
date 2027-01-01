"""极简 Chrome DevTools Protocol 客户端（仅依赖 websocket-client / requests）。"""
from __future__ import annotations

import json
import math
import time

import threading

import requests
import websocket


class CDPError(RuntimeError):
    pass


class CDPConnectionClosed(CDPError):
    """Raised immediately when the DevTools WebSocket is closed or broken."""


def _safe_timeout(val, default: float, *, allow_zero: bool = False) -> float:
    if val is None or isinstance(val, bool):
        return default
    try:
        fv = float(val)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(fv):
        return default
    if (fv < 0.0) if allow_zero else (fv <= 0.0):
        return default
    return fv


class CDP:
    def __init__(self, ws_url: str, timeout: float = 90.0, max_size: int = 256 << 20):
        self.timeout = _safe_timeout(timeout, 90.0)
        self.ws = websocket.create_connection(ws_url, timeout=self.timeout, max_size=max_size)
        self.closed = False
        self._id = 0
        self._lock = threading.RLock()

    @staticmethod
    def _decode_frame(raw) -> dict | None:
        if raw is None or raw == "" or raw == b"":
            raise CDPConnectionClosed("CDP WebSocket closed by peer")
        try:
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8")
            msg = json.loads(raw)
        except (UnicodeDecodeError, ValueError):
            return None
        return msg if isinstance(msg, dict) else None

    def _recv_until(self, deadline: float, timeout: float):
        if getattr(self, "closed", False):
            raise CDPConnectionClosed("CDP WebSocket connection closed")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        try:
            self.ws.settimeout(max(0.05, min(timeout, remaining)))
            raw = self.ws.recv()
        except (websocket.WebSocketTimeoutException, TimeoutError):
            return None
        except websocket.WebSocketConnectionClosedException as exc:
            self.close()
            raise CDPConnectionClosed("CDP WebSocket connection closed") from exc
        except websocket.WebSocketException as exc:
            self.close()
            raise CDPConnectionClosed(f"CDP WebSocket protocol error: {type(exc).__name__}") from exc
        except (ConnectionError, OSError, AttributeError) as exc:
            self.close()
            raise CDPConnectionClosed(f"CDP WebSocket transport error: {type(exc).__name__}") from exc
        try:
            return self._decode_frame(raw)
        except CDPConnectionClosed:
            self.close()
            raise

    def send(self, method: str, params: dict | None = None, timeout: float | None = None):
        with self._lock:
            if getattr(self, "closed", False):
                raise CDPConnectionClosed("CDP WebSocket connection closed")
            budget = _safe_timeout(timeout, self.timeout)
            deadline = time.monotonic() + budget
            self._id += 1
            mid = self._id
            try:
                try:
                    if hasattr(self.ws, "settimeout"):
                        self.ws.settimeout(budget)
                    self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
                except (websocket.WebSocketTimeoutException, TimeoutError) as exc:
                    self.close()
                    raise TimeoutError(f"CDP {method} 超时") from exc
                except websocket.WebSocketConnectionClosedException as exc:
                    self.close()
                    raise CDPConnectionClosed("CDP WebSocket connection closed") from exc
                except websocket.WebSocketException as exc:
                    self.close()
                    raise CDPConnectionClosed(f"CDP WebSocket protocol error: {type(exc).__name__}") from exc
                except (ConnectionError, OSError, AttributeError) as exc:
                    self.close()
                    raise CDPConnectionClosed(f"CDP WebSocket transport error: {type(exc).__name__}") from exc
                while time.monotonic() < deadline:
                    msg = self._recv_until(deadline, budget)
                    if msg is None:
                        continue
                    if msg.get("id") == mid:
                        if "error" in msg:
                            raise CDPError(f"{method}: {msg['error']}")
                        return msg
                raise TimeoutError(f"CDP {method} 超时")
            finally:
                try:
                    if hasattr(self.ws, "settimeout"):
                        self.ws.settimeout(self.timeout)
                except Exception:  # noqa: BLE001
                    pass

    def js(self, expr: str, await_promise: bool = False, timeout: float | None = None):
        r = self.send("Runtime.evaluate",
                      {"expression": expr, "returnByValue": True,
                       "awaitPromise": await_promise}, timeout)
        outer = r.get("result", {})
        exc_details = outer.get("exceptionDetails")
        if exc_details:
            desc = (exc_details.get("exception") or {}).get("description") or exc_details.get("text") or "JS evaluation failed"
            raise CDPError(f"Runtime.evaluate: {str(desc)[:300]}")
        res = outer.get("result", {})
        if "value" in res:
            return res["value"]
        if isinstance(res, dict) and res.get("type") == "undefined":
            return None
        return r.get("result")

    def pump(self, seconds: float, on_event=None, sock_timeout: float = 2.0):
        """在 seconds 秒内持续读取事件，交给回调处理。"""
        with self._lock:
            if getattr(self, "closed", False):
                raise CDPConnectionClosed("CDP WebSocket connection closed")
            dur = _safe_timeout(seconds, 0.0, allow_zero=True)
            sock_t = _safe_timeout(sock_timeout, 2.0)
            end = time.monotonic() + dur
            try:
                while time.monotonic() < end:
                    ev = self._recv_until(end, sock_t)
                    if ev is not None and on_event and "method" in ev:
                        on_event(ev)
            finally:
                try:
                    self.ws.settimeout(self.timeout)
                except Exception:
                    pass

    def close(self):
        self.closed = True
        try:
            sock = getattr(self.ws, "sock", None)
            if sock is not None:
                import socket
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        except Exception:  # noqa: BLE001
            pass
        try:
            self.ws.close()
        except Exception:  # noqa: BLE001
            pass


def _close_response(resp) -> None:
    fn = getattr(resp, "close", None)
    if callable(fn):
        try:
            fn()
        except Exception:
            pass


def http_json(url: str, timeout: float = 5.0):
    from urllib.parse import urlsplit
    host = (urlsplit(url).hostname or "").lower()
    if host in ("127.0.0.1", "localhost", "::1") and getattr(requests.get, "__module__", "") == "requests.api":
        with requests.Session() as sess:
            sess.trust_env = False
            resp = sess.get(url, timeout=timeout)
            try:
                resp.raise_for_status()
                return resp.json()
            finally:
                _close_response(resp)
    resp = requests.get(url, timeout=timeout)
    try:
        resp.raise_for_status()
        return resp.json()
    finally:
        _close_response(resp)
