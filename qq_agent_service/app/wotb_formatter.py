from __future__ import annotations

from typing import Any, Callable


def log_refactor_called(log: Callable[[str, dict[str, Any]], None]) -> None:
    log('wotb_refactor_module_called', {'module': 'formatter'})
    log('wotb_formatter_called', {'module': 'formatter'})


def candidate_lines(candidates: list[dict[str, Any]], *, region_label: Callable[[str], str], fmt_int: Callable[..., str], fmt_float: Callable[..., str]) -> list[str]:
    lines: list[str] = []
    for idx, item in enumerate(candidates[:5], 1):
        stats = item.get('statistics') or {}
        battles = stats.get('battles')
        winrate = stats.get('winrate')
        lines.append(
            f"{idx}. {item.get('nickname', '未知')} / {region_label(str(item.get('region', '') or item.get('server', '')))} / {fmt_int(battles, default='0')} 场 / {fmt_float(winrate, 1, '%', default='0.0%')}"
        )
    return lines


def query_candidate_reply(query: str, candidates: list[dict[str, Any]], *, region_label: Callable[[str], str], fmt_int: Callable[..., str], fmt_float: Callable[..., str]) -> str:
    lines = [f'找到多个 {query} 账号喵，请带服务器查询：']
    lines.extend(candidate_lines(candidates, region_label=region_label, fmt_int=fmt_int, fmt_float=fmt_float))
    lines.extend(['', '你可以这样问：'])
    seen: set[str] = set()
    for item in candidates[:5]:
        server = region_label(str(item.get('region', '') or item.get('server', '')))
        if server in seen:
            continue
        seen.add(server)
        lines.append(f'查战绩 {query} {server}')
    return '\n'.join(lines)[:1400]


def bind_candidate_reply(candidates: list[dict[str, Any]], *, region_label: Callable[[str], str], fmt_int: Callable[..., str], fmt_float: Callable[..., str]) -> str:
    return '\n'.join([
        '找到多个候选喵：',
        *candidate_lines(candidates, region_label=region_label, fmt_int=fmt_int, fmt_float=fmt_float),
        '',
        '请回复“绑定第1个”或“绑定 ASIA”继续喵。',
    ])[:1400]


def management_hints(profile: dict[str, Any], period_stats: dict[str, Any], clan_change_text: str, *, days_since: Callable[[Any], int | None], activity_status_from_days: Callable[[int | None], str]) -> list[str]:
    hints: list[str] = []
    days = days_since(profile.get('last_battle_time'))
    hints.append(activity_status_from_days(days))
    clan = profile.get('clan') or {}
    if not clan.get('tag'):
        hints.append('未加入军团')
    if '→' in clan_change_text:
        hints.append('军团发生变化')
    battles = ((profile.get('statistics') or {}).get('all') or {}).get('battles') or 0
    if int(battles or 0) < 500:
        hints.append('战绩数据过少，可能是小号/新号')
    recent30 = ((period_stats or {}).get('30d') or {}).get('battles')
    if recent30 is not None and recent30 < 30:
        hints.append('近期场次很少')
    if days is not None and days > 30:
        hints.append('最近 30 天未活跃')
    elif days is not None and days > 14:
        hints.append('最近 14 天未活跃')
    elif days is not None and days > 7:
        hints.append('最近 7 天未活跃')
    return hints[:5]


