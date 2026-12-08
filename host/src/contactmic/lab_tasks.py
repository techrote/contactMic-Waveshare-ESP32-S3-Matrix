"""One bounded background owner for local acquisition, analysis and exports.

Cancellation joins cleanup before another job starts. Only a latest progress
snapshot and eight historical receipts are retained; there is no job backlog.
"""
from __future__ import annotations
from collections import deque
from copy import deepcopy
from dataclasses import dataclass, field
import threading
import time
from typing import Callable


class LabBusyError(RuntimeError):
    """The current operation still owns its resources."""


class LabCancelled(RuntimeError):
    """Cooperative cancellation at an operation boundary."""


@dataclass
class JobContext:
    generation: int
    cancel_event: threading.Event
    _publish: Callable[[int, dict], None] = field(repr=False)

    def check_cancelled(self):
        if self.cancel_event.is_set():
            raise LabCancelled("Operation cancelled; committed raw data are retained")

    def progress(self, message: str, **data):
        self._publish(self.generation, {"message": str(message)[:2048], **data})


class JobController:
    def __init__(self):
        self._lock = threading.Lock()
        self._generation = 0
        self._current = None
        self._history = deque(maxlen=8)
        self._thread = None
        self._cancel = None
        self._closed = False

    def snapshot(self):
        with self._lock:
            return deepcopy({"current": self._current, "history": list(self._history), "closed": self._closed})

    def _publish(self, generation, progress):
        with self._lock:
            if self._current is not None and self._current["id"] == generation:
                self._current["progress"] = deepcopy(progress)

    def submit(self, action: str, operation: Callable[[JobContext], dict | None]):
        def run():
            context = JobContext(ident, event, self._publish)
            status, error, result = "complete", None, None
            try:
                context.check_cancelled()
                result = operation(context)
                if event.is_set():
                    status = "cancelled"
            except LabCancelled as exc:
                status, error = "cancelled", str(exc)
            except Exception as exc:
                status, error = "failed", f"{type(exc).__name__}: {exc}"
            finally:
                with self._lock:
                    if self._current is not None and self._current["id"] == ident:
                        self._current.update(status=status, error=error, result=result, finished_unix_s=time.time())
        with self._lock:
            if self._closed:
                raise LabBusyError("The laboratory is shutting down")
            if self._current and self._current["status"] in ("running", "cancelling"):
                raise LabBusyError("Finish or cancel the active operation before starting another")
            self._generation += 1
            ident = self._generation
            if self._current is not None:
                self._history.append(self._current)
            self._cancel = event = threading.Event()
            self._current = {"id": ident, "action": action, "status": "running", "started_unix_s": time.time(),
                             "finished_unix_s": None, "progress": {"message": "Starting"}, "result": None, "error": None}
            self._thread = threading.Thread(target=run, name=f"contactmic-lab-{ident}", daemon=False)
            # close/wait cannot observe an owner that has not yet started.
            self._thread.start()
        return ident

    def cancel(self):
        with self._lock:
            if self._current is None or self._current["status"] not in ("running", "cancelling"):
                return False
            self._current["status"] = "cancelling"
            self._cancel.set()
            return True

    def wait(self, timeout=None):
        with self._lock:
            thread = self._thread
        if thread is not None:
            thread.join(timeout)
            return not thread.is_alive()
        return True

    def close(self):
        with self._lock:
            self._closed = True
        self.cancel()
        self.wait()  # Never detach a recording owner during finalization.
