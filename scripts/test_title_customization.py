from __future__ import annotations

import json
import tempfile
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from plugins.economy.state.merit_wallet import grant_merit, get_wallet
from plugins.economy import runtime_merit as merit_system
from plugins.title.plugin import TitlePlugin
from plugins.title import runtime as title_customization
from alyx_plugin_sdk import FrameworkBridge, PluginServices


class FakeClient:
    def __init__(self, ok=True):
        self.ok = ok
        self.calls = []
    def set_group_special_title(self, group_id, user_id, title, duration_seconds):
        self.calls.append((str(group_id), str(user_id), str(title), int(duration_seconds)))
        return {'ok': self.ok, 'body': {'retcode': 0 if self.ok else 1}}


def test_merit_system_no_longer_owns_arsenal_product_list():
    assert not hasattr(merit_system, '_fmt_products')
    assert merit_system.try_handle('铁血军火库', {'scene': 'private', 'user_id': 'title-user'}) is None
    assert merit_system.try_handle('查看商品', {'scene': 'private', 'user_id': 'title-user'}) is None


def test_purchase_then_confirm_sets_group_special_title():
    with tempfile.TemporaryDirectory() as td:
        original_state = title_customization.STATE_PATH
        original_lock = title_customization.LOCK_PATH
        original_client = title_customization.get_snowluma_client
        try:
            title_customization.STATE_PATH = Path(td) / 'title_customizations.json'
            title_customization.LOCK_PATH = Path(td) / 'title_customizations.lock'
            fake = FakeClient(ok=True)
            title_customization.get_snowluma_client = lambda: fake
            user_id = f'title-user-{uuid4().hex}'
            grant_merit(user_id, 20, 'test grant', 'test')
            reply = merit_system.try_handle('购买 定制头衔卡7天', {'scene': 'group', 'group_id': '469117293', 'user_id': user_id})
            assert isinstance(reply, dict) and reply['handled'] is True
            assert '请输入你想定制的头衔' in reply['reply']
            assert get_wallet(user_id)['available'] == 5
            confirm = title_customization.try_handle('本群南梁 确认', {'scene': 'group', 'group_id': '469117293', 'user_id': user_id})
            assert isinstance(confirm, dict) and confirm['handled'] is True
            assert '头衔已设置为“本群南梁”' in confirm['reply']
            assert fake.calls == [('469117293', user_id, '本群南梁', 7 * 86400)]
        finally:
            title_customization.STATE_PATH = original_state
            title_customization.LOCK_PATH = original_lock
            title_customization.get_snowluma_client = original_client


def test_permission_failure_mentions_group_owner():
    with tempfile.TemporaryDirectory() as td:
        original_state = title_customization.STATE_PATH
        original_lock = title_customization.LOCK_PATH
        original_client = title_customization.get_snowluma_client
        original_owners = title_customization.group_owner_ids
        original_bridge = title_customization._FRAMEWORK_BRIDGE
        try:
            title_customization.STATE_PATH = Path(td) / 'title_customizations.json'
            title_customization.LOCK_PATH = Path(td) / 'title_customizations.lock'
            title_customization.get_snowluma_client = lambda: FakeClient(ok=False)
            title_customization.group_owner_ids = lambda group_id: ['owner-1']
            sent = []
            bridge = FrameworkBridge(
                feature_config=lambda _feature: {},
                project_root=Path(__file__).resolve().parents[1],
                service_root=Path(__file__).resolve().parents[1] / 'alyx_interaction_runtime',
                session_key=lambda value: value,
                audit_event=lambda _event, _payload: None,
                preview_text=lambda value, _limit: value,
                safe_group_id=lambda value: value,
                worker_post_json=lambda *_args: {},
                send_group_text=lambda group_id, text, **kw: sent.append((str(group_id), text, kw)) or {'success': True},
                mark_group_essence=lambda _message_id: {},
            )
            TitlePlugin().setup(PluginServices(framework=bridge))
            assert title_customization._FRAMEWORK_BRIDGE is bridge
            user_id = f'title-user-{uuid4().hex}'
            grant_merit(user_id, 20, 'test grant', 'test')
            merit_system.try_handle('购买 定制头衔卡7天', {'scene': 'group', 'group_id': '469117293', 'user_id': user_id})
            confirm = title_customization.try_handle('短头衔 确认', {'scene': 'group', 'group_id': '469117293', 'user_id': user_id})
            assert isinstance(confirm, dict) and confirm['handled'] is True
            assert '已提醒群主处理' in confirm['reply']
            assert sent and sent[0][2].get('mention_user_ids') == ['owner-1']
            assert f'请帮 {user_id} 设置群头衔“短头衔”' in sent[0][1]
        finally:
            title_customization.STATE_PATH = original_state
            title_customization.LOCK_PATH = original_lock
            title_customization.get_snowluma_client = original_client
            title_customization.group_owner_ids = original_owners
            title_customization.configure_framework_bridge(original_bridge)


