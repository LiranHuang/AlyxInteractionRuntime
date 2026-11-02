#!/usr/bin/env python3
from __future__ import annotations

import contextlib
import asyncio
import copy
import os
import threading
import tempfile
from datetime import datetime, timezone
from pathlib import Path
import yaml

_TEST_RUNTIME = tempfile.TemporaryDirectory(prefix='alyx-daily-welfare-')
_RUNTIME_ROOT = Path(_TEST_RUNTIME.name) / 'runtime'
_RUNTIME_ROOT.mkdir()
for _name, _content in {
    'alyx-runtime.runtime-config.yaml': 'safe_root: .\nacl: {allowed_groups: []}\nagent_runtime: {active_agent_id: qqmanageragent}\n',
    'alyx-runtime.bridge.yaml': 'trigger: {self_id: ""}\n',
    'snowluma.yaml': 'snowluma: {}\n',
    'plugins.yaml': 'plugins: []\n',
}.items():
    (_RUNTIME_ROOT / _name).write_text(_content, encoding='utf-8')
_OPENCLAW_CONFIG = Path(_TEST_RUNTIME.name) / 'openclaw.json'
_OPENCLAW_BIN = Path(_TEST_RUNTIME.name) / 'openclaw'
_OPENCLAW_CONFIG.write_text('{}\n', encoding='utf-8')
_OPENCLAW_BIN.write_text('', encoding='utf-8')
os.environ.update({
    'ALYX_RUNTIME_ROOT': str(_RUNTIME_ROOT),
    'OPENCLAW_CONFIG_PATH': str(_OPENCLAW_CONFIG),
    'OPENCLAW_BIN': str(_OPENCLAW_BIN),
})

from plugins.alyx_daily_welfare import runtime
from plugins.alyx_daily_welfare.plugin import ALYX_DAILY_WELFARE_OUTPUT_OPERATION, ALYX_DAILY_WELFARE_SCHEDULER_START_OPERATION, ALYX_DAILY_WELFARE_SCHEDULER_STOP_OPERATION, AlyxDailyWelfarePlugin
from alyx_plugin_sdk import FrameworkBridge, PluginContext, PluginServices


class Patch:
    def __init__(self, obj, name, value):
        self.obj, self.name, self.value = obj, name, value
        self.old = getattr(obj, name)

    def __enter__(self):
        setattr(self.obj, self.name, self.value)

    def __exit__(self, *_):
        setattr(self.obj, self.name, self.old)


def _cfg() -> dict:
    return {
        'scope': {'default': 'disabled', 'enabled_groups': ['111840729', '1072756612', '766842021'], 'disabled_groups': []},
        'timezone': 'Asia/Shanghai',
        'schedule': {'morning': '08:30', 'evening': '20:30'},
        'catchup_window_minutes': 180,
        'retry_seconds': 300,
        'max_attempts': 3,
        'generation_timeout_seconds': 240,
        'dedicated_session_suffix': 'alyx-daily-welfare',
    }


def _services(group_reply_sender=None, service_lookup=None, air_submitter=None, state_dir=None) -> PluginServices:
    bridge = FrameworkBridge(
        feature_config=lambda _feature: {},
        project_root=Path(__file__).resolve().parents[1],
        service_root=runtime.SERVICE_ROOT,
        session_key=lambda value: value,
        audit_event=lambda _event, _payload: None,
        preview_text=lambda value, _limit: value,
        safe_group_id=lambda value: value,
        worker_post_json=lambda *_args: {},
        air_model_task_submitter=air_submitter or (lambda payload, scene, user_id, group_id, message_id, session_id: {
            'task_id': f'air-{message_id}', 'session_id': session_id, 'status': {'state': 'queued'},
        }),
        send_group_text=lambda *_args, **_kwargs: {},
        mark_group_essence=lambda _message_id: {},
        group_reply_sender=group_reply_sender,
    )
    return PluginServices(framework=bridge, service_lookup=service_lookup, state_dir=state_dir)


