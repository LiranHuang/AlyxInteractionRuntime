from __future__ import annotations

import contextlib
import re
from datetime import datetime
from typing import Any, Callable
from urllib.parse import quote


def log_refactor_called(log: Callable[[str, dict[str, Any]], None]) -> None:
    log('wotb_refactor_module_called', {'module': 'resolver'})
    log('wotb_resolver_called', {'module': 'resolver'})


def load_cache(*, load_json: Callable[[Any, Any], Any], player_cache_path: Any) -> dict[str, Any]:
    data = load_json(player_cache_path, {})
    return data if isinstance(data, dict) else {}


def save_cache(data: dict[str, Any], *, save_json: Callable[[Any, Any], None], player_cache_path: Any) -> None:
    save_json(player_cache_path, data)


def load_clan_cache(*, load_json: Callable[[Any, Any], Any], clan_cache_path: Any) -> dict[str, Any]:
    data = load_json(clan_cache_path, {})
    return data if isinstance(data, dict) else {}


def save_clan_cache(data: dict[str, Any], *, save_json: Callable[[Any, Any], None], clan_cache_path: Any) -> None:
    save_json(clan_cache_path, data)


def clan_cache_key(server: str, clan_id_or_tag: int | str) -> str:
    return f"{str(server or '').lower()}:{str(clan_id_or_tag or '').lower()}"


def clan_cache_get(server: str, clan_id_or_tag: int | str, *, force_refresh: bool = False, load_clan_cache_fn: Callable[[], dict[str, Any]], parse_iso: Callable[[str], datetime | None], utc_now: Callable[[], datetime], log: Callable[[str, dict[str, Any]], None]) -> dict[str, Any] | None:
    if force_refresh:
        return None
    data = load_clan_cache_fn()
    item = data.get(clan_cache_key(server, clan_id_or_tag))
    if not isinstance(item, dict):
        log('wotb_clan_cache_miss', {'server': server, 'clan': str(clan_id_or_tag)})
        return None
    fetched = parse_iso(str(item.get('fetched_at') or ''))
    if not fetched or (utc_now() - fetched).total_seconds() > 3600:
        log('wotb_clan_cache_miss', {'server': server, 'clan': str(clan_id_or_tag), 'reason': 'expired'})
        return None
    log('wotb_clan_cache_hit', {'server': server, 'clan': str(clan_id_or_tag)})
    if 'clan_profile' not in item and 'profile' in item:
        item['clan_profile'] = item.get('profile')
    if 'member_30d_stats' not in item:
        item['member_30d_stats'] = []
    return item


def clan_cache_set(server: str, clan_id_or_tag: int | str, payload: dict[str, Any], *, load_clan_cache_fn: Callable[[], dict[str, Any]], save_clan_cache_fn: Callable[[dict[str, Any]], None], utc_now: Callable[[], datetime]) -> None:
    data = load_clan_cache_fn()
    row = dict(payload)
    row['fetched_at'] = utc_now().isoformat()
    row['ttl_seconds'] = 3600
    if 'profile' in row and 'clan_profile' not in row:
        row['clan_profile'] = row.get('profile')
    if 'member_30d_stats' not in row:
        row['member_30d_stats'] = []
    data[clan_cache_key(server, clan_id_or_tag)] = row
    if row.get('profile') and isinstance(row.get('profile'), dict):
        cid = row['profile'].get('clan_id')
        tag = row['profile'].get('tag')
        if cid:
            data[clan_cache_key(server, cid)] = row
        if tag:
            data[clan_cache_key(server, tag)] = row
    save_clan_cache_fn(data)


def cache_get(server: str, nickname: str, account_id: int | str | None = None, *, load_cache_fn: Callable[[], dict[str, Any]], cache_key_fn: Callable[[str, str, int | str | None], str], utc_now: Callable[[], datetime], cache_ttl_seconds: int) -> dict[str, Any] | None:
    cache = load_cache_fn()
    entry = cache.get(cache_key_fn(server, nickname, account_id)) or cache.get(cache_key_fn(server, nickname, None))
    if not isinstance(entry, dict):
        return None
    fetched_at = str(entry.get('fetched_at') or '')
    try:
        age = (utc_now() - datetime.fromisoformat(fetched_at)).total_seconds()
    except Exception:
        return None
    if age > cache_ttl_seconds:
        return None
    account = entry.get('account_id')
    if account in (None, '', 0, '0'):
        return None
    return {
        'server': str(entry.get('server') or server),
        'account_id': int(account),
        'player_id': str(entry.get('player_id') or account),
        'canonical_nickname': str(entry.get('canonical_nickname') or nickname),
        'resolved_at': str(entry.get('resolved_at') or fetched_at),
        'fetched_at': fetched_at,
    }


