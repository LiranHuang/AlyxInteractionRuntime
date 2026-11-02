#!/usr/bin/env python3
from pathlib import Path
import sys
import os
import tempfile
import importlib
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from alyx_plugin_runtime.plugin_host import (
    ConfiguredPluginExternalWebhookError,
    ConfiguredPluginHttpCapabilityError,
    ConfiguredPluginOneBotInboundHookError,
    PluginHost,
    PluginRuntime,
    build_default_plugin_host,
)
from alyx_plugin_sdk import FrameworkBridge, PluginContext, PluginManifest, PluginResult, PluginServices


class PassPlugin:
    name = 'pass_plugin'
    priority = 10

    def on_message(self, context):
        return PluginResult.pass_(plugin=self.name)


class ReplyPlugin:
    name = 'reply_plugin'
    priority = 20

    def on_message(self, context):
        return PluginResult.reply_('handled:' + context.content, plugin=self.name)


class NonAtReplyPlugin:
    name = 'non_at_reply'
    priority = 1

    def on_message(self, context):
        assert '_framework_audit' not in context.extras
        assert '_alyx_internal_operation' not in context.extras
        return {'handled': True, 'reply': 'local:' + context.content, 'source': 'untrusted'}


def test_framework_bridge_exposes_air_task_and_group_reply_capabilities():
    submissions = []
    replies = []
    bridge = FrameworkBridge(
        feature_config=lambda _feature: {},
        project_root=ROOT,
        service_root=ROOT,
        session_key=lambda value: value,
        audit_event=lambda _event, _payload: None,
        preview_text=lambda value, _limit: value,
        safe_group_id=lambda value: value,
        worker_post_json=lambda *_args: {},
        send_group_text=lambda *_args, **_kwargs: {},
        mark_group_essence=lambda _message_id: {},
        air_model_task_submitter=lambda payload, scene, user_id, group_id, message_id, session_id: submissions.append({
            'payload': payload, 'scene': scene, 'user_id': user_id, 'group_id': group_id,
            'message_id': message_id, 'session_id': session_id,
        }) or {'task_id': 'task-1', 'session_id': session_id or 'p:u1'},
        group_reply_sender=lambda group_id, text, **kwargs: replies.append((group_id, text, kwargs)) or {'success': True},
        group_image_sender=lambda group_id, image, **kwargs: {'success': True, 'group_id': group_id, 'image': image},
        group_segments_sender=lambda group_id, segments, **kwargs: {'success': True, 'group_id': group_id, 'segments': segments},
        group_mixed_text_image_sender=lambda group_id, text, image, **kwargs: {'success': True, 'group_id': group_id, 'text': text, 'image': image},
        image_segment_builder=lambda image, **kwargs: ({'type': 'image', 'data': {'file': image}}, {'image_payload_type': 'file'}),
    )
    assert bridge.submit_air_model_task(
        {'task': 'review'}, scene='private', user_id='u1', message_id='m1', session_id='p:u1',
    ) == {'task_id': 'task-1', 'session_id': 'p:u1'}
    assert submissions == [{
        'payload': {'task': 'review'}, 'scene': 'private', 'user_id': 'u1',
        'group_id': '', 'message_id': 'm1', 'session_id': 'p:u1',
    }]
    assert bridge.send_group_reply('469117293', 'manual review', source='join_request_qqma_manual_review', context={'flag': 'f1'}, dedupe_ttl_seconds=21600) == {'success': True}
    assert replies == [(
        '469117293', 'manual review',
        {'source': 'join_request_qqma_manual_review', 'context': {'flag': 'f1'}, 'dedupe_ttl_seconds': 21600, 'mention_user_ids': None, 'mention_sender': False},
    )]
    assert bridge.send_group_image('g1', 'file://image.png')['success'] is True
    assert bridge.send_group_segments('g1', [{'type': 'text', 'data': {'text': 'ok'}}])['success'] is True
    assert bridge.send_group_mixed_text_image('g1', 'text', 'file://image.png')['success'] is True
    assert bridge.build_image_segment('file://image.png')[1]['image_payload_type'] == 'file'


def test_dispatcher_orders_plugins_and_stops_on_reply():
    host = PluginHost(manifests=[], services=PluginServices())
    host.plugins = [
        type('Loaded', (), {'instance': PassPlugin(), 'name': 'pass_plugin', 'priority': 10})(),
        type('Loaded', (), {'instance': ReplyPlugin(), 'name': 'reply_plugin', 'priority': 20})(),
    ]
    result = host.dispatch_message(PluginContext(content='ping', scene='private'))
    assert result.reply == 'handled:ping'
    assert result.plugin == 'reply_plugin'


def test_manifest_owned_non_at_registry_overlays_target_delivery_metadata():
    events = []
    host = PluginHost([
        PluginManifest(name='non_at_reply', module='plugins.non_at_reply', enabled=True, config={
            'non_at_handler': {
                'handler_id': 'local_reply', 'order': 7, 'dispatch': 'message',
                'source': 'manifest_source', 'reason': 'manifest_reason',
                'mention_sender': True, 'extract_leading_mentions': False,
                'media_first': True,
            },
        }),
    ], services=PluginServices(logger=lambda event, payload: events.append((event, payload))))
    plugin = NonAtReplyPlugin()
    host.get_plugin = lambda name: plugin if name == 'non_at_reply' else None
    result = host.dispatch_configured_non_at_handlers('hello', {
        'scene': 'group', 'group_id': 'g1', 'user_id': 'u1',
        '_framework_audit': lambda *_args, **_kwargs: None,
        '_alyx_internal_operation': 'outer.operation.v1',
        '_alyx_internal_payload': {'outer': True},
    })
    assert result == {
        'handled': True, 'reply': 'local:hello', 'source': 'manifest_source',
        'plugin': 'non_at_reply', 'non_at_handler': 'local_reply', 'reason': 'manifest_reason',
        'mention_sender': True, 'extract_leading_mentions': False, 'media_first': True,
    }
    assert [event for event, _payload in events] == ['plugin_dispatch_handled']


def test_configured_router_capability_is_targeted_bounded_and_detached():
    class CapabilityPlugin:
        name = 'profile_projection'
        priority = 1

        def __init__(self, decision):
            self.decision = decision
            self.received = None
            self.received_operation = None

        def on_message(self, context):
            self.received = context.extras['_alyx_internal_payload']
            self.received_operation = context.extras['_alyx_internal_operation']
            return PluginResult.reply_('', plugin=self.name, payload={'decision': self.decision})

    manifest = PluginManifest(name='profile_projection', module='plugins.profile_projection', config={
        'router_capabilities': [{'name': 'speaker-binding-projection', 'operation': 'profile_projection.binding_lookup.v1'}],
    })
    plugin = CapabilityPlugin({'binding': {'user_id': 'u1'}})
    host = PluginHost([manifest])
    host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': plugin, 'name': manifest.name, 'priority': 1})()]
    request = {'user_id': 'u1', 'nested': {'source': 'router'}}
    result = host.resolve_configured_router_capability('speaker-binding-projection', request)
    assert result == {'binding': {'user_id': 'u1'}}
    request['nested']['source'] = 'mutated'
    assert plugin.received == {'user_id': 'u1', 'nested': {'source': 'router'}}
    result['binding']['user_id'] = 'mutated'
    assert plugin.decision == {'binding': {'user_id': 'u1'}}

    disabled = PluginHost([PluginManifest(name='profile_projection', module='plugins.profile_projection', enabled=False, config=manifest.config)])
    assert disabled.resolve_configured_router_capability('speaker-binding-projection', {'user_id': 'u1'}) is None
    duplicate = PluginHost([
        manifest,
        PluginManifest(name='second_projection', module='plugins.second_projection', config={
            'router_capabilities': [{'name': 'speaker-binding-projection', 'operation': 'second_projection.binding_lookup.v1'}],
        }),
    ])
    assert duplicate.resolve_configured_router_capability('speaker-binding-projection', {'user_id': 'u1'}) is None
    malformed = PluginHost([PluginManifest(name='profile_projection', module='plugins.profile_projection', config={
        'router_capabilities': [{'name': 'speaker-binding-projection', 'operation': 'other.binding_lookup.v1'}],
    })])
    assert malformed.resolve_configured_router_capability('speaker-binding-projection', {'user_id': 'u1'}) is None

    duplicate_operation = PluginHost([
        manifest,
        PluginManifest(name='second_projection', module='plugins.second_projection', config={
            'router_capabilities': [{'name': 'other-projection', 'operation': 'profile_projection.binding_lookup.v1'}],
        }),
    ])
    assert duplicate_operation.resolve_configured_router_capability('speaker-binding-projection', {'user_id': 'u1'}) is None

    plugin.decision = {'nested': {'a': {'b': {'c': {'d': {'e': {'f': {'g': {'h': {'i': {'j': {'k': {'l': 'too deep'}}}}}}}}}}}}}
    assert host.resolve_configured_router_capability('speaker-binding-projection', {'user_id': 'u1'}) is None

    plugin.decision = {'invalid': {1}}
    assert host.resolve_configured_router_capability('speaker-binding-projection', {'user_id': 'u1'}) is None
    plugin.decision = {'large': 'x' * 24_000}
    assert host.resolve_configured_router_capability('speaker-binding-projection', {'user_id': 'u1'}) is None

    source = (ROOT / 'alyx_interaction_runtime/app/router.py').read_text(encoding='utf-8')
    assert '_find_wotb_binding_for_user' not in source
    assert 'speaker-binding-projection' not in source
    assert "'wotb_binding'" not in source
    assert '_wotb_chat_gate_' not in source
    assert 'wotb-chat-gate-' not in source


def test_non_at_registry_excludes_invalid_and_ambiguous_declarations():
    host = PluginHost([
        PluginManifest(name='first', module='plugins.first', config={'non_at_handler': {
            'handler_id': 'same', 'order': 1, 'dispatch': 'message', 'source': 'a', 'reason': 'a',
            'mention_sender': False, 'extract_leading_mentions': False, 'media_first': False,
        }}),
        PluginManifest(name='second', module='plugins.second', config={'non_at_handler': {
            'handler_id': 'same', 'order': 2, 'dispatch': 'message', 'source': 'b', 'reason': 'b',
            'mention_sender': False, 'extract_leading_mentions': False, 'media_first': False,
        }}),
        PluginManifest(name='invalid', module='plugins.invalid', config={'non_at_handler': {'handler_id': 'bad'}}),
    ])
    assert host.configured_non_at_handlers() == []


def test_legacy_context_roundtrip_preserves_existing_fields():
    ctx = PluginContext.from_legacy('hello', {'scene': 'group', 'user_id': '1', 'group_id': '2', 'message_segments': [{'type': 'text'}], 'dry_run': True})
    legacy = ctx.to_legacy()
    assert ctx.content == 'hello'
    assert legacy['scene'] == 'group'
    assert legacy['user_id'] == '1'
    assert legacy['dry_run'] is True
    assert legacy['message_segments'] == [{'type': 'text'}]


def test_manifest_from_dict_defines_plugin_contract():
    manifest = PluginManifest.from_dict({
        'name': 'x', 'module': 'plugins.x.plugin', 'priority': 7, 'permissions': ['media.send'], 'depends_on': ['media'],
        'qqma_output_postprocessors': [{'name': 'x_stage', 'operation': 'x.output.v1', 'order': 10}],
    })
    assert manifest.name == 'x'
    assert manifest.module == 'plugins.x.plugin'
    assert manifest.priority == 7
    assert manifest.permissions == ['media.send']
    assert manifest.depends_on == ['media']
    assert manifest.qqma_output_postprocessors == [{'name': 'x_stage', 'operation': 'x.output.v1', 'order': 10}]


def test_qqma_output_postprocessors_are_targeted_ordered_and_ambiguity_isolated():
    host = PluginHost([
        PluginManifest(name='persona', module='plugins.persona', priority=60, qqma_output_postprocessors=[
            {'name': 'persona_scene', 'operation': 'persona.scene.v1', 'order': 10},
            {'name': 'persona_affinity', 'operation': 'persona.affinity.v1', 'order': 30},
        ]),
        PluginManifest(name='economy', module='plugins.economy', priority=34, qqma_output_postprocessors=[
            {'name': 'economy_items', 'operation': 'economy.items.v1', 'order': 20},
        ]),
        PluginManifest(name='bad_owner', module='plugins.bad_owner', qqma_output_postprocessors=[
            {'name': 'bad_owner_stage', 'operation': 'other.output.v1', 'order': 40},
        ]),
        PluginManifest(name='ambiguous_name', module='plugins.ambiguous_name', qqma_output_postprocessors=[
            {'name': 'economy_items', 'operation': 'ambiguous_name.output.v1', 'order': 50},
        ]),
        PluginManifest(name='ambiguous_order', module='plugins.ambiguous_order', qqma_output_postprocessors=[
            {'name': 'ambiguous_order_stage', 'operation': 'ambiguous_order.output.v1', 'order': 30},
        ]),
        PluginManifest(name='duplicate_operation', module='plugins.duplicate_operation', qqma_output_postprocessors=[
            {'name': 'duplicate_operation_first', 'operation': 'duplicate_operation.shared.v1', 'order': 60},
            {'name': 'duplicate_operation_second', 'operation': 'duplicate_operation.shared.v1', 'order': 70},
        ]),
    ])
    assert host.qqma_output_postprocessors() == [
        {'plugin': 'persona', 'name': 'persona_scene', 'operation': 'persona.scene.v1', 'order': 10, 'metadata_keys': [], 'manifest_position': 0},
    ]
    valid_host = PluginHost([
        PluginManifest(name='persona', module='plugins.persona', qqma_output_postprocessors=[
            {'name': 'persona_scene', 'operation': 'persona.scene.v1', 'order': 10},
            {'name': 'persona_affinity', 'operation': 'persona.affinity.v1', 'order': 30},
        ]),
        PluginManifest(name='economy', module='plugins.economy', qqma_output_postprocessors=[
            {'name': 'economy_items', 'operation': 'economy.items.v1', 'order': 20},
        ]),
    ])
    runtime = PluginRuntime()
    runtime._host = valid_host
    assert [item['name'] for item in runtime.qqma_output_postprocessors()] == [
        'persona_scene', 'economy_items', 'persona_affinity',
    ]


