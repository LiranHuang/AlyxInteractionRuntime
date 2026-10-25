#!/usr/bin/env python3
from __future__ import annotations

import ast
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qqa_core import PluginHost, PluginRuntime
from qqa_plugin_sdk import PluginContext, PluginManifest, PluginResult, PluginResultType, PluginServices


def test_target_load_then_full_load_is_once_and_priority_ordered() -> None:
    import qqa_core.plugin_host as host_module

    calls: list[str] = []

    class Plugin:
        def __init__(self, name: str) -> None:
            self.name = name

        def setup(self, _services) -> None:
            calls.append(self.name)

    original = host_module.importlib.import_module

    class Module:
        pass

    def fake_import(name: str):
        module = Module()
        module.create_plugin = lambda _config, _services: Plugin(name)
        return module

    host_module.importlib.import_module = fake_import
    try:
        host = PluginHost([
            PluginManifest(name='late', module='late', priority=20),
            PluginManifest(name='target', module='target', priority=10),
            PluginManifest(name='disabled', module='disabled', enabled=False),
        ])
        assert host.get_service('late').name == 'late'
        assert calls == ['late']
        host.load()
        assert calls == ['late', 'target']
        assert [loaded.name for loaded in host.plugins] == ['target', 'late']
        host.load()
        assert calls == ['late', 'target']
    finally:
        host_module.importlib.import_module = original


def test_named_plugin_mapping_decision_is_thin_and_preserves_context() -> None:
    from app import main

    original = main._dispatch_named_plugin
    calls: list[tuple[str, str, dict]] = []
    decision = {'result': {'handled': True}}
    try:
        main._dispatch_named_plugin = lambda plugin, content, extras: calls.append((plugin, content, extras)) or {'decision': decision}
        result = main._named_plugin_mapping_decision(
            'non_at_business',
            'non_at_business.handle_non_at.v1',
            {'content': 'hello'},
            content='hello',
            context={'scene': 'group', 'group_id': 'g1'},
        )
        assert result == decision and result is not decision
        assert calls == [(
            'non_at_business',
            'hello',
            {
                'scene': 'group',
                'group_id': 'g1',
                '_qqa_internal_operation': 'non_at_business.handle_non_at.v1',
                '_qqa_internal_payload': {'content': 'hello'},
            },
        )]
        for routed in (None, {}, {'decision': None}, {'decision': []}):
            main._dispatch_named_plugin = lambda *_args, routed=routed: routed
            assert main._named_plugin_mapping_decision('test', 'test.operation.v1', {}) is None
        main._dispatch_named_plugin = lambda *_args: (_ for _ in ()).throw(RuntimeError('dispatch unavailable'))
        try:
            main._named_plugin_mapping_decision('test', 'test.operation.v1', {})
            raise AssertionError('named plugin helper must preserve caller exception handling')
        except RuntimeError as exc:
            assert str(exc) == 'dispatch unavailable'
    finally:
        main._dispatch_named_plugin = original


def test_equal_priority_target_load_converges_to_manifest_order() -> None:
    import qqa_core.plugin_host as host_module

    imported: list[str] = []
    dispatched: list[str] = []

    class Module:
        pass

    class Plugin:
        def __init__(self, name: str) -> None:
            self.name = name

        def on_message(self, _context):
            dispatched.append(self.name)
            if self.name == 'first':
                return PluginResult.pass_()
            return PluginResult.reply_('handled')

    original = host_module.importlib.import_module

    def fake_import(name: str):
        imported.append(name)
        module = Module()
        module.create_plugin = lambda _config, _services: Plugin(name)
        return module

    host_module.importlib.import_module = fake_import
    try:
        host = PluginHost([
            PluginManifest(name='first', module='first', priority=10),
            PluginManifest(name='second', module='second', priority=10),
        ])
        assert host.get_service('second').name == 'second'
        assert imported == ['second']
        assert [loaded.name for loaded in host.plugins] == ['second']
        assert host.get_service('first').name == 'first'
        assert [loaded.name for loaded in host.plugins] == ['first', 'second']
        host.load()
        assert imported == ['second', 'first']
        result = host.dispatch_message(PluginContext(content='ordinary dispatch'))
        assert result.type == PluginResultType.REPLY and result.plugin == 'second'
        assert dispatched == ['first', 'second']
    finally:
        host_module.importlib.import_module = original


def test_declared_dependency_loads_before_consumer_regardless_of_manifest_order() -> None:
    import qqa_core.plugin_host as host_module

    calls: list[str] = []

    class Plugin:
        def __init__(self, name: str) -> None:
            self.name = name
            self.service = self

        def setup(self, services) -> None:
            if self.name == 'consumer':
                assert services.plugin_service('provider').name == 'provider'
            calls.append(self.name)

    original = host_module.importlib.import_module

    class Module:
        pass

    def fake_import(name: str):
        module = Module()
        module.create_plugin = lambda _config, _services: Plugin(name)
        return module

    host_module.importlib.import_module = fake_import
    try:
        host = PluginHost([
            PluginManifest(name='consumer', module='consumer', priority=10, depends_on=['provider']),
            PluginManifest(name='provider', module='provider', priority=20),
        ])
        assert host.get_service('consumer').name == 'consumer'
        assert calls == ['provider', 'consumer']
        assert [loaded.name for loaded in host.plugins] == ['consumer', 'provider']
    finally:
        host_module.importlib.import_module = original


def test_invalid_dependency_graph_fails_closed() -> None:
    missing = PluginHost([
        PluginManifest(name='consumer', module='consumer', depends_on=['disabled']),
        PluginManifest(name='disabled', module='disabled', enabled=False),
    ])
    try:
        missing.get_service('consumer')
    except RuntimeError as exc:
        assert str(exc) == 'plugin_dependency_unavailable: consumer -> disabled'
    else:
        raise AssertionError('disabled dependency must fail closed')

    cycle = PluginHost([
        PluginManifest(name='first', module='first', depends_on=['second']),
        PluginManifest(name='second', module='second', depends_on=['first']),
    ])
    try:
        cycle.get_service('first')
    except RuntimeError as exc:
        assert str(exc).startswith('plugin_dependency_cycle:')
    else:
        raise AssertionError('dependency cycle must fail closed')


def test_event_broadcast_is_priority_ordered_enabled_only_and_failure_isolated() -> None:
    import qqa_core.plugin_host as host_module

    imported: list[str] = []
    received: list[str] = []
    audits: list[tuple[str, dict]] = []

    class Module:
        pass

    class Plugin:
        def __init__(self, name: str) -> None:
            self.name = name

        def on_event(self, event):
            received.append(self.name)
            assert event['event_type'] == 'test.event.v1'
            if self.name == 'broken':
                raise RuntimeError('expected listener failure')
            return PluginResult.handoff(plugin=self.name, payload={'seen': self.name})

    original = host_module.importlib.import_module

    def fake_import(name: str):
        assert name != 'disabled'
        imported.append(name)
        module = Module()
        module.create_plugin = lambda _config, _services: Plugin(name)
        return module

    host_module.importlib.import_module = fake_import
    try:
        host = PluginHost([
            PluginManifest(name='late', module='late', priority=30),
            PluginManifest(name='broken', module='broken', priority=20),
            PluginManifest(name='early', module='early', priority=10),
            PluginManifest(name='disabled', module='disabled', priority=1, enabled=False),
        ], services=PluginServices(logger=lambda event_type, payload: audits.append((event_type, payload))))
        runtime = PluginRuntime()
        runtime._host = host
        outcomes = runtime.emit_event({'event_type': 'test.event.v1'})
        assert imported == ['early', 'broken', 'late']
        assert received == ['early', 'broken', 'late']
        assert [item.plugin for item in outcomes] == ['early', 'broken', 'late']
        assert [item.result.type for item in outcomes] == [PluginResultType.HANDOFF, PluginResultType.ERROR, PluginResultType.HANDOFF]
        assert any(event_type == 'plugin_event_error' and payload['plugin'] == 'broken' for event_type, payload in audits)
    finally:
        host_module.importlib.import_module = original


def test_event_broadcast_uses_manifest_order_after_lazy_equal_priority_load() -> None:
    import qqa_core.plugin_host as host_module

    received: list[str] = []

    class Module:
        pass

    class Plugin:
        def __init__(self, name: str) -> None:
            self.name = name

        def on_event(self, _event):
            received.append(self.name)
            return PluginResult.handoff(plugin=self.name)

    original = host_module.importlib.import_module

    def fake_import(name: str):
        module = Module()
        module.create_plugin = lambda _config, _services: Plugin(name)
        return module

    host_module.importlib.import_module = fake_import
    try:
        host = PluginHost([
            PluginManifest(name='first', module='first', priority=10),
            PluginManifest(name='second', module='second', priority=10),
        ])
        assert host.get_service('second').name == 'second'
        outcomes = host.emit_event({'event_type': 'test.equal_priority.v1'})
        assert received == ['first', 'second']
        assert [item.plugin for item in outcomes] == ['first', 'second']
    finally:
        host_module.importlib.import_module = original


def test_domain_plugins_own_their_qqma_event_effects_and_audits() -> None:
    from plugins.meme_learning.plugin import MemeLearningPlugin
    from plugins.moderation.plugin import ModerationPlugin
    from plugins.proactive.plugin import ProactivePlugin

    audits: list[tuple[str, dict]] = []
    services = PluginServices(logger=lambda event_type, payload: audits.append((event_type, payload)))

    proactive = ProactivePlugin(services=services)
    inbound: dict = {}
    proactive.record_inbound_activity = lambda **kwargs: inbound.update(kwargs)
    assert proactive.on_event({'event_type': 'qqa.inbound_activity.v1', 'payload': {'scene': 'group', 'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1', 'text': 'hello'}}).type == PluginResultType.HANDOFF
    assert inbound == {'route_scene': 'group', 'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1', 'text': 'hello'}

    meme = MemeLearningPlugin(services=services)
    observed: dict = {}
    meme.observe_qqma_metadata = lambda metadata, **kwargs: observed.update({'metadata': metadata, **kwargs}) or {'accepted': True}
    result = meme.on_event({'event_type': 'qqa.qqma_metadata_observed.v1', 'payload': {'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1', 'text': 'hello', 'metadata': {'x': 1}}})
    assert result.type == PluginResultType.HANDOFF and result.payload == {'learning': {'accepted': True}}
    assert observed == {'metadata': {'x': 1}, 'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1', 'text': 'hello'}

    moderation = ModerationPlugin(services=services)
    applied: dict = {}
    moderation.apply_actions = lambda actions, **kwargs: applied.update({'actions': actions, **kwargs}) or [{'action': 'mute'}]
    result = moderation.on_event({'event_type': 'qqa.qqma_moderation_actions.v1', 'payload': {'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1', 'actions': [{'action': 'mute'}], 'dry_run': True}})
    assert result.type == PluginResultType.HANDOFF and result.payload == {'results': [{'action': 'mute'}]}
    assert applied == {'actions': [{'action': 'mute'}], 'group_id': 'g1', 'source_user_id': 'u1', 'source_message_id': 'm1', 'dry_run': True}
    assert {event_type for event_type, _payload in audits} >= {'meme_learning_qqma_metadata_observed', 'qqma_moderation_actions_applied'}


def test_router_only_emits_generic_events_for_plugin_owned_effects() -> None:
    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    for forbidden in ('record_inbound_activity(', 'observe_qqma_metadata(', '.apply_actions('):
        assert forbidden not in source, forbidden
    for event_type in ('qqa.inbound_activity.v1', 'qqa.qqma_metadata_observed.v1', 'qqa.qqma_moderation_actions.v1'):
        assert event_type in source, event_type
    assert 'def emit_plugin_event(' in source


def test_prompt_fragments_use_named_plugin_operations_and_preserve_safe_fallbacks() -> None:
    from qq_agent_service.app import router

    calls: list[tuple[str, str, dict]] = []
    original = router._route_named_plugin

    def fake_route(name, _content, context):
        operation = context['_qqa_internal_operation']
        payload = context['_qqa_internal_payload']
        calls.append((name, operation, payload))
        if operation == 'moderation.qqma_prompt_capability.v1':
            return {'decision': {'moderation_capability': {'supported': True}}}
        return {'decision': {'meme_learning_prompt_context': 'meme prompt'}}

    router._route_named_plugin = fake_route
    try:
        capability, meme_context = router._prompt_plugin_fragments('g1')
        assert capability == {'supported': True}
        assert meme_context == 'meme prompt'
        assert calls == [
            ('moderation', 'moderation.qqma_prompt_capability.v1', {}),
            ('meme_learning', 'meme_learning.qqma_prompt_context.v1', {'group_id': 'g1', 'limit': 8}),
        ]
        router._route_named_plugin = lambda *_args, **_kwargs: {'decision': {'moderation_capability': 'bad', 'meme_learning_prompt_context': ['bad']}}
        capability, meme_context = router._prompt_plugin_fragments('g1')
        assert capability is None and meme_context == ''
        calls.clear()
        router._route_named_plugin = fake_route
        capability, meme_context = router._prompt_plugin_fragments('')
        assert capability is None and meme_context == 'meme prompt'
        assert calls == [('meme_learning', 'meme_learning.qqma_prompt_context.v1', {'group_id': '', 'limit': 8})]
    finally:
        router._route_named_plugin = original


def test_prompt_fragment_operations_are_plugin_owned() -> None:
    from plugins.meme_learning.plugin import MemeLearningPlugin
    from plugins.moderation.plugin import ModerationPlugin

    moderation = ModerationPlugin()
    moderation.moderation_capability = lambda: {'can_mute': True}
    result = moderation.on_message(PluginContext(content='', extras={'_qqa_internal_operation': 'moderation.qqma_prompt_capability.v1'})).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'moderation_capability': {'can_mute': True}}
    meme = MemeLearningPlugin()
    meme.prompt_context = lambda *, group_id, limit: f'{group_id}:{limit}'
    result = meme.on_message(PluginContext(content='', extras={'_qqa_internal_operation': 'meme_learning.qqma_prompt_context.v1', '_qqa_internal_payload': {'group_id': 'g1', 'limit': 8}})).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'meme_learning_prompt_context': 'g1:8'}
    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    assert "_plugin_service('moderation')" not in source
    assert "_plugin_service('meme_learning')" not in source


def test_meme_learning_management_operation_is_plugin_owned_and_fails_closed() -> None:
    from fastapi import HTTPException
    from app import main
    from plugins.meme_learning.plugin import MemeLearningPlugin

    plugin = MemeLearningPlugin()
    request = {'action': 'list', 'actor_user_id': 'owner'}
    plugin.run_action = lambda received: {'ok': True, 'action': received['action']}
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'meme_learning.management_action.v1',
        '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'outcome': 'success', 'result': {'ok': True, 'action': 'list'}}
    plugin.run_action = lambda _received: (_ for _ in ()).throw(PermissionError('owner_required'))
    denied = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'meme_learning.management_action.v1',
        '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(denied, dict) and denied['decision'] == {'outcome': 'denied', 'detail': 'owner_required'}
    plugin.run_action = lambda _received: (_ for _ in ()).throw(ValueError('bad action'))
    bad_request = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'meme_learning.management_action.v1',
        '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(bad_request, dict) and bad_request['decision'] == {'outcome': 'bad_request', 'detail': 'bad action'}
    for producer in (
        lambda _received: (_ for _ in ()).throw(RuntimeError('state failure')),
        lambda _received: 'malformed result',
    ):
        plugin.run_action = producer
        failed = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': 'meme_learning.management_action.v1',
            '_qqa_internal_payload': {'request': request},
        })).to_legacy()
        assert isinstance(failed, dict) and failed['decision'] == {'outcome': 'failed'}

    class JsonRequest:
        def __init__(self, body: dict):
            self.body = body

        async def json(self):
            return self.body

    original = main._meme_learning_management_decision
    captured: list[dict] = []
    try:
        main._meme_learning_management_decision = lambda received: captured.append(dict(received)) or {'outcome': 'success', 'result': {'ok': True, 'action': 'list'}}
        assert asyncio.run(main.internal_leon_meme_action(JsonRequest({'action': 'list', '_private': 'must_not_reach_plugin'}))) == {'ok': True, 'action': 'list'}
        assert captured == [{'action': 'list'}]
        for decision, code, detail in (
            ({'outcome': 'denied', 'detail': 'capture_signal_plugin_only'}, 403, 'capture_signal_plugin_only'),
            ({'outcome': 'bad_request', 'detail': 'unsupported_action:nope'}, 400, 'unsupported_action:nope'),
            (None, 500, 'meme_learning_action_failed'),
            ({'outcome': 'failed'}, 500, 'meme_learning_action_failed'),
            ({'outcome': 'success', 'result': 'malformed'}, 500, 'meme_learning_action_failed'),
        ):
            main._meme_learning_management_decision = lambda _received, decision=decision: decision
            try:
                asyncio.run(main.internal_leon_meme_action(JsonRequest({'action': 'list'})))
                raise AssertionError('non-success meme-learning decision must not reach HTTP success')
            except HTTPException as exc:
                assert exc.status_code == code and exc.detail == detail
    finally:
        main._meme_learning_management_decision = original
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    assert "_plugin_route_service('meme_learning')" not in source
    endpoint = next(node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.AsyncFunctionDef) and node.name == 'internal_leon_meme_action')
    assert not any(isinstance(node, ast.Attribute) and node.attr == 'run_action' for node in ast.walk(endpoint))


def test_wotb_soft_route_operations_are_plugin_owned() -> None:
    from app import main
    from plugins.wotb.plugin import WOTB_JOIN_CARD_GAME_ID_CANDIDATES_OPERATION, WotbPlugin

    plugin = WotbPlugin()
    plugin.service.binding_for_user = lambda user_id: {'user_id': user_id}
    plugin.service.handle_priority = lambda content, context: {'handled': True, 'reply': content + context['group_id']}
    plugin.service.looks_like_command = lambda text, context: text == context['content']
    plugin.service.extract_game_id_candidates_from_card = lambda text: ['_BA_Ushio_Noa_'] if text == 'card raw' else []
    cases = [
        ('wotb.binding_lookup.v1', {'user_id': 'u1'}, {'binding': {'user_id': 'u1'}}),
        ('wotb.priority_handle.v1', {'content': 'x', 'context': {'group_id': 'g1'}}, {'result': {'handled': True, 'reply': 'xg1'}}),
        ('wotb.command_classification.v1', {'text': 'x', 'context': {'content': 'x'}}, {'matches': True}),
    ]
    for operation, payload, expected in cases:
        result = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': operation, '_qqa_internal_payload': payload})).to_legacy()
        assert isinstance(result, dict) and result['decision'] == expected
    card_result = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': WOTB_JOIN_CARD_GAME_ID_CANDIDATES_OPERATION, '_qqa_internal_payload': {'text': 'card raw'}})).to_legacy()
    assert isinstance(card_result, dict) and card_result['decision'] == {'candidates': ['_BA_Ushio_Noa_']}

    priority_context = {'scene': 'group', 'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1', 'content': '确认绑定'}
    original_dispatch = main._dispatch_named_plugin
    calls: list[tuple] = []
    try:
        main._dispatch_named_plugin = lambda name, content, payload: calls.append((name, content, payload)) or {'decision': {'result': {'handled': True, 'reply': '已确认'}}}
        assert main._wotb_priority_handle('确认绑定', priority_context) == {'handled': True, 'reply': '已确认'}
        assert calls == [('wotb', '', {
            '_qqa_internal_operation': 'wotb.priority_handle.v1',
            '_qqa_internal_payload': {'content': '确认绑定', 'context': priority_context},
        })]
        for returned in (None, {}, {'decision': {}}, {'decision': {'result': 'bad'}}, {'decision': {'result': []}}):
            main._dispatch_named_plugin = lambda *_args, returned=returned: returned
            assert main._wotb_priority_handle('确认绑定', priority_context) is None
        main._dispatch_named_plugin = lambda *_args: (_ for _ in ()).throw(RuntimeError('priority unavailable'))
        try:
            main._wotb_priority_handle('确认绑定', priority_context)
            raise AssertionError('priority dispatch failures must reach the existing caller audit')
        except RuntimeError as exc:
            assert str(exc) == 'priority unavailable'
    finally:
        main._dispatch_named_plugin = original_dispatch
    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    assert '.binding_for_user(' not in source
    assert '.handle_priority(' not in source
    assert '.looks_like_command(' not in source
    main_source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    main_tree = ast.parse(main_source)
    handler = next(node for node in ast.walk(main_tree) if isinstance(node, ast.FunctionDef) and node.name == '_wotb_priority_handle')
    assert not any(isinstance(node, ast.Attribute) and node.attr == 'handle_priority' for node in ast.walk(handler))
    inbound = next(node for node in ast.walk(main_tree) if isinstance(node, ast.FunctionDef) and node.name == '_process_snowluma_message_async')
    assert '.handle_priority(' not in ast.get_source_segment(main_source, inbound)
    retired = {
        '_wotb_join_card_game_id_candidates',
        'parse_join_request_comment',
        'extract_game_id_candidates_from_join_answer',
        '_join_wotb_identity_cfg',
        '_division_from_hint_or_clan',
        '_snowluma_api_call',
        'is_snowluma_success',
    }
    main_functions = {node.name for node in ast.walk(main_tree) if isinstance(node, ast.FunctionDef)}
    assert not (retired & main_functions)


