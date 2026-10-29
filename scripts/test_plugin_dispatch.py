from __future__ import annotations

from pathlib import Path

from qqa_core import PluginRuntime
from qqa_plugin_sdk import PluginManifest, PluginServices
from qq_agent_service.app import plugin_dispatch, router


ROOT = Path(__file__).resolve().parents[1]


def test_target_dispatch_uses_one_named_plugin_and_copies_payload_and_decision() -> None:
    calls: list[tuple[str, str, dict]] = []
    payload = {'nested': {'value': 1}}

    def dispatch(plugin: str, content: str, context: dict | None = None):
        calls.append((plugin, content, dict(context or {})))
        return {'decision': {'outcome': 'applied'}}

    decision = plugin_dispatch.request_plugin_decision('persona_progression', 'op.v1', payload, dispatch=dispatch)

    assert decision == {'outcome': 'applied'}
    assert calls == [('persona_progression', '', {
        '_qqa_internal_operation': 'op.v1',
        '_qqa_internal_payload': {'nested': {'value': 1}},
    })]
    assert calls[0][2]['_qqa_internal_payload'] is not payload
    decision['outcome'] = 'changed'
    assert plugin_dispatch.request_plugin_decision('p', 'o', {}, dispatch=lambda *_args: {'decision': {'outcome': 'applied'}}) == {'outcome': 'applied'}


def test_target_dispatch_rejects_missing_pass_and_malformed_decisions() -> None:
    for routed in (None, 'PASS', {}, {'decision': 'bad'}, {'decision': []}):
        assert plugin_dispatch.request_plugin_decision('p', 'o', {}, dispatch=lambda *_args, routed=routed: routed) is None


def test_router_compatibility_and_runtime_entrypoint_use_the_neutral_facade() -> None:
    router_source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    mirror_source = (ROOT / 'qq_agent_service/app/qqma_session_mirror.py').read_text(encoding='utf-8')
    main_source = (ROOT / 'app/main.py').read_text(encoding='utf-8')

    assert router.plugin_runtime is plugin_dispatch.plugin_runtime
    assert '_PLUGIN_RUNTIME = PluginRuntime' not in router_source
    assert 'from qq_agent_service.app.router import _request_plugin_decision' not in mirror_source
    assert 'from qq_agent_service.app.router import emit_plugin_event' not in mirror_source
    assert 'from qq_agent_service.app.plugin_dispatch import plugin_runtime' in main_source


def test_manifest_declared_prompt_contributors_are_target_only_and_closed() -> None:
    manifests = [
        PluginManifest(name='unrelated', module='nope', enabled=True, priority=1),
        PluginManifest(name='alpha', module='nope', enabled=True, priority=30, qqma_prompt_injection={
            'operation': 'alpha.qqma_prompt_fragment.v1',
        }),
        PluginManifest(name='invalid', module='nope', enabled=True, priority=2, qqma_prompt_injection={
            'operation': 'not_versioned',
        }),
        PluginManifest(name='cross_owner', module='nope', enabled=True, priority=3, qqma_prompt_injection={
            'operation': 'beta.qqma_prompt_fragment.v1',
        }),
        PluginManifest(name='disabled', module='nope', enabled=False, priority=4, qqma_prompt_injection={
            'operation': 'disabled.qqma_prompt_fragment.v1',
        }),
        PluginManifest(name='beta', module='nope', enabled=True, priority=30, qqma_prompt_injection={
            'operation': 'beta.qqma_prompt_fragment.v1',
        }),
    ]
    audits: list[tuple[str, dict]] = []
    runtime = PluginRuntime(services=PluginServices(logger=lambda event, payload: audits.append((event, payload))))
    runtime._host = __import__('qqa_core.plugin_host', fromlist=['PluginHost']).PluginHost(manifests, services=runtime.services)
    calls: list[tuple[str, str, dict]] = []

    def dispatch(name: str, _content: str, context: dict | None = None):
        calls.append((name, str((context or {}).get('_qqa_internal_operation') or ''), dict((context or {}).get('_qqa_internal_payload') or {})))
        if name == 'alpha':
            return {'decision': {'outcome': 'available', 'fragments': [
                {'slot': 'alpha_slot', 'priority': 25, 'lines': ['alpha']},
            ]}}
        if name == 'beta':
            return {'decision': {'outcome': 'available', 'fragments': [
                {'slot': 'beta_slot', 'priority': 20, 'lines': ['beta']},
            ]}}
        raise AssertionError(name)

    fragments = plugin_dispatch.collect_qqma_prompt_fragments({'current_text': 'hello'}, runtime=runtime, dispatch=dispatch)
    assert [call[:2] for call in calls] == [
        ('alpha', 'alpha.qqma_prompt_fragment.v1'),
        ('beta', 'beta.qqma_prompt_fragment.v1'),
    ]
    assert [fragment['slot'] for fragment in fragments] == ['beta_slot', 'alpha_slot']
    assert all(fragment['owner'] in {'alpha', 'beta'} for fragment in fragments)
    invalid_plugins = {
        payload['plugin'] for event, payload in audits
        if event == 'qqma_prompt_contributor_declaration_invalid'
    }
    assert {'invalid', 'cross_owner'}.issubset(invalid_plugins)
    assert all(call[0] != 'disabled' for call in calls)