def test_qqma_output_postprocessor_pipeline_is_sequential_and_failure_isolated():
    previous = {name: os.environ.get(name) for name in ('ALYX_RUNTIME_ROOT', 'OPENCLAW_CONFIG_PATH', 'OPENCLAW_BIN')}
    module_name = 'alyx_interaction_runtime.app.plugin_dispatch'
    sys.modules.pop(module_name, None)
    try:
        with tempfile.TemporaryDirectory() as raw_root:
            root = Path(raw_root)
            (root / 'alyx-runtime.runtime-config.yaml').write_text(
                'agent_runtime:\n  active_agent_id: qqmanageragent\n'
                'external_dependencies:\n  qqmanageragent:\n    project_root: .\n    memory_root: .\n',
                encoding='utf-8',
            )
            for name in ('alyx-runtime.bridge.yaml', 'snowluma.yaml', 'plugins.yaml'):
                (root / name).write_text('{}\n', encoding='utf-8')
            openclaw = root / 'openclaw.json'
            openclaw.write_text('{}\n', encoding='utf-8')
            os.environ['ALYX_RUNTIME_ROOT'] = str(root)
            os.environ['OPENCLAW_CONFIG_PATH'] = str(openclaw)
            os.environ['OPENCLAW_BIN'] = str(openclaw)
            dispatch_module = importlib.import_module(module_name)
            original_audit = dispatch_module.plugin_audit
            dispatch_module.plugin_audit = lambda *_args, **_kwargs: None

            class Runtime:
                def qqma_output_postprocessors(self):
                    return [
                        {'plugin': 'persona', 'name': 'scene', 'operation': 'persona.scene.v1', 'order': 10, 'metadata_keys': ['order']},
                        {'plugin': 'economy', 'name': 'items', 'operation': 'economy.items.v1', 'order': 20, 'metadata_keys': ['order']},
                        {'plugin': 'persona', 'name': 'affinity', 'operation': 'persona.affinity.v1', 'order': 30, 'metadata_keys': ['order']},
                    ]

            calls = []
            def fake_dispatch(plugin, _content, extras):
                operation = extras['_alyx_internal_operation']
                payload = extras['_alyx_internal_payload']
                calls.append((plugin, operation, payload['state']['metadata']['order'][:]))
                state = payload['state']
                if operation == 'persona.scene.v1':
                    state['metadata']['order'].append('scene')
                elif operation == 'economy.items.v1':
                    state['metadata']['order'].append('items')
                    state['reply'] = 'inventory rejected'
                elif operation == 'persona.affinity.v1':
                    state['metadata']['order'].append('affinity')
                    state['media'].append('/tmp/cutscene.png')
                return {'decision': {'outcome': 'available', 'state': state}}

            result = dispatch_module.run_qqma_output_postprocessors(
                {'reply': 'original', 'metadata': {'order': []}, 'audit_events': [], 'media': [], 'delivery_effects': []},
                {'scene': 'group', 'actor_user_id': 'u1', 'group_id': 'g1', 'message_id': 'm1'},
                runtime=Runtime(), dispatch=fake_dispatch,
            )
            assert calls == [
                ('persona', 'persona.scene.v1', []),
                ('economy', 'economy.items.v1', ['scene']),
                ('persona', 'persona.affinity.v1', ['scene', 'items']),
            ]
            assert result == {
                'reply': 'inventory rejected', 'metadata': {'order': ['scene', 'items', 'affinity']},
                'audit_events': [], 'media': ['/tmp/cutscene.png'], 'delivery_effects': [],
            }
            unchanged = dispatch_module.run_qqma_output_postprocessors(
                {'reply': 'keep', 'metadata': {}, 'audit_events': [], 'media': [], 'delivery_effects': []}, {},
                runtime=Runtime(), dispatch=lambda *_args: {'decision': {'outcome': 'failed', 'error': 'ignored'}},
            )
            assert unchanged['reply'] == 'keep' and unchanged['metadata'] == {}

            class IsolatedRuntime:
                @staticmethod
                def qqma_output_postprocessors():
                    return [
                        {'plugin': 'persona', 'name': 'scene', 'operation': 'persona.scene.v1', 'order': 10, 'metadata_keys': ['scene']},
                        {'plugin': 'economy', 'name': 'items', 'operation': 'economy.items.v1', 'order': 20, 'metadata_keys': ['item_changes', 'plugin_effects']},
                        {'plugin': 'persona', 'name': 'affinity', 'operation': 'persona.affinity.v1', 'order': 30, 'metadata_keys': ['affinity', 'plugin_effects']},
                    ]

            isolated_calls = []
            def isolated_dispatch(plugin, _content, extras):
                operation = extras['_alyx_internal_operation']
                state = extras['_alyx_internal_payload']['state']
                isolated_calls.append((plugin, operation, sorted(state['metadata'])))
                if operation == 'persona.scene.v1':
                    state['metadata']['affinity'] = {'delta': 999}
                elif operation == 'economy.items.v1':
                    state['metadata']['plugin_effects'] = {'economy': {'item_changes_accepted': True}}
                else:
                    assert 'item_changes' not in state['metadata']
                    assert state['metadata']['plugin_effects']['economy']['item_changes_accepted'] is True
                return {'decision': {'outcome': 'available', 'state': state}}

            isolated = dispatch_module.run_qqma_output_postprocessors(
                {'reply': 'model', 'metadata': {
                    'scene': {'number': 1}, 'item_changes': [{'item_id': 'fish'}],
                    'affinity': {'delta': 1}, 'unrelated': 'preserve',
                }, 'audit_events': [], 'media': [], 'delivery_effects': []},
                {}, runtime=IsolatedRuntime(), dispatch=isolated_dispatch,
            )
            assert isolated_calls == [
                ('persona', 'persona.scene.v1', ['scene']),
                ('economy', 'economy.items.v1', ['item_changes']),
                ('persona', 'persona.affinity.v1', ['affinity', 'plugin_effects']),
            ]
            assert isolated['metadata'] == {
                'scene': {'number': 1}, 'item_changes': [{'item_id': 'fish'}],
                'affinity': {'delta': 1}, 'unrelated': 'preserve',
                'plugin_effects': {'economy': {'item_changes_accepted': True}},
            }

            router_module = importlib.import_module('alyx_interaction_runtime.app.router')
            original_postprocessors = router_module.run_qqma_output_postprocessors
            original_resolver = router_module.resolve_qqma_output_delivery_effects
            try:
                router_module.run_qqma_output_postprocessors = lambda _state, _context: {
                    'reply': 'processed', 'metadata': {'user_id': 'u1'},
                    'audit_events': [{'event_type': 'plugin_stage', 'payload': {}}],
                    'media': ['/tmp/cutscene.png'], 'delivery_effects': [],
                }
                router_module.resolve_qqma_output_delivery_effects = lambda _state, context: [
                    {'text': 'generic follow-up', 'delivery_key': 'a' * 64},
                ] if context['source_kind'] == 'air_model_reply' and context['delivery_anchor'] == 'm1' else []
                router_events: list[dict] = []
                processed_reply, processed_metadata, delivery_plan = router_module._postprocess_qqma_output(
                    reply='raw', metadata={'user_id': 'u1'}, scene='group', user_id='u1', group_id='g1',
                    message_id='m1', task_type='chat', audit_events=router_events,
                )
            finally:
                router_module.run_qqma_output_postprocessors = original_postprocessors
                router_module.resolve_qqma_output_delivery_effects = original_resolver
            assert processed_reply == 'processed\nMEDIA:/tmp/cutscene.png'
            assert processed_metadata == {'user_id': 'u1'}
            assert delivery_plan == [{'text': 'generic follow-up', 'delivery_key': 'a' * 64}]
            assert router_events == [
                {'event_type': 'plugin_stage', 'payload': {}},
                {'event_type': 'qqma_output_delivery_effects_ready', 'payload': {'effects': delivery_plan}},
            ]
            dispatch_module.plugin_audit = original_audit

            from plugins.economy import plugin as economy_module
            from plugins.persona_progression import plugin as persona_module

            economy = economy_module.EconomyPlugin()
            economy.qqma_cat_item_changes = lambda **_kwargs: {
                'applied': False, 'reason': 'insufficient_items', 'changes': [{'item_id': 'fish', 'delta': -1}],
            }
            economy_result = economy.on_message(PluginContext.from_legacy('', {
                '_alyx_internal_operation': economy_module.QQMA_OUTPUT_CAT_ITEMS_OPERATION,
                '_alyx_internal_payload': {
                    'state': {'reply': 'model reply', 'metadata': {'item_changes': [{'item_id': 'fish'}]}, 'audit_events': [], 'media': [], 'delivery_effects': []},
                    'context': {'actor_user_id': 'u1', 'group_id': 'g1', 'message_id': 'm1'},
                },
            })).payload['decision']
            assert economy_result['outcome'] == 'available'
            assert economy_result['state']['reply'] == '投喂道具库存不足喵，请先去猫猫士多店购买投喂道具。'
            assert 'affinity' not in economy_result['state']['metadata']
            assert economy_result['state']['metadata']['plugin_effects'] == {
                'economy': {'item_changes_accepted': False, 'validated_item_changes': []},
            }

            class Memory:
                def update_possible_scene(self, **kwargs):
                    assert kwargs['user_id'] == 'u1'
                    return {'updated': True, 'number': 7}

            persona = persona_module.PersonaProgressionPlugin(services=PluginServices(memory=Memory()))
            original_wardrobe = persona_module.apply_wardrobe_update
            persona_module.apply_wardrobe_update = lambda **_kwargs: {'updated': True, 'outfit_id': 'coat'}
            try:
                scene_result = persona.on_message(PluginContext.from_legacy('', {
                    '_alyx_internal_operation': persona_module.QQMA_OUTPUT_SCENE_WARDROBE_OPERATION,
                    '_alyx_internal_payload': {
                        'state': {'reply': 'model reply', 'metadata': {'scene': {'outfit': {'id': 'coat'}}}, 'audit_events': [], 'media': [], 'delivery_effects': []},
                        'context': {'actor_user_id': 'u1', 'group_id': 'g1', 'message_id': 'm1'},
                    },
                })).payload['decision']
            finally:
                persona_module.apply_wardrobe_update = original_wardrobe
            assert scene_result['outcome'] == 'available'
            assert [event['event_type'] for event in scene_result['state']['audit_events']] == [
                'qqma_possible_scene_applied', 'qqma_wardrobe_applied',
            ]
            persona._apply_affinity_metadata = lambda _payload: PluginResult.reply_('', plugin=persona.name, payload={'decision': {
                'outcome': 'applied', 'result': {'updated': True},
                'effective_affinity': {'event_type': 'relationship_positive', 'scene_id': 'scene-1'},
                'received_chapter_progress_delta': None, 'suppression': {},
            }})
            persona._generate_qqma_cutscene = lambda _payload: PluginResult.reply_('', plugin=persona.name, payload={'decision': {
                'outcome': 'generated', 'result': {
                    'media_path': '/tmp/cutscene.png', 'scene_id': 'scene-1',
                    'chapter_progress': 1, 'chapter_unlocked': False,
                },
            }})
            affinity_result = persona.on_message(PluginContext.from_legacy('', {
                '_alyx_internal_operation': persona_module.QQMA_OUTPUT_AFFINITY_OPERATION,
                '_alyx_internal_payload': {
                    'state': {'reply': 'model reply', 'metadata': {'affinity': {'delta': 1}}, 'audit_events': [], 'media': [], 'delivery_effects': []},
                    'context': {'actor_user_id': 'u1', 'group_id': 'g1', 'message_id': 'm1'},
                },
            })).payload['decision']
            assert affinity_result['outcome'] == 'available'
            assert affinity_result['state']['media'] == ['/tmp/cutscene.png']
            for malformed in (
                {},
                {'outcome': 'generated', 'result': {}},
                {'outcome': 'generated', 'result': {
                    'media_path': 17, 'scene_id': 'scene-1', 'chapter_progress': 1, 'chapter_unlocked': False,
                }},
                {'outcome': 'generated', 'result': {
                    'media_path': '/tmp/cutscene.png', 'scene_id': '', 'chapter_progress': 1, 'chapter_unlocked': False,
                }},
                {'outcome': 'generated', 'result': {
                    'media_path': '/tmp/cutscene.png', 'scene_id': 'scene-1', 'chapter_progress': True, 'chapter_unlocked': False,
                }},
                {'outcome': 'generated', 'result': {
                    'media_path': '/tmp/cutscene.png', 'scene_id': 'scene-1', 'chapter_progress': 1, 'chapter_unlocked': 'false',
                }},
            ):
                persona._generate_qqma_cutscene = lambda _payload, malformed=malformed: PluginResult.reply_(
                    '', plugin=persona.name, payload={'decision': malformed},
                )
                malformed_result = persona.on_message(PluginContext.from_legacy('', {
                    '_alyx_internal_operation': persona_module.QQMA_OUTPUT_AFFINITY_OPERATION,
                    '_alyx_internal_payload': {
                        'state': {'reply': 'model reply', 'metadata': {'affinity': {'delta': 1}}, 'audit_events': [], 'media': [], 'delivery_effects': []},
                        'context': {'actor_user_id': 'u1', 'group_id': 'g1', 'message_id': 'm1'},
                    },
                })).payload['decision']
                assert malformed_result['outcome'] == 'available'
                assert malformed_result['state']['media'] == []
    finally:
        for cached in tuple(sys.modules):
            if (
                cached == module_name
                or cached.startswith('alyx_interaction_runtime.app.')
                or cached.startswith('plugins.economy')
                or cached.startswith('plugins.persona_progression')
            ):
                sys.modules.pop(cached, None)
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def test_qqma_output_delivery_effects_are_plugin_owned_and_fail_closed():
    from alyx_interaction_runtime.app import plugin_dispatch as dispatch_module

    class Runtime:
        @staticmethod
        def qqma_output_postprocessors():
            return [{'plugin': 'persona', 'name': 'notice', 'operation': 'persona.stage.v1', 'order': 10, 'metadata_keys': []}]

        @staticmethod
        def dispatch_named_legacy(plugin, _content, extras):
            if extras['_alyx_internal_operation'] == 'persona.stage.v1':
                state = extras['_alyx_internal_payload']['state']
                state['delivery_effects'].append({
                    'plugin': plugin, 'operation': 'persona.notice.v1',
                    'payload': {'user_id': 'u1', 'affinity_ret': {'chapter_unlocked': True}},
                })
                return {'decision': {'outcome': 'available', 'state': state}}
            assert extras['_alyx_internal_operation'] == 'persona.notice.v1'
            return {'decision': {'outcome': 'available', 'delivery': {
                'text': '章节已解锁',
            }}}

    state = dispatch_module.run_qqma_output_postprocessors(
        {'reply': 'reply', 'metadata': {}, 'audit_events': [], 'media': [], 'delivery_effects': []},
        {}, runtime=Runtime(), dispatch=Runtime.dispatch_named_legacy,
    )
    assert state['delivery_effects'] == [{
        'plugin': 'persona', 'operation': 'persona.notice.v1',
        'payload': {'user_id': 'u1', 'affinity_ret': {'chapter_unlocked': True}},
    }]
    resolved = dispatch_module.resolve_qqma_output_delivery_effects(
        state, {'delivery_anchor': 'out-1'}, runtime=Runtime(), dispatch=Runtime.dispatch_named_legacy,
    )
    assert len(resolved) == 1
    assert resolved[0]['text'] == '章节已解锁'
    assert len(resolved[0]['delivery_key']) == 64


