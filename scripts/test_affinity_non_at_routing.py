from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from qq_agent_service.app import user_profile_service as ups
from plugins.non_at_business.plugin import NON_AT_BUSINESS_HANDLE_OPERATION, NonAtBusinessPlugin
from plugins.non_at_business import runtime as non_at_group_commands
from plugins.persona_progression import plugin as persona_progression
from qqa_plugin_sdk import PluginContext, PluginResultType, PluginServices
from qq_agent_service.app.plugin_service_adapters import ProfileServiceAdapter


def _dispatch_persona_progression(name: str, content: str, context: dict) -> dict | None:
    if name != 'persona_progression':
        return None
    return persona_progression.PersonaProgressionPlugin(services=PluginServices(profile=ProfileServiceAdapter())).on_message(
        PluginContext.from_legacy(content, context),
    ).to_legacy()


def _ctx(user_id: str = 'u-affinity') -> dict:
    return {
        'scene': 'group', 'user_id': user_id, 'group_id': 'g-affinity',
        'sender_card': 'M团 测试者', 'display_name': '测试者', 'message_segments': [],
        '_plugin_dispatch_named': _dispatch_persona_progression,
    }


def _ctx_with_mention(target_user_id: str, target_name: str = '目标用户', user_id: str = 'u-affinity') -> dict:
    return {
        'scene': 'group',
        'user_id': user_id,
        'group_id': 'g-affinity',
        'sender_card': 'M团 查询者',
        'display_name': '查询者',
        'message_segments': [{'type': 'at', 'data': {'qq': target_user_id, 'name': target_name}}],
        '_plugin_dispatch_named': _dispatch_persona_progression,
    }


class PatchProfiles:
    def __init__(self, root: Path):
        self.root = root
        self.old_root = ups.PROFILE_ROOT
        self.old_log = ups.LOG_PATH

    def __enter__(self):
        ups.PROFILE_ROOT = self.root / 'profiles'
        ups.LOG_PATH = self.root / 'qqagent.log'

    def __exit__(self, *args):
        ups.PROFILE_ROOT = self.old_root
        ups.LOG_PATH = self.old_log


def test_affinity_plugin_failures_stop_the_current_non_at_selector_pass() -> None:
    malformed_decisions = (
        None,
        {'outcome': 'failed', 'error': 'profile storage unavailable'},
        {'outcome': 'handled', 'result': {'handled': True, 'reply': 'unexpected', 'action': 'affinity_self_view', 'extra': True}},
    )
    for decision in malformed_decisions:
        calls: list[str] = []

        def dispatch(name: str, _content: str, _context: dict) -> dict | None:
            calls.append(name)
            if name == 'persona_progression':
                return {'decision': decision}
            if name in {'wotb', 'pdf_reader', 'summarize', 'ping'}:
                return {'handled': True, 'reply': f'wrong_handler:{name}'}
            return None

        context = _ctx()
        context['_plugin_dispatch_named'] = dispatch
        try:
            non_at_group_commands.route('我的好感度', context)
        except non_at_group_commands._AffinitySelfServiceFailure:
            pass
        else:
            raise AssertionError(f'affinity failure did not stop routing: {decision!r}')
        assert 'persona_progression' in calls
        assert not ({'wotb', 'pdf_reader', 'summarize', 'ping'} & set(calls))

        outer_context = dict(context)
        outer_context['_qqa_internal_operation'] = NON_AT_BUSINESS_HANDLE_OPERATION
        outer = NonAtBusinessPlugin().on_message(PluginContext.from_legacy('我的好感度', outer_context))
        assert outer.type == PluginResultType.PASS
        assert outer.reason == 'non_at_business_handle_failed'


def test_missing_host_dispatcher_passes_to_later_selector() -> None:
    """A standalone selector has no Persona capability, not a failed Persona service."""
    calls: list[str] = []
    original_handlers = non_at_group_commands._HANDLERS
    try:
        non_at_group_commands._HANDLERS = (
            {
                'name': 'affinity_self_service',
                'handler': non_at_group_commands._affinity_self_service_try_handle,
                'source': 'affinity_self_service_non_at',
                'reason': 'affinity_self_service',
            },
            {
                'name': 'later_plugin',
                'handler': lambda _content, _context: calls.append('later_plugin') or {
                    'handled': True,
                    'reply': 'later selector handled',
                },
                'source': 'later_plugin_non_at',
                'reason': 'later_plugin',
            },
        )
        result = non_at_group_commands.route('ordinary plugin command', {
            'scene': 'group',
            'user_id': 'u-no-host',
            'group_id': 'g-no-host',
        })
    finally:
        non_at_group_commands._HANDLERS = original_handlers

    assert result and result['handled'] is True
    assert result['non_at_handler'] == 'later_plugin'
    assert calls == ['later_plugin']