def test_prompt_contributor_rejects_bad_receipts_and_duplicate_slots() -> None:
    class Runtime:
        def qqma_prompt_contributors(self):
            return [
                {'plugin': 'first', 'operation': 'first.qqma_prompt_fragment.v1', 'priority': 1, 'manifest_position': 0},
                {'plugin': 'second', 'operation': 'second.qqma_prompt_fragment.v1', 'priority': 2, 'manifest_position': 1},
                {'plugin': 'bad', 'operation': 'bad.qqma_prompt_fragment.v1', 'priority': 3, 'manifest_position': 2},
                {'plugin': 'broken', 'operation': 'broken.qqma_prompt_fragment.v1', 'priority': 4, 'manifest_position': 3},
            ]

        def dispatch_named_legacy(self, *_args):
            raise AssertionError('explicit test dispatch required')

    def dispatch(name: str, _content: str, _context: dict | None = None):
        if name == 'broken':
            raise RuntimeError('isolated failure')
        if name == 'bad':
            return {'decision': {'outcome': 'available', 'fragments': [{'slot': 'bad', 'priority': True, 'lines': ['no']} ]}}
        return {'decision': {'outcome': 'available', 'fragments': [{'slot': 'collision', 'priority': 25, 'lines': [name]}]}}

    assert plugin_dispatch.collect_qqma_prompt_fragments({}, runtime=Runtime(), dispatch=dispatch) == []


def test_required_prompt_contributor_fails_closed_only_for_its_declared_task_type() -> None:
    class Runtime:
        def qqma_prompt_contributors(self):
            return [
                {'plugin': 'required', 'operation': 'required.prompt.v1', 'priority': 1, 'manifest_position': 0,
                 'required_task_types': ['group_proactive_topic']},
                {'plugin': 'ordinary', 'operation': 'ordinary.prompt.v1', 'priority': 2, 'manifest_position': 1,
                 'required_task_types': []},
            ]

        def dispatch_named_legacy(self, *_args):
            raise AssertionError('explicit test dispatch required')

    def dispatch(name: str, _content: str, _context: dict | None = None):
        if name == 'required':
            raise RuntimeError('memory unavailable')
        return {'decision': {'outcome': 'available', 'fragments': []}}

    assert plugin_dispatch.collect_qqma_prompt_contributions({'task_type': 'chat'}, runtime=Runtime(), dispatch=dispatch) == {
        'fragments': [], 'source_facts': [],
    }
    try:
        plugin_dispatch.collect_qqma_prompt_contributions(
            {'task_type': 'group_proactive_topic'}, runtime=Runtime(), dispatch=dispatch,
        )
    except RuntimeError as exc:
        assert str(exc) == 'required_qqma_prompt_contributor_unavailable:required:group_proactive_topic'
    else:
        raise AssertionError('declared required contributor failure must reject an incomplete task')


def test_disabled_required_prompt_contributor_is_not_silently_skipped() -> None:
    class Runtime:
        def qqma_prompt_contributors(self):
            return [{
                'plugin': 'required', 'operation': 'required.prompt.v1', 'priority': 1,
                'manifest_position': 0, 'required_task_types': ['group_proactive_topic'], 'enabled': False,
            }]

        def dispatch_named_legacy(self, *_args):
            raise AssertionError('disabled contributor must not dispatch')

    try:
        plugin_dispatch.collect_qqma_prompt_contributions({'task_type': 'group_proactive_topic'}, runtime=Runtime())
    except RuntimeError as exc:
        assert str(exc) == 'required_qqma_prompt_contributor_unavailable:required:group_proactive_topic'
    else:
        raise AssertionError('disabled required contributor must reject an incomplete task')