def test_configured_http_capability_targets_only_its_manifest_plugin():
    class HttpPlugin:
        name = 'http_plugin'
        priority = 10

        def __init__(self):
            self.contexts = []

        def on_message(self, context):
            self.contexts.append(context)
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                'outcome': 'http_success', 'status': 200, 'body': {'ok': True},
            }})

    target = PluginManifest(
        name='http_plugin',
        module='plugins.http_plugin',
        config={'internal_http_capabilities': {'test-http': {'operation': 'http_plugin.handle.v1'}}},
    )
    unrelated = PluginManifest(name='unrelated', module='plugins.unrelated')
    plugin = HttpPlugin()
    host = PluginHost(manifests=[target, unrelated], services=PluginServices())
    host.plugins = [type('Loaded', (), {'manifest': target, 'instance': plugin, 'name': target.name, 'priority': target.priority})()]
    result = host.dispatch_configured_http_capability('test-http', {'value': 1})
    assert result.to_legacy()['decision'] == {'outcome': 'http_success', 'status': 200, 'body': {'ok': True}}
    assert result.to_legacy()['_alyx_internal_http_failure_detail_policy'] == ''
    assert len(plugin.contexts) == 1
    assert plugin.contexts[0].extras['_alyx_internal_operation'] == 'http_plugin.handle.v1'
    assert plugin.contexts[0].extras['_alyx_internal_payload'] == {'request': {'value': 1}, 'capability': 'test-http'}
    assert host.dispatch_configured_http_capability('missing-http', {'value': 1}).type.value == 'PASS'


def test_configured_http_capability_rejects_ambiguous_or_cross_plugin_operations():
    duplicate = [
        PluginManifest(name='one', module='plugins.one', config={'internal_http_capabilities': {'same-http': {'operation': 'one.handle.v1'}}}),
        PluginManifest(name='two', module='plugins.two', config={'internal_http_capabilities': {'same-http': {'operation': 'two.handle.v1'}}}),
    ]
    try:
        PluginHost(manifests=duplicate).dispatch_configured_http_capability('same-http', {})
    except ConfiguredPluginHttpCapabilityError as exc:
        assert str(exc) == 'internal_http_capability_ambiguous:same-http'
    else:
        raise AssertionError('ambiguous capability must fail closed')
    invalid = PluginManifest(name='one', module='plugins.one', config={'internal_http_capabilities': {'one-http': {'operation': 'two.handle.v1'}}})
    try:
        PluginHost(manifests=[invalid]).dispatch_configured_http_capability('one-http', {})
    except ConfiguredPluginHttpCapabilityError as exc:
        assert str(exc) == 'internal_http_capability_operation_invalid:one:one-http'
    else:
        raise AssertionError('cross-plugin operation must fail closed')


def test_configured_http_capability_can_strip_only_top_level_private_keys():
    class HttpPlugin:
        name = 'http_plugin'
        priority = 10

        def on_message(self, context):
            return PluginResult.reply_('', plugin=self.name, payload={'request': context.extras['_alyx_internal_payload']['request']})

    manifest = PluginManifest(name='http_plugin', module='plugins.http_plugin', config={
        'internal_http_capabilities': {'filtered-http': {
            'operation': 'http_plugin.handle.v1', 'request_policy': 'strip_private_keys',
        }},
    })
    host = PluginHost(manifests=[manifest], services=PluginServices())
    host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': HttpPlugin(), 'name': manifest.name, 'priority': manifest.priority})()]
    result = host.dispatch_configured_http_capability('filtered-http', {
        '_private': 'remove', 'visible': {'_nested': 'keep'}, 'items': [{'_nested': 'keep'}],
    }).to_legacy()
    assert result['request'] == {'visible': {'_nested': 'keep'}, 'items': [{'_nested': 'keep'}]}
    invalid = PluginManifest(name='http_plugin', module='plugins.http_plugin', config={
        'internal_http_capabilities': {'filtered-http': {
            'operation': 'http_plugin.handle.v1', 'request_policy': 'anything_else',
        }},
    })
    try:
        PluginHost(manifests=[invalid]).dispatch_configured_http_capability('filtered-http', {})
    except ConfiguredPluginHttpCapabilityError as exc:
        assert str(exc) == 'internal_http_capability_request_policy_invalid:http_plugin:filtered-http'
    else:
        raise AssertionError('unknown request policy must fail closed')


def test_configured_http_capability_can_normalize_nonmapping_body_only_when_declared():
    class HttpPlugin:
        name = 'http_plugin'
        priority = 10
        def on_message(self, context):
            return PluginResult.reply_('', plugin=self.name, payload={'request': context.extras['_alyx_internal_payload']['request']})
    manifest = PluginManifest(name='http_plugin', module='plugins.http_plugin', config={'internal_http_capabilities': {'empty-body': {'operation': 'http_plugin.handle.v1', 'body_policy': 'nonmapping_to_empty_mapping'}}})
    host = PluginHost(manifests=[manifest], services=PluginServices())
    host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': HttpPlugin(), 'name': manifest.name, 'priority': manifest.priority})()]
    for body in ([], 'scalar', None):
        assert host.dispatch_configured_http_capability('empty-body', body).to_legacy()['request'] == {}
    assert host.dispatch_configured_http_capability('empty-body', {'kept': True}).to_legacy()['request'] == {'kept': True}


def test_configured_http_capability_failure_detail_policy_is_closed_and_host_owned():
    class HttpPlugin:
        name = 'http_plugin'
        priority = 10

        def on_message(self, context):
            return PluginResult.reply_('', plugin=self.name, payload={
                'decision': {'outcome': 'http_failed', 'status': 500, 'detail': 'x' * 350},
                '_alyx_internal_http_failure_detail_policy': 'forged-by-plugin',
            })

    manifest = PluginManifest(name='http_plugin', module='plugins.http_plugin', config={
        'internal_http_capabilities': {'detail-http': {
            'operation': 'http_plugin.handle.v1',
            'failure_detail_policy': 'failed_500_detail_300',
        }},
    })
    host = PluginHost(manifests=[manifest], services=PluginServices())
    host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': HttpPlugin(), 'name': manifest.name, 'priority': manifest.priority})()]
    result = host.dispatch_configured_http_capability('detail-http', {}).to_legacy()
    assert result['_alyx_internal_http_failure_detail_policy'] == 'failed_500_detail_300'
    invalid = PluginManifest(name='http_plugin', module='plugins.http_plugin', config={
        'internal_http_capabilities': {'detail-http': {
            'operation': 'http_plugin.handle.v1', 'failure_detail_policy': 300,
        }},
    })
    try:
        PluginHost(manifests=[invalid]).dispatch_configured_http_capability('detail-http', {})
    except ConfiguredPluginHttpCapabilityError as exc:
        assert str(exc) == 'internal_http_capability_failure_detail_policy_invalid:http_plugin:detail-http'
    else:
        raise AssertionError('unknown failure detail policy must fail closed')


def test_configured_http_capability_unavailable_response_is_closed_and_host_owned():
    fallback = {'status': 500, 'detail': 'arsenal_recording_product_failed'}
    manifest = PluginManifest(name='http_plugin', module='plugins.http_plugin', config={
        'internal_http_capabilities': {'fallback-http': {
            'operation': 'http_plugin.handle.v1', 'unavailable_response': fallback,
        }},
    })

    class PassPlugin:
        name = 'http_plugin'
        priority = 10

        def on_message(self, context):
            return PluginResult.pass_(plugin=self.name)

    host = PluginHost(manifests=[manifest], services=PluginServices())
    host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': PassPlugin(), 'name': manifest.name, 'priority': manifest.priority})()]
    assert host.dispatch_configured_http_capability('fallback-http', {}).to_legacy()['decision'] == {
        'outcome': 'http_failed', 'status': 500, 'detail': 'arsenal_recording_product_failed',
    }
    assert PluginHost(manifests=[PluginManifest(name='plain', module='plugins.plain', config={
        'internal_http_capabilities': {'plain-http': {'operation': 'plain.handle.v1'}},
    })]).dispatch_configured_http_capability('plain-http', {}).type.value == 'PASS'
    disabled = PluginManifest(name='http_plugin', module='plugins.http_plugin', enabled=False, config={
        'internal_http_capabilities': {'fallback-http': {
            'operation': 'http_plugin.handle.v1', 'unavailable_response': fallback,
        }},
    })
    assert PluginHost(manifests=[disabled]).dispatch_configured_http_capability('fallback-http', {}).to_legacy()['decision'] == {
        'outcome': 'http_failed', 'status': 500, 'detail': 'arsenal_recording_product_failed',
    }
    enabled = PluginManifest(name='enabled_http_plugin', module='plugins.enabled_http_plugin', config={
        'internal_http_capabilities': {'fallback-http': {'operation': 'enabled_http_plugin.handle.v1'}},
    })
    disabled_shadow = PluginManifest(name='disabled_http_plugin', module='plugins.disabled_http_plugin', enabled=False, config={
        'internal_http_capabilities': {'fallback-http': {
            'operation': 'disabled_http_plugin.handle.v1', 'unavailable_response': fallback,
        }},
    })

    class EnabledPlugin:
        name = 'enabled_http_plugin'
        priority = 10

        def on_message(self, context):
            return PluginResult.reply_('', plugin=self.name, payload={
                'decision': {'outcome': 'http_success', 'status': 200, 'body': {'enabled': True}},
            })

    precedence_host = PluginHost(manifests=[enabled, disabled_shadow], services=PluginServices())
    precedence_host.plugins = [type('Loaded', (), {'manifest': enabled, 'instance': EnabledPlugin(), 'name': enabled.name, 'priority': enabled.priority})()]
    assert precedence_host.dispatch_configured_http_capability('fallback-http', {}).to_legacy()['decision'] == {
        'outcome': 'http_success', 'status': 200, 'body': {'enabled': True},
    }
    second_disabled = PluginManifest(name='second_disabled_http_plugin', module='plugins.second_disabled_http_plugin', enabled=False, config={
        'internal_http_capabilities': {'fallback-http': {
            'operation': 'second_disabled_http_plugin.handle.v1', 'unavailable_response': fallback,
        }},
    })
    try:
        PluginHost(manifests=[disabled, second_disabled]).dispatch_configured_http_capability('fallback-http', {})
    except ConfiguredPluginHttpCapabilityError as exc:
        assert str(exc) == 'internal_http_capability_ambiguous:fallback-http'
    else:
        raise AssertionError('competing disabled fallback declarations must fail closed')
    unloadable = PluginManifest(name='http_plugin', module='plugins.this_module_does_not_exist', config={
        'internal_http_capabilities': {'fallback-http': {
            'operation': 'http_plugin.handle.v1', 'unavailable_response': fallback,
        }},
    })
    assert PluginHost(manifests=[unloadable]).dispatch_configured_http_capability('fallback-http', {}).to_legacy()['decision'] == {
        'outcome': 'http_failed', 'status': 500, 'detail': 'arsenal_recording_product_failed',
    }

    class ForgedSuccessPlugin:
        name = 'http_plugin'
        priority = 10

        def on_message(self, context):
            return PluginResult.reply_('', plugin=self.name, payload={
                'decision': {'outcome': 'http_success', 'status': 200, 'body': {'ok': True}},
                '_alyx_internal_http_unavailable_response': fallback,
            })

    host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': ForgedSuccessPlugin(), 'name': manifest.name, 'priority': manifest.priority})()]
    success = host.dispatch_configured_http_capability('fallback-http', {}).to_legacy()
    assert success['decision'] == {'outcome': 'http_success', 'status': 200, 'body': {'ok': True}}
    assert '_alyx_internal_http_unavailable_response' not in success

    class MalformedPlugin:
        name = 'http_plugin'
        priority = 10

        def on_message(self, context):
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'bad'}})

    host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': MalformedPlugin(), 'name': manifest.name, 'priority': manifest.priority})()]
    assert host.dispatch_configured_http_capability('fallback-http', {}).to_legacy()['decision'] == {'outcome': 'bad'}
    invalid_specs = (
        {}, {'status': 500}, {'detail': 'missing_status'}, {'status': 500, 'detail': 'ok', 'extra': 'no'},
        {'status': True, 'detail': 'ok'}, {'status': 500.0, 'detail': 'ok'}, {'status': '500', 'detail': 'ok'},
        {'status': 502, 'detail': 'ok'}, {'status': 500, 'detail': ''}, {'status': 500, 'detail': 'Upper'},
        {'status': 500, 'detail': 'hyphen-token'}, {'status': 500, 'detail': 'x' * 81}, 'not-a-mapping',
    )
    for unavailable_response in invalid_specs:
        invalid = PluginManifest(name='http_plugin', module='plugins.http_plugin', config={
            'internal_http_capabilities': {'fallback-http': {
                'operation': 'http_plugin.handle.v1', 'unavailable_response': unavailable_response,
            }},
        })
        try:
            PluginHost(manifests=[invalid]).dispatch_configured_http_capability('fallback-http', {})
        except ConfiguredPluginHttpCapabilityError as exc:
            assert str(exc) == 'internal_http_capability_unavailable_response_invalid:http_plugin:fallback-http'
        else:
            raise AssertionError('unavailable response policy must fail closed')


