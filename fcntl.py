"""Small Windows compatibility shim for modules that use ``fcntl.flock``.

Linux imports the built-in ``fcntl`` module before this file. Windows has no
``fcntl`` module, so AlyxInteractionRuntime's Windows runtime uses this advisory byte lock.
"""

from __future__ import annotations

import errno
import os

LOCK_SH = 1
LOCK_EX = 2
LOCK_NB = 4
LOCK_UN = 8


def flock(fd: int, operation: int) -> None:
    try:
        import msvcrt
    except ImportError:
        return

    mode = operation & ~LOCK_NB
    lock_mode = msvcrt.LK_NBLCK if operation & LOCK_NB else msvcrt.LK_LOCK
    if mode == LOCK_UN:
        lock_mode = msvcrt.LK_UNLCK
    if mode not in {LOCK_SH, LOCK_EX, LOCK_UN}:
        return

    current = os.lseek(fd, 0, os.SEEK_CUR)
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, lock_mode, 1)
        except OSError as exc:
            if operation & LOCK_NB and exc.errno in {errno.EACCES, errno.EDEADLK}:
                raise BlockingIOError(errno.EWOULDBLOCK, 'lock unavailable') from exc
            raise
    finally:
        os.lseek(fd, current, os.SEEK_SET)
