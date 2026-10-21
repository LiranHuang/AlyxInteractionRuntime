from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

from qq_agent_service.app import wotb_resolver

_ENV: dict[str, Any] = {}
_OWN_NAMES = {
    'configure', '_inject', '_ENV', '_OWN_NAMES',
    '_load_bindings', '_save_bindings', '_get_scope_bindings', 'has_user_binding', '_bind_account',
    '_unbind_self', '_unbind_target', '_finalize_bind_candidate',
    '_select_unambiguous_bind_candidate',
    '_clear_auto_pending_for_user',
    '_maybe_fix_group_card_after_bind', '_desired_group_card_after_bind',
    '_parse_delegate_bind_command', '_handle_delegate_bind_command',
    '_admin_bind_other', '_admin_unbind_other', 'maybe_handle_unbind_command',
    'maybe_handle_auto_bind_confirmation', 'suggest_auto_bind_for_unbound',
    '_auto_grant_role_after_bind', 'sync_permissions_from_wotb_profile',
}

def configure(env: dict[str, Any]) -> None:
    _ENV.clear(); _ENV.update(env or {})

def _inject() -> None:
    for k, v in _ENV.items():
        if k in _OWN_NAMES:
            continue
        globals()[k] = v

def _load_bindings() -> dict[str, Any]:
    _inject()
    data = _load_json(BINDINGS_PATH, {})
    if not isinstance(data, dict):
        return {GLOBAL_BINDINGS_KEY: {}}
    if GLOBAL_BINDINGS_KEY in data and isinstance(data.get(GLOBAL_BINDINGS_KEY), dict):
        return data
    merged: dict[str, Any] = {}
    for _, bucket in data.items():
        if not isinstance(bucket, dict):
            continue
        for user_id, binding in bucket.items():
            if not isinstance(binding, dict):
                continue
            prev = merged.get(str(user_id))
            prev_ts = str((prev or {}).get('bound_at') or '') if isinstance(prev, dict) else ''
            curr_ts = str(binding.get('bound_at') or '')
            if not prev or curr_ts >= prev_ts:
                merged[str(user_id)] = binding
    return {GLOBAL_BINDINGS_KEY: merged}

def _get_scope_bindings(context: dict[str, Any] | None) -> dict[str, Any]:
    _inject()
    bindings = _load_bindings()
    scope = str(globals().get('GLOBAL_BINDINGS_KEY') or '__global__')
    bucket = bindings.setdefault(scope, {})
    if not isinstance(bucket, dict):
        bucket = {}
        bindings[scope] = bucket
    return bucket

def has_user_binding(context: dict[str, Any] | None, user_id: str | None) -> bool:
    _inject()
    uid = str(user_id or '').strip()
    if not uid:
        return False
    bucket = _get_scope_bindings(context or {})
    return isinstance(bucket.get(uid), dict)

def _clear_auto_pending_for_user(target_user_id: str) -> int:
    _inject()
    uid = str(target_user_id or '').strip()
    if not uid:
        return 0
    pending_all = _load_pending_auto_bindings()
    if not isinstance(pending_all, dict) or not pending_all:
        return 0
    remove_keys = [
        key for key, item in pending_all.items()
        if isinstance(item, dict) and str(item.get('target_user_id') or '').strip() == uid
    ]
    if not remove_keys:
        return 0
    for key in remove_keys:
        pending_all.pop(key, None)
    _save_pending_auto_bindings(pending_all)
    return len(remove_keys)

def maybe_handle_auto_bind_confirmation(content: str, context: dict[str, Any]) -> dict[str, Any] | None:
    _inject()
    text = str(content or '').strip()
    group_id = str(context.get('group_id') or '').strip()
    actor_user_id = str(context.get('user_id') or '').strip()
    if not group_id or not actor_user_id:
        return None
    compact = re.sub(r'\s+', '', text)
    if not _is_auto_bind_confirmation_text(text):
        return None

    pending_all = _purge_expired_auto_pending(_load_pending_auto_bindings())
    group_items = {k: v for k, v in pending_all.items() if str((v or {}).get('group_id') or '') == group_id}
    if not group_items:
        return {'handled': True, 'reply': '当前没有待确认绑定喵。'}

    target_user_id = ''
    mentions = [m for m in _extract_nonbot_mentions(context, text) if str(m.get('user_id') or '') not in {'2267236706', actor_user_id}]
    if mentions:
        target_user_id = str(mentions[0].get('user_id') or '')
    is_proxy = any(k in compact for k in AUTO_BIND_PROXY_PATTERNS) or bool(re.search(r'替.+确认绑定|确认给.+绑定|帮.+绑定', compact))
    if is_proxy and not target_user_id:
        mention, mention_source = _extract_target_mentioned_user(context, text)
        if mention_source == 'ambiguous':
            return {'handled': True, 'reply': '目标用户不唯一喵，请用 QQ @ 精确选择一个人。'}
        if isinstance(mention, dict):
            target_user_id = str(mention.get('user_id') or '')

    selected_key = ''
    if not is_proxy:
        candidate_key = _auto_key(group_id, actor_user_id)
        if candidate_key in group_items:
            selected_key = candidate_key
            target_user_id = actor_user_id
    else:
        if target_user_id:
            candidate_key = _auto_key(group_id, target_user_id)
            if candidate_key in group_items:
                selected_key = candidate_key
        elif len(group_items) == 1:
            selected_key = next(iter(group_items.keys()))
            target_user_id = str((group_items[selected_key] or {}).get('target_user_id') or '')
        else:
            return {'handled': True, 'reply': '当前有多个待确认绑定，请回复：替 @用户 确认绑定第1个。'}

    if not selected_key:
        return {'handled': True, 'reply': '没有找到可确认的待绑定项喵。'}

    if actor_user_id != target_user_id and not _is_deputy_or_above(actor_user_id):
        _log('wotb_auto_bind_confirm_denied', {'group_id': group_id, 'target_user_id': target_user_id, 'actor_user_id': actor_user_id, 'confirmed': False})
        return {'handled': True, 'reply': '只有本人或副团长及以上可以确认绑定喵。'}

    item = group_items[selected_key] if isinstance(group_items[selected_key], dict) else {}
    candidates = list(item.get('candidates', []) or [])
    if not candidates:
        pending_all.pop(selected_key, None)
        _save_pending_auto_bindings(pending_all)
        return {'handled': True, 'reply': '候选已失效喵，请重新触发一次。'}
    idx = _parse_candidate_index(text)
    chosen = candidates[idx - 1] if 0 < idx <= len(candidates) else None
    if not isinstance(chosen, dict):
        return {'handled': True, 'reply': f'候选序号无效喵，请在 1 到 {len(candidates)} 之间选择。'}

    if has_user_binding(context, target_user_id):
        pending_all.pop(selected_key, None)
        _save_pending_auto_bindings(pending_all)
        cleared = _clear_auto_pending_for_user(target_user_id)
        if cleared:
            _log('wotb_auto_bind_pending_cleared_after_existing_binding', {'group_id': group_id, 'target_user_id': target_user_id, 'actor_user_id': actor_user_id, 'cleared_count': cleared})
        return {'handled': True, 'reply': '该用户已经绑定账号喵。'}

    reply = _finalize_bind_candidate(
        context,
        target_user_id,
        chosen,
        target_display_name=str(item.get('target_display_name') or ''),
        allow_replace=False,
        bypass_daily_limit=True,
    )
    pending_all.pop(selected_key, None)
    _save_pending_auto_bindings(pending_all)
    cleared = _clear_auto_pending_for_user(target_user_id)
    _log('wotb_auto_bind_confirmed', {
        'group_id': group_id,
        'target_user_id': target_user_id,
        'actor_user_id': actor_user_id,
        'confirmed_by_role': _confirmed_by_role(actor_user_id, target_user_id),
        'nickname': str(chosen.get('nickname') or ''),
        'server': _region_label(str(chosen.get('server') or chosen.get('region') or '')),
        'card_game_id': str(item.get('card_game_id') or ''),
        'candidate_count': len(candidates),
        'cleared_pending_count': cleared,
        'confirmed': True,
    })
    return {'handled': True, 'reply': f'已为 @{target_user_id} {reply.split("：",1)[-1] if "：" in reply else reply}'}