def test_non_at_plugin_uses_best_effort_framework_audit_without_direct_app_import() -> None:
    source = (Path(__file__).resolve().parents[1] / 'plugins' / 'non_at_business' / 'runtime.py').read_text(encoding='utf-8')
    assert 'qq_agent_service.app.audit_logger' not in source

    original_named_operation = non_at_group_commands._named_operation
    original_handlers = non_at_group_commands._HANDLERS
    events: list[tuple[str, dict]] = []
    dispatched_contexts: list[dict] = []
    try:
        non_at_group_commands._HANDLERS = ()

        def broken_priority(_name: str, operation: str, _payload: dict, _context: dict):
            if operation == 'wotb.priority_handle.v1':
                raise RuntimeError('priority unavailable')
            return None

        non_at_group_commands._named_operation = broken_priority
        plugin = NonAtBusinessPlugin(services=PluginServices(framework=SimpleNamespace(
            audit=lambda event_type, **payload: events.append((event_type, dict(payload))),
        )))
        context = _ctx()
        context['_qqa_internal_operation'] = 'non_at_business.orchestrate_ingress.v1'
        context['_qqa_internal_payload'] = {'content': 'ordinary', 'chat_gate_enabled': False}
        result = plugin.on_message(PluginContext.from_legacy('ordinary', context))
    finally:
        non_at_group_commands._named_operation = original_named_operation
        non_at_group_commands._HANDLERS = original_handlers

    assert result.type == PluginResultType.PASS
    event_type, payload = events[0]
    assert event_type == 'wotb_auto_bind_confirm_non_at_failed'
    assert payload['group_id'] == 'g-affinity'
    assert payload['user_id'] == 'u-affinity'

    dispatch_context = _ctx()
    dispatch_context['_framework_audit'] = lambda *_args, **_kwargs: None
    dispatch_context['_plugin_dispatch_named'] = lambda _name, _content, forwarded_context: dispatched_contexts.append(dict(forwarded_context)) or None
    non_at_group_commands._configured_named_plugin('downstream', 'ordinary', dispatch_context)
    non_at_group_commands._named_operation('downstream', 'downstream.operation.v1', {'key': 'value'}, dispatch_context)
    assert len(dispatched_contexts) == 2
    assert all('_framework_audit' not in dispatched for dispatched in dispatched_contexts)
    assert '_qqa_internal_operation' not in dispatched_contexts[0]
    assert dispatched_contexts[1]['_qqa_internal_operation'] == 'downstream.operation.v1'
    assert dispatched_contexts[1]['_qqa_internal_payload'] == {'key': 'value'}

    nested_contexts: list[dict] = []

    def capture_typed_operation(_name: str, _content: str, forwarded_context: dict):
        nested_contexts.append(dict(forwarded_context))
        operation = forwarded_context.get('_qqa_internal_operation')
        if operation == 'niuniu.injection_command_classification.v1':
            return {'decision': {'is_injection_command': True}}
        if operation == 'wotb.chat_gate_identity_check.v1':
            return {'decision': {'gate': {'allowed': True}}}
        return {'decision': {'outcome': 'pass'}}

    nested_context = _ctx()
    nested_context['_framework_audit'] = lambda *_args, **_kwargs: None
    nested_context['_plugin_dispatch_named'] = capture_typed_operation
    non_at_group_commands.orchestrate_ingress('ordinary', nested_context, chat_gate_enabled=True)
    typed_contexts = [
        child['_qqa_internal_payload']['context']
        for child in nested_contexts
        if isinstance(child.get('_qqa_internal_payload'), dict)
        and isinstance(child['_qqa_internal_payload'].get('context'), dict)
    ]
    assert len(typed_contexts) >= 4
    assert all('_framework_audit' not in child for child in typed_contexts)

    callback_context = _ctx()
    callback_context['_framework_audit'] = lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError('audit unavailable'))
    assert non_at_group_commands._audit(callback_context, 'test', {'field': 'value'}) is None