def format_profile_reply(bundle: dict[str, Any], *, clan_change_text: str = '军团变动：暂无历史记录', region_label: Callable[[str], str], fmt_int: Callable[..., str], fmt_float: Callable[..., str], fmt_date: Callable[[Any], str], role_display: Callable[[Any, Any], str]) -> str:
    profile = bundle.get('profile') or {}
    stats_all = ((profile.get('statistics') or {}).get('all') or {})
    stats_special = ((profile.get('statistics') or {}).get('special') or {})
    clan_info = bundle.get('clan_info') or {}
    recent = bundle.get('recent_activity') or {}
    profile_link = str(profile.get('blitzstars_url') or '').strip()
    if not profile_link:
        region = str(profile.get('region') or '').lower().strip()
        nickname = str(profile.get('nickname') or '').strip()
        if region and nickname:
            profile_link = f"https://www.blitzstars.com/player/{region}/{nickname}"
    has_clan = bool(clan_info.get('clan_tag') or clan_info.get('clan_name'))
    lines = [
        f"{profile.get('nickname', '未知')} / {region_label(str(profile.get('region', '')))}",
        f"场次：{fmt_int(stats_all.get('battles'))}",
        f"胜率：{fmt_float(stats_special.get('winrate'), 2, '%')}",
        f"场均伤害：{fmt_int(stats_special.get('dpb'))}",
        f"WN8: {fmt_int((profile.get('statistics') or {}).get('wn8'))}",
        f"最近战斗：{fmt_date(profile.get('last_battle_time'))}",
        '',
        '军团：',
        f"{(clan_info.get('clan_tag') or '暂无') + ' / ' + (clan_info.get('clan_name') or '暂无') if has_clan else '暂无'}",
        f"职位：{role_display(clan_info.get('role'), clan_info.get('role_raw')) if has_clan else '-'}",
        f"入团时间：{fmt_date(clan_info.get('joined_at')) if has_clan else '-'}",
        f"活跃状态：{recent.get('activity_status') or '暂无'}",
        '',
    ]
    src = str(bundle.get('_profile_source') or '')
    if src == 'frontend_network_merged':
        lines.append('数据来源：BlitzStars 前端实时渲染')
    elif src in {'frontend_network_merged_plus_api_fill', 'frontend_network_last_battle_plus_api_fill'}:
        lines.append('数据来源：BlitzStars 前端实时渲染 + API补全')
    elif src in {'frontend_dom', 'frontend_dom_relative_time'}:
        lines.append('数据来源：BlitzStars 前端实时渲染（页面文本）')
    elif src == 'blitzstars_current_api_fallback':
        lines.append('数据来源：BlitzStars API 实时查询')
    elif src == 'wg_account_info':
        lines.append('数据来源：WG 官方 API 实时查询')
    lines.append('详细战绩数据请回复：详细战绩')
    lines.append(f"链接：{profile_link or '暂无'}")
    return '\n'.join(lines)[:1400]


def format_player_detail_stats_reply(profile: dict[str, Any], detail_stats: dict[str, Any], *, region_label: Callable[[str], str], fmt_int: Callable[..., str], fmt_float: Callable[..., str], fmt_date: Callable[[Any], str]) -> str:
    p = profile if isinstance(profile, dict) else {}
    d = detail_stats if isinstance(detail_stats, dict) else {}
    overall = d.get('overall') if isinstance(d.get('overall'), dict) else {}
    periods = d.get('periods') if isinstance(d.get('periods'), dict) else {}
    top_tanks = d.get('top_tanks') if isinstance(d.get('top_tanks'), list) else []

    def _period_line(label: str, key: str) -> str:
        item = periods.get(key) if isinstance(periods.get(key), dict) else {}
        if not item or item.get('battles') in (None, 0):
            return f'{label}：场次 暂无 / 胜率 暂无 / 均伤 暂无'
        return (
            f"{label}：场次 {fmt_int(item.get('battles'), default='暂无')} / "
            f"胜率 {fmt_float(item.get('winrate'), 2, '%', default='暂无')} / "
            f"均伤 {fmt_int(item.get('avg_damage'), default='暂无')}"
        )

    lines = [
        f"{p.get('nickname', '未知')} / {region_label(str(p.get('region', '') or ''))} 详细战绩",
        '',
        '总览：',
        f"场次：{fmt_int(overall.get('battles'), default='暂无')}",
        f"胜率：{fmt_float(overall.get('winrate'), 2, '%', default='暂无')}",
        f"均伤：{fmt_int(overall.get('avg_damage'), default='暂无')}",
        f"WN8：{fmt_int(overall.get('wn8'), default='暂无')}",
        f"最近战斗：{fmt_date(overall.get('last_battle'))}",
        '',
        '近期变化：',
        _period_line('近30天', '30d'),
        _period_line('近60天', '60d'),
        _period_line('近90天', '90d'),
        '',
        'Top Tanks：',
    ]
    if top_tanks:
        for idx, t in enumerate(top_tanks[:5], 1):
            lines.append(
                f"{idx}. {t.get('name') or '未知'}：场次 {fmt_int(t.get('battles'), default='暂无')} / 胜率 {fmt_float(t.get('winrate'), 1, '%', default='暂无')} / 均伤 {fmt_int(t.get('avg_damage'), default='暂无')}"
            )
    else:
        lines.append('暂无可用数据')
    return '\n'.join(lines)[:1400]