def test_team_match_due_task_processing_is_plugin_owned_and_nonblocking() -> None:
    from app import main
    from plugins.team_match.plugin import TeamMatchPlugin

    plugin = TeamMatchPlugin()
    due_context = {'scene': 'group', 'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1', 'content': 'hello'}
    seen: list[dict] = []
    plugin.service.process_due_tasks = lambda received: seen.append(dict(received))
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'team_match.due_task_processing.v1',
        '_qqa_internal_payload': {'context': due_context},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'processed': True}
    assert seen == [due_context]
    plugin.service.process_due_tasks = lambda _received: (_ for _ in ()).throw(RuntimeError('due-task failure'))
    failed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'team_match.due_task_processing.v1',
        '_qqa_internal_payload': {'context': due_context},
    })).to_legacy()
    malformed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'team_match.due_task_processing.v1',
        '_qqa_internal_payload': {'context': 'bad'},
    })).to_legacy()
    assert isinstance(failed, dict) and failed['decision'] == {'outcome': 'failed'}
    assert isinstance(malformed, dict) and malformed['decision'] == {'outcome': 'failed'}

    original_dispatch = main._dispatch_named_plugin
    original_audit = main.audit
    calls: list[tuple] = []
    audits: list[tuple] = []
    try:
        main._dispatch_named_plugin = lambda name, content, payload: calls.append((name, content, payload)) or {'decision': {'processed': True}}
        main._process_team_match_due_tasks(due_context)
        assert calls == [('team_match', '', {
            '_qqa_internal_operation': 'team_match.due_task_processing.v1',
            '_qqa_internal_payload': {'context': due_context},
        })]
        for returned in (None, {'decision': {}}, {'decision': {'outcome': 'failed'}}):
            main._dispatch_named_plugin = lambda *_args, returned=returned: returned
            main._process_team_match_due_tasks(due_context)
        main.audit = lambda event_type, payload: audits.append((event_type, payload))
        main._dispatch_named_plugin = lambda *_args: (_ for _ in ()).throw(RuntimeError('dispatch failure'))
        main._process_team_match_due_tasks(due_context)
        assert audits == [('team_match_due_task_failed', {'group_id': 'g1', 'user_id': 'u1', 'error': 'dispatch failure'})]
    finally:
        main._dispatch_named_plugin = original_dispatch
        main.audit = original_audit
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    process = next(node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.FunctionDef) and node.name == '_process_team_match_due_tasks')
    assert not any(isinstance(node, ast.Attribute) and node.attr == 'process_due_tasks' for node in ast.walk(process))
    assert "_plugin_route_service('team_match')" not in ast.get_source_segment(source, process)


def test_team_match_keyword_classification_uses_named_plugin_strictly() -> None:
    from app import main

    full_context = {'scene': 'group', 'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1', 'content': '我来'}
    queue_context = {'scene': 'group', 'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1'}
    original = main._dispatch_named_plugin
    calls: list[tuple] = []
    try:
        main._dispatch_named_plugin = lambda name, content, payload: calls.append((name, content, payload)) or {'decision': {'keyword_hit': True}}
        assert main._team_match_keyword_hit('我来', full_context) is True
        assert main._team_match_keyword_hit('我来', queue_context) is True
        assert calls == [
            ('team_match', '', {'_qqa_internal_operation': 'team_match.keyword_classification.v1', '_qqa_internal_payload': {'text': '我来', 'context': full_context}}),
            ('team_match', '', {'_qqa_internal_operation': 'team_match.keyword_classification.v1', '_qqa_internal_payload': {'text': '我来', 'context': queue_context}}),
        ]
        for returned in (
            None,
            {},
            {'decision': {}},
            {'decision': {'keyword_hit': False}},
            {'decision': {'keyword_hit': 'true'}},
            {'decision': {'keyword_hit': 1}},
            {'decision': {'keyword_hit': []}},
        ):
            main._dispatch_named_plugin = lambda *_args, returned=returned: returned
            assert main._team_match_keyword_hit('我来', queue_context) is False
        main._dispatch_named_plugin = lambda *_args: (_ for _ in ()).throw(RuntimeError('classifier unavailable'))
        try:
            main._team_match_keyword_hit('我来', queue_context)
            raise AssertionError('caller-specific audit must receive named-dispatch failures')
        except RuntimeError as exc:
            assert str(exc) == 'classifier unavailable'
    finally:
        main._dispatch_named_plugin = original
    assert 'active_newcomer_followup' not in (ROOT / 'app' / 'main.py').read_text(encoding='utf-8')
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    assert "_plugin_route_service('team_match')" not in source
    assert '.is_keyword_message(' not in source
    assert 'if _team_match_keyword_hit(clean_content, tm_ctx):' in source
    assert "team_match_keyword_hit = _team_match_keyword_hit(text, {" in source


def test_wotb_security_operations_fail_closed_and_reject_truthy_malformed_values() -> None:
    from qq_agent_service.app import router
    from plugins.wotb.plugin import WotbPlugin

    plugin = WotbPlugin()
    plugin.service.is_identity_bypass_command_text = lambda text: text == '确认绑定'
    plugin.service.chat_gate_identity_check = lambda context, content: {'allowed': content == context['content']}
    bypass = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': 'wotb.identity_bypass_classification.v1', '_qqa_internal_payload': {'text': '确认绑定'}})).to_legacy()
    gate = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': 'wotb.chat_gate_identity_check.v1', '_qqa_internal_payload': {'context': {'user_id': 'u1', 'content': 'x'}, 'content': 'x'}})).to_legacy()
    assert isinstance(bypass, dict) and bypass['decision'] == {'bypass': True}
    assert isinstance(gate, dict) and gate['decision'] == {'gate': {'allowed': True}}

    original = router._route_named_plugin
    try:
        router._route_named_plugin = lambda *_args, **_kwargs: {'decision': {'bypass': 'true'}}
        assert router._wotb_identity_bypass('确认绑定') is False
        router._route_named_plugin = lambda *_args, **_kwargs: {'decision': {'bypass': True}}
        assert router._wotb_identity_bypass('确认绑定') is True
        router._route_named_plugin = lambda *_args, **_kwargs: {'decision': {'gate': 'bad'}}
        assert router._wotb_chat_gate_decision({'user_id': 'u1'}, 'x') is None
        router._route_named_plugin = lambda *_args, **_kwargs: None
        assert router._wotb_identity_bypass('确认绑定') is False
        assert router._wotb_chat_gate_decision({'user_id': 'u1'}, 'x') is None
    finally:
        router._route_named_plugin = original

    def invoke_gate(gate_result: dict | None) -> tuple[str, list[dict], list[bool]]:
        original_gate = router._wotb_chat_gate_decision
        original_feature = router.is_feature_enabled
        original_bypass = router._is_chat_gate_bypass
        original_model = router.generate_model_reply
        model_calls: list[bool] = []
        try:
            router._wotb_chat_gate_decision = lambda *_args, **_kwargs: gate_result
            router.is_feature_enabled = lambda _group_id, feature: feature == 'chat_gate'
            router._is_chat_gate_bypass = lambda *_args, **_kwargs: False
            router.generate_model_reply = lambda *_args, **_kwargs: model_calls.append(True) or {'reply': 'MODEL_MUST_NOT_RUN'}
            reply, events = router.handle_message(
                'group', 'u1', 'g1', 'ordinary question',
                message_id='wotb-gate-closed', raw_text='ordinary question',
                message_segments=[{'type': 'at', 'data': {'qq': '2267236706'}}],
                dry_run=True,
            )
            return reply, events, model_calls
        finally:
            router._wotb_chat_gate_decision = original_gate
            router.is_feature_enabled = original_feature
            router._is_chat_gate_bypass = original_bypass
            router.generate_model_reply = original_model

    reply, _events, model_calls = invoke_gate(None)
    assert reply == '身份验证服务暂不可用，请稍后再试。'
    assert model_calls == []
    reply, _events, model_calls = invoke_gate({'allowed': False, 'reply': '请先完成绑定喵。'})
    assert reply == '请先完成绑定喵。'
    assert model_calls == []
    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    assert '.is_identity_bypass_command_text(' not in source
    assert '.chat_gate_identity_check(' not in source
    assert "_plugin_service('wotb')" not in source


def test_help_command_classification_is_plugin_owned_and_fails_closed() -> None:
    from qq_agent_service.app import router
    from plugins.help.plugin import HelpPlugin

    plugin = HelpPlugin()
    seen_text: list[str] = []
    plugin.service.is_help_command = lambda text: seen_text.append(text) or text == 'help'
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'help.command_classification.v1',
        '_qqa_internal_payload': {'text': 'help'},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'is_help': True}
    assert seen_text == ['help']

    original = router._route_named_plugin
    try:
        router._route_named_plugin = lambda *_args, **_kwargs: {'decision': {'is_help': 'true'}}
        assert router._is_help_command('help', []) is False
        router._route_named_plugin = lambda *_args, **_kwargs: {'decision': {'is_help': True}}
        assert router._is_help_command('help', []) is True
        router._route_named_plugin = lambda *_args, **_kwargs: {'decision': {'is_help': 1}}
        assert router._is_help_command('help', []) is False
        router._route_named_plugin = lambda *_args, **_kwargs: None
        assert router._is_help_command('help', []) is False
    finally:
        router._route_named_plugin = original
    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    assert "_plugin_service('help')" not in source
    assert '.is_help_command(' not in source


def test_team_match_keyword_classification_is_plugin_owned_and_fails_closed() -> None:
    from qq_agent_service.app import router
    from plugins.team_match.plugin import TeamMatchPlugin

    plugin = TeamMatchPlugin()
    seen: list[tuple[str, dict]] = []
    plugin.service.is_keyword_message = lambda text, context: seen.append((text, context)) or text == '我来'
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'team_match.keyword_classification.v1',
        '_qqa_internal_payload': {'text': '我来', 'context': {'scene': 'group', 'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1'}},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'keyword_hit': True}
    assert seen == [('我来', {'scene': 'group', 'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1'})]

    original = router._route_named_plugin
    try:
        router._route_named_plugin = lambda *_args, **_kwargs: {'decision': {'keyword_hit': 'true'}}
        assert router._request_plugin_decision('team_match', 'team_match.keyword_classification.v1', {'text': '我来'}) == {'keyword_hit': 'true'}
        router._route_named_plugin = lambda *_args, **_kwargs: None
        assert router._request_plugin_decision('team_match', 'team_match.keyword_classification.v1', {'text': '我来'}) is None
    finally:
        router._route_named_plugin = original
    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    assert "_plugin_service('team_match')" not in source
    assert '.is_keyword_message(' not in source


def test_pdf_context_extraction_is_plugin_owned_and_malformed_results_are_ignored() -> None:
    from qq_agent_service.app import router
    from plugins.pdf_reader.plugin import PdfReaderPlugin

    plugin = PdfReaderPlugin()
    seen: list[tuple[str, dict]] = []
    plugin.extract_context = lambda content, context: seen.append((content, context)) or {'prompt': 'PDF prompt', 'source_name': 'a.pdf', 'mode': 'text'}
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'pdf_reader.extract_context.v1',
        '_qqa_internal_payload': {'content': 'read this', 'context': {'scene': 'group', 'message_id': 'm1'}},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision']['pdf_context']['prompt'] == 'PDF prompt'
    assert seen == [('read this', {'scene': 'group', 'message_id': 'm1'})]
    original = router._route_named_plugin
    try:
        router._route_named_plugin = lambda *_args, **_kwargs: {'decision': {'pdf_context': 'bad'}}
        assert router._request_plugin_decision('pdf_reader', 'pdf_reader.extract_context.v1', {'content': 'x'}) == {'pdf_context': 'bad'}
        router._route_named_plugin = lambda *_args, **_kwargs: None
        assert router._request_plugin_decision('pdf_reader', 'pdf_reader.extract_context.v1', {'content': 'x'}) is None
    finally:
        router._route_named_plugin = original
    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    assert "_plugin_service('pdf_reader')" not in source
    assert '.extract_context(' not in source


def test_arsenal_private_route_operations_are_plugin_owned_and_fail_closed() -> None:
    from qq_agent_service.app import router
    from plugins.arsenal.plugin import ArsenalPlugin

    plugin = ArsenalPlugin()
    plugin.service.match_explicit_product_names = lambda text, user_id: [{'name': text, 'user_id': user_id}, 'invalid']
    plugin.service.is_passthrough_chat = lambda user_id: user_id == 'chat-user'
    plugin.service.private_main_menu = lambda user_id: {'reply': f'menu:{user_id}', 'auto_chat': {'activated': True}}
    cases = [
        ('arsenal.explicit_product_match.v1', {'text': '进阶战令', 'user_id': 'u1'}, {'products': [{'name': '进阶战令', 'user_id': 'u1'}]}),
        ('arsenal.private_passthrough_classification.v1', {'user_id': 'chat-user'}, {'passthrough': True}),
        ('arsenal.private_main_menu.v1', {'user_id': 'u1'}, {'menu': {'reply': 'menu:u1', 'auto_chat': {'activated': True}}}),
    ]
    for operation, payload, expected in cases:
        result = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': operation, '_qqa_internal_payload': payload,
        })).to_legacy()
        assert isinstance(result, dict) and result['decision'] == expected

    original = router._route_named_plugin
    try:
        router._route_named_plugin = lambda *_args, **_kwargs: {'decision': {'products': [{'name': 'ok'}, 'bad', 3]}}
        assert router._arsenal_explicit_product_matches('x', 'u1') == [{'name': 'ok'}]
        router._route_named_plugin = lambda *_args, **_kwargs: {'decision': {'products': {'name': 'bad'}}}
        assert router._arsenal_explicit_product_matches('x', 'u1') == []
        router._route_named_plugin = lambda *_args, **_kwargs: {'decision': {'passthrough': False}}
        assert router._arsenal_private_passthrough('u1') is False
        router._route_named_plugin = lambda *_args, **_kwargs: {'decision': {'passthrough': 'false'}}
        assert router._arsenal_private_passthrough('u1') is None
        router._route_named_plugin = lambda *_args, **_kwargs: {'decision': {'menu': {'reply': 'menu', 'auto_chat': {'activated': True}}}}
        assert router._arsenal_private_main_menu('u1') == {'reply': 'menu', 'auto_chat': {'activated': True}}
        router._route_named_plugin = lambda *_args, **_kwargs: {'decision': {'menu': 'bad'}}
        assert router._arsenal_private_main_menu('u1') is None
    finally:
        router._route_named_plugin = original
    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    assert "_plugin_service('arsenal')" not in source
    assert '.match_explicit_product_names(' not in source
    assert '.is_passthrough_chat(' not in source
    assert '.private_main_menu(' not in source


def test_arsenal_record_catalog_product_is_plugin_owned_and_fails_closed() -> None:
    from fastapi import HTTPException
    from app import main
    from plugins.arsenal.plugin import ArsenalPlugin

    plugin = ArsenalPlugin()
    request = {'sku': 'sku-1', 'name': '商品'}
    seen: list[dict] = []
    plugin.service.record_catalog_product = lambda received: seen.append(dict(received)) or {'ok': True, 'recorded': True, 'run_id': 'r1'}
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.record_catalog_product.v1',
        '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'outcome': 'success', 'result': {'ok': True, 'recorded': True, 'run_id': 'r1'}}
    assert seen == [request]
    for producer in (
        lambda _received: 'malformed result',
    ):
        plugin.service.record_catalog_product = producer
        failed = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': 'arsenal.record_catalog_product.v1',
            '_qqa_internal_payload': {'request': request},
        })).to_legacy()
        assert isinstance(failed, dict) and failed['decision'] == {'outcome': 'failed'}

    plugin.service.record_catalog_product = lambda _received: (_ for _ in ()).throw(RuntimeError('recording failure'))
    service_failed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.record_catalog_product.v1',
        '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(service_failed, dict) and service_failed['decision'] == {
        'outcome': 'failed', 'detail': 'recording failure', 'error_type': 'RuntimeError',
    }

    class JsonRequest:
        def __init__(self, body):
            self.body = body

        async def json(self):
            return self.body

    original = main._arsenal_record_catalog_product_decision
    original_dispatch = main._dispatch_named_plugin
    captured: list[dict] = []
    try:
        main._arsenal_record_catalog_product_decision = lambda body: captured.append(dict(body)) or {'outcome': 'success', 'result': {'ok': True, 'recorded': True, 'run_id': 'r1'}}
        assert asyncio.run(main.internal_recording_product(JsonRequest(request))) == {'ok': True, 'result': {'ok': True, 'recorded': True, 'run_id': 'r1'}}
        assert captured == [request]
        assert asyncio.run(main.internal_recording_product(JsonRequest(['not-an-object']))) == {'ok': True, 'result': {'ok': True, 'recorded': True, 'run_id': 'r1'}}
        assert captured[-1] == {}
        for decision in (
            None,
            {'outcome': 'failed'},
            {'outcome': 'failed', 'detail': 'arbitrary'},
            {'outcome': 'failed', 'detail': 'arbitrary', 'error_type': ''},
            {'outcome': 'failed', 'detail': 'arbitrary', 'error_type': []},
            {'outcome': 'success', 'result': 'malformed'},
        ):
            main._arsenal_record_catalog_product_decision = lambda _body, decision=decision: decision
            try:
                asyncio.run(main.internal_recording_product(JsonRequest(request)))
                raise AssertionError('invalid Arsenal recording decision must fail closed')
            except HTTPException as exc:
                assert exc.status_code == 500 and exc.detail == 'arsenal_recording_product_failed'
        main._arsenal_record_catalog_product_decision = lambda _body: (_ for _ in ()).throw(RuntimeError('dispatch failure'))
        try:
            asyncio.run(main.internal_recording_product(JsonRequest(request)))
            raise AssertionError('dispatch errors must retain the endpoint failure path')
        except HTTPException as exc:
            assert exc.status_code == 500 and exc.detail == 'dispatch failure'

        cross_boundary_plugin = ArsenalPlugin()
        long_failure = 'x' * 400
        cross_boundary_plugin.service.record_catalog_product = lambda _received: (_ for _ in ()).throw(RuntimeError(long_failure))
        main._dispatch_named_plugin = lambda _name, _content, extras: cross_boundary_plugin.on_message(
            PluginContext(content='', extras=extras)
        ).to_legacy()
        main._arsenal_record_catalog_product_decision = original
        try:
            asyncio.run(main.internal_recording_product(JsonRequest(request)))
            raise AssertionError('real plugin recording failures must reach the bounded endpoint error path')
        except HTTPException as exc:
            assert exc.status_code == 500 and exc.detail == long_failure[:300]
    finally:
        main._arsenal_record_catalog_product_decision = original
        main._dispatch_named_plugin = original_dispatch
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    endpoint = next(node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.AsyncFunctionDef) and node.name == 'internal_recording_product')
    assert "_plugin_route_service('arsenal')" not in ast.get_source_segment(source, endpoint)
    assert not any(isinstance(node, ast.Attribute) and node.attr == 'record_catalog_product' for node in ast.walk(endpoint))


