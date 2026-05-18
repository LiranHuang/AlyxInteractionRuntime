#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qq_agent_service'))

from qq_agent_service.app.router import _is_chat_gate_bypass  # noqa: E402
from qq_agent_service.skills import wotb_stats  # noqa: E402


def main() -> None:
    normal_chat = '可是军团群就是我的家，群友都是我的家人怎么办'
    assert not wotb_stats._is_auto_bind_confirmation_text(normal_chat)  # noqa: SLF001
    assert not wotb_stats.is_identity_bypass_command_text(normal_chat)
    assert not _is_chat_gate_bypass(normal_chat, [])
    assert wotb_stats.maybe_handle_auto_bind_confirmation(normal_chat, {'scene': 'group', 'group_id': '111840729', 'user_id': '534612161'}) is None

    for text in ['确认绑定', '确认绑定第1个', '绑定这个', '就这个', '是我的', '是我的账号']:
        assert wotb_stats._is_auto_bind_confirmation_text(text), text  # noqa: SLF001
        assert wotb_stats.is_identity_bypass_command_text(text), text
        assert _is_chat_gate_bypass(text, []), text

    for text in ['这是我的家', '群友都是我的家人', '这个就是我的家', '他是我的队友']:
        assert not wotb_stats._is_auto_bind_confirmation_text(text), text  # noqa: SLF001
        assert not wotb_stats.is_identity_bypass_command_text(text), text

    assert not wotb_stats._looks_like_query_selection('76')  # noqa: SLF001
    assert not wotb_stats._looks_like_clan_selection('76')  # noqa: SLF001
    assert not wotb_stats._looks_like_bind_selection('76')  # noqa: SLF001
    assert not wotb_stats._looks_like_bind_selection('第76个')  # noqa: SLF001
    assert not wotb_stats._looks_like_bind_selection('选76')  # noqa: SLF001
    assert not wotb_stats._looks_like_bind_selection('选择第76个')  # noqa: SLF001
    assert wotb_stats._looks_like_bind_selection('绑定第1个')  # noqa: SLF001
    assert wotb_stats._looks_like_bind_selection('确认绑定第1个')  # noqa: SLF001
    assert not wotb_stats._looks_like_bind_selection('第1个', allow_generic=True)  # noqa: SLF001
    assert wotb_stats._looks_like_bind_selection('选择第1个', allow_generic=True)  # noqa: SLF001

    assert wotb_stats.try_handle('76', {'scene': 'group', 'group_id': '111840729', 'user_id': '534612161'}) is None

    print('ok')


if __name__ == '__main__':
    main()