def suggest_auto_bind_for_unbound(context: dict[str, Any], content: str = '', preferred_game_id: str = '') -> str:
    _inject()
    group_id = str(context.get('group_id') or '').strip()
    user_id = str(context.get('user_id') or '').strip()
    if not group_id or not user_id:
        return '你还没有绑定游戏ID喵。请先发送：@Alyx 绑定WOTB账号 你的游戏昵称。'

    if has_user_binding(context, user_id):
        cleared = _clear_auto_pending_for_user(user_id)
        if cleared:
            _log('wotb_auto_bind_pending_cleared_for_bound_user', {'group_id': group_id, 'target_user_id': user_id, 'actor_user_id': user_id, 'cleared_count': cleared})
        return '你已经绑定 WOTB 账号喵，不需要重复绑定。'

    key = _auto_key(group_id, user_id)
    pending_all = _purge_expired_auto_pending(_load_pending_auto_bindings())
    existing = pending_all.get(key) if isinstance(pending_all.get(key), dict) else None
    if existing:
        _log('wotb_auto_bind_pending_exists', {'group_id': group_id, 'target_user_id': user_id, 'actor_user_id': user_id})
        return '你还有一个待确认绑定喵，回复“确认绑定”即可。'

    _log('chat_gate_unbound_card_lookup_started', {'group_id': group_id, 'target_user_id': user_id, 'actor_user_id': user_id})
    card_game_id = str(preferred_game_id or '').strip() or _extract_card_game_id(context)

    suggestion = _load_auto_bind_suggestions()
    last = suggestion.get(key) if isinstance(suggestion.get(key), dict) else {}
    now = _utc_now()
    last_ts = _parse_iso(str(last.get('at') or ''))
    if last_ts:
        ttl = 300 if str(last.get('status') or '') == 'failed' else 600
        if (now - last_ts).total_seconds() < ttl:
            _log('wotb_auto_bind_suggestion_rate_limited', {'group_id': group_id, 'target_user_id': user_id, 'status': str(last.get('status') or ''), 'ttl_seconds': ttl, 'card_game_id': card_game_id})
            if card_game_id:
                return (
                    f'我从你的群名片里识别到游戏ID：{card_game_id}，但你还没有绑定 WOTB 账号喵。\n'
                    '请回复“确认绑定”完成刚才的候选绑定；如果候选已过期，就发送：@Alyx 绑定WOTB账号 你的游戏昵称。'
                )
            return '你还没有绑定游戏ID喵。请先发送：@Alyx 绑定WOTB账号 你的游戏昵称。'

    if not card_game_id:
        _log('chat_gate_unbound_card_parse_failed', {'group_id': group_id, 'target_user_id': user_id, 'actor_user_id': user_id})
        suggestion[key] = {'at': now.isoformat(), 'status': 'failed'}
        _save_auto_bind_suggestions(suggestion)
        return '我没能从你的群名片里识别出游戏ID喵。请检查群名片，或手动发送：@Alyx 绑定WOTB账号 你的游戏昵称。'

    _log('chat_gate_unbound_wotb_search_started', {'group_id': group_id, 'target_user_id': user_id, 'actor_user_id': user_id, 'card_game_id': card_game_id})
    candidates = list(resolve_wotb_account_candidates(
        card_game_id,
        context='card_auto_bind',
        requester_id=user_id,
        target_user_id=user_id,
        preferred_region=None,
    ) or [])
    if not candidates:
        _log('chat_gate_unbound_wotb_search_failed', {'group_id': group_id, 'target_user_id': user_id, 'actor_user_id': user_id, 'card_game_id': card_game_id, 'candidate_count': 0})
        suggestion[key] = {'at': now.isoformat(), 'status': 'failed'}
        _save_auto_bind_suggestions(suggestion)
        return (
            f'我从你的群名片里识别到游戏ID：{card_game_id}，但 BlitzStars 暂时搜不到这个昵称喵。\n'
            '请先确认游戏ID是否正确，并发送：@Alyx 绑定WOTB账号 你的游戏昵称\n'
            '绑定成功后再和我聊天喵。'
        )

    packed: list[dict[str, Any]] = []
    lines: list[str] = []
    for idx, c in enumerate(candidates[:5], 1):
        server = normalize_server(str(c.get('region', '') or c.get('server', ''))) or 'asia'
        nickname = str(c.get('canonical_nickname') or c.get('nickname') or card_game_id)
        account_id = int(c.get('account_id') or c.get('_id') or c.get('player_id') or 0)
        if not account_id:
            continue
        battles = c.get('battles')
        winrate = c.get('winrate')
        item = {
            'nickname': nickname,
            'server': server,
            'player_id': str(account_id),
            'account_id': account_id,
            'region': server,
            'blitzstars_url': str(c.get('blitzstars_url') or ''),
            'statistics': {
                'battles': battles,
                'winrate': winrate,
            },
            'battles': battles,
            'winrate': winrate,
            'source': str(c.get('source') or ''),
            'match_type': str(c.get('match_type') or ''),
            'normalized_query': str(c.get('normalized_query') or ''),
            'score': c.get('score'),
        }
        packed.append(item)
        lines.append(f"{idx}. {nickname or '未知'} / {_region_label(server)} / {_fmt_int(battles, default='0')} 场 / {_fmt_float(winrate, 1, '%', default='0.0%')}")

    if not packed:
        _log('chat_gate_unbound_wotb_search_failed', {'group_id': group_id, 'target_user_id': user_id, 'actor_user_id': user_id, 'card_game_id': card_game_id, 'candidate_count': 0})
        suggestion[key] = {'at': now.isoformat(), 'status': 'failed'}
        _save_auto_bind_suggestions(suggestion)
        return (
            f'我从你的群名片里识别到游戏ID：{card_game_id}，但 BlitzStars 暂时搜不到这个昵称喵。\n'
            '请先确认游戏ID是否正确，并发送：@Alyx 绑定WOTB账号 你的游戏昵称\n'
            '绑定成功后再和我聊天喵。'
        )

    pending_all[key] = {
        'group_id': group_id,
        'target_user_id': user_id,
        'target_display_name': str(context.get('display_name') or context.get('nickname') or user_id),
        'requested_by_user_id': user_id,
        'card_game_id': card_game_id,
        'candidates': packed,
        'created_at': now.isoformat(),
        'expires_at': (now + timedelta(minutes=10)).isoformat(),
        'source': 'chat_gate_card_lookup',
    }
    _save_pending_auto_bindings(pending_all)
    suggestion[key] = {'at': now.isoformat(), 'status': 'success'}
    _save_auto_bind_suggestions(suggestion)
    _log('wotb_auto_bind_pending_created', {'group_id': group_id, 'target_user_id': user_id, 'actor_user_id': user_id, 'card_game_id': card_game_id, 'candidate_count': len(packed), 'confirmed': False})
    _log('chat_gate_unbound_wotb_search_success', {'group_id': group_id, 'target_user_id': user_id, 'actor_user_id': user_id, 'card_game_id': card_game_id, 'candidate_count': len(packed)})

    if len(packed) == 1:
        stats = packed[0].get('statistics') if isinstance(packed[0].get('statistics'), dict) else {}
        canonical = str(packed[0].get('nickname') or card_game_id)
        region = _region_label(str(packed[0].get('server') or packed[0].get('region') or 'ASIA'))
        return (
            f"@{user_id} 你还没有绑定 WOTB 账号喵。\n"
            f"我从你的群名片识别到 {card_game_id}，并匹配到 BlitzStars 昵称：{canonical} / {region}。\n\n"
            f"{canonical} / {region}\n"
            f"场次：{_fmt_int(stats.get('battles'), default='暂无')}\n"
            f"胜率：{_fmt_float(stats.get('winrate'), 1, '%', default='暂无')}\n\n"
            "是否绑定这个账号？\n你可以回复：确认绑定\n副团长及以上也可以回复：替他确认绑定"
        )
    return (
        f"@{user_id} 你还没有绑定 WOTB 账号喵。\n"
        f"我从你的群名片里识别到：{card_game_id}，但查到多个候选：\n\n"
        + '\n'.join(lines[:5])
        + "\n\n请回复：确认绑定第1个\n副团长及以上也可以回复：替他确认绑定第1个"
    )