def test_configured_external_webhook_is_target_only_and_normalizes_legacy_contracts():
    class WebhookPlugin:
        name = 'webhook_plugin'
        priority = 10

        def __init__(self):
            self.contexts = []

        def on_message(self, context):
            self.contexts.append(context)
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                'outcome': 'success', 'result': {'ok': True},
            }})

    manifest = PluginManifest(name='webhook_plugin', module='plugins.webhook_plugin', config={'external_webhooks': {
        'telegram/recharge': {
            'operation': 'webhook_plugin.handle.v1',
            'body_policy': 'nonmapping_to_empty_mapping',
            'query_policy': 'dry_run_legacy_truthy',
            'unavailable_response': {'status': 500, 'detail': 'webhook_unavailable'},
        },
    }})
    plugin = WebhookPlugin()
    host = PluginHost(manifests=[manifest], services=PluginServices())
    host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': plugin, 'name': manifest.name, 'priority': manifest.priority})()]
    result = host.dispatch_configured_external_webhook('telegram/recharge', ['not', 'a', 'mapping'], {'dry_run': 'YES'}).to_legacy()
    assert result['decision'] == {'outcome': 'success', 'result': {'ok': True}}
    assert plugin.contexts[0].extras['_alyx_internal_operation'] == 'webhook_plugin.handle.v1'
    assert plugin.contexts[0].extras['_alyx_internal_payload'] == {
        'request': {}, 'webhook': 'telegram/recharge', 'query': {'dry_run': True},
    }
    assert host.dispatch_configured_external_webhook('not-declared/path', {}, {}).type.value == 'PASS'
    assert host.dispatch_configured_external_webhook('invalid-webhook-shape', {}, {}).type.value == 'PASS'


def test_configured_external_webhook_fails_closed_for_bad_or_ambiguous_declarations():
    valid = {
        'operation': 'one.handle.v1',
        'body_policy': 'nonmapping_to_empty_mapping',
        'query_policy': 'dry_run_legacy_truthy',
        'unavailable_response': {'status': 500, 'detail': 'webhook_unavailable'},
    }
    duplicate = [
        PluginManifest(name='one', module='plugins.one', config={'external_webhooks': {'telegram/recharge': valid}}),
        PluginManifest(name='two', module='plugins.two', config={'external_webhooks': {'telegram/recharge': {**valid, 'operation': 'two.handle.v1'}}}),
    ]
    try:
        PluginHost(manifests=duplicate).dispatch_configured_external_webhook('telegram/recharge', {})
    except ConfiguredPluginExternalWebhookError as exc:
        assert str(exc) == 'external_webhook_ambiguous:telegram/recharge'
    else:
        raise AssertionError('ambiguous public webhook must fail closed')
    invalid = PluginManifest(name='one', module='plugins.one', config={'external_webhooks': {
        'telegram/recharge': {**valid, 'operation': 'two.handle.v1'},
    }})
    try:
        PluginHost(manifests=[invalid]).dispatch_configured_external_webhook('telegram/recharge', {})
    except ConfiguredPluginExternalWebhookError as exc:
        assert str(exc) == 'external_webhook_operation_invalid:one:telegram/recharge'
    else:
        raise AssertionError('cross-plugin public webhook must fail closed')
    disabled = PluginManifest(name='one', module='plugins.one', enabled=False, config={'external_webhooks': {
        'telegram/recharge': valid,
    }})
    assert PluginHost(manifests=[disabled]).dispatch_configured_external_webhook('telegram/recharge', {}).to_legacy()['decision'] == {
        'outcome': 'failed',
        'detail': 'webhook_unavailable',
        'error_type': 'configured_plugin_external_webhook_unavailable',
    }
    unloadable = PluginManifest(name='one', module='plugins.this_module_does_not_exist', config={'external_webhooks': {
        'telegram/recharge': valid,
    }})
    assert PluginHost(manifests=[unloadable]).dispatch_configured_external_webhook('telegram/recharge', {}).to_legacy()['decision'] == {
        'outcome': 'failed',
        'detail': 'webhook_unavailable',
        'error_type': 'configured_plugin_external_webhook_unavailable',
    }

    class PassPlugin:
        name = 'one'
        priority = 10

        def on_message(self, context):
            return PluginResult.pass_(plugin=self.name)

    host = PluginHost(manifests=[PluginManifest(name='one', module='plugins.one', config={'external_webhooks': {
        'telegram/recharge': valid,
    }})], services=PluginServices())
    host.plugins = [type('Loaded', (), {'manifest': host.manifests[0], 'instance': PassPlugin(), 'name': 'one', 'priority': 10})()]
    assert host.dispatch_configured_external_webhook('telegram/recharge', {}).to_legacy()['decision'] == {
        'outcome': 'failed',
        'detail': 'webhook_unavailable',
        'error_type': 'configured_plugin_external_webhook_unavailable',
    }


def test_configured_onebot_inbound_hooks_are_target_only_and_project_declared_responses():
    class HookPlugin:
        name = 'hook_plugin'
        priority = 10

        def __init__(self):
            self.contexts = []

        def on_message(self, context):
            self.contexts.append(context)
            operation = context.extras['_alyx_internal_operation']
            if operation == 'hook_plugin.friend.v1':
                body = {'accepted': True, 'handled': True, 'status': 'approved', 'result': {'ok': True}}
            elif operation == 'hook_plugin.group_add.v1':
                body = {'accepted': True, 'handled': True, 'status': 'manual_review'}
            elif operation == 'hook_plugin.poke_self.v1':
                body = {'accepted': True, 'handled': True, 'action': 'reply_poke', 'dry_run': True}
            else:
                body = {'accepted': True, 'handled': True, 'rename_result': {'handled': True}}
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                'outcome': 'onebot_inbound_hook_response', 'status': 200, 'body': body,
            }})

    manifest = PluginManifest(name='hook_plugin', module='plugins.hook_plugin', config={'onebot_inbound_hooks': {
        'request.friend': {'operation': 'hook_plugin.friend.v1', 'unavailable_response': {'status': 503, 'body': {'accepted': True}}},
        'request.group_add': {'operation': 'hook_plugin.group_add.v1', 'unavailable_response': {'status': 200, 'body': {'accepted': True}}},
        'notice.group_increase': {'operation': 'hook_plugin.group_increase.v1', 'unavailable_response': {'status': 200, 'body': {'accepted': True}}},
        'notice.poke_self': {'operation': 'hook_plugin.poke_self.v1', 'unavailable_response': {'status': 503, 'body': {'accepted': True, 'handled': False}}},
    }})
    plugin = HookPlugin()
    host = PluginHost(manifests=[manifest], services=PluginServices())
    host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': plugin, 'name': manifest.name, 'priority': manifest.priority})()]
    friend = host.dispatch_configured_onebot_inbound_hook('request.friend', {'flag': 'f1'}, 'snowluma').to_legacy()
    assert friend['decision'] == {'outcome': 'onebot_inbound_hook_response', 'status': 200, 'body': {
        'accepted': True, 'handled': True, 'status': 'approved', 'result': {'ok': True},
    }}
    assert plugin.contexts[0].extras['_alyx_internal_payload'] == {
        'event': {'flag': 'f1'}, 'hook': 'request.friend', 'transport': 'snowluma',
    }
    group = host.dispatch_configured_onebot_inbound_hook('request.group_add', {'flag': 'g1'}, 'snowluma').to_legacy()
    assert group['decision']['body']['status'] == 'manual_review'
    assert plugin.contexts[1].extras['_alyx_internal_payload'] == {
        'event': {'flag': 'g1'}, 'hook': 'request.group_add', 'transport': 'snowluma',
    }
    increase = host.dispatch_configured_onebot_inbound_hook('notice.group_increase', {'user_id': 'u1'}, 'snowluma').to_legacy()
    assert increase['decision']['body'] == {
        'accepted': True, 'handled': True, 'rename_result': {'handled': True},
    }
    assert plugin.contexts[2].extras['_alyx_internal_payload'] == {
        'event': {'user_id': 'u1'}, 'hook': 'notice.group_increase', 'transport': 'snowluma',
    }
    poke = host.dispatch_configured_onebot_inbound_hook(
        'notice.poke_self',
        {'target_id': 'bot'},
        'qqbot',
        dry_run=True,
        effective_self_id='bot',
    ).to_legacy()
    assert poke['decision']['body'] == {'accepted': True, 'handled': True, 'action': 'reply_poke', 'dry_run': True}
    assert plugin.contexts[3].extras['_alyx_internal_payload'] == {
        'event': {'target_id': 'bot'}, 'hook': 'notice.poke_self', 'transport': 'qqbot', 'dry_run': True,
        'effective_self_id': 'bot',
    }
    assert host.dispatch_configured_onebot_inbound_hook('notice.unknown', {}, 'snowluma').type.value == 'PASS'


def test_configured_onebot_inbound_hooks_fail_closed_for_bad_or_unavailable_declarations():
    valid = {'operation': 'one.friend.v1', 'unavailable_response': {'status': 503, 'body': {'accepted': True}}}
    duplicate = [
        PluginManifest(name='one', module='plugins.one', config={'onebot_inbound_hooks': {'request.friend': valid}}),
        PluginManifest(name='two', module='plugins.two', config={'onebot_inbound_hooks': {
            'request.friend': {'operation': 'two.friend.v1', 'unavailable_response': {'status': 503, 'body': {'accepted': True}}},
        }}),
    ]
    try:
        PluginHost(manifests=duplicate).dispatch_configured_onebot_inbound_hook('request.friend', {}, 'snowluma')
    except ConfiguredPluginOneBotInboundHookError as exc:
        assert str(exc) == 'onebot_inbound_hook_ambiguous:request.friend'
    else:
        raise AssertionError('ambiguous OneBot hook must fail closed')
    invalid = PluginManifest(name='one', module='plugins.one', config={'onebot_inbound_hooks': {
        'request.friend': {'operation': 'two.friend.v1', 'unavailable_response': {'status': 503, 'body': {'accepted': True}}},
    }})
    try:
        PluginHost(manifests=[invalid]).dispatch_configured_onebot_inbound_hook('request.friend', {}, 'snowluma')
    except ConfiguredPluginOneBotInboundHookError as exc:
        assert str(exc) == 'onebot_inbound_hook_operation_invalid:one:request.friend'
    else:
        raise AssertionError('cross-plugin OneBot hook must fail closed')
    disabled = PluginManifest(name='one', module='plugins.one', enabled=False, config={'onebot_inbound_hooks': {
        'request.friend': valid,
    }})
    assert PluginHost(manifests=[disabled]).dispatch_configured_onebot_inbound_hook('request.friend', {}, 'snowluma').to_legacy()['decision'] == {
        'outcome': 'onebot_inbound_hook_response', 'status': 503,
        'body': {'accepted': True},
    }

    class PassPlugin:
        name = 'one'
        priority = 10

        def on_message(self, context):
            return PluginResult.pass_(plugin=self.name)

    manifest = PluginManifest(name='one', module='plugins.one', config={'onebot_inbound_hooks': {'request.friend': valid}})
    host = PluginHost(manifests=[manifest], services=PluginServices())
    host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': PassPlugin(), 'name': 'one', 'priority': 10})()]
    assert host.dispatch_configured_onebot_inbound_hook('request.friend', {}, 'snowluma').to_legacy()['decision']['status'] == 503


