#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qq_agent_service'))

from qq_agent_service.skills import ironblood_farm as farm  # noqa: E402
from qq_agent_service.skills.farm_render import render_farm_inventory_template  # noqa: E402


def main() -> None:
    item = {
        'id': 'c1',
        'npc': '港区夜班',
        'line': '港区夜班申请高热量夜宵，理由非常充分。',
        'req': {'丰收餐包': 3, '蓝晶鲑排': 1},
        'farm_coins': 80,
        'done': False,
    }
    rows = farm._commission_template_rows('layout-test-user', {}, [item], 'c1')  # noqa: SLF001
    assert len(rows) == 1
    row = rows[0]
    assert row['price'].startswith('农场币 ')
    assert row['owned'] == '', 'commission task text must not be rendered in the owned/reward lane'
    assert '港区夜班申请高热量夜宵' in row['desc']
    assert '需求：丰收餐包×3 + 蓝晶鲑排×1' in row['desc']
    path = render_farm_inventory_template('今日委托板｜NPC', rows, subtitle='layout regression', footer='接委托 <编号>', columns=1)
    assert path and Path(path).exists(), path
    print(path)


if __name__ == '__main__':
    main()