def test_whitelist_and_morning_evening_slots_claim_once() -> None:
    state: dict = {}
    morning_bj = datetime(2026, 10, 4, 0, 30, tzinfo=timezone.utc).timestamp()
    claims = runtime._due_claims(_cfg(), morning_bj, state)
    assert [item['group_id'] for item in claims] == ['111840729', '1072756612', '766842021']
    assert [item['slot'] for item in claims] == ['morning', 'morning', 'morning']
    assert runtime._due_claims(_cfg(), morning_bj + 60, state) == []

    noon_bj = datetime(2026, 10, 4, 4, 30, tzinfo=timezone.utc).timestamp()
    noon = runtime._due_claims(_cfg(), noon_bj, state)
    assert noon == []

    evening_bj = datetime(2026, 10, 4, 12, 30, tzinfo=timezone.utc).timestamp()
    evening = runtime._due_claims(_cfg(), evening_bj, state)
    assert [item['slot'] for item in evening] == ['evening', 'evening', 'evening']


def test_empty_instance_configuration_does_not_inherit_another_group_scope(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(runtime, '_CONFIG', {})
    monkeypatch.setattr(runtime, '_STATE_DIR', tmp_path)
    assert runtime._config() == {}
    result = runtime.process_due(now=datetime(2026, 10, 4, 0, 30, tzinfo=timezone.utc).timestamp(), run_async=False)
    assert result['enabled_groups'] == []
    assert result['claimed'] == 0 and result['started'] == []


def test_admin_schema_exposes_only_morning_and_evening_schedule() -> None:
    schema = AlyxDailyWelfarePlugin(config=_cfg()).admin_schema()
    keys = [item['key'] for item in schema['settings']]
    assert 'schedule.morning' in keys
    assert 'schedule.evening' in keys
    assert 'schedule.noon' not in keys
    assert set(runtime.DEFAULT_SCHEDULE) == {'morning', 'evening'}


def test_payload_uses_dedicated_session_and_safe_wai_contract() -> None:
    with Patch(runtime, '_recent_context', lambda group_id: {'entries': [{'text': '今天继续加油'}]}):
        payload = runtime._payload({'date': '2026-10-04', 'slot': 'morning', 'group_id': '111840729', 'attempts': 1}, _cfg())
    assert payload['plugin_completion'] == {
        'plugin': 'alyx_daily_welfare',
        'operation': runtime.WELFARE_COMPLETION_OPERATION,
        'job_key': '',
    }
    assert 'persistent_session_key' not in payload
    assert 'disable_route_polling' not in payload
    assert payload['group']['group_id'] == '111840729'
    assert 'WAI_PROMPT:' in payload['content']
    assert 'MEDIA:' not in payload['content']
    assert '乳头、阴部、肛门仍必须被不透明衣物完整遮住' in payload['content']
    assert 'Alyx 可爱猫娘的第一人称口吻' in payload['content']
    assert '轻傲娇或猫猫式关心' in payload['content']
    assert '整段必须脱离聊天记录也能独立读懂' in payload['content']
    assert '禁止使用“练完啦？”' in payload['content']
    assert '福利感必须明显' in payload['content']
    assert '至少明显露出肩、腰、腿中的两处' in payload['content']
    assert '禁止长袖上衣、长裤、宽松睡衣' in payload['content']
    assert 'Alyx 发型由固定身份模板注入' in payload['content']
    assert '不得改成长发、齐切内扣、姬发式、头盔感、深色发梢或双色发' in payload['content']
    assert '不得重复或改写发型、发长、发色等固定身份特征' in payload['content']
    assert '不要写成生硬通知、口号或通用励志标语' in payload['content']
    assert '团友们今天也要稳稳拿下' in payload['content']
    assert '缺少对象的悬空表达' in payload['content']
    assert payload['group_recent_context']['entries'][0]['text'] == '今天继续加油'


def test_recent_context_resolves_enabled_memory_or_empty_when_disabled(monkeypatch) -> None:
    from plugins.memory import group_recent_context
    from alyx_plugin_runtime.plugin_host import PluginHost
    from alyx_plugin_sdk.manifest import PluginManifest

    expected = {'entries': [{'text': '群聊上下文'}]}
    monkeypatch.setattr(group_recent_context, 'get_group_recent_context', lambda group_id, *, limit: expected)
    monkeypatch.setattr(runtime, '_MEMORY_SERVICE_PROVIDER', None)
    for enabled in (True, False):
        host = PluginHost(manifests=[
            PluginManifest(name='memory', module='plugins.memory.plugin', enabled=enabled),
            PluginManifest(name='alyx_daily_welfare', module='plugins.alyx_daily_welfare.plugin'),
        ], services=_services())
        host.get_plugin('alyx_daily_welfare')
        if enabled:
            assert runtime._recent_context('123') == expected
            assert host.get_plugin('memory') is not None
        else:
            assert runtime._recent_context('123') == {'entries': []}
            assert host.get_plugin('memory') is None


def test_air_mcp_submission_completes_validated_media_and_group_caption() -> None:
    sent: list[tuple[str, str, dict]] = []
    requests: list[dict] = []
    submitted: list[dict] = []
    runtime.ALLOWED_MEDIA_ROOT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=runtime.ALLOWED_MEDIA_ROOT) as td:
        image = Path(td) / 'fresh.png'
        image.write_bytes(b'png')
        plan = '早上好，团友们今天也稳稳向前走喵。\nWAI_PROMPT: adult Alyx by the sunny window'

        class FakeWAI:
            def generate(self, request):
                requests.append(dict(request))
                return {'media_path': str(image), 'prompt_id': 'wai-1'}

        expected = f'早上好，团友们今天也稳稳向前走喵。\nMEDIA:{image}'
        old_bridge = runtime._FRAMEWORK_BRIDGE
        old_wai_service = runtime._WAI_SERVICE
        old_wai_service_provider = runtime._WAI_SERVICE_PROVIDER

        def sender(group_id, text, **kwargs):
            sent.append((group_id, text, kwargs))
            return {'success': True, 'message_id': '9001'}

        def submit(payload, scene, user_id, group_id, message_id, session_id):
            submitted.append({'payload': dict(payload), 'scene': scene, 'user_id': user_id, 'group_id': group_id, 'message_id': message_id, 'session_id': session_id})
            return {'task_id': 'air-welfare-1', 'session_id': session_id, 'status': {'state': 'queued'}}

        try:
            with contextlib.ExitStack() as stack:
                plugin = AlyxDailyWelfarePlugin(config=_cfg())
                plugin.setup(_services(sender, lambda name: FakeWAI() if name == 'comfyui_wai' else None, submit, Path(td)))
                job = {'key': 'k', 'date': '2026-10-04', 'slot': 'morning', 'group_id': '111840729', 'attempts': 1}
                runtime._write_state({'jobs': {'k': {**job, 'status': 'claimed'}}})
                runtime._run_job(job, _cfg())
                assert sent == []
                completion = submitted[0]['payload']['plugin_completion']
                output_state = {'reply': plan, 'metadata': {}, 'audit_events': []}
                plugin_result = plugin.on_message(PluginContext(content='', extras={
                    '_alyx_internal_operation': ALYX_DAILY_WELFARE_OUTPUT_OPERATION,
                    '_alyx_internal_payload': {
                        'state': output_state,
                        'context': {
                            'task_type': 'alyx_daily_welfare_generate',
                            'raw_output_text': plan,
                            'turn_context': {'plugin_completion': completion},
                        },
                    },
                }))
                result = runtime._read_state()['jobs']['k']
                processed_state = plugin_result.payload['decision']['state']
        finally:
            runtime.configure_framework_bridge(old_bridge)
            runtime._WAI_SERVICE = old_wai_service
            runtime._WAI_SERVICE_PROVIDER = old_wai_service_provider
    assert result['status'] == 'sent'
    assert result['result']['wai_prompt_id'] == 'wai-1'
    assert processed_state['reply'] == ''
    assert processed_state['metadata']['air_output_disposition'] == 'handled'
    assert submitted[0]['session_id'] == 'business:alyx-daily-welfare:111840729'
    assert requests[0]['contract'] == 'alyx_daily_welfare'
    assert requests[0]['profile'] == 'alyx_sfw'
    assert requests[0]['prompt'] == 'adult Alyx by the sunny window'
    assert sent == [(
        '111840729',
        expected,
        {
            'source': 'alyx_daily_welfare',
            'context': {'job_key': 'k', 'slot': 'morning', 'task_id': 'air-welfare-1'},
            'dedupe_ttl_seconds': 86400,
            'mention_user_ids': None,
            'mention_sender': False,
        },
    )]