def test_configured_health_projections_are_target_only_and_preserve_failure_contracts():
    class HealthPlugin:
        name = 'health_plugin'
        priority = 10

        def __init__(self, decision):
            self.decision = decision
            self.contexts = []

        def on_message(self, context):
            self.contexts.append(context)
            return PluginResult.reply_('', plugin=self.name, payload={'decision': self.decision})

    fallback = {'alive': False, 'reason': 'unavailable'}
    spec = {
        'operation': 'health_plugin.status.v1',
        'payload': {'ensure': True},
        'result_keys': {'plugin_lane': {'unavailable': fallback}},
        'on_failed': 'raise',
    }
    manifest = PluginManifest(name='health_plugin', module='plugins.health_plugin', config={'health_projection': spec})
    plugin = HealthPlugin({'outcome': 'success', 'result': {'plugin_lane': {'alive': True}}})
    host = PluginHost(manifests=[manifest, PluginManifest(name='unrelated', module='plugins.unrelated')])
    host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': plugin, 'name': manifest.name, 'priority': manifest.priority})()]
    assert host.collect_configured_health_projections() == {'plugin_lane': {'alive': True}}
    assert len(plugin.contexts) == 1
    assert plugin.contexts[0].extras['_alyx_internal_operation'] == 'health_plugin.status.v1'
    assert plugin.contexts[0].extras['_alyx_internal_payload'] == {'ensure': True}

    for decision in (
        {'outcome': 'success', 'result': {}},
        {'outcome': 'success', 'result': {'plugin_lane': 'bad'}},
        {'outcome': 'failed'},
        {'outcome': 'failed', 'error': ''},
        {'outcome': 'failed', 'error': 1},
    ):
        plugin.decision = decision
        assert host.collect_configured_health_projections() == {'plugin_lane': fallback}
    plugin.decision = {'outcome': 'failed', 'error': 'status failed'}
    try:
        host.collect_configured_health_projections()
    except RuntimeError as exc:
        assert str(exc) == 'status failed'
    else:
        raise AssertionError('typed health failure must remain observable')

    disabled = PluginManifest(name='health_plugin', module='plugins.health_plugin', enabled=False, config={'health_projection': spec})
    assert PluginHost(manifests=[disabled]).collect_configured_health_projections() == {'plugin_lane': fallback}
    unloadable = PluginManifest(name='health_plugin', module='plugins.module_does_not_exist', config={'health_projection': spec})
    assert PluginHost(manifests=[unloadable]).collect_configured_health_projections() == {'plugin_lane': fallback}

    invalid_specs = (
        {'operation': 'other.status.v1', 'payload': {}, 'result_keys': {'plugin_lane': {'unavailable': fallback}}, 'on_failed': 'raise'},
        {'operation': 'health_plugin.status.v1', 'payload': [], 'result_keys': {'plugin_lane': {'unavailable': fallback}}, 'on_failed': 'raise'},
        {'operation': 'health_plugin.status.v1', 'payload': {}, 'result_keys': {'status': {'unavailable': fallback}}, 'on_failed': 'raise'},
        {'operation': 'health_plugin.status.v1', 'payload': {}, 'result_keys': {'plugin_lane': {'unavailable': fallback}}, 'on_failed': 'fallback'},
    )
    for invalid_spec in invalid_specs:
        invalid = PluginManifest(name='health_plugin', module='plugins.health_plugin', config={'health_projection': invalid_spec})
        try:
            PluginHost(manifests=[invalid]).collect_configured_health_projections()
        except Exception as exc:
            assert exc.__class__.__name__ == 'ConfiguredPluginHealthProjectionError'
        else:
            raise AssertionError('invalid health projection must fail closed')
    duplicate = [
        PluginManifest(name='one', module='plugins.one', config={'health_projection': {
            'operation': 'one.status.v1', 'payload': {}, 'result_keys': {'same_lane': {'unavailable': fallback}}, 'on_failed': 'raise',
        }}),
        PluginManifest(name='two', module='plugins.two', config={'health_projection': {
            'operation': 'two.status.v1', 'payload': {}, 'result_keys': {'same_lane': {'unavailable': fallback}}, 'on_failed': 'raise',
        }}),
    ]
    try:
        PluginHost(manifests=duplicate).collect_configured_health_projections()
    except Exception as exc:
        assert exc.__class__.__name__ == 'ConfiguredPluginHealthProjectionError'
        assert str(exc) == 'health_projection_result_key_ambiguous'
    else:
        raise AssertionError('duplicate health projection keys must fail closed')


def test_configured_admitted_message_ingress_gates_are_closed_targeted_and_ordered():
    class GatePlugin:
        def __init__(self, name, decision, calls):
            self.name = name
            self.priority = 10
            self.decision = decision
            self.calls = calls

        def on_message(self, context):
            self.calls.append((self.name, context.extras))
            return PluginResult.reply_('', plugin=self.name, payload={'decision': self.decision})

    first_spec = {'operation': 'first.gate.v1', 'response_key': 'first_gate', 'order': 10}
    second_spec = {'operation': 'second.gate.v1', 'response_key': 'second_gate', 'order': 20}
    first = PluginManifest(name='first', module='plugins.first', config={'admitted_message_ingress_gate': first_spec})
    second = PluginManifest(name='second', module='plugins.second', config={'admitted_message_ingress_gate': second_spec})
    calls = []
    first_plugin = GatePlugin('first', {'gate_result': {'handled': False}}, calls)
    second_plugin = GatePlugin('second', {'gate_result': {'handled': True, 'reason': 'approved'}}, calls)
    host = PluginHost([first, second, PluginManifest(name='unrelated', module='plugins.unrelated')])
    host.plugins = [
        type('Loaded', (), {'manifest': first, 'instance': first_plugin, 'name': 'first', 'priority': first.priority})(),
        type('Loaded', (), {'manifest': second, 'instance': second_plugin, 'name': 'second', 'priority': second.priority})(),
    ]
    event = {'post_type': 'message', 'message_id': 'm1'}
    assert host.dispatch_configured_admitted_message_ingress_gates(event) == {
        'response_key': 'second_gate', 'result': {'handled': True, 'reason': 'approved'},
    }
    assert [name for name, _extras in calls] == ['first', 'second']
    assert calls[0][1]['_alyx_internal_operation'] == 'first.gate.v1'
    assert calls[0][1]['_alyx_internal_payload'] == {'event': event}

    for decision in ({}, {'gate_result': 'bad'}, {'gate_result': {'handled': 1}}, {'gate_result': {'handled': 'true'}}):
        calls.clear()
        first_plugin.decision = decision
        second_plugin.decision = {'gate_result': {'handled': False}}
        assert host.dispatch_configured_admitted_message_ingress_gates(event) is None
        assert [name for name, _extras in calls] == ['first', 'second']

    disabled = PluginManifest(name='first', module='plugins.first', enabled=False, config={'admitted_message_ingress_gate': first_spec})
    assert PluginHost([disabled]).dispatch_configured_admitted_message_ingress_gates(event) is None
    unloadable = PluginManifest(name='first', module='plugins.missing', config={'admitted_message_ingress_gate': first_spec})
    assert PluginHost([unloadable]).dispatch_configured_admitted_message_ingress_gates(event) is None

    invalid_specs = (
        {'operation': 'second.gate.v1', 'response_key': 'first_gate', 'order': 10},
        {'operation': 'first.gate.v1', 'response_key': 'handled', 'order': 10},
        {'operation': 'first.gate.v1', 'response_key': 'first_gate', 'order': True},
    )
    for invalid_spec in invalid_specs:
        invalid = PluginManifest(name='first', module='plugins.first', config={'admitted_message_ingress_gate': invalid_spec})
        try:
            PluginHost([invalid]).dispatch_configured_admitted_message_ingress_gates(event)
        except Exception as exc:
            assert exc.__class__.__name__ == 'ConfiguredPluginAdmittedMessageIngressGateError'
        else:
            raise AssertionError('invalid admitted-message gate must fail closed')
    duplicate_key = PluginManifest(name='third', module='plugins.third', config={'admitted_message_ingress_gate': {
        'operation': 'third.gate.v1', 'response_key': 'first_gate', 'order': 30,
    }})
    duplicate_order = PluginManifest(name='third', module='plugins.third', config={'admitted_message_ingress_gate': {
        'operation': 'third.gate.v1', 'response_key': 'third_gate', 'order': 10,
    }})
    for invalid in ([first, duplicate_key], [first, duplicate_order]):
        try:
            PluginHost(invalid).dispatch_configured_admitted_message_ingress_gates(event)
        except Exception as exc:
            assert exc.__class__.__name__ == 'ConfiguredPluginAdmittedMessageIngressGateError'
        else:
            raise AssertionError('ambiguous admitted-message gates must fail closed')


def test_memory_topic_guard_is_plugin_scoped_and_generic_output_pipeline(monkeypatch):
    from plugins.memory.plugin import MemoryPlugin
    runtime_root = Path(tempfile.mkdtemp(prefix='air-plugin-dispatch-runtime-'))
    (runtime_root / 'alyx-runtime.runtime-config.yaml').write_text(
        (ROOT / 'alyx_interaction_runtime' / 'config' / 'config.yaml').read_text(encoding='utf-8'), encoding='utf-8'
    )
    (runtime_root / 'alyx-runtime.bridge.yaml').write_text(
        (ROOT / 'config' / 'bridge.yaml').read_text(encoding='utf-8'), encoding='utf-8'
    )
    (runtime_root / 'snowluma.yaml').write_text(
        (ROOT / 'config' / 'adapters' / 'snowluma.yaml').read_text(encoding='utf-8'), encoding='utf-8'
    )
    (runtime_root / 'plugins.yaml').write_text(
        (ROOT / 'alyx_interaction_runtime' / 'config' / 'plugins.yaml').read_text(encoding='utf-8'), encoding='utf-8'
    )
    monkeypatch.setenv('ALYX_RUNTIME_ROOT', str(runtime_root))
    from alyx_interaction_runtime.app.plugin_dispatch import run_qqma_output_postprocessors
    from alyx_interaction_runtime.app import router
    manifest = PluginManifest(name='memory', module='plugins.memory', qqma_output_postprocessors=[{
        'name': 'memory_topic_guard', 'operation': 'memory.qqma_output_topic_guard.v1', 'order': 0, 'metadata_keys': [],
    }])
    plugin = MemoryPlugin(config={'scope': {'default': 'disabled', 'enabled_groups': ['enabled']}})
    host = PluginHost([manifest])
    host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': plugin, 'name': 'memory', 'priority': 47})()]
    dispatch = lambda name, content, context: host.dispatch_named_message(name, PluginContext.from_legacy(content, context)).to_legacy()
    state = {'reply': '这里是贩鸡', 'metadata': {}, 'audit_events': [], 'media': [], 'delivery_effects': []}
    context = {'source_kind': 'air_model_reply', 'current_text': '水母陆战队是什么', 'group_id': 'enabled'}
    result = run_qqma_output_postprocessors(state, context, runtime=host, dispatch=dispatch)
    assert '没有找到这个问题' in result['reply']
    assert [event['event_type'] for event in result['audit_events']] == ['answer_topic_validation_failed', 'stale_topic_answer_rejected']
    assert run_qqma_output_postprocessors(state, {**context, 'group_id': 'disabled'}, runtime=host, dispatch=dispatch)['reply'] == state['reply']
    assert run_qqma_output_postprocessors(state, {**context, 'current_text': '普通聊天'}, runtime=host, dispatch=dispatch)['reply'] == state['reply']
    assert run_qqma_output_postprocessors(state, {**context, 'source_kind': 'mirror'}, runtime=host, dispatch=dispatch)['reply'] == state['reply']
    monkeypatch.setattr(router, 'run_qqma_output_postprocessors', lambda state, context: run_qqma_output_postprocessors(state, context, runtime=host, dispatch=dispatch))
    monkeypatch.setattr(router, 'resolve_qqma_output_delivery_effects', lambda *_args: [])
    events = []
    reply, _metadata, _effects = router._postprocess_qqma_output(
        reply=state['reply'], metadata={}, scene='group', user_id='u1', group_id='enabled', message_id='m1', task_type='chat', audit_events=events, current_text='水母陆战队是什么',
    )
    assert '没有找到这个问题' in reply and any(event['event_type'] == 'stale_topic_answer_rejected' for event in events)
    manifest.enabled = False
    assert run_qqma_output_postprocessors(state, context, runtime=host, dispatch=dispatch)['reply'] == state['reply']


def test_observation_fanout_is_plugin_declared_and_failure_isolated():
    received = []
    class Observer:
        priority = 10
        def __init__(self, name, fail=False):
            self.name = name
            self.fail = fail
        def on_message(self, context):
            payload = context.extras['_alyx_internal_payload']
            received.append((self.name, payload['text']))
            payload['text'] = 'mutated'
            if self.fail:
                raise RuntimeError('observer failed')
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'success', 'wrote': True}})

    def manifest(name, enabled=True):
        return PluginManifest(name=name, module='plugins.' + name, enabled=enabled, config={'admitted_message_actions': [{
            'action': 'observed-group-message', 'operation': name + '.observe.v1', 'receipt': 'wrote_boolean',
        }]})
    manifests = [manifest('broken'), manifest('first'), manifest('second'), manifest('disabled', False)]
    host = PluginHost(manifests)
    host.plugins = [type('Loaded', (), {'manifest': m, 'instance': Observer(m.name, m.name == 'broken'), 'name': m.name, 'priority': 10})() for m in manifests]
    payload = {'text': 'hello'}
    assert host.dispatch_configured_admitted_message_observers('observed-group-message', payload) == 2
    assert received == [('broken', 'hello'), ('first', 'hello'), ('second', 'hello')]
    assert payload == {'text': 'hello'}
    assert host.dispatch_configured_admitted_message_observers('unsubscribed-event', payload) == 0
    from plugins.memory.plugin import MemoryPlugin
    memory_manifest = PluginManifest(name='memory', module='plugins.memory', config={'admitted_message_actions': [{
        'action': 'observed-group-message', 'operation': 'memory.group_capture.v1', 'receipt': 'wrote_boolean',
    }]})
    memory = MemoryPlugin()
    writes = []
    memory.capture_group_message = lambda data: writes.append(data) or True
    memory_host = PluginHost([memory_manifest])
    memory_host.plugins = [type('Loaded', (), {'manifest': memory_manifest, 'instance': memory, 'name': 'memory', 'priority': 10})()]
    assert memory_host.dispatch_configured_admitted_message_observers('observed-group-message', {'group_id': 'g1', 'user_id': 'u1'}) == 1
    assert writes[0]['group_id'] == 'g1'


