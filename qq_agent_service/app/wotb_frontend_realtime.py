from __future__ import annotations

import contextlib
import json
import re
import threading
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import quote

_PW_LOCK = threading.Lock()
_PW = None
_BROWSER = None


def _get_browser(logf: Callable[[str, dict[str, Any]], None]):
    global _PW, _BROWSER
    with _PW_LOCK:
        if _PW is None:
            from playwright.sync_api import sync_playwright  # type: ignore
            _PW = sync_playwright().start()
        if _BROWSER is None:
            _BROWSER = _PW.chromium.launch(headless=True)
            logf('wotb_frontend_browser_pool_initialized', {'ok': True})
        else:
            logf('wotb_frontend_browser_reused', {'ok': True})
        return _BROWSER


def _safe_int(value: Any) -> int | None:
    try:
        return int(float(value))
    except Exception:
        return None


def _safe_float(value: Any) -> float | None:
    try:
        return float(value)
    except Exception:
        return None


def _fmt_date(ts: Any) -> str:
    try:
        return datetime.fromtimestamp(float(ts), timezone.utc).date().isoformat()
    except Exception:
        return ''


def _extract_profile_like(obj: Any) -> dict[str, Any] | None:
    if not isinstance(obj, dict):
        return None
    stats = obj.get('statistics') if isinstance(obj.get('statistics'), dict) else {}
    all_stats = stats.get('all') if isinstance(stats.get('all'), dict) else {}
    special = stats.get('special') if isinstance(stats.get('special'), dict) else {}
    clan = obj.get('clan') if isinstance(obj.get('clan'), dict) else {}

    battles = _safe_int(all_stats.get('battles') or obj.get('battles'))
    winrate = _safe_float(special.get('winrate') or obj.get('winrate'))
    avg_damage = _safe_float(special.get('dpb') or obj.get('avg_damage') or obj.get('average_damage'))
    wn8 = _safe_float(stats.get('wn8') or obj.get('wn8'))
    last_battle_time = _safe_int(obj.get('last_battle_time') or obj.get('lastBattle') or obj.get('last_battle'))

    if all(v is None for v in [battles, winrate, avg_damage, wn8, last_battle_time]):
        return None

    return {
        'account_id': _safe_int(obj.get('_id') or obj.get('account_id') or obj.get('id')),
        'nickname': str(obj.get('nickname') or obj.get('name') or '').strip(),
        'region': str(obj.get('region') or '').strip().lower(),
        'statistics': {
            'all': {'battles': battles},
            'special': {'winrate': winrate, 'dpb': avg_damage},
            'wn8': wn8,
        },
        'last_battle_time': last_battle_time,
        'clan': {
            'tag': str(clan.get('tag') or obj.get('clan_tag') or '').strip(),
            'name': str(clan.get('name') or obj.get('clan_name') or '').strip(),
            'role': str(clan.get('role') or obj.get('clan_role') or '').strip(),
            'joined_at': _safe_int(clan.get('joined_at') or obj.get('joined_at')),
        },
        'period30d': obj.get('period30d') if isinstance(obj.get('period30d'), dict) else None,
        'period60d': obj.get('period60d') if isinstance(obj.get('period60d'), dict) else None,
        'period90d': obj.get('period90d') if isinstance(obj.get('period90d'), dict) else None,
        'top_tanks': obj.get('top_tanks') if isinstance(obj.get('top_tanks'), list) else None,
        'tank_stats_hint': isinstance(obj.get('tank_stats'), (dict, list)) or isinstance(obj.get('tanks'), (dict, list)),
    }