def cache_set(server: str, nickname: str, account_id: int | str, data: dict[str, Any], *, load_cache_fn: Callable[[], dict[str, Any]], save_cache_fn: Callable[[dict[str, Any]], None], cache_key_fn: Callable[[str, str, int | str | None], str], utc_now: Callable[[], datetime]) -> None:
    cache = load_cache_fn()
    canonical = str((data.get('canonical_nickname') or data.get('nickname') or nickname) or nickname)
    payload = {
        'server': str(server or '').lower(),
        'canonical_nickname': canonical,
        'nickname': canonical,
        'account_id': int(account_id),
        'player_id': str(data.get('player_id') or int(account_id)),
        'resolved_at': utc_now().isoformat(),
        'fetched_at': utc_now().isoformat(),
        'cache_type': 'identity_only',
    }
    cache[cache_key_fn(server, nickname, None)] = payload
    cache[cache_key_fn(server, nickname, account_id)] = payload
    save_cache_fn(cache)


def nickname_variants(query_raw: str) -> list[str]:
    q = str(query_raw or '').strip()
    if not q:
        return []
    variants: list[str] = [q]
    if '-' in q:
        variants.append(q.replace('-', '_'))
        variants.append(q.replace('-', '__'))
        variants.append(q.replace('-', ''))
    if '_' in q:
        variants.append(q.replace('_', '-'))
        variants.append(q.replace('__', '_'))
        variants.append(q.replace('_', ''))
    compact = re.sub(r'[^A-Za-z0-9]', '', q)
    if compact:
        variants.append(compact)
    uniq: list[str] = []
    seen: set[str] = set()
    for v in variants:
        t = str(v or '').strip()
        if not t:
            continue
        k = t.lower()
        if k in seen:
            continue
        seen.add(k)
        uniq.append(t)
    return uniq[:8]


def rendered_clan_from_profile(rendered_profile: dict[str, Any] | None) -> dict[str, str]:
    profile = rendered_profile if isinstance(rendered_profile, dict) else {}
    clan = profile.get('clan') if isinstance(profile.get('clan'), dict) else {}
    tag = str((clan or {}).get('tag') or '').upper().strip()
    name = str((clan or {}).get('name') or '').strip()
    return {'tag': tag, 'name': name, 'source': 'browser_rendered_profile' if (tag or name) else 'browser_rendered_profile_empty'}


def apply_rendered_clan_authority(bundle: dict[str, Any], profile: dict[str, Any] | None, rendered_profile: dict[str, Any] | None, *, log: Callable[[str, dict[str, Any]], None] | None = None, event: str = 'wotb_rendered_clan_authority_applied', server: str = '', nickname: str = '') -> dict[str, Any]:
    if not isinstance(bundle, dict):
        return bundle
    clan_info = bundle.setdefault('clan_info', {})
    if not isinstance(clan_info, dict):
        clan_info = {}
        bundle['clan_info'] = clan_info
    before_tag = str(clan_info.get('clan_tag') or clan_info.get('tag') or '').upper().strip()
    rendered = rendered_clan_from_profile(rendered_profile)
    tag = rendered.get('tag', '')
    name = rendered.get('name', '')
    source = rendered.get('source', 'browser_rendered_profile_empty')
    if not tag and not name:
        bundle['_rendered_clan_source'] = source
        if callable(log):
            log(event, {'server': str(server or ''), 'nickname': str(nickname or ''), 'rendered_clan_tag': '', 'previous_clan_tag': before_tag, 'source': source, 'decision': 'preserve_existing_clan_on_empty_rendered_profile'})
        return bundle
    clan_info['clan_tag'] = tag
    clan_info['clan_name'] = name
    if before_tag and before_tag != tag:
        clan_info['role'] = None
        clan_info['role_raw'] = None
        clan_info['joined_at'] = None
        clan_info['role_source'] = source
        clan_info['role_error'] = 'clan_role_untrusted_without_matching_rendered_clan'
    field_sources = bundle.setdefault('_field_sources', {})
    if isinstance(field_sources, dict):
        field_sources['clan_tag'] = source
        field_sources['clan_name'] = source
        if not tag or (before_tag and before_tag != tag):
            field_sources['clan_role'] = source
            field_sources['joined_at'] = source
    if isinstance(profile, dict):
        profile['clan'] = {'tag': tag, 'name': name} if (tag or name) else {}
    bundle['_rendered_clan_source'] = source
    if callable(log):
        log(event, {'server': str(server or ''), 'nickname': str(nickname or ''), 'rendered_clan_tag': tag, 'previous_clan_tag': before_tag, 'source': source})
    return bundle