def _save_bindings(data: dict[str, Any]) -> None:
    _inject()
    _save_json(BINDINGS_PATH, data)


def _fill_clan_name_from_rendered_tag_for_bind(bundle: dict[str, Any], server: str) -> None:
    _inject()
    clan_info = bundle.get('clan_info') if isinstance(bundle.get('clan_info'), dict) else {}
    tag = str(clan_info.get('clan_tag') or '').strip()
    if not tag or str(clan_info.get('clan_name') or '').strip():
        return
    profile: dict[str, Any] = {}
    search_fn = globals().get('search_clan_by_tag_or_name')
    fetch_fn = globals().get('fetch_clan_profile')
    norm_fn = globals().get('normalize_server')
    try:
        srv = norm_fn(str(server or '')) if callable(norm_fn) else str(server or 'asia').lower()
        srv = srv or 'asia'
        candidates = search_fn(tag, srv) if callable(search_fn) else []
        exact = next((c for c in candidates if str(c.get('tag') or '').upper() == tag.upper()), candidates[0] if candidates else None)
        if isinstance(exact, dict) and callable(fetch_fn):
            profile = fetch_fn(str(exact.get('server') or srv), exact.get('clan_id') or exact.get('tag') or tag) or {}
        elif isinstance(exact, dict):
            profile = exact
    except Exception as exc:
        _log('wotb_bind_rendered_clan_metadata_fetch_failed', {'server': str(server or ''), 'clan_tag': tag, 'error': str(exc)[:160]})
    name = str(profile.get('name') or '').strip()
    motto = str(profile.get('motto') or '').strip()
    if name:
        clan_info['clan_name'] = name
    if motto:
        clan_info['clan_motto'] = motto
    field_sources = bundle.setdefault('_field_sources', {})
    if isinstance(field_sources, dict):
        if name:
            field_sources['clan_name'] = 'clan_profile_by_rendered_tag'
        if motto:
            field_sources['clan_motto'] = 'clan_profile_by_rendered_tag'
    if name or motto:
        _log('wotb_bind_rendered_clan_metadata_filled', {'server': str(server or ''), 'clan_tag': tag, 'clan_name': name, 'clan_motto': motto})

def _apply_rendered_clan_to_bind_bundle(bundle: dict[str, Any], profile: dict[str, Any], *, server: str, nickname: str) -> dict[str, Any]:
    _inject()
    if not isinstance(bundle, dict):
        return bundle
    clan_info = bundle.setdefault('clan_info', {})
    if not isinstance(clan_info, dict):
        clan_info = {}
        bundle['clan_info'] = clan_info
    profile_obj = profile if isinstance(profile, dict) else {}
    rendered: dict[str, Any] | None = None
    fetch = globals().get('_fetch_player_profile_with_browser')
    if callable(fetch):
        try:
            url = f'https://www.blitzstars.com/player/{str(server or "asia").lower()}/{quote(str(nickname or ""))}'
            got = fetch(url, nickname, str(server or 'asia').lower())
            if isinstance(got, dict):
                rendered = got
        except Exception as exc:
            _log('wotb_bind_rendered_clan_fetch_failed', {'server': str(server or ''), 'nickname': str(nickname or ''), 'error': str(exc)[:160]})
    wotb_resolver.apply_rendered_clan_authority(
        bundle,
        profile_obj,
        rendered,
        log=_log,
        event='wotb_bind_rendered_clan_applied',
        server=server,
        nickname=nickname,
    )
    _fill_clan_name_from_rendered_tag_for_bind(bundle, server)
    bundle['_bind_clan_source'] = str(bundle.get('_rendered_clan_source') or '')
    return bundle


def _select_unambiguous_bind_candidate(candidates: list[dict[str, Any]], preferred_region: str | None) -> dict[str, Any] | None:
    selector = globals().get('_should_auto_select_stats_candidate')
    if callable(selector):
        picked = selector(list(candidates or []), preferred_region=preferred_region)
        if isinstance(picked, dict):
            return picked
    if len(candidates or []) == 1:
        return candidates[0]
    return None


