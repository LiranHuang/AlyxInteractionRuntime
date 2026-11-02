#!/usr/bin/env python3
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.adapters.snowluma_inbound import normalize_snowluma_event
from alyx_plugin_runtime import PluginHost
from alyx_plugin_runtime.plugin_host import LoadedPlugin
from alyx_plugin_sdk import FrameworkBridge, PluginContext, PluginManifest, PluginServices
from plugins.all_members_counter import runtime as counter
from plugins.all_members_counter.plugin import AllMembersCounterPlugin


def _bridge(*, feature: dict | None = None, enabled: bool = True, leader: bool = False, system_master: bool = False) -> FrameworkBridge:
    return FrameworkBridge(
        feature_config=lambda _name: dict(feature or {'enabled': True, 'warning_thresholds': [3, 6], 'severe_threshold': 6, 'timezone': 'Asia/Shanghai'}),
        project_root=ROOT,
        service_root=ROOT / 'alyx_interaction_runtime',
        session_key=lambda _agent: 'test-session',
        audit_event=lambda _event, _payload: None,
        preview_text=lambda text, limit: str(text)[:limit],
        safe_group_id=lambda value: str(value),
        worker_post_json=lambda _url, _payload, _timeout, _agent: {},
        send_group_text=lambda *_args, **_kwargs: {'success': True},
        mark_group_essence=lambda _message_id: {'ok': False},
        feature_enabled_lookup=lambda _group_id, _feature: enabled,
        leader_or_above_lookup=lambda _user_id: leader,
        system_master_lookup=lambda _user_id: system_master,
    )


def _reset_state(tmp: Path, *, bridge: FrameworkBridge | None = None) -> None:
    counter.STATE_DIR = tmp
    counter.COUNTS_PATH = tmp / 'counts.json'
    counter.SEEN_PATH = tmp / 'seen_messages.json'
    counter.ARCHIVE_PATH = tmp / 'archive.jsonl'
    counter.LOG_PATH = tmp / 'alyx.log'
    counter.configure(framework=bridge or _bridge(), config=_config())


def _config() -> dict:
    return {'enabled': True, 'warning_thresholds': [3, 6], 'severe_threshold': 6, 'timezone': 'Asia/Shanghai',
            'scope': {'default': 'disabled', 'enabled_groups': ['10001'], 'disabled_groups': []}}


def test_plugin_scope_controls_all_members_counter_independently() -> None:
    with tempfile.TemporaryDirectory() as d:
        _reset_state(Path(d), bridge=_bridge(enabled=False))
        assert counter.try_handle('@全体成员 开会', _ctx(message_id='enabled'))['handled'] is True
        assert counter.try_handle('@全体成员 开会', {**_ctx(message_id='disabled'), 'group_id': '10002'}) is None
        counter.configure(framework=_bridge(enabled=True), config={'enabled': True, 'scope': {'default': 'disabled'}})
        assert counter.try_handle('@全体成员 开会', _ctx(message_id='empty-scope')) is None


def _ctx(*, role: str = 'admin', segments: list[dict] | None = None, message_id: str = 'm1') -> dict:
    return {
        'scene': 'group',
        'group_id': '10001',
        'user_id': '20001',
        'sender_role': role,
        'message_segments': segments if segments is not None else [{'type': 'at', 'data': {'qq': 'all', 'name': '全体成员'}}],
        'message_id': message_id,
        'raw_text': '@全体成员 开会',
    }


def test_plain_text_all_members_does_not_count() -> None:
    with tempfile.TemporaryDirectory() as d:
        _reset_state(Path(d))
        result = counter.try_handle('@全体成员 开会', _ctx(segments=[], message_id='plain'))
        assert result is None
        assert not counter.COUNTS_PATH.exists()


def test_non_admin_real_all_members_does_not_count() -> None:
    with tempfile.TemporaryDirectory() as d:
        _reset_state(Path(d))
        result = counter.try_handle('@全体成员 开会', _ctx(role='member', message_id='member-real'))
        assert result is None
        assert not counter.COUNTS_PATH.exists()


def test_admin_real_all_members_counts() -> None:
    with tempfile.TemporaryDirectory() as d:
        _reset_state(Path(d))
        result = counter.try_handle('@全体成员 开会', _ctx(role='admin', message_id='admin-real'))
        assert isinstance(result, dict)
        assert result.get('handled') is True
        assert '本周你已使用 @全体 1 次。' in str(result.get('reply') or '')
        stats = counter._load_json(counter.COUNTS_PATH, {})
        week = counter._week_id()
        assert stats[week]['10001']['20001']['count'] == 1