def fetch_player_profile_with_browser(url: str, query: str, server: str, *, log: Callable[[str, dict[str, Any]], None], safe_int: Callable[[Any], int | None], safe_float: Callable[[Any], float | None]) -> dict[str, Any] | None:
    log('wotb_player_browser_fallback_started', {'query': query, 'server': server, 'url': url})
    try:
        from playwright.sync_api import sync_playwright  # type: ignore
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                page.goto(url, wait_until='domcontentloaded', timeout=15000)
                page.wait_for_timeout(2500)
                text = page.inner_text('body')
            finally:
                with contextlib.suppress(Exception):
                    browser.close()
            nick_hit = re.search(r'\n([A-Za-z0-9_\-]{3,40})(?:\[([A-Za-z0-9_\-]{2,12})\])?\s*\n\n\((asia|eu|na|ru)\)', text, re.I)
            if not nick_hit:
                log('wotb_player_browser_fallback_failed', {'query': query, 'server': server, 'reason': 'nickname_not_found'})
                return None
            nick = nick_hit.group(1)
            clan_tag = str(nick_hit.group(2) or '').strip()
            region = nick_hit.group(3).lower()
            battles_match = re.search(r'BATTLES\s+([\d,]+)', text, re.I)
            winrate_match = re.search(r'WINRATE\s+([\d.]+)%', text, re.I)
            dmg_match = re.search(r'AVG DAMAGE\s+([\d,]+)', text, re.I)
            wn8_match = re.search(r'WN8[^\d]{0,8}([\d,]+)', text, re.I)
            last_battle_match = re.search(r'Last battle\s+([^\n]+)', text, re.I)
            profile = {
                '_id': 0,
                'nickname': nick,
                'region': region,
                'statistics': {
                    'wn8': safe_float((wn8_match.group(1).replace(',', '') if wn8_match else None)),
                    'all': {'battles': safe_int(battles_match.group(1).replace(',', '') if battles_match else None)},
                    'special': {
                        'winrate': safe_float((winrate_match.group(1) if winrate_match else None)),
                        'dpb': safe_float((dmg_match.group(1).replace(',', '') if dmg_match else None)) if dmg_match else None,
                    },
                },
                'clan': {'tag': clan_tag},
                'last_battle_time_text': (last_battle_match.group(1).strip() if last_battle_match else ''),
            }
            log('wotb_player_browser_fallback_success', {'query': query, 'server': region, 'nickname': nick})
            return profile
    except Exception as exc:
        log('wotb_player_browser_fallback_unavailable', {
            'query': query,
            'server': server,
            'url': url,
            'error_type': exc.__class__.__name__,
            'error': str(exc)[:240],
        })
    return None