def format_wotb_bind_success_reply(target_user_display: str, card_display: str, profile: dict[str, Any], binding: dict[str, Any], bundle: dict[str, Any] | None = None, *, region_label: Callable[[str], str], fmt_int: Callable[..., str], fmt_float: Callable[..., str], fmt_date: Callable[[Any], str], log: Callable[[str, dict[str, Any]], None]) -> str:
    bundle = bundle or {}
    p = profile if isinstance(profile, dict) else {}
    stats = (p.get('statistics') or {}) if isinstance(p.get('statistics'), dict) else {}
    stats_all = (stats.get('all') or {}) if isinstance(stats.get('all'), dict) else {}
    stats_special = (stats.get('special') or {}) if isinstance(stats.get('special'), dict) else {}
    clan = (bundle.get('clan_info') or p.get('clan') or binding.get('clan') or {})
    clan_tag = str((clan.get('clan_tag') or clan.get('tag') or '')).strip() or '暂未获取到'
    nickname = str(p.get('nickname') or binding.get('nickname') or '暂未获取到')
    region = region_label(str(p.get('region') or binding.get('region') or ''))
    battles = fmt_int(stats_all.get('battles'), default='暂未获取到')
    winrate = fmt_float(stats_special.get('winrate'), 2, '%', default='暂未获取到')
    avg_damage = fmt_int(stats_special.get('dpb'), default='暂未获取到')
    wn8 = fmt_int(stats.get('wn8'), default='暂未获取到')
    last_battle = fmt_date(p.get('last_battle_time')) if p else ''
    lines = [
        f'@{target_user_display} 绑定成功喵！',
        '',
        f'名片识别：{card_display or "暂未获取到"}',
        f'绑定账号：{nickname} / {region}',
        f'所属军团：{clan_tag if clan_tag != "暂未获取到" else ""}',
        f'场次：{battles}',
        f'胜率：{winrate}',
        f'平均伤害：{avg_damage}',
        f'WN8：{wn8}',
        f'最近游戏：{last_battle if last_battle != "暂无" else ""}',
    ]
    if not p:
        lines.extend(['战绩摘要：暂时查不到，稍后可发送“我的战绩”刷新。'])
    lines.extend(['', '发送 “help” 或 “帮助” 可以查看可用功能喵。'])
    log('wotb_bind_reply_formatted', {'user_id': str(binding.get('user_id') or ''), 'nickname': nickname, 'server': str(p.get('region') or binding.get('region') or ''), 'clan_tag': clan_tag if clan_tag != '暂未获取到' else '', 'detected_role': 'unknown', 'auto_granted_role': None})
    return '\n'.join(lines)[:500]


def fmt_compare_last_battle(ts: Any, *, fmt_date: Callable[[Any], str]) -> str:
    return fmt_date(ts)


