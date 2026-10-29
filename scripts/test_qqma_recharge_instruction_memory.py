from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

from plugins.arsenal.plugin import _qqma_unread_instruction_interaction
from plugins.arsenal import qqma_recharge_dispatcher, qqma_recharge_tool_runtime
from plugins.memory import user_recent_context
from plugins.memory.service import MemoryPluginService
from qq_agent_service.app import plugin_dispatch


def _packet(text: str = '【临时记忆】\n- 用户：授权完成后继续') -> dict:
    return {
        'prompt_text': text,
        'front_prompt': {
            'owner': 'assemble_front_prompt',
            'l1_injected_message_ids': {'user_recent_context': ['1001'], 'group_recent_context': []},
            'l1_injected_message_refs': {'user_recent_context': [], 'group_recent_context': []},
        },
    }


def test_only_noncredential_private_arsenal_interactions_are_tagged() -> None:
    assert _qqma_unread_instruction_interaction('arsenal_payment_confirmed', scene='private') is True
    assert _qqma_unread_instruction_interaction('arsenal_collect_credentials', scene='private') is False
    assert _qqma_unread_instruction_interaction('arsenal_credentials_submitted', scene='private') is False
    assert _qqma_unread_instruction_interaction('arsenal_payment_confirmed', scene='group') is False


