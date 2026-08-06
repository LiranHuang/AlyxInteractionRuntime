from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'qq_agent_service'))
sys.path.insert(0, str(ROOT))

from qq_agent_service.app.napcat_client import NapCatClientService
from qq_agent_service.app.openclaw_persistent_backend import _message_text_for_payload
from qq_agent_service.app.router import _build_current_speaker, _recent_identity_from_speaker


def test_member_identity_normalizes_title_and_card() -> None:
    client = NapCatClientService.__new__(NapCatClientService)

    def fake_get_group_member_info(group_id: str, user_id: str, no_cache: bool = False) -> dict:
        assert group_id == '987654321'
        assert user_id == '534612161'
        assert no_cache is False
        return {
            'ok': True,
            'body': {
                'retcode': 0,
                'data': {
                    'card': ' 群名片 Leon ',
                    'nickname': ' LeonYellow ',
                    'title': ' 铁血头衔 ',
                    'role': 'admin',
                },
            },
        }

    client.get_group_member_info = fake_get_group_member_info  # type: ignore[method-assign]
    identity = client.get_group_member_identity('987654321', '534612161')
    assert identity['ok'] is True
    assert identity['card'] == '群名片 Leon'
    assert identity['nickname'] == 'LeonYellow'
    assert identity['title'] == '铁血头衔'
    assert identity['special_title'] == '铁血头衔'
    assert identity['role'] == 'admin'
    assert identity['source'] == 'napcat.get_group_member_info'


def test_current_speaker_prefers_napcat_identity_over_inbound_snapshot() -> None:
    speaker = _build_current_speaker(
        'group',
        '534612161',
        '987654321',
        '',
        '旧群名片',
        '旧昵称',
        sender_title='旧头衔',
        sender_role='member',
        group_member_identity={
            'ok': True,
            'card': 'NapCat群名片',
            'nickname': 'NapCat昵称',
            'title': 'NapCat头衔',
            'role': 'admin',
            'source': 'napcat.get_group_member_info',
        },
    )
    assert speaker['card'] == 'NapCat群名片'
    assert speaker['nickname'] == 'NapCat昵称'
    assert speaker['title'] == 'NapCat头衔'
    assert speaker['special_title'] == 'NapCat头衔'
    assert speaker['group_role'] == 'admin'
    assert speaker['member_info_source'] == 'napcat.get_group_member_info'


def test_recent_identity_uses_enriched_current_speaker() -> None:
    speaker = _build_current_speaker(
        'group',
        '534612161',
        '987654321',
        '',
        '',
        '',
        group_member_identity={
            'ok': True,
            'card': 'NapCat群名片',
            'nickname': 'NapCat昵称',
            'source': 'napcat.get_group_member_info',
        },
    )
    identity = _recent_identity_from_speaker(speaker)
    assert identity['sender_card'] == 'NapCat群名片'
    assert identity['display_name'] == 'NapCat群名片'
    assert identity['nickname'] == 'NapCat昵称'


def test_qqma_prompt_includes_group_title_and_role() -> None:
    message = _message_text_for_payload({
        'task_type': 'chat',
        'current_user_message': '测试头衔注入',
        'current_speaker': {
            'user_id': '534612161',
            'group_id': '987654321',
            'card': 'NapCat群名片',
            'nickname': 'NapCat昵称',
            'title': 'NapCat头衔',
            'special_title': 'NapCat头衔',
            'group_role': 'admin',
            'roles': ['普通成员'],
        },
        'user_profile_context': {'enabled': True, 'user_id': '534612161', 'affinity': {}},
    })
    assert '群名片: NapCat群名片' in message
    assert 'QQ昵称: NapCat昵称' in message
    assert '群头衔: NapCat头衔' in message
    assert '群角色: admin' in message


if __name__ == '__main__':
    test_member_identity_normalizes_title_and_card()
    test_current_speaker_prefers_napcat_identity_over_inbound_snapshot()
    test_recent_identity_uses_enriched_current_speaker()
    test_qqma_prompt_includes_group_title_and_role()