def test_arsenal_admin_catalog_is_plugin_owned_and_fails_closed() -> None:
    from fastapi import HTTPException
    from app import main
    from plugins.arsenal.plugin import ArsenalPlugin

    plugin = ArsenalPlugin()
    expected = {
        'categories': [{'id': 'tank', 'label': '坦克'}],
        'products': [{'sku': 'sku-1', 'name': '商品'}],
        'shop_front': {'version': 1, 'products': []},
    }
    plugin.service.admin_catalog = lambda: expected
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.admin_catalog.v1', '_qqa_internal_payload': {},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'outcome': 'success', 'result': expected}
    plugin.service.admin_catalog = lambda: 'malformed result'
    malformed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.admin_catalog.v1', '_qqa_internal_payload': {},
    })).to_legacy()
    assert isinstance(malformed, dict) and malformed['decision'] == {'outcome': 'failed'}
    plugin.service.admin_catalog = lambda: (_ for _ in ()).throw(RuntimeError('catalog failure'))
    service_failed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.admin_catalog.v1', '_qqa_internal_payload': {},
    })).to_legacy()
    assert isinstance(service_failed, dict) and service_failed['decision'] == {
        'outcome': 'failed', 'detail': 'catalog failure', 'error_type': 'RuntimeError',
    }

    request = object()
    original = main._arsenal_admin_catalog_decision
    original_dispatch = main._dispatch_named_plugin
    original_ensure = main.ensure_admin_request
    authorized: list[object] = []
    try:
        main.ensure_admin_request = lambda received: authorized.append(received)
        main._arsenal_admin_catalog_decision = lambda: {'outcome': 'success', 'result': expected}
        assert asyncio.run(main.admin_arsenal_catalog(request)) == expected
        assert authorized == [request]
        for decision in (
            {'outcome': 'failed'},
            {'outcome': 'failed', 'detail': 'arbitrary', 'error_type': 'RuntimeError'},
            {'outcome': 'success', 'result': 'malformed'},
        ):
            main._arsenal_admin_catalog_decision = lambda decision=decision: decision
            try:
                asyncio.run(main.admin_arsenal_catalog(request))
                raise AssertionError('invalid admin catalog decision must fail closed')
            except HTTPException as exc:
                assert exc.status_code == 500 and exc.detail == 'arsenal_admin_catalog_failed'
        main._arsenal_admin_catalog_decision = lambda: None
        try:
            asyncio.run(main.admin_arsenal_catalog(request))
            raise AssertionError('missing admin catalog plugin must remain unavailable')
        except HTTPException as exc:
            assert exc.status_code == 503 and exc.detail == 'arsenal_plugin_unavailable'

        cross_boundary_plugin = ArsenalPlugin()
        cross_boundary_plugin.service.admin_catalog = lambda: (_ for _ in ()).throw(RuntimeError('x' * 400))
        main._arsenal_admin_catalog_decision = original
        main._dispatch_named_plugin = lambda _name, _content, extras: cross_boundary_plugin.on_message(
            PluginContext(content='', extras=extras)
        ).to_legacy()
        try:
            asyncio.run(main.admin_arsenal_catalog(request))
            raise AssertionError('plugin failures must not expose admin catalog exception details')
        except HTTPException as exc:
            assert exc.status_code == 500 and exc.detail == 'arsenal_admin_catalog_failed'
    finally:
        main._arsenal_admin_catalog_decision = original
        main._dispatch_named_plugin = original_dispatch
        main.ensure_admin_request = original_ensure
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    endpoint = next(node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.AsyncFunctionDef) and node.name == 'admin_arsenal_catalog')
    assert "_plugin_route_service('arsenal')" not in ast.get_source_segment(source, endpoint)
    assert not any(isinstance(node, ast.Attribute) and node.attr == 'admin_catalog' for node in ast.walk(endpoint))


def test_arsenal_admin_product_delete_is_plugin_owned_and_fails_closed() -> None:
    from fastapi import HTTPException
    from app import main
    from plugins.arsenal.plugin import ArsenalPlugin

    plugin = ArsenalPlugin()
    success_receipt = {'ok': True, 'sku': 'sku-1', 'removed': True}
    plugin.service.delete_admin_product = lambda sku: success_receipt if sku == 'sku-1' else {'ok': True, 'sku': sku, 'removed': False}
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.admin_product_delete.v1',
        '_qqa_internal_payload': {'request': {'sku': 'sku-1'}},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'outcome': 'success', 'result': success_receipt}
    plugin.service.delete_admin_product = lambda _sku: (_ for _ in ()).throw(ValueError('sku_required'))
    rejected = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.admin_product_delete.v1', '_qqa_internal_payload': {'request': {}},
    })).to_legacy()
    assert isinstance(rejected, dict) and rejected['decision'] == {'outcome': 'rejected', 'detail': 'sku_required'}
    plugin.service.delete_admin_product = lambda _sku: 'malformed result'
    malformed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.admin_product_delete.v1',
        '_qqa_internal_payload': {'request': {'sku': 'sku-1'}},
    })).to_legacy()
    assert isinstance(malformed, dict) and malformed['decision'] == {'outcome': 'failed'}
    plugin.service.delete_admin_product = lambda _sku: (_ for _ in ()).throw(RuntimeError('delete failure'))
    service_failed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.admin_product_delete.v1',
        '_qqa_internal_payload': {'request': {'sku': 'sku-1'}},
    })).to_legacy()
    assert isinstance(service_failed, dict) and service_failed['decision'] == {
        'outcome': 'failed', 'detail': 'delete failure', 'error_type': 'RuntimeError',
    }

    request = object()
    original_dispatch = main._dispatch_named_plugin
    original_ensure = main.ensure_admin_request
    original_audit = main.audit
    authorized: list[object] = []
    audits: list[tuple[str, dict]] = []
    try:
        main.ensure_admin_request = lambda received: authorized.append(received)
        boundary_plugin = ArsenalPlugin()
        boundary_plugin.service.delete_admin_product = lambda sku: {
            'ok': True, 'sku': sku, 'removed': sku == 'sku-1',
        }
        main._dispatch_named_plugin = lambda _name, _content, extras: boundary_plugin.on_message(
            PluginContext(content='', extras=extras)
        ).to_legacy()
        main.audit = lambda event, payload: audits.append((event, payload))
        assert asyncio.run(main.admin_arsenal_product_delete(' sku-1 ', request)) == {
            'ok': True, 'sku': 'sku-1', 'removed': True,
        }
        assert asyncio.run(main.admin_arsenal_product_delete('sku-2', request)) == {
            'ok': True, 'sku': 'sku-2', 'removed': False,
        }
        assert authorized == [request, request]
        assert audits == [
            ('admin_arsenal_product_deleted', {'sku': 'sku-1', 'removed': True}),
            ('admin_arsenal_product_deleted', {'sku': 'sku-2', 'removed': False}),
        ]

        main._dispatch_named_plugin = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError('blank SKU must not dispatch'))
        try:
            asyncio.run(main.admin_arsenal_product_delete('  ', request))
            raise AssertionError('blank SKU must retain the pre-dispatch validation')
        except HTTPException as exc:
            assert exc.status_code == 400 and exc.detail == 'sku_required'
        main._dispatch_named_plugin = lambda *_args, **_kwargs: {}
        try:
            asyncio.run(main.admin_arsenal_product_delete('sku-1', request))
            raise AssertionError('missing admin delete plugin must remain unavailable')
        except HTTPException as exc:
            assert exc.status_code == 503 and exc.detail == 'arsenal_plugin_unavailable'
        for decision in (
            {'outcome': 'failed'},
            {'outcome': 'failed', 'detail': 'arbitrary', 'error_type': 'RuntimeError'},
            {'outcome': 'rejected', 'detail': []},
            {'outcome': 'success', 'result': 'malformed'},
            {'outcome': 'success', 'result': {}},
            {'outcome': 'success', 'result': {'ok': True, 'sku': 'wrong', 'removed': True}},
            {'outcome': 'success', 'result': {'ok': True, 'sku': 'sku-1', 'removed': 1}},
        ):
            main._dispatch_named_plugin = lambda *_args, decision=decision, **_kwargs: {'decision': decision}
            try:
                asyncio.run(main.admin_arsenal_product_delete('sku-1', request))
                raise AssertionError('invalid delete receipt must fail closed')
            except HTTPException as exc:
                assert exc.status_code == 500 and exc.detail == 'arsenal_admin_product_delete_failed'
        assert audits == [
            ('admin_arsenal_product_deleted', {'sku': 'sku-1', 'removed': True}),
            ('admin_arsenal_product_deleted', {'sku': 'sku-2', 'removed': False}),
        ]

        failing_plugin = ArsenalPlugin()
        failing_plugin.service.delete_admin_product = lambda _sku: (_ for _ in ()).throw(RuntimeError('x' * 400))
        main._dispatch_named_plugin = lambda _name, _content, extras: failing_plugin.on_message(
            PluginContext(content='', extras=extras)
        ).to_legacy()
        try:
            asyncio.run(main.admin_arsenal_product_delete('sku-1', request))
            raise AssertionError('plugin failure must not expose delete exception details')
        except HTTPException as exc:
            assert exc.status_code == 500 and exc.detail == 'arsenal_admin_product_delete_failed'
        main._dispatch_named_plugin = lambda *_args, **_kwargs: {'decision': {'outcome': 'rejected', 'detail': 'sku_required'}}
        try:
            asyncio.run(main.admin_arsenal_product_delete('sku-1', request))
            raise AssertionError('complete domain rejection must preserve the bounded client error')
        except HTTPException as exc:
            assert exc.status_code == 400 and exc.detail == 'sku_required'
    finally:
        main._dispatch_named_plugin = original_dispatch
        main.ensure_admin_request = original_ensure
        main.audit = original_audit
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    endpoint = next(node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.AsyncFunctionDef) and node.name == 'admin_arsenal_product_delete')
    assert "_plugin_route_service('arsenal')" not in ast.get_source_segment(source, endpoint)
    assert not any(isinstance(node, ast.Attribute) and node.attr == 'delete_admin_product' for node in ast.walk(endpoint))


def test_arsenal_admin_product_save_is_plugin_owned_and_fails_closed() -> None:
    from fastapi import HTTPException
    from app import main
    from plugins.arsenal.plugin import ArsenalPlugin

    body = {'sku': 'sku-1', 'name': '商品', 'category': 'tank', 'base_price_cny': 1}
    created = {'ok': True, 'sku': 'sku-1', 'replaced': False, 'product': dict(body)}
    plugin = ArsenalPlugin()
    seen: list[dict] = []
    plugin.service.save_admin_product = lambda received: seen.append(dict(received)) or created
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.admin_product_save.v1', '_qqa_internal_payload': {'request': body},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'outcome': 'success', 'result': created}
    assert seen == [body]
    plugin.service.save_admin_product = lambda _received: (_ for _ in ()).throw(ValueError('base_price_cny_invalid'))
    rejected = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.admin_product_save.v1', '_qqa_internal_payload': {'request': body},
    })).to_legacy()
    assert isinstance(rejected, dict) and rejected['decision'] == {'outcome': 'rejected', 'detail': 'base_price_cny_invalid'}
    plugin.service.save_admin_product = lambda _received: 'malformed result'
    malformed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.admin_product_save.v1', '_qqa_internal_payload': {'request': body},
    })).to_legacy()
    assert isinstance(malformed, dict) and malformed['decision'] == {'outcome': 'failed'}
    plugin.service.save_admin_product = lambda _received: (_ for _ in ()).throw(RuntimeError('save failure'))
    service_failed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.admin_product_save.v1', '_qqa_internal_payload': {'request': body},
    })).to_legacy()
    assert isinstance(service_failed, dict) and service_failed['decision'] == {
        'outcome': 'failed', 'detail': 'save failure', 'error_type': 'RuntimeError',
    }

    class JsonRequest:
        def __init__(self, received):
            self.received = received

        async def json(self):
            events.append('json')
            return self.received

    original_dispatch = main._dispatch_named_plugin
    original_ensure = main.ensure_admin_request
    original_audit = main.audit
    events: list[str] = []
    audits: list[tuple[str, dict]] = []
    try:
        main.ensure_admin_request = lambda _request: events.append('auth')
        boundary_plugin = ArsenalPlugin()
        boundary_plugin.service.save_admin_product = lambda received: {
            'ok': True,
            'sku': str(received['sku']),
            'replaced': str(received['sku']) == 'sku-2',
            'product': dict(received),
        }
        main._dispatch_named_plugin = lambda _name, _content, extras: boundary_plugin.on_message(
            PluginContext(content='', extras=extras)
        ).to_legacy()
        main.audit = lambda event, payload: audits.append((event, payload))
        assert asyncio.run(main.admin_arsenal_product_save(JsonRequest(body))) == created
        replacement_body = {**body, 'sku': 'sku-2'}
        assert asyncio.run(main.admin_arsenal_product_save(JsonRequest(replacement_body))) == {
            'ok': True, 'sku': 'sku-2', 'replaced': True, 'product': replacement_body,
        }
        assert events == ['auth', 'json', 'auth', 'json']
        assert audits == [
            ('admin_arsenal_product_saved', {'sku': 'sku-1', 'replaced': False}),
            ('admin_arsenal_product_saved', {'sku': 'sku-2', 'replaced': True}),
        ]

        main._dispatch_named_plugin = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError('non-object body must not dispatch'))
        try:
            asyncio.run(main.admin_arsenal_product_save(JsonRequest(['not-an-object'])))
            raise AssertionError('non-object product body must remain pre-dispatch client error')
        except HTTPException as exc:
            assert exc.status_code == 400 and exc.detail == 'product_object_required'
        for routed in ({}, None, {'decision': []}):
            main._dispatch_named_plugin = lambda *_args, routed=routed, **_kwargs: routed
            try:
                asyncio.run(main.admin_arsenal_product_save(JsonRequest(body)))
                raise AssertionError('unavailable admin save plugin must retain 503')
            except HTTPException as exc:
                assert exc.status_code == 503 and exc.detail == 'arsenal_plugin_unavailable'
        for decision in (
            {'outcome': 'failed'},
            {'outcome': 'failed', 'detail': 'arbitrary', 'error_type': 'RuntimeError'},
            {'outcome': 'rejected', 'detail': []},
            {'outcome': 'success', 'result': 'malformed'},
            {'outcome': 'success', 'result': {'ok': True, 'sku': 'sku-1', 'replaced': False}},
            {'outcome': 'success', 'result': {'ok': True, 'sku': 'sku-1', 'replaced': 0, 'product': dict(body)}},
            {'outcome': 'success', 'result': {'ok': True, 'sku': 'sku-1', 'replaced': False, 'product': {'sku': 'wrong'}}},
        ):
            main._dispatch_named_plugin = lambda *_args, decision=decision, **_kwargs: {'decision': decision}
            try:
                asyncio.run(main.admin_arsenal_product_save(JsonRequest(body)))
                raise AssertionError('invalid save receipt must fail closed')
            except HTTPException as exc:
                assert exc.status_code == 500 and exc.detail == 'arsenal_admin_product_save_failed'
        assert audits == [
            ('admin_arsenal_product_saved', {'sku': 'sku-1', 'replaced': False}),
            ('admin_arsenal_product_saved', {'sku': 'sku-2', 'replaced': True}),
        ]

        failing_plugin = ArsenalPlugin()
        failing_plugin.service.save_admin_product = lambda _received: (_ for _ in ()).throw(RuntimeError('x' * 400))
        main._dispatch_named_plugin = lambda _name, _content, extras: failing_plugin.on_message(
            PluginContext(content='', extras=extras)
        ).to_legacy()
        try:
            asyncio.run(main.admin_arsenal_product_save(JsonRequest(body)))
            raise AssertionError('plugin failure must not expose save exception details')
        except HTTPException as exc:
            assert exc.status_code == 500 and exc.detail == 'arsenal_admin_product_save_failed'
        main._dispatch_named_plugin = lambda *_args, **_kwargs: {'decision': {'outcome': 'rejected', 'detail': 'base_price_cny_invalid'}}
        try:
            asyncio.run(main.admin_arsenal_product_save(JsonRequest(body)))
            raise AssertionError('complete domain rejection must preserve bounded client error')
        except HTTPException as exc:
            assert exc.status_code == 400 and exc.detail == 'base_price_cny_invalid'
    finally:
        main._dispatch_named_plugin = original_dispatch
        main.ensure_admin_request = original_ensure
        main.audit = original_audit
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    endpoint = next(node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.AsyncFunctionDef) and node.name == 'admin_arsenal_product_save')
    assert "_plugin_route_service('arsenal')" not in ast.get_source_segment(source, endpoint)
    assert not any(isinstance(node, ast.Attribute) and node.attr == 'save_admin_product' for node in ast.walk(endpoint))


def test_arsenal_catalog_action_is_plugin_owned_and_fails_closed() -> None:
    from fastapi import HTTPException
    from app import main
    from plugins.arsenal.plugin import ArsenalPlugin

    plugin = ArsenalPlugin()
    request = {'action': 'advance', 'run_id': 'r1'}
    seen: list[dict] = []
    plugin.service.run_catalog_action = lambda received: seen.append(dict(received)) or {'ok': False, 'run_id': 'r1', 'status': 'waiting', 'terminal': False}
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.catalog_action.v1', '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'outcome': 'success', 'result': {'ok': False, 'run_id': 'r1', 'status': 'waiting', 'terminal': False}}
    assert seen == [request]
    plugin.service.run_catalog_action = lambda _received: 'malformed result'
    malformed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.catalog_action.v1', '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(malformed, dict) and malformed['decision'] == {'outcome': 'failed'}
    plugin.service.run_catalog_action = lambda _received: (_ for _ in ()).throw(RuntimeError('catalog action failure'))
    service_failed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.catalog_action.v1', '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(service_failed, dict) and service_failed['decision'] == {
        'outcome': 'failed', 'detail': 'catalog action failure', 'error_type': 'RuntimeError',
    }

    class JsonRequest:
        def __init__(self, body: dict): self.body = body
        async def json(self): return self.body

    original = main._arsenal_catalog_action_decision
    original_dispatch = main._dispatch_named_plugin
    try:
        expected = {'ok': False, 'run_id': 'r1', 'status': 'waiting', 'terminal': False}
        main._arsenal_catalog_action_decision = lambda _body: {'outcome': 'success', 'result': expected}
        assert asyncio.run(main.internal_arsenal_catalog_action(JsonRequest(request))) == {'ok': False, 'result': expected}
        for decision in (None, {'outcome': 'failed'}, {'outcome': 'failed', 'detail': 'bad'}, {'outcome': 'failed', 'detail': 'bad', 'error_type': []}, {'outcome': 'success', 'result': 'bad'}):
            main._arsenal_catalog_action_decision = lambda _body, decision=decision: decision
            try:
                asyncio.run(main.internal_arsenal_catalog_action(JsonRequest(request)))
                raise AssertionError('invalid catalog action decision must fail closed')
            except HTTPException as exc:
                assert exc.status_code == 500 and exc.detail == 'arsenal_catalog_action_failed'
        main._arsenal_catalog_action_decision = lambda _body: {'outcome': 'failed', 'detail': 'x' * 400, 'error_type': 'RuntimeError'}
        try:
            asyncio.run(main.internal_arsenal_catalog_action(JsonRequest(request)))
            raise AssertionError('valid exception envelope must preserve bounded legacy detail')
        except HTTPException as exc:
            assert exc.status_code == 500 and exc.detail == 'x' * 300
        cross_boundary_plugin = ArsenalPlugin()
        cross_boundary_plugin.service.run_catalog_action = lambda _received: (_ for _ in ()).throw(RuntimeError('y' * 400))
        main._arsenal_catalog_action_decision = original
        main._dispatch_named_plugin = lambda _name, _content, extras: cross_boundary_plugin.on_message(
            PluginContext(content='', extras=extras)
        ).to_legacy()
        try:
            asyncio.run(main.internal_arsenal_catalog_action(JsonRequest(request)))
            raise AssertionError('real catalog action failures must preserve bounded legacy detail')
        except HTTPException as exc:
            assert exc.status_code == 500 and exc.detail == 'y' * 300
    finally:
        main._arsenal_catalog_action_decision = original
        main._dispatch_named_plugin = original_dispatch
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    endpoint = next(node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.AsyncFunctionDef) and node.name == 'internal_arsenal_catalog_action')
    assert "_plugin_route_service('arsenal')" not in ast.get_source_segment(source, endpoint)
    assert not any(isinstance(node, ast.Attribute) and node.attr == 'run_catalog_action' for node in ast.walk(endpoint))


