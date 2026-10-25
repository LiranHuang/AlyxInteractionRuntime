#!/usr/bin/env python3
from __future__ import annotations

import tempfile
from pathlib import Path

from plugins.startup_wake_notice import runtime
from plugins.startup_wake_notice.plugin import LIFECYCLE_START_OPERATION, StartupWakeNoticePlugin
from qqa_plugin_sdk import PluginContext, PluginServices


class Patch:
    def __init__(self, obj, name, value) -> None:
        self.obj, self.name, self.value = obj, name, value
        self.old = getattr(obj, name)

    def __enter__(self):
        setattr(self.obj, self.name, self.value)
        return self

    def __exit__(self, *_args) -> None:
        setattr(self.obj, self.name, self.old)


def _runtime_config(*, staging: bool = False, dry_run: bool = False, outbound_url: str = '') -> dict:
    return {
        'staging': {'enabled': staging, 'outbound_dry_run': dry_run},
        'outbound': {'dry_run': dry_run},
        'bridge': {'outbound_url': outbound_url},
    }


def _feature(*, enabled: bool = True, message: str = '早上好', groups: list[str] | None = None, delay: int = 10) -> dict:
    return {
        'enabled': enabled,
        'timezone': 'Asia/Shanghai',
        'message': message,
        'groups': list(groups or []),
        'send_after_startup_seconds': delay,
    }


def _run_in_temp(feature: dict, config: dict, *, state: dict | None = None, enabled_groups=None, registry_groups=None, send=None):
    audits: list[tuple[str, dict]] = []
    calls: list[tuple[str, str]] = []
    with tempfile.TemporaryDirectory() as td:
        state_dir = Path(td)
        if state is not None:
            runtime._write_json(state_dir / 'startup_wake_notice.json', state)
        runtime.configure(state_dir=state_dir, audit=lambda event, **payload: audits.append((event, payload)))
        with Patch(runtime, 'load_runtime_config', lambda: dict(config)), \
             Patch(runtime, 'get_feature_config', lambda _name: dict(feature)), \
             Patch(runtime, 'get_groups_for_feature', lambda _name: list(registry_groups if registry_groups is not None else ['registry-group'])), \
             Patch(runtime, 'is_feature_enabled', lambda group_id, _name: group_id in set(enabled_groups or [])), \
             Patch(runtime, '_today_in_tz', lambda _tz: '2026-10-25'), \
             Patch(runtime, '_now_iso', lambda: '2026-10-25T01:02:03+00:00'), \
             Patch(runtime, 'send_group_text', send or (lambda group_id, text, **_kwargs: calls.append((group_id, text)) or {'success': True, 'retcode': 0})):
            runtime.run_once()
        persisted = runtime._read_json(state_dir / 'startup_wake_notice.json')
        assert not (state_dir / 'startup_wake_notice.lock').exists()
    return calls, audits, persisted


def test_disabled_and_non_primary_configurations_never_send() -> None:
    calls, audits, state = _run_in_temp(_feature(enabled=False, groups=['g1']), _runtime_config(), enabled_groups=['g1'])
    assert calls == [] and audits == [] and state == {}

    calls, audits, state = _run_in_temp(_feature(groups=['g1']), _runtime_config(staging=True), enabled_groups=['g1'])
    assert calls == [] and state == {}
    assert audits == [('startup_wake_notice_skipped_not_primary_runtime', {})]

    calls, audits, state = _run_in_temp(_feature(groups=['g1']), _runtime_config(dry_run=True), enabled_groups=['g1'])
    assert calls == [] and state == {}
    assert audits == [('startup_wake_notice_skipped_not_primary_runtime', {})]


def test_missing_message_or_targets_are_audited_without_delivery() -> None:
    calls, audits, state = _run_in_temp(_feature(message='', groups=['g1']), _runtime_config(), enabled_groups=['g1'])
    assert calls == [] and state == {}
    assert audits[-1][0] == 'startup_wake_notice_no_message'

    calls, audits, state = _run_in_temp(_feature(groups=[]), _runtime_config(), enabled_groups=[], registry_groups=[])
    assert calls == [] and state == {}
    assert audits[-1][0] == 'startup_wake_notice_no_targets'