def test_group_reply_requires_configured_framework_bridge() -> None:
    old_bridge = runtime._FRAMEWORK_BRIDGE
    try:
        runtime.configure_framework_bridge(None)
        try:
            runtime.send_group_reply('111840729', 'must fail closed', source='test', context={}, dedupe_ttl_seconds=1)
        except RuntimeError as exc:
            assert str(exc) == 'alyx daily welfare framework bridge is not configured'
        else:
            raise AssertionError('missing welfare framework bridge must fail closed')
    finally:
        runtime.configure_framework_bridge(old_bridge)


def test_wai_service_provider_is_resolved_for_each_execution() -> None:
    services = [object(), object()]
    calls: list[object] = []

    def provider():
        service = services[len(calls)]
        calls.append(service)
        return service

    with Patch(runtime, '_WAI_SERVICE', None), Patch(runtime, '_WAI_SERVICE_PROVIDER', provider):
        assert runtime._wai_service() is services[0]
        assert runtime._wai_service() is services[1]
    assert calls == services


def test_wai_service_provider_failure_is_retryable_dependency_wait() -> None:
    def provider():
        raise RuntimeError('plugin host is rebuilding')

    with Patch(runtime, '_WAI_SERVICE', None), Patch(runtime, '_WAI_SERVICE_PROVIDER', provider):
        try:
            runtime._wai_service()
        except runtime.WelfareDependencyUnavailable as exc:
            assert str(exc) == 'comfyui_wai_plugin_unavailable'
        else:
            raise AssertionError('provider lookup failure must remain retryable')