def _bind_account(context: dict[str, Any], arg: str, *, target_user_id: str | None = None, target_display_name: str | None = None, allow_replace: bool = False, bypass_daily_limit: bool = False) -> str:
    _inject()
    actor_user_id = str(context.get('user_id', '') or '')
    bound_user_id = str(target_user_id or context.get('user_id', '') or '')
    bound_display_name = str(target_display_name or context.get('sender_card') or context.get('display_name') or context.get('nickname') or bound_user_id)
    pending, expired = _load_pending_entry('bind', context)
    choice_text = str(arg or '').strip()
    if pending:
        token = _extract_selection_token(choice_text)
        chosen = _pick_candidate(list(pending.get('candidates', []) or []), token)
        if not chosen:
            return _bind_candidate_reply(list(pending.get('candidates', []) or []))
        _clear_pending_entry('bind', context)
        return _finalize_bind_candidate(
            context,
            str(pending.get('target_user_id') or bound_user_id),
            chosen,
            target_display_name=str(pending.get('target_display_name') or bound_display_name),
            allow_replace=bool(pending.get('allow_replace', allow_replace)),
            bypass_daily_limit=bool(pending.get('bypass_daily_limit', bypass_daily_limit)),
        )
    if expired and _looks_like_bind_selection(choice_text):
        return '没有可继续绑定的候选喵，请先发昵称。'
    if not choice_text:
        return '请告诉我要绑定的昵称喵，比如：绑定WOTB账号 LeonYellow'
    server, nickname = _parse_server_and_name(choice_text)
    if not nickname:
        return '请告诉我要绑定的昵称喵，比如：绑定WOTB账号 LeonYellow'
    candidates = list(resolve_wotb_account_candidates(
        nickname,
        context='proxy_bind' if bound_user_id and actor_user_id and bound_user_id != actor_user_id else 'self_bind',
        requester_id=actor_user_id,
        target_user_id=bound_user_id,
        preferred_region=server,
    ) or [])
    if not candidates:
        return '没找到这个玩家喵，请检查昵称或服务器。'
    auto_selected = _select_unambiguous_bind_candidate(candidates, server)
    if auto_selected is not None:
        candidates = [auto_selected]
    if len(candidates) > 1:
        _store_pending_entry(
            'bind',
            context,
            query=nickname,
            candidates=candidates,
            server_hint=server,
            extra={
                'operator_user_id': actor_user_id,
                'target_user_id': bound_user_id,
                'target_display_name': bound_display_name,
                'command_type': 'proxy_bind' if bound_user_id and actor_user_id and bound_user_id != actor_user_id else 'self_bind',
                'allow_replace': allow_replace,
                'bypass_daily_limit': bypass_daily_limit,
            },
        )
        return _bind_candidate_reply(candidates)
    return _finalize_bind_candidate(context, bound_user_id, candidates[0], target_display_name=bound_display_name, allow_replace=allow_replace, bypass_daily_limit=bypass_daily_limit)

def _finalize_bind_candidate(context: dict[str, Any], user_id: str, chosen: dict[str, Any], *, target_display_name: str | None = None, allow_replace: bool = False, bypass_daily_limit: bool = False) -> str:
    _inject()
    bindings = _load_bindings()
    bucket = _get_scope_bucket(bindings, context)
    existing = bucket.get(user_id)
    new_account_id = str(chosen.get('account_id') or chosen.get('_id') or chosen.get('player_id') or '')
    if existing and str(existing.get('account_id', '')) != new_account_id and not allow_replace:
        return f'这个用户已经绑定了 {existing.get("nickname", "未知")}，如果要改绑请用“换绑WOTB账号 {user_id} <昵称>”喵。'
    if existing and str(existing.get('account_id', '')) != new_account_id and not bypass_daily_limit and str(existing.get('last_bind_date', '')) == _today_str():
        return '你今天已经换绑过一次喵，明天再换。'
    server = normalize_server(str(chosen.get('region', '') or chosen.get('server', ''))) or 'asia'
    nickname = str(chosen.get('canonical_nickname') or chosen.get('display_nickname') or chosen.get('nickname', '') or '')
    account_id = int(chosen.get('account_id') or chosen.get('_id') or chosen.get('player_id') or 0)
    bundle: dict[str, Any] = chosen.get('_profile_bundle') if isinstance(chosen.get('_profile_bundle'), dict) else {}
    profile = bundle.get('profile') if isinstance(bundle.get('profile'), dict) else {}
    if not profile:
        profile = {
            '_id': account_id,
            'nickname': nickname,
            'region': server,
            'statistics': {},
            'last_battle_time': None,
        }
        clan_tag = str(chosen.get('clan_tag') or chosen.get('clan') or '').strip()
        clan_name = str(chosen.get('clan_name') or '').strip()
        bundle = {
            **bundle,
            'profile': profile,
            'clan_info': bundle.get('clan_info') if isinstance(bundle.get('clan_info'), dict) else {
                'clan_tag': clan_tag,
                'clan_name': clan_name,
                'role': '',
                'role_raw': '',
            },
            '_profile_source': 'resolved_candidate_identity',
            '_realtime_profile_fetched': False,
        }
        _log('wotb_bind_profile_hydrate_skipped', {
            'user_id': str(user_id),
            'nickname': nickname,
            'server': server,
            'account_id': str(account_id),
            'reason': 'binding_uses_resolved_identity_profile_hydrates_on_query',
        })
    bundle = _apply_rendered_clan_to_bind_bundle(bundle, profile, server=server, nickname=nickname)
    bucket[user_id] = {
        'user_id': user_id,
        'qq_display_name': str(target_display_name or context.get('sender_card') or context.get('display_name') or context.get('nickname') or user_id),
        'nickname': profile.get('nickname', nickname),
        'region': profile.get('region', server),
        'account_id': profile.get('_id', account_id),
        'player_id': str(profile.get('_id', account_id)),
        'server': profile.get('region', server),
        'bound_at': _utc_now().isoformat(),
        'last_bind_date': _today_str(),
        'binding_source': 'manual',
        'confirmed_by': str(context.get('user_id') or ''),
        'confirmed_by_role': _confirmed_by_role(str(context.get('user_id') or ''), str(user_id)),
    }
    _update_binding_snapshot(context, bucket[user_id], profile, bundle)
    _save_bindings(bindings)
    cleared = _clear_auto_pending_for_user(user_id)
    if cleared:
        _log('wotb_auto_bind_pending_cleared_after_bind', {'group_id': str(context.get('group_id') or ''), 'target_user_id': user_id, 'actor_user_id': str(context.get('user_id') or ''), 'cleared_count': cleared})
    try:
        from qq_agent_service.app.user_profile_service import update_user_wotb_binding
        update_user_wotb_binding(
            str(user_id),
            {
                'bound_nickname': str(bucket[user_id].get('nickname') or ''),
                'server': str(bucket[user_id].get('region') or ''),
                'clan_tag': str(((bundle.get('clan_info') or {}) if isinstance(bundle, dict) else {}).get('clan_tag') or ''),
            },
            group_id=str(context.get('group_id') or ''),
        )
    except Exception:
        pass
    _log('wotb_bind_canonical_nickname_used', {
        'query_raw': str(chosen.get('query_raw') or ''),
        'query_variant': str(chosen.get('nickname') or ''),
        'canonical_nickname': str(bucket[user_id].get('nickname') or ''),
        'normalized_for_compare': _normalize_identity_token(str(bucket[user_id].get('nickname') or '')),
    })
    auto_role_note = _auto_grant_role_after_bind(context, user_id, profile, bundle)
    reply = format_wotb_bind_success_reply(
        str(bucket[user_id].get('qq_display_name', user_id) or user_id),
        _format_card_identity_for_bind(context, bucket[user_id]),
        profile,
        bucket[user_id],
        bundle,
    )
    card_note = _maybe_fix_group_card_after_bind(context, user_id, bucket[user_id], bundle)
    if auto_role_note:
        reply = f"{reply}\n{auto_role_note}"[:700]
    if card_note:
        reply = f"{reply}\n{card_note}"[:700]
    return reply


