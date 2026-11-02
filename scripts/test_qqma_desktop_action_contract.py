from __future__ import annotations

import pytest

from alyx_interaction_runtime.app.qqma_desktop_action_contract import (
    COMMON_ACTIONS,
    SCHEMA_VERSION,
    execute_common_action,
    normalize_action,
)


def test_common_actions_share_schema_and_bounded_wait():
    assert COMMON_ACTIONS == ("waiting", "coordinate_click", "scroll_store")
    waiting = normalize_action("waiting", {"wait_seconds": 999})
    assert waiting["schema_version"] == SCHEMA_VERSION
    assert waiting["wait_seconds"] == 5
    assert waiting["fresh_capture"] is True


def test_coordinate_click_requires_same_frame_geometry():
    with pytest.raises(ValueError, match=r"grid_json\+grid_cell or relative_point"):
        normalize_action("coordinate_click", {})
    # Internal points may be normalized before the platform adapter binds the
    # window rect; public model payloads cannot submit relative_point.
    assert normalize_action("coordinate_click", {"relative_point": [10, 20]})['relative_point'] == [10, 20]
    normalized = normalize_action(
        "coordinate_click",
        {"relative_point": [10, 20]},
        capture={"window_rect": [1, 2, 800, 600]},
    )
    assert normalized["window_rect"] == [1, 2, 800, 600]


def test_coordinate_click_uses_backend_bound_same_frame_grid_without_caller_path():
    normalized = normalize_action(
        "coordinate_click",
        {"page_type": "shop_page", "grid_cell": "R03C02"},
        capture={"grid_json": "/backend/latest-grid.json"},
    )
    assert normalized["grid_json"] == "/backend/latest-grid.json"
    assert normalized["grid_cell"] == "R03C02"


def test_coordinate_click_without_bound_grid_fails_safely():
    with pytest.raises(ValueError, match=r"grid_json\+grid_cell or relative_point"):
        normalize_action("coordinate_click", {"page_type": "shop_page", "grid_cell": "R03C02"})


def test_shared_executor_normalizes_success_and_error_without_live_runner():
    success = execute_common_action(
        "scroll_store", {"wheel_delta": -3}, lambda payload: {"status": "executed", "delta": payload["wheel_delta"]}
    )
    assert success["ok"] is True
    assert success["action"] == "scroll_store"
    assert success["schema_version"] == SCHEMA_VERSION
    error = execute_common_action("waiting", {}, lambda _payload: (_ for _ in ()).throw(RuntimeError("mocked")))
    assert error["ok"] is False
    assert error["error"] == "mocked"
    assert error["action"] == "waiting"