def test_arsenal_qqma_recharge_action_is_plugin_owned_and_fails_closed() -> None:
    from fastapi import HTTPException
    from app import main
    from plugins.arsenal.plugin import ARSENAL_QQMA_RECHARGE_ACTION_OPERATION, ArsenalPlugin

    plugin = ArsenalPlugin()
    action = 'waiting'
    payload = {'page_type': 'loading_page', 'reason': 'transition'}
    expected = {'ok': False, 'terminal': False, 'status': 'waiting'}
    seen: list[tuple[str, dict]] = []
    plugin.service.run_qqma_recharge_action = lambda received_action, received_payload: seen.append((received_action, dict(received_payload))) or expected
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': ARSENAL_QQMA_RECHARGE_ACTION_OPERATION,
        '_qqa_internal_payload': {'action': action, 'payload': payload},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'outcome': 'success', 'result': expected}
    assert seen == [(action, payload)]
    plugin.service.run_qqma_recharge_action = lambda *_args: 'malformed result'
    malformed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': ARSENAL_QQMA_RECHARGE_ACTION_OPERATION,
        '_qqa_internal_payload': {'action': action, 'payload': payload},
    })).to_legacy()
    assert isinstance(malformed, dict) and malformed['decision'] == {
        'outcome': 'failed', 'detail': 'qqma_recharge_action_result_invalid', 'error_type': 'TypeError',
    }
    plugin.service.run_qqma_recharge_action = lambda *_args: (_ for _ in ()).throw(RuntimeError('recharge failure'))
    failed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': ARSENAL_QQMA_RECHARGE_ACTION_OPERATION,
        '_qqa_internal_payload': {'action': action, 'payload': payload},
    })).to_legacy()
    assert isinstance(failed, dict) and failed['decision'] == {
        'outcome': 'failed', 'detail': 'recharge failure', 'error_type': 'RuntimeError',
    }

    class JsonRequest:
        async def json(self):
            return {'action': action, **payload}

    original = main._arsenal_qqma_recharge_action_decision
    try:
        main._arsenal_qqma_recharge_action_decision = lambda received_action, received_payload: {
            'outcome': 'success', 'result': expected,
        }
        assert asyncio.run(main.internal_qqma_recharge_action(JsonRequest())) == {'ok': True, 'result': expected}
        for decision in (None, {'outcome': 'failed'}, {'outcome': 'failed', 'detail': 'bad'}, {'outcome': 'failed', 'detail': 'bad', 'error_type': []}, {'outcome': 'success', 'result': 'bad'}):
            main._arsenal_qqma_recharge_action_decision = lambda *_args, decision=decision: decision
            try:
                asyncio.run(main.internal_qqma_recharge_action(JsonRequest()))
                raise AssertionError('invalid recharge decision must fail closed')
            except HTTPException as exc:
                assert exc.status_code == 500 and exc.detail == 'qqma_recharge_action_failed'
        main._arsenal_qqma_recharge_action_decision = lambda *_args: {
            'outcome': 'failed', 'detail': 'x' * 400, 'error_type': 'RuntimeError',
        }
        try:
            asyncio.run(main.internal_qqma_recharge_action(JsonRequest()))
            raise AssertionError('complete recharge failure must preserve bounded detail')
        except HTTPException as exc:
            assert exc.status_code == 500 and exc.detail == 'x' * 300
    finally:
        main._arsenal_qqma_recharge_action_decision = original

    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    endpoint = next(node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.AsyncFunctionDef) and node.name == 'internal_qqma_recharge_action')
    assert 'run_recharge_tool_action' not in source
    assert not any(isinstance(node, ast.Attribute) and node.attr == 'run_recharge_tool_action' for node in ast.walk(endpoint))


def test_arsenal_telegram_recharge_update_is_plugin_owned_and_fails_closed() -> None:
    from plugins.arsenal.plugin import ARSENAL_TELEGRAM_RECHARGE_UPDATE_OPERATION, ArsenalPlugin
    plugin = ArsenalPlugin()
    seen: list[tuple[dict, bool]] = []
    plugin.service.handle_telegram_recharge_update = lambda update, *, dry_run: seen.append((dict(update), dry_run)) or {'ok': True, 'handled': True}
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': ARSENAL_TELEGRAM_RECHARGE_UPDATE_OPERATION,
        '_qqa_internal_payload': {'update': {'message': {'text': '/start'}}, 'dry_run': True},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'outcome': 'success', 'result': {'ok': True, 'handled': True}}
    assert seen == [({'message': {'text': '/start'}}, True)]
    plugin.service.handle_telegram_recharge_update = lambda *_args, **_kwargs: 'bad'
    malformed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': ARSENAL_TELEGRAM_RECHARGE_UPDATE_OPERATION,
        '_qqa_internal_payload': {'update': {}, 'dry_run': False},
    })).to_legacy()
    assert isinstance(malformed, dict) and malformed['decision']['outcome'] == 'failed'
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    assert 'from qq_agent_service.app.telegram_recharge_bot import handle_telegram_update' not in source


def test_moderation_group_recall_policy_is_plugin_owned() -> None:
    from plugins.moderation.plugin import GROUP_RECALL_POLICY_OPERATION, ModerationPlugin
    from plugins.moderation import group_recall_policy
    plugin = ModerationPlugin()
    calls: list[tuple[str, dict]] = []
    original_transport = group_recall_policy.message_transport
    original_client = group_recall_policy.get_snowluma_client
    original_state = group_recall_policy.STATE_PATH
    import tempfile
    from pathlib import Path
    class Client:
        def delete_msg(self, message_id):
            calls.append((str(message_id), {})); return {'ok': True, 'status_code': 200}
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            group_recall_policy.STATE_PATH = Path(tmpdir) / 'group_message_recall_restrictions.json'
            group_recall_policy.STATE_PATH.write_text('{"restricted_user_ids": ["1736651719"]}', encoding='utf-8')
            group_recall_policy.message_transport = lambda *_args, **_kwargs: ('snowluma', Client())
            group_recall_policy.get_snowluma_client = lambda: Client()
            result = plugin.on_message(PluginContext(content='', extras={
                '_qqa_internal_operation': GROUP_RECALL_POLICY_OPERATION,
                '_qqa_internal_payload': {'scene': 'group', 'group_id': '111840729', 'user_id': '1736651719', 'message_id': 'm1', 'dry_run': False},
            })).to_legacy()
            assert isinstance(result, dict) and result['decision']['group_result']['reason'] == 'target_group_message_recall'
            assert calls == [('m1', {})]
            unlock = plugin.on_message(PluginContext(content='', extras={
                '_qqa_internal_operation': GROUP_RECALL_POLICY_OPERATION,
                '_qqa_internal_payload': {'scene': 'private', 'user_id': '1736651719', 'text': '我忏悔自己不该乱编HHC野史故事'},
            })).to_legacy()
            assert isinstance(unlock, dict) and unlock['decision']['unlock_result']['unlocked'] is True
    finally:
        group_recall_policy.message_transport = original_transport
        group_recall_policy.get_snowluma_client = original_client
        group_recall_policy.STATE_PATH = original_state
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    assert '_recall_target_group_message' not in source
    assert '_delete_msg_for_recall' not in source


def test_moderation_user_poke_reply_is_plugin_owned() -> None:
    from app import main
    from plugins.moderation import actions
    from plugins.moderation.plugin import ModerationPlugin, USER_POKE_REPLY_OPERATION

    calls: list[tuple[str, str | None]] = []

    class Client:
        def send_poke(self, user_id, group_id=None):
            calls.append((str(user_id), str(group_id) if group_id else None))
            return {'ok': True, 'status_code': 200}

    plugin = ModerationPlugin()
    original_client = actions.get_snowluma_client
    original_dispatch = main._dispatch_named_plugin
    try:
        actions.get_snowluma_client = lambda: Client()
        result = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': USER_POKE_REPLY_OPERATION,
            '_qqa_internal_payload': {'group_id': 'g1', 'user_id': 'u1', 'dry_run': False},
        })).to_legacy()
        assert isinstance(result, dict) and result['decision'] == {
            'outcome': 'processed', 'result': {'handled': True, 'action': 'reply_poke', 'success': True},
        }
        assert calls == [('u1', 'g1')]
        dry_run = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': USER_POKE_REPLY_OPERATION,
            '_qqa_internal_payload': {'group_id': 'g1', 'user_id': 'u2', 'dry_run': True},
        })).to_legacy()
        assert isinstance(dry_run, dict) and dry_run['decision']['result'] == {
            'handled': True, 'action': 'reply_poke', 'dry_run': True, 'group_id': 'g1', 'user_id': 'u2',
        }
        assert calls == [('u1', 'g1')]
        main._dispatch_named_plugin = lambda name, content, extras: (
            plugin.on_message(PluginContext.from_legacy(content, extras)).to_legacy() if name == 'moderation' else None
        )
        assert main._moderation_user_poke_reply_decision(
            {'target_id': 'self'}, group_id='g1', user_id='u3',
        ) == {'handled': True, 'action': 'reply_poke', 'success': True}
        assert calls[-1] == ('u3', 'g1')
    finally:
        actions.get_snowluma_client = original_client
        main._dispatch_named_plugin = original_dispatch

    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    handler = source[source.index('def _handle_user_poke_to_self'):source.index('\n\ndef _message_user_reception_gate')]
    assert '.send_poke(' not in handler
    assert 'inbound_user_poke_reply_' not in handler


def test_arsenal_catalog_start_is_plugin_owned_and_preserves_legacy_contract() -> None:
    from fastapi import HTTPException
    from app import main
    from plugins.arsenal.plugin import ArsenalPlugin

    plugin = ArsenalPlugin()
    request = {'nonce': 'n1', 'run_id': 'r1', 'wait_launch_seconds': 7}
    seen: list[dict] = []
    expected = {'started': False, 'run_id': 'r1', 'reason': 'already_running'}
    plugin.service.start_catalog_update = lambda received: seen.append(dict(received)) or expected
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.catalog_start.v1', '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'outcome': 'success', 'result': expected}
    assert seen == [request]
    plugin.service.start_catalog_update = lambda _received: 'malformed result'
    malformed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.catalog_start.v1', '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(malformed, dict) and malformed['decision'] == {'outcome': 'failed'}
    plugin.service.start_catalog_update = lambda _received: (_ for _ in ()).throw(ValueError('invalid wait'))
    rejected = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.catalog_start.v1', '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(rejected, dict) and rejected['decision'] == {'outcome': 'rejected', 'detail': 'invalid wait'}
    plugin.service.start_catalog_update = lambda _received: (_ for _ in ()).throw(RuntimeError('catalog start failure'))
    service_failed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.catalog_start.v1', '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(service_failed, dict) and service_failed['decision'] == {
        'outcome': 'failed', 'detail': 'catalog start failure', 'error_type': 'RuntimeError',
    }

    class JsonRequest:
        def __init__(self, body: dict): self.body = body
        async def json(self): return self.body

    original = main._arsenal_catalog_start_decision
    original_dispatch = main._dispatch_named_plugin
    try:
        main._arsenal_catalog_start_decision = lambda _body: {'outcome': 'success', 'result': expected}
        assert asyncio.run(main.internal_arsenal_catalog_start(JsonRequest(request))) == {'ok': False, 'result': expected}
        main._arsenal_catalog_start_decision = lambda _body: {'outcome': 'rejected', 'detail': 'invalid wait'}
        try:
            asyncio.run(main.internal_arsenal_catalog_start(JsonRequest(request)))
            raise AssertionError('rejected catalog start must preserve the 400 contract')
        except HTTPException as exc:
            assert exc.status_code == 400 and exc.detail == 'invalid wait'
        for decision in (None, {'outcome': 'failed'}, {'outcome': 'rejected'}, {'outcome': 'rejected', 'detail': []}, {'outcome': 'failed', 'detail': 'bad'}, {'outcome': 'failed', 'detail': 'bad', 'error_type': []}, {'outcome': 'success', 'result': 'bad'}):
            main._arsenal_catalog_start_decision = lambda _body, decision=decision: decision
            try:
                asyncio.run(main.internal_arsenal_catalog_start(JsonRequest(request)))
                raise AssertionError('invalid catalog start decision must fail closed')
            except HTTPException as exc:
                assert exc.status_code == 500 and exc.detail == 'arsenal_catalog_start_failed'
        main._arsenal_catalog_start_decision = lambda _body: {'outcome': 'failed', 'detail': 'x' * 400, 'error_type': 'RuntimeError'}
        try:
            asyncio.run(main.internal_arsenal_catalog_start(JsonRequest(request)))
            raise AssertionError('valid exception envelope must preserve bounded legacy detail')
        except HTTPException as exc:
            assert exc.status_code == 500 and exc.detail == 'x' * 300
        cross_boundary_plugin = ArsenalPlugin()
        cross_boundary_plugin.service.start_catalog_update = lambda _received: (_ for _ in ()).throw(RuntimeError('y' * 400))
        main._arsenal_catalog_start_decision = original
        main._dispatch_named_plugin = lambda _name, _content, extras: cross_boundary_plugin.on_message(
            PluginContext(content='', extras=extras)
        ).to_legacy()
        try:
            asyncio.run(main.internal_arsenal_catalog_start(JsonRequest(request)))
            raise AssertionError('real catalog start failures must preserve bounded legacy detail')
        except HTTPException as exc:
            assert exc.status_code == 500 and exc.detail == 'y' * 300
    finally:
        main._arsenal_catalog_start_decision = original
        main._dispatch_named_plugin = original_dispatch
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    endpoint = next(node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.AsyncFunctionDef) and node.name == 'internal_arsenal_catalog_start')
    assert "_plugin_route_service('arsenal')" not in ast.get_source_segment(source, endpoint)
    assert not any(isinstance(node, ast.Attribute) and node.attr == 'start_catalog_update' for node in ast.walk(endpoint))


def test_arsenal_catalog_resume_is_plugin_owned_and_preserves_legacy_contract() -> None:
    from fastapi import HTTPException
    from app import main
    from plugins.arsenal.plugin import ArsenalPlugin

    plugin = ArsenalPlugin()
    request = {'run_id': 'r1', 'timeout_seconds': 7}
    seen: list[dict] = []
    expected = {'submitted': False, 'run_id': 'r1', 'reason': 'second_turn_forbidden'}
    plugin.service.resume_catalog_session = lambda received: seen.append(dict(received)) or expected
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.catalog_resume.v1', '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'outcome': 'success', 'result': expected}
    assert seen == [request]
    plugin.service.resume_catalog_session = lambda _received: 'malformed result'
    malformed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.catalog_resume.v1', '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(malformed, dict) and malformed['decision'] == {'outcome': 'failed'}
    plugin.service.resume_catalog_session = lambda _received: (_ for _ in ()).throw(ValueError('missing_run_id'))
    rejected = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.catalog_resume.v1', '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(rejected, dict) and rejected['decision'] == {'outcome': 'rejected', 'detail': 'missing_run_id'}
    plugin.service.resume_catalog_session = lambda _received: (_ for _ in ()).throw(RuntimeError('catalog resume failure'))
    service_failed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.catalog_resume.v1', '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(service_failed, dict) and service_failed['decision'] == {
        'outcome': 'failed', 'detail': 'catalog resume failure', 'error_type': 'RuntimeError',
    }

    class JsonRequest:
        def __init__(self, body: dict): self.body = body
        async def json(self): return self.body

    original = main._arsenal_catalog_resume_decision
    original_dispatch = main._dispatch_named_plugin
    try:
        main._arsenal_catalog_resume_decision = lambda _body: {'outcome': 'success', 'result': expected}
        assert asyncio.run(main.internal_arsenal_catalog_resume(JsonRequest(request))) == {'ok': False, 'result': expected}
        main._arsenal_catalog_resume_decision = lambda _body: {'outcome': 'rejected', 'detail': 'missing_run_id'}
        try:
            asyncio.run(main.internal_arsenal_catalog_resume(JsonRequest(request)))
            raise AssertionError('rejected catalog resume must preserve the 400 contract')
        except HTTPException as exc:
            assert exc.status_code == 400 and exc.detail == 'missing_run_id'
        for decision in (None, {'outcome': 'failed'}, {'outcome': 'rejected'}, {'outcome': 'rejected', 'detail': []}, {'outcome': 'failed', 'detail': 'bad'}, {'outcome': 'failed', 'detail': 'bad', 'error_type': []}, {'outcome': 'success', 'result': 'bad'}):
            main._arsenal_catalog_resume_decision = lambda _body, decision=decision: decision
            try:
                asyncio.run(main.internal_arsenal_catalog_resume(JsonRequest(request)))
                raise AssertionError('invalid catalog resume decision must fail closed')
            except HTTPException as exc:
                assert exc.status_code == 500 and exc.detail == 'arsenal_catalog_resume_failed'
        main._arsenal_catalog_resume_decision = lambda _body: {'outcome': 'failed', 'detail': 'x' * 400, 'error_type': 'RuntimeError'}
        try:
            asyncio.run(main.internal_arsenal_catalog_resume(JsonRequest(request)))
            raise AssertionError('valid exception envelope must preserve bounded legacy detail')
        except HTTPException as exc:
            assert exc.status_code == 500 and exc.detail == 'x' * 300
        cross_boundary_plugin = ArsenalPlugin()
        cross_boundary_plugin.service.resume_catalog_session = lambda _received: (_ for _ in ()).throw(RuntimeError('y' * 400))
        main._arsenal_catalog_resume_decision = original
        main._dispatch_named_plugin = lambda _name, _content, extras: cross_boundary_plugin.on_message(
            PluginContext(content='', extras=extras)
        ).to_legacy()
        try:
            asyncio.run(main.internal_arsenal_catalog_resume(JsonRequest(request)))
            raise AssertionError('real catalog resume failures must preserve bounded legacy detail')
        except HTTPException as exc:
            assert exc.status_code == 500 and exc.detail == 'y' * 300
    finally:
        main._arsenal_catalog_resume_decision = original
        main._dispatch_named_plugin = original_dispatch
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    endpoint = next(node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.AsyncFunctionDef) and node.name == 'internal_arsenal_catalog_resume')
    assert "_plugin_route_service('arsenal')" not in ast.get_source_segment(source, endpoint)
    assert not any(isinstance(node, ast.Attribute) and node.attr == 'resume_catalog_session' for node in ast.walk(endpoint))