def _current_group_card_for_user(context: dict[str, Any], user_id: str) -> tuple[str, str]:
    _inject()
    group_id = str((context or {}).get('group_id') or '').strip()
    uid = str(user_id or '').strip()
    if group_id and uid and group_id.isdigit() and uid.isdigit():
        try:
            client = get_snowluma_client()
            res = client.get_group_member_info(group_id, uid, no_cache=True)
            data = ((res or {}).get('body') or {}).get('data') if isinstance(res, dict) else None
            if isinstance(data, dict):
                card = str(data.get('card') or '').strip()
                nick = str(data.get('nickname') or '').strip()
                return card, nick
        except Exception as exc:
            _log('wotb_bind_card_member_info_failed', {'group_id': group_id, 'user_id': uid, 'error': str(exc)[:160]})
    if uid == str((context or {}).get('user_id') or '').strip():
        return str((context or {}).get('sender_card') or '').strip(), str((context or {}).get('nickname') or (context or {}).get('display_name') or '').strip()
    return '', ''


def _division_from_clan_tag(clan_tag: str) -> str:
    tag = str(clan_tag or '').strip().upper().replace(' ', '-')
    if tag in {'HHC', 'HHC总部'.upper(), '总部'}:
        return 'HHC总部'
    matched = re.fullmatch(r'HHC-?([A-Z])', tag)
    if matched:
        return f'{matched.group(1)}团'
    return ''


def _desired_group_card_after_bind(current_display: str, binding: dict[str, Any], bundle: dict[str, Any]) -> tuple[str, str, bool]:
    _inject()
    nickname = str((binding or {}).get('nickname') or '').strip()
    if not nickname:
        return '', 'missing_nickname', False
    try:
        parsed = parse_group_card(str(current_display or ''), expected_game_id=nickname) if str(current_display or '').strip() else {}
    except Exception as exc:
        _log('wotb_bind_card_parse_failed', {'user_id': str((binding or {}).get('user_id') or ''), 'error': str(exc)[:160]})
        parsed = {}
    if bool((parsed or {}).get('valid')):
        return '', 'already_valid', False
    division = str((parsed or {}).get('division') or '').strip()
    if division == 'unknown':
        division = ''
    if not division:
        clan = (bundle.get('clan_info') or {}) if isinstance(bundle, dict) else {}
        division = _division_from_clan_tag(str(clan.get('clan_tag') or clan.get('tag') or ''))
    if not division:
        return '', str((parsed or {}).get('reason') or 'missing_division'), True
    parts = [
        division,
        str((parsed or {}).get('role_prefix') or '').strip(),
        str((parsed or {}).get('modifier') or '').strip(),
        nickname,
    ]
    desired = ' '.join(part for part in parts if part)
    return desired[:60], str((parsed or {}).get('reason') or 'invalid_card'), True


def _maybe_fix_group_card_after_bind(context: dict[str, Any], user_id: str, binding: dict[str, Any], bundle: dict[str, Any]) -> str:
    _inject()
    group_id = str((context or {}).get('group_id') or '').strip()
    uid = str(user_id or '').strip()
    if not group_id or not uid:
        return ''
    current_card, current_nick = _current_group_card_for_user(context, uid)
    current_display = current_card or current_nick or str((binding or {}).get('qq_display_name') or '')
    desired, reason, needs_fix = _desired_group_card_after_bind(current_display, binding, bundle)
    if not needs_fix:
        _log('wotb_bind_card_fix_skipped', {'group_id': group_id, 'user_id': uid, 'reason': reason})
        return ''
    if not desired:
        nickname = str((binding or {}).get('nickname') or '').strip()
        _log('wotb_bind_card_fix_no_target', {'group_id': group_id, 'user_id': uid, 'reason': reason, 'current_card': current_card[:80], 'current_nick': current_nick[:80]})
        return f'检测到群名片暂不符合绑定账号，但缺少可确认的分团前缀；请手动改成：x团+【个性名】+{nickname}'[:180]
    if desired == current_card:
        return ''
    try:
        client = get_snowluma_client()
        res = client.set_group_card(group_id, uid, desired)
        ok = bool((res or {}).get('ok')) if isinstance(res, dict) else False
    except Exception as exc:
        ok = False
        res = {'error': str(exc)[:160]}
    _log('wotb_bind_card_fix_attempted', {'group_id': group_id, 'user_id': uid, 'reason': reason, 'old_card': current_card[:80], 'old_nick': current_nick[:80], 'new_card': desired, 'ok': ok, 'error': str((res or {}).get('error') or '')[:120] if isinstance(res, dict) else ''})
    if ok:
        return f'检测到群名片不符合绑定账号，已自动修改为：{desired}'[:180]
    return f'检测到群名片不符合绑定账号，但自动修改失败；请手动改成：{desired}'[:180]


def _auto_grant_role_after_bind(context: dict[str, Any], user_id: str, profile: dict[str, Any], bundle: dict[str, Any]) -> str:
    return sync_permissions_from_wotb_profile(
        user_id,
        profile,
        bundle,
        source='wotb_bind',
        actor_user_id=str((context or {}).get('user_id') or ''),
        group_id=str((context or {}).get('group_id') or ''),
        emit_user_note=True,
    )


