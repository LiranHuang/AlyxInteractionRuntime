from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable


@dataclass(frozen=True)
class PeriodicJob:
    name: str
    interval_seconds: float
    callback: Callable[[], Any]
    enabled: bool = True


class PeriodicTaskGroup:
    """Run plugin-owned maintenance jobs without teaching AIR their semantics."""

    def __init__(
        self,
        *,
        owner: str,
        jobs: Iterable[PeriodicJob],
        audit: Callable[..., None] | None = None,
    ) -> None:
        self._owner = str(owner or '').strip() or 'plugin'
        self._jobs = tuple(job for job in jobs if job.enabled)
        self._audit = audit
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> dict[str, Any]:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self.status(outcome='already_running')
            self._stop.clear()
            self._wake.clear()
            self._thread = threading.Thread(
                target=self._run,
                name=f'{self._owner}-maintenance',
                daemon=True,
            )
            self._thread.start()
            return self.status(outcome='started')

    def stop(self, *, timeout_seconds: float = 5.0) -> dict[str, Any]:
        with self._lock:
            thread = self._thread
            if thread is None or not thread.is_alive():
                self._thread = None
                return self.status(outcome='not_running')
            self._stop.set()
            self._wake.set()
        thread.join(max(0.1, float(timeout_seconds)))
        with self._lock:
            if thread.is_alive():
                raise RuntimeError(f'{self._owner}_maintenance_stop_timeout')
            self._thread = None
            return self.status(outcome='stopped')

    def status(self, *, outcome: str = '') -> dict[str, Any]:
        thread = self._thread
        result = {
            'alive': bool(thread is not None and thread.is_alive()),
            'jobs': [job.name for job in self._jobs],
        }
        if outcome:
            result['outcome'] = outcome
        return result

    def _emit(self, event: str, **payload: Any) -> None:
        if self._audit is None:
            return
        self._audit(event, owner=self._owner, **payload)

    def _run(self) -> None:
        due = {job.name: 0.0 for job in self._jobs}
        self._emit('plugin_maintenance_started', jobs=list(due))
        try:
            while not self._stop.is_set():
                now = time.monotonic()
                for job in self._jobs:
                    if self._stop.is_set() or now < due[job.name]:
                        continue
                    try:
                        result = job.callback()
                    except Exception as exc:
                        self._emit(
                            'plugin_maintenance_job_failed',
                            job=job.name,
                            error_type=exc.__class__.__name__,
                            error_message=str(exc)[:240],
                        )
                    else:
                        self._emit(
                            'plugin_maintenance_job_finished',
                            job=job.name,
                            result_type=type(result).__name__,
                        )
                    due[job.name] = time.monotonic() + max(0.1, float(job.interval_seconds))
                if self._stop.is_set():
                    break
                wait_seconds = min(
                    (max(0.05, value - time.monotonic()) for value in due.values()),
                    default=1.0,
                )
                self._wake.wait(wait_seconds)
                self._wake.clear()
        finally:
            self._emit('plugin_maintenance_stopped')
