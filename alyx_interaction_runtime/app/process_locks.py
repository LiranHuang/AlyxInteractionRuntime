"""Process-lifetime advisory locks for local, shared state files.

Lock files must never be unlinked while any AIR process may use them. All
writers sharing a state file must use the same lock protocol.
"""
from __future__ import annotations

import errno
import importlib.machinery
import importlib.util
import os
import sysconfig
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any


def _native_fcntl():
    spec = importlib.machinery.BuiltinImporter.find_spec('fcntl')
    if spec is None:
        directory = sysconfig.get_config_var('DESTSHARED')
        spec = importlib.machinery.PathFinder.find_spec('fcntl', [directory] if directory else [])
    if spec is None or not (spec.loader is importlib.machinery.BuiltinImporter or isinstance(spec.loader, importlib.machinery.ExtensionFileLoader)):
        raise RuntimeError('native fcntl lock unavailable')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def try_file_lock(path: Path) -> Any | None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open('a+b')
    try:
        os.set_inheritable(handle.fileno(), False)
        if os.name == 'nt':
            import msvcrt
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b'0')
                handle.flush()
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EDEADLK, errno.EAGAIN):
                    raise
                handle.close()
                return None
        elif os.name == 'posix':
            fcntl = _native_fcntl()
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                handle.close()
                return None
        else:
            raise RuntimeError('unsupported process lock platform')
        return handle
    except BaseException:
        handle.close()
        raise


def unlock_file(handle: Any) -> None:
    try:
        if os.name == 'nt':
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            _native_fcntl().flock(handle.fileno(), _native_fcntl().LOCK_UN)
    finally:
        handle.close()


class StateLock:
    """Reentrant thread and process serialization for one state owner."""
    def __init__(self):
        self._lock = threading.RLock()
        self._local = threading.local()
        self._pid = os.getpid()

    @contextmanager
    def hold(self, path: Path):
        if os.getpid() != self._pid:
            raise RuntimeError('state lock cannot operate after fork')
        with self._lock:
            depth = getattr(self._local, 'depth', 0)
            if depth:
                if self._local.path != path:
                    raise RuntimeError('nested state lock path mismatch')
                self._local.depth = depth + 1
                try:
                    yield
                finally:
                    self._local.depth = depth
                return
            deadline = time.monotonic() + 60
            handle = try_file_lock(path)
            while handle is None:
                if time.monotonic() >= deadline:
                    raise TimeoutError('state lock timed out')
                time.sleep(0.05)
                handle = try_file_lock(path)
            self._local.depth, self._local.path = 1, path
            try:
                yield
            finally:
                self._local.depth = 0
                unlock_file(handle)