def test_arsenal_launch_notice_gate_is_plugin_owned_and_falls_through_safely() -> None:
    from app import main
    from plugins.arsenal.plugin import ArsenalPlugin

    plugin = ArsenalPlugin()
    event = {'post_type': 'message', 'message_type': 'private', 'user_id': 'u1', 'message_id': 'm1'}
    seen: list[dict] = []
    plugin.service.handle_launch_notice = lambda received: seen.append(dict(received)) or {'handled': True, 'reason': 'approved'}
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.launch_notice_gate.v1', '_qqa_internal_payload': {'event': event},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'gate_result': {'handled': True, 'reason': 'approved'}}
    assert seen == [event]
    plugin.service.handle_launch_notice = lambda _received: 'malformed result'
    malformed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.launch_notice_gate.v1', '_qqa_internal_payload': {'event': event},
    })).to_legacy()
    assert not isinstance(malformed, dict) or not isinstance(malformed.get('decision'), dict)

    class JsonRequest:
        def __init__(self, body: dict):
            self.body = body
            self.headers = {
                str(main.SNOWLUMA_CFG['snowluma']['auth']['header_name']): str(main.SNOWLUMA_CFG['snowluma']['auth']['token']),
                'x-qqagent-transport': 'qqbot',
            }
            self.query_params = {}

        async def json(self):
            return self.body

    original = main._arsenal_launch_notice_gate_decision
    original_gate = main._message_user_reception_gate
    original_dedupe = main.should_suppress_duplicate_inbound
    original_normalize = main.normalize_snowluma_event
    try:
        main._message_user_reception_gate = lambda _user_id: (True, '')
        main.should_suppress_duplicate_inbound = lambda **_kwargs: False
        main._arsenal_launch_notice_gate_decision = lambda _event: {'handled': True, 'reason': 'approved'}
        response = asyncio.run(main.snowluma_webhook(JsonRequest(event)))
        assert response.status_code == 200
        assert response.body == b'{"accepted":true,"handled":true,"arsenal_launch_notice_gate":{"handled":true,"reason":"approved"}}'
        for gate_result in (None, {}, {'handled': False}, {'handled': 1}, {'handled': 'true'}):
            main._arsenal_launch_notice_gate_decision = lambda _event, gate_result=gate_result: gate_result
            main.normalize_snowluma_event = lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError('ordinary_ingress_reached'))
            try:
                asyncio.run(main.snowluma_webhook(JsonRequest({**event, 'message_id': f"m-{str(gate_result)}"})))
                raise AssertionError('unhandled launch-notice result must reach ordinary ingress')
            except RuntimeError as exc:
                assert str(exc) == 'ordinary_ingress_reached'
    finally:
        main._arsenal_launch_notice_gate_decision = original
        main._message_user_reception_gate = original_gate
        main.should_suppress_duplicate_inbound = original_dedupe
        main.normalize_snowluma_event = original_normalize
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    inbound = next(node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.AsyncFunctionDef) and node.name == 'snowluma_webhook')
    inbound_source = ast.get_source_segment(source, inbound)
    assert "_plugin_route_service('arsenal')" not in inbound_source
    assert '.handle_launch_notice(' not in inbound_source


def test_join_workflows_group_add_request_is_plugin_owned_and_preserves_webhook_contract() -> None:
    from app import main
    from plugins.join_workflows.plugin import JOIN_WORKFLOWS_GROUP_ADD_REQUEST_OPERATION, JoinWorkflowsPlugin

    events: list[tuple[str, dict]] = []
    plugin = JoinWorkflowsPlugin(services=PluginServices(logger=lambda event, payload: events.append((event, payload))))
    received: list[dict] = []
    expected = {'accepted': True, 'handled': True, 'status': 'manual_review'}

    def handle_group_add_request(event, *, audit):
        received.append(dict(event))
        audit('join_request_review_received', {'flag': event['flag']})
        return expected

    plugin.handle_group_add_request = handle_group_add_request
    operation_result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': JOIN_WORKFLOWS_GROUP_ADD_REQUEST_OPERATION,
        '_qqa_internal_payload': {'event': {'group_id': 'g1', 'user_id': 'u1', 'flag': 'f1', 'comment': 'c1'}},
    })).to_legacy()
    assert isinstance(operation_result, dict)
    assert operation_result['decision'] == {'result': expected}
    assert received == [{'group_id': 'g1', 'user_id': 'u1', 'flag': 'f1', 'comment': 'c1'}]
    assert events == [('join_request_review_received', {'flag': 'f1'})]
    plugin.handle_group_add_request = lambda _event, *, audit: 'malformed'
    assert plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': JOIN_WORKFLOWS_GROUP_ADD_REQUEST_OPERATION,
        '_qqa_internal_payload': {'event': {}},
    })).to_legacy() is None

    class JsonRequest:
        def __init__(self, body: dict):
            self.body = body
            self.headers = {
                str(main.SNOWLUMA_CFG['snowluma']['auth']['header_name']): str(main.SNOWLUMA_CFG['snowluma']['auth']['token']),
                'x-qqagent-transport': 'qqbot',
            }
            self.query_params = {}

        async def json(self):
            return self.body

    original_dispatch = main._dispatch_named_plugin
    original_gate = main._message_user_reception_gate
    original_dedupe = main.should_suppress_duplicate_inbound
    try:
        main._message_user_reception_gate = lambda _user_id: (True, '')
        main.should_suppress_duplicate_inbound = lambda **_kwargs: False
        plugin.handle_group_add_request = handle_group_add_request
        main._dispatch_named_plugin = lambda name, content, extras: (
            plugin.on_message(PluginContext(content=content, extras=extras)).to_legacy() if name == 'join_workflows' else None
        )
        response = asyncio.run(main.snowluma_webhook(JsonRequest({
            'post_type': 'request', 'request_type': 'group', 'sub_type': 'add', 'group_id': 'g2',
            'requester_uin': 'u2', 'request_id': 'f2', 'answer': 'c2',
        })))
        assert response.status_code == 200
        assert response.body == b'{"accepted":true,"handled":true,"status":"manual_review"}'
        assert received[-1] == {'post_type': 'request', 'request_type': 'group', 'sub_type': 'add', 'group_id': 'g2', 'requester_uin': 'u2', 'request_id': 'f2', 'answer': 'c2', 'user_id': 'u2', 'flag': 'f2', 'comment': 'c2'}
        main._dispatch_named_plugin = lambda *_args, **_kwargs: None
        unavailable = asyncio.run(main.snowluma_webhook(JsonRequest({
            'post_type': 'request', 'request_type': 'group', 'group_id': 'g3', 'user_id': 'u3', 'flag': 'f3',
        })))
        assert unavailable.status_code == 200
        assert unavailable.body == b'{"accepted":true,"handled":false,"reason":"join_workflows_plugin_unavailable"}'
    finally:
        main._dispatch_named_plugin = original_dispatch
        main._message_user_reception_gate = original_gate
        main.should_suppress_duplicate_inbound = original_dedupe

    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    inbound = next(node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.AsyncFunctionDef) and node.name == 'snowluma_webhook')
    inbound_source = ast.get_source_segment(source, inbound)
    group_request_source = inbound_source[inbound_source.index("if request_type == 'group'"):inbound_source.index("if post_type == 'notice'")]
    assert "_plugin_route_service('join_workflows')" not in group_request_source
    assert '.handle_group_add_request(' not in group_request_source


def test_join_workflows_state_protocol_is_plugin_owned_and_fail_closed() -> None:
    from app import main
    from plugins.join_workflows import review
    from plugins.join_workflows.plugin import (
        JOIN_WORKFLOWS_STATE_MAINTENANCE_OPERATION,
        JoinWorkflowsPlugin,
    )

    plugin = JoinWorkflowsPlugin()
    original_cleanup = review.cleanup_state
    original_dispatch = main._dispatch_named_plugin
    try:
        review.cleanup_state = lambda: {'removed_processed': 2, 'removed_pending': 3}
        maintenance_result = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': JOIN_WORKFLOWS_STATE_MAINTENANCE_OPERATION,
            '_qqa_internal_payload': {},
        })).to_legacy()
        assert isinstance(maintenance_result, dict) and maintenance_result['join_workflows_operation'] == JOIN_WORKFLOWS_STATE_MAINTENANCE_OPERATION
        assert maintenance_result['decision'] == {'removed_processed': 2, 'removed_pending': 3}
        main._dispatch_named_plugin = lambda name, content, extras: plugin.on_message(PluginContext(content=content, extras=extras)).to_legacy() if name == 'join_workflows' else None
        assert main._join_workflows_maintain_state() is True
        main._dispatch_named_plugin = lambda *_args, **_kwargs: {'decision': {'removed_processed': 2}}
        assert main._join_workflows_maintain_state() is False
    finally:
        review.cleanup_state = original_cleanup
        main._dispatch_named_plugin = original_dispatch

    main_source = (ROOT / 'app' / 'main.py').read_text(encoding='utf-8')
    assert 'JOIN_REQ_PROCESSED_PATH' not in main_source
    assert 'JOIN_REQ_PENDING_CARD_PATH' not in main_source
    assert 'def _cleanup_join_state' not in main_source
    admin_source = (ROOT / 'plugins' / 'join_request_admin' / 'runtime.py').read_text(encoding='utf-8')
    assert 'processed_requests.json' not in admin_source
    assert 'pending_card_updates.json' not in admin_source
    assert 'def _cleanup' not in admin_source


def test_join_workflows_group_increase_is_plugin_owned_and_preserves_notice_contract() -> None:
    from app import main
    from plugins.join_workflows.plugin import JOIN_WORKFLOWS_GROUP_INCREASE_OPERATION, JoinWorkflowsPlugin

    plugin = JoinWorkflowsPlugin()
    downstream: list[dict] = []
    terminal = {'handled': True, 'status': 'kicked_unauthorized_inviter', 'success': True}
    plugin.handle_unauthorized_inviter = lambda _event, *, audit: terminal
    plugin.handle_group_increase = lambda event, *, audit: downstream.append(dict(event)) or {'rename_result': {'handled': True}, 'welcome_result': {'handled': True}}
    operation = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': JOIN_WORKFLOWS_GROUP_INCREASE_OPERATION,
        '_qqa_internal_payload': {'event': {'group_id': 'g1', 'user_id': 'u1'}},
    })).to_legacy()
    assert isinstance(operation, dict) and operation['decision'] == {'kind': 'invite_guard', 'invite_guard_result': terminal}
    assert not downstream
    plugin.handle_unauthorized_inviter = lambda _event, *, audit: {'handled': False, 'status': 'allowed_inviter'}
    ordinary = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': JOIN_WORKFLOWS_GROUP_INCREASE_OPERATION,
        '_qqa_internal_payload': {'event': {'group_id': 'g2', 'user_id': 'u2'}},
    })).to_legacy()
    assert isinstance(ordinary, dict) and ordinary['decision']['kind'] == 'group_increase'
    assert downstream == [{'group_id': 'g2', 'user_id': 'u2'}]

    class JsonRequest:
        def __init__(self, body: dict):
            self.body = body
            self.headers = {
                str(main.SNOWLUMA_CFG['snowluma']['auth']['header_name']): str(main.SNOWLUMA_CFG['snowluma']['auth']['token']),
                'x-qqagent-transport': 'qqbot',
            }
            self.query_params = {}

        async def json(self):
            return self.body

    original_dispatch = main._dispatch_named_plugin
    original_gate = main._message_user_reception_gate
    original_dedupe = main.should_suppress_duplicate_inbound
    try:
        main._message_user_reception_gate = lambda _user_id: (True, '')
        main.should_suppress_duplicate_inbound = lambda **_kwargs: False
        main._dispatch_named_plugin = lambda name, content, extras: (
            plugin.on_message(PluginContext(content=content, extras=extras)).to_legacy() if name == 'join_workflows' else None
        )
        plugin.handle_unauthorized_inviter = lambda _event, *, audit: terminal
        terminal_response = asyncio.run(main.snowluma_webhook(JsonRequest({
            'post_type': 'notice', 'notice_type': 'group_increase', 'group_id': 'g3', 'user_id': 'u3',
        })))
        assert terminal_response.status_code == 200
        assert terminal_response.body == b'{"accepted":true,"handled":true,"invite_guard_result":{"handled":true,"status":"kicked_unauthorized_inviter","success":true}}'
        plugin.handle_unauthorized_inviter = lambda _event, *, audit: {'handled': False}
        ordinary_response = asyncio.run(main.snowluma_webhook(JsonRequest({
            'post_type': 'notice', 'notice_type': 'group_increase', 'group_id': 'g4', 'user_id': 'u4',
        })))
        assert ordinary_response.status_code == 200
        assert ordinary_response.body == b'{"accepted":true,"handled":true,"rename_result":{"handled":true},"welcome_result":{"handled":true}}'
        main._dispatch_named_plugin = lambda *_args, **_kwargs: None
        unavailable = asyncio.run(main.snowluma_webhook(JsonRequest({
            'post_type': 'notice', 'notice_type': 'group_increase', 'group_id': 'g5', 'user_id': 'u5',
        })))
        assert unavailable.body == b'{"accepted":true,"handled":false,"reason":"join_workflows_plugin_unavailable"}'
    finally:
        main._dispatch_named_plugin = original_dispatch
        main._message_user_reception_gate = original_gate
        main.should_suppress_duplicate_inbound = original_dedupe

    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    inbound = next(node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.AsyncFunctionDef) and node.name == 'snowluma_webhook')
    inbound_source = ast.get_source_segment(source, inbound)
    notice_source = inbound_source[inbound_source.index("if post_type == 'notice' and str(body.get('notice_type', '') or '') == 'group_increase'"):inbound_source.index("if _is_user_poke_to_self(body)")]
    assert '_handle_main_group_unauthorized_inviter(' not in notice_source
    assert "_plugin_route_service('join_workflows')" not in notice_source
    assert '.handle_group_increase(' not in notice_source


def test_non_at_business_handle_is_plugin_owned_and_keeps_unhandled_fallback_open() -> None:
    from app import main
    from plugins.non_at_business.plugin import NON_AT_BUSINESS_HANDLE_OPERATION, NonAtBusinessPlugin

    plugin = NonAtBusinessPlugin()
    seen: list[tuple[str, dict]] = []
    dispatcher = lambda _name, _content, _context: None
    expected = {'handled': True, 'reply': 'local reply', 'source': 'non_at_group_command', 'non_at_handler': 'example'}
    plugin.handle_non_at = lambda content, context: seen.append((content, dict(context))) or expected
    operation = plugin.on_message(PluginContext(content='command', extras={
        '_qqa_internal_operation': NON_AT_BUSINESS_HANDLE_OPERATION,
        '_qqa_internal_payload': {'content': 'command'},
        'scene': 'group', 'group_id': 'g1', 'user_id': 'u1', '_plugin_dispatch_named': dispatcher,
    })).to_legacy()
    assert isinstance(operation, dict) and operation['decision'] == {'result': expected}
    assert seen and seen[-1][0] == 'command' and seen[-1][1]['_plugin_dispatch_named'] is dispatcher
    plugin.handle_non_at = lambda _content, _context: None
    assert plugin.on_message(PluginContext(content='unknown', extras={
        '_qqa_internal_operation': NON_AT_BUSINESS_HANDLE_OPERATION,
    })).to_legacy() is None
    assert plugin.on_message(PluginContext(content='ordinary', extras={})).to_legacy() is None

    original_dispatch = main._dispatch_named_plugin
    try:
        plugin.handle_non_at = lambda _content, _context: expected
        main._dispatch_named_plugin = lambda name, content, extras: (
            plugin.on_message(PluginContext.from_legacy(content, extras)).to_legacy() if name == 'non_at_business' else None
        )
        context = {'scene': 'group', 'group_id': 'g2', 'user_id': 'u2', '_plugin_dispatch_named': dispatcher}
        assert main._non_at_business_handle_decision('command', context) == expected
        for routed in (None, {}, {'decision': {}}, {'decision': {'result': 'bad'}}):
            main._dispatch_named_plugin = lambda *_args, routed=routed, **_kwargs: routed
            assert main._non_at_business_handle_decision('unknown', context) is None
    finally:
        main._dispatch_named_plugin = original_dispatch

    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    assert "_plugin_route_service('non_at_business')" not in source
    assert '.handle_non_at(' not in source


def test_media_generation_operations_are_plugin_owned_and_fail_closed() -> None:
    from qq_agent_service.app import router
    from plugins.acestep_singing.plugin import AceStepSingingPlugin
    from plugins.comfyui_wai.plugin import ComfyUIWAIPlugin
    from plugins.cosyvoice_tts.plugin import CosyVoiceTTSPlugin

    request = {'contract': 'qqma_cutscene', 'profile': 'alyx_sfw', 'prompt': 'scene'}
    cases = (
        (ComfyUIWAIPlugin(), 'comfyui_wai.generate.v1'),
        (CosyVoiceTTSPlugin(), 'cosyvoice_tts.generate.v1'),
        (AceStepSingingPlugin(), 'acestep_singing.generate.v1'),
    )
    for plugin, operation in cases:
        seen: list[dict] = []
        plugin.service.generate = lambda received, seen=seen: seen.append(dict(received)) or {'media_path': '/tmp/cutscene.png', 'ok': True}
        result = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': operation, '_qqa_internal_payload': {'request': request},
        })).to_legacy()
        assert isinstance(result, dict) and result['decision'] == {'outcome': 'success', 'result': {'media_path': '/tmp/cutscene.png', 'ok': True}}
        assert seen == [request]
        plugin.service.generate = lambda _request: (_ for _ in ()).throw(ValueError('bad request'))
        rejected = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': operation, '_qqa_internal_payload': {'request': request},
        })).to_legacy()
        assert isinstance(rejected, dict) and rejected['decision'] == {'outcome': 'rejected', 'detail': 'bad request'}
        plugin.service.generate = lambda _request: (_ for _ in ()).throw(RuntimeError('backend unavailable'))
        failed = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': operation, '_qqa_internal_payload': {'request': request},
        })).to_legacy()
        assert isinstance(failed, dict) and failed['decision'] == {'outcome': 'failed'}
        plugin.service.generate = lambda _request: 'malformed result'
        malformed = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': operation, '_qqa_internal_payload': {'request': request},
        })).to_legacy()
        assert isinstance(malformed, dict) and malformed['decision'] == {'outcome': 'failed'}
    original = router._route_named_plugin
    try:
        router._route_named_plugin = lambda *_args, **_kwargs: {'decision': {'generated': 'bad'}}
        assert router._request_plugin_decision('comfyui_wai', 'comfyui_wai.generate.v1', {'request': request}) == {'generated': 'bad'}
        router._route_named_plugin = lambda *_args, **_kwargs: None
        assert router._request_plugin_decision('comfyui_wai', 'comfyui_wai.generate.v1', {'request': request}) is None
    finally:
        router._route_named_plugin = original
    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    assert "_plugin_service('comfyui_wai')" not in source
    assert 'wai.generate(' not in source
    main_source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    assert 'ComfyUIWAIError' not in main_source
    assert 'CosyVoiceTTSError' not in main_source
    assert 'AceStepSingingError' not in main_source