def test_expiry_failure_notifies_owner_without_mention_when_owner_lookup_is_empty():
    with tempfile.TemporaryDirectory() as td:
        original_state = title_customization.STATE_PATH
        original_lock = title_customization.LOCK_PATH
        original_client = title_customization.get_snowluma_client
        original_owners = title_customization.group_owner_ids
        original_bridge = title_customization._FRAMEWORK_BRIDGE
        try:
            title_customization.STATE_PATH = Path(td) / 'title_customizations.json'
            title_customization.LOCK_PATH = Path(td) / 'title_customizations.lock'
            title_customization.STATE_PATH.write_text(json.dumps({
                'version': 1,
                'pending': {},
                'active': {
                    '469117293:expired-user': {
                        'group_id': '469117293',
                        'user_id': 'expired-user',
                        'title': '旧头衔',
                        'status': 'active',
                        'expires_at': title_customization._iso(title_customization._now() - timedelta(seconds=1)),
                    },
                },
                'last_expire_check_at': '',
            }, ensure_ascii=False), encoding='utf-8')
            title_customization.get_snowluma_client = lambda: FakeClient(ok=False)
            title_customization.group_owner_ids = lambda _group_id: []
            sent = []
            bridge = FrameworkBridge(
                feature_config=lambda _feature: {},
                project_root=Path(__file__).resolve().parents[1],
                service_root=Path(__file__).resolve().parents[1] / 'alyx_interaction_runtime',
                session_key=lambda value: value,
                audit_event=lambda _event, _payload: None,
                preview_text=lambda value, _limit: value,
                safe_group_id=lambda value: value,
                worker_post_json=lambda *_args: {},
                send_group_text=lambda group_id, text, **kw: sent.append((str(group_id), text, kw)) or {'success': True},
                mark_group_essence=lambda _message_id: {},
            )
            TitlePlugin().setup(PluginServices(framework=bridge))
            notices = title_customization.check_expirations(force=True)
            assert len(notices) == 1
            assert title_customization._load_unlocked()['active']['469117293:expired-user']['status'] == 'expired_notified'
            assert sent == [(
                '469117293',
                '群主请处理：请撤回 expired-user 的群头衔“旧头衔”，定制头衔卡已到期。',
                {
                    'source': 'title_customization_owner_revoke_request',
                    'context': {'group_id': '469117293', 'user_id': 'expired-user'},
                },
            )]
        finally:
            title_customization.STATE_PATH = original_state
            title_customization.LOCK_PATH = original_lock
            title_customization.get_snowluma_client = original_client
            title_customization.group_owner_ids = original_owners
            title_customization.configure_framework_bridge(original_bridge)


def test_title_owner_notice_requires_configured_framework_bridge():
    original_bridge = title_customization._FRAMEWORK_BRIDGE
    original_owners = title_customization.group_owner_ids
    try:
        title_customization.configure_framework_bridge(None)
        title_customization.group_owner_ids = lambda _group_id: []
        try:
            title_customization._owner_notice('469117293', '测试通知', 'title_test', 'user-1')
            raise AssertionError('unconfigured bridge must fail closed')
        except RuntimeError as exc:
            assert str(exc) == 'title framework bridge is not configured'
        try:
            TitlePlugin().setup(PluginServices())
            raise AssertionError('plugin setup must require a framework bridge')
        except RuntimeError as exc:
            assert str(exc) == 'framework bridge is not configured'
    finally:
        title_customization.group_owner_ids = original_owners
        title_customization.configure_framework_bridge(original_bridge)


def test_confirm_rejects_titles_longer_than_six_chars():
    with tempfile.TemporaryDirectory() as td:
        original_state = title_customization.STATE_PATH
        original_lock = title_customization.LOCK_PATH
        try:
            title_customization.STATE_PATH = Path(td) / 'title_customizations.json'
            title_customization.LOCK_PATH = Path(td) / 'title_customizations.lock'
            user_id = f'title-user-{uuid4().hex}'
            grant_merit(user_id, 60, 'test grant', 'test')
            merit_system.try_handle('购买 定制头衔卡30天', {'scene': 'group', 'group_id': '469117293', 'user_id': user_id})
            confirm = title_customization.try_handle('超过六个字头衔 确认', {'scene': 'group', 'group_id': '469117293', 'user_id': user_id})
            assert isinstance(confirm, dict) and confirm['handled'] is True
            assert '最多 6 字' in confirm['reply']
        finally:
            title_customization.STATE_PATH = original_state
            title_customization.LOCK_PATH = original_lock
