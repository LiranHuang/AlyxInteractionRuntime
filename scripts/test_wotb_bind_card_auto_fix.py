#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'alyx_interaction_runtime'))

from plugins.wotb import binding as wotb_binding  # noqa: E402
from plugins.group_card_audit.runtime import parse_group_card  # noqa: E402


class FakeSnowluma:
    def __init__(self, card: str, nickname: str = 'QQ昵称', ok: bool = True) -> None:
        self.card = card
        self.nickname = nickname
        self.ok = ok
        self.set_calls: list[tuple[str, str, str]] = []

    def get_group_member_info(self, group_id: str, user_id: str, no_cache: bool = False) -> dict:
        return {'ok': True, 'body': {'data': {'card': self.card, 'nickname': self.nickname}}}

    def set_group_card(self, group_id: str, user_id: str, card: str) -> dict:
        self.set_calls.append((str(group_id), str(user_id), str(card)))
        return {'ok': self.ok}


def configure(fake: FakeSnowluma) -> list[tuple[str, dict]]:
    logs: list[tuple[str, dict]] = []
    wotb_binding.configure({
        'parse_group_card': parse_group_card,
        'get_snowluma_client': lambda: fake,
        '_log': lambda event, payload: logs.append((event, payload)),
    })
    return logs


def main() -> None:
    fake = FakeSnowluma('M团 旧名字')
    configure(fake)
    note = wotb_binding._maybe_fix_group_card_after_bind(  # noqa: SLF001
        {'group_id': '111840729', 'user_id': '10001'},
        '10001',
        {'user_id': '10001', 'nickname': 'NewGameID'},
        {'clan_info': {'clan_tag': 'HHC-M'}},
    )
    assert fake.set_calls == [('111840729', '10001', 'M团 NewGameID')]
    assert '已自动修改为：M团 NewGameID' in note

    fake = FakeSnowluma('M团 NewGameID')
    logs = configure(fake)
    note = wotb_binding._maybe_fix_group_card_after_bind(  # noqa: SLF001
        {'group_id': '111840729', 'user_id': '10001'},
        '10001',
        {'user_id': '10001', 'nickname': 'NewGameID'},
        {'clan_info': {'clan_tag': 'HHC-M'}},
    )
    assert note == ''
    assert fake.set_calls == []
    assert any(event == 'wotb_bind_card_fix_skipped' for event, _ in logs)

    fake = FakeSnowluma('M团 个性名 OldID')
    configure(fake)
    note = wotb_binding._maybe_fix_group_card_after_bind(  # noqa: SLF001
        {'group_id': '111840729', 'user_id': '10001'},
        '10001',
        {'user_id': '10001', 'nickname': 'NewGameID'},
        {'clan_info': {'clan_tag': 'HHC-M'}},
    )
    assert fake.set_calls == [('111840729', '10001', 'M团 个性名 NewGameID')]
    assert 'M团 个性名 NewGameID' in note

    fake = FakeSnowluma('没有分团 OldID')
    configure(fake)
    note = wotb_binding._maybe_fix_group_card_after_bind(  # noqa: SLF001
        {'group_id': '111840729', 'user_id': '10001'},
        '10001',
        {'user_id': '10001', 'nickname': 'NewGameID'},
        {'clan_info': {}},
    )
    assert fake.set_calls == []
    assert '缺少可确认的分团前缀' in note

    fake = FakeSnowluma('M团 OldID', ok=False)
    configure(fake)
    note = wotb_binding._maybe_fix_group_card_after_bind(  # noqa: SLF001
        {'group_id': '111840729', 'user_id': '10001'},
        '10001',
        {'user_id': '10001', 'nickname': 'NewGameID'},
        {'clan_info': {'clan_tag': 'HHC-M'}},
    )
    assert fake.set_calls == [('111840729', '10001', 'M团 NewGameID')]
    assert '自动修改失败' in note

    print('OK: WOTB bind-time group-card auto-fix verified')


if __name__ == '__main__':
    main()
