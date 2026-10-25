from __future__ import annotations

from pathlib import Path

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


if __name__ == '__main__':
    test_target_dispatch_uses_one_named_plugin_and_copies_payload_and_decision()
    test_target_dispatch_rejects_missing_pass_and_malformed_decisions()
    test_router_compatibility_and_runtime_entrypoint_use_the_neutral_facade()
    print('OK: plugin dispatch facade regression passed')
