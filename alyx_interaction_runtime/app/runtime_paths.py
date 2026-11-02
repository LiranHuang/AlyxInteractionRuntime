"""Canonical filesystem roots for one AIR instance.

This module has no imports from the runtime configuration layer so early
account/config bootstrap code can resolve storage without dependency cycles.
Production Compose supplies every writable root explicitly.
"""
from __future__ import annotations

import os
from pathlib import Path


SERVICE_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = SERVICE_ROOT.parent


def storage_root(environment_name: str, development_relative: str) -> Path:
    configured = str(os.getenv(environment_name) or '').strip()
    candidate = Path(configured).expanduser() if configured else PROJECT_ROOT / development_relative
    return candidate.resolve()


def state_root() -> Path:
    return storage_root('ALYX_STATE_ROOT', 'alyx_interaction_runtime/state')


def hot_state_root() -> Path:
    return storage_root('ALYX_HOT_STATE_ROOT', 'alyx_interaction_runtime/state/hot')


def service_log_root() -> Path:
    return storage_root('ALYX_SERVICE_LOG_ROOT', 'alyx_interaction_runtime/logs')


def audit_root() -> Path:
    return storage_root('ALYX_AUDIT_ROOT', 'alyx_interaction_runtime/logs/audit')


def artifact_root() -> Path:
    return storage_root('ALYX_ARTIFACT_ROOT', 'artifacts')


def windows_runtime_root() -> Path:
    return storage_root('ALYX_WINDOWS_RUNTIME_ROOT', 'host-runtime')


def runner_request_root() -> Path:
    return storage_root('ALYX_RUNNER_REQUEST_ROOT', 'host-runner/requests')


def qqbot_config_path() -> Path | None:
    """Resolve the sole explicit QQBot configuration override."""
    configured = str(os.getenv('ALYX_QQBOT_CONFIG_PATH') or '').strip()
    return Path(configured).expanduser().resolve() if configured else None
