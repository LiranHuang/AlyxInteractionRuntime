from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'alyx_interaction_runtime'))
sys.path.insert(0, str(ROOT))

from alyx_interaction_runtime.app.snowluma_client import SnowlumaClientService
from alyx_interaction_runtime.app.router import _build_current_speaker, _recent_identity_from_speaker
from plugins.interaction_trigger.plugin import _current_speaker_prompt_lines


def test_member_identity_normalizes_title_and_card() -> None:
    client = SnowlumaClientService.__new__(SnowlumaClientService)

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
    assert identity['source'] == 'snowluma.get_group_member_info'


def test_current_speaker_prefers_snowluma_identity_over_inbound_snapshot() -> None:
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
            'card': 'Snowluma群名片',
            'nickname': 'Snowluma昵称',
            'title': 'Snowluma头衔',
            'role': 'admin',
            'source': 'snowluma.get_group_member_info',
        },
    )
    assert speaker['card'] == 'Snowluma群名片'
    assert speaker['nickname'] == 'Snowluma昵称'
    assert speaker['title'] == 'Snowluma头衔'
    assert speaker['special_title'] == 'Snowluma头衔'
    assert speaker['group_role'] == 'admin'
    assert speaker['member_info_source'] == 'snowluma.get_group_member_info'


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
            'card': 'Snowluma群名片',
            'nickname': 'Snowluma昵称',
            'source': 'snowluma.get_group_member_info',
        },
    )
    identity = _recent_identity_from_speaker(speaker)
    assert identity['sender_card'] == 'Snowluma群名片'
    assert identity['display_name'] == 'Snowluma昵称'
    assert identity['nickname'] == 'Snowluma昵称'


def test_qqma_prompt_includes_group_title_and_role() -> None:
    # 直接验证插件产出的【当前发言人】行：card/username/title/grole 各自来源不同，
    # 不能让 card 冒充 username（AIR 的 nickname 才是 username）。
    lines = _current_speaker_prompt_lines({
        'task_type': 'chat',
        'current_user_message': '测试头衔注入',
        'current_speaker': {
            'user_id': '534612161',
            'group_id': '987654321',
            'card': 'Snowluma群名片',
            'nickname': 'Snowluma昵称',
            'title': 'Snowluma头衔',
            'special_title': 'Snowluma头衔',
            'group_role': 'admin',
            'roles': ['普通成员'],
        },
        'user_profile_context': {'enabled': True, 'user_id': '534612161', 'affinity': {}},
    })
    message = '\n'.join(lines)
    assert 'card=Snowluma群名片' in message
    assert 'username=Snowluma昵称' in message
    assert 'title=Snowluma头衔' in message
    assert 'grole=admin' in message
    # 身份字段里不得再出现 qq= 作为 username 的载体
    assert 'qq=' not in message


if __name__ == '__main__':
    test_member_identity_normalizes_title_and_card()
    test_current_speaker_prefers_snowluma_identity_over_inbound_snapshot()
    test_recent_identity_uses_enriched_current_speaker()
    test_qqma_prompt_includes_group_title_and_role()