def format_compare_base(context_data: dict[str, Any], *, fmt_int: Callable[..., str], fmt_float: Callable[..., str], format_period_line: Callable[[str, dict[str, Any] | None], str], fmt_date: Callable[[Any], str]) -> str:
    a = context_data.get('player_a') or {}
    b = context_data.get('player_b') or {}
    a_tanks = ', '.join(str(x.get('tank_name') or '未知') for x in list(a.get('top_tanks', []) or [])[:3]) or '暂无'
    b_tanks = ', '.join(str(x.get('tank_name') or '未知') for x in list(b.get('top_tanks', []) or [])[:3]) or '暂无'
    lines = [
        f"{a.get('nickname', '未知')} vs {b.get('nickname', '未知')}",
        '',
        '基础对比：',
        f"- 场次：{fmt_int(a.get('battles'))} vs {fmt_int(b.get('battles'))}",
        f"- 胜率：{fmt_float(a.get('winrate'), 2, '%')} vs {fmt_float(b.get('winrate'), 2, '%')}",
        f"- 平均伤害：{fmt_int(a.get('avg_damage'))} vs {fmt_int(b.get('avg_damage'))}",
        f"- WN8：{fmt_int(a.get('wn8_or_winrate8'))} vs {fmt_int(b.get('wn8_or_winrate8'))}",
        f"- 平均经验：{fmt_int(a.get('avg_xp'))} vs {fmt_int(b.get('avg_xp'))}",
        f"- 生存率：{fmt_float(a.get('survival_rate'), 1, '%')} vs {fmt_float(b.get('survival_rate'), 1, '%')}",
        f"- 最近游戏：{fmt_compare_last_battle(a.get('last_battle_time'), fmt_date=fmt_date)} vs {fmt_compare_last_battle(b.get('last_battle_time'), fmt_date=fmt_date)}",
        f"- 军团：{(a.get('clan') or {}).get('tag') or '暂无'} vs {(b.get('clan') or {}).get('tag') or '暂无'}",
        f"- 30 DAYS CHANGE：{format_period_line('A', (a.get('period_stats') or {}).get('30d')).replace('A: ', '')} vs {format_period_line('B', (b.get('period_stats') or {}).get('30d')).replace('B: ', '')}",
        f"- TOP TANKS：{a_tanks} vs {b_tanks}",
    ]
    return '\n'.join(lines)[:800]


def format_compare_diff_line(label: str, value: Any, *, suffix: str = '', digits: int = 1, reverse_activity: bool = False) -> str:
    if value is None:
        return f'{label}：该项数据缺失'
    try:
        number = float(value)
    except Exception:
        return f'{label}：该项数据缺失'
    if abs(number) < 1e-9:
        return f'{label}：双方接近'
    direction = 'A 高' if number > 0 else 'B 高'
    if reverse_activity:
        direction = 'A 更新' if number < 0 else 'B 更新'
    formatted = f'{abs(number):.{digits}f}{suffix}' if digits else f'{int(round(abs(number)))}{suffix}'
    return f'{label}：{direction} {formatted}'


def format_named_compare_diff_line(label: str, value: Any, left_name: str, right_name: str, *, suffix: str = '', digits: int = 1, reverse_activity: bool = False) -> str:
    if value is None:
        return f'{label}：该项数据缺失'
    try:
        number = float(value)
    except Exception:
        return f'{label}：该项数据缺失'
    if abs(number) < 1e-9:
        return f'{label}：{left_name} 和 {right_name} 接近'
    if reverse_activity:
        winner = left_name if number < 0 else right_name
    else:
        winner = left_name if number > 0 else right_name
    formatted = f'{abs(number):.{digits}f}{suffix}' if digits else f'{int(round(abs(number)))}{suffix}'
    return f'{label}：{winner} 更高 {formatted}' if not reverse_activity else f'{label}：{winner} 更新 {formatted}'