def test_host_exposes_disabled_required_contributor_only_for_generic_fail_closed_handling() -> None:
    runtime = PluginRuntime(services=PluginServices(logger=lambda _event, _payload: None))
    runtime._host = __import__('qqa_core.plugin_host', fromlist=['PluginHost']).PluginHost([
        PluginManifest(name='ordinary_disabled', module='nope', enabled=False, qqma_prompt_injection={
            'operation': 'ordinary_disabled.prompt.v1',
        }),
        PluginManifest(name='required_disabled', module='nope', enabled=False, qqma_prompt_injection={
            'operation': 'required_disabled.prompt.v1',
            'required_task_types': ['group_proactive_topic'],
        }),
    ], services=runtime.services)
    assert runtime.qqma_prompt_contributors() == [{
        'plugin': 'required_disabled', 'operation': 'required_disabled.prompt.v1', 'priority': 100,
        'manifest_position': 1, 'required_task_types': ['group_proactive_topic'], 'enabled': False,
    }]


def test_prompt_contributions_keep_plugin_source_facts_in_one_dispatch() -> None:
    class Runtime:
        def qqma_prompt_contributors(self):
            return [
                {'plugin': 'memory_like', 'operation': 'memory_like.qqma_prompt_fragment.v1', 'priority': 1, 'manifest_position': 0},
                {'plugin': 'broken', 'operation': 'broken.qqma_prompt_fragment.v1', 'priority': 2, 'manifest_position': 1},
            ]

        def dispatch_named_legacy(self, *_args):
            raise AssertionError('explicit test dispatch required')

    calls: list[str] = []

    def dispatch(name: str, _content: str, _context: dict | None = None):
        calls.append(name)
        if name == 'memory_like':
            return {'decision': {'outcome': 'available', 'fragments': [
                {'slot': 'memory', 'priority': 20, 'lines': ['memory context']},
            ], 'source_facts': [
                {'type': 'qq_chat_image_path', 'path': '/tmp/recalled.jpg', 'media_ref': 'recalled:1'},
            ]}}
        return {'decision': {'outcome': 'available', 'fragments': [], 'source_facts': [
            {'type': 'qq_chat_image_path'},
        ]}}

    contributions = plugin_dispatch.collect_qqma_prompt_contributions({}, runtime=Runtime(), dispatch=dispatch)
    assert calls == ['memory_like', 'broken']
    assert [fragment['slot'] for fragment in contributions['fragments']] == ['memory']
    assert contributions['source_facts'] == [
        {'type': 'qq_chat_image_path', 'path': '/tmp/recalled.jpg', 'media_ref': 'recalled:1'},
    ]


def test_router_attaches_plugin_source_facts_to_the_qqma_payload() -> None:
    old_collector = router.collect_qqma_prompt_contributions
    try:
        router.collect_qqma_prompt_contributions = lambda _payload: {
            'fragments': [],
            'source_facts': [
                {'type': 'qq_chat_image_path', 'path': '/tmp/recalled.jpg', 'media_ref': 'recalled:1'},
            ],
        }
        payload, _ = router._build_qqma_prompt_payload(
            base_payload={'source_facts': [{'type': 'existing', 'path': '/tmp/current.jpg'}]},
            task_type='chat', current_text='hello', raw_content='hello', user_id='42', group_id='100',
            display_name='tester', sender_card='', nickname='tester', current_speaker={}, recent=[],
        )
        assert payload['source_facts'] == [
            {'type': 'existing', 'path': '/tmp/current.jpg'},
            {'type': 'qq_chat_image_path', 'path': '/tmp/recalled.jpg', 'media_ref': 'recalled:1'},
        ]
    finally:
        router.collect_qqma_prompt_contributions = old_collector


