from __future__ import annotations

import threading
from typing import Any

from qq_agent_service.app import arsenal_catalog, arsenal_catalog_sync
from qq_agent_service.app.audit_logger import audit

TICK_SECONDS = 5 * 60
_LOCK = threading.RLock()
_STOP = threading.Event()
_THREAD: threading.Thread | None = None


def _record_sweep(result: dict[str, Any], *, source: str) -> None:
    if not isinstance(result, dict):
        return
    if bool(result.get('changed')):
        audit(
            'arsenal_catalog_auto_sweep_changed',
            source=source,
            expired_skus=list(result.get('expired_skus') or []),
            removed_front_product_skus=list(result.get('removed_front_product_skus') or []),
            removed_front_series_keys=list(result.get('removed_front_series_keys') or []),
            shop_front_entry_count=int(result.get('shop_front_entry_count') or 0),
        )


def _loop() -> None:
    audit('arsenal_catalog_scheduler_started', tick_seconds=TICK_SECONDS)
    while not _STOP.is_set():
        try:
            result = arsenal_catalog.sweep_expired_products(force=True)
            _record_sweep(result, source='scheduler_tick')
        except Exception as exc:
            audit(
                'arsenal_catalog_scheduler_tick_failed',
                error_type=exc.__class__.__name__,
                error_message=str(exc)[:240],
            )
        try:
            sync_result = arsenal_catalog_sync.run_scan_and_update(force=False)
            if isinstance(sync_result, dict) and sync_result.get('submitted'):
                audit(
                    'arsenal_catalog_scan_sync_scheduled',
                    run_id=str(sync_result.get('run_id') or ''),
                    scanned_count=int(sync_result.get('scanned_count') or 0),
                    selected_count=int(sync_result.get('selected_count') or 0),
                    shop_front_entry_count=int(sync_result.get('shop_front_entry_count') or 0),
                    sent_notice_count=int(sync_result.get('sent_notice_count') or 0),
                )
        except Exception as exc:
            audit(
                'arsenal_catalog_scan_sync_tick_failed',
                error_type=exc.__class__.__name__,
                error_message=str(exc)[:240],
            )
        if _STOP.wait(TICK_SECONDS):
            break
    audit('arsenal_catalog_scheduler_stopped')


def start() -> None:
    global _THREAD
    with _LOCK:
        if _THREAD and _THREAD.is_alive():
            return
        try:
            result = arsenal_catalog.sweep_expired_products(force=True)
            _record_sweep(result, source='startup_sweep')
        except Exception as exc:
            audit(
                'arsenal_catalog_startup_sweep_failed',
                error_type=exc.__class__.__name__,
                error_message=str(exc)[:240],
            )
        _STOP.clear()
        _THREAD = threading.Thread(target=_loop, name='arsenal-catalog-scheduler', daemon=True)
        _THREAD.start()


def stop() -> None:
    _STOP.set()
