#!/usr/bin/env python3
from __future__ import annotations

from scripts import qqma_recharge_tool as tool


def test_missing_identity_falls_back_to_latest_active_dispatch_candidate() -> None:
    original = tool._active_dispatch_candidates
    try:
        tool._active_dispatch_candidates = lambda: [
            {'task_id': 'qqma-recharge-NEWER', 'source_order_id': 'NEWER', 'mtime': 20.0},
            {'task_id': 'qqma-recharge-OLDER', 'source_order_id': 'OLDER', 'mtime': 10.0},
        ]
        order_id, task_id = tool._resolve_order_and_task_id({})
    finally:
        tool._active_dispatch_candidates = original
    assert order_id == 'NEWER'
    assert task_id == 'qqma-recharge-NEWER'


if __name__ == '__main__':
    test_missing_identity_falls_back_to_latest_active_dispatch_candidate()
    print('ok')