def _walk_json_candidates(obj: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if isinstance(obj, dict):
        cand = _extract_profile_like(obj)
        if cand:
            out.append(cand)
        for v in obj.values():
            out.extend(_walk_json_candidates(v))
    elif isinstance(obj, list):
        for v in obj:
            out.extend(_walk_json_candidates(v))
    return out


def _candidate_summary(c: dict[str, Any], expected_account_id: int | None, expected_nickname: str) -> dict[str, Any]:
    stats = (c.get('statistics') or {}) if isinstance(c.get('statistics'), dict) else {}
    all_stats = (stats.get('all') or {}) if isinstance(stats.get('all'), dict) else {}
    sp = (stats.get('special') or {}) if isinstance(stats.get('special'), dict) else {}
    clan = (c.get('clan') or {}) if isinstance(c.get('clan'), dict) else {}
    account = _safe_int(c.get('account_id'))
    nick = str(c.get('nickname') or '').strip().lower()
    exp_n = str(expected_nickname or '').strip().lower()
    has_periods = any(isinstance(c.get(k), dict) and len(c.get(k) or {}) > 0 for k in ('period30d', 'period60d', 'period90d'))
    has_top_tanks = isinstance(c.get('top_tanks'), list) and len(c.get('top_tanks') or []) > 0
    has = {
        'has_account_id': account is not None,
        'has_nickname': bool(nick),
        'has_battles': _safe_int(all_stats.get('battles')) is not None,
        'has_winrate': _safe_float(sp.get('winrate')) is not None,
        'has_avg_damage': _safe_float(sp.get('dpb')) is not None,
        'has_wn8': _safe_float(stats.get('wn8')) is not None,
        'has_last_battle': _safe_int(c.get('last_battle_time')) is not None,
        'has_clan': bool(clan.get('tag') or clan.get('name')),
        'has_tank_stats': bool(c.get('tank_stats_hint') or has_top_tanks),
    }
    score = 0
    if expected_account_id and account == expected_account_id:
        score += 5
    elif expected_account_id and account and account != expected_account_id:
        score -= 100
    if exp_n and nick and (nick == exp_n):
        score += 5
    elif exp_n and nick and exp_n not in nick and nick not in exp_n:
        score -= 3
    score += 4 if has['has_battles'] else 0
    score += 4 if has['has_winrate'] else 0
    score += 4 if has['has_avg_damage'] else 0
    score += 4 if has['has_wn8'] else 0
    score += 5 if has['has_last_battle'] else 0
    score += 4 if bool(clan.get('tag') or clan.get('name')) else 0
    score += 3 if bool(clan.get('role')) else 0
    score += 3 if _safe_int(clan.get('joined_at')) is not None else 0
    score += 3 if has_periods else 0
    score += 3 if has_top_tanks else 0
    return {'score': score, **has}


def merge_frontend_network_candidates(candidates: list[dict[str, Any]], expected_account_id: int | None, expected_nickname: str, *, log: Callable[[str, dict[str, Any]], None]) -> tuple[dict[str, Any], dict[str, str], list[dict[str, Any]], dict[str, Any]]:
    log('wotb_frontend_network_merge_started', {'candidate_count': len(candidates), 'expected_account_id': expected_account_id, 'expected_nickname': expected_nickname})
    ranked: list[dict[str, Any]] = []
    for c in candidates:
        s = _candidate_summary(c, expected_account_id, expected_nickname)
        acc = _safe_int(c.get('account_id'))
        nick = str(c.get('nickname') or '').strip().lower()
        exp_n = str(expected_nickname or '').strip().lower()
        if expected_account_id and acc and acc != expected_account_id:
            continue
        if exp_n and nick and exp_n not in nick and nick not in exp_n:
            # 明显不匹配，直接丢弃
            continue
        row = {'url': str(c.get('_url') or ''), 'score': s['score'], 'candidate': c, 'summary': s}
        ranked.append(row)
        log('wotb_frontend_network_candidate_summary', {'url': row['url'][:220], **s, 'candidate_score': s['score']})
    ranked.sort(key=lambda x: x['score'], reverse=True)
    log('wotb_frontend_network_candidates_ranked', {'ranked': [{'url': r['url'][:220], 'score': r['score']} for r in ranked[:12]]})

    merged = {'account_id': None, 'nickname': '', 'region': '', 'battles': None, 'winrate': None, 'avg_damage': None, 'wn8': None, 'last_battle': '', 'last_battle_ts': None, 'clan_tag': '', 'clan_name': '', 'clan_role': '', 'joined_at': None, 'activity_status': ''}
    details = {'period_stats': {'30d': None, '60d': None, '90d': None}, 'top_tanks': []}
    field_sources: dict[str, str] = {}
    conflicts: list[dict[str, Any]] = []
    fields = [
        ('battles', lambda c: ((c.get('statistics') or {}).get('all') or {}).get('battles')),
        ('winrate', lambda c: ((c.get('statistics') or {}).get('special') or {}).get('winrate')),
        ('avg_damage', lambda c: ((c.get('statistics') or {}).get('special') or {}).get('dpb')),
        ('wn8', lambda c: (c.get('statistics') or {}).get('wn8')),
        ('clan_tag', lambda c: ((c.get('clan') or {}).get('tag'))),
        ('clan_name', lambda c: ((c.get('clan') or {}).get('name'))),
        ('clan_role', lambda c: ((c.get('clan') or {}).get('role'))),
        ('joined_at', lambda c: ((c.get('clan') or {}).get('joined_at'))),
    ]
    for r in ranked:
        c = r['candidate']
        if merged.get('account_id') in (None, '', 0) and _safe_int(c.get('account_id')) is not None:
            merged['account_id'] = _safe_int(c.get('account_id'))
            field_sources['account_id'] = f"frontend_network:{r['url']}"
        if not merged.get('nickname') and str(c.get('nickname') or '').strip():
            merged['nickname'] = str(c.get('nickname') or '').strip()
            field_sources['nickname'] = f"frontend_network:{r['url']}"
        if not merged.get('region') and str(c.get('region') or '').strip():
            merged['region'] = str(c.get('region') or '').strip().lower()
            field_sources['region'] = f"frontend_network:{r['url']}"
        for f, getter in fields:
            v = getter(c)
            if v in (None, '', [], {}):
                continue
            if merged.get(f) in (None, '', [], {}):
                merged[f] = v
                field_sources[f if f != 'last_battle_ts' else 'last_battle'] = f"frontend_network:{r['url']}"
                log('wotb_frontend_network_field_filled', {'field': f, 'source': r['url'][:220], 'score': r['score']})
            elif merged.get(f) != v:
                conflicts.append({'field': f, 'existing': merged.get(f), 'incoming': v, 'existing_source': field_sources.get(f if f != 'last_battle_ts' else 'last_battle', ''), 'incoming_source': r['url'][:220]})
                log('wotb_frontend_network_field_conflict', conflicts[-1])

        # detail candidates
        for key in ('30d', '60d', '90d'):
            src_key = {'30d': 'period30d', '60d': 'period60d', '90d': 'period90d'}[key]
            pv = c.get(src_key)
            if details['period_stats'].get(key) in (None, {}, []) and isinstance(pv, dict) and pv:
                details['period_stats'][key] = pv
                field_sources[f'periods.{key}'] = f"frontend_network:{r['url']}"
                log('wotb_detail_period_candidate_selected', {'period': key, 'source': r['url'][:220], 'score': r['score']})
        if not details['top_tanks'] and isinstance(c.get('top_tanks'), list) and c.get('top_tanks'):
            details['top_tanks'] = list(c.get('top_tanks') or [])[:8]
            field_sources['top_tanks'] = f"frontend_network:{r['url']}"
            log('wotb_detail_top_tanks_candidate_selected', {'source': r['url'][:220], 'score': r['score'], 'count': len(details['top_tanks'])})

    # last_battle 单独处理：在 frontend 候选中优先最新时间
    best_last_ts = None
    best_last_url = ''
    for r in ranked:
        ts = _safe_int(r['candidate'].get('last_battle_time'))
        if ts is None:
            continue
        if best_last_ts is None or ts > best_last_ts:
            best_last_ts = ts
            best_last_url = r['url']
    if best_last_ts is not None:
        merged['last_battle_ts'] = best_last_ts
        field_sources['last_battle'] = f'frontend_network:{best_last_url}'
        log('wotb_frontend_network_field_filled', {'field': 'last_battle_ts', 'source': best_last_url[:220], 'strategy': 'max_frontend_timestamp'})

    merged['last_battle'] = _fmt_date(merged.get('last_battle_ts')) if merged.get('last_battle_ts') else ''
    log('wotb_frontend_network_merge_success', {'filled_fields': [k for k, v in merged.items() if v not in (None, '', [], {})], 'field_sources': field_sources, 'conflicts_count': len(conflicts)})
    return merged, field_sources, conflicts, details


def fetch_player_profile_frontend(
    nickname: str | None = None,
    account_id: int | str | None = None,
    server: str = 'asia',
    timeout_ms: int = 12000,
    *,
    log: Callable[[str, dict[str, Any]], None] | None = None,
    allow_dom: bool = True,
) -> dict[str, Any]:
    logf = log or (lambda *_: None)
    now = datetime.now(timezone.utc).isoformat()
    nick = str(nickname or '').strip()
    sid = str(server or 'asia').strip().lower()
    url = f'https://www.blitzstars.com/player/{sid}/{quote(nick)}'
    logf('wotb_frontend_fetch_started', {'server': sid, 'nickname': nick, 'account_id': str(account_id or ''), 'url': url, 'timeout_ms': timeout_ms})

    network_candidates: list[dict[str, Any]] = []
    network_seen = 0
    allowed = re.compile(r'/api/(top/player|accounts|account|playerstats|players|stats|tanks|session|performance)|account/info|clan', re.I)
    blocked = re.compile(r'analytics|doubleclick|google|supporter|payment|font|\.css$|\.png$|\.jpg$|\.jpeg$|\.webp$|\.gif$', re.I)

    with contextlib.suppress(Exception):
            browser = _get_browser(logf)
            context = browser.new_context()
            page = context.new_page()
            with contextlib.suppress(Exception):
                page.route('**/*', lambda route: (logf('wotb_frontend_resource_blocked', {'url': str(route.request.url)[:220]}), route.abort())[1] if route.request.resource_type in {'image', 'font', 'media'} else route.continue_())

            def on_response(resp):
                nonlocal network_seen
                rurl = str(resp.url or '')
                ctype = str((resp.headers or {}).get('content-type') or '').lower()
                if blocked.search(rurl):
                    logf('wotb_frontend_network_candidate_discarded', {'url': rurl[:220], 'reason': 'blocked_pattern'})
                    return
                if not allowed.search(rurl):
                    logf('wotb_frontend_network_candidate_discarded', {'url': rurl[:220], 'reason': 'not_whitelisted'})
                    return
                if 'json' not in ctype and not re.search(r'profile|player|stats|account', rurl, re.I):
                    return
                network_seen += 1
                logf('wotb_frontend_network_response_seen', {'url': rurl[:220], 'content_type': ctype[:80]})
                with contextlib.suppress(Exception):
                    data = resp.json()
                    cands = _walk_json_candidates(data)
                    if cands:
                        for c in cands:
                            c['_url'] = rurl
                        network_candidates.extend(cands)
                        if len(network_candidates) >= 30:
                            del network_candidates[30:]
                            logf('wotb_frontend_network_capture_limit_reached', {'limit': 30})
                        logf('wotb_frontend_network_json_candidate', {'url': rurl[:220], 'candidate_count': len(cands), 'keys': list((data or {}).keys())[:20] if isinstance(data, dict) else []})

            page.on('response', on_response)
            page.goto(url, wait_until='domcontentloaded', timeout=timeout_ms)
            with contextlib.suppress(Exception):
                page.wait_for_load_state('networkidle', timeout=min(timeout_ms, 2500))
            page.wait_for_timeout(500)

            if network_candidates:
                merged, field_sources, _, details = merge_frontend_network_candidates(network_candidates, _safe_int(account_id), nick, log=logf)
                if merged.get('last_battle_ts') and (details.get('period_stats') or {}).get('30d') and details.get('top_tanks'):
                    logf('wotb_frontend_early_stop_complete', {'url': url})
                with contextlib.suppress(Exception):
                    context.close()
                logf('wotb_frontend_network_profile_selected', {'url': url, 'network_json_found': True, 'network_candidates': len(network_candidates)})
                logf('wotb_detail_frontend_candidates_found', {
                    'url': url,
                    'frontend_network_candidates_count': len(network_candidates),
                    'period_candidates_found': bool((details.get('period_stats') or {}).get('30d') or (details.get('period_stats') or {}).get('60d') or (details.get('period_stats') or {}).get('90d')),
                    'top_tanks_candidates_found': bool(details.get('top_tanks')),
                })
                return {
                    'ok': True,
                    'source': 'frontend_network_merged',
                    'fetched_at': now,
                    'account_id': str(account_id or ''),
                    'nickname': str(nick),
                    'profile': {
                        **merged,
                    },
                    'details': details,
                    'field_sources': field_sources,
                    'debug': {'page_url': url, 'network_json_found': True, 'dom_parse_used': False, 'network_seen': network_seen},
                }

            # DOM fallback
            if not allow_dom:
                with contextlib.suppress(Exception):
                    context.close()
                return {'ok': False, 'source': '', 'fetched_at': now, 'account_id': str(account_id or ''), 'nickname': nick, 'profile': {}, 'field_sources': {}, 'debug': {'page_url': url, 'network_json_found': bool(network_candidates), 'dom_parse_used': False, 'network_seen': network_seen}}
            logf('wotb_frontend_dom_parse_started', {'url': url, 'network_json_found': False, 'network_seen': network_seen})
            text = page.inner_text('body')
            battles_m = re.search(r'BATTLES\s+([\d,]+)', text, re.I)
            winrate_m = re.search(r'WINRATE\s+([\d.]+)%', text, re.I)
            dmg_m = re.search(r'AVG DAMAGE\s+([\d,]+)', text, re.I)
            wn8_m = re.search(r'WN8[^\d]{0,8}([\d,]+)', text, re.I)
            last_m = re.search(r'Last battle\s+([^\n]+)', text, re.I)
            clan_m = re.search(r'\[([A-Za-z0-9_\-]{2,12})\]', text)
            nick_m = re.search(r'\n([A-Za-z0-9_\-]{3,40})\[[A-Za-z0-9_\-]{2,12}\]', text)
            with contextlib.suppress(Exception):
                context.close()

            if any([battles_m, winrate_m, dmg_m, wn8_m, last_m]):
                last_txt = (last_m.group(1).strip() if last_m else '')
                last_date = ''
                rel = re.search(r'(\d+)\s*([mhdw])\s*ago', last_txt, re.I)
                if rel:
                    n = int(rel.group(1)); u = rel.group(2).lower()
                    delta_days = 0 if u in ('m', 'h') else (n if u == 'd' else n * 7)
                    dt = datetime.now(timezone.utc)
                    last_date = (dt.date()).isoformat() if delta_days == 0 else (dt.date().fromordinal(dt.date().toordinal() - delta_days)).isoformat()
                    logf('wotb_frontend_dom_relative_time_parsed', {'raw': last_txt, 'parsed_date': last_date})
                logf('wotb_frontend_dom_parse_success', {'url': url, 'last_battle_raw': last_txt})
                return {
                    'ok': True,
                    'source': 'frontend_dom',
                    'fetched_at': now,
                    'account_id': str(account_id or ''),
                    'nickname': str((nick_m.group(1).strip() if nick_m else nick) or nick),
                    'profile': {
                        'battles': _safe_int((battles_m.group(1).replace(',', '') if battles_m else None)),
                        'winrate': _safe_float((winrate_m.group(1) if winrate_m else None)),
                        'avg_damage': _safe_int((dmg_m.group(1).replace(',', '') if dmg_m else None)),
                        'wn8': _safe_int((wn8_m.group(1).replace(',', '') if wn8_m else None)),
                        'last_battle': last_date,
                        'last_battle_ts': None,
                        'clan_tag': (clan_m.group(1).strip() if clan_m else ''),
                        'clan_name': '',
                        'clan_role': '',
                        'joined_at': None,
                        'activity_status': '',
                    },
                    'field_sources': {
                        'battles': 'frontend_dom',
                        'winrate': 'frontend_dom',
                        'avg_damage': 'frontend_dom',
                        'wn8': 'frontend_dom',
                        'last_battle': 'frontend_dom_relative_time' if rel else 'frontend_dom',
                        'clan_tag': 'frontend_dom',
                    },
                    'debug': {'page_url': url, 'network_json_found': False, 'dom_parse_used': True, 'network_seen': network_seen},
                }
            logf('wotb_frontend_dom_parse_failed', {'url': url})
    return {'ok': False, 'source': '', 'fetched_at': now, 'account_id': str(account_id or ''), 'nickname': nick, 'profile': {}, 'field_sources': {}, 'debug': {'page_url': url, 'network_json_found': bool(network_candidates), 'dom_parse_used': False, 'network_seen': network_seen}}


def fetch_frontend_last_battle_quick(
    nickname: str | None = None,
    account_id: int | str | None = None,
    server: str = 'asia',
    timeout_ms: int = 3500,
    *,
    log: Callable[[str, dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    logf = log or (lambda *_: None)
    t0 = datetime.now(timezone.utc)
    logf('wotb_frontend_quick_started', {'server': str(server or ''), 'nickname': str(nickname or ''), 'account_id': str(account_id or ''), 'timeout_ms': timeout_ms})
    try:
        fr = fetch_player_profile_frontend(nickname=nickname, account_id=account_id, server=server, timeout_ms=timeout_ms, log=logf, allow_dom=False)
    except Exception:
        logf('wotb_frontend_quick_timeout', {'server': str(server or ''), 'nickname': str(nickname or ''), 'account_id': str(account_id or ''), 'reason': 'exception'})
        return {'ok': False, 'reason': 'exception'}
    prof = fr.get('profile') if isinstance(fr.get('profile'), dict) else {}
    lb = str(prof.get('last_battle') or '')
    if fr.get('ok') and lb:
        elapsed = int((datetime.now(timezone.utc)-t0).total_seconds()*1000)
        logf('wotb_frontend_quick_last_battle_found', {'server': str(server or ''), 'nickname': str(nickname or ''), 'account_id': str(account_id or ''), 'last_battle': lb, 'elapsed_ms': elapsed})
        logf('wotb_frontend_quick_early_stop', {'server': str(server or ''), 'nickname': str(nickname or ''), 'account_id': str(account_id or ''), 'elapsed_ms': elapsed})
        return {'ok': True, 'last_battle': lb, 'last_battle_ts': prof.get('last_battle_ts'), 'source': 'frontend_network_last_battle', 'elapsed_ms': elapsed}
    logf('wotb_frontend_quick_timeout', {'server': str(server or ''), 'nickname': str(nickname or ''), 'account_id': str(account_id or ''), 'reason': 'not_found_or_timeout'})
    return {'ok': False, 'reason': 'timeout'}