def test_media_internal_endpoints_fail_closed_for_non_success_decisions() -> None:
    from fastapi import HTTPException
    from app import main

    class JsonRequest:
        async def json(self):
            return {'contract': 'test'}

    endpoints = (
        (main.internal_comfyui_wai_generate, 'comfyui_wai_generation_failed'),
        (main.internal_cosyvoice_tts_generate, 'cosyvoice_tts_generation_failed'),
        (main.internal_singing_generate, 'acestep_singing_generation_failed'),
    )
    original = main._media_generation_decision
    try:
        main._media_generation_decision = lambda *_args: {'outcome': 'success', 'result': {'media_path': '/tmp/ok'}}
        for endpoint, _failure in endpoints:
            assert asyncio.run(endpoint(JsonRequest())) == {'media_path': '/tmp/ok'}
        for decision in (
            None,
            {'outcome': 'failed'},
            {'outcome': 'success', 'result': 'malformed'},
        ):
            main._media_generation_decision = lambda *_args, decision=decision: decision
            for endpoint, failure in endpoints:
                try:
                    asyncio.run(endpoint(JsonRequest()))
                    raise AssertionError('non-success media decision must fail closed')
                except HTTPException as exc:
                    assert exc.status_code == 502 and exc.detail == failure
        main._media_generation_decision = lambda *_args: {'outcome': 'rejected', 'detail': 'invalid request'}
        for endpoint, _failure in endpoints:
            try:
                asyncio.run(endpoint(JsonRequest()))
                raise AssertionError('rejected media decision must be a client error')
            except HTTPException as exc:
                assert exc.status_code == 400 and exc.detail == 'invalid request'
    finally:
        main._media_generation_decision = original


def test_group_card_audit_operations_are_plugin_owned() -> None:
    from plugins.group_card_audit.plugin import GroupCardAuditPlugin
    plugin = GroupCardAuditPlugin()
    plugin.parse_group_card = lambda card, expected_game_id='': {'valid': True, 'game_id': card, 'expected': expected_game_id}
    plugin.list_group_members = lambda group_id, refresh=False: ([{'user_id': group_id}], '' if refresh else 'cached')
    parsed = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': 'group_card_audit.parse_card.v1', '_qqa_internal_payload': {'card': 'card', 'expected_game_id': 'id'}})).to_legacy()
    members = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': 'group_card_audit.list_members.v1', '_qqa_internal_payload': {'group_id': 'g1', 'refresh': True}})).to_legacy()
    assert isinstance(parsed, dict) and parsed['decision']['parsed']['game_id'] == 'card'
    assert isinstance(members, dict) and members['decision'] == {'members': [{'user_id': 'g1'}], 'error': ''}
    source = (ROOT / 'qq_agent_service/app/group_identity_gate.py').read_text(encoding='utf-8')
    assert "_plugin_service('group_card_audit')" not in source
    assert '.parse_group_card(' not in source and '.list_group_members(' not in source


def test_title_product_catalog_is_plugin_owned_and_fails_closed() -> None:
    from qq_agent_service.app import merit_products, router
    from plugins.title.plugin import TitlePlugin
    plugin = TitlePlugin()
    catalog = plugin.product_catalog()
    result = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': 'title.product_catalog.v1'})).to_legacy()
    assert isinstance(result, dict) and result['decision']['products'] == catalog
    original = router._route_named_plugin
    try:
        router._route_named_plugin = lambda *_args, **_kwargs: {'decision': {'products': [{'product_id': 'x'}]}}
        assert merit_products._default_products() == [{'product_id': 'x'}]
        router._route_named_plugin = lambda *_args, **_kwargs: {'decision': {'products': ['bad']}}
        assert merit_products._default_products() == []
        router._route_named_plugin = lambda *_args, **_kwargs: None
        assert merit_products._default_products() == []
    finally:
        router._route_named_plugin = original
    source = (ROOT / 'qq_agent_service/app/merit_products.py').read_text(encoding='utf-8')
    assert "_plugin_service('title')" not in source and '.product_catalog(' not in source


def test_pocket_palou_operations_are_plugin_owned_and_purchase_fails_closed() -> None:
    from qq_agent_service.app import asset_market, manager_core, router
    from plugins.pocket_palou.plugin import PocketPalouPlugin
    plugin = PocketPalouPlugin()
    plugin.spend_palou_coins_for_purchase = lambda *_args: ({'palou_coins': 5}, {'tx_id': 't1'})
    plugin.help_text = lambda: 'palou help'
    spend = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': 'pocket_palou.purchase_spend.v1', '_qqa_internal_payload': {'user_id': 'u1', 'amount': 3, 'reason': 'r'}})).to_legacy()
    help_result = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': 'pocket_palou.help_text.v1'})).to_legacy()
    assert isinstance(spend, dict) and spend['decision']['ok'] is True and isinstance(help_result, dict) and help_result['decision']['text'] == 'palou help'
    original = router._route_named_plugin
    try:
        router._route_named_plugin = lambda *_args, **_kwargs: {'decision': {'text': 'plugin help'}}
        assert manager_core._topic_help_reply('palou', False) == 'plugin help'
        router._route_named_plugin = lambda *_args, **_kwargs: None
        assert manager_core._topic_help_reply('palou', False) == '口袋帕佬插件当前不可用喵。'
    finally:
        router._route_named_plugin = original
    for path in (ROOT / 'qq_agent_service/app/asset_market.py', ROOT / 'qq_agent_service/app/manager_core.py'):
        source = path.read_text(encoding='utf-8')
        assert "_plugin_service('pocket_palou')" not in source
    assert '.spend_palou_coins_for_purchase(' not in (ROOT / 'qq_agent_service/app/asset_market.py').read_text(encoding='utf-8')
    assert '.help_text(' not in (ROOT / 'qq_agent_service/app/manager_core.py').read_text(encoding='utf-8')


def test_pocket_palou_purchase_requires_complete_receipt_before_inventory_grant() -> None:
    from qq_agent_service.app import asset_market, router
    original_route, original_find, original_apply = router._route_named_plugin, asset_market.find_purchase_product, asset_market.asset_service.apply_item_changes
    grants: list[dict] = []
    product = {'kind': 'palou', 'item_id': 'palou:ball:test', 'price': 7, 'store': '帕佬商店', 'name': '测试球'}
    try:
        asset_market.find_purchase_product = lambda _name: dict(product)
        asset_market.asset_service.apply_item_changes = lambda *_args, **kwargs: grants.append(kwargs)
        router._route_named_plugin = lambda *_args, **_kwargs: {'decision': {'ok': True, 'wallet': {'palou_coins': 9}, 'tx': {'tx_id': 'tx-1'}}}
        wallet, tx, purchased = asset_market.purchase('u1', '测试球')
        assert wallet['palou_coins'] == 9 and tx['tx_id'] == 'tx-1' and purchased['palou_coin_balance'] == 9
        assert len(grants) == 1 and grants[0]['meta']['fund_tx_id'] == 'tx-1'
        for decision, expected in ((None, 'pocket_palou_plugin_unavailable'), ({'ok': True, 'wallet': {}, 'tx': {}}, 'pocket_palou_plugin_unavailable'), ({'ok': False, 'error': 'coins_insufficient'}, 'coins_insufficient')):
            grants.clear()
            router._route_named_plugin = lambda *_args, **_kwargs: {'decision': decision} if decision is not None else None
            try:
                asset_market.purchase('u1', '测试球')
            except asset_market.asset_service.AssetError as exc:
                assert str(exc) == expected
            else:
                raise AssertionError('invalid purchase decision must fail')
            assert grants == []
    finally:
        router._route_named_plugin, asset_market.find_purchase_product, asset_market.asset_service.apply_item_changes = original_route, original_find, original_apply


def test_active_ingress_has_no_direct_route_runtime_owner() -> None:
    targets = [
        ROOT / 'app/main.py',
        ROOT / 'qq_agent_service/app/router.py',
        ROOT / 'qq_agent_service/app/qqma_session_mirror.py',
        ROOT / 'qq_agent_service/app/openclaw_persistent_backend.py',
        ROOT / 'qq_agent_service/app/group_identity_gate.py',
        ROOT / 'qq_agent_service/app/asset_market.py',
        ROOT / 'qq_agent_service/app/manager_core.py',
        ROOT / 'qq_agent_service/app/merit_products.py',
        ROOT / 'qq_agent_service/app/reply_normalizer.py',
        ROOT / 'plugins/non_at_business/runtime.py',
    ]
    forbidden = ('plugins.',)
    for path in targets:
        source = path.read_text(encoding='utf-8')
        tree = ast.parse(source)
        imports = [
            node.module or ''
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
        ]
        direct_plugin_imports = [name for name in imports if name.startswith(forbidden)]
        typed_error_imports = {
            'plugins.comfyui_wai.plugin', 'plugins.cosyvoice_tts.plugin', 'plugins.acestep_singing.plugin',
        }
        assert not [name for name in direct_plugin_imports if name not in typed_error_imports], path
        if path in {ROOT / 'app/main.py', ROOT / 'qq_agent_service/app/router.py', ROOT / 'plugins/non_at_business/runtime.py'}:
            assert 'get_help_reply' not in source and 'parse_help_command' not in source, path
        assert 'runtime_action(' not in source, path
        assert "'_list_group_members'" not in source, path


def test_auxiliary_plugin_services_expose_only_typed_framework_contracts() -> None:
    from qqa_core import PluginRuntime
    from plugins.group_card_audit import runtime as group_card_runtime
    from plugins.group_card_audit.plugin import GroupCardAuditPlugin
    from plugins.pdf_reader.plugin import PdfReaderPlugin

    assert callable(GroupCardAuditPlugin.parse_group_card)
    assert callable(GroupCardAuditPlugin.list_group_members)
    assert callable(PdfReaderPlugin.extract_context)
    assert not hasattr(GroupCardAuditPlugin, 'runtime_action')
    assert not hasattr(PdfReaderPlugin, 'runtime_action')

    runtime = PluginRuntime()
    original_list_group_members = group_card_runtime._list_group_members
    try:
        group_card_service = runtime.get_service('group_card_audit')
        pdf_service = runtime.get_service('pdf_reader')
        assert group_card_service is not None
        assert pdf_service is not None
        assert group_card_service.parse_group_card('')['valid'] is False
        group_card_runtime._list_group_members = lambda _group_id, refresh=False: ([{'user_id': 'u1'}], '')
        assert group_card_service.list_group_members('g1', refresh=True) == ([{'user_id': 'u1'}], '')
        assert pdf_service.extract_context('ordinary text', {}) is None
    finally:
        group_card_runtime._list_group_members = original_list_group_members
        runtime.reset()


def test_arsenal_domain_operations_are_plugin_owned() -> None:
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    tree = ast.parse(source)
    direct_arsenal_imports = [
        node.module or ''
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and (node.module or '').startswith('qq_agent_service.app.arsenal')
    ]
    assert not direct_arsenal_imports
    for forbidden in (
        'arsenal_catalog_update_runner.',
        'arsenal_catalog_update_recording.',
        'arsenal_session_lifecycle.',
        'qqma_recharge_session_lifecycle.',
        'handle_arsenal_launch_notice_gate(',
    ):
        assert forbidden not in source

    from plugins.arsenal.plugin import ArsenalRouteService

    service = ArsenalRouteService()
    for method in (
        'record_catalog_product', 'run_catalog_action', 'start_catalog_update',
        'resume_catalog_session', 'start_background_workflows',
        'stop_background_workflows', 'lifecycle_status', 'handle_launch_notice',
        'admin_catalog', 'save_admin_product', 'delete_admin_product',
    ):
        assert callable(getattr(service, method, None)), method


def test_arsenal_catalog_service_preserves_runner_result_contracts() -> None:
    from plugins.arsenal import plugin as arsenal_plugin

    service = arsenal_plugin.ArsenalRouteService()
    runner = arsenal_plugin.arsenal_catalog_update_runner
    recording = arsenal_plugin.arsenal_catalog_update_recording
    originals = {
        'active_run_id': runner.active_run_id,
        'validate': runner.validate_recording_product_against_current_detail,
        'tool_result': runner.recording_product_tool_result,
        'record': recording.record_product,
        'bind': recording.bind_catalog_run,
        'run': runner.run_catalog_action,
        'start': runner.start_catalog_update_from_forced_request,
        'resume': runner.resume_catalog_session,
    }
    try:
        runner.active_run_id = lambda: 'run-1'
        recording.bind_catalog_run = lambda body, active_run_id: {'bound': body, 'run_id': active_run_id}
        runner.validate_recording_product_against_current_detail = lambda run_id, payload: {'ok': True}
        recording.record_product = lambda payload: {'ok': True, 'recorded': True, 'payload': payload}
        runner.recording_product_tool_result = lambda result: {**result, 'normalized': True}
        assert service.record_catalog_product({'sku': 's1'}) == {
            'ok': True,
            'recorded': True,
            'payload': {'bound': {'sku': 's1'}, 'run_id': 'run-1'},
            'run_id': 'run-1',
            'normalized': True,
        }
        runner.run_catalog_action = lambda action, body: {'ok': True, 'action': action, 'body': body}
        assert service.run_catalog_action({'action': 'coordinate_click'}) == {
            'ok': True, 'action': 'coordinate_click', 'body': {'action': 'coordinate_click'},
        }
        runner.start_catalog_update_from_forced_request = lambda **kwargs: {'started': True, **kwargs}
        assert service.start_catalog_update({'nonce': 'n', 'run_id': 'r', 'wait_launch_seconds': 7}) == {
            'started': True, 'nonce': 'n', 'run_id': 'r', 'wait_launch_seconds': 7,
        }
        runner.resume_catalog_session = lambda run_id, timeout_seconds: {'submitted': True, 'run_id': run_id, 'timeout_seconds': timeout_seconds}
        assert service.resume_catalog_session({'run_id': 'r', 'timeout_seconds': 9}) == {
            'submitted': True, 'run_id': 'r', 'timeout_seconds': 9,
        }
    finally:
        runner.active_run_id = originals['active_run_id']
        runner.validate_recording_product_against_current_detail = originals['validate']
        runner.recording_product_tool_result = originals['tool_result']
        recording.record_product = originals['record']
        recording.bind_catalog_run = originals['bind']
        runner.run_catalog_action = originals['run']
        runner.start_catalog_update_from_forced_request = originals['start']
        runner.resume_catalog_session = originals['resume']


def test_niuniu_injection_command_classification_is_plugin_owned_and_keeps_gate_fail_open() -> None:
    from app import main
    from plugins.niuniu.plugin import NiuniuPlugin

    plugin = NiuniuPlugin()
    injection = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'niuniu.injection_command_classification.v1',
        '_qqa_internal_payload': {'text': '注入', 'context': {'message_segments': []}},
    })).to_legacy()
    assert isinstance(injection, dict) and injection['decision'] == {'is_injection_command': True}
    ordinary = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'niuniu.injection_command_classification.v1',
        '_qqa_internal_payload': {'text': '注入排行', 'context': {'message_segments': []}},
    })).to_legacy()
    assert isinstance(ordinary, dict) and ordinary['decision'] == {'is_injection_command': False}
    original_classifier = plugin.is_injection_command_text
    try:
        plugin.is_injection_command_text = lambda _text, _context: 'truthy'
        malformed = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': 'niuniu.injection_command_classification.v1',
            '_qqa_internal_payload': {'text': '注入', 'context': {'message_segments': []}},
        })).to_legacy()
        assert isinstance(malformed, dict) and malformed['decision'] == {'is_injection_command': False}
    finally:
        plugin.is_injection_command_text = original_classifier

    original_enabled = main.is_feature_enabled
    original_dispatch = main._dispatch_named_plugin
    wotb_calls: list[dict] = []
    try:
        main.is_feature_enabled = lambda group_id, feature: group_id == 'g1' and feature == 'chat_gate'
        main._dispatch_named_plugin = lambda name, _content, payload: (
            plugin.on_message(PluginContext(content='', extras=payload)).to_legacy()
            if name == 'niuniu' else wotb_calls.append(payload) or {'decision': {'gate': {'allowed': False, 'reply': 'denied'}}}
        )
        denied = main._wotb_gate_for_non_at_injection_command('注入', {'group_id': 'g1', 'user_id': 'u1', 'message_segments': []})
        assert denied == {'handled': True, 'reply': 'denied', 'reason': 'wotb_chat_gate_before_non_at_injection'}
        assert len(wotb_calls) == 1
        assert main._wotb_gate_for_non_at_injection_command('注入排行', {'group_id': 'g1', 'user_id': 'u1', 'message_segments': []}) is None
        assert len(wotb_calls) == 1
        malformed_plugin = NiuniuPlugin()
        malformed_plugin.is_injection_command_text = lambda _text, _context: 'truthy'
        main._dispatch_named_plugin = lambda name, _content, payload: (
            malformed_plugin.on_message(PluginContext(content='', extras=payload)).to_legacy()
            if name == 'niuniu' else (_ for _ in ()).throw(AssertionError('malformed classifier must not invoke WotB'))
        )
        assert main._wotb_gate_for_non_at_injection_command('注入', {'group_id': 'g1', 'user_id': 'u1', 'message_segments': []}) is None
    finally:
        main.is_feature_enabled = original_enabled
        main._dispatch_named_plugin = original_dispatch
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    function = next(node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef) and node.name == '_wotb_gate_for_non_at_injection_command')
    function_source = ast.get_source_segment(source, function)
    assert "_plugin_route_service('niuniu')" not in function_source
    assert '.is_injection_command_text(' not in function_source


def test_injection_gate_service_exception_stays_closed_before_local_route() -> None:
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    function = next(node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef) and node.name == '_wotb_gate_for_non_at_injection_command')

    class RaisingWotbService:
        def chat_gate_identity_check(self, _context, _content):
            raise RuntimeError('gate dependency unavailable')

    events: list[str] = []
    namespace = {
        'Any': object,
        'is_feature_enabled': lambda group_id, feature: group_id == 'g1' and feature == 'chat_gate',
        '_dispatch_named_plugin': lambda name, _content, payload: {'decision': {'is_injection_command': True}} if name == 'niuniu' and payload['_qqa_internal_operation'] == 'niuniu.injection_command_classification.v1' else {'decision': {'outcome': 'failed', 'error': 'RuntimeError:gate dependency unavailable'}} if name == 'wotb' and payload['_qqa_internal_operation'] == 'wotb.chat_gate_identity_check.v1' else None,
        'audit': lambda event, payload: events.append(event),
    }
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(ROOT / 'app/main.py'), 'exec'), namespace)
    result = namespace['_wotb_gate_for_non_at_injection_command']('注入命令', {'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1'})
    downstream_called = False
    if not bool((result or {}).get('handled')):
        downstream_called = True
    assert result and result['handled'] is True
    assert result['reason'] == 'wotb_service_error_gate_closed'
    assert not downstream_called
    assert 'wotb_chat_gate_before_non_at_injection_failed' in events
    assert 'wotb_service_error_gate_closed' in events
    namespace['_dispatch_named_plugin'] = lambda name, _content, _payload: {'decision': {'is_injection_command': True}} if name == 'niuniu' else {'decision': {'gate': {'allowed': 'true'}}}
    malformed = namespace['_wotb_gate_for_non_at_injection_command']('注入命令', {'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1'})
    assert malformed == {'handled': True, 'reply': '身份验证服务暂不可用，请稍后再试。', 'reason': 'wotb_service_unavailable_gate_closed'}
    namespace['_dispatch_named_plugin'] = lambda name, _content, _payload: {'decision': {'is_injection_command': True}} if name == 'niuniu' else {'decision': {'outcome': 'failed', 'error': 'dependency unavailable', 'gate': {'allowed': True}}}
    contradictory = namespace['_wotb_gate_for_non_at_injection_command']('注入命令', {'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1'})
    assert contradictory and contradictory['handled'] is True and contradictory['reason'] == 'wotb_service_error_gate_closed'