def resolve_wotb_player(query: str, server: str | None = None, force_refresh: bool = False, broad_search: bool = True, *, normalize_server: Callable[[str], str | None], cache_get_fn: Callable[..., dict[str, Any] | None], cache_set_fn: Callable[..., None], normalize_identity_token: Callable[[str], str], search_player_by_nickname: Callable[[str, str], list[dict[str, Any]]], log: Callable[[str, dict[str, Any]], None], fetch_browser_profile_fn: Callable[[str, str, str], dict[str, Any] | None], blitzstars_client_cls: Any) -> dict[str, Any]:
    query_raw = str(query or '').strip()
    normalized_server = normalize_server(str(server or '')) if server else None
    resolve_reason = ''
    log('wotb_player_resolve_started', {'query_raw': query_raw, 'server': normalized_server, 'used_cache': False, 'used_broad_search': bool(broad_search)})
    if not query_raw:
        log('wotb_player_resolve_failed', {'query_raw': query_raw, 'server': normalized_server, 'used_cache': False, 'used_broad_search': bool(broad_search), 'candidate_count': 0})
        return {'query_raw': query_raw, 'query_normalized': '', 'server': normalized_server, 'used_cache': False, 'used_broad_search': bool(broad_search), 'selected': None, 'candidates': []}

    if not force_refresh:
        cache_servers = [normalized_server] if normalized_server else ['asia', 'eu', 'na', 'ru']
        for s in cache_servers:
            cached = cache_get_fn(s, query_raw)
            if isinstance(cached, dict) and cached.get('account_id'):
                item = {
                    'nickname': str(cached.get('canonical_nickname') or query_raw),
                    'canonical_nickname': str(cached.get('canonical_nickname') or query_raw),
                    'display_nickname': str(cached.get('canonical_nickname') or query_raw),
                    'region': normalize_server(str(cached.get('server') or s)) or s,
                    'server': normalize_server(str(cached.get('server') or s)) or s,
                    'account_id': int(cached.get('account_id') or 0),
                    '_id': int(cached.get('account_id') or 0),
                    'player_id': str(cached.get('player_id') or cached.get('account_id') or ''),
                    'query_raw': query_raw,
                    'query_normalized': normalize_identity_token(query_raw),
                    'matched_by': 'identity_cache',
                    'normalized_for_compare': normalize_identity_token(str(cached.get('canonical_nickname') or query_raw)),
                }
                log('wotb_identity_cache_used_for_account_id_only', {'query_raw': query_raw, 'server': normalized_server, 'used_cache': True, 'used_broad_search': bool(broad_search), 'candidate_count': 1, 'selected_nickname': item['canonical_nickname'], 'selected_server': item['server']})
                return {'query_raw': query_raw, 'query_normalized': normalize_identity_token(query_raw), 'server': normalized_server, 'used_cache': True, 'used_broad_search': bool(broad_search), 'selected': item, 'candidates': [item]}

    normalized_query = normalize_identity_token(query_raw)
    variants = nickname_variants(query_raw)
    if query_raw not in variants:
        variants = [query_raw] + variants
    search_servers = [normalized_server] if normalized_server else ['asia', 'eu', 'na', 'ru']
    merged: list[dict[str, Any]] = []
    by_account: dict[str, dict[str, Any]] = {}

    for s in search_servers:
        log('wotb_player_exact_search_started', {'query_raw': query_raw, 'server': s, 'used_broad_search': bool(broad_search)})
        rows = search_player_by_nickname(query_raw, s)
        for r in rows:
            if not isinstance(r, dict):
                continue
            account_key = str(r.get('account_id') or r.get('_id') or r.get('player_id') or '')
            canonical_nickname = str(r.get('nickname') or '').strip()
            if not account_key or not canonical_nickname:
                continue
            item = dict(r)
            item['query_raw'] = query_raw
            item['query_normalized'] = normalized_query
            item['matched_by'] = 'raw'
            item['canonical_nickname'] = canonical_nickname
            item['display_nickname'] = canonical_nickname
            item['normalized_for_compare'] = normalize_identity_token(canonical_nickname)
            if account_key not in by_account:
                by_account[account_key] = item
                merged.append(item)

    if broad_search:
        log('wotb_player_variant_search_started', {'query_raw': query_raw, 'server': normalized_server, 'variant_count': len(variants)})
        for s in search_servers:
            log('wotb_player_broad_search_started', {'query_raw': query_raw, 'server': s})
            for v in variants:
                if v.lower() == query_raw.lower():
                    continue
                rows = search_player_by_nickname(v, s)
                if rows:
                    log('wotb_player_lookup_variant_hit', {'query_raw': query_raw, 'query_variant': v, 'canonical_nickname': str((rows[0] or {}).get('nickname') or ''), 'normalized_for_compare': normalized_query})
                for r in rows:
                    if not isinstance(r, dict):
                        continue
                    account_key = str(r.get('account_id') or r.get('_id') or r.get('player_id') or '')
                    canonical_nickname = str(r.get('nickname') or '').strip()
                    if not account_key or not canonical_nickname:
                        continue
                    item = dict(r)
                    item['query_raw'] = query_raw
                    item['query_normalized'] = normalized_query
                    item['matched_by'] = 'normalized' if normalize_identity_token(v) == normalized_query else 'variant'
                    item['canonical_nickname'] = canonical_nickname
                    item['display_nickname'] = canonical_nickname
                    item['normalized_for_compare'] = normalize_identity_token(canonical_nickname)
                    if account_key not in by_account:
                        by_account[account_key] = item
                        merged.append(item)
            log('wotb_player_broad_search_success', {'query_raw': query_raw, 'server': s, 'candidate_count': len(merged)})

    def _score(c: dict[str, Any]) -> tuple[int, int, int]:
        nick = str(c.get('canonical_nickname') or c.get('nickname') or '')
        srv = normalize_server(str(c.get('region') or c.get('server') or '')) or ''
        exact = 1 if nick.lower() == query_raw.lower() else 0
        norm = 1 if normalize_identity_token(nick) == normalized_query else 0
        server_hit = 1 if (not normalized_server or srv == normalized_server) else 0
        return (exact, server_hit, norm)

    if not merged:
        direct_servers = [normalized_server] if normalized_server else ['asia', 'eu', 'na', 'ru']
        for ds in direct_servers:
            profile_url = f'https://www.blitzstars.com/player/{ds}/{quote(query_raw)}'
            log('wotb_player_direct_profile_started', {'query': query_raw, 'server': ds, 'url': profile_url})
            try:
                with blitzstars_client_cls() as client:
                    html = client.get_json(f'/player/{ds}/{quote(query_raw)}', expect_json=False)
                match = re.search(r'"_id"\s*:\s*(\d+).*?"nickname"\s*:\s*"([^"]+)".*?"region"\s*:\s*"([^"]+)"', str(html or ''), re.S)
                direct = {'_id': int(match.group(1)), 'nickname': match.group(2), 'region': match.group(3).lower()} if match else None
                if not direct:
                    page = str(html or '')
                    looks_shell = ('ng-app="wotbApp"' in page) or ('app/' in page and 'vendor.js' in page) or ('bs-head meta' in page)
                    reason = 'shell_page_parse_failed' if looks_shell else ('cloudflare' if 'Just a moment' in page else 'parse_failed')
                    if looks_shell:
                        resolve_reason = 'shell_page_parse_failed'
                        log('wotb_player_direct_profile_shell_page_detected', {'query': query_raw, 'server': ds, 'url': profile_url, 'content_length': len(page)})
                        browser_profile = fetch_browser_profile_fn(profile_url, query_raw, ds)
                        if isinstance(browser_profile, dict):
                            canonical_nickname = str(browser_profile.get('nickname') or query_raw).strip()
                            item = {'nickname': canonical_nickname, 'canonical_nickname': canonical_nickname, 'display_nickname': canonical_nickname, 'region': normalize_server(str(browser_profile.get('region') or ds)) or ds, 'server': normalize_server(str(browser_profile.get('region') or ds)) or ds, 'account_id': int(browser_profile.get('_id') or 0), '_id': int(browser_profile.get('_id') or 0), 'player_id': str(browser_profile.get('_id') or ''), 'query_raw': query_raw, 'query_normalized': normalized_query, 'matched_by': 'browser_rendered_profile', 'browser_profile': browser_profile, 'normalized_for_compare': normalize_identity_token(canonical_nickname)}
                            merged.append(item)
                            cache_set_fn(item['server'], canonical_nickname, item['account_id'], {'canonical_nickname': canonical_nickname, 'player_id': str(item['account_id']), 'source': 'browser_rendered_profile'})
                            log('wotb_player_cache_written_browser_profile', {'query': query_raw, 'server': item['server'], 'canonical_nickname': canonical_nickname})
                            log('wotb_player_direct_profile_success', {'query': query_raw, 'server': item['server'], 'source': 'browser_rendered_profile', 'canonical_nickname': canonical_nickname})
                            break
                    log('wotb_player_direct_profile_failed', {'query': query_raw, 'server': ds, 'url': profile_url, 'http_status': 200, 'content_type': 'text/html', 'content_length': len(str(html or '')), 'failure_reason': reason, 'body_preview': str(html or '')[:200]})
            except Exception as exc:
                err = str(exc)
                status = 0
                m_status = re.search(r'\bHTTP Error\s+(\d{3})\b', err)
                if m_status:
                    with contextlib.suppress(Exception):
                        status = int(m_status.group(1))
                reason = 'timeout' if 'timed out' in err.lower() else ('403' if status == 403 else ('404' if status == 404 else 'unknown'))
                log('wotb_player_direct_profile_failed', {'query': query_raw, 'server': ds, 'url': profile_url, 'http_status': status, 'content_type': '', 'content_length': 0, 'failure_reason': reason, 'body_preview': err[:200]})
                direct = None
            if isinstance(locals().get('direct'), dict) and locals().get('direct', {}).get('_id'):
                direct = locals().get('direct')
                canonical_nickname = str(direct.get('nickname') or query_raw).strip()
                item = {'nickname': canonical_nickname, 'canonical_nickname': canonical_nickname, 'display_nickname': canonical_nickname, 'region': normalize_server(str(direct.get('region') or ds)) or ds, 'server': normalize_server(str(direct.get('region') or ds)) or ds, 'account_id': int(direct.get('_id') or 0), '_id': int(direct.get('_id') or 0), 'player_id': str(direct.get('_id') or ''), 'query_raw': query_raw, 'query_normalized': normalized_query, 'matched_by': 'direct_profile', 'normalized_for_compare': normalize_identity_token(canonical_nickname)}
                merged.append(item)
                log('wotb_player_direct_profile_success', {'query': query_raw, 'server': item['server'], 'source': 'direct_profile', 'canonical_nickname': canonical_nickname})
                break

    merged.sort(key=_score, reverse=True)
    if merged and len(merged) > 1 and _score(merged[0]) == _score(merged[1]):
        log('wotb_player_resolve_failed', {'query_raw': query_raw, 'server': normalized_server, 'used_cache': False, 'used_broad_search': bool(broad_search), 'candidate_count': len(merged)})
        return {'query_raw': query_raw, 'query_normalized': normalized_query, 'server': normalized_server, 'used_cache': False, 'used_broad_search': bool(broad_search), 'selected': None, 'candidates': merged}

    selected = merged[0] if merged else None
    if selected:
        selected_account_id = selected.get('account_id') or selected.get('_id') or selected.get('player_id')
        selected_server = normalize_server(str(selected.get('region') or selected.get('server') or '')) or ''
        selected_nickname = str(selected.get('canonical_nickname') or selected.get('nickname') or query_raw).strip()
        if selected_account_id and selected_server and selected_nickname:
            cache_set_fn(selected_server, query_raw, selected_account_id, {'canonical_nickname': selected_nickname, 'player_id': str(selected_account_id), 'source': str(selected.get('matched_by') or 'resolver_search')})
            if selected_nickname.lower() != query_raw.lower():
                cache_set_fn(selected_server, selected_nickname, selected_account_id, {'canonical_nickname': selected_nickname, 'player_id': str(selected_account_id), 'source': str(selected.get('matched_by') or 'resolver_search')})
            log('wotb_player_cache_written_resolver_search', {'query': query_raw, 'server': selected_server, 'canonical_nickname': selected_nickname})
        log('wotb_player_resolve_success', {'query_raw': query_raw, 'server': normalized_server, 'used_cache': False, 'used_broad_search': bool(broad_search), 'candidate_count': len(merged), 'selected_nickname': str(selected.get('canonical_nickname') or ''), 'selected_server': normalize_server(str(selected.get('region') or selected.get('server') or '')) or ''})
    else:
        log('wotb_player_resolve_failed', {'query_raw': query_raw, 'server': normalized_server, 'used_cache': False, 'used_broad_search': bool(broad_search), 'candidate_count': 0})
    return {'query_raw': query_raw, 'query_normalized': normalized_query, 'server': normalized_server, 'used_cache': False, 'used_broad_search': bool(broad_search), 'selected': selected, 'resolve_reason': resolve_reason, 'candidates': merged}