def compare_context_text(context_data: dict[str, Any], *, region_label: Callable[[str], str], fmt_int: Callable[..., str], fmt_float: Callable[..., str], fmt_date: Callable[[Any], str], format_period_line: Callable[[str, dict[str, Any] | None], str]) -> str:
    a = context_data.get('player_a') or {}
    b = context_data.get('player_b') or {}
    diff = context_data.get('diff') or {}
    a_name = str(a.get('nickname', '未知') or '未知')
    b_name = str(b.get('nickname', '未知') or '未知')
    lines = [
        f"{a_name} / {region_label(str(a.get('server', '') or ''))}",
        f"场次：{fmt_int(a.get('battles'))}",
        f"胜率：{fmt_float(a.get('winrate'), 2, '%')}",
        f"平均伤害：{fmt_int(a.get('avg_damage'))}",
        f"WN8：{fmt_int(a.get('wn8_or_winrate8'))}",
        f"平均经验：{fmt_int(a.get('avg_xp'))}",
        f"生存率：{fmt_float(a.get('survival_rate'), 1, '%')}",
        f"最近游戏：{fmt_compare_last_battle(a.get('last_battle_time'), fmt_date=fmt_date)}",
        f"30 DAYS CHANGE：{format_period_line('30 DAYS CHANGE', (a.get('period_stats') or {}).get('30d'))}",
        f"军团：{(a.get('clan') or {}).get('tag') or '暂无'} / {(a.get('clan') or {}).get('name') or '暂无'}",
        f"Top Tanks：{', '.join(str(x.get('tank_name') or '未知') for x in list(a.get('top_tanks', []) or [])[:3]) or '暂无'}",
        '',
        f"{b_name} / {region_label(str(b.get('server', '') or ''))}",
        f"场次：{fmt_int(b.get('battles'))}",
        f"胜率：{fmt_float(b.get('winrate'), 2, '%')}",
        f"平均伤害：{fmt_int(b.get('avg_damage'))}",
        f"WN8：{fmt_int(b.get('wn8_or_winrate8'))}",
        f"平均经验：{fmt_int(b.get('avg_xp'))}",
        f"生存率：{fmt_float(b.get('survival_rate'), 1, '%')}",
        f"最近游戏：{fmt_compare_last_battle(b.get('last_battle_time'), fmt_date=fmt_date)}",
        f"30 DAYS CHANGE：{format_period_line('30 DAYS CHANGE', (b.get('period_stats') or {}).get('30d'))}",
        f"军团：{(b.get('clan') or {}).get('tag') or '暂无'} / {(b.get('clan') or {}).get('name') or '暂无'}",
        f"Top Tanks：{', '.join(str(x.get('tank_name') or '未知') for x in list(b.get('top_tanks', []) or [])[:3]) or '暂无'}",
        '',
        '差异：',
        format_named_compare_diff_line('胜率', diff.get('winrate_diff'), a_name, b_name, suffix='%', digits=1),
        format_named_compare_diff_line('场均伤害', diff.get('avg_damage_diff'), a_name, b_name, digits=0),
        format_named_compare_diff_line('场次', diff.get('battles_diff'), a_name, b_name, digits=0),
        format_named_compare_diff_line('WN8', diff.get('wn8_diff'), a_name, b_name, digits=0),
        format_named_compare_diff_line('最近活跃', diff.get('activity_diff_days'), a_name, b_name, suffix=' 天', digits=0, reverse_activity=True),
    ]
    return '\n'.join(lines)


def clan_candidate_lines(candidates: list[dict[str, Any]], *, region_label: Callable[[str], str], fmt_int: Callable[..., str]) -> list[str]:
    lines: list[str] = []
    for idx, item in enumerate(candidates[:5], 1):
        lines.append(f"{idx}. {item.get('tag') or '暂无'} / {region_label(str(item.get('server') or item.get('region') or ''))} / {item.get('name') or '暂未获取到'} / {fmt_int(item.get('members_count'), default='暂未获取到')}人")
    return lines


