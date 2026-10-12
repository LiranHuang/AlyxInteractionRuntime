from __future__ import annotations

from typing import Any

from qq_agent_service.app import arsenal_catalog_update_runner


TASK_TYPE = arsenal_catalog_update_runner.TASK_TYPE
TARGET_CATEGORIES = arsenal_catalog_update_runner.TARGET_CATEGORIES
TARGET_CATEGORY_LABELS = arsenal_catalog_update_runner.TARGET_CATEGORY_LABELS
DEFAULT_OPERATOR_USER_ID = arsenal_catalog_update_runner.DEFAULT_OPERATOR_USER_ID
DEFAULT_SERVER = arsenal_catalog_update_runner.DEFAULT_SERVER


def build_dispatch(
    *,
    run_id: str,
    email: str,
    password: str,
    operator_user_id: str = DEFAULT_OPERATOR_USER_ID,
    server: str = DEFAULT_SERVER,
) -> dict[str, Any]:
    return arsenal_catalog_update_runner.build_dispatch(
        run_id=run_id,
        email=email,
        password=password,
        operator_user_id=operator_user_id,
        server=server,
    )


def start_catalog_update(
    *,
    run_id: str | None = None,
    operator_user_id: str = DEFAULT_OPERATOR_USER_ID,
    server: str = DEFAULT_SERVER,
    email: str | None = None,
    password: str | None = None,
    wait_launch_seconds: int = 90,
) -> dict[str, Any]:
    return arsenal_catalog_update_runner.start_catalog_update(
        run_id=run_id,
        operator_user_id=operator_user_id,
        server=server,
        email=email,
        password=password,
        wait_launch_seconds=wait_launch_seconds,
    )


def active_catalog_run_id() -> str:
    return arsenal_catalog_update_runner.active_run_id()


def catalog_run_finalized(run_id: str) -> bool:
    return arsenal_catalog_update_runner.catalog_run_finalized(run_id)


def successful_catalog_run_for_beijing_date(
    date_key: str,
    *,
    not_before_hour: int = 0,
    not_before_minute: int = 0,
) -> str:
    return arsenal_catalog_update_runner.successful_catalog_run_for_beijing_date(
        date_key,
        not_before_hour=not_before_hour,
        not_before_minute=not_before_minute,
    )