def lookup_player_candidates(query_raw: str, server: str | None = None, *, resolve_player_fn: Callable[..., dict[str, Any]]) -> dict[str, Any]:
    return resolve_player_fn(query_raw, server=server, force_refresh=False, broad_search=True)


def resolve_wotb_query_target(query: str, server: str | None = None, *, normalize_server: Callable[[str], str | None], load_runtime_cfg: Callable[[], dict[str, Any]], looks_like_clan_tag_query: Callable[[str], bool], search_clan_by_tag_or_name: Callable[[str, str | None], list[dict[str, Any]]], search_candidates_fn: Callable[[str, str | None], list[dict[str, Any]]]) -> dict[str, Any]:
    q = str(query or '').strip()
    normalized_server = normalize_server(str(server or '')) if server else None
    if not q:
        return {'target_type': 'not_found', 'query': q, 'server': normalized_server, 'reason': 'empty_query', 'candidates': [], 'player_candidates': [], 'clan_candidates': []}
    cfg = load_runtime_cfg().get('wotb_identity') if isinstance(load_runtime_cfg(), dict) else {}
    cfg = cfg if isinstance(cfg, dict) else {}
    managed_tags = {str(x).strip().upper() for x in (cfg.get('managed_clan_tags') or []) if str(x).strip()}
    clan_like = looks_like_clan_tag_query(q) or (str(q).upper() in managed_tags)
    player_candidates: list[dict[str, Any]] = []
    clan_candidates: list[dict[str, Any]] = []
    try:
        if clan_like:
            clan_candidates = search_clan_by_tag_or_name(q, normalized_server)
            if not clan_candidates:
                player_candidates = search_candidates_fn(q, normalized_server)
        else:
            player_candidates = search_candidates_fn(q, normalized_server)
            if not player_candidates:
                clan_candidates = search_clan_by_tag_or_name(q, normalized_server)
    except Exception:
        return {'target_type': 'not_found', 'query': q, 'server': normalized_server, 'reason': 'lookup_error', 'candidates': [], 'player_candidates': [], 'clan_candidates': []}
    if not clan_candidates and not clan_like:
        clan_candidates = search_clan_by_tag_or_name(q, normalized_server)
    if not player_candidates and clan_like:
        player_candidates = search_candidates_fn(q, normalized_server)
    if clan_candidates and player_candidates:
        return {'target_type': 'ambiguous', 'query': q, 'server': normalized_server, 'reason': 'both_player_and_clan_found', 'candidates': [], 'player_candidates': player_candidates, 'clan_candidates': clan_candidates}
    if clan_candidates:
        return {'target_type': 'clan', 'query': q, 'server': normalized_server, 'reason': 'clan_matched', 'candidates': clan_candidates, 'player_candidates': [], 'clan_candidates': clan_candidates}
    if player_candidates:
        return {'target_type': 'player', 'query': q, 'server': normalized_server, 'reason': 'player_matched', 'candidates': player_candidates, 'player_candidates': player_candidates, 'clan_candidates': []}
    return {'target_type': 'not_found', 'query': q, 'server': normalized_server, 'reason': 'no_match', 'candidates': [], 'player_candidates': [], 'clan_candidates': []}


