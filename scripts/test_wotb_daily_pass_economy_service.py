#!/usr/bin/env python3
from __future__ import annotations

import os
import tempfile
from pathlib import Path

from alyx_plugin_sdk.economy import EconomyInsufficientFunds


def _runtime_environment(root: Path) -> dict[str, str | None]:
    runtime_root = root / 'runtime'
    runtime_root.mkdir()
    (runtime_root / 'alyx-runtime.runtime-config.yaml').write_text(
        'safe_root: .\nacl: {allowed_groups: []}\n'
        'agent_runtime: {active_agent_id: qqmanageragent}\n'
        'external_dependencies: {qqmanageragent: {}}\n',
        encoding='utf-8',
    )
    (runtime_root / 'alyx-runtime.bridge.yaml').write_text('trigger: {self_id: ""}\n', encoding='utf-8')
    (runtime_root / 'snowluma.yaml').write_text('snowluma: {}\n', encoding='utf-8')
    (runtime_root / 'plugins.yaml').write_text('plugins: []\n', encoding='utf-8')
    openclaw = root / 'openclaw.json'
    binary = root / 'openclaw'
    openclaw.write_text('{}\n', encoding='utf-8')
    binary.write_text('', encoding='utf-8')
    previous = {key: os.environ.get(key) for key in ('ALYX_RUNTIME_ROOT', 'OPENCLAW_CONFIG_PATH', 'OPENCLAW_BIN')}
    os.environ.update({
        'ALYX_RUNTIME_ROOT': str(runtime_root),
        'OPENCLAW_CONFIG_PATH': str(openclaw),
        'OPENCLAW_BIN': str(binary),
    })
    return previous


def _restore_environment(previous: dict[str, str | None]) -> None:
    for key, value in previous.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def test_wotb_daily_pass_uses_only_the_economy_service() -> None:
    with tempfile.TemporaryDirectory() as temporary:
        previous = _runtime_environment(Path(temporary))
        try:
            from plugins.wotb import runtime as wotb_stats

            class Service:
                def __init__(
                    self,
                    *,
                    paid: bool = False,
                    read_failure: Exception | None = None,
                    debit_failure: Exception | None = None,
                ) -> None:
                    self.paid = paid
                    self.read_failure = read_failure
                    self.debit_failure = debit_failure
                    self.read_calls: list[tuple[str, str, str, int]] = []
                    self.debit_calls: list[tuple[str, int, str, str, str]] = []

                def has_user_transaction(self, user_id, *, tx_type, reason_prefix, limit):
                    self.read_calls.append((user_id, tx_type, reason_prefix, limit))
                    if self.read_failure is not None:
                        raise self.read_failure
                    return self.paid

                def deduct_merit(self, user_id, amount, reason, operator_user_id, *, tx_type):
                    self.debit_calls.append((user_id, amount, reason, operator_user_id, tx_type))
                    if self.debit_failure is not None:
                        raise self.debit_failure
                    return {'available': 8}, {'tx_id': 'daily-pass-1'}

            original_service = wotb_stats._ECONOMY_SERVICE  # noqa: SLF001
            original_day = wotb_stats._wotb_stats_pass_day  # noqa: SLF001
            try:
                wotb_stats._wotb_stats_pass_day = lambda _context=None: '2099-01-01'  # noqa: SLF001
                service = Service()
                wotb_stats.configure_economy_service(service)
                error, notice = wotb_stats._ensure_wotb_stats_daily_pass({'user_id': 'u1', 'group_id': 'g1'})  # noqa: SLF001
                assert error is None
                assert '已扣除 1 功勋' in notice
                assert service.read_calls == [('u1', 'wotb_stats_daily_pass', '战绩查询日通行：2099-01-01', 80)]
                assert service.debit_calls == [('u1', 1, '战绩查询日通行：2099-01-01（WOTB 战绩查询）', 'wotb_stats', 'wotb_stats_daily_pass')]

                duplicate = Service(paid=True)
                wotb_stats.configure_economy_service(duplicate)
                error, notice = wotb_stats._ensure_wotb_stats_daily_pass({'user_id': 'u1', 'group_id': 'g1'})  # noqa: SLF001
                assert error is None and notice == ''
                assert duplicate.debit_calls == []

                wotb_stats.configure_economy_service(None)
                error, notice = wotb_stats._ensure_wotb_stats_daily_pass({'user_id': 'u1', 'group_id': 'g1'})  # noqa: SLF001
                assert '功勋服务暂不可用' in str(error)
                assert notice == ''

                unavailable = Service(read_failure=RuntimeError('storage unavailable'))
                wotb_stats.configure_economy_service(unavailable)
                error, notice = wotb_stats._ensure_wotb_stats_daily_pass({'user_id': 'u1', 'group_id': 'g1'})  # noqa: SLF001
                assert '功勋服务暂不可用' in str(error)
                assert unavailable.debit_calls == []

                insufficient = Service(debit_failure=EconomyInsufficientFunds('insufficient'))
                wotb_stats.configure_economy_service(insufficient)
                error, notice = wotb_stats._ensure_wotb_stats_daily_pass({'user_id': 'u1', 'group_id': 'g1'})  # noqa: SLF001
                assert '今日战绩查询需要 1 功勋' in str(error)
                assert notice == ''
            finally:
                wotb_stats.configure_economy_service(original_service)
                wotb_stats._wotb_stats_pass_day = original_day  # noqa: SLF001

            runtime_source = Path(wotb_stats.__file__).read_text(encoding='utf-8')
            assert 'alyx_interaction_runtime.app.merit_economy' not in runtime_source
            assert 'alyx_interaction_runtime.app.merit_ledger' not in runtime_source
        finally:
            _restore_environment(previous)


if __name__ == '__main__':
    test_wotb_daily_pass_uses_only_the_economy_service()
    print('OK: WoTB daily pass economy-service boundary verified')
