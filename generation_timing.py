"""Independent queue budget and generation task timing."""
from __future__ import annotations
import math
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

class QueueSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    queue_timeout: int = Field(default=3600, ge=0, le=86400)
    max_concurrency: int | None = Field(default=None, ge=1, le=32)

    @field_validator("queue_timeout", "max_concurrency", mode="before")
    @classmethod
    def _reject_bool(cls, v):
        if isinstance(v, bool):
            raise ValueError("value must be an integer, not bool")
        return v

class QueuePolicy:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.RLock()
        self.value = self._load_initial()

    def _load_initial(self) -> QueueSettings:
        if not self.path.exists():
            return QueueSettings()
        try:
            return QueueSettings.model_validate_json(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, ValidationError):
            backup = self.path.with_suffix(self.path.suffix + ".corrupt")
            try:
                if backup.exists():
                    backup = self.path.with_suffix(
                        self.path.suffix + f".corrupt-{int(time.time())}")
                shutil.copy2(self.path, backup)
            except OSError:
                pass
            return QueueSettings()

    def settings(self):
        with self.lock:
            return self.value.model_dump()

    def save(self, value):
        with self.lock:
            value = QueueSettings.model_validate(value)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".queue-", dir=self.path.parent)
            f_obj = None
            try:
                f_obj = os.fdopen(fd, "w", encoding="utf-8")
                with f_obj:
                    f_obj.write(value.model_dump_json(exclude_none=True))
                    f_obj.flush()
                    os.fsync(f_obj.fileno())
                for _attempt in range(5):
                    try:
                        os.replace(tmp, self.path)
                        break
                    except PermissionError:
                        if os.name != "nt" or _attempt == 4:
                            raise
                        time.sleep(0.02 * (_attempt + 1))
                self.value = value.model_copy(deep=True)
            except Exception:
                if f_obj is None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                raise
            finally:
                try:
                    if os.path.exists(tmp):
                        os.unlink(tmp)
                except OSError:
                    pass

class TaskTiming:
    """Store queue, generation and total durations with consistent meanings."""
    def __init__(self, store, task_id):
        self.store, self.task_id = store, task_id
        self.created = time.monotonic()
        self.queue_elapsed = 0.0
        self.started = False
        self._lock = threading.RLock()
        self._finished = False

    def _update(self, **kw):
        with self._lock:
            if self._finished:
                return None
            updater = getattr(self.store, "update_task_if_active", None)
            if callable(updater):
                return updater(self.task_id, **kw)
            return self.store.update_task(self.task_id, **kw)

    def queued(self, seconds):
        if isinstance(seconds, bool):
            return
        try:
            sec = float(seconds)
        except (TypeError, ValueError, OverflowError):
            return
        if not math.isfinite(sec):
            return
        sec = max(0.0, sec)
        with self._lock:
            if self._finished:
                return
            self.queue_elapsed = sec
            self._update(queue_elapsed=round(sec, 1))

    def acquired(self):
        with self._lock:
            if self._finished:
                return
            res = self._update(status="processing", started_at=time.time())
            if res is not None:
                self.started = True

    def account(self, aid, attempt):
        self._update(account=aid, attempt=attempt)

    def error(self, message):
        self._update(last_error=str(message or "")[:500])

    def finish(self):
        with self._lock:
            self._finished = True
            total = max(0.0, time.monotonic() - self.created)
            q = min(max(0.0, self.queue_elapsed), total)
            return {"elapsed": round(max(0.0, total - q), 1) if self.started else 0.0,
                    "queue_elapsed": round(q, 1), "total_elapsed": round(total, 1)}