def sync_permissions_from_wotb_profile(
    user_id: str,
    profile: dict[str, Any],
    bundle: dict[str, Any],
    *,
    source: str = 'wotb_query',
    actor_user_id: str | None = None,
    group_id: str | None = None,
    emit_user_note: bool = False,
) -> str:
    _inject()
    uid = str(user_id or '').strip()
    if not uid:
        return ''
    nickname = str(profile.get('nickname') or '').strip()
    server = str(profile.get('region') or '').strip().lower()
    clan = (bundle.get('clan_info') or {}) if isinstance(bundle, dict) else {}
    clan_tag = str(clan.get('clan_tag') or clan.get('tag') or '').strip()
    account_id = str(profile.get('_id') or profile.get('account_id') or '')
    _log('wotb_permission_sync_started', {
        'user_id': uid,
        'actor_user_id': str(actor_user_id or ''),
        'group_id': str(group_id or ''),
        'account_id': account_id,
        'nickname': nickname,
        'server': server,
        'clan_tag': clan_tag,
        'source': source,
        'decision': 'start',
    })

    role_raw = str(clan.get('role_raw') or clan.get('role') or '').strip()
    detected = _normalize_role_for_grant(role_raw)

    if detected == 'unknown' and clan_tag and server and nickname:
        try:
            members = fetch_clan_members(server, clan_tag)
            matched = next((m for m in members if _normalize_identity_token(str(m.get('nickname') or '')) == _normalize_identity_token(nickname)), None)
            if isinstance(matched, dict):
                detected = _normalize_role_for_grant(str(matched.get('role_raw') or ''))
        except Exception:
            pass

    if detected in {'unknown', 'member'}:
        _log('wotb_permission_sync_profile_role_detected', {'user_id': uid, 'account_id': account_id, 'nickname': nickname, 'clan_tag': clan_tag, 'clan_role': role_raw, 'detected_permission': 'none', 'source': source, 'decision': 'detect'})
    else:
        _log('wotb_permission_sync_profile_role_detected', {'user_id': uid, 'account_id': account_id, 'nickname': nickname, 'clan_tag': clan_tag, 'clan_role': role_raw, 'detected_permission': detected, 'source': source, 'decision': 'detect'})

    if not clan_tag:
        _log('wotb_permission_sync_not_managed_clan', {'user_id': uid, 'account_id': account_id, 'nickname': nickname, 'clan_tag': '', 'clan_role': role_raw, 'detected_permission': detected, 'source': source, 'reason': 'no_clan', 'decision': 'noop'})
        return ''

    cfg = _load_runtime_cfg().get('wotb_identity') if isinstance(_load_runtime_cfg(), dict) else {}
    cfg = cfg if isinstance(cfg, dict) else {}
    managed_tags = {str(x).strip().upper() for x in (cfg.get('managed_clan_tags') or []) if str(x).strip()}
    if managed_tags and str(clan_tag or '').upper() not in managed_tags:
        _log('wotb_permission_sync_not_managed_clan', {'user_id': uid, 'account_id': account_id, 'nickname': nickname, 'clan_tag': clan_tag, 'clan_role': role_raw, 'detected_permission': detected, 'source': source, 'decision': 'not_managed_clan'})
        return ''

    old_permission = str(user_role(uid) or 'normal_member')
    if is_system_master(uid):
        _log('wotb_permission_sync_noop', {'user_id': uid, 'account_id': account_id, 'nickname': nickname, 'clan_tag': clan_tag, 'clan_role': role_raw, 'detected_permission': detected, 'old_permission': old_permission, 'new_permission': old_permission, 'source': source, 'reason': 'system_master', 'decision': 'noop'})
        return ''

    # member/unknown: 不自动撤权，仅记录候选
    if detected in {'unknown', 'member'}:
        if old_permission in {'leader', 'deputy'}:
            _log('wotb_permission_sync_revocation_candidate', {'user_id': uid, 'account_id': account_id, 'nickname': nickname, 'clan_tag': clan_tag, 'clan_role': role_raw, 'detected_permission': 'none', 'old_permission': old_permission, 'new_permission': old_permission, 'source': source, 'decision': 'revocation_candidate'})
        else:
            _log('wotb_permission_sync_noop', {'user_id': uid, 'account_id': account_id, 'nickname': nickname, 'clan_tag': clan_tag, 'clan_role': role_raw, 'detected_permission': 'none', 'old_permission': old_permission, 'new_permission': old_permission, 'source': source, 'decision': 'noop'})
        # 画像仍更新识别结果
        try:
            from qq_agent_service.app.user_profile_service import load_user_profile, save_user_profile
            up = load_user_profile(uid)
            roles = up.get('roles') if isinstance(up.get('roles'), dict) else {}
            wotb = up.get('wotb') if isinstance(up.get('wotb'), dict) else {}
            roles['detected_clan_role'] = str(role_raw or detected)
            roles['detected_clan_tag'] = clan_tag
            roles['is_leader'] = (old_permission == 'leader')
            roles['is_deputy'] = (old_permission == 'deputy')
            roles['last_role_detected_at'] = _utc_now().isoformat()
            roles['last_permission_sync_source'] = source
            wotb['clan_tag'] = clan_tag
            wotb['clan_name'] = str(clan.get('clan_name') or clan.get('name') or '')[:80]
            wotb['bound_nickname'] = str(nickname or '')[:64]
            wotb['last_verified_at'] = _utc_now().isoformat()
            up['roles'] = roles
            up['wotb'] = wotb
            save_user_profile(up)
            _log('wotb_permission_sync_user_profile_updated', {'user_id': uid, 'source': source, 'decision': 'noop'})
        except Exception:
            pass
        return ''

    try:
        _log('wotb_permission_sync_decision_started', {'user_id': uid, 'nickname': nickname, 'server': server, 'clan_tag': clan_tag, 'detected_permission': detected, 'source': source, 'decision': 'evaluate'})
        note = ''
        if detected == 'leader':
            grant(uid, role='leader')
            new_permission = str(user_role(uid) or 'normal_member')
            if old_permission == 'deputy':
                _log('wotb_permission_sync_upgrade_deputy_to_leader', {'user_id': uid, 'account_id': account_id, 'nickname': nickname, 'clan_tag': clan_tag, 'clan_role': role_raw, 'detected_permission': 'leader', 'old_permission': old_permission, 'new_permission': new_permission, 'source': source, 'decision': 'upgrade'})
            elif old_permission != 'leader':
                _log('wotb_permission_sync_grant_leader', {'user_id': uid, 'account_id': account_id, 'nickname': nickname, 'clan_tag': clan_tag, 'clan_role': role_raw, 'detected_permission': 'leader', 'old_permission': old_permission, 'new_permission': new_permission, 'source': source, 'decision': 'grant'})
                note = f'检测到你是 {clan_tag} 团长，已同步团长权限喵。'
            else:
                _log('wotb_permission_sync_noop', {'user_id': uid, 'account_id': account_id, 'nickname': nickname, 'clan_tag': clan_tag, 'clan_role': role_raw, 'detected_permission': 'leader', 'old_permission': old_permission, 'new_permission': new_permission, 'source': source, 'decision': 'noop'})
            old_permission = new_permission
        if detected == 'deputy':
            if old_permission == 'leader':
                _log('wotb_permission_sync_downgrade_skipped', {'user_id': uid, 'account_id': account_id, 'nickname': nickname, 'clan_tag': clan_tag, 'clan_role': role_raw, 'detected_permission': 'deputy', 'old_permission': old_permission, 'new_permission': old_permission, 'source': source, 'decision': 'skip'})
            else:
                grant(uid, role='deputy')
                new_permission = str(user_role(uid) or 'normal_member')
                if old_permission != 'deputy':
                    _log('wotb_permission_sync_grant_deputy', {'user_id': uid, 'account_id': account_id, 'nickname': nickname, 'clan_tag': clan_tag, 'clan_role': role_raw, 'detected_permission': 'deputy', 'old_permission': old_permission, 'new_permission': new_permission, 'source': source, 'decision': 'grant'})
                    note = f'检测到你是 {clan_tag} 副团长，已同步副团长权限喵。'
                else:
                    _log('wotb_permission_sync_noop', {'user_id': uid, 'account_id': account_id, 'nickname': nickname, 'clan_tag': clan_tag, 'clan_role': role_raw, 'detected_permission': 'deputy', 'old_permission': old_permission, 'new_permission': new_permission, 'source': source, 'decision': 'noop'})
                old_permission = new_permission

        # 同步画像（身份画像，不写动态战绩缓存）
        try:
            from qq_agent_service.app.user_profile_service import load_user_profile, save_user_profile
            up = load_user_profile(uid)
            roles = up.get('roles') if isinstance(up.get('roles'), dict) else {}
            wotb = up.get('wotb') if isinstance(up.get('wotb'), dict) else {}
            current = str(user_role(uid) or 'normal_member')
            roles['detected_clan_role'] = str(role_raw or detected)
            roles['detected_clan_tag'] = clan_tag
            roles['is_leader'] = (current == 'leader')
            roles['is_deputy'] = (current == 'deputy')
            roles['last_role_detected_at'] = _utc_now().isoformat()
            roles['last_permission_sync_source'] = source
            wotb['clan_tag'] = clan_tag
            wotb['clan_name'] = str(clan.get('clan_name') or clan.get('name') or '')[:80]
            wotb['bound_nickname'] = str(nickname or '')[:64]
            wotb['last_verified_at'] = _utc_now().isoformat()
            up['roles'] = roles
            up['wotb'] = wotb
            save_user_profile(up)
            _log('wotb_permission_sync_user_profile_updated', {'user_id': uid, 'source': source, 'decision': 'sync_profile'})
        except Exception:
            pass

        return note if emit_user_note else ''
    except Exception:
        _log('wotb_permission_sync_failed', {'user_id': uid, 'account_id': account_id, 'nickname': nickname, 'clan_tag': clan_tag, 'clan_role': role_raw, 'detected_permission': detected, 'old_permission': old_permission, 'new_permission': old_permission, 'source': source, 'decision': 'failed'})
        return '我识别到你的军团职位，但权限同步暂时失败喵，稍后可联系团长处理。' if emit_user_note else ''