def test_instruction_memory_uses_canonical_temporary_owner_and_consumes(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(user_recent_context, 'get_qqmanager_memory_root', lambda: tmp_path)
    user_recent_context.record_user_recent_context(
        'u1', group_id='', scene='private', role='user', text='ordinary untagged text', message_id='9000',
    )
    user_recent_context.record_user_recent_context(
        'u1', group_id='', scene='private', role='user', text='授权完成后继续', message_id='9001',
    )
    user_recent_context.record_user_recent_context(
        'u1', group_id='', scene='private', role='user', text='授权完成后继续', message_id='9001',
        instruction_interaction=True,
    )
    user_recent_context.record_user_recent_context(
        'u1', group_id='', scene='private', role='assistant', text='订单状态：正在处理中。', message_id='9002',
        instruction_interaction=True,
    )

    memory = MemoryPluginService()
    packet = memory.assemble_unread_instruction_prompt(user_id='u1')
    prompt = packet['prompt_text']
    assert prompt.count('【临时记忆】') == 1
    assert '授权完成后继续' in prompt
    assert '订单状态：正在处理中。' in prompt
    assert 'ordinary untagged text' not in prompt
    assert '【稳定记忆】' not in prompt and '【长期记忆】' not in prompt
    assert packet['front_prompt']['owner'] == 'assemble_front_prompt'

    marked = memory.consume_instruction_prompt(user_id='u1', packet=packet)
    assert marked['user'] == 2
    assert memory.assemble_unread_instruction_prompt(user_id='u1')['prompt_text'] == ''


def test_dispatch_injects_and_consumes_customer_instruction_memory(monkeypatch) -> None:
    captured: dict = {}
    consumed: list[dict] = []

    service = SimpleNamespace(
        assemble_unread_instruction_prompt=lambda **kwargs: _packet(),
        consume_instruction_prompt=lambda **kwargs: consumed.append(kwargs) or {'user': 1, 'group': 0},
    )
    monkeypatch.setattr(plugin_dispatch, 'configured_plugin_service', lambda name: service if name == 'memory' else None)
    monkeypatch.setattr(qqma_recharge_dispatcher.qqma_recharge_session_lifecycle, 'acquire_submission', lambda *a, **k: {'acquired': True})

    @contextmanager
    def submission_execution(*args, **kwargs):
        yield {'ok': True}

    monkeypatch.setattr(qqma_recharge_dispatcher.qqma_recharge_session_lifecycle, 'submission_execution', submission_execution)
    monkeypatch.setattr(qqma_recharge_dispatcher.qqma_recharge_session_lifecycle, 'bind_submission', lambda *a, **k: {'ok': True})

    def submit(content: str, **kwargs):
        captured['content'] = content
        captured['operator_user_id'] = kwargs['operator_user_id']
        return {'submitted': True, 'session_key': 'agent:qqmanageragent:qqma-recharge', 'run_id': 'run-1', 'reason': 'submitted_to_qqma_session'}

    monkeypatch.setattr(qqma_recharge_dispatcher, '_submit_to_recharge_session', submit)
    result = qqma_recharge_dispatcher.submit_recharge_dispatch(
        {
            'task_id': 'task-1',
            'source_order_id': 'order-1',
            'user_id': 'customer-1',
            'target_product_name': 'target',
            'recharge_flow_mode': 'autonomous_full_recharge_flow',
        },
        operator_user_id='operator-1',
    )
    assert result['submitted'] is True
    assert captured['content'].startswith('【临时记忆】')
    assert captured['operator_user_id'] == 'operator-1'
    assert consumed[0]['user_id'] == 'customer-1'


def test_tool_result_injects_next_unread_memory_without_second_owner(monkeypatch) -> None:
    class ToolModule:
        @staticmethod
        def run(action, payload):
            return {
                'meta': {'order_id': 'order-1'},
                '_openclaw_tool_result_bridge': {'text_payload': {'status': 'ok'}, 'images': []},
            }

    consumed: list[dict] = []
    monkeypatch.setattr(qqma_recharge_tool_runtime, 'load_recharge_tool_module', lambda: ToolModule())
    monkeypatch.setattr(qqma_recharge_tool_runtime.arsenal_orders, 'get_order', lambda order_id: {'user_id': 'customer-1'})
    service = SimpleNamespace(
        assemble_unread_instruction_prompt=lambda **kwargs: _packet(),
        consume_instruction_prompt=lambda **kwargs: consumed.append(kwargs) or {'user': 1, 'group': 0},
    )
    monkeypatch.setattr(plugin_dispatch, 'configured_plugin_service', lambda name: service if name == 'memory' else None)

    result = qqma_recharge_tool_runtime.run_recharge_tool_action('coordinate_click', {})
    text_payload = result['_openclaw_tool_result_bridge']['text_payload']
    assert text_payload['temporary_memory_prompt'].startswith('【临时记忆】')
    assert 'temporary_memory' not in result
    assert consumed[0]['user_id'] == 'customer-1'


def test_disabled_memory_does_not_inject_instruction_context(monkeypatch) -> None:
    from qqa_core.plugin_host import PluginHost
    from qqa_plugin_sdk.manifest import PluginManifest

    host = PluginHost(manifests=[PluginManifest(name='memory', module='plugins.memory.plugin', enabled=False)])
    monkeypatch.setattr(plugin_dispatch, '_PLUGIN_RUNTIME', host)
    assert qqma_recharge_dispatcher._unread_instruction_memory_packet('customer-1')['prompt_text'] == ''

    result = {'meta': {'order_id': 'order-1'}, '_openclaw_tool_result_bridge': {'text_payload': {'status': 'ok'}, 'images': []}}
    monkeypatch.setattr(qqma_recharge_tool_runtime.arsenal_orders, 'get_order', lambda _order_id: {'user_id': 'customer-1'})
    qqma_recharge_tool_runtime._attach_unread_instruction_temporary_memory(result)
    assert 'temporary_memory_prompt' not in result['_openclaw_tool_result_bridge']['text_payload']
    assert host.get_plugin('memory') is None


def test_dispatch_uses_enabled_host_memory_and_consumes_only_after_acceptance(tmp_path, monkeypatch) -> None:
    from qqa_core.plugin_host import PluginHost
    from qqa_plugin_sdk.manifest import PluginManifest

    host = PluginHost(manifests=[PluginManifest(name='memory', module='plugins.memory.plugin')])
    monkeypatch.setattr(plugin_dispatch, '_PLUGIN_RUNTIME', host)
    monkeypatch.setattr(user_recent_context, 'get_qqmanager_memory_root', lambda: tmp_path)
    user_recent_context.record_user_recent_context(
        'customer-1', group_id='', scene='private', role='user', text='授权完成后继续',
        message_id='9001', instruction_interaction=True,
    )
    monkeypatch.setattr(qqma_recharge_dispatcher.qqma_recharge_session_lifecycle, 'acquire_submission', lambda *a, **k: {'acquired': True})

    @contextmanager
    def submission_execution(*_args, **_kwargs):
        yield {'ok': True}

    monkeypatch.setattr(qqma_recharge_dispatcher.qqma_recharge_session_lifecycle, 'submission_execution', submission_execution)
    monkeypatch.setattr(qqma_recharge_dispatcher.qqma_recharge_session_lifecycle, 'bind_submission', lambda *a, **k: {'ok': True})
    sent = []
    monkeypatch.setattr(qqma_recharge_dispatcher, '_submit_to_recharge_session', lambda content, **kwargs: sent.append(content) or {'submitted': True, 'run_id': 'run-1'})
    result = qqma_recharge_dispatcher.submit_recharge_dispatch(
        {'task_id': 'task-1', 'source_order_id': 'order-1', 'user_id': 'customer-1'}, operator_user_id='operator-1',
    )
    assert result['submitted'] is True
    assert '授权完成后继续' in sent[0]
    assert host.get_service('memory').assemble_unread_instruction_prompt(user_id='customer-1')['prompt_text'] == ''


def test_failed_recharge_submission_does_not_consume_instruction_context(monkeypatch) -> None:
    consumed = []
    service = SimpleNamespace(
        assemble_unread_instruction_prompt=lambda **kwargs: _packet(),
        consume_instruction_prompt=lambda **kwargs: consumed.append(kwargs),
    )
    monkeypatch.setattr(plugin_dispatch, 'configured_plugin_service', lambda _name: service)
    monkeypatch.setattr(qqma_recharge_dispatcher.qqma_recharge_session_lifecycle, 'acquire_submission', lambda *a, **k: {'acquired': True})

    @contextmanager
    def submission_execution(*_args, **_kwargs):
        yield {'ok': True}

    monkeypatch.setattr(qqma_recharge_dispatcher.qqma_recharge_session_lifecycle, 'submission_execution', submission_execution)
    monkeypatch.setattr(qqma_recharge_dispatcher.qqma_recharge_session_lifecycle, 'bind_submission', lambda *a, **k: {'ok': True})
    monkeypatch.setattr(qqma_recharge_dispatcher, '_submit_to_recharge_session', lambda *_args, **_kwargs: {'submitted': False})
    result = qqma_recharge_dispatcher.submit_recharge_dispatch(
        {'task_id': 'task-1', 'source_order_id': 'order-1', 'user_id': 'customer-1'}, operator_user_id='operator-1',
    )
    assert result['submitted'] is False
    assert consumed == []
def test_recharge_submission_keeps_one_identity_across_retries(monkeypatch):
    from plugins.arsenal import qqma_recharge_dispatcher as dispatcher
    from qq_agent_service.app import model_backend

    seen = []
    def submit(payload, timeout_seconds):
        seen.append(dict(payload))
        return {'reason': 'persistent_unavailable'} if len(seen) == 1 else {'run_id': 'accepted', 'reply_suppressed': True}
    monkeypatch.setattr(model_backend, 'generate_reply', submit)
    monkeypatch.setattr(dispatcher, 'RECHARGE_SESSION_PERSISTENT_UNAVAILABLE_RETRY_DELAY_SECONDS', 0)
    result = dispatcher._submit_to_recharge_session('test', operator_user_id='operator', source_order_id='order')
    assert result['submitted'] is True
    assert len(seen) == 2
    assert seen[0]['idempotency_key'] == seen[1]['idempotency_key']
    assert seen[0]['idempotency_key'].startswith('arsenal-recharge:')
    dispatcher._submit_to_recharge_session('test', operator_user_id='operator', source_order_id='order')
    assert seen[2]['idempotency_key'] != seen[0]['idempotency_key']