def test_configured_admitted_message_actions_are_closed_and_targeted():
    class ActionPlugin:
        name = 'memory'
        priority = 10

        def __init__(self):
            self.payloads = []
            self.decision = {'outcome': 'success', 'wrote': True}

        def on_message(self, context):
            self.payloads.append(context.extras)
            return PluginResult.reply_('', plugin=self.name, payload={'decision': self.decision})

    capture_spec = {'action': 'group-memory-capture', 'operation': 'memory.group_capture.v1', 'receipt': 'wrote_boolean'}
    instruction_spec = {'action': 'router-instruction-interaction', 'operation': 'memory.mark_router_instruction_interaction.v1', 'receipt': 'wrote_boolean'}
    turn_spec = {'action': 'router-turn-context', 'operation': 'memory.record_router_turn_context.v1', 'receipt': 'wrote_boolean'}
    forward_incident_spec = {
        'action': 'forward-incident-record', 'operation': 'memory.record_forward_incident.v1',
        'receipt': {'outcome': 'success', 'fields': {'recorded': 'boolean', 'event_id': 'string'}},
    }
    manifest = PluginManifest(name='memory', module='plugins.memory', config={'admitted_message_actions': [capture_spec, instruction_spec, turn_spec, forward_incident_spec]})
    plugin = ActionPlugin()
    host = PluginHost([manifest, PluginManifest(name='unrelated', module='plugins.unrelated')])
    host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': plugin, 'name': 'memory', 'priority': 10})()]
    payload = {'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1'}
    assert host.dispatch_configured_admitted_message_action('group-memory-capture', payload) is True
    assert plugin.payloads == [{
        '_alyx_internal_operation': 'memory.group_capture.v1', '_alyx_internal_payload': payload,
    }]
    assert host.dispatch_configured_admitted_message_action('router-instruction-interaction', payload) is True
    assert plugin.payloads[-1] == {
        '_alyx_internal_operation': 'memory.mark_router_instruction_interaction.v1', '_alyx_internal_payload': payload,
    }
    assert host.dispatch_configured_admitted_message_action('router-turn-context', payload) is True
    assert plugin.payloads[-1] == {
        '_alyx_internal_operation': 'memory.record_router_turn_context.v1', '_alyx_internal_payload': payload,
    }
    forward_receipt = {'outcome': 'success', 'recorded': True, 'event_id': 'incident-1'}
    plugin.decision = forward_receipt
    assert host.resolve_configured_admitted_message_action_receipt('forward-incident-record', payload) == forward_receipt
    assert plugin.payloads[-1] == {
        '_alyx_internal_operation': 'memory.record_forward_incident.v1', '_alyx_internal_payload': payload,
    }
    assert host.dispatch_configured_admitted_message_action('forward-incident-record', payload) is False
    for decision in (
        {}, {'outcome': 'success'}, {'outcome': 'success', 'recorded': 1, 'event_id': 'incident-1'},
        {'outcome': 'success', 'recorded': True, 'event_id': 1}, {'outcome': 'success', 'recorded': False, 'event_id': '', 'extra': True},
    ):
        plugin.decision = decision
        assert host.resolve_configured_admitted_message_action_receipt('forward-incident-record', payload) is None
    from plugins.memory.plugin import MemoryPlugin
    actual_plugin = MemoryPlugin()
    actual_plugin.mark_router_instruction_interaction = lambda _payload: True
    actual_host = PluginHost([manifest])
    actual_host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': actual_plugin, 'name': 'memory', 'priority': 10})()]
    assert actual_host.dispatch_configured_admitted_message_action('router-instruction-interaction', payload) is True
    actual_plugin.mark_router_instruction_interaction = lambda _payload: False
    assert actual_host.dispatch_configured_admitted_message_action('router-instruction-interaction', payload) is False
    import plugins.memory.plugin as memory_plugin_module
    original_writers = (
        memory_plugin_module.record_user_recent_context,
        memory_plugin_module.record_group_recent_context,
        memory_plugin_module.append_user_memory,
    )
    try:
        memory_plugin_module.record_user_recent_context = lambda *_args, **_kwargs: False
        memory_plugin_module.record_group_recent_context = lambda *_args, **_kwargs: False
        memory_plugin_module.append_user_memory = lambda *_args, **_kwargs: False
        no_write = actual_plugin.on_message(PluginContext(content='', extras={
            '_alyx_internal_operation': 'memory.record_router_turn_context.v1',
            '_alyx_internal_payload': {'user_id': 'u1', 'group_id': 'g1', 'role': 'user', 'text': 'no-op'},
        })).to_legacy()
        assert isinstance(no_write, dict) and no_write['decision'] == {'outcome': 'success', 'wrote': False}
        memory_plugin_module.record_group_recent_context = lambda *_args, **_kwargs: True
        partial_write = actual_plugin.on_message(PluginContext(content='', extras={
            '_alyx_internal_operation': 'memory.record_router_turn_context.v1',
            '_alyx_internal_payload': {'user_id': 'u1', 'group_id': 'g1', 'role': 'assistant', 'text': 'persisted'},
        })).to_legacy()
        assert isinstance(partial_write, dict) and partial_write['decision'] == {'outcome': 'success', 'wrote': True}
    finally:
        (
            memory_plugin_module.record_user_recent_context,
            memory_plugin_module.record_group_recent_context,
            memory_plugin_module.append_user_memory,
        ) = original_writers
    for decision in ({}, {'outcome': 'success'}, {'outcome': 'success', 'wrote': 1}, {'outcome': 'failed', 'wrote': True}):
        plugin.decision = decision
        assert host.dispatch_configured_admitted_message_action('group-memory-capture', payload) is False
    assert PluginHost([PluginManifest(name='memory', module='plugins.memory', enabled=False, config={'admitted_message_actions': [capture_spec]})]).dispatch_configured_admitted_message_action('group-memory-capture', payload) is False
    assert PluginHost([PluginManifest(name='memory', module='plugins.missing', config={'admitted_message_actions': [capture_spec]})]).dispatch_configured_admitted_message_action('group-memory-capture', payload) is False
    assert PluginHost([PluginManifest(name='memory', module='plugins.memory', enabled=False, config={'admitted_message_actions': [forward_incident_spec]})]).resolve_configured_admitted_message_action_receipt('forward-incident-record', payload) is None
    invalid_specs = (
        {'action': 'group-memory-capture', 'operation': 'other.capture.v1', 'receipt': 'wrote_boolean'},
        {'action': 'bad action', 'operation': 'memory.group_capture.v1', 'receipt': 'wrote_boolean'},
        {'action': 'group-memory-capture', 'operation': 'memory.group_capture.v1', 'receipt': 'unknown'},
        {'action': 'forward-incident-record', 'operation': 'memory.record_forward_incident.v1', 'receipt': {'outcome': 'success', 'fields': {'outcome': 'string'}}},
    )
    for invalid_spec in invalid_specs:
        try:
            PluginHost([PluginManifest(name='memory', module='plugins.memory', config={'admitted_message_actions': [invalid_spec]})]).dispatch_configured_admitted_message_action('group-memory-capture', payload)
        except Exception as exc:
            assert exc.__class__.__name__ == 'ConfiguredPluginAdmittedMessageActionError'
        else:
            raise AssertionError('invalid admitted-message action must fail closed')
    duplicate = PluginManifest(name='second', module='plugins.second', config={'admitted_message_actions': [{
        'action': 'group-memory-capture', 'operation': 'second.capture.v1', 'receipt': 'wrote_boolean',
    }]})
    try:
        PluginHost([manifest, duplicate]).dispatch_configured_admitted_message_action('group-memory-capture', payload)
    except Exception as exc:
        assert exc.__class__.__name__ == 'ConfiguredPluginAdmittedMessageActionError'
        assert str(exc) == 'admitted_message_action_ambiguous:group-memory-capture'
    else:
        raise AssertionError('duplicate admitted-message action must fail closed')
    local_duplicate = PluginManifest(name='memory', module='plugins.memory', config={'admitted_message_actions': [capture_spec, capture_spec]})
    try:
        PluginHost([local_duplicate]).dispatch_configured_admitted_message_action('group-memory-capture', payload)
    except Exception as exc:
        assert exc.__class__.__name__ == 'ConfiguredPluginAdmittedMessageActionError'
    else:
        raise AssertionError('duplicate action names within one plugin must fail closed')
    router_source = (ROOT / 'alyx_interaction_runtime' / 'app' / 'router.py').read_text(encoding='utf-8')
    assert 'memory.mark_router_instruction_interaction.v1' not in router_source
    assert "shared_dispatch_configured_admitted_message_action('router-instruction-interaction'" in router_source


def test_configured_admitted_message_ingress_router_is_singleton_and_validates_delivery_receipts():
    class IngressPlugin:
        name = 'commands'
        priority = 1

        def __init__(self, decision, *, raises=False):
            self.decision = decision
            self.raises = raises
            self.payloads = []

        def on_message(self, context):
            self.payloads.append(context.extras)
            if self.raises:
                raise RuntimeError('ingress_router_failed')
            return PluginResult.reply_('', plugin=self.name, payload={'decision': self.decision})

    spec = {'name': 'group-business', 'operation': 'commands.admitted_ingress.v1'}
    manifest = PluginManifest(name='commands', module='plugins.commands', config={'admitted_message_ingress_router': spec})
    plugin = IngressPlugin({
        'outcome': 'handled', 'reply': 'done',
        'delivery': {'mode': 'group_reply', 'source': 'commands', 'media_first': True},
    })
    host = PluginHost([manifest])
    host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': plugin, 'name': 'commands', 'priority': 1})()]
    payload = {'content': 'command', 'scene': 'group', 'group_id': 'g1', 'user_id': 'u1'}
    assert host.resolve_configured_admitted_message_ingress_router(payload) == {
        'plugin': 'commands', 'reply': 'done',
        'delivery': {'mode': 'group_reply', 'source': 'commands', 'media_first': True},
    }
    assert plugin.payloads == [{
        '_alyx_internal_operation': 'commands.admitted_ingress.v1',
        '_alyx_internal_payload': {'content': 'command', 'scene': 'group', 'group_id': 'g1', 'user_id': 'u1'},
    }]
    assert payload == {'content': 'command', 'scene': 'group', 'group_id': 'g1', 'user_id': 'u1'}
    plugin.decision = {'outcome': 'pass'}
    assert host.resolve_configured_admitted_message_ingress_router(payload) is None
    for invalid in (
        {'outcome': 'handled', 'reply': 'done'},
        {'outcome': 'handled', 'reply': 'done', 'delivery': {'mode': 'unknown', 'source': 'commands'}},
        {'outcome': 'handled', 'reply': 'done', 'delivery': {'mode': 'group_text', 'source': 'commands', 'media_first': False}},
        {'outcome': 'handled', 'reply': 1, 'delivery': {'mode': 'group_text', 'source': 'commands'}},
    ):
        plugin.decision = invalid
        assert host.resolve_configured_admitted_message_ingress_router(payload) is None
    plugin.raises = True
    assert host.resolve_configured_admitted_message_ingress_router(payload) is None
    duplicate = PluginManifest(name='second', module='plugins.second', config={
        'admitted_message_ingress_router': {'name': 'second-business', 'operation': 'second.admitted_ingress.v1'},
    })
    assert PluginHost([manifest, duplicate]).resolve_configured_admitted_message_ingress_router(payload) is None
    malformed = PluginManifest(name='commands', module='plugins.commands', config={
        'admitted_message_ingress_router': {'name': 'bad name', 'operation': 'commands.admitted_ingress.v1'},
    })
    assert PluginHost([malformed]).resolve_configured_admitted_message_ingress_router(payload) is None


def test_configured_admitted_message_terminal_handlers_are_ordered_reply_only_and_neutral_on_failure():
    class TerminalPlugin:
        def __init__(self, name, decision, *, raises=False):
            self.name = name
            self.priority = 1
            self.decision = decision
            self.raises = raises
            self.payloads = []
            self.contexts = []

        def on_message(self, context):
            self.payloads.append(context.extras)
            self.contexts.append(context)
            if self.raises:
                raise RuntimeError('terminal_handler_failed')
            context.extras['_alyx_internal_payload']['identity']['mutated'] = self.name
            return PluginResult.reply_('', plugin=self.name, payload={'decision': self.decision})

    payload = {
        'content': '@all', 'identity': {'user_id': 'u1'}, 'scene': 'group',
        'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1',
    }
    first_spec = {'name': 'first-terminal', 'operation': 'first.admitted_message_terminal.v1', 'order': 10, 'phase': 'pre_observation'}
    second_spec = {'name': 'second-terminal', 'operation': 'second.admitted_message_terminal.v1', 'order': 20, 'phase': 'pre_observation'}
    first_manifest = PluginManifest(name='first', module='plugins.first', config={'admitted_message_terminal_handler': first_spec})
    second_manifest = PluginManifest(name='second', module='plugins.second', config={'admitted_message_terminal_handler': second_spec})
    first = TerminalPlugin('first', {'outcome': 'pass'})
    second = TerminalPlugin('second', {'outcome': 'handled', 'reply': ''})
    host = PluginHost([first_manifest, second_manifest])
    host.plugins = [
        type('Loaded', (), {'manifest': first_manifest, 'instance': first, 'name': 'first', 'priority': 1})(),
        type('Loaded', (), {'manifest': second_manifest, 'instance': second, 'name': 'second', 'priority': 1})(),
    ]
    assert host.dispatch_configured_admitted_message_terminal_handlers(payload, phase='pre_observation') == {'plugin': 'second', 'reply': ''}
    assert payload == {
        'content': '@all', 'identity': {'user_id': 'u1'}, 'scene': 'group',
        'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1',
    }
    assert len(first.payloads) == 1 and len(second.payloads) == 1
    assert (first.contexts[0].scene, first.contexts[0].group_id, first.contexts[0].user_id, first.contexts[0].message_id) == ('group', 'g1', 'u1', 'm1')
    assert (second.contexts[0].scene, second.contexts[0].group_id, second.contexts[0].user_id, second.contexts[0].message_id) == ('group', 'g1', 'u1', 'm1')
    source_audit_events = [{'event_type': 'plugin_terminal_observed', 'payload': {'message_id': 'm1', 'nested': {'stable': True}}}]
    first.decision = {'outcome': 'handled', 'reply': '', 'audit_events': source_audit_events}
    projected = host.dispatch_configured_admitted_message_terminal_handlers(payload, phase='pre_observation')
    assert projected == {
        'plugin': 'first', 'reply': '',
        'audit_events': [{'event_type': 'plugin_terminal_observed', 'payload': {'message_id': 'm1', 'nested': {'stable': True}}}],
    }
    source_audit_events[0]['payload']['nested']['stable'] = False
    assert projected['audit_events'][0]['payload']['nested']['stable'] is True
    first.decision = {'outcome': 'handled', 'reply': 'first terminal'}
    assert host.dispatch_configured_admitted_message_terminal_handlers(payload, phase='pre_observation') == {'plugin': 'first', 'reply': 'first terminal'}
    assert len(second.payloads) == 1
    for decision in (
        {}, {'outcome': 'handled'}, {'outcome': 'handled', 'reply': 1},
        {'outcome': 'handled', 'reply': 'x' * 12_001}, {'outcome': 'pass', 'extra': True},
        {'outcome': 'handled', 'reply': '', 'audit_events': [{'event_type': '', 'payload': {}}]},
        {'outcome': 'handled', 'reply': '', 'audit_events': [{'event_type': 'unsafe', 'payload': {'unsafe': object()}}]},
        {'outcome': 'handled', 'reply': '', 'audit_events': [{'event_type': 'oversized', 'payload': {'text': 'x' * 16_385}}]},
        {'outcome': 'handled', 'reply': '', 'audit_events': [{'event_type': 'non_string_key', 'payload': {1: 'bad'}}]},
    ):
        first.decision = decision
        second.decision = {'outcome': 'pass'}
        assert host.dispatch_configured_admitted_message_terminal_handlers(payload, phase='pre_observation') is None
    assert PluginHost([PluginManifest(name='first', module='plugins.first', enabled=False, config={'admitted_message_terminal_handler': first_spec})]).dispatch_configured_admitted_message_terminal_handlers(payload, phase='pre_observation') is None
    assert PluginHost([PluginManifest(name='first', module='plugins.missing', config={'admitted_message_terminal_handler': first_spec})]).dispatch_configured_admitted_message_terminal_handlers(payload, phase='pre_observation') is None
    first = TerminalPlugin('first', {'outcome': 'pass'}, raises=True)
    second = TerminalPlugin('second', {'outcome': 'handled', 'reply': 'failure isolated'})
    host.plugins = [
        type('Loaded', (), {'manifest': first_manifest, 'instance': first, 'name': 'first', 'priority': 1})(),
        type('Loaded', (), {'manifest': second_manifest, 'instance': second, 'name': 'second', 'priority': 1})(),
    ]
    assert host.dispatch_configured_admitted_message_terminal_handlers(payload, phase='pre_observation') == {'plugin': 'second', 'reply': 'failure isolated'}
    for duplicate in (
        PluginManifest(name='second', module='plugins.second', config={'admitted_message_terminal_handler': {'name': 'first-terminal', 'operation': 'second.admitted_message_terminal.v1', 'order': 20, 'phase': 'pre_observation'}}),
        PluginManifest(name='second', module='plugins.second', config={'admitted_message_terminal_handler': {'name': 'second-terminal', 'operation': 'first.admitted_message_terminal.v1', 'order': 20, 'phase': 'pre_observation'}}),
        PluginManifest(name='second', module='plugins.second', config={'admitted_message_terminal_handler': {'name': 'second-terminal', 'operation': 'second.admitted_message_terminal.v1', 'order': 10, 'phase': 'pre_observation'}}),
    ):
        assert PluginHost([first_manifest, duplicate]).dispatch_configured_admitted_message_terminal_handlers(payload, phase='pre_observation') is None
    for invalid in (
        {}, {'name': 'bad name', 'operation': 'first.admitted_message_terminal.v1', 'order': 10, 'phase': 'pre_observation'},
        {'name': 'first-terminal', 'operation': 'other.admitted_message_terminal.v1', 'order': 10, 'phase': 'pre_observation'},
        {'name': 'first-terminal', 'operation': 'first.admitted_message_terminal.v1', 'order': True, 'phase': 'pre_observation'},
        {'name': 'first-terminal', 'operation': 'first.admitted_message_terminal.v1', 'order': 10, 'phase': 'invalid'},
    ):
        assert PluginHost([PluginManifest(name='first', module='plugins.first', config={'admitted_message_terminal_handler': invalid})]).dispatch_configured_admitted_message_terminal_handlers(payload, phase='pre_observation') is None


