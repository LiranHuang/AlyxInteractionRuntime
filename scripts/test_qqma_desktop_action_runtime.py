from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from alyx_interaction_runtime.app import qqma_desktop_action_runtime as runtime
from plugins.arsenal import arsenal_catalog_update_runner as arsenal_runner
from plugins.arsenal import qqma_recharge_login_worker as login_worker


def _paths(root: Path) -> dict[str, Path]:
    task_root = root / "run"
    return {
        "task_root": task_root,
        "page_fact": task_root / "page_fact.json",
        "command": task_root / "command.json",
        "store_action_result": task_root / "store_action_result.json",
    }


def _prime_capture(paths: dict[str, Path]) -> tuple[Path, Path]:
    screenshot = paths["task_root"] / "store_scans" / "frame.png"
    screenshot.parent.mkdir(parents=True, exist_ok=True)
    screenshot.write_bytes(b"frame")
    grid = screenshot.with_name("frame_qqma_grid.json")
    grid.write_text("{}", encoding="utf-8")
    runtime.persist_current_capture(paths, {"page_type": "shop_page", "screenshot_path": str(screenshot), "window_rect": [1, 2, 300, 200]})
    return screenshot, grid


def test_load_persist_and_current_grid_are_capture_bound(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    screenshot, grid = _prime_capture(paths)

    assert runtime.load_current_capture(paths)["screenshot_path"] == str(screenshot)
    assert runtime.current_capture_grid_path(paths) == grid
    outside = tmp_path / "outside.png"
    runtime.persist_current_capture(paths, {"screenshot_path": str(outside)})
    assert runtime.current_capture_grid_path(paths) is None


def test_native_windows_paths_are_absolute_without_broker_tokens(tmp_path: Path) -> None:
    grid = tmp_path / 'artifacts' / 'arsenal_catalog_update_runs' / 'run' / 'store_scans' / 'frame_qqma_grid.json'

    assert login_worker._windows_path(grid) == str(grid.resolve())
    assert not login_worker._windows_path(grid).startswith('@artifact:')
    assert login_worker._local_artifact_path(str(grid.resolve())) == grid.resolve()


def test_native_windows_login_executes_configured_python_directly(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    native_python = tmp_path / '.venv-native' / 'Scripts' / 'python.exe'
    native_python.parent.mkdir(parents=True)
    native_python.write_bytes(b'python')
    login_script = tmp_path / 'scripts' / 'steam_wotb_login_once.py'
    login_script.parent.mkdir(parents=True)
    login_script.write_text('', encoding='utf-8')
    timing = tmp_path / 'timing.json'
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout='', stderr=''))
    monkeypatch.setattr(login_worker.os, 'name', 'nt')
    monkeypatch.setattr(login_worker, 'WINDOWS_RUNNER_PYTHON', native_python)
    monkeypatch.setattr(login_worker, 'WINDOWS_LOGIN_SCRIPT_PATH', login_script)
    monkeypatch.setattr(login_worker, 'WINDOWS_RUNTIME_ROOT', tmp_path)
    monkeypatch.setattr(login_worker.subprocess, 'run', run)

    result = login_worker._run_windows_login(
        username='user', password='secret', timing_path=timing,
        wait_launch_seconds=10, launch_game=False,
    )

    assert result.returncode == 0
    arguments = run.call_args.args[0]
    assert arguments[:2] == [str(native_python), str(login_script)]
    assert run.call_args.kwargs['cwd'] == str(tmp_path)
    assert run.call_args.kwargs['input'] == 'user\nsecret\n'
    assert 'windows_runner_host' not in ' '.join(arguments)


