#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import main


def test_system_poll_uses_idle_interval_for_empty_success() -> None:
    assert main._system_poll_wait_seconds({'ok': True, 'polled': 0, 'handled': 0}, active_seconds=15, idle_seconds=60) == 60


def test_system_poll_uses_active_interval_when_work_found() -> None:
    assert main._system_poll_wait_seconds({'ok': True, 'polled': 1, 'handled': 0}, active_seconds=15, idle_seconds=60) == 15
    assert main._system_poll_wait_seconds({'ok': True, 'polled': 0, 'handled': 1}, active_seconds=15, idle_seconds=60) == 15


def test_system_poll_uses_idle_interval_on_failure() -> None:
    assert main._system_poll_wait_seconds({'ok': False, 'polled': 0, 'handled': 0}, active_seconds=15, idle_seconds=60) == 60


if __name__ == '__main__':
    test_system_poll_uses_idle_interval_for_empty_success()
    test_system_poll_uses_active_interval_when_work_found()
    test_system_poll_uses_idle_interval_on_failure()
    print('OK: system poll backoff verified')