def _unbind_self(context: dict[str, Any]) -> str:
    _inject()
    bindings = _load_bindings()
    bucket = _get_scope_bucket(bindings, context)
    user_id = str(context.get('user_id', '') or '')
    if user_id not in bucket:
        return '你当前还没绑定 WOTB 账号喵。'
    bucket.pop(user_id, None)
    _save_bindings(bindings)
    return '已解除你的 WOTB 账号绑定喵。'

def _unbind_target(context: dict[str, Any], target_user_id: str) -> tuple[bool, bool]:
    _inject()
    bindings = _load_bindings()
    bucket = _get_scope_bucket(bindings, context)
    uid = str(target_user_id or '').strip()
    had = uid in bucket
    if had:
        bucket.pop(uid, None)
        _save_bindings(bindings)
        try:
            from qq_agent_service.app.user_profile_service import update_user_wotb_binding
            update_user_wotb_binding(uid, {'bound_nickname': '', 'server': '', 'clan_tag': ''}, group_id=str(context.get('group_id') or ''))
        except Exception:
            pass
    _clear_user_pending(context, uid)
    return had, True

def maybe_handle_unbind_command(content: str, context: dict[str, Any]) -> dict[str, Any] | None:
    _inject()
    text = str(content or '').strip()
    if not is_unbind_command(text):
        return None
    group_id = str(context.get('group_id') or '')
    actor_user_id = str(context.get('user_id') or '')
    mentions = _extract_nonbot_mentions(context, text)
    target_user_id = actor_user_id
    by_role = 'self'
    if mentions:
        target_user_id = str(mentions[0].get('user_id') or actor_user_id)
    else:
        m = re.search(r'(?<!\d)(\d{5,12})(?!\d)', text)
        if m and m.group(1) != actor_user_id:
            target_user_id = m.group(1)
    is_other = target_user_id != actor_user_id
    _log('wotb_unbind_requested', {'group_id': group_id, 'actor_user_id': actor_user_id, 'target_user_id': target_user_id, 'by_role': 'leader_or_above' if is_other else 'self'})
    _log('wotb_unbind_bypassed_chat_gate', {'group_id': group_id, 'actor_user_id': actor_user_id, 'target_user_id': target_user_id, 'by_role': 'leader_or_above' if is_other else 'self'})
    if is_other:
        if not _is_leader_or_above(actor_user_id):
            _log('wotb_unbind_other_denied', {'group_id': group_id, 'actor_user_id': actor_user_id, 'target_user_id': target_user_id, 'had_binding': bool(has_user_binding(context, target_user_id)), 'by_role': 'self'})
            return {'handled': True, 'reply': '只有团长及以上可以解除他人绑定喵。'}
        by_role = 'leader_or_above'
    had, _ = _unbind_target(context, target_user_id)
    if is_other:
        _log('wotb_unbind_other_success', {'group_id': group_id, 'actor_user_id': actor_user_id, 'target_user_id': target_user_id, 'had_binding': had, 'by_role': by_role})
        return {'handled': True, 'reply': f'已解除 @{target_user_id} 的 WOTB 账号绑定喵。' if had else f'@{target_user_id} 当前没有绑定 WOTB 账号喵。'}
    if had:
        _log('wotb_unbind_success', {'group_id': group_id, 'actor_user_id': actor_user_id, 'target_user_id': target_user_id, 'had_binding': True, 'by_role': by_role})
        return {'handled': True, 'reply': '已解除你的 WOTB 账号绑定喵。'}
    _log('wotb_unbind_no_binding', {'group_id': group_id, 'actor_user_id': actor_user_id, 'target_user_id': target_user_id, 'had_binding': False, 'by_role': by_role})
    return {'handled': True, 'reply': '你当前没有绑定 WOTB 账号喵。'}