def test_configured_fail_closed_terminal_commands_are_targeted_and_candidate_safe():
    class CommandPlugin:
        name = 'commands'
        priority = 1

        def __init__(self, decision, *, raises=False):
            self.decision = decision
            self.raises = raises
            self.payloads = []

        def on_message(self, context):
            self.payloads.append(context.extras)
            if self.raises:
                raise RuntimeError('command_failed')
            return PluginResult.reply_('', plugin=self.name, payload={'decision': self.decision})

    spec = {
        'name': 'command-owner', 'operation': 'commands.admitted_terminal.v1', 'order': 10,
        'phase': 'pre_gate', 'candidate_prefixes': ['manage', 'roles'],
        'unavailable_reply': 'command unavailable', 'unavailable_event_type': 'command_unavailable',
    }
    manifest = PluginManifest(name='commands', module='plugins.commands', config={'fail_closed_terminal_command': spec})
    plugin = CommandPlugin({'outcome': 'handled', 'reply': 'done', 'audit_events': [{'event_type': 'changed', 'payload': {'id': 'u1'}}]})
    host = PluginHost([manifest])
    host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': plugin, 'name': 'commands', 'priority': 1})()]
    payload = {'content': 'ordinary chat', 'user_id': 'u1', 'nested': {'stable': True}}
    assert host.dispatch_configured_fail_closed_terminal_commands(payload, phase='pre_gate') is None
    assert plugin.payloads == []
    payload['content'] = 'manage roles'
    handled = host.dispatch_configured_fail_closed_terminal_commands(payload, phase='pre_gate')
    assert handled == {'plugin': 'commands', 'reply': 'done', 'audit_events': [{'event_type': 'changed', 'payload': {'id': 'u1'}}]}
    assert len(plugin.payloads) == 1
    assert plugin.payloads[0]['_alyx_internal_operation'] == 'commands.admitted_terminal.v1'
    assert plugin.payloads[0]['_alyx_internal_payload'] == {'content': 'manage roles', 'user_id': 'u1', 'nested': {'stable': True}}
    assert plugin.payloads[0]['nested'] == {'stable': True}
    payload['nested']['stable'] = False
    assert plugin.payloads[0]['_alyx_internal_payload']['nested']['stable'] is True
    plugin.decision = {'outcome': 'pass'}
    assert host.dispatch_configured_fail_closed_terminal_commands(payload, phase='pre_gate') == {
        'plugin': 'commands', 'reply': 'command unavailable',
        'audit_events': [{'event_type': 'command_unavailable', 'payload': {'actor_user_id': 'u1'}}],
    }
    plugin.decision = {'outcome': 'handled', 'reply': 'bad', 'audit_events': [{'event_type': '', 'payload': {}}]}
    assert host.dispatch_configured_fail_closed_terminal_commands(payload, phase='pre_gate')['reply'] == 'command unavailable'
    plugin.raises = True
    assert host.dispatch_configured_fail_closed_terminal_commands(payload, phase='pre_gate')['reply'] == 'command unavailable'
    disabled = PluginHost([PluginManifest(name='commands', module='plugins.commands', enabled=False, config={'fail_closed_terminal_command': spec})])
    assert disabled.dispatch_configured_fail_closed_terminal_commands(payload, phase='pre_gate')['reply'] == 'command unavailable'
    invalid = PluginHost([PluginManifest(name='commands', module='plugins.commands', config={'fail_closed_terminal_command': {}})])
    assert invalid.dispatch_configured_fail_closed_terminal_commands(payload, phase='pre_gate')['plugin'] == 'air'
    duplicate = PluginManifest(name='other', module='plugins.other', config={'fail_closed_terminal_command': {
        **spec, 'name': 'other-command-owner', 'operation': 'other.admitted_terminal.v1', 'order': 20,
    }})
    assert PluginHost([manifest, duplicate]).dispatch_configured_fail_closed_terminal_commands(payload, phase='pre_gate')['plugin'] == 'air'
    assert host.dispatch_configured_fail_closed_terminal_commands(payload, phase='wrong') is None


def test_configured_post_normalization_message_gates_are_closed_and_targeted():
    class GatePlugin:
        name = 'moderation'
        priority = 10

        def __init__(self):
            self.payloads = []
            self.decision = {'outcome': 'terminal', 'status': 200, 'body': {'accepted': True, 'handled': True}}

        def on_message(self, context):
            self.payloads.append(context.extras)
            return PluginResult.reply_('', plugin=self.name, payload={'decision': self.decision})

    spec = {'gate': 'moderation-recall', 'operation': 'moderation.group_recall_policy.v1', 'unavailable': 'pass'}
    manifest = PluginManifest(name='moderation', module='plugins.moderation', config={'post_normalization_message_gate': spec})
    plugin = GatePlugin()
    host = PluginHost([manifest])
    host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': plugin, 'name': 'moderation', 'priority': 10})()]
    payload = {'scene': 'group', 'group_id': 'g1'}
    assert host.dispatch_configured_post_normalization_message_gate('moderation-recall', payload) == (200, {'accepted': True, 'handled': True})
    assert plugin.payloads == [{'_alyx_internal_operation': 'moderation.group_recall_policy.v1', '_alyx_internal_payload': payload}]
    for decision in ({}, {'outcome': 'pass'}, {'outcome': 'terminal', 'status': True, 'body': {}}, {'outcome': 'terminal', 'status': 99, 'body': {}}, {'outcome': 'terminal', 'status': 600, 'body': {}}, {'outcome': 'terminal', 'status': 200, 'body': 'bad'}):
        plugin.decision = decision
        assert host.dispatch_configured_post_normalization_message_gate('moderation-recall', payload) is None
    assert PluginHost([PluginManifest(name='moderation', module='plugins.moderation', enabled=False, config={'post_normalization_message_gate': spec})]).dispatch_configured_post_normalization_message_gate('moderation-recall', payload) is None
    assert PluginHost([PluginManifest(name='moderation', module='plugins.missing', config={'post_normalization_message_gate': spec})]).dispatch_configured_post_normalization_message_gate('moderation-recall', payload) is None
    for invalid_spec in ({'gate': 'moderation-recall', 'operation': 'other.policy.v1', 'unavailable': 'pass'}, {'gate': 'bad gate', 'operation': 'moderation.group_recall_policy.v1', 'unavailable': 'pass'}, {'gate': 'moderation-recall', 'operation': 'moderation.group_recall_policy.v1', 'unavailable': 'closed'}):
        try:
            PluginHost([PluginManifest(name='moderation', module='plugins.moderation', config={'post_normalization_message_gate': invalid_spec})]).dispatch_configured_post_normalization_message_gate('moderation-recall', payload)
        except Exception as exc:
            assert exc.__class__.__name__ == 'ConfiguredPluginPostNormalizationMessageGateError'
        else:
            raise AssertionError('invalid post-normalization gate must fail closed')
    duplicate = PluginManifest(name='second', module='plugins.second', config={'post_normalization_message_gate': {
        'gate': 'moderation-recall', 'operation': 'second.group_recall_policy.v1', 'unavailable': 'pass',
    }})
    try:
        PluginHost([manifest, duplicate]).dispatch_configured_post_normalization_message_gate('moderation-recall', payload)
    except Exception as exc:
        assert exc.__class__.__name__ == 'ConfiguredPluginPostNormalizationMessageGateError'
        assert str(exc) == 'post_normalization_message_gate_ambiguous:moderation-recall'
    else:
        raise AssertionError('duplicate post-normalization message gate must fail closed')

    configured_host = build_default_plugin_host(ROOT / 'alyx_interaction_runtime' / 'config' / 'plugins.yaml')
    configured = [item for item in configured_host.manifests if isinstance(item.config, dict) and 'post_normalization_message_gate' in item.config]
    assert [(item.name, item.config['post_normalization_message_gate']) for item in configured] == [('moderation', spec)]
    configured_manifest = configured[0]
    configured_plugin = GatePlugin()
    configured_host.plugins = [type('Loaded', (), {
        'manifest': configured_manifest,
        'instance': configured_plugin,
        'name': configured_manifest.name,
        'priority': configured_manifest.priority,
    })()]
    assert configured_host.dispatch_configured_post_normalization_message_gate('moderation-recall', payload) == (200, {'accepted': True, 'handled': True})
    assert configured_plugin.payloads == [{'_alyx_internal_operation': 'moderation.group_recall_policy.v1', '_alyx_internal_payload': payload}]


def test_configured_qqma_turn_policy_is_closed_targeted_and_neutral_on_failure():
    class PolicyPlugin:
        name = 'policy'
        priority = 10

        def __init__(self):
            self.payloads = []
            self.decision = {'outcome': 'apply'}

        def on_message(self, context):
            self.payloads.append(context.extras)
            return PluginResult.reply_('', plugin=self.name, payload={'decision': self.decision})

    spec = {
        'operation': 'policy.qqma_turn_policy.v1',
        'rate_limit_exempt': True,
        'quota_exempt': True,
        'quota_exempt_reason': 'policy_reason',
    }
    manifest = PluginManifest(name='policy', module='plugins.policy', config={'qqma_turn_policy': spec})
    plugin = PolicyPlugin()
    host = PluginHost([manifest, PluginManifest(name='unrelated', module='plugins.unrelated')])
    host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': plugin, 'name': 'policy', 'priority': 10})()]
    payload = {'group_id': 'g1', 'content': 'control', 'raw_text': '@Alyx control'}
    assert host.resolve_configured_qqma_turn_policy(payload) == {
        'rate_limit_exempt': True, 'quota_exempt': True, 'quota_exempt_reason': 'policy_reason',
    }
    assert plugin.payloads == [{'_alyx_internal_operation': 'policy.qqma_turn_policy.v1', '_alyx_internal_payload': payload}]
    neutral = {'rate_limit_exempt': False, 'quota_exempt': False, 'quota_exempt_reason': ''}
    for decision in ({}, {'outcome': 'failed'}, {'outcome': 'apply', 'extra': True}, {'outcome': 'pass', 'extra': True}):
        plugin.decision = decision
        assert host.resolve_configured_qqma_turn_policy(payload) == neutral
    plugin.decision = {'outcome': 'pass'}
    assert host.resolve_configured_qqma_turn_policy(payload) == neutral
    assert PluginHost([PluginManifest(name='policy', module='plugins.policy', enabled=False, config={'qqma_turn_policy': spec})]).resolve_configured_qqma_turn_policy(payload) == neutral
    for invalid in (
        {'operation': 'other.qqma_turn_policy.v1', 'rate_limit_exempt': True, 'quota_exempt': True, 'quota_exempt_reason': 'policy_reason'},
        {'operation': 'policy.qqma_turn_policy.v1', 'rate_limit_exempt': 1, 'quota_exempt': True, 'quota_exempt_reason': 'policy_reason'},
        {'operation': 'policy.qqma_turn_policy.v1', 'rate_limit_exempt': True, 'quota_exempt': True, 'quota_exempt_reason': 'not a token'},
        {'operation': 'policy.qqma_turn_policy.v1', 'rate_limit_exempt': True, 'quota_exempt': True},
    ):
        assert PluginHost([PluginManifest(name='policy', module='plugins.policy', config={'qqma_turn_policy': invalid})]).resolve_configured_qqma_turn_policy(payload) == neutral
    duplicate = PluginManifest(name='second', module='plugins.second', config={'qqma_turn_policy': {
        'operation': 'second.qqma_turn_policy.v1', 'rate_limit_exempt': True, 'quota_exempt': True, 'quota_exempt_reason': 'second_reason',
    }})
    assert PluginHost([manifest, duplicate]).resolve_configured_qqma_turn_policy(payload) == neutral

    configured_host = build_default_plugin_host(ROOT / 'alyx_interaction_runtime' / 'config' / 'plugins.yaml')
    configured = [item for item in configured_host.manifests if isinstance(item.config, dict) and 'qqma_turn_policy' in item.config]
    assert [(item.name, item.config['qqma_turn_policy']) for item in configured] == [('weekly_legion_report', {
        'operation': 'weekly_legion_report.qqma_turn_policy.v1',
        'rate_limit_exempt': True,
        'quota_exempt': True,
        'quota_exempt_reason': 'weekly_report_control',
    })]
    configured_manifest = configured[0]
    configured_plugin = PolicyPlugin()
    configured_plugin.name = configured_manifest.name
    configured_host.plugins = [type('Loaded', (), {
        'manifest': configured_manifest,
        'instance': configured_plugin,
        'name': configured_manifest.name,
        'priority': configured_manifest.priority,
    })()]
    assert configured_host.resolve_configured_qqma_turn_policy(payload) == {
        'rate_limit_exempt': True, 'quota_exempt': True, 'quota_exempt_reason': 'weekly_report_control',
    }
    assert configured_plugin.payloads == [{
        '_alyx_internal_operation': 'weekly_legion_report.qqma_turn_policy.v1',
        '_alyx_internal_payload': payload,
    }]