def test_group_gate_same_day_idempotence_and_success_state_shape() -> None:
    initial = {
        'last_sent_date': '2026-10-25',
        'timezone': 'Asia/Shanghai',
        'sent_groups': {'already': {'sent_at': 'earlier', 'retcode': 0}},
    }
    calls, audits, state = _run_in_temp(_feature(groups=['disabled', 'already', 'fresh']), _runtime_config(), state=initial, enabled_groups=['already', 'fresh'])
    assert calls == [('fresh', '早上好')]
    assert state == {
        'last_sent_date': '2026-10-25',
        'timezone': 'Asia/Shanghai',
        'sent_groups': {
            'already': {'sent_at': 'earlier', 'retcode': 0},
            'fresh': {'sent_at': '2026-10-25T01:02:03+00:00', 'retcode': 0},
        },
    }
    assert any(event == 'startup_wake_notice_skipped_group_disabled' for event, _payload in audits)
    assert any(event == 'startup_wake_notice_skipped_already_sent' for event, _payload in audits)


def test_failed_delivery_stays_retryable_and_existing_lock_skips() -> None:
    calls, audits, state = _run_in_temp(
        _feature(groups=['g1']), _runtime_config(), enabled_groups=['g1'],
        send=lambda group_id, text, **_kwargs: {'success': False, 'retcode': 500},
    )
    assert calls == [] and state == {}
    assert audits[-1] == ('startup_wake_notice_failed', {'date': '2026-10-25', 'timezone': 'Asia/Shanghai', 'group_id': 'g1', 'success': False, 'retcode': 500})

    audits: list[tuple[str, dict]] = []
    with tempfile.TemporaryDirectory() as td:
        state_dir = Path(td)
        (state_dir / 'startup_wake_notice.lock').write_text('held', encoding='utf-8')
        runtime.configure(state_dir=state_dir, audit=lambda event, **payload: audits.append((event, payload)))
        with Patch(runtime, 'load_runtime_config', lambda: _runtime_config()), Patch(runtime, 'get_feature_config', lambda _name: _feature(groups=['g1'])), Patch(runtime, 'get_groups_for_feature', lambda _name: []), Patch(runtime, 'send_group_text', lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError('must not send'))):
            runtime.run_once()
        assert audits == [('startup_wake_notice_lock_skip', {})]
        assert (state_dir / 'startup_wake_notice.lock').exists()


def test_lifecycle_operation_schedules_without_blocking_and_returns_strict_receipts() -> None:
    starts: list[dict] = []

    class FakeThread:
        def __init__(self, **kwargs) -> None:
            starts.append(kwargs)

        def start(self) -> None:
            starts[-1]['started'] = True

    plugin = StartupWakeNoticePlugin(services=PluginServices())
    with Patch(runtime, 'get_feature_config', lambda _name: _feature(delay=17)), Patch(runtime.threading, 'Thread', FakeThread):
        result = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': LIFECYCLE_START_OPERATION})).to_legacy()
    assert result['decision'] == {'outcome': 'scheduled'}
    assert starts == [{'target': runtime._thread_entry, 'args': (17,), 'name': 'startup-wake-notice', 'daemon': True, 'started': True}]

    with Patch(runtime, 'get_feature_config', lambda _name: _feature(enabled=False)):
        disabled = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': LIFECYCLE_START_OPERATION})).to_legacy()
    assert disabled['decision'] == {'outcome': 'disabled'}


if __name__ == '__main__':
    test_disabled_and_non_primary_configurations_never_send()
    test_missing_message_or_targets_are_audited_without_delivery()
    test_group_gate_same_day_idempotence_and_success_state_shape()
    test_failed_delivery_stays_retryable_and_existing_lock_skips()
    test_lifecycle_operation_schedules_without_blocking_and_returns_strict_receipts()