def test_proactive_memory_build_trigger_is_plugin_owned() -> None:
    from plugins.proactive.plugin import MEMORY_BUILD_TRIGGER_OPERATION, ProactivePlugin

    plugin = ProactivePlugin()
    captured: dict = {}
    plugin.evaluate_memory_build_trigger = lambda signal: captured.update(signal=signal) or {'enqueued': 1, 'reason': 'queued'}
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': MEMORY_BUILD_TRIGGER_OPERATION,
        '_qqa_internal_payload': {'signal': {'source_kind': 'model_final', 'subtype': 'private_direct_reply'}},
    })).to_legacy()
    assert isinstance(result, dict)
    assert result['decision'] == {'result': {'enqueued': 1, 'reason': 'queued'}}
    assert captured == {'signal': {'source_kind': 'model_final', 'subtype': 'private_direct_reply'}}
    assert plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': MEMORY_BUILD_TRIGGER_OPERATION,
        '_qqa_internal_payload': {'signal': 'bad'},
    })).to_legacy() is None
    for path in (
        ROOT / 'qq_agent_service/app/openclaw_persistent_backend.py',
        ROOT / 'qq_agent_service/app/qqma_session_mirror.py',
    ):
        source = path.read_text(encoding='utf-8')
        assert "_plugin_service('proactive')" not in source
        assert '.evaluate_memory_build_trigger(' not in source
        assert "'proactive.memory_build_trigger.v1'" in source


def _retired_proactive_group_batch_record_is_plugin_owned_and_preserves_capture_failure_boundary() -> None:
    from app import main
    from plugins.proactive.plugin import GROUP_BATCH_RECORD_OPERATION, ProactivePlugin

    plugin = ProactivePlugin()
    record = {
        'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1', 'text': 'recent text',
        'source_facts': [{'type': 'qq_chat_image_path', 'path': '/tmp/image.png'}],
    }
    captured: dict = {}
    plugin.record_group_batch_message = lambda **kwargs: captured.update(kwargs) or {'recorded': True}
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': GROUP_BATCH_RECORD_OPERATION,
        '_qqa_internal_payload': {'record': record},
    })).to_legacy()
    assert isinstance(result, dict)
    assert result['decision'] == {'outcome': 'success', 'result': {'recorded': True}}
    assert captured == record
    assert plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': GROUP_BATCH_RECORD_OPERATION,
        '_qqa_internal_payload': {'record': 'bad'},
    })).to_legacy() is None
    for producer, expected_error in (
        (lambda **_kwargs: 'bad result', 'invalid_group_batch_record_result'),
        (lambda **_kwargs: (_ for _ in ()).throw(RuntimeError('runtime failed')), 'RuntimeError:runtime failed'),
    ):
        plugin.record_group_batch_message = producer
        failed = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': GROUP_BATCH_RECORD_OPERATION,
            '_qqa_internal_payload': {'record': record},
        })).to_legacy()
        assert isinstance(failed, dict)
        assert failed['decision'] == {'outcome': 'failed', 'error': expected_error}

    original_dispatch = main._dispatch_named_plugin
    try:
        for routed in (
            None,
            {},
            {'decision': 'bad'},
            {'decision': {'outcome': 'success', 'result': 'bad'}},
            {'decision': {'outcome': 'failed'}},
            {'decision': {'outcome': 'failed', 'error': ''}},
            {'decision': {'outcome': 'failed', 'error': ['not', 'a', 'string']}},
        ):
            main._dispatch_named_plugin = lambda _name, _content, _extras, routed=routed: routed
            assert main._proactive_group_batch_record('g1', 'u1', 'm1', 'text', record['source_facts']) is None
        main._dispatch_named_plugin = lambda _name, _content, _extras: {
            'decision': {'outcome': 'failed', 'error': 'RuntimeError:runtime failed'},
        }
        try:
            main._proactive_group_batch_record('g1', 'u1', 'm1', 'text', record['source_facts'])
        except RuntimeError as exc:
            assert 'runtime failed' in str(exc)
        else:
            raise AssertionError('failed proactive operation must preserve capture failure audit boundary')
    finally:
        main._dispatch_named_plugin = original_dispatch

    source = (ROOT / 'app' / 'main.py').read_text(encoding='utf-8')
    capture_start = source.index('def _capture_group_memory(')
    capture_end = source.index('\ndef _', capture_start + 1)
    capture_source = source[capture_start:capture_end]
    assert "_plugin_route_service('proactive')" not in capture_source
    assert '.record_group_batch_message(' not in capture_source
    assert '_proactive_group_batch_record(group_id, user_id, message_id, recent_text, image_sources)' in capture_source
    assert capture_source.index('_proactive_group_batch_record(') < capture_source.index("audit('group_recent_context_capture_written'")
    assert capture_source.index('except Exception as exc:') < capture_source.index('append_group_memory(')


def test_main_newcomer_followup_active_is_join_workflows_owned() -> None:
    from app import main
    original = main._dispatch_named_plugin
    try:
        calls = []
        main._dispatch_named_plugin = lambda name, content, extras: calls.append((name, content, extras)) or {'decision': {'active': True}}
        assert main._join_workflows_newcomer_followup_active('g1', 'u1') is True
        assert calls == [('join_workflows', '', {'_qqa_internal_operation': 'join_workflows.newcomer_followup_active.v1', '_qqa_internal_payload': {'group_id': 'g1', 'user_id': 'u1'}})]
        for routed in (None, {}, {'decision': {'active': False}}, {'decision': {'active': 'true'}}, {'decision': {'active': 1}}):
            main._dispatch_named_plugin = lambda *_args, routed=routed, **_kwargs: routed
            assert main._join_workflows_newcomer_followup_active('g1', 'u1') is False
        main._dispatch_named_plugin = lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError('dispatch down'))
        assert main._join_workflows_newcomer_followup_active('g1', 'u1') is False
    finally:
        main._dispatch_named_plugin = original


def test_join_workflows_friend_approval_is_strictly_plugin_owned() -> None:
    from app import main
    from plugins.join_workflows.plugin import JOIN_WORKFLOWS_FRIEND_REQUEST_APPROVAL_OPERATION, JoinWorkflowsPlugin

    plugin = JoinWorkflowsPlugin()
    calls: list[tuple[str, str, dict]] = []

    class Client:
        def set_friend_add_request(self, flag, *, approve, remark):
            calls.append(('friend', str(flag), {'approve': approve, 'remark': remark}))
            return {'ok': True}

        def set_doubt_friends_add_request(self, flag, *, approve):
            calls.append(('doubt', str(flag), {'approve': approve}))
            return {'ok': True}

    import plugins.join_workflows.plugin as plugin_module
    original_client = plugin_module.get_snowluma_client
    original_dispatch = main._dispatch_named_plugin
    try:
        plugin_module.get_snowluma_client = lambda: Client()
        result = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': JOIN_WORKFLOWS_FRIEND_REQUEST_APPROVAL_OPERATION,
            '_qqa_internal_payload': {'event': {'flag': 'friend-1'}, 'approval_channel': 'friend_request'},
        })).to_legacy()
        assert result['decision']['outcome'] == 'processed'
        assert calls == [('friend', 'friend-1', {'approve': True, 'remark': ''})]
        main._dispatch_named_plugin = lambda name, content, extras: (
            plugin.on_message(PluginContext(content=content, extras=extras)).to_legacy() if name == 'join_workflows' else None
        )
        assert main._join_workflows_friend_request_approval_decision({'flag': 'doubt-1'}, 'doubt_friend_request')[0] == 'processed'
        assert calls[-1] == ('doubt', 'doubt-1', {'approve': True})
    finally:
        plugin_module.get_snowluma_client = original_client
        main._dispatch_named_plugin = original_dispatch

    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    adapter = source[source.index('def _join_workflows_friend_request_approval_decision'):source.index('\n\nasync def _dispatch_named_plugin_async')]
    assert 'set_friend_add_request' not in adapter
    assert 'set_doubt_friends_add_request' not in adapter


def test_proactive_inbound_activity_record_is_plugin_owned_and_preserves_tick_owned_flow() -> None:
    from app import main
    from plugins.proactive.plugin import INBOUND_ACTIVITY_RECORD_OPERATION, ProactivePlugin

    plugin = ProactivePlugin()
    activity = {'route_scene': 'group', 'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1', 'text': 'ordinary'}
    captured: dict = {}
    plugin.record_inbound_activity = lambda **kwargs: captured.update(kwargs)
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': INBOUND_ACTIVITY_RECORD_OPERATION,
        '_qqa_internal_payload': {'activity': activity},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'outcome': 'recorded'}
    assert captured == activity
    assert plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': INBOUND_ACTIVITY_RECORD_OPERATION,
        '_qqa_internal_payload': {'activity': 'bad'},
    })).to_legacy() is None
    plugin.record_inbound_activity = lambda **_kwargs: (_ for _ in ()).throw(RuntimeError('activity failed'))
    failed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': INBOUND_ACTIVITY_RECORD_OPERATION,
        '_qqa_internal_payload': {'activity': activity},
    })).to_legacy()
    assert isinstance(failed, dict) and failed['decision'] == {'outcome': 'failed', 'error': 'RuntimeError:activity failed'}

    original_dispatch = main._dispatch_named_plugin
    try:
        main._dispatch_named_plugin = lambda _name, _content, _extras: {'decision': {'outcome': 'recorded'}}
        assert main._proactive_inbound_activity_record(**activity) is None
        for routed in (None, {}, {'decision': 'bad'}, {'decision': {'outcome': 'recorded', 'extra': 'bad'}}, {'decision': {'outcome': 'failed'}}, {'decision': {'outcome': 'failed', 'error': ''}}, {'decision': {'outcome': 'failed', 'error': []}}):
            main._dispatch_named_plugin = lambda _name, _content, _extras, routed=routed: routed
            try:
                main._proactive_inbound_activity_record(**activity)
            except RuntimeError as exc:
                assert str(exc) == 'proactive_plugin_unavailable'
            else:
                raise AssertionError('missing or malformed activity decision must preserve failure audit branch')
        main._dispatch_named_plugin = lambda _name, _content, _extras: {'decision': {'outcome': 'failed', 'error': 'RuntimeError:activity failed'}}
        try:
            main._proactive_inbound_activity_record(**activity)
        except RuntimeError as exc:
            assert str(exc) == 'RuntimeError:activity failed'
        else:
            raise AssertionError('complete plugin failure must preserve failure audit branch')
    finally:
        main._dispatch_named_plugin = original_dispatch

    source = (ROOT / 'app' / 'main.py').read_text(encoding='utf-8')
    route_start = source.index('if not (newcomer_active or team_match_keyword_hit or has_forward_card):')
    route_end = source.index("audit('non_at_group_observed_queue_skipped_tick_owned'", route_start)
    route_source = source[route_start:route_end]
    assert "_plugin_route_service('proactive')" not in route_source
    assert '.record_inbound_activity(' not in route_source
    assert "_proactive_inbound_activity_record('group', group_id, user_id, scheduler_message_id, text)" in route_source
    assert "audit('non_at_group_observed_queue_skipped_tick_owned'" in source[route_end:]


def test_weekly_lifecycle_operations_are_plugin_owned_and_preserve_framework_failure_contracts() -> None:
    from app import main
    from plugins.weekly_legion_report.plugin import (
        WEEKLY_LIFECYCLE_START_OPERATION,
        WEEKLY_LIFECYCLE_STOP_OPERATION,
        WeeklyLegionReportPlugin,
    )

    plugin = WeeklyLegionReportPlugin()
    calls: list[str] = []
    expected = {'started': True, 'repaired': 0}
    plugin.start_background_workflows = lambda: calls.append('start') or expected
    plugin.stop_background_workflows = lambda: calls.append('stop')
    start = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': WEEKLY_LIFECYCLE_START_OPERATION,
    })).to_legacy()
    stop = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': WEEKLY_LIFECYCLE_STOP_OPERATION,
    })).to_legacy()
    assert isinstance(start, dict) and start['decision'] == {'outcome': 'started', 'result': expected}
    assert isinstance(stop, dict) and stop['decision'] == {'outcome': 'stopped'}
    assert calls == ['start', 'stop']

    original_dispatch = main._dispatch_named_plugin
    try:
        main._dispatch_named_plugin = lambda name, _content, extras: plugin.on_message(
            PluginContext(content='', extras=extras)
        ).to_legacy() if name == 'weekly_legion_report' else None
        assert main._weekly_lifecycle_start() == expected
        main._weekly_lifecycle_stop()
        assert calls == ['start', 'stop', 'start', 'stop']
        main._dispatch_named_plugin = lambda *_args, **_kwargs: None
        try:
            main._weekly_lifecycle_start()
        except RuntimeError as exc:
            assert str(exc) == 'weekly_legion_report_plugin_unavailable'
        else:
            raise AssertionError('unavailable weekly start must remain observable to startup audit handling')
        main._weekly_lifecycle_stop()
        failing_plugin = WeeklyLegionReportPlugin()
        failing_plugin.stop_background_workflows = lambda: (_ for _ in ()).throw(RuntimeError('stop failed'))
        main._dispatch_named_plugin = lambda name, _content, extras: failing_plugin.on_message(
            PluginContext(content='', extras=extras)
        ).to_legacy() if name == 'weekly_legion_report' else None
        try:
            main._weekly_lifecycle_stop()
        except RuntimeError as exc:
            assert str(exc) == 'RuntimeError: stop failed'
        else:
            raise AssertionError('complete weekly stop failure must remain observable')
    finally:
        main._dispatch_named_plugin = original_dispatch

    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    lifecycle_source = source[source.index("async def _startup_weekly_auto_finalize()"):source.index('WEEKLY_REPORTS_DIR =')]
    assert "_plugin_route_service('weekly_legion_report')" not in lifecycle_source
    assert 'weekly_service' not in lifecycle_source
    assert lifecycle_source.index('await _arsenal_lifecycle_start()') < lifecycle_source.index('_weekly_lifecycle_start()') < lifecycle_source.index('start_qqma_mirror_listener(')
    shutdown_source = lifecycle_source[lifecycle_source.index("async def _shutdown_weekly_auto_finalize()"):]
    assert shutdown_source.index('await _arsenal_lifecycle_stop()') < shutdown_source.index('_weekly_lifecycle_stop()') < shutdown_source.index('_join_workflows_system_request_poll_lifecycle(')


def test_arsenal_async_lifecycle_operations_are_plugin_owned_and_preserve_framework_contracts() -> None:
    from app import main
    from plugins.arsenal.plugin import (
        ARSENAL_LIFECYCLE_START_OPERATION,
        ARSENAL_LIFECYCLE_STOP_OPERATION,
        ArsenalPlugin,
    )
    from qqa_core.plugin_host import LoadedPlugin

    plugin = ArsenalPlugin()
    calls: list[str] = []

    async def start_success():
        calls.append('start')
        return {'arsenal_session_lifecycle': {'alive': True}}

    async def stop_success():
        calls.append('stop')

    plugin.service.start_background_workflows = start_success
    plugin.service.stop_background_workflows = stop_success
    host = PluginHost([])
    host.plugins = [LoadedPlugin(PluginManifest(name='arsenal', module='unused'), plugin)]
    runtime = PluginRuntime()
    runtime._host = host
    start = asyncio.run(runtime.dispatch_named_async_legacy('arsenal', '', {
        '_qqa_internal_operation': ARSENAL_LIFECYCLE_START_OPERATION,
    }))
    stop = asyncio.run(runtime.dispatch_named_async_legacy('arsenal', '', {
        '_qqa_internal_operation': ARSENAL_LIFECYCLE_STOP_OPERATION,
    }))
    assert isinstance(start, dict) and start['decision'] == {'outcome': 'started', 'result': {'arsenal_session_lifecycle': {'alive': True}}}
    assert isinstance(stop, dict) and stop['decision'] == {'outcome': 'stopped'} and calls == ['start', 'stop']

    original_dispatch = main._dispatch_named_plugin_async
    try:
        main._dispatch_named_plugin_async = lambda name, _content, extras: runtime.dispatch_named_async_legacy(name, '', extras)
        assert asyncio.run(main._arsenal_lifecycle_start()) == {'arsenal_session_lifecycle': {'alive': True}}
        assert asyncio.run(main._arsenal_lifecycle_stop()) is True

        async def failing_start():
            raise RuntimeError('start failed')

        plugin.service.start_background_workflows = failing_start
        try:
            asyncio.run(main._arsenal_lifecycle_start())
        except RuntimeError as exc:
            assert str(exc) == 'start failed'
        else:
            raise AssertionError('complete start failure must remain fail-fast')

        async def cancelled_start():
            raise asyncio.CancelledError()

        plugin.service.start_background_workflows = cancelled_start
        try:
            asyncio.run(main._arsenal_lifecycle_start())
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError('startup cancellation must propagate')

        for routed in (
            None,
            {},
            {'decision': 'bad'},
            {'decision': {'outcome': 'started'}},
            {'decision': {'outcome': 'started', 'result': 'bad'}},
            {'decision': {'outcome': 'failed'}},
            {'decision': {'outcome': 'failed', 'error': ''}},
            {'decision': {'outcome': 'failed', 'error': 1}},
            {'decision': {'outcome': 'failed', 'error': []}},
            {'decision': {'outcome': 'failed', 'error': {}}},
        ):
            async def malformed_dispatch(_name, _content, _extras, routed=routed):
                return routed
            main._dispatch_named_plugin_async = malformed_dispatch
            try:
                asyncio.run(main._arsenal_lifecycle_start())
            except RuntimeError as exc:
                assert str(exc) == 'arsenal_plugin_unavailable'
            else:
                raise AssertionError('unavailable or malformed start must fail-fast')
            assert asyncio.run(main._arsenal_lifecycle_stop()) is False

        async def failed_stop_dispatch(_name, _content, _extras):
            return {'decision': {'outcome': 'failed', 'error': 'stop failed'}}
        main._dispatch_named_plugin_async = failed_stop_dispatch
        try:
            asyncio.run(main._arsenal_lifecycle_stop())
        except RuntimeError as exc:
            assert str(exc) == 'stop failed'
        else:
            raise AssertionError('complete stop failure must remain observable')
    finally:
        main._dispatch_named_plugin_async = original_dispatch

    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    lifecycle_source = source[source.index("async def _startup_weekly_auto_finalize() "):source.index('WEEKLY_REPORTS_DIR =')]
    assert "_plugin_route_service('arsenal')" not in lifecycle_source
    assert '.start_background_workflows(' not in lifecycle_source
    assert '.stop_background_workflows(' not in lifecycle_source
    assert lifecycle_source.index('await _arsenal_lifecycle_start()') < lifecycle_source.index('_weekly_lifecycle_start()')
    assert lifecycle_source.index('await _arsenal_lifecycle_stop()') < lifecycle_source.index('_weekly_lifecycle_stop()')


