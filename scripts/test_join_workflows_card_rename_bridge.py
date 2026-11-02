#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
from pathlib import Path

from plugins.join_workflows import card_rename
from plugins.join_workflows.plugin import JoinWorkflowsPlugin
from alyx_plugin_sdk import FrameworkBridge, PluginServices


def _bridge(*, feature_enabled, card_setter) -> FrameworkBridge:
    return FrameworkBridge(
        feature_config=lambda _feature: {},
        project_root=Path(__file__).resolve().parents[1],
        service_root=card_rename.SERVICE_ROOT,
        session_key=lambda value: value,
        audit_event=lambda _event, _payload: None,
        preview_text=lambda value, _limit: value,
        safe_group_id=lambda value: value,
        worker_post_json=lambda *_args: {},
        send_group_text=lambda *_args, **_kwargs: {'success': True},
        mark_group_essence=lambda _message_id: {},
        runtime_config_loader=lambda: {'join_card_rename': {'enabled': True, 'set_card_after_join': True}},
        feature_enabled_lookup=feature_enabled,
        group_card_setter=card_setter,
    )


def _write_pending(path: Path, group_id: str, user_id: str, card: str) -> None:
    path.write_text(json.dumps({f'{group_id}:{user_id}': {'card': card, 'raw_comment': 'comment', 'answer_text': 'answer'}}, ensure_ascii=False), encoding='utf-8')


def run() -> dict:
    result = {'tests_passed': 0, 'tests_failed': 0, 'failed_tests': []}

    def test_case(name, action) -> None:
        try:
            action()
            result['tests_passed'] += 1
        except Exception as exc:
            result['tests_failed'] += 1
            result['failed_tests'].append({'name': name, 'error': f'{exc.__class__.__name__}: {exc}'})

    original_path = card_rename.PENDING_CARD_PATH
    original_bridge = card_rename._FRAMEWORK_BRIDGE
    try:
        def t_setup_success_preserves_rename_and_welcome_input() -> None:
            calls: list[tuple[str, str, str, int]] = []
            audits: list[tuple[str, dict]] = []
            bridge = _bridge(
                feature_enabled=lambda group_id, feature: group_id == 'g1' and feature == 'join_card_rename',
                card_setter=lambda group_id, user_id, card, timeout_seconds: calls.append((group_id, user_id, card, timeout_seconds)) or {'ok': True},
            )
            plugin = JoinWorkflowsPlugin()
            plugin.setup(PluginServices(framework=bridge))
            with tempfile.TemporaryDirectory() as temporary:
                card_rename.PENDING_CARD_PATH = Path(temporary) / 'pending.json'
                _write_pending(card_rename.PENDING_CARD_PATH, 'g1', 'u1', 'New Card')
                output = plugin.handle_group_increase({'group_id': 'g1', 'user_id': 'u1'}, audit=lambda event, details: audits.append((event, dict(details))))
                renamed = output['rename_result']
                assert calls == [('g1', 'u1', 'New Card', 12)], calls
                assert renamed == {
                    'handled': True, 'matched_pending': True, 'card_update_attempted': True,
                    'card_update_success': True, 'new_card': 'New Card',
                    'join_request_comment': 'comment', 'join_request_answer': 'answer', 'error': '',
                }, renamed
                assert not json.loads(card_rename.PENDING_CARD_PATH.read_text(encoding='utf-8'))
                assert any(event == 'join_card_rename_success' for event, _details in audits), audits

        def t_transport_failure_still_clears_matched_pending() -> None:
            card_rename.configure_framework_bridge(_bridge(
                feature_enabled=lambda _group_id, feature: feature == 'join_card_rename',
                card_setter=lambda *_args: {'ok': False, 'status_code': 403},
            ))
            with tempfile.TemporaryDirectory() as temporary:
                card_rename.PENDING_CARD_PATH = Path(temporary) / 'pending.json'
                _write_pending(card_rename.PENDING_CARD_PATH, 'g1', 'u1', 'New Card')
                output = card_rename.handle_group_increase({'group_id': 'g1', 'user_id': 'u1'}, audit=lambda *_args: None)
                assert output['card_update_success'] is False and output['error'] == 'http_403', output
                assert not json.loads(card_rename.PENDING_CARD_PATH.read_text(encoding='utf-8'))

        def t_disabled_and_no_pending_do_not_call_transport() -> None:
            calls: list[object] = []
            card_rename.configure_framework_bridge(_bridge(
                feature_enabled=lambda _group_id, _feature: False,
                card_setter=lambda *_args: calls.append(object()) or {'ok': True},
            ))
            disabled = card_rename.handle_group_increase({'group_id': 'g1', 'user_id': 'u1'}, audit=lambda *_args: None)
            assert disabled['error'] == 'group_disabled' and not calls, disabled
            card_rename.configure_framework_bridge(_bridge(
                feature_enabled=lambda _group_id, feature: feature == 'join_card_rename',
                card_setter=lambda *_args: calls.append(object()) or {'ok': True},
            ))
            with tempfile.TemporaryDirectory() as temporary:
                card_rename.PENDING_CARD_PATH = Path(temporary) / 'pending.json'
                no_pending = card_rename.handle_group_increase({'group_id': 'g1', 'user_id': 'u1'}, audit=lambda *_args: None)
                assert no_pending['matched_pending'] is False and not calls, no_pending

        def t_missing_or_failed_bridge_preserves_pending_for_retry() -> None:
            with tempfile.TemporaryDirectory() as temporary:
                card_rename.PENDING_CARD_PATH = Path(temporary) / 'pending.json'
                _write_pending(card_rename.PENDING_CARD_PATH, 'g1', 'u1', 'New Card')
                card_rename.configure_framework_bridge(None)
                try:
                    card_rename.handle_group_increase({'group_id': 'g1', 'user_id': 'u1'}, audit=lambda *_args: None)
                    raise AssertionError('missing bridge should fail closed')
                except RuntimeError as exc:
                    assert 'framework bridge is not configured' in str(exc), exc
                assert json.loads(card_rename.PENDING_CARD_PATH.read_text(encoding='utf-8')), 'pending must remain retryable'
                card_rename.configure_framework_bridge(_bridge(
                    feature_enabled=lambda _group_id, feature: feature == 'join_card_rename',
                    card_setter=lambda *_args: (_ for _ in ()).throw(ConnectionError('transport unavailable')),
                ))
                try:
                    card_rename.handle_group_increase({'group_id': 'g1', 'user_id': 'u1'}, audit=lambda *_args: None)
                    raise AssertionError('transport exception should propagate')
                except ConnectionError:
                    pass
                assert json.loads(card_rename.PENDING_CARD_PATH.read_text(encoding='utf-8')), 'pending must remain retryable'

        test_case('setup_success_preserves_rename_and_welcome_input', t_setup_success_preserves_rename_and_welcome_input)
        test_case('transport_failure_still_clears_matched_pending', t_transport_failure_still_clears_matched_pending)
        test_case('disabled_and_no_pending_do_not_call_transport', t_disabled_and_no_pending_do_not_call_transport)
        test_case('missing_or_failed_bridge_preserves_pending_for_retry', t_missing_or_failed_bridge_preserves_pending_for_retry)
    finally:
        card_rename.PENDING_CARD_PATH = original_path
        card_rename.configure_framework_bridge(original_bridge)
    return result


if __name__ == '__main__':
    output = run()
    print(json.dumps(output, ensure_ascii=False, indent=2))
    raise SystemExit(1 if output['tests_failed'] else 0)
