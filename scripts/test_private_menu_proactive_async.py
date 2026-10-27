from __future__ import annotations

import tempfile
import threading
import time
import os
from pathlib import Path
from unittest.mock import patch

_RUNTIME = tempfile.TemporaryDirectory()
_RUNTIME_ROOT = Path(_RUNTIME.name) / 'runtime'
_RUNTIME_ROOT.mkdir()
(_RUNTIME_ROOT / 'alyx-runtime.runtime-config.yaml').write_text(
    'safe_root: .\nacl: {allowed_groups: []}\ngroups: {}\nroles: {}\nsecurity: {}\nmanager: {enabled: false}\nagent_runtime: {active_agent_id: qqmanageragent}\nmodel_backend: {mode: persistent}\npersistent_backend: {enabled: false}\nasync_reply: {enabled: false}\nexternal_dependencies: {}\n',
    encoding='utf-8',
)
(_RUNTIME_ROOT / 'alyx-runtime.bridge.yaml').write_text('trigger: {self_id: ""}\n', encoding='utf-8')
(_RUNTIME_ROOT / 'snowluma.yaml').write_text('snowluma: {auth: {enabled: false}, accounts: {default: {self_id: test-bot}}}\n', encoding='utf-8')
(_RUNTIME_ROOT / 'plugins.yaml').write_text('plugins:\n  - name: arsenal\n    module: plugins.arsenal.plugin\n    enabled: true\n    priority: 35\n', encoding='utf-8')
_OPENCLAW_CONFIG = Path(_RUNTIME.name) / 'openclaw.json'
_OPENCLAW_CONFIG.write_text('{}\n', encoding='utf-8')
_OPENCLAW_BIN = Path(_RUNTIME.name) / 'openclaw'
_OPENCLAW_BIN.write_text('', encoding='utf-8')
os.environ.update({
    'ALYX_RUNTIME_ROOT': str(_RUNTIME_ROOT),
    'OPENCLAW_CONFIG_PATH': str(_OPENCLAW_CONFIG),
    'OPENCLAW_BIN': str(_OPENCLAW_BIN),
})

from plugins.arsenal import runtime as ironblood_arsenal
from qq_agent_service.app import arsenal_orders, router


def test_hash_menu_returns_before_proactive_greeting_starts() -> None:
    model_started = threading.Event()
    allow_model_finish = threading.Event()
    greeting_sent = threading.Event()
    sent_messages: list[str] = []
    audit_rows: list[tuple[str, dict]] = []

    def generate_model_reply(payload, timeout_seconds):
        model_started.set()
        assert allow_model_finish.wait(5), 'test did not release model worker'
        return {
            'reply': '异步问候',
            'safety': 'ok',
            'reason': '',
            'backend_used': 'test',
            'fallback_used': False,
            'run_id': 'run-async-menu',
        }

    def send_private_reply(user_id, text, **kwargs):
        sent_messages.append(str(text))
        greeting_sent.set()
        return {'success': True, 'status_code': 200}

    def record_audit(event_type, **payload):
        audit_rows.append((str(event_type), dict(payload)))

    with tempfile.TemporaryDirectory() as tmp:
        old_paths = {
            'ARSENAL_DIR': arsenal_orders.ARSENAL_DIR,
            'SESSIONS_PATH': arsenal_orders.SESSIONS_PATH,
            'LOCK_PATH': arsenal_orders.LOCK_PATH,
        }
        try:
            root = Path(tmp)
            arsenal_orders.ARSENAL_DIR = root
            arsenal_orders.SESSIONS_PATH = root / 'user_sessions.json'
            arsenal_orders.LOCK_PATH = root / 'orders.lock'
            ironblood_arsenal.activate_private_main_menu_chat('10001')
            router._PRIVATE_MENU_PROACTIVE_QQMA_PENDING.clear()
            with patch.object(router, 'check_rate_limit', lambda *args, **kwargs: True), \
                 patch.object(router, 'get_recent', lambda *args, **kwargs: []), \
                 patch.object(router, '_record_user_seen', lambda *args, **kwargs: None), \
                 patch.object(router, '_append_conversation_turn', lambda *args, **kwargs: None), \
                 patch.object(router, 'generate_model_reply', generate_model_reply), \
                 patch.object(router, 'send_private_reply', send_private_reply), \
                 patch.object(router, 'plugin_audit', record_audit):
                started_at = time.monotonic()
                reply, events = router.handle_message(
                    'private',
                    '10001',
                    '',
                    '#',
                    message_id='m-async-menu',
                    debug_skip_rate_limit=True,
                    dry_run=False,
                )
                elapsed = time.monotonic() - started_at
                assert elapsed < 3.0, elapsed
                assert '军团服务' in reply
                assert not model_started.is_set(), 'proactive model started before menu delivery'
                deferred = [
                    event for event in events
                    if event.get('event_type') == 'private_main_menu_proactive_qqma_deferred'
                ]
                assert len(deferred) == 1, events
                job_id = str(deferred[0].get('payload', {}).get('job_id') or '')
                assert job_id == 'private-menu:10001:m-async-menu'

                release = router.complete_private_main_menu_proactive_qqma(job_id, menu_sent=True)
                assert release.get('started') is True, release
                assert model_started.wait(5), 'proactive model did not start after menu delivery'
                assert sent_messages == []
                allow_model_finish.set()
                assert greeting_sent.wait(5), 'proactive greeting was not sent asynchronously'
                assert sent_messages == ['异步问候']
                assert any(event == 'private_main_menu_proactive_qqma_async_completed' for event, _ in audit_rows)
        finally:
            allow_model_finish.set()
            router._PRIVATE_MENU_PROACTIVE_QQMA_PENDING.clear()
            for name, value in old_paths.items():
                setattr(arsenal_orders, name, value)