def main() -> None:
    test_non_at_plugin_uses_best_effort_framework_audit_without_direct_app_import()
    with TemporaryDirectory() as td:
        with PatchProfiles(Path(td)):
            ret = ups.apply_affinity_delta(
                'u-affinity',
                delta=2,
                delta_affinity=2,
                delta_trust=1,
                reason_tag='gift_feed',
                confidence=0.92,
                reason='测试关键互动',
                event_type='relationship_positive',
                scene_id='',
                branch_flag='test_branch',
                chapter_progress_delta=5,
                key_memory='测试关键互动达到高置信关系事件',
                message_id='m-affinity-1',
            )
            assert ret['updated'] is True

            status = non_at_group_commands.route('我的好感度', _ctx())
            assert status and status['handled'] is True
            assert status['non_at_handler'] == 'affinity_self_service'
            assert status.get('mention_sender') is False
            assert status['reply'].splitlines()[0] == 'M团 测试者'
            assert '【关系状态】' in status['reply']
            assert '好感度: 52' in status['reply']
            assert '(信任度: 51 | 今日 +1)' in status['reply']
            assert '【下一章节解锁条件】好感度：59；信任度：54；章节进度：19%' in status['reply']
            assert status['reply'].count('【下一章节解锁条件】') == 1
            assert '【专属章节动画】第一次被 Alyx 记住（未解锁）' in status['reply']
            assert '【动画】' not in status['reply']
            assert '【可推进方向】' in status['reply']
            assert status['source'] == 'affinity_self_service_non_at'

            album = non_at_group_commands.route('我的回忆册', _ctx())
            assert album and album['handled'] is True
            assert album['non_at_handler'] == 'affinity_self_service'
            assert '【回忆册】' in album['reply']
            assert '熟悉气味' in album['reply']
            assert '稀有' in album['reply']
            assert '未解锁回忆线索：' in album['reply']

            settlement = non_at_group_commands.route('本周结算', _ctx())
            assert settlement and settlement['handled'] is True
            assert settlement['non_at_handler'] == 'affinity_self_service'
            assert '【本周章节结算】' in settlement['reply']
            assert '关系变化：好感 +2 / 信任 +1' in settlement['reply']
            assert '关键节点：投喂小鱼干' in settlement['reply']
            assert '下周目标：' in settlement['reply']
            assert '下一步线索：' in settlement['reply']

            ups.apply_affinity_delta(
                'u-target',
                delta=3,
                delta_affinity=3,
                delta_trust=0,
                reason_tag='playful_banter',
                confidence=0.97,
                reason='被查询用户测试互动',
                event_type='relationship_positive',
                scene_id='first_normal_interaction',
                branch_flag='other_query_branch',
                chapter_progress_delta=5,
                message_id='m-affinity-target-1',
            )
            other = non_at_group_commands.route('他的好感度@目标用户', _ctx_with_mention('u-target'))
            assert other and other['handled'] is True
            assert other['non_at_handler'] == 'affinity_self_service'
            assert other['action'] == 'affinity_other_view'
            assert other.get('mention_sender') is False
            assert other['reply'].splitlines()[0] == '目标用户'
            assert 'M团 查询者' not in other['reply']
            assert '@' not in other['reply'].splitlines()[0]
            assert '好感度: 53' in other['reply']
            assert '管理查看' not in other['reply']

            class FakeSnowluma:
                def get_group_member_identity(self, group_id, user_id, no_cache=False):
                    assert group_id == 'g-affinity'
                    assert user_id == 'u-target'
                    assert no_cache is False
                    return {'ok': True, 'card': 'M团 目标名片', 'nickname': '目标昵称'}

            old_get_snowluma_client = persona_progression.get_snowluma_client
            try:
                persona_progression.get_snowluma_client = lambda: FakeSnowluma()
                card_resolved = non_at_group_commands.route('他的好感度@u-target', _ctx_with_mention('u-target', 'u-target'))
            finally:
                persona_progression.get_snowluma_client = old_get_snowluma_client
            assert card_resolved and card_resolved['handled'] is True
            assert card_resolved['reply'].splitlines()[0] == 'M团 目标名片'
            assert card_resolved['reply'].splitlines()[0] != 'u-target'

            protected = non_at_group_commands.route('他的好感度@LeonYellow', _ctx_with_mention('534612161', 'LeonYellow'))
            assert protected and protected['handled'] is True
            assert protected['action'] == 'affinity_other_view_protected'
            assert '不支持被“他的好感度”查询' in protected['reply']
            assert '【关系状态】' not in protected['reply']

            missing = non_at_group_commands.route('他的好感度', _ctx())
            assert missing and missing['handled'] is True
            assert '请 @一个要查询的用户' in missing['reply']

            assert non_at_group_commands.route('今天好像心情不错', _ctx()) is None
            assert non_at_group_commands.route('查看别人好感度', _ctx()) is None

    source = Path(non_at_group_commands.__file__).read_text(encoding='utf-8')
    for retired in (
        'from qq_agent_service.app.user_profile_service import',
        'from qq_agent_service.app.snowluma_client import',
        'from qq_agent_service.app.snowluma_account_runtime import',
        'def _safe_affinity_self_try_handle',
        'def _extract_affinity_target_mentions',
        'def _resolve_affinity_target_display_name',
    ):
        assert retired not in source

    test_affinity_plugin_failures_stop_the_current_non_at_selector_pass()
    test_missing_host_dispatcher_passes_to_later_selector()

    print('OK: affinity non-at routing verified')


if __name__ == '__main__':
    main()
