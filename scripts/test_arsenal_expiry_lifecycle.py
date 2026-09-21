from __future__ import annotations

import asyncio

from app import main


def test_arsenal_expiry_sweeper_runs_immediately_and_has_one_task(monkeypatch) -> None:
    calls: list[bool] = []
    monkeypatch.setattr(main.arsenal_catalog, 'sweep_expired_products', lambda: calls.append(True) or {'changed': True})
    monkeypatch.setattr(main.arsenal_catalog, 'AUTO_SWEEP_MIN_INTERVAL_SECONDS', 3600)

    async def exercise() -> None:
        await main._start_arsenal_expiry_sweeper()
        task = main._ARSENAL_EXPIRY_SWEEP_TASK
        await main._start_arsenal_expiry_sweeper()
        assert main._ARSENAL_EXPIRY_SWEEP_TASK is task
        assert calls == [True]
        await main._stop_arsenal_expiry_sweeper()
        assert main._ARSENAL_EXPIRY_SWEEP_TASK is None
        assert task is not None and task.cancelled()

    asyncio.run(exercise())


def test_arsenal_expiry_sweep_failure_does_not_escape_loop(monkeypatch) -> None:
    calls = 0

    def fail_once() -> dict[str, object]:
        nonlocal calls
        calls += 1
        raise RuntimeError('test sweep failure')

    monkeypatch.setattr(main.arsenal_catalog, 'sweep_expired_products', fail_once)
    monkeypatch.setattr(main, 'unified_audit', lambda *_args, **_kwargs: None)

    async def exercise() -> None:
        await main._run_arsenal_expiry_sweep()

    asyncio.run(exercise())
    assert calls == 1