def clan_candidate_reply(query: str, candidates: list[dict[str, Any]], *, region_label: Callable[[str], str], fmt_int: Callable[..., str]) -> str:
    lines = ['找到多个可能军团喵，请指定服务器或编号：']
    lines.extend(clan_candidate_lines(candidates, region_label=region_label, fmt_int=fmt_int))
    lines.extend(['', '你可以这样查：', f'查军团 {query} ASIA', '查军团第1个'])
    return '\n'.join(lines)


def format_clan_reply(profile: dict[str, Any], members: list[dict[str, Any]], *, include_members: bool = False, region_label: Callable[[str], str], fmt_int: Callable[..., str], fmt_float: Callable[..., str], safe_int: Callable[[Any], int | None], build_clan_30d_stats: Callable[[list[dict[str, Any]]], list[dict[str, Any]]], log: Callable[[str, dict[str, Any]], None]) -> str:
    server = region_label(str(profile.get('server') or ''))
    tag = str(profile.get('tag') or '')
    name = str(profile.get('name') or '')
    member_count = fmt_int(profile.get('member_count') or profile.get('members_count'), default='')
    member_count_int = safe_int(profile.get('member_count') or profile.get('members_count')) or 0
    capacity = '50'
    link = str(profile.get('blitzstars_url') or (f"https://www.blitzstars.com/clan/{str(profile.get('server') or '').lower()}/{tag}" if profile.get('server') and profile.get('tag') else ''))
    motto = str(profile.get('motto') or '')
    leader = ((profile.get('leader') or {}).get('nickname') if isinstance(profile.get('leader'), dict) else None) or ''
    deputies = profile.get('deputies') if isinstance(profile.get('deputies'), list) else []
    deputy_names = '、'.join([str(x.get('nickname') or '') for x in deputies if isinstance(x, dict) and str(x.get('nickname') or '').strip()][:5])

    stats_30d = build_clan_30d_stats(members)
    lines = [f'{tag} / {server}']
    if name:
        lines.append(f'名称：{name}')
    if motto:
        lines.append(f'标语：{motto}')
    lines.append('')
    lines.append(f'成员：{member_count} / {capacity}')
    clan_top = profile.get('clan_top_stats') if isinstance(profile.get('clan_top_stats'), dict) else {}
    battles_v = clan_top.get('battles') if clan_top.get('battles') is not None else None
    winrate_v = clan_top.get('winrate') if clan_top.get('winrate') is not None else None
    avg_damage_v = clan_top.get('avg_damage') if clan_top.get('avg_damage') is not None else None

    avg_battles_v = None
    if battles_v is not None and member_count_int > 0:
        try:
            avg_battles_v = float(battles_v) / float(member_count_int)
        except Exception:
            avg_battles_v = None
    lines.append(f"平均场次：{fmt_int(avg_battles_v, default='暂无')}")
    lines.append(f"平均胜率：{fmt_float(winrate_v, 2, '%', default='暂无')}")
    lines.append(f"场均伤害：{fmt_int(avg_damage_v, default='暂无')}")
    lines.append('')
    lines.append(f'团长：{leader}')
    lines.append(f'团副：{deputy_names}')
    if link:
        lines.append('')
        lines.append(f'链接：{link}')
    if include_members:
        lines.append('')
        lines.append(f'{tag} / {server} 近30天成员统计')
        if stats_30d:
            for i, m in enumerate(stats_30d[:10], 1):
                lines.append(
                    f"{i}. {m.get('nickname') or '未知'}：场次 {fmt_int(m.get('battles_30d'), default='0')} / 胜率 {fmt_float(m.get('winrate_30d'), 1, '%', default='0.0%')} / 均伤 {fmt_int(m.get('avg_damage_30d'), default='0')}"
                )
        else:
            lines.append('暂无可用数据')
    log('wotb_clan_output_localized', {'tag': tag, 'server': str(profile.get('server') or ''), 'has_motto': bool(motto), 'leader_found': bool(leader), 'deputy_count': len([x for x in deputy_names.split('、') if x]), 'member_30d_count': len(stats_30d)})
    return '\n'.join(lines)[:700]