def test_arsenal_lifecycle_health_status_is_plugin_owned_and_preserves_health_contract() -> None:
    from app import main
    from plugins.arsenal.plugin import ARSENAL_LIFECYCLE_STATUS_OPERATION, ArsenalPlugin

    plugin = ArsenalPlugin()
    expected = {
        'arsenal_session_lifecycle': {'alive': True, 'source': 'arsenal'},
        'qqma_recharge_session_lifecycle': {'alive': True, 'source': 'recharge'},
    }
    ensures: list[bool] = []
    plugin.service.lifecycle_status = lambda *, ensure: ensures.append(ensure) or expected
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': ARSENAL_LIFECYCLE_STATUS_OPERATION,
        '_qqa_internal_payload': {'ensure': True},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'outcome': 'success', 'result': expected}
    assert ensures == [True]
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': ARSENAL_LIFECYCLE_STATUS_OPERATION,
        '_qqa_internal_payload': {'ensure': 1},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'outcome': 'success', 'result': expected}
    assert ensures == [True, False]

    original_dispatch = main._dispatch_named_plugin
    try:
        main._dispatch_named_plugin = lambda name, _content, extras: plugin.on_message(
            PluginContext(content='', extras=extras)
        ).to_legacy() if name == 'arsenal' else None
        assert main._arsenal_lifecycle_status_for_health() == expected
        unavailable = {
            'arsenal_session_lifecycle': {'alive': False, 'reason': 'arsenal_plugin_unavailable'},
            'qqma_recharge_session_lifecycle': {'alive': False, 'reason': 'arsenal_plugin_unavailable'},
        }
        for routed in (
            None,
            {},
            {'decision': 'bad'},
            {'decision': {'outcome': 'success', 'result': {}}},
            {'decision': {'outcome': 'success', 'result': {'arsenal_session_lifecycle': {}, 'qqma_recharge_session_lifecycle': 'bad'}}},
            {'decision': {'outcome': 'failed'}},
            {'decision': {'outcome': 'failed', 'error': ''}},
            {'decision': {'outcome': 'failed', 'error': 1}},
        ):
            main._dispatch_named_plugin = lambda *_args, routed=routed: routed
            assert main._arsenal_lifecycle_status_for_health() == unavailable
        main._dispatch_named_plugin = lambda *_args: {'decision': {'outcome': 'failed', 'error': 'status failed'}}
        try:
            main._arsenal_lifecycle_status_for_health()
        except RuntimeError as exc:
            assert str(exc) == 'status failed'
        else:
            raise AssertionError('complete lifecycle-status failure must remain observable')
    finally:
        main._dispatch_named_plugin = original_dispatch

    original_status = main.qqma_mirror_listener_status
    original_lifecycle = main._arsenal_lifecycle_status_for_health
    try:
        main.qqma_mirror_listener_status = lambda: {'alive': True}
        main._arsenal_lifecycle_status_for_health = lambda: expected
        health = asyncio.run(main.health())
        assert health == {
            'status': 'ok',
            'service': 'qqagent-unified',
            'qqma_mirror_listener': {'alive': True},
            **expected,
        }
    finally:
        main.qqma_mirror_listener_status = original_status
        main._arsenal_lifecycle_status_for_health = original_lifecycle

    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    assert "_plugin_route_service('arsenal')" not in source
    assert '.lifecycle_status(' not in source


def test_alyx_daily_welfare_startup_readiness_is_plugin_owned_and_fail_fast() -> None:
    from app import main
    from plugins.alyx_daily_welfare.plugin import AlyxDailyWelfarePlugin

    plugin = AlyxDailyWelfarePlugin()
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'alyx_daily_welfare.startup_readiness.v1',
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'outcome': 'ready'}
    original_dispatch = main._dispatch_named_plugin
    try:
        main._dispatch_named_plugin = lambda name, _content, extras: plugin.on_message(
            PluginContext(content='', extras=extras)
        ).to_legacy() if name == 'alyx_daily_welfare' else None
        assert main._alyx_daily_welfare_startup_readiness() is None
        for routed in (None, {}, {'decision': 'bad'}, {'decision': {'outcome': 'ready', 'extra': True}}):
            main._dispatch_named_plugin = lambda *_args, routed=routed: routed
            try:
                main._alyx_daily_welfare_startup_readiness()
            except RuntimeError as exc:
                assert str(exc) == 'alyx_daily_welfare_plugin_unavailable'
            else:
                raise AssertionError('missing or malformed readiness must fail startup')
    finally:
        main._dispatch_named_plugin = original_dispatch
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    lifecycle_source = source[source.index("async def _startup_weekly_auto_finalize() "):source.index('WEEKLY_REPORTS_DIR =')]
    assert "_plugin_route_service('alyx_daily_welfare')" not in source
    assert lifecycle_source.index('_alyx_daily_welfare_startup_readiness()') < lifecycle_source.index('_proactive_lifecycle_start()')


def test_join_workflows_owns_newcomer_followup_operations() -> None:
    from plugins.join_workflows.plugin import JoinWorkflowsPlugin
    from qq_agent_service.app import newcomer_followup

    plugin = JoinWorkflowsPlugin()
    original_active = newcomer_followup.active_item
    original_submit = newcomer_followup.submit_newcomer_non_at_message
    try:
        newcomer_followup.active_item = lambda group_id, user_id: {'group_id': group_id, 'user_id': user_id} if group_id == 'g1' else None
        active = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': 'join_workflows.newcomer_followup_active.v1',
            '_qqa_internal_payload': {'group_id': 'g1', 'user_id': 'u1'},
        })).to_legacy()
        inactive = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': 'join_workflows.newcomer_followup_active.v1',
            '_qqa_internal_payload': {'group_id': 'g2', 'user_id': 'u1'},
        })).to_legacy()
        assert isinstance(active, dict) and active['decision'] == {'active': True}
        assert isinstance(inactive, dict) and inactive['decision'] == {'active': False}
        submitted: list[dict] = []
        newcomer_followup.submit_newcomer_non_at_message = lambda **kwargs: submitted.append(kwargs) or {'submitted': True, 'reason': 'active_newcomer_followup'}
        result = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': 'join_workflows.newcomer_followup_submit.v1',
            '_qqa_internal_payload': {'group_id': 'g1', 'user_id': 'u1', 'text': 'hello', 'message_id': 'm1', 'recent': [], 'current_speaker': {'name': 'n'}},
        })).to_legacy()
        assert isinstance(result, dict) and result['decision'] == {'result': {'submitted': True, 'reason': 'active_newcomer_followup'}}
        assert submitted == [{'group_id': 'g1', 'user_id': 'u1', 'text': 'hello', 'message_id': 'm1', 'recent': [], 'current_speaker': {'name': 'n'}}]
    finally:
        newcomer_followup.active_item = original_active
        newcomer_followup.submit_newcomer_non_at_message = original_submit
    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    assert 'def active_newcomer_followup(' not in source
    assert 'def submit_newcomer_non_at_message(' not in source


def test_wotb_news_watcher_lifecycle_is_plugin_owned_and_preserves_framework_contracts() -> None:
    from app import main
    from plugins.wotb import plugin as wotb_plugin

    plugin = wotb_plugin.WotbPlugin()
    original_config = wotb_plugin.get_feature_config
    calls: list[object] = []
    try:
        wotb_plugin.get_feature_config = lambda feature: {'enabled': False, 'feature': feature}
        plugin.service.start_news_watcher = lambda config: calls.append(config) or {'started': False, 'reason': 'disabled'}
        plugin.service.stop_news_watcher = lambda: calls.append('stop')
        start = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': 'wotb.news_watcher_start.v1'})).to_legacy()
        stop = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': 'wotb.news_watcher_stop.v1'})).to_legacy()
        assert start['decision'] == {'outcome': 'started', 'result': {'started': False, 'reason': 'disabled'}}
        assert stop['decision'] == {'outcome': 'stopped'} and calls == [{'enabled': False, 'feature': 'wotb_news'}, 'stop']
    finally:
        wotb_plugin.get_feature_config = original_config

    original_dispatch = main._dispatch_named_plugin
    try:
        main._dispatch_named_plugin = lambda _name, _content, extras: plugin.on_message(PluginContext(content='', extras=extras)).to_legacy()
        main._wotb_news_watcher_start(); main._wotb_news_watcher_stop()
        main._dispatch_named_plugin = lambda *_args, **_kwargs: None
        main._wotb_news_watcher_start(); main._wotb_news_watcher_stop()
        main._dispatch_named_plugin = lambda *_args, **_kwargs: {'decision': {'outcome': 'failed', 'error': 'watcher failed'}}
        for operation in (main._wotb_news_watcher_start, main._wotb_news_watcher_stop):
            try: operation()
            except RuntimeError as exc: assert str(exc) == 'watcher failed'
            else: raise AssertionError('complete watcher failure must remain observable')
    finally:
        main._dispatch_named_plugin = original_dispatch
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    lifecycle = source[source.index('async def _startup_weekly_auto_finalize()'):source.index('WEEKLY_REPORTS_DIR =')]
    assert "_plugin_route_service('wotb')" not in lifecycle and '_wotb_news_cfg(' not in source
    assert lifecycle.index('stop_private_history_reconciler()') < lifecycle.index('_wotb_news_watcher_stop()') < lifecycle.index('stop_qqma_mirror_listener()')


def test_proactive_lifecycle_operations_are_plugin_owned_and_preserve_framework_failure_contracts() -> None:
    from app import main
    from plugins.proactive.plugin import LIFECYCLE_START_OPERATION, LIFECYCLE_STOP_OPERATION, ProactivePlugin

    plugin = ProactivePlugin()
    calls: list[str] = []
    plugin.start = lambda: calls.append('start')
    plugin.stop = lambda: calls.append('stop')
    for operation, outcome in ((LIFECYCLE_START_OPERATION, 'started'), (LIFECYCLE_STOP_OPERATION, 'stopped')):
        result = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': operation})).to_legacy()
        assert isinstance(result, dict) and result['decision'] == {'outcome': outcome}
    assert calls == ['start', 'stop']
    plugin.start = lambda: (_ for _ in ()).throw(RuntimeError('start failed'))
    failed = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': LIFECYCLE_START_OPERATION})).to_legacy()
    assert isinstance(failed, dict) and failed['decision'] == {'outcome': 'failed', 'error': 'RuntimeError:start failed'}

    original_dispatch = main._dispatch_named_plugin
    try:
        main._dispatch_named_plugin = lambda _name, _content, _extras: {'decision': {'outcome': 'started'}}
        assert main._proactive_lifecycle_start() is None
        main._dispatch_named_plugin = lambda _name, _content, _extras: {'decision': {'outcome': 'stopped'}}
        assert main._proactive_lifecycle_stop() is True
        for routed in (None, {}, {'decision': 'bad'}, {'decision': {'outcome': 'started', 'extra': True}}, {'decision': {'outcome': 'failed'}}, {'decision': {'outcome': 'failed', 'error': ''}}):
            main._dispatch_named_plugin = lambda _name, _content, _extras, routed=routed: routed
            try:
                main._proactive_lifecycle_start()
            except RuntimeError:
                pass
            else:
                raise AssertionError('startup must remain fail-fast for malformed lifecycle responses')
            assert main._proactive_lifecycle_stop() is False
        main._dispatch_named_plugin = lambda _name, _content, _extras: {'decision': {'outcome': 'failed', 'error': 'RuntimeError:stop failed'}}
        try:
            main._proactive_lifecycle_stop()
        except RuntimeError as exc:
            assert str(exc) == 'RuntimeError:stop failed'
        else:
            raise AssertionError('complete stop failure must remain observable')
    finally:
        main._dispatch_named_plugin = original_dispatch

    source = (ROOT / 'app' / 'main.py').read_text(encoding='utf-8')
    lifecycle_source = source[source.index("async def _startup_weekly_auto_finalize()"):source.index('WEEKLY_REPORTS_DIR =')]
    assert "_plugin_route_service('proactive')" not in lifecycle_source
    assert '_proactive_lifecycle_start()' in lifecycle_source
    assert '_proactive_lifecycle_stop()' in lifecycle_source


def test_startup_wake_notice_lifecycle_is_plugin_owned_and_main_is_best_effort_only() -> None:
    from app import main
    from plugins.startup_wake_notice.plugin import LIFECYCLE_START_OPERATION, StartupWakeNoticePlugin

    plugin = StartupWakeNoticePlugin()
    original_start = plugin.__class__.__dict__['on_message']
    result = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': LIFECYCLE_START_OPERATION})).to_legacy()
    assert isinstance(result, dict) and result['decision'] in ({'outcome': 'scheduled'}, {'outcome': 'disabled'})
    assert plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': 'other'})).type == PluginResultType.PASS
    assert original_start is StartupWakeNoticePlugin.__dict__['on_message']

    original_dispatch, original_audit = main._dispatch_named_plugin, main.audit
    audits: list[tuple[str, dict]] = []
    try:
        main.audit = lambda event, payload: audits.append((event, payload))
        main._dispatch_named_plugin = lambda name, content, extras: {'decision': {'outcome': 'scheduled'}}
        assert main._start_optional_plugin_lifecycle('startup_wake_notice', LIFECYCLE_START_OPERATION) is True
        for routed in (None, {}, {'decision': 'bad'}, {'decision': {'outcome': 'scheduled', 'extra': True}}, {'decision': {'outcome': 'failed', 'error': 'failed'}}):
            main._dispatch_named_plugin = lambda name, content, extras, routed=routed: routed
            assert main._start_optional_plugin_lifecycle('startup_wake_notice', LIFECYCLE_START_OPERATION) is False
        main._dispatch_named_plugin = lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError('plugin unavailable'))
        assert main._start_optional_plugin_lifecycle('startup_wake_notice', LIFECYCLE_START_OPERATION) is False
    finally:
        main._dispatch_named_plugin, main.audit = original_dispatch, original_audit
    assert len(audits) == 6

    source = (ROOT / 'app' / 'main.py').read_text(encoding='utf-8')
    retired = {'_startup_notice_cfg', '_is_primary_runtime_for_startup_notice', '_startup_notice_targets', '_startup_notice_run', '_startup_notice_thread_entry'}
    defined = {node.name for node in ast.walk(ast.parse(source)) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    assert not (retired & defined)
    lifecycle_source = source[source.index('async def _startup_weekly_auto_finalize()'):source.index('WEEKLY_REPORTS_DIR =')]
    assert lifecycle_source.index('_wotb_news_watcher_start()') < lifecycle_source.index("_start_optional_plugin_lifecycle('startup_wake_notice', 'startup_wake_notice.lifecycle_start.v1')")
    assert 'send_group_text' not in lifecycle_source and 'threading.Thread' not in lifecycle_source
    assert 'startup_wake_notice.json' not in source and 'startup_wake_notice.lock' not in source


def test_session_mirror_uses_typed_moderation_event_results() -> None:
    from types import SimpleNamespace
    from qq_agent_service.app import qqma_session_mirror as mirror
    from qq_agent_service.app import router

    payloads: list[dict] = []
    original = router.emit_plugin_event
    try:
        router.emit_plugin_event = lambda event_type, payload: payloads.append({'event_type': event_type, **payload}) or [
            SimpleNamespace(plugin='other', result=PluginResult.handoff(payload={'results': [{'wrong': True}]})),
            SimpleNamespace(plugin='moderation', result=PluginResult.handoff(payload={'results': [{'ok': True}]})),
        ]
        assert mirror._moderation_event_results(
            [{'action': 'mute'}], group_id='g1', source_user_id='u1', source_message_id='m1', dry_run=True,
        ) == [{'ok': True}]
        assert payloads == [{
            'event_type': 'qqa.qqma_moderation_actions.v1', 'actions': [{'action': 'mute'}],
            'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1', 'dry_run': True,
        }]
        router.emit_plugin_event = lambda *_args, **_kwargs: [
            SimpleNamespace(plugin='moderation', result=PluginResult.handoff(payload={'results': ['malformed']})),
        ]
        assert mirror._moderation_event_results(
            [{'action': 'mute'}], group_id='g1', source_user_id='u1', source_message_id='m1', dry_run=False,
        ) == []
    finally:
        router.emit_plugin_event = original

    source = (ROOT / 'qq_agent_service/app/qqma_session_mirror.py').read_text(encoding='utf-8')
    assert "_plugin_service('moderation')" not in source
    assert '.apply_actions(' not in source
    assert source.count('_moderation_event_results(') == 3


if __name__ == '__main__':
    test_target_load_then_full_load_is_once_and_priority_ordered()
    test_named_plugin_mapping_decision_is_thin_and_preserves_context()
    test_equal_priority_target_load_converges_to_manifest_order()
    test_declared_dependency_loads_before_consumer_regardless_of_manifest_order()
    test_invalid_dependency_graph_fails_closed()
    test_event_broadcast_is_priority_ordered_enabled_only_and_failure_isolated()
    test_event_broadcast_uses_manifest_order_after_lazy_equal_priority_load()
    test_domain_plugins_own_their_qqma_event_effects_and_audits()
    test_router_only_emits_generic_events_for_plugin_owned_effects()
    test_prompt_fragments_use_named_plugin_operations_and_preserve_safe_fallbacks()
    test_prompt_fragment_operations_are_plugin_owned()
    test_meme_learning_management_operation_is_plugin_owned_and_fails_closed()
    test_wotb_soft_route_operations_are_plugin_owned()
    test_team_match_due_task_processing_is_plugin_owned_and_nonblocking()
    test_team_match_keyword_classification_uses_named_plugin_strictly()
    test_wotb_security_operations_fail_closed_and_reject_truthy_malformed_values()
    test_help_command_classification_is_plugin_owned_and_fails_closed()
    test_team_match_keyword_classification_is_plugin_owned_and_fails_closed()
    test_pdf_context_extraction_is_plugin_owned_and_malformed_results_are_ignored()
    test_arsenal_private_route_operations_are_plugin_owned_and_fail_closed()
    test_arsenal_record_catalog_product_is_plugin_owned_and_fails_closed()
    test_arsenal_admin_catalog_is_plugin_owned_and_fails_closed()
    test_arsenal_admin_product_delete_is_plugin_owned_and_fails_closed()
    test_arsenal_admin_product_save_is_plugin_owned_and_fails_closed()
    test_arsenal_catalog_action_is_plugin_owned_and_fails_closed()
    test_arsenal_qqma_recharge_action_is_plugin_owned_and_fails_closed()
    test_arsenal_telegram_recharge_update_is_plugin_owned_and_fails_closed()
    test_moderation_group_recall_policy_is_plugin_owned()
    test_moderation_user_poke_reply_is_plugin_owned()
    test_arsenal_catalog_start_is_plugin_owned_and_preserves_legacy_contract()
    test_arsenal_catalog_resume_is_plugin_owned_and_preserves_legacy_contract()
    test_arsenal_launch_notice_gate_is_plugin_owned_and_falls_through_safely()
    test_join_workflows_group_add_request_is_plugin_owned_and_preserves_webhook_contract()
    test_join_workflows_state_protocol_is_plugin_owned_and_fail_closed()
    test_join_workflows_group_increase_is_plugin_owned_and_preserves_notice_contract()
    test_non_at_business_handle_is_plugin_owned_and_keeps_unhandled_fallback_open()
    test_media_generation_operations_are_plugin_owned_and_fail_closed()
    test_media_internal_endpoints_fail_closed_for_non_success_decisions()
    test_group_card_audit_operations_are_plugin_owned()
    test_title_product_catalog_is_plugin_owned_and_fails_closed()
    test_pocket_palou_operations_are_plugin_owned_and_purchase_fails_closed()
    test_pocket_palou_purchase_requires_complete_receipt_before_inventory_grant()
    test_active_ingress_has_no_direct_route_runtime_owner()
    test_auxiliary_plugin_services_expose_only_typed_framework_contracts()
    test_arsenal_domain_operations_are_plugin_owned()
    test_arsenal_catalog_service_preserves_runner_result_contracts()
    test_niuniu_injection_command_classification_is_plugin_owned_and_keeps_gate_fail_open()
    test_injection_gate_service_exception_stays_closed_before_local_route()
    test_proactive_memory_build_trigger_is_plugin_owned()
    test_main_newcomer_followup_active_is_join_workflows_owned()
    test_join_workflows_friend_approval_is_strictly_plugin_owned()
    test_proactive_inbound_activity_record_is_plugin_owned_and_preserves_tick_owned_flow()
    test_weekly_lifecycle_operations_are_plugin_owned_and_preserve_framework_failure_contracts()
    test_arsenal_lifecycle_health_status_is_plugin_owned_and_preserves_health_contract()
    test_alyx_daily_welfare_startup_readiness_is_plugin_owned_and_fail_fast()
    test_join_workflows_owns_newcomer_followup_operations()
    test_wotb_news_watcher_lifecycle_is_plugin_owned_and_preserves_framework_contracts()
    test_proactive_lifecycle_operations_are_plugin_owned_and_preserve_framework_failure_contracts()
    test_startup_wake_notice_lifecycle_is_plugin_owned_and_main_is_best_effort_only()
    test_session_mirror_uses_typed_moderation_event_results()
    print('OK: Stage 9.14b PluginRuntime closure passed')