def test_dependency_wait_does_not_consume_business_attempt() -> None:
    job = {'key': '2026-10-12:morning:111840729', 'group_id': '111840729', 'slot': 'morning', 'attempts': 1}
    with tempfile.TemporaryDirectory() as td:
        with Patch(runtime, '_STATE_DIR', Path(td)), Patch(runtime, '_CONFIG', _cfg()), Patch(runtime, 'audit', lambda *args, **kwargs: None):
            runtime._write_state({'jobs': {job['key']: {**job, 'status': 'running'}}})
            runtime._finish(job, error=runtime.WelfareDependencyUnavailable('comfyui_wai_plugin_unavailable'))
            item = runtime._read_state()['jobs'][job['key']]
    assert item['status'] == 'waiting_dependency'
    assert item['attempts'] == 0
    assert item['next_retry_at'] > item['failed_at']


def test_startup_rebuilds_welfare_dependency_before_scheduler() -> None:
    source = (Path(__file__).resolve().parents[1] / 'app' / 'main.py').read_text(encoding='utf-8')
    startup = source[source.index('async def _startup_plugin_lifecycle_coordinator()'):source.index("@app.on_event('shutdown')")]
    assert "dispatch_configured_lifecycle('startup', 'startup.plugins')" in startup


def test_plugin_owned_scheduler_starts_once_and_stops() -> None:
    plugin = AlyxDailyWelfarePlugin(config=_cfg())
    invoked = threading.Event()
    with Patch(plugin, 'process_due', lambda **_kwargs: invoked.set() or {'claimed': 0}):
        try:
            result = plugin.on_message(PluginContext(content='', extras={
                '_alyx_internal_operation': ALYX_DAILY_WELFARE_SCHEDULER_START_OPERATION,
            })).to_legacy()
            assert result['decision'] == {'outcome': 'started'} and invoked.wait(2)
            thread = plugin._scheduler_thread
            plugin.start_scheduler()
            assert plugin._scheduler_thread is thread
        finally:
            result = plugin.on_message(PluginContext(content='', extras={
                '_alyx_internal_operation': ALYX_DAILY_WELFARE_SCHEDULER_STOP_OPERATION,
            })).to_legacy()
        assert result['decision'] == {'outcome': 'stopped'} and thread is not None and not thread.is_alive()