def test_greeting_is_cancelled_when_menu_send_fails() -> None:
    events: list[dict] = []
    router._PRIVATE_MENU_PROACTIVE_QQMA_PENDING.clear()
    result = router._defer_private_main_menu_proactive_qqma(
        user_id='10001',
        group_id='',
        message_id='m-menu-failed',
        recent=[],
        current_speaker={},
        display_name='',
        sender_card='',
        nickname='',
        proactive_qqma_content='plugin-owned follow-up content',
        dry_run=False,
        debug_backend='',
        debug_force_persistent_fail=False,
        audit_events=events,
        cfg={},
    )
    with patch.object(router, 'plugin_audit', lambda *args, **kwargs: None):
        cancelled = router.complete_private_main_menu_proactive_qqma(
            result.get('job_id'),
            menu_sent=False,
        )
    job_id = 'private-menu:10001:m-menu-failed'
    assert cancelled == {'started': False, 'reason': 'menu_not_sent', 'job_id': job_id}
    assert job_id not in router._PRIVATE_MENU_PROACTIVE_QQMA_PENDING


def test_duplicate_cannot_release_or_cancel_owner_job() -> None:
    router._PRIVATE_MENU_PROACTIVE_QQMA_PENDING.clear()
    common = {
        'user_id': '10001',
        'group_id': '',
        'message_id': 'm-duplicate',
        'recent': [],
        'current_speaker': {},
        'display_name': '',
        'sender_card': '',
        'nickname': '',
        'proactive_qqma_content': 'plugin-owned follow-up content',
        'dry_run': False,
        'debug_backend': '',
        'debug_force_persistent_fail': False,
        'cfg': {},
    }
    owner_events: list[dict] = []
    duplicate_events: list[dict] = []
    owner = router._defer_private_main_menu_proactive_qqma(
        **common, audit_events=owner_events
    )
    duplicate = router._defer_private_main_menu_proactive_qqma(
        **common, audit_events=duplicate_events
    )
    assert owner.get('owns_job') is True, owner
    assert duplicate.get('owns_job') is False, duplicate
    assert duplicate.get('job_id') == owner.get('job_id')

    duplicate_release = router.complete_private_main_menu_proactive_qqma(
        duplicate.get('job_id'),
        menu_sent=True,
        owns_job=False,
    )
    assert duplicate_release.get('reason') == 'not_owner', duplicate_release
    assert owner.get('job_id') in router._PRIVATE_MENU_PROACTIVE_QQMA_PENDING

    with patch.object(router, 'plugin_audit', lambda *args, **kwargs: None):
        owner_failure = router.complete_private_main_menu_proactive_qqma(
            owner.get('job_id'),
            menu_sent=False,
            owns_job=True,
        )
    assert owner_failure.get('reason') == 'menu_not_sent', owner_failure
    assert owner.get('job_id') not in router._PRIVATE_MENU_PROACTIVE_QQMA_PENDING


def test_invalid_plugin_followup_does_not_call_qqma() -> None:
    calls: list[str] = []

    def unexpected_model(*_args, **_kwargs):
        calls.append('model')
        raise AssertionError('malformed plugin follow-up must not call QQMA')

    for index, invalid_content in enumerate((None, ['malformed'], 'x' * (router.PRIVATE_MENU_PROACTIVE_QQMA_CONTENT_MAX_CHARS + 1))):
        with patch.object(router, 'check_rate_limit', lambda *args, **kwargs: True), \
             patch.object(router, 'get_recent', lambda *args, **kwargs: []), \
             patch.object(router, '_record_user_seen', lambda *args, **kwargs: None), \
             patch.object(router, '_append_conversation_turn', lambda *args, **kwargs: None), \
             patch.object(router, '_route_plugins', lambda *_args, **_kwargs: {
                 'handled': True,
                 'reply': '插件菜单仍正常回复',
                 'proactive_qqma_after_menu': True,
                 'proactive_qqma_content': invalid_content,
             }), \
             patch.object(router, 'generate_model_reply', unexpected_model):
            reply, events = router.handle_message(
                'private', '10001', '', '打开插件菜单', message_id=f'm-invalid-followup-{index}',
                debug_skip_rate_limit=True, dry_run=False,
            )
        assert reply == '插件菜单仍正常回复'
        skipped = [event for event in events if event.get('event_type') == 'private_main_menu_proactive_qqma_skipped']
        assert skipped and skipped[-1]['payload'].get('reason') == 'plugin_proactive_content_invalid'
    assert calls == []


if __name__ == '__main__':
    test_hash_menu_returns_before_proactive_greeting_starts()
    test_greeting_is_cancelled_when_menu_send_fails()
    test_duplicate_cannot_release_or_cancel_owner_job()
    test_invalid_plugin_followup_does_not_call_qqma()
    print('OK: private menu proactive greeting is asynchronous')