def _admin_bind_other(context: dict[str, Any], raw_arg: str, *, allow_replace: bool, action_label: str) -> str:
    _inject()
    target_user_id, target_display_name, nickname_arg = _extract_admin_target_and_arg(context, raw_arg)
    if nickname_arg == 'multi_target':
        return '一次只能指定一个目标用户喵。'
    if target_user_id is None:
        if _looks_like_bot_mention_as_admin_target(context, raw_arg):
            return '你 @ 到的是 Alyx 自己喵，请 @要代绑的目标用户。'
        return _admin_bind_usage(action_label)
    if not nickname_arg:
        return _admin_bind_usage(action_label)
    return _bind_account(
        context,
        nickname_arg,
        target_user_id=target_user_id,
        target_display_name=target_display_name,
        allow_replace=allow_replace,
        bypass_daily_limit=allow_replace,
    )

def _admin_unbind_other(context: dict[str, Any], raw_arg: str) -> str:
    _inject()
    target_user_id, _, extra = _extract_admin_target_and_arg(context, raw_arg)
    if extra == 'multi_target':
        return '一次只能指定一个目标用户喵。'
    if target_user_id is None:
        text = str(raw_arg or '').strip()
        if text.isdigit():
            target_user_id = text
        else:
            if _looks_like_bot_mention_as_admin_target(context, raw_arg):
                return '你 @ 到的是 Alyx 自己喵，请 @要解绑的目标用户。'
            return '请用“解除WOTB绑定 <user_id>”喵，也可以 @目标用户。'
    return _delete_other_binding(context, target_user_id)

def _parse_delegate_bind_command(context: dict[str, Any], text: str) -> dict[str, Any] | None:
    _inject()
    raw = str(text or '').strip()
    prefix = next((p for p in DELEGATE_BIND_PREFIXES if raw.startswith(p)), None)
    if not prefix:
        return None
    actor_user_id = str(context.get('user_id') or '')
    bot_id = str(context.get('self_id') or context.get('bot_self_id') or '2267236706')
    mentions = _extract_nonbot_mentions(context, raw)
    bot_mentioned = any(str(m.get('user_id') or '') == bot_id for m in mentions)
    target = next((m for m in mentions if str(m.get('user_id') or '') not in {bot_id}), None)
    remainder = raw[len(prefix):].strip()
    remainder = _strip_mentions(remainder, context)
    tokens = [t for t in remainder.split() if t]
    server = None
    nickname_tokens = tokens
    if tokens:
        maybe_server = normalize_server(tokens[-1])
        if maybe_server:
            server = maybe_server
            nickname_tokens = tokens[:-1]
    if len(nickname_tokens) >= 2 and nickname_tokens[-1] == nickname_tokens[-2]:
        nickname_tokens = nickname_tokens[:-1]
    nickname = nickname_tokens[-1].strip() if nickname_tokens else ''
    return {
        'raw_content': raw,
        'prefix': prefix,
        'mentions': mentions,
        'actor_user_id': actor_user_id,
        'target_user_id': str((target or {}).get('user_id') or ''),
        'target_display': str((target or {}).get('display') or ''),
        'bot_mentioned_as_target': bot_mentioned,
        'query': nickname,
        'server': server,
    }

def _handle_delegate_bind_command(context: dict[str, Any], text: str) -> str | None:
    _inject()
    parsed = _parse_delegate_bind_command(context, text)
    if not parsed:
        return None
    message_id = str(context.get('message_id') or '')
    _log('wotb_delegate_bind_route_claimed', {'message_id': message_id, 'raw_content': parsed.get('raw_content'), 'claimed_by_skill': True})
    if message_id and _is_seen_bind_message(message_id):
        _log('wotb_delegate_bind_duplicate_message_skipped', {'message_id': message_id})
        return '该代绑指令已经处理过喵。'
    _mark_seen_bind_message(message_id)
    _log('wotb_delegate_bind_requested', parsed)
    actor_user_id = str(parsed.get('actor_user_id') or '')
    target_user_id = str(parsed.get('target_user_id') or '')
    target_display = str(parsed.get('target_display') or target_user_id)
    query = str(parsed.get('query') or '').strip()
    server = parsed.get('server')
    bot_id = str(context.get('self_id') or context.get('bot_self_id') or '2267236706')
    if not target_user_id and bool(parsed.get('bot_mentioned_as_target')):
        _log('wotb_delegate_bind_target_invalid', {'reason': 'self_mention', **parsed})
        return '不能给我自己绑定账号喵，请 @ 需要代绑的成员。'
    if not target_user_id:
        _log('wotb_delegate_bind_target_invalid', {'reason': 'missing_target', **parsed})
        return '请 @ 需要代绑的用户喵。'
    if target_user_id == bot_id:
        _log('wotb_delegate_bind_target_invalid', {'reason': 'self_mention', **parsed})
        return '不能给我自己绑定账号喵，请 @ 需要代绑的成员。'
    if not _is_leader_or_above(actor_user_id):
        _log('wotb_delegate_bind_permission_denied', {'actor_user_id': actor_user_id, 'target_user_id': target_user_id})
        return '只有团长及以上可以替他人绑定账号喵。'
    if not query:
        return '请在 @用户 后写游戏昵称喵，例如：代绑账号 @用户 LeonYellow。'
    _log('wotb_delegate_bind_parsed', {
        'message_id': message_id,
        'raw_content': parsed.get('raw_content'),
        'mentions': parsed.get('mentions'),
        'actor_user_id': actor_user_id,
        'target_user_id': target_user_id,
        'parsed_nickname': query,
        'server': server,
    })
    _log('wotb_delegate_bind_resolve_started', {'query': query, 'server': server, 'target_user_id': target_user_id})
    candidates = list(resolve_wotb_account_candidates(
        query,
        context='proxy_bind_fast',
        requester_id=actor_user_id,
        target_user_id=target_user_id,
        preferred_region=server,
        hydrate=False,
    ) or [])
    if not candidates:
        _log('wotb_delegate_bind_failed', {'reason': 'not_found', 'query': query, 'server': server})
        return '没找到这个玩家喵，请检查昵称或服务器。'
    if len(candidates) == 1:
        reply = _finalize_bind_candidate(
            context,
            target_user_id,
            candidates[0],
            target_display_name=target_display,
            allow_replace=True,
            bypass_daily_limit=True,
        )
        _log('wotb_delegate_bind_success', {'target_user_id': target_user_id, 'query': query, 'server': server, 'by_role': 'leader_or_above'})
        return reply
    _store_pending_entry(
        'bind',
        context,
        query=query,
        candidates=candidates,
        server_hint=server,
        extra={
            'operator_user_id': actor_user_id,
            'target_user_id': target_user_id,
            'target_display_name': target_display,
            'command_type': 'proxy_bind',
            'allow_replace': True,
            'bypass_daily_limit': True,
        },
    )
    _log('wotb_delegate_bind_candidates_created', {'target_user_id': target_user_id, 'query': query, 'server': server, 'candidate_count': len(candidates)})
    return format_bind_candidate_reply(candidates, confirmation_example='代绑第1个', server_example='代绑 ASIA')