def test_prepare_command_binds_only_current_grid_and_backend_routing(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    _, grid = _prime_capture(paths)

    command = runtime.prepare_command(
        "coordinate_click",
        {"page_type": "shop_page", "grid_cell": "R04C06:2", "reason": "visible card control"},
        paths,
        source="arsenal_catalog_action",
        backend_decision={"target_type": "product_card", "source_category": "hot", "grid_cell": "R99C99"},
    )

    decision = command["agent_decision"]
    assert decision["grid_cell"] == "R04C06:2"
    assert Path(str(decision["grid_json"]).replace("\\", "/")).name == grid.name
    assert decision["window_rect"] == [1, 2, 300, 200]
    assert decision["target_type"] == "product_card"
    assert decision["source_category"] == "hot"
    assert command["backend_routing"] == {"target_type": "product_card", "source_category": "hot"}

    with pytest.raises(ValueError, match="fields owned by another action"):
        runtime.prepare_command(
            "coordinate_click",
            {"page_type": "shop_page", "grid_cell": "R04C06", "grid_json": str(grid), "reason": "attempt override"},
            paths,
            source="arsenal_catalog_action",
        )


def test_coordinate_scroll_uses_current_grid_and_preserves_default_scroll(tmp_path: Path) -> None:
    from scripts import steam_wotb_store_page_runner as windows
    paths = _paths(tmp_path)
    _, grid = _prime_capture(paths)
    grid.write_text(json.dumps({'cells': [{'id': 'R08C02', 'center': [40, 90]}]}), encoding='utf-8')
    command = runtime.prepare_command('scroll_store', {
        'page_type': 'shop_page', 'grid_cell': 'R08C02', 'wheel_delta': -240,
        'reason': 'reveal the off-screen category in the left rail',
    }, paths, source='arsenal_catalog_action')
    decision = command['agent_decision']
    assert decision['wheel_delta'] == -240
    assert decision['grid_cell'] == 'R08C02'
    assert windows.decision_relative_point(decision) == [40, 90]
    plain = runtime.prepare_command('scroll_store', {
        'page_type': 'shop_page', 'wheel_delta': -1800, 'reason': 'scan products',
    }, paths, source='arsenal_catalog_action')
    assert 'grid_cell' not in plain['agent_decision']
    assert 'grid_json' not in plain['agent_decision']
    invalid = windows.build_store_page_action(
        {'task_type': 'arsenal_catalog_update_dispatch'},
        {'action': 'scroll_store', 'agent_decision': {**decision, 'grid_cell': 'R99C99'}},
        {'page_type': 'shop_page', 'image_path': str(paths['task_root'] / 'store_scans/frame.png')},
        execute=False,
    )
    assert 'scroll_store grid_cell is absent from the current grid' in invalid.blockers
    assert invalid.relative_point is None
    grid.unlink()
    with pytest.raises(ValueError, match='current capture grid'):
        runtime.prepare_command('scroll_store', {
            'page_type': 'shop_page', 'grid_cell': 'R08C02', 'wheel_delta': -240, 'reason': 'rail',
        }, paths, source='arsenal_catalog_action')


def test_prepare_command_supports_logout_and_precise_payment_scroll(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    _prime_capture(paths)

    logout = runtime.prepare_command(
        "logout_account",
        {"page_type": "garage_page", "reason": "logout from verified garage"},
        paths,
        source="recharge_action",
    )
    payment = runtime.prepare_command(
        "scroll_store",
        {"page_type": "payment_page", "wheel_delta": 240, "precise_scroll": True, "reason": "reveal authorization"},
        paths,
        source="recharge_action",
    )

    assert logout["action"] == "logout_account"
    assert logout["agent_decision"]["window_rect"] == [1, 2, 300, 200]
    assert payment["agent_decision"]["precise_scroll"] is True
    assert payment["agent_decision"]["wheel_delta"] == 240


def test_execute_step_uses_only_fresh_result_then_persists_one_grid_capture(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    screenshot, _ = _prime_capture(paths)
    paths["store_action_result"].write_text(json.dumps({"stale": True}), encoding="utf-8")
    commands: list[dict] = []
    observed = {"page_type": "shop_page", "screenshot_path": str(screenshot)}

    def execute(_paths: dict[str, Path], command_path: Path) -> SimpleNamespace:
        commands.append(json.loads(command_path.read_text(encoding="utf-8")))
        return SimpleNamespace(returncode=1, stdout='{"fresh": true}', stderr="")

    step = runtime.execute_step(
        paths,
        {"action": "scroll_store", "agent_decision": {"wheel_delta": -1800}},
        execute=execute,
        observe=lambda _paths: observed,
        build_grid=lambda value: {"ok": True, "grid_json": f"{value}.json", "overlay_image": f"{value}.grid.png"},
    )

    assert commands and step["process"].returncode == 1
    assert step["action_result"] == {"fresh": True}
    assert step["capture"]["visual_grid"]["ok"] is True
    assert runtime.load_current_capture(paths)["screenshot_path"] == str(screenshot)
    assert step["interruption"] is None
    assert set(step["timings"]) == {"windows_store_action_ms", "post_action_capture_ms", "grid_build_ms", "total_ms"}


def test_uncertain_receipt_is_not_replaced_by_late_host_success(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    screenshot, _ = _prime_capture(paths)
    uncertain = {'ok': False, 'executed': False, 'status': 'store_page_action_execution_unknown'}
    calls = []

    def execute(_paths, _command):
        calls.append('execute')
        paths['store_action_result'].write_text(json.dumps({'ok': True, 'executed': True}), encoding='utf-8')
        return SimpleNamespace(returncode=1, stdout=json.dumps(uncertain), stderr='')

    step = runtime.execute_step(paths, {'action': 'coordinate_click'}, execute=execute,
                                observe=lambda _paths: {'screenshot_path': str(screenshot)},
                                build_grid=lambda _path: {'ok': True})
    assert calls == ['execute']
    assert step['action_result'] == uncertain
    assert step['capture']['visual_grid']['ok'] is True


def test_execute_step_waits_without_windows_action_and_stops_at_checkpoint(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    screenshot, _ = _prime_capture(paths)
    calls: list[str] = []
    waiting = runtime.execute_step(
        paths,
        {"action": "waiting", "agent_decision": {}},
        execute=lambda *_args: calls.append("execute"),
        observe=lambda _paths: calls.append("observe") or {"screenshot_path": str(screenshot)},
        build_grid=lambda _value: {"ok": True},
    )
    assert calls == ["observe"]
    assert waiting["process"] is None

    calls.clear()
    interrupted = runtime.execute_step(
        paths,
        {"action": "scroll_store", "agent_decision": {}},
        execute=lambda *_args: calls.append("execute") or SimpleNamespace(returncode=0, stdout="", stderr=""),
        observe=lambda _paths: calls.append("observe") or {},
        build_grid=lambda _value: {"ok": True},
        checkpoint=lambda stage, _proc: {"terminal": True} if stage == "after_windows_action" else None,
    )
    assert calls == ["execute"]
    assert interrupted["interruption"] == {"terminal": True}
    assert interrupted["capture"] == {}


def test_execute_step_preserves_capture_grid_failure_without_stale_success(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    step = runtime.execute_step(
        paths,
        {"action": "waiting", "agent_decision": {}},
        execute=lambda *_args: pytest.fail("waiting must not execute Windows action"),
        observe=lambda _paths: {"page_type": "shop_page", "ok": False},
        build_grid=lambda _value: pytest.fail("missing screenshot must not build a grid"),
    )

    assert step["action_result"] == {}
    assert step["capture"]["ok"] is False
    assert step["capture"]["visual_grid"] == {"ok": False, "blockers": ["capture_screenshot_missing"]}


def test_execute_step_retries_only_capture_grid_without_replaying_action(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    first = paths["task_root"] / "store_scans" / "partial.png"
    second = paths["task_root"] / "store_scans" / "complete.png"
    first.parent.mkdir(parents=True, exist_ok=True)
    first.write_bytes(b"partial")
    second.write_bytes(b"complete")
    execute_calls: list[str] = []
    observe_calls: list[str] = []
    grid_calls: list[str] = []

    def observe(_paths: dict[str, Path]) -> dict[str, str]:
        observe_calls.append("observe")
        return {"screenshot_path": str(first if len(observe_calls) == 1 else second)}

    def build_grid(screenshot: str) -> dict[str, object]:
        grid_calls.append(screenshot)
        if screenshot == str(first):
            return {"ok": False, "blockers": ["OSError: unrecognized data stream contents"]}
        return {"ok": True, "grid_json": f"{screenshot}.json"}

    step = runtime.execute_step(
        paths,
        {"action": "coordinate_click", "agent_decision": {}},
        execute=lambda *_args: execute_calls.append("execute") or SimpleNamespace(
            returncode=0, stdout='{"executed": true}', stderr="",
        ),
        observe=observe,
        build_grid=build_grid,
    )

    assert execute_calls == ["execute"]
    assert observe_calls == ["observe", "observe"]
    assert grid_calls == [str(first), str(second)]
    assert step["capture"]["screenshot_path"] == str(second)
    assert step["capture"]["visual_grid"]["ok"] is True
    assert runtime.load_current_capture(paths)["screenshot_path"] == str(second)


def test_arsenal_rejects_a_fresh_empty_worker_result_even_with_a_capture(tmp_path: Path) -> None:
    root = tmp_path / "arsenal"
    with patch.object(arsenal_runner, "RUN_ARTIFACT_ROOT", root):
        paths = arsenal_runner.artifact_paths("empty-worker-result")
        screenshot, _ = _prime_capture(paths)

        def execute(current_paths: dict[str, Path], _command_path: Path) -> SimpleNamespace:
            current_paths["store_action_result"].write_text("{}", encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with (
            patch.object(arsenal_runner, "_run_windows_store_page_action", execute),
            patch.object(arsenal_runner, "_capture_after_runner_action", return_value={"page_type": "garage_page", "screenshot_path": str(screenshot)}),
            patch.object(arsenal_runner, "_visual_grid_for_screenshot", return_value={"ok": True, "grid_json": str(screenshot.with_suffix(".json"))}),
            patch.object(arsenal_runner, "bridge_for_capture", return_value={"images": []}),
        ):
            result = arsenal_runner.run_catalog_action("coordinate_click", {
                "run_id": "empty-worker-result",
                "page_type": "garage_page",
                "grid_cell": "R01C01",
                "reason": "visible exit control",
                "target_type": "page_exit",
            })

    assert result["ok"] is False
    assert result["status"] == "store_page_action_execution_unknown"
    assert result["executed"] is False


def test_arsenal_waiting_rejects_a_capture_without_a_grid(tmp_path: Path) -> None:
    with patch.object(arsenal_runner, "RUN_ARTIFACT_ROOT", tmp_path / "arsenal"), patch.object(
        arsenal_runner, "_capture_after_runner_action", return_value={"page_type": "shop_page"},
    ), patch.object(arsenal_runner, "bridge_for_capture", return_value={"images": []}):
        result = arsenal_runner.run_catalog_action("waiting", {
            "run_id": "waiting-no-grid",
            "page_type": "shop_page",
            "reason": "refresh current frame",
        })

    assert result["ok"] is False
    assert result["status"] == "capture_grid_unavailable"
    assert result["executed"] is False