def test_duplicate_message_stats_and_reset_preserve_acl_rules() -> None:
    with tempfile.TemporaryDirectory() as d:
        _reset_state(Path(d), bridge=_bridge(leader=True))
        first = counter.try_handle('@全体成员 开会', _ctx(role='admin', message_id='repeat'))
        duplicate = counter.try_handle('@全体成员 开会', _ctx(role='admin', message_id='repeat'))
        assert first and duplicate == {'handled': True, 'reply': ''}
        stats = counter.try_handle('查看@全体次数', _ctx(segments=[], message_id='stats'))
        assert stats == {'handled': True, 'reply': '本周 @全体 使用统计：\n1. 20001：1 次'}
        reset = counter.try_handle('重置本周@全体统计', _ctx(segments=[], message_id='reset'))
        assert reset == {'handled': True, 'reply': '已重置本群本周 @全体 统计并完成归档喵。'}
        assert counter._load_json(counter.COUNTS_PATH, {})[counter._week_id()]['10001'] == {}
        assert counter.ARCHIVE_PATH.is_file()

    with tempfile.TemporaryDirectory() as d:
        _reset_state(Path(d), bridge=_bridge(leader=False))
        denied = counter.try_handle('重置本周@全体统计', _ctx(segments=[], message_id='reset-denied'))
        assert denied == {'handled': True, 'reply': '该设置仅限团长及以上使用喵。'}
        assert not counter.ARCHIVE_PATH.exists()


def test_missing_framework_bridge_is_isolated_by_plugin_host_without_state_write() -> None:
    with tempfile.TemporaryDirectory() as d:
        _reset_state(Path(d), bridge=None)
        plugin = AllMembersCounterPlugin(config=_config(), services=PluginServices())
        manifest = PluginManifest(name='all_members_counter', module='plugins.all_members_counter.plugin')
        host = PluginHost(manifests=[], services=PluginServices())
        host.plugins = [LoadedPlugin(manifest, plugin)]
        result = host.dispatch_named_message('all_members_counter', PluginContext(
            content='@全体成员 开会',
            group_id='10001',
            user_id='20001',
            message_id='missing-bridge',
            extras={'scene': 'group', 'sender_role': 'admin', 'raw_text': '@全体成员 开会', 'message_segments': [{'type': 'at', 'data': {'qq': 'all'}}]},
        ))
        assert result.type.value == 'PASS'
        assert not counter.COUNTS_PATH.exists()
        assert not counter.ARCHIVE_PATH.exists()


def test_manifest_terminal_handler_preserves_empty_terminal_reply_and_normal_pass_through() -> None:
    with tempfile.TemporaryDirectory() as d:
        bridge = _bridge()
        _reset_state(Path(d), bridge=bridge)
        audits = []
        services = PluginServices(framework=bridge, logger=lambda event_type, audit_payload: audits.append((event_type, audit_payload)))
        manifest = PluginManifest(name='all_members_counter', module='plugins.all_members_counter.plugin', config={
            'admitted_message_terminal_handler': {
                'name': 'all-members-counter',
                'operation': 'all_members_counter.admitted_message_terminal.v1',
                'order': 49,
                'phase': 'pre_observation',
            },
        })
        plugin = AllMembersCounterPlugin(config=_config(), services=services)
        host = PluginHost([manifest], services=services)
        host.plugins = [LoadedPlugin(manifest, plugin)]
        payload = {**_ctx(role='admin', message_id='terminal-first'), 'content': '@全体成员 开会'}
        first = host.dispatch_configured_admitted_message_terminal_handlers(payload, phase='pre_observation')
        assert first and first['plugin'] == 'all_members_counter'
        assert '本周你已使用 @全体 1 次。' in first['reply']
        for event_type in ('all_members_counter_plugin_claimed', 'plugin_dispatch_handled'):
            event_payload = next(payload for observed_type, payload in audits if observed_type == event_type)
            assert (event_payload['message_id'], event_payload['group_id'], event_payload['user_id']) == ('terminal-first', '10001', '20001')
        duplicate = host.dispatch_configured_admitted_message_terminal_handlers(payload, phase='pre_observation')
        assert duplicate == {'plugin': 'all_members_counter', 'reply': ''}
        assert host.dispatch_configured_admitted_message_terminal_handlers({**_ctx(segments=[], message_id='terminal-pass'), 'content': '普通消息'}, phase='pre_observation') is None


def test_snowluma_envelope_preserves_sender_role() -> None:
    envelope = normalize_snowluma_event({
        'post_type': 'message',
        'message_type': 'group',
        'group_id': 10001,
        'user_id': 20001,
        'self_id': 30001,
        'sender': {'nickname': 'Alice', 'card': '干部Alice', 'role': 'admin'},
        'message': [{'type': 'at', 'data': {'qq': 'all', 'name': '全体成员'}}, {'type': 'text', 'data': {'text': ' 开会'}}],
    }, 'group')
    assert envelope['metadata']['sender_role'] == 'admin'


if __name__ == '__main__':
    test_plain_text_all_members_does_not_count()
    test_non_admin_real_all_members_does_not_count()
    test_admin_real_all_members_counts()
    test_duplicate_message_stats_and_reset_preserve_acl_rules()
    test_missing_framework_bridge_is_isolated_by_plugin_host_without_state_write()
    test_manifest_terminal_handler_preserves_empty_terminal_reply_and_normal_pass_through()
    test_snowluma_envelope_preserves_sender_role()
    print('OK')