def extract_clan_query_args(raw: str, *, clan_query_prefixes: tuple[str, ...], parse_server_and_name: Callable[[str], tuple[str | None, str]]) -> tuple[str | None, str, bool]:
    text = str(raw or '').strip()
    include_members = False
    for p in clan_query_prefixes:
        if text.startswith(p):
            include_members = ('成员' in p)
            text = text[len(p):].strip()
            break
    server, query = parse_server_and_name(text)
    return server, query, include_members


def build_clan_30d_stats(members: list[dict[str, Any]], *, safe_int: Callable[[Any], int | None], safe_float: Callable[[Any], float | None]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for m in members:
        if not isinstance(m, dict):
            continue
        rows.append({'nickname': m.get('nickname'), 'role': m.get('role_raw'), 'battles_30d': m.get('battles_30d'), 'winrate_30d': m.get('winrate_30d'), 'avg_damage_30d': m.get('avg_damage_30d'), 'wn8_30d': m.get('wn8_30d'), 'last_battle_time': m.get('last_battle_time'), 'server': m.get('server')})
    rows.sort(key=lambda x: (safe_int(x.get('battles_30d')) or 0, safe_float(x.get('avg_damage_30d')) or 0.0), reverse=True)
    return rows


def fetch_player_detailed_stats(nickname: str, server: str, player_id: int | str | None = None, force_refresh: bool = False, *, build_profile_fn: Callable[[str, int | str], dict[str, Any]], normalize_server_fn: Callable[[str], str | None], safe_int: Callable[[Any], int | None], safe_float: Callable[[Any], float | None], log: Callable[[str, dict[str, Any]], None]) -> dict[str, Any]:
    srv = normalize_server_fn(str(server or '')) or 'asia'
    pid: int | str = player_id if player_id not in (None, '') else nickname
    if isinstance(pid, str) and pid.isdigit():
        pid = int(pid)
    log('wotb_detail_stats_fetch_started', {'nickname': str(nickname or ''), 'server': srv, 'player_id': str(player_id or ''), 'force_refresh': bool(force_refresh)})
    bundle = build_profile_fn(srv, pid)
    profile = (bundle.get('profile') or {}) if isinstance(bundle, dict) else {}
    stats_all = ((profile.get('statistics') or {}).get('all') or {}) if isinstance(profile, dict) else {}
    stats_special = ((profile.get('statistics') or {}).get('special') or {}) if isinstance(profile, dict) else {}
    periods_raw = (bundle.get('period_stats') or {}) if isinstance(bundle, dict) else {}
    top_raw = (bundle.get('top_tanks') or []) if isinstance(bundle, dict) else []

    def _period(key: str) -> dict[str, Any]:
        p = periods_raw.get(key) if isinstance(periods_raw.get(key), dict) else {}
        return {
            'battles': safe_int(p.get('battles')),
            'winrate': safe_float(p.get('winrate')),
            'avg_damage': safe_int(p.get('avg_damage')),
            'wn8': safe_int(p.get('wn8')),
        }

    top_tanks: list[dict[str, Any]] = []
    for t in list(top_raw or [])[:5]:
        if not isinstance(t, dict):
            continue
        top_tanks.append({
            'name': str(t.get('tank_name') or t.get('name') or '未知'),
            'tier': str(t.get('tier') or ''),
            'battles': safe_int(t.get('battles')),
            'winrate': safe_float(t.get('winrate')),
            'avg_damage': safe_int(t.get('average_damage') if t.get('average_damage') is not None else t.get('avg_damage')),
            'wn8': safe_int(t.get('wn8')),
        })

    out = {
        'overall': {
            'battles': safe_int(stats_all.get('battles')),
            'winrate': safe_float(stats_special.get('winrate')),
            'avg_damage': safe_int(stats_special.get('dpb')),
            'wn8': safe_int((profile.get('statistics') or {}).get('wn8')),
            'avg_tier': safe_float(stats_special.get('avg_tier')),
            'last_battle': profile.get('last_battle_time') or profile.get('last_battle_time_text') or '',
        },
        'periods': {
            '30d': _period('30d'),
            '60d': _period('60d'),
            '90d': _period('90d'),
        },
        'top_tanks': top_tanks,
    }
    periods_available = [k for k in ('30d', '60d', '90d') if isinstance((out.get('periods') or {}).get(k), dict)]
    if not any(((out.get('periods') or {}).get(k) or {}).get('battles') for k in ('30d', '60d', '90d')) and len(top_tanks) == 0:
        log('detail_data_missing_after_all_sources', {'nickname': str(profile.get('nickname') or nickname), 'server': srv, 'player_id': str(player_id or '')})
    log('wotb_detail_stats_fetch_success', {'nickname': str(profile.get('nickname') or nickname), 'server': srv, 'periods_available': periods_available, 'top_tanks_count': len(top_tanks)})
    return out