def test_manifest_lifecycle_runs_only_the_enabled_plugin() -> None:
    from alyx_plugin_runtime import PluginHost
    from alyx_plugin_sdk import PluginManifest

    source = Path(__file__).resolve().parents[1] / 'alyx_interaction_runtime' / 'config' / 'plugins.yaml'
    declaration = next(item for item in yaml.safe_load(source.read_text(encoding='utf-8'))['plugins'] if item['name'] == 'alyx_daily_welfare')
    config = copy.deepcopy(declaration['config'])
    config['scope'] = {'default': 'disabled', 'enabled_groups': [], 'disabled_groups': []}
    called = threading.Event()
    with Patch(runtime, 'process_due', lambda **_kwargs: called.set() or {'claimed': 0}):
        host = PluginHost([PluginManifest(name='alyx_daily_welfare', module='plugins.alyx_daily_welfare.plugin', config=config)], services=_services())
        try:
            receipts = asyncio.run(host.dispatch_configured_lifecycle('startup', 'startup.plugins'))
            assert len(receipts) == 1 and receipts[0].classification == 'success' and called.wait(2)
        finally:
            receipts = asyncio.run(host.dispatch_configured_lifecycle('shutdown', 'shutdown.plugins'))
        assert len(receipts) == 1 and receipts[0].classification == 'success'
        called.clear()
        disabled = PluginHost([PluginManifest(name='alyx_daily_welfare', module='plugins.alyx_daily_welfare.plugin', enabled=False, config=config)], services=_services())
        assert asyncio.run(disabled.dispatch_configured_lifecycle('startup', 'startup.plugins')) == []
        assert not called.is_set()


def test_manual_test_uses_same_air_mcp_path_and_requires_whitelist() -> None:
    called: list[dict] = []
    with tempfile.TemporaryDirectory() as td:
        runtime.configure(_cfg(), state_dir=td)
        with Patch(runtime, '_submit_model_task', lambda job, cfg: called.append(job) or {'task_id': 'air-test', 'session_id': 'business:test'}):
            result = runtime.run_test('1072756612')
        assert result['ok'] is True
        assert result['result']['status'] == 'model_pending'
        assert called[0]['slot'] in {'morning', 'noon', 'evening'}
        assert called[0]['is_test'] is True
        assert called[0]['group_id'] == '1072756612'
        try:
            runtime.run_test('999999999')
        except ValueError as exc:
            assert str(exc) == 'group_not_whitelisted'
        else:
            raise AssertionError('manual test must reject groups outside the whitelist')


def test_encouragement_caption_requires_an_explicit_audience() -> None:
    runtime.ALLOWED_MEDIA_ROOT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=runtime.ALLOWED_MEDIA_ROOT) as td:
        image = Path(td) / 'fresh.png'
        image.write_bytes(b'png')
        try:
            runtime._validated_reply(f'今天也稳稳拿下喵。\nMEDIA:{image}')
        except ValueError as exc:
            assert str(exc) == 'encouragement_missing_audience'
        else:
            raise AssertionError('encouragement without an audience must be rejected')
        accepted = runtime._validated_reply(f'团友们今天也要稳稳拿下喵。\nMEDIA:{image}')
        assert accepted.startswith('团友们今天也要稳稳拿下喵。')


def test_caption_rejects_a_dangling_context_opening() -> None:
    runtime.ALLOWED_MEDIA_ROOT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=runtime.ALLOWED_MEDIA_ROOT) as td:
        image = Path(td) / 'fresh.png'
        image.write_bytes(b'png')
        try:
            runtime._validated_reply(f'团友们练完啦？本猫把毛巾递过来喵。\nMEDIA:{image}')
        except ValueError as exc:
            assert str(exc) == 'caption_depends_on_missing_context'
        else:
            raise AssertionError('caption must not depend on missing prior context')


def test_invalid_or_outside_media_is_rejected() -> None:
    try:
        runtime._validated_reply('文案\nMEDIA:/tmp/not-allowed.png')
    except ValueError as exc:
        assert str(exc) == 'media_path_not_deliverable'
    else:
        raise AssertionError('outside media path must be rejected')