def test_identity_augmentation_provider_is_unique_target_only_and_user_bound() -> None:
    audits: list[tuple[str, dict]] = []
    runtime = PluginRuntime(services=PluginServices(logger=lambda event, payload: audits.append((event, payload))))
    runtime._host = __import__('qqa_core.plugin_host', fromlist=['PluginHost']).PluginHost([
        PluginManifest(name='identity', module='nope', enabled=True, priority=30, qqma_identity_augmentation={
            'operation': 'identity.qqma_identity.v1',
        }),
        PluginManifest(name='invalid', module='nope', enabled=True, priority=1, qqma_identity_augmentation={
            'operation': 'not_versioned',
        }),
        PluginManifest(name='disabled', module='nope', enabled=False, priority=2, qqma_identity_augmentation={
            'operation': 'disabled.qqma_identity.v1',
        }),
    ], services=runtime.services)
    calls: list[tuple[str, str, dict]] = []

    def dispatch(name: str, _content: str, context: dict | None = None):
        calls.append((name, str((context or {}).get('_qqa_internal_operation') or ''), dict((context or {}).get('_qqa_internal_payload') or {})))
        return {'decision': {'outcome': 'available', 'identity': {
            'user_id': '42', 'augmentation': {'profile_summary': 'bound'},
        }}}

    assert plugin_dispatch.collect_qqma_identity_augmentation({'user_id': '42'}, runtime=runtime, dispatch=dispatch) == {
        'user_id': '42', 'augmentation': {'profile_summary': 'bound'},
    }
    assert [(name, operation) for name, operation, _payload in calls] == [('identity', 'identity.qqma_identity.v1')]
    assert any(event == 'qqma_identity_augmentation_declaration_invalid' and payload['plugin'] == 'invalid' for event, payload in audits)

    def wrong_user(_name: str, _content: str, _context: dict | None = None):
        return {'decision': {'outcome': 'available', 'identity': {
            'user_id': '43', 'augmentation': {'profile_summary': 'must not leak'},
        }}}

    assert plugin_dispatch.collect_qqma_identity_augmentation({'user_id': '42'}, runtime=runtime, dispatch=wrong_user) == {}
    assert plugin_dispatch.collect_qqma_identity_augmentation({}, runtime=runtime, dispatch=dispatch) == {}
    before = len(audits)
    def not_applicable(_name: str, _content: str, _context: dict | None = None):
        return {'decision': {'outcome': 'not_applicable'}}
    assert plugin_dispatch.collect_qqma_identity_augmentation({'user_id': '42'}, runtime=runtime, dispatch=not_applicable) == {}
    assert not any(event == 'qqma_identity_augmentation_receipt_invalid' for event, _ in audits[before:])

    ambiguous_runtime = PluginRuntime(services=PluginServices(logger=lambda _event, _payload: None))
    ambiguous_runtime._host = __import__('qqa_core.plugin_host', fromlist=['PluginHost']).PluginHost([
        PluginManifest(name='first', module='nope', qqma_identity_augmentation={'operation': 'first.qqma_identity.v1'}),
        PluginManifest(name='second', module='nope', qqma_identity_augmentation={'operation': 'second.qqma_identity.v1'}),
    ], services=ambiguous_runtime.services)
    assert plugin_dispatch.collect_qqma_identity_augmentation({'user_id': '42'}, runtime=ambiguous_runtime, dispatch=lambda *_args: (_ for _ in ()).throw(AssertionError('must not dispatch'))) == {}


if __name__ == '__main__':
    test_target_dispatch_uses_one_named_plugin_and_copies_payload_and_decision()
    test_target_dispatch_rejects_missing_pass_and_malformed_decisions()
    test_router_compatibility_and_runtime_entrypoint_use_the_neutral_facade()
    test_manifest_declared_prompt_contributors_are_target_only_and_closed()
    test_prompt_contributor_rejects_bad_receipts_and_duplicate_slots()
    test_required_prompt_contributor_fails_closed_only_for_its_declared_task_type()
    test_disabled_required_prompt_contributor_is_not_silently_skipped()
    test_host_exposes_disabled_required_contributor_only_for_generic_fail_closed_handling()
    test_prompt_contributions_keep_plugin_source_facts_in_one_dispatch()
    test_router_attaches_plugin_source_facts_to_the_qqma_payload()
    test_identity_augmentation_provider_is_unique_target_only_and_user_bound()
    print('OK: plugin dispatch facade regression passed')
