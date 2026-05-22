#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.skills.tank_stats import is_tank_stats_command


def main() -> None:
    assert is_tank_stats_command('查坦克 T-62A') is True
    assert is_tank_stats_command('坦克参数 Obj.140') is True
    assert is_tank_stats_command('对比坦克 T-62A 和 Obj.140') is True
    assert is_tank_stats_command('T-62A 和 Obj.140 参数对比') is True
    assert is_tank_stats_command('T-62A vs Obj.140 参数对比') is True

    news = (
        '@all WG《坦克世界闪击战：重制版》更新即将上线，所有玩家都可以在【预览周末】期间抢先体验！\n'
        '使用您的 WoT Blitz 账号登录，使用您自己的坦克、数据和配置进行游戏。'
    )
    assert is_tank_stats_command(news) is False
    assert is_tank_stats_command('这个坦克和配置都很吃性能') is False
    assert is_tank_stats_command('坦克世界更新和预览周末来了') is False

    print('OK: tank stats intent gate verified')


if __name__ == '__main__':
    main()
