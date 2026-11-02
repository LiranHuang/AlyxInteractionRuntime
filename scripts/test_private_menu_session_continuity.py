from __future__ import annotations

import tempfile
from pathlib import Path
from unittest.mock import patch

from plugins.arsenal import runtime as ironblood_arsenal
from plugins.arsenal import arsenal_orders
from alyx_interaction_runtime.app import router


def test_one_shot_digit_keeps_qqma_chat_and_followup_skips_menu() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        old_paths = {
            'ARSENAL_DIR': arsenal_orders.ARSENAL_DIR,
            'SESSIONS_PATH': arsenal_orders.SESSIONS_PATH,
            'LOCK_PATH': arsenal_orders.LOCK_PATH,
        }
        try:
            arsenal_orders.ARSENAL_DIR = root
            arsenal_orders.SESSIONS_PATH = root / 'user_sessions.json'
            arsenal_orders.LOCK_PATH = root / 'orders.lock'
            assert ironblood_arsenal.activate_private_main_menu_chat('10001')
            arsenal_orders.set_session('10001', {
                'step': 'qqma_chat',
                'auto_entered': True,
                'post_order_id': 'order-keep',
            })
            result = ironblood_arsenal.try_handle(
                '3',
                {'scene': 'private', 'user_id': '10001', 'group_id': '', 'dry_run': True},
            )
            assert isinstance(result, dict) and result.get('handled'), result
            assert result.get('action') == 'main_menu_wotb_from_qqma_chat', result
            session = arsenal_orders.get_session('10001') or {}
            assert session.get('step') == 'qqma_chat', session
            assert session.get('auto_entered') is True, session
            assert session.get('post_order_id') == 'order-keep', session

            with patch.object(router, 'check_rate_limit', lambda *args, **kwargs: True), \
                 patch.object(router, 'get_recent', lambda *args, **kwargs: []), \
                 patch.object(router, '_record_user_seen', lambda *args, **kwargs: None), \
                 patch.object(router, '_append_conversation_turn', lambda *args, **kwargs: None):
                reply, events = router.handle_message(
                    'private', '10001', '', '已购买战令为什么取消了',
                    message_id='m-followup', debug_skip_rate_limit=True, dry_run=True,
                )
            assert not any(
                event.get('event_type') == 'private_main_menu_default'
                for event in events
            ), events
            assert '军团服务' not in reply, reply
        finally:
            for name, value in old_paths.items():
                setattr(arsenal_orders, name, value)


def test_nested_menu_selection_keeps_its_own_session() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        old_paths = {
            'ARSENAL_DIR': arsenal_orders.ARSENAL_DIR,
            'SESSIONS_PATH': arsenal_orders.SESSIONS_PATH,
            'LOCK_PATH': arsenal_orders.LOCK_PATH,
        }
        try:
            arsenal_orders.ARSENAL_DIR = root
            arsenal_orders.SESSIONS_PATH = root / 'user_sessions.json'
            arsenal_orders.LOCK_PATH = root / 'orders.lock'
            assert ironblood_arsenal.activate_private_main_menu_chat('10001')
            result = ironblood_arsenal.try_handle(
                '6',
                {'scene': 'private', 'user_id': '10001', 'group_id': '', 'dry_run': True},
            )
            assert isinstance(result, dict) and result.get('handled'), result
            session = arsenal_orders.get_session('10001') or {}
            assert session.get('step') == 'arsenal_menu', session
        finally:
            for name, value in old_paths.items():
                setattr(arsenal_orders, name, value)


if __name__ == '__main__':
    test_one_shot_digit_keeps_qqma_chat_and_followup_skips_menu()
    test_nested_menu_selection_keeps_its_own_session()
    print('OK: one-shot private menu actions preserve QQMA chat continuity')
