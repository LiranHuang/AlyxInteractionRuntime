"""Generic atomic JSON document storage primitives for AIR and plugins."""

from __future__ import annotations

import fcntl
import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


class UserProfileStorageError(RuntimeError):
    pass


class UserProfileDocumentLock:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = (self.path.parent / f'.{self.path.name}.lock').open('a+', encoding='utf-8')
        fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally:
            self._fh.close()


def read_json_object(path: Path, *, missing_ok: bool = False) -> dict[str, Any]:
    path = Path(path)
    if not path.exists():
        if missing_ok:
            return {}
        raise UserProfileStorageError(f'user profile file missing: {path}')
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        logger.error('user_profile_json_read_failed path=%s error=%s', path, exc)
        raise UserProfileStorageError(f'user profile file unreadable: {path}') from exc
    if not isinstance(data, dict):
        logger.error('user_profile_json_invalid_root path=%s type=%s', path, type(data).__name__)
        raise UserProfileStorageError(f'user profile root must be an object: {path}')
    return data


def atomic_write_json_object(path: Path, data: dict[str, Any]) -> None:
    path = Path(path)
    if not isinstance(data, dict):
        raise UserProfileStorageError('user profile root must be an object')
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode='w',
            encoding='utf-8',
            dir=path.parent,
            prefix=f'.{path.name}.',
            suffix='.tmp',
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        tmp_path = None
        if os.name != 'nt':
            dir_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def write_json_object_locked(path: Path, data: dict[str, Any]) -> None:
    with UserProfileDocumentLock(path):
        atomic_write_json_object(path, data)