def test_configured_qqma_turn_entitlement_is_single_provider_and_fail_closed():
    class EntitlementPlugin:
        name = 'economy'
        priority = 1

        def __init__(self, decision):
            self.decision = decision
            self.payloads = []

        def on_message(self, context):
            self.payloads.append(context.extras)
            return PluginResult.reply_('', plugin=self.name, payload={'decision': self.decision})

    receipt = {
        'outcome': 'allow', 'reply': '', 'prompt_context': {'wallet_available': 9},
        'delivery_effect': {'text': '图片生成额外扣除 1 功勋。', 'recipient_user_id': 'u1', 'confirmed_primary_only': True},
        'audit_events': [{'event_type': 'charged', 'payload': {}}],
    }
    spec = {'operation': 'economy.qqma_turn_entitlement.v1'}
    manifest = PluginManifest(name='economy', module='plugins.economy', config={'qqma_turn_entitlement': spec})
    plugin = EntitlementPlugin(receipt)
    host = PluginHost([manifest])
    host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': plugin, 'name': 'economy', 'priority': 1})()]
    payload = {'phase': 'admission', 'scene': 'group', 'user_id': 'u1'}
    assert host.resolve_configured_qqma_turn_entitlement(payload) == receipt
    assert plugin.payloads == [{'_alyx_internal_operation': 'economy.qqma_turn_entitlement.v1', '_alyx_internal_payload': payload}]
    receipt['prompt_context']['wallet_available'] = 0
    assert host.resolve_configured_qqma_turn_entitlement(payload)['prompt_context']['wallet_available'] == 0
    for invalid in ({}, {'outcome': 'allow', 'reply': '', 'prompt_context': {}, 'delivery_effect': None, 'audit_events': [], 'extra': True}, {'outcome': 'deny', 'reply': '', 'prompt_context': {}, 'delivery_effect': None, 'audit_events': []}):
        plugin.decision = invalid
        assert host.resolve_configured_qqma_turn_entitlement(payload) is None
    disabled = PluginHost([PluginManifest(name='economy', module='plugins.economy', enabled=False, config={'qqma_turn_entitlement': spec})])
    assert disabled.resolve_configured_qqma_turn_entitlement(payload) is None
    duplicate = PluginManifest(name='other', module='plugins.other', config={'qqma_turn_entitlement': {'operation': 'other.qqma_turn_entitlement.v1'}})
    assert PluginHost([manifest, duplicate]).resolve_configured_qqma_turn_entitlement(payload) is None


def test_configured_pre_qqma_terminal_command_is_closed_targeted_and_neutral_on_failure():
    class TerminalPlugin:
        name = 'help'
        priority = 56

        def __init__(self):
            self.payloads = []
            self.decision = {'outcome': 'handled', 'reply': 'plugin-owned help'}

        def on_message(self, context):
            self.payloads.append(context.extras)
            return PluginResult.reply_('', plugin=self.name, payload={'decision': self.decision})

    spec = {'name': 'help-terminal', 'operation': 'help.pre_qqma_terminal_command.v1', 'order': 56, 'phase': 'late'}
    manifest = PluginManifest(name='help', module='plugins.help', config={}, pre_qqma_terminal_command=spec)
    plugin = TerminalPlugin()
    host = PluginHost([manifest])
    host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': plugin, 'name': 'help', 'priority': 56})()]
    payload = {'content': 'help', 'scene': 'group', 'user_id': 'u1', 'group_id': 'g1', 'message_id': 'm1'}
    assert host.resolve_configured_pre_qqma_terminal_command(payload, phase='late') == 'plugin-owned help'
    assert plugin.payloads == [{
        '_alyx_internal_operation': 'help.pre_qqma_terminal_command.v1',
        '_alyx_internal_payload': payload,
    }]
    for decision in (
        {}, {'outcome': 'handled'}, {'outcome': 'handled', 'reply': ''},
        {'outcome': 'handled', 'reply': 'ok', 'extra': True}, {'outcome': 'pass', 'extra': True},
    ):
        plugin.decision = decision
        assert host.resolve_configured_pre_qqma_terminal_command(payload, phase='late') is None
    plugin.decision = {'outcome': 'pass'}
    assert host.resolve_configured_pre_qqma_terminal_command(payload, phase='late') is None
    assert PluginHost([PluginManifest(name='help', module='plugins.help', enabled=False, pre_qqma_terminal_command=spec)]).resolve_configured_pre_qqma_terminal_command(payload, phase='late') is None
    duplicate = PluginManifest(name='second', module='plugins.second', pre_qqma_terminal_command={
        'name': 'help-terminal', 'operation': 'second.pre_qqma_terminal_command.v1', 'order': 57, 'phase': 'late',
    })
    assert PluginHost([manifest, duplicate]).resolve_configured_pre_qqma_terminal_command(payload, phase='late') is None
    for invalid in (
        {}, {'name': 'help-terminal', 'operation': 'other.pre_qqma_terminal_command.v1', 'order': 56, 'phase': 'late'},
        {'name': 'bad name', 'operation': 'help.pre_qqma_terminal_command.v1', 'order': 56, 'phase': 'late'},
        {'name': 'help-terminal', 'operation': 'help.pre_qqma_terminal_command.v1', 'order': True, 'phase': 'late'},
        {'name': 'help-terminal', 'operation': 'help.pre_qqma_terminal_command.v1', 'order': 56, 'phase': 'invalid'},
    ):
        assert PluginHost([PluginManifest(name='help', module='plugins.help', pre_qqma_terminal_command=invalid)]).resolve_configured_pre_qqma_terminal_command(payload, phase='late') is None

    class OrderedTerminalPlugin:
        def __init__(self, name, decision):
            self.name = name
            self.priority = 1
            self.decision = decision
            self.calls = []

        def on_message(self, context):
            self.calls.append(context.extras)
            return PluginResult.reply_('', plugin=self.name, payload={'decision': self.decision})

    first_spec = {'name': 'first-terminal', 'operation': 'first.pre_qqma_terminal_command.v1', 'order': 10, 'phase': 'early'}
    second_spec = {'name': 'second-terminal', 'operation': 'second.pre_qqma_terminal_command.v1', 'order': 20, 'phase': 'early'}
    first_manifest = PluginManifest(name='first', module='plugins.first', pre_qqma_terminal_command=first_spec)
    second_manifest = PluginManifest(name='second', module='plugins.second', pre_qqma_terminal_command=second_spec)
    first = OrderedTerminalPlugin('first', {'outcome': 'pass'})
    second = OrderedTerminalPlugin('second', {'outcome': 'handled', 'reply': 'second owns it'})
    ordered_host = PluginHost([first_manifest, second_manifest])
    ordered_host.plugins = [
        type('Loaded', (), {'manifest': first_manifest, 'instance': first, 'name': 'first', 'priority': 1})(),
        type('Loaded', (), {'manifest': second_manifest, 'instance': second, 'name': 'second', 'priority': 1})(),
    ]
    assert ordered_host.resolve_configured_pre_qqma_terminal_command(payload, phase='early') == 'second owns it'
    assert len(first.calls) == 1 and len(second.calls) == 1
    assert ordered_host.resolve_configured_pre_qqma_terminal_command(payload, phase='late') is None


def test_runtime_health_projection_facade_delegates_without_translation():
    class HealthHost:
        def __init__(self):
            self.calls = 0
            self.failure = None
            self.projection = {'wotb': {'status': 'ok'}}

        def collect_configured_health_projections(self):
            self.calls += 1
            if self.failure is not None:
                raise self.failure
            return self.projection

    host = HealthHost()
    runtime = PluginRuntime()
    runtime._host = host
    assert runtime.collect_configured_health_projections() is host.projection
    assert host.calls == 1
    host.failure = RuntimeError('health projection failed')
    try:
        runtime.collect_configured_health_projections()
    except RuntimeError as exc:
        assert str(exc) == 'health projection failed'
    else:
        raise AssertionError('health projection failures must not be translated by the runtime facade')
    assert host.calls == 2


def test_plugin_host_forwards_qqma_prompt_fragment_collector_to_proactive():
    from plugins.interaction_trigger.plugin import InteractionTriggerPlugin

    collector = lambda _payload: []
    dependency_services = {
        name: object()
        for name in (
            'arsenal', 'economy', 'farm', 'pocket_palou',
            'alyx_daily_welfare', 'moderation',
        )
    }
    manifest = PluginManifest(
        name='interaction_trigger',
        module='plugins.interaction_trigger.plugin',
        factory='create_plugin',
    )
    host = PluginHost(
        manifests=[manifest],
        services=PluginServices(qqma_prompt_fragment_collector=collector),
    )
    # Proactive's declared services are plugin-owned dependencies.  Supply
    # inert target services here so this boundary test can load the real
    # plugin without reverting to an undeclared framework fallback.
    host.get_service = dependency_services.__getitem__
    plugin = host.get_plugin('interaction_trigger')
    assert isinstance(plugin, InteractionTriggerPlugin)
    assert plugin.services.qqma_prompt_fragment_collector is collector


if __name__ == '__main__':
    test_dispatcher_orders_plugins_and_stops_on_reply()
    test_configured_router_capability_is_targeted_bounded_and_detached()
    test_legacy_context_roundtrip_preserves_existing_fields()
    test_manifest_from_dict_defines_plugin_contract()
    test_qqma_output_postprocessors_are_targeted_ordered_and_ambiguity_isolated()
    test_qqma_output_postprocessor_pipeline_is_sequential_and_failure_isolated()
    test_qqma_output_delivery_effects_are_plugin_owned_and_fail_closed()
    test_configured_http_capability_targets_only_its_manifest_plugin()
    test_configured_http_capability_rejects_ambiguous_or_cross_plugin_operations()
    test_configured_http_capability_can_strip_only_top_level_private_keys()
    test_configured_http_capability_can_normalize_nonmapping_body_only_when_declared()
    test_configured_http_capability_failure_detail_policy_is_closed_and_host_owned()
    test_configured_http_capability_unavailable_response_is_closed_and_host_owned()
    test_configured_external_webhook_is_target_only_and_normalizes_legacy_contracts()
    test_configured_external_webhook_fails_closed_for_bad_or_ambiguous_declarations()
    test_configured_onebot_inbound_hooks_are_target_only_and_project_declared_responses()
    test_configured_onebot_inbound_hooks_fail_closed_for_bad_or_unavailable_declarations()
    test_configured_health_projections_are_target_only_and_preserve_failure_contracts()
    test_configured_admitted_message_ingress_gates_are_closed_targeted_and_ordered()
    test_configured_admitted_message_actions_are_closed_and_targeted()
    test_configured_admitted_message_terminal_handlers_are_ordered_reply_only_and_neutral_on_failure()
    test_configured_post_normalization_message_gates_are_closed_and_targeted()
    test_configured_qqma_turn_policy_is_closed_targeted_and_neutral_on_failure()
    test_configured_qqma_turn_entitlement_is_single_provider_and_fail_closed()
    test_configured_pre_qqma_terminal_command_is_closed_targeted_and_neutral_on_failure()
    test_runtime_health_projection_facade_delegates_without_translation()
    test_plugin_host_forwards_qqma_prompt_fragment_collector_to_proactive()
    print('OK: plugin SDK dispatcher verified')


def test_event_metadata_declarations_are_enabled_bounded_and_validated():
    events = []
    services = PluginServices(logger=lambda name, payload: events.append((name, payload)))
    manifests = [
        PluginManifest.from_dict({'name': 'one', 'module': 'x', 'qqma_event_metadata_keys': ['memory_fact', 'meme_fact']}),
        PluginManifest.from_dict({'name': 'two', 'module': 'x', 'qqma_event_metadata_keys': ['meme_fact']}),
        PluginManifest.from_dict({'name': 'off', 'module': 'x', 'enabled': False, 'qqma_event_metadata_keys': ['disabled_fact']}),
        PluginManifest.from_dict({'name': 'bad', 'module': 'x', 'qqma_event_metadata_keys': ['invalid-key']}),
        PluginManifest.from_dict({'name': 'duplicate', 'module': 'x', 'qqma_event_metadata_keys': ['x', 'x']}),
    ]
    host = PluginHost(manifests=manifests, services=services)
    assert host.qqma_event_metadata_keys() == ['meme_fact', 'memory_fact']
    assert sum(name == 'qqma_event_metadata_declaration_invalid' for name, _ in events) == 2
