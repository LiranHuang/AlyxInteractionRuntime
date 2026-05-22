from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / 'qq_agent_service'):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from qq_agent_service.skills import ironblood_farm, niuniu_duel, router, zombie_base


class Patch:
    def __init__(self, obj, name: str, value):
        self.obj = obj
        self.name = name
        self.value = value
        self.old = None

    def __enter__(self):
        self.old = getattr(self.obj, self.name)
        setattr(self.obj, self.name, self.value)
        return self

    def __exit__(self, exc_type, exc, tb):
        setattr(self.obj, self.name, self.old)


def _private_ctx() -> dict:
    return {'scene': 'private', 'user_id': '123456', 'group_id': '', 'nickname': 'Tester'}


def _group_ctx() -> dict:
    return {'scene': 'group', 'group_id': '999999', 'user_id': '123456', 'nickname': 'Tester'}


def _reply(result) -> str:
    assert isinstance(result, dict) and result.get('handled'), result
    return str(result.get('reply') or '')


def test_private_chat_routes_local_game_help_commands() -> None:
    assert '牛牛' in _reply(router.route('牛牛帮助', _private_ctx()))
    assert '最后据点' in _reply(router.route('末日帮助', _private_ctx()))
    assert '铁血农场' in _reply(router.route('农场帮助', _private_ctx()))


def test_group_feature_gates_remain_for_local_games() -> None:
    with ExitStack() as stack:
        stack.enter_context(Patch(niuniu_duel, 'is_feature_enabled', lambda group_id, feature: False))
        stack.enter_context(Patch(zombie_base, 'is_feature_enabled', lambda group_id, feature: False))
        stack.enter_context(Patch(ironblood_farm, 'is_feature_enabled', lambda group_id, feature: False))

        assert router.route('牛牛', _group_ctx()) is None
        assert '暂未在本群开启' in _reply(router.route('末日', _group_ctx()))
        assert '暂未在本群开启' in _reply(router.route('农场', _group_ctx()))


if __name__ == '__main__':
    test_private_chat_routes_local_game_help_commands()
    test_group_feature_gates_remain_for_local_games()
    print('OK: private chat local games route through QQA skills')
