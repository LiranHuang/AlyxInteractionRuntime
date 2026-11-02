from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from alyx_interaction_runtime.app import qqma_desktop_action_runtime as runtime
from plugins.arsenal import arsenal_catalog_update_runner as arsenal_runner
from plugins.arsenal import qqma_recharge_login_worker as login_worker
from scripts import windows_runner_broker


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


def test_windows_runner_paths_use_instance_tokens(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    artifact_root = tmp_path / 'artifacts'
    runtime_root = tmp_path / 'host-runtime' / 'release'
    artifact_root.mkdir(parents=True)
    runtime_root.mkdir(parents=True)
    monkeypatch.setenv('ALYX_ARTIFACT_ROOT', str(artifact_root))
    monkeypatch.setenv('ALYX_WINDOWS_RUNTIME_ROOT', str(runtime_root))
    monkeypatch.setattr(login_worker, 'WINDOWS_RUNTIME_ROOT', runtime_root)

    grid = artifact_root / 'arsenal_catalog_update_runs/run/store_scans/frame_qqma_grid.json'
    assert login_worker._windows_path(grid) == '@artifact:arsenal_catalog_update_runs/run/store_scans/frame_qqma_grid.json'
    assert login_worker._local_artifact_path('@artifact:arsenal_catalog_update_runs/run/store_scans/frame_qqma_grid.json') == grid.resolve()


def test_windows_broker_rejects_absolute_and_escaping_paths(tmp_path: Path) -> None:
    runtime_root = tmp_path / 'host-runtime'
    artifact_root = tmp_path / 'artifacts'
    runtime_root.mkdir()
    artifact_root.mkdir()

    with pytest.raises(ValueError, match='instance-scoped path token required'):
        windows_runner_broker.resolve_instance_token(
            str(tmp_path / 'outside'), runtime_root=runtime_root, artifact_root=artifact_root,
        )
    with pytest.raises(ValueError, match='escapes instance root'):
        windows_runner_broker.resolve_instance_token(
            '@artifact:../outside', runtime_root=runtime_root, artifact_root=artifact_root,
        )


def test_windows_broker_json_write_retries_transient_replace_denial(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = tmp_path / 'broker.status.json'
    original_replace = Path.replace
    replace_attempts = 0

    def replace_with_transient_denial(source: Path, target: Path) -> Path:
        nonlocal replace_attempts
        replace_attempts += 1
        if replace_attempts == 1:
            raise PermissionError('temporarily locked by a reader')
        return original_replace(source, target)

    monkeypatch.setattr(Path, 'replace', replace_with_transient_denial)
    monkeypatch.setattr(windows_runner_broker.time, 'sleep', lambda _seconds: None)

    windows_runner_broker.write_json(path, {'state': 'ready'})

    assert json.loads(path.read_text(encoding='utf-8')) == {'state': 'ready'}
    assert replace_attempts == 2
    assert not list(tmp_path.glob('*.tmp'))


def test_windows_broker_waits_for_visible_wotb_window(monkeypatch: pytest.MonkeyPatch) -> None:
    observations = [
        SimpleNamespace(returncode=0, stdout='wotblitz.exe 123 Console 1 100,000 K N/A', stderr=''),
        SimpleNamespace(returncode=0, stdout='wotblitz.exe 123 Console 1 100,000 K Running WoT Blitz', stderr=''),
    ]
    run = Mock(side_effect=observations)
    monkeypatch.setattr(windows_runner_broker.subprocess, 'run', run)
    monkeypatch.setattr(windows_runner_broker.time, 'sleep', lambda _seconds: None)

    assert windows_runner_broker._wait_for_wotb_process(timeout_seconds=10) is True
    assert run.call_count == 2
    assert run.call_args_list[0].args[0] == ['tasklist.exe', '/FI', 'IMAGENAME eq wotblitz.exe', '/V', '/NH']


def test_windows_broker_stops_existing_wotb_before_steam_launch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    started: list[str] = []
    stopped = SimpleNamespace(returncode=0, stdout='SUCCESS', stderr='')
    run = Mock(return_value=stopped)
    monkeypatch.setattr(windows_runner_broker.subprocess, 'run', run)
    monkeypatch.setattr(windows_runner_broker.os, 'startfile', started.append)
    monkeypatch.setattr(windows_runner_broker, '_wait_for_wotb_process', lambda: True)
    monkeypatch.setattr(windows_runner_broker.time, 'sleep', lambda _seconds: None)

    result = windows_runner_broker.handle({
        'request_id': 'launch-1',
        'kind': 'steam_launch',
        'arguments': ['steam://rungameid/444200'],
        'working_directory': '@runtime:.',
        'stdout_path': '@artifact:stdout.log',
        'stderr_path': '@artifact:stderr.log',
    }, runtime_root=tmp_path.resolve(), artifact_root=tmp_path.resolve())

    assert result['ok'] is True
    assert result['prelaunch_wotb_stop_returncode'] == 0
    assert result['wotb_process_observed'] is True
    assert run.call_args.args[0] == ['taskkill.exe', '/IM', 'wotblitz.exe', '/T', '/F']
    assert started == ['steam://rungameid/444200']


def test_windows_host_start_uses_the_configured_broker(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    paths.update({
        'runner_host_dir': paths['task_root'] / 'windows_runner_host',
        'runner_host_request': paths['task_root'] / 'windows_runner_host' / 'request.json',
        'runner_host_response': paths['task_root'] / 'windows_runner_host' / 'response.json',
        'runner_host_status': paths['task_root'] / 'windows_runner_host' / 'status.json',
        'runner_host_stdout': paths['task_root'] / 'windows_runner_host' / 'stdout.log',
        'runner_host_stderr': paths['task_root'] / 'windows_runner_host' / 'stderr.log',
    })
    calls: list[dict[str, object]] = []
    runtime_root = tmp_path / 'host-runtime'
    (runtime_root / 'scripts').mkdir(parents=True)
    monkeypatch.setenv('ALYX_ARTIFACT_ROOT', str(tmp_path))
    monkeypatch.setenv('ALYX_WINDOWS_RUNTIME_ROOT', str(runtime_root))
    monkeypatch.setattr(login_worker, 'WINDOWS_RUNTIME_ROOT', runtime_root)
    monkeypatch.setattr(login_worker, 'WINDOWS_RUNNER_HOST_PATH', runtime_root / 'scripts' / 'steam_wotb_windows_runner_host.py')
    monkeypatch.setenv(login_worker.RUNNER_REQUEST_ROOT_ENV, str(tmp_path / 'requests'))
    monkeypatch.setattr(login_worker, '_request_windows_process_start', lambda **kwargs: calls.append(kwargs) or {'ok': True})
    checks = iter([False, True])
    monkeypatch.setattr(login_worker, '_runner_host_is_ready', lambda *_args, **_kwargs: next(checks, True))

    login_worker._start_windows_runner_host(paths)

    assert len(calls) == 1
    assert calls[0]['kind'] == 'runner_host'
    assert '--session-root' in calls[0]['arguments']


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
