from __future__ import annotations

import json
import os
import re
import uuid
import threading
import yaml
import urllib.error
import urllib.request
import contextlib
from urllib.parse import quote
from collections import Counter
from datetime import datetime, timedelta, timezone
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as FutureTimeout
from pathlib import Path
from typing import Any

from alyx_plugin_sdk.economy import EconomyInsufficientFunds
from alyx_interaction_runtime.app.acl import grant, is_deputy_or_above, is_leader_or_above, is_system_master, role_members, user_role
from plugins.wotb.binding import get_wotb_state_root, get_wotb_bindings_path
from plugins.wotb.group_identity_gate import build_group_card_identity_index, identity_gate_check
from alyx_interaction_runtime.app.group_registry import is_feature_enabled
from alyx_interaction_runtime.app.config_service import get_service_log_root, get_state_root
from alyx_interaction_runtime.app.time_service import beijing_date_str
from alyx_interaction_runtime.app.snowluma_client import get_snowluma_client
from plugins.wotb import formatter as wotb_formatter
from plugins.wotb import pending as wotb_pending
from plugins.wotb import binding as wotb_binding
from plugins.wotb import resolver as wotb_resolver
from plugins.wotb.frontend_realtime import fetch_frontend_last_battle_quick, fetch_player_profile_frontend
from plugins.group_card_audit.runtime import parse_group_card
from plugins.wotb.blitzstars_client import (
    BlitzStarsClient,
    BlitzStarsUnavailable,
    activity_status_from_days,
    fetch_clan_member_role,
    fetch_tankopedia,
    fetch_clan_members,
    fetch_clan_profile,
    fetch_clan_recent_changes,
    normalize_server,
    search_clan_by_tag_or_name,
    search_player_by_nickname,
)

SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'alyx_interaction_runtime'
LEGACY_STATE_DIR = get_state_root() / 'wotb'
STATE_DIR = get_wotb_state_root()
LOG_PATH = get_service_log_root() / 'alyx.log'
BINDINGS_PATH = get_wotb_bindings_path()
PENDING_BIND_PATH = STATE_DIR / 'pending_bindings.json'
PENDING_QUERY_PATH = STATE_DIR / 'pending_queries.json'
PENDING_CLAN_QUERY_PATH = STATE_DIR / 'pending_clan_queries.json'
PLAYER_CACHE_PATH = STATE_DIR / 'player_id_cache.json'
CLAN_CACHE_PATH = STATE_DIR / 'clan_cache.json'
CLAN_HISTORY_PATH = STATE_DIR / 'clan_changes.json'
TANKOPEDIA_CACHE_PATH = STATE_DIR / 'tankopedia.json'
PENDING_AUTO_BIND_PATH = STATE_DIR / 'pending_auto_bindings.json'
AUTO_BIND_SUGGESTIONS_PATH = STATE_DIR / 'auto_bind_suggestions.json'
PENDING_DELEGATE_BIND_PATH = STATE_DIR / 'pending_delegate_bindings.json'
PENDING_DETAIL_QUERY_PATH = STATE_DIR / 'pending_detail_queries.json'
SEEN_BIND_MESSAGES_PATH = STATE_DIR / 'seen_bind_messages.json'
CACHE_TTL_SECONDS = 600
QUERY_PROVIDER = 'api_only'
CHAT_GATE_BOUND_FAST_PATH_DEFAULT = True
ROLE_FAILURE_TTL_SECONDS = 600
REFRESH_MIN_INTERVAL_SECONDS = 600
PENDING_TTL_SECONDS = 600
MASTER_USER_ID = '534612161'
GLOBAL_BINDINGS_KEY = 'global'
GLOBAL_CLAN_HISTORY_KEY = 'global'

QUERY_PREFIXES = ('查战绩', '查询战绩', '查wotb战绩', '查WOTB', '查询WOTB', '查坦闪', '查询坦闪', '查闪击战', '查询闪击战', '查玩家')
CLAN_QUERY_PREFIXES = ('查军团成员', '查询军团成员', '查军团', '查询军团', '查战队', '查询战队', '查clan', 'clan')
# 仅保留“查询”泛查询入口；禁用单字“查”触发，避免误触
GENERIC_QUERY_PREFIXES = ('查询',)
CLAN_REFRESH_PREFIXES = ('刷新军团',)
BIND_PREFIXES = ('绑定WOTB账号', '绑定wotb账号', '绑定闪击战账号', '绑定坦闪账号', '绑定坦克世界闪电战账号', '绑定闪电战账号', '绑定账号', '绑定')
UNBIND_COMMANDS = {'解绑WOTB账号', '解绑wotb账号', '解绑坦闪账号', '解绑闪击战账号', '解绑账号'}
MY_STATS_COMMANDS = {'我的战绩', '我的WOTB', '我的坦闪', '我的闪击战', '我的账号', '查看我的账号', '查看我的战绩'}
DETAIL_STATS_COMMANDS = {'详细战绩', '查看详细战绩', '战绩详情', '详细数据', '深度战绩', '近况', '近30天战绩', '近60天战绩', '近90天战绩', '详情战绩', '详细', '查详细战绩', '查战绩详情'}
MY_CLAN_COMMANDS = {'我的军团', '查看我的军团'}
LIST_BOUND_COMMANDS = {'查看已绑定WOTB成员', '查看已绑定wotb成员'}
INACTIVE_COMMANDS = {'查看WOTB未活跃成员', '查看wotb未活跃成员'}
CLAN_CHANGE_COMMANDS = {'查看最近军团变动'}
SUMMARY_COMMANDS = {'生成WOTB成员摘要', '生成wotb成员摘要'}
FORCE_REFRESH_PREFIXES = ('强制刷新WOTB资料', '强制刷新wotb资料')
PLAYER_FORCE_REFRESH_PREFIXES = ('强制刷新战绩', '强刷战绩', '强制刷新WOTB')
PLAYER_REFRESH_PREFIXES = ('刷新战绩', '刷新WOTB')
DELETE_BIND_PREFIXES = ('删除WOTB绑定', '删除wotb绑定')
ADMIN_BIND_PREFIXES = ('代绑WOTB账号', '代绑wotb账号', '代绑坦闪账号', '代绑账号', '给绑定WOTB账号', '给绑定坦闪账号', '给绑定账号')
DELEGATE_BIND_PREFIXES = ('代绑账号', '替他绑定账号', '给他绑定账号', '帮他绑定账号', '替', '代绑WOTB账号', '代绑wotb账号', '代绑坦闪账号', '代绑')
ADMIN_REBIND_PREFIXES = ('代换绑WOTB账号', '代换绑wotb账号', '代换绑坦闪账号', '代换绑账号', '给换绑WOTB账号', '给换绑坦闪账号', '给换绑账号', '换绑WOTB账号', '换绑wotb账号', '换绑坦闪账号', '换绑账号')
ADMIN_UNBIND_PREFIXES = ('解除WOTB绑定', '解除wotb绑定', '解除坦闪绑定', '解除账号绑定', '代解绑WOTB账号', '代解绑坦闪账号', '代解绑账号')
REFRESH_PREFIXES = ('刷新我的战绩', '刷新我的WOTB', '刷新WOTB', '刷新战绩')
COMPARE_REFRESH_PREFIXES = ('刷新对比', '强制对比', '刷新战绩对比')
STRICT_WOTB_NICKNAME_PATTERN = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_.\-]{1,31}$')
REFRESH_IDENTITY_INDEX_COMMANDS = {'刷新群身份索引'}
AUTO_BIND_CONFIRM_PATTERNS = ('确认绑定', '绑定这个', '就这个', '是我的')
AUTO_BIND_PROXY_PATTERNS = ('替他确认绑定', '确认给他绑定', '帮他绑定这个')
UNBIND_KEYWORDS = ('解绑', '解除绑定', '取消绑定', '解除WOTB绑定', '解除坦闪绑定', '解绑WOTB账号', '解绑坦闪账号', '解绑闪击战账号', '解绑账号', '解除账号绑定', '取消WOTB绑定')
UNBIND_EXCLUDE_KEYWORDS = ('组队', '匹配', '权限', '禁言')
QUERY_SELECTION_PREFIXES = ('查战绩第', '查询战绩第', '查wotb第', '查WOTB第', '查坦闪第', '查闪击战第', '查第')
BIND_SELECTION_PREFIXES = ('绑定第', '绑定 ')
GENERIC_SELECTION_PREFIXES = ('选择第', '选第', '选择 ', '选 ')
MENTION_QUERY_KEYWORDS = ('战绩', 'wotb', 'WOTB', '坦闪', '闪击战')
MENTION_QUERY_ALLOWED_PHRASES = {
    '战绩', 'wotb', '坦闪', '闪击战',
    '查战绩', '查wotb', '查坦闪', '查闪击战',
    '看看战绩', '看看wotb', '看看坦闪', '看看闪击战',
    '查询战绩', '查询wotb', '查询坦闪', '查询闪击战',
    '战绩查询', 'wotb查询',
    '的战绩', '的wotb', '的坦闪', '的闪击战',
}
SERVER_TOKENS = ('asia', 'eu', 'na', 'ru', '亚服', '亚洲服', '欧服', '美服', '俄服', 'cn', '国服')
COMPARE_KEYWORDS = ('对比', '比较', '战绩对比', '谁更强', '谁厉害', '谁更猛', '谁更适合')
COMPARE_SEPARATORS = ('和', '跟', 'vs')
WOTB_COMPARE_EXPLICIT_PREFIXES = ('对比战绩', '战绩对比', '比较战绩', '对比玩家', '比较玩家', '对比账号', '比较账号', '对比wotb', '比较wotb')
WOTB_STATS_SIGNAL_WORDS = ('战绩', '数据', '胜率', '场均', 'wn8', 'winrate8', 'blitzstars', '玩家', '账号', 'wotb', '坦闪战绩')
TANK_COMPARE_HINTS = ('坦克', '几级车', '车', 't62a', 'obj140', 'obj.140', 'is7', 'e100', 'progetto', 'batchat', 'grille15', 'dbv152')
TANK_COMPARE_PATTERN = re.compile(r'\b(?:t\d{2,3}[a-z]?|obj\.?\d{2,4}|is\d|e\d{2,3}|progetto\d*|batchat|grille\d+|dbv\d+|140|62a)\b', re.I)
SELF_COMPARE_OPERANDS = {'我', '自己', '本人', '我的账号', '我的战绩'}
QQ_CFG_PATH = SERVICE_ROOT / 'config' / 'config.yaml'
CARD_ID_CANDIDATE_PATTERN = re.compile(r'[A-Za-z0-9_.\-/]{3,40}')
CARD_NOTE_STRIP_PATTERN = re.compile(r'[\(（\[【].*?[\)）\]】]')
CARD_PREFIX_DIVISION_PATTERN = re.compile(r'^(?:[A-Z]团|HHC总部|HHC|总部)')
CARD_PREFIX_ROLE_PATTERN = re.compile(r'^(?:[A-Z]团长|[A-Z]团副|HHC总部团长|HHC总部副团|总部团长|总部副团|HHC团长|HHC副团|军团长|副军团长|军团副)')
CARD_ID_STOPWORDS = {'hhc', 'asia', 'eu', 'na', 'ru', 'vip', 'lv100', 'lv99', 'lv'}

_REALTIME_EXECUTOR = ThreadPoolExecutor(max_workers=4)
_INFLIGHT_LOCK = threading.Lock()
_INFLIGHT: dict[str, Future] = {}
_PROFILE_SERVICE: Any | None = None
_ECONOMY_SERVICE: Any | None = None
_MODEL_TASK_SUBMITTER: Any | None = None
_FRONTEND_TIMEOUT_BASIC_MS = 7000
_FRONTEND_TIMEOUT_DETAIL_MS = 10000
_API_TIMEOUT_MS = 20000
_TOTAL_TIMEOUT_BASIC_MS = 25000
WOTB_QUERY_PURPOSE_DAILY_FAST = 'daily_fast'
WOTB_QUERY_PURPOSE_JOIN_REVIEW_AUTHORITATIVE = 'join_review_authoritative'


def configure_profile_service(profile_service: Any | None) -> None:
    global _PROFILE_SERVICE
    _PROFILE_SERVICE = profile_service


def configure_economy_service(economy_service: Any | None) -> None:
    """Install the narrow economy provider used by WoTB daily-pass policy."""
    global _ECONOMY_SERVICE
    _ECONOMY_SERVICE = economy_service


def configure_model_task_submitter(model_task_submitter: Any | None) -> None:
    """Install AIR MCP as the sole owner for WoTB model-assisted tasks."""
    global _MODEL_TASK_SUBMITTER
    _MODEL_TASK_SUBMITTER = model_task_submitter


def sync_wotb_external_identity(
    *,
    user_id: str,
    binding: dict[str, Any],
    group_id: str = '',
) -> dict[str, Any]:
    if _PROFILE_SERVICE is None:
        raise RuntimeError('wotb profile service is not configured')
    account_id = str(binding.get('account_id') or binding.get('player_id') or '').strip()
    if not account_id:
        return {}
    aliases = [
        str(binding.get('qq_display_name') or '').strip(),
        str(binding.get('nickname') or '').strip(),
    ]
    return _PROFILE_SERVICE.set_user_external_identity(
        user_id=user_id,
        provider='wotb',
        external_id=account_id,
        aliases=aliases,
        group_id=str(group_id or ''),
    )


def remove_wotb_external_identity(*, user_id: str) -> dict[str, Any]:
    if _PROFILE_SERVICE is None:
        raise RuntimeError('wotb profile service is not configured')
    return _PROFILE_SERVICE.unlink_user_external_identity(
        user_id=user_id,
        provider='wotb',
    )


def _normalize_profile_query_purpose(purpose: str | None) -> str:
    value = str(purpose or '').strip().lower()
    if value in {WOTB_QUERY_PURPOSE_JOIN_REVIEW_AUTHORITATIVE, 'join_review', 'admission_review'}:
        return WOTB_QUERY_PURPOSE_JOIN_REVIEW_AUTHORITATIVE
    return WOTB_QUERY_PURPOSE_DAILY_FAST


def _purpose_requires_rendered_profile(purpose: str) -> bool:
    return _normalize_profile_query_purpose(purpose) == WOTB_QUERY_PURPOSE_JOIN_REVIEW_AUTHORITATIVE


def _profile_api_step(step: str, server: str, account_id: int | str, fn: Any) -> Any:
    t0 = _utc_now()
    try:
        result = fn()
    except Exception as exc:
        _log('wotb_profile_api_step_failed', {
            'step': step,
            'server': str(server or ''),
            'account_id': str(account_id or ''),
            'elapsed_ms': int((_utc_now() - t0).total_seconds() * 1000),
            'error_type': type(exc).__name__,
            'error': str(exc)[:300],
        })
        raise
    _log('wotb_profile_api_step_succeeded', {
        'step': step,
        'server': str(server or ''),
        'account_id': str(account_id or ''),
        'elapsed_ms': int((_utc_now() - t0).total_seconds() * 1000),
    })
    return result


def _clan_has_identity(clan_info: dict[str, Any]) -> bool:
    return bool(clan_info.get('clan_id') or clan_info.get('clan_tag'))


def _merge_clan_role_result(clan_info: dict[str, Any], role_result: dict[str, Any], *, default_source: str) -> None:
    clan_info.update({
        'clan_id': role_result.get('clan_id') or clan_info.get('clan_id'),
        'clan_tag': role_result.get('clan_tag') or clan_info.get('clan_tag'),
        'clan_name': role_result.get('clan_name') or clan_info.get('clan_name'),
        'role': role_result.get('role'),
        'role_raw': role_result.get('role_raw'),
        'joined_at': role_result.get('joined_at'),
        'role_source': role_result.get('source') or default_source,
        'role_fetched_at': role_result.get('fetched_at'),
        'role_error': '',
    })


def _api_build_profile(server: str, account_id: int | str, top_tank_limit: int = 0, include_role: bool = True) -> dict[str, Any]:
    with BlitzStarsClient() as client:
        if include_role:
            profile = _profile_api_step('player_profile', server, account_id, lambda: client.fetch_player_profile(server, account_id))
        else:
            profile = _profile_api_step('wg_account_profile', server, account_id, lambda: client.fetch_wg_account_profile(server, account_id))
        resolved_account_id = profile.get('_id') or account_id
        clan_info = _profile_api_step('player_clan_info', server, resolved_account_id, lambda: client.fetch_player_clan_info(profile))
        cached_role = _binding_role_snapshot_for_account(resolved_account_id, server)
        role_result: dict[str, Any] | None = None
        if not _clan_has_identity(clan_info):
            role_result = _profile_api_step(
                'clan_accountinfo',
                server,
                resolved_account_id,
                lambda: client.fetch_clan_member_role(server, None, resolved_account_id),
            )
            if role_result.get('ok'):
                _merge_clan_role_result(clan_info, role_result, default_source='wg/clans/accountinfo')
        if _clan_has_identity(clan_info) and include_role:
            if role_result is None:
                role_result = _profile_api_step(
                    'clan_member_role',
                    server,
                    resolved_account_id,
                    lambda: client.fetch_clan_member_role(server, clan_info.get('clan_id') or clan_info.get('clan_tag'), resolved_account_id),
                )
            if role_result.get('ok'):
                _merge_clan_role_result(clan_info, role_result, default_source='blitzstars')
            elif _binding_role_snapshot_matches_current_clan(cached_role, clan_info):
                for key, value in cached_role.items():
                    if value not in (None, ''):
                        clan_info[key] = value
            else:
                clan_info.update({
                    'role': clan_info.get('role') or None,
                    'role_raw': clan_info.get('role_raw') or None,
                    'joined_at': clan_info.get('joined_at') or None,
                    'role_source': 'unavailable',
                    'role_fetched_at': datetime.now(timezone.utc).isoformat(),
                    'role_error': role_result.get('error') or 'role_not_found',
                })
        elif _clan_has_identity(clan_info):
            _log('wotb_profile_api_step_skipped', {
                'step': 'clan_member_role',
                'server': str(server or ''),
                'account_id': str(resolved_account_id or account_id),
                'reason': 'daily_fast_profile_uses_core_profile_only',
            })
        result = {
            'profile': profile,
            'recent_activity': _profile_api_step('recent_activity', server, resolved_account_id, lambda: client.fetch_player_recent_activity(profile)),
            'clan_info': clan_info,
            'period_stats': {'30d': None, '60d': None, '90d': None},
            'top_tanks': [],
        }
        if int(top_tank_limit or 0) > 0:
            with contextlib.suppress(Exception):
                result['period_stats'] = _profile_api_step('period_stats', server, resolved_account_id, lambda: client.fetch_player_period_stats(resolved_account_id))
            with contextlib.suppress(Exception):
                result['top_tanks'] = _profile_api_step('top_tanks', server, resolved_account_id, lambda: client.fetch_player_top_tanks(resolved_account_id, limit=top_tank_limit))
        return result


class WotbCommandError(Exception):
    pass


def _log(event_type: str, payload: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


_NEWS_THREAD: threading.Thread | None = None
_NEWS_STOP = threading.Event()


def _news_loop(config: dict[str, Any], bridge: Any) -> None:
    from plugins.wotb.news_watcher import check_once, configure_framework_bridge

    configure_framework_bridge(bridge)

    initial_delay = max(0, int(config.get('initial_delay_seconds') or 30))
    interval = max(60, int(config.get('poll_interval_seconds') or 300))
    _log('wotb_news_watch_started', {'enabled': True, 'initial_delay_seconds': initial_delay, 'poll_interval_seconds': interval})
    if _NEWS_STOP.wait(initial_delay):
        _log('wotb_news_watch_stopped', {'reason': 'shutdown_before_first_run'})
        return
    while not _NEWS_STOP.is_set():
        try:
            result = check_once()
            _log('wotb_news_watch_checked', {
                'ok': bool(result.get('ok')),
                'new_items': int(result.get('new_items') or 0),
                'sent': int(result.get('sent') or 0),
                'processed_count': len(result.get('processed') or []),
            })
        except Exception as exc:
            _log('wotb_news_watch_failed', {'error_type': exc.__class__.__name__, 'error': str(exc)[:200]})
        if _NEWS_STOP.wait(interval):
            break
    _log('wotb_news_watch_stopped', {'reason': 'shutdown'})


def start_news_watcher(config: dict[str, Any] | None = None, *, bridge: Any) -> dict[str, Any]:
    global _NEWS_THREAD
    cfg = dict(config or {})
    if not bool(cfg.get('enabled', False)):
        return {'started': False, 'reason': 'disabled'}
    if _NEWS_THREAD and _NEWS_THREAD.is_alive():
        return {'started': False, 'reason': 'already_running'}
    _NEWS_STOP.clear()
    _NEWS_THREAD = threading.Thread(target=_news_loop, args=(cfg, bridge), name='wotb-news-watch', daemon=True)
    _NEWS_THREAD.start()
    return {'started': True}


def stop_news_watcher() -> None:
    _NEWS_STOP.set()


def _get_trace_id(context: dict[str, Any] | None) -> str:
    ctx = context or {}
    tid = str(ctx.get('_wotb_trace_id') or '').strip()
    if tid:
        return tid
    mid = str(ctx.get('message_id') or '').strip()
    tid = mid if mid else f"wotb-{uuid.uuid4().hex[:12]}"
    ctx['_wotb_trace_id'] = tid
    return tid


def _trace_payload(context: dict[str, Any] | None, **kwargs: Any) -> dict[str, Any]:
    ctx = context or {}
    payload = {
        'trace_id': _get_trace_id(ctx),
        'message_id': str(ctx.get('message_id') or ''),
        'group_id': str(ctx.get('group_id') or ''),
        'sender_user_id': str(ctx.get('user_id') or ''),
    }
    payload.update(kwargs)
    return payload


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return default


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(path)


def _load_runtime_cfg() -> dict[str, Any]:
    try:
        data = yaml.safe_load(QQ_CFG_PATH.read_text(encoding='utf-8')) or {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _snowluma_api_call(path: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    client = get_snowluma_client()
    res = client.call_api(path, payload, timeout=10)
    body = res.get('body') if isinstance(res.get('body'), dict) else None
    return body if isinstance(body, dict) else None


def _lookup_group_member_card(group_id: str, target_user_id: str) -> tuple[str, str]:
    if not group_id or not target_user_id:
        return '', ''
    data = _snowluma_api_call('/get_group_member_info', {'group_id': int(group_id), 'user_id': int(target_user_id), 'no_cache': False}) or {}
    _log('wotb_mentioned_user_member_info_response', {
        'group_id': group_id,
        'target_user_id': target_user_id,
        'http_status': 200 if data else 0,
        'retcode': data.get('retcode') if isinstance(data, dict) else None,
        'has_data': isinstance(data.get('data'), dict) if isinstance(data, dict) else False,
        'has_card': bool(str(((data.get('data') or {}) if isinstance(data.get('data'), dict) else {}).get('card') or '')),
        'has_nickname': bool(str(((data.get('data') or {}) if isinstance(data.get('data'), dict) else {}).get('nickname') or '')),
    })
    body = data.get('data', {}) if isinstance(data.get('data'), dict) else {}
    card = str(body.get('card') or '').strip()
    nickname = str(body.get('nickname') or '').strip()
    if card or nickname:
        return card, nickname
    data2 = _snowluma_api_call('/get_group_member_info', {'group_id': int(group_id), 'user_id': int(target_user_id), 'no_cache': True}) or {}
    body2 = data2.get('data', {}) if isinstance(data2.get('data'), dict) else {}
    return str(body2.get('card') or '').strip(), str(body2.get('nickname') or '').strip()


def _lookup_group_member_list(group_id: str) -> list[dict[str, Any]]:
    if not group_id:
        return []
    data = _snowluma_api_call('/get_group_member_list', {'group_id': int(group_id)}) or {}
    body = data.get('data', []) if isinstance(data.get('data'), list) else []
    return [x for x in body if isinstance(x, dict)]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value or ''))
    except Exception:
        return None


def _ensure_wotb_storage_migrated() -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    for filename in ('bindings.json', 'pending_bindings.json', 'pending_queries.json', 'pending_clan_queries.json', 'player_cache.json', 'clan_cache.json', 'clan_changes.json', 'tankopedia.json'):
        new_path = STATE_DIR / filename
        legacy_path = LEGACY_STATE_DIR / filename
        if new_path.exists() or not legacy_path.exists():
            continue
        try:
            new_path.write_text(legacy_path.read_text(encoding='utf-8'), encoding='utf-8')
            _log('wotb_storage_migrated', {'from': str(legacy_path), 'to': str(new_path)})
        except Exception as exc:
            _log('wotb_storage_migration_failed', {'from': str(legacy_path), 'to': str(new_path), 'error': str(exc)[:300]})


_ensure_wotb_storage_migrated()


def _today_str() -> str:
    return _utc_now().date().isoformat()


def _fmt_date(ts: int | float | None) -> str:
    if not ts:
        return '暂无'
    try:
        return datetime.fromtimestamp(float(ts), timezone.utc).date().isoformat()
    except Exception:
        return '暂无'


def _role_display(role: Any, role_raw: Any = None) -> str:
    mapping = {
        'commander': '团长 / Commander',
        'deputy commander': '副团长 / Deputy Commander',
        'executive officer': '副团长 / Deputy Commander',
        'executive_officer': '副团长 / Deputy Commander',
        'private': '成员 / Private',
    }
    token = str(role or role_raw or '').strip()
    if not token:
        return '暂无'
    return mapping.get(token.lower(), token)


def _days_since(ts: int | float | None) -> int | None:
    if not ts:
        return None
    try:
        delta = _utc_now() - datetime.fromtimestamp(float(ts), timezone.utc)
        return max(0, delta.days)
    except Exception:
        return None


def _fmt_int(value: Any, default: str = '暂无') -> str:
    try:
        if value is None:
            return default
        return f'{int(round(float(value))):,}'
    except Exception:
        return default


def _fmt_float(value: Any, digits: int = 2, suffix: str = '', default: str = '暂无') -> str:
    try:
        if value is None:
            return default
        return f'{float(value):.{digits}f}{suffix}'
    except Exception:
        return default


WOTB_STATS_DAILY_PASS_COST = 1
WOTB_STATS_DAILY_PASS_TX_TYPE = 'wotb_stats_daily_pass'
WOTB_STATS_DAILY_PASS_REASON_PREFIX = '战绩查询日通行'


def _wotb_stats_pass_day(context: dict[str, Any] | None = None) -> str:
    try:
        return str(beijing_date_str()).strip()
    except Exception:
        return _utc_now().strftime('%Y-%m-%d')


def _has_wotb_stats_daily_pass(user_id: str, day: str) -> bool:
    uid = str(user_id or '').strip()
    d = str(day or '').strip()
    if not uid or not d:
        return False
    reason_prefix = f'{WOTB_STATS_DAILY_PASS_REASON_PREFIX}：{d}'
    service = _ECONOMY_SERVICE
    if service is None:
        raise RuntimeError('wotb_economy_service_unavailable')
    return bool(service.has_user_transaction(
        uid,
        tx_type=WOTB_STATS_DAILY_PASS_TX_TYPE,
        reason_prefix=reason_prefix,
        limit=80,
    ))


def _ensure_wotb_stats_daily_pass(context: dict[str, Any], *, feature: str = 'WOTB 战绩查询') -> tuple[str | None, str]:
    user_id = str((context or {}).get('user_id') or '').strip()
    group_id = str((context or {}).get('group_id') or '').strip()
    if not user_id:
        return '缺少用户身份，暂时不能扣除功勋喵。', ''
    day = _wotb_stats_pass_day(context)
    try:
        if _has_wotb_stats_daily_pass(user_id, day):
            return None, ''
    except Exception:
        return '功勋服务暂不可用，暂时不能确认今日战绩查询通行状态喵。', ''
    service = _ECONOMY_SERVICE
    if service is None:
        return '功勋服务暂不可用，暂时不能扣除战绩查询通行费喵。', ''
    try:
        wallet, tx = service.deduct_merit(
            user_id,
            WOTB_STATS_DAILY_PASS_COST,
            f'{WOTB_STATS_DAILY_PASS_REASON_PREFIX}：{day}（{feature}）',
            'wotb_stats',
            tx_type=WOTB_STATS_DAILY_PASS_TX_TYPE,
        )
    except EconomyInsufficientFunds:
        return f'今日战绩查询需要 {WOTB_STATS_DAILY_PASS_COST} 功勋喵，鹿管签到或参与活动可获得功勋。', ''
    except Exception:
        return '功勋服务暂不可用，暂时不能扣除战绩查询通行费喵。', ''
    wallet_available = int(wallet.get('available', 0) or 0)
    _log('wotb_stats_daily_pass_charged', {'group_id': group_id, 'user_id': user_id, 'date': day, 'amount': WOTB_STATS_DAILY_PASS_COST, 'feature': feature, 'wallet_available': wallet_available, 'tx_id': str(tx.get('tx_id') or '')})
    return None, f'已扣除 {WOTB_STATS_DAILY_PASS_COST} 功勋用于今日战绩查询通行，剩余 {wallet_available} 功勋。今日后续 WOTB 战绩查询不再重复扣除。'


def _append_wotb_stats_daily_pass_notice(reply, notice: str):
    text = str(notice or '').strip()
    if not text:
        return reply
    if isinstance(reply, dict):
        updated = dict(reply)
        updated['reply'] = (str(updated.get('reply') or '').rstrip() + '\n\n' + text).strip()
        return updated
    return (str(reply or '').rstrip() + '\n\n' + text).strip()


def _with_wotb_stats_daily_pass(context: dict[str, Any], query_fn, *, feature: str = 'WOTB 战绩查询'):
    reply = query_fn()
    if isinstance(reply, dict):
        ok = bool(str(reply.get('reply') or '').strip())
    else:
        ok = bool(str(reply or '').strip())
    if not ok:
        return reply
    charge_error, charge_notice = _ensure_wotb_stats_daily_pass(context, feature=feature)
    if charge_error:
        return charge_error
    return _append_wotb_stats_daily_pass_notice(reply, charge_notice)


def _safe_int(value: Any) -> int | None:
    try:
        return int(value)
    except Exception:
        return None


def _safe_float(value: Any) -> float | None:
    try:
        return float(value)
    except Exception:
        return None


def _normalize_identity_token(value: str) -> str:
    text = str(value or '').strip().lower()
    text = re.sub(r'[_./\-\s]+', '', text)
    return re.sub(r'[^a-z0-9]', '', text)


def _call_snowluma(path: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    from alyx_interaction_runtime.app.snowluma_client import get_snowluma_client
    result = get_snowluma_client().call_api(path, payload, timeout=12)
    return result.get('body') if result.get('ok') and isinstance(result.get('body'), dict) else None


def _resolve_sender_card(context: dict[str, Any]) -> str:
    card = str(context.get('sender_card') or '').strip()
    if card:
        return card
    group_id = str(context.get('group_id') or '').strip()
    user_id = str(context.get('user_id') or '').strip()
    if not group_id or not user_id or not group_id.isdigit() or not user_id.isdigit():
        return str(context.get('nickname') or context.get('display_name') or '').strip()
    try:
        res = _call_snowluma('/get_group_member_info', {'group_id': int(group_id), 'user_id': int(user_id), 'no_cache': True})
    except Exception as exc:
        # Member metadata enriches the raw inbound event; it is not an
        # authentication dependency.  Preserve the caller's fallback identity
        # so a transient adapter failure reaches the normal card guidance.
        _log('chat_gate_member_card_lookup_failed', {
            'group_id': group_id,
            'user_id': user_id,
            'error_type': exc.__class__.__name__,
        })
        return str(context.get('nickname') or context.get('display_name') or '').strip()
    data = res.get('data') if isinstance(res, dict) else None
    if isinstance(data, dict):
        got = str(data.get('card') or '').strip()
        if got:
            return got
        nick = str(data.get('nickname') or '').strip()
        if nick:
            return nick
    return str(context.get('nickname') or context.get('display_name') or '').strip()


def _region_label(region: str) -> str:
    region = str(region or '').lower()
    return {'asia': 'ASIA', 'eu': 'EU', 'na': 'NA', 'com': 'NA', 'ru': 'RU'}.get(region, region.upper() or 'UNKNOWN')


def _scope_id(context: dict[str, Any] | None) -> str:
    group_id = str((context or {}).get('group_id', '') or '').strip()
    if group_id:
        return f'group:{group_id}'
    user_id = str((context or {}).get('user_id', '') or '').strip()
    return f'private:{user_id or "unknown"}'


def _pending_key(context: dict[str, Any]) -> str:
    return wotb_pending.pending_key(context)



def _is_leader_or_above(user_id: str | None) -> bool:
    return is_leader_or_above(user_id)


def _confirmed_by_role(actor_user_id: str, target_user_id: str) -> str:
    if actor_user_id == target_user_id:
        return 'self'
    if is_system_master(actor_user_id):
        return 'system_master'
    if _is_leader_or_above(actor_user_id):
        return 'leader_or_above'
    return 'unknown'


def _load_bindings() -> dict[str, Any]:
    wotb_binding.configure(globals())
    return wotb_binding._load_bindings()



def has_user_binding(context: dict[str, Any] | None, user_id: str | None) -> bool:
    wotb_binding.configure(globals())
    return wotb_binding.has_user_binding(context, user_id)



def is_bind_command_text(text: str) -> bool:
    s = str(text or '').strip()
    if any(s.startswith(p) for p in BIND_PREFIXES):
        return True
    if any(s.startswith(p) for p in ADMIN_BIND_PREFIXES + ADMIN_REBIND_PREFIXES + ADMIN_UNBIND_PREFIXES):
        return True
    if _parse_delegate_bind_command({}, s) or _looks_like_bind_selection(s):
        return True
    return s in UNBIND_COMMANDS


def is_unbind_command(text: str) -> bool:
    s = str(text or '').strip()
    if not s:
        return False
    compact = re.sub(r'\s+', '', s)
    if any(k in compact for k in UNBIND_EXCLUDE_KEYWORDS):
        return False
    if re.match(r'^解除@?.{1,80}绑定$', compact):
        return True
    if compact in {re.sub(r'\s+', '', x) for x in UNBIND_COMMANDS}:
        return True
    return any(k in compact for k in UNBIND_KEYWORDS)


def _load_pending_auto_bindings() -> dict[str, Any]:
    return wotb_pending.load_pending_auto_bindings(load_json=_load_json, pending_auto_bind_path=PENDING_AUTO_BIND_PATH)



def _save_pending_auto_bindings(data: dict[str, Any]) -> None:
    wotb_pending.save_pending_auto_bindings(data, save_json=_save_json, pending_auto_bind_path=PENDING_AUTO_BIND_PATH)



def _load_auto_bind_suggestions() -> dict[str, Any]:
    data = _load_json(AUTO_BIND_SUGGESTIONS_PATH, {})
    return data if isinstance(data, dict) else {}


def _save_auto_bind_suggestions(data: dict[str, Any]) -> None:
    _save_json(AUTO_BIND_SUGGESTIONS_PATH, data)


def _auto_key(group_id: str, user_id: str) -> str:
    return f'{str(group_id or "").strip()}:{str(user_id or "").strip()}'


def _purge_expired_auto_pending(data: dict[str, Any]) -> dict[str, Any]:
    return wotb_pending.purge_expired_auto_pending(data, parse_iso=_parse_iso, utc_now=_utc_now)



def _extract_card_game_id(context: dict[str, Any]) -> str:
    sender_card = str(context.get('sender_card') or '').strip()
    nickname = str(context.get('nickname') or context.get('display_name') or '').strip()
    card = sender_card or nickname
    if not card:
        return ''
    try:
        parsed = parse_group_card(card) or {}
    except Exception:
        parsed = {}
    gid = str(parsed.get('game_id') or '').strip()
    suffix_note = str(parsed.get('suffix_note') or '').strip() if isinstance(parsed, dict) else ''
    if gid:
        _log('chat_gate_card_game_id_extracted', {
            'raw_card': card,
            'game_id_raw': gid,
            'suffix_note_present': bool(suffix_note),
            'normalized_game_id': _normalize_identity_token(gid),
        })
        if suffix_note:
            _log('group_card_suffix_note_stripped', {'raw_card': card, 'game_id_raw': gid, 'suffix_note_present': True, 'normalized_game_id': _normalize_identity_token(gid)})
    return gid


def _strip_suffix_notes(text: str) -> str:
    return CARD_NOTE_STRIP_PATTERN.sub(' ', str(text or ''))


def parse_card_prefix(card: str) -> dict[str, Any]:
    raw = str(card or '').strip()
    text = _strip_suffix_notes(raw).strip()
    role = CARD_PREFIX_ROLE_PATTERN.match(text)
    if role:
        rp = str(role.group(0) or '')
        division = rp[:2] if re.match(r'^[A-Z]团', rp) else ('HHC总部' if rp.startswith(('HHC', '总部')) else '军团')
        return {'prefix_valid': True, 'division': division, 'role_prefix': rp}
    div = CARD_PREFIX_DIVISION_PATTERN.match(text)
    if div:
        d = str(div.group(0) or '')
        return {'prefix_valid': True, 'division': ('HHC总部' if d in {'HHC', '总部'} else d), 'role_prefix': ''}
    return {'prefix_valid': False, 'division': '', 'role_prefix': ''}


def extract_game_id_candidates_from_card(card: str) -> list[str]:
    raw = str(card or '').strip()
    text = _strip_suffix_notes(raw)
    vals: list[str] = []
    for m in CARD_ID_CANDIDATE_PATTERN.findall(text):
        # Preserve leading/trailing underscores: WOTB nicknames like
        # _BA_Ushio_Noa_ are valid and must not be normalized to BA_Ushio_Noa.
        t = str(m or '').strip().strip('-./')
        if not t:
            continue
        if re.search(r'[\u4e00-\u9fff]', t):
            continue
        if len(t) < 3 or len(t) > 40:
            continue
        low = t.lower()
        if low in CARD_ID_STOPWORDS:
            continue
        vals.append(t)
    uniq: list[str] = []
    seen: set[str] = set()
    for v in vals:
        k = _normalize_identity_token(v)
        if not k or k in seen:
            continue
        seen.add(k)
        uniq.append(v)
    return uniq


def _extract_card_division(context: dict[str, Any]) -> str:
    sender_card = str(context.get('sender_card') or '').strip()
    nickname = str(context.get('nickname') or context.get('display_name') or '').strip()
    card = sender_card or nickname
    if not card:
        return ''
    try:
        parsed = parse_group_card(card) or {}
    except Exception:
        parsed = {}
    return str(parsed.get('division') or '').strip()


def _binding_clan_tag(binding: dict[str, Any]) -> str:
    clan = binding.get('clan') if isinstance(binding.get('clan'), dict) else {}
    return str(clan.get('clan_tag') or clan.get('tag') or '').strip()


def _chat_gate_bound_fast_path_enabled(cfg: dict[str, Any]) -> bool:
    if 'bound_account_fast_path' in cfg:
        return bool(cfg.get('bound_account_fast_path'))
    if 'sync_clan_check_for_bound_accounts' in cfg:
        return not bool(cfg.get('sync_clan_check_for_bound_accounts'))
    return CHAT_GATE_BOUND_FAST_PATH_DEFAULT


def _chat_gate_division_warn_from_snapshot(
    *,
    cfg: dict[str, Any],
    group_id: str,
    user_id: str,
    division: str,
    actual_clan_tag: str,
) -> tuple[bool, str]:
    mapping = cfg.get('division_clan_map') if isinstance(cfg.get('division_clan_map'), dict) else {}
    policy = str(cfg.get('clan_mismatch_policy') or 'warn').strip().lower()
    allowed_tags = mapping.get(division) if isinstance(mapping, dict) else None
    _log('chat_gate_division_clan_check_snapshot', {
        'group_id': group_id,
        'user_id': user_id,
        'division': division,
        'actual_clan_tag': actual_clan_tag,
        'decision': 'check',
    })
    if isinstance(allowed_tags, list) and division and actual_clan_tag:
        allowed_set = {str(x) for x in allowed_tags}
        if actual_clan_tag not in allowed_set:
            _log('chat_gate_division_clan_mismatch_snapshot', {
                'group_id': group_id,
                'user_id': user_id,
                'division': division,
                'actual_clan_tag': actual_clan_tag,
                'decision': policy,
            })
            if policy == 'deny':
                return False, '你的群名片分团和游戏账号当前所属军团不一致喵，请先修改名片或联系团长处理。'
            return True, '你的群名片分团和游戏账号当前所属军团不一致喵，请确认是否需要修改名片或重新绑定。'
    return True, ''


def is_identity_bypass_command_text(text: str) -> bool:
    t = str(text or '').strip()
    if not t:
        return True
    if is_bind_command_text(t):
        return True
    if is_unbind_command(t):
        return True
    if _is_auto_bind_confirmation_text(t):
        return True
    return False


def _is_auto_bind_confirmation_text(text: str) -> bool:
    """Return true only for explicit auto-bind confirmation commands.

    This must be anchored to the whole user text.  A broad substring check makes
    ordinary chat such as “群友都是我的家人” look like the confirmation phrase
    “是我的”, which bypasses normal chat routing and triggers binding replies.
    """
    compact = re.sub(r'\s+', '', str(text or '').strip())
    if not compact:
        return False
    return bool(re.fullmatch(
        r'(?:'
        r'确认绑定(?:第?[一二三四五六七八九十0-9]+个?)?'
        r'|绑定这个(?:账号)?'
        r'|就这个(?:账号)?'
        r'|是我的(?:账号)?'
        r'|替@?[^\s，,。！？!?；;:：]{1,80}确认绑定(?:第?[一二三四五六七八九十0-9]+个?)?'
        r'|替他确认绑定(?:第?[一二三四五六七八九十0-9]+个?)?'
        r'|确认给他绑定(?:第?[一二三四五六七八九十0-9]+个?)?'
        r'|帮他绑定这个(?:账号)?'
        r')',
        compact,
    ))


def chat_gate_wotb_identity_check(context: dict[str, Any], content: str) -> dict[str, Any]:
    group_id = str(context.get('group_id') or '')
    user_id = str(context.get('user_id') or '')
    _log('chat_gate_wotb_identity_started', {'group_id': group_id, 'user_id': user_id})
    sender_card = _resolve_sender_card(context)
    _log('chat_gate_card_raw_seen', {'group_id': group_id, 'user_id': user_id, 'has_sender_card': bool(str(context.get('sender_card') or '').strip()), 'resolved_from': 'sender_card' if str(context.get('sender_card') or '').strip() else 'member_info_or_nickname'})
    prefix = parse_card_prefix(sender_card)
    _log('group_card_prefix_validated', {'group_id': group_id, 'user_id': user_id, 'prefix_valid': bool(prefix.get('prefix_valid')), 'division': str(prefix.get('division') or ''), 'role_prefix': str(prefix.get('role_prefix') or '')})
    candidates_text = extract_game_id_candidates_from_card(sender_card)
    _log('group_card_game_id_candidates_extracted', {'group_id': group_id, 'user_id': user_id, 'candidate_count': len(candidates_text), 'prefix_valid': bool(prefix.get('prefix_valid'))})
    if not candidates_text:
        _log('chat_gate_card_game_id_not_found', {'group_id': group_id, 'user_id': user_id, 'decision': 'deny'})
        return {'allowed': False, 'reply': '我没能从你的群名片里识别出游戏ID喵，请把群名片改成：x团+【个性名】+游戏昵称。', 'decision': 'deny'}

    bound = _find_binding_for_user({'group_id': group_id, 'user_id': user_id}, user_id) or {}
    bound_game_id = str(bound.get('nickname') or '')

    if not bool(prefix.get('prefix_valid')):
        _log('group_card_prefix_invalid', {'group_id': group_id, 'user_id': user_id, 'candidate_count': len(candidates_text)})
        _log('chat_gate_card_id_found_but_prefix_invalid', {'group_id': group_id, 'user_id': user_id, 'matched_game_id': candidates_text[0]})
        if not bound_game_id:
            hits: list[tuple[str, list[dict[str, Any]], bool]] = []
            for token in candidates_text:
                _log('group_card_candidate_lookup_started', {'group_id': group_id, 'user_id': user_id, 'card_game_id': token})
                rows = _search_candidates(token, None)
                used_norm = False
                if not rows:
                    retry_name = re.sub(r'[^A-Za-z0-9]', '', token)
                    if retry_name and retry_name != token:
                        rows = _search_candidates(retry_name, None)
                        if rows:
                            used_norm = True
                            _log('chat_gate_wotb_lookup_retry_normalized', {'group_id': group_id, 'user_id': user_id, 'card_game_id': token, 'normalized_retry': retry_name})
                if rows:
                    _log('group_card_candidate_lookup_success', {'group_id': group_id, 'user_id': user_id, 'card_game_id': token, 'count': len(rows)})
                    hits.append((token, rows, used_norm))
                else:
                    _log('group_card_candidate_lookup_failed', {'group_id': group_id, 'user_id': user_id, 'card_game_id': token})
            if len(hits) == 1 and hits[0][1]:
                chosen = hits[0][1][0]
                wotb_binding.configure(globals())
                reply = wotb_binding._finalize_bind_candidate(context, user_id, chosen)
                _log('chat_gate_card_prefix_invalid_autobind_applied', {
                    'group_id': group_id,
                    'user_id': user_id,
                    'card_game_id': str(hits[0][0] or ''),
                    'decision': 'auto_bind_and_fix_card',
                })
                return {'allowed': False, 'reply': reply, 'decision': 'auto_bind'}
        return {'allowed': False, 'reply': f'我识别到了你的游戏ID：{candidates_text[0]}，但你的群名片开头没有合法分团/职务前缀喵，请改成：x团+【个性名】+游戏昵称。', 'decision': 'deny'}
    if bound_game_id:
        bn = _normalize_identity_token(bound_game_id)
        hit = next((c for c in candidates_text if _normalize_identity_token(c) == bn), '')
        if not hit:
            _log('chat_gate_bound_account_mismatch', {'group_id': group_id, 'user_id': user_id, 'bound_game_id': bound_game_id, 'decision': 'deny'})
            return {'allowed': False, 'reply': '你的群名片游戏ID与绑定账号不一致喵，请先修改名片或重新绑定。', 'decision': 'deny'}
        _log('group_card_bound_id_found_in_candidates', {'group_id': group_id, 'user_id': user_id, 'matched_game_id': hit})
        card_game_id = hit
        runtime_cfg = _load_runtime_cfg()
        cfg = runtime_cfg.get('wotb_identity') if isinstance(runtime_cfg, dict) else {}
        cfg = cfg if isinstance(cfg, dict) else {}
        if _chat_gate_bound_fast_path_enabled(cfg):
            division = _extract_card_division(context)
            actual_clan_tag = _binding_clan_tag(bound)
            allowed, warn = _chat_gate_division_warn_from_snapshot(
                cfg=cfg,
                group_id=group_id,
                user_id=user_id,
                division=division,
                actual_clan_tag=actual_clan_tag,
            )
            if not allowed:
                return {'allowed': False, 'reply': warn, 'decision': 'deny'}
            _log('chat_gate_bound_account_fast_path_allowed', {
                'group_id': group_id,
                'user_id': user_id,
                'card_game_id': card_game_id,
                'bound_game_id': bound_game_id,
                'actual_clan_tag': actual_clan_tag,
                'division': division,
                'decision': 'allow',
            })
            if warn:
                return {'allowed': True, 'warn': warn, 'decision': 'warn'}
            return {'allowed': True, 'decision': 'allow'}
        candidates = _search_candidates(card_game_id, None)
        if not candidates:
            retry_name = re.sub(r'[^A-Za-z0-9]', '', card_game_id)
            if retry_name and retry_name != card_game_id:
                _log('chat_gate_wotb_lookup_retry_normalized', {'group_id': group_id, 'user_id': user_id, 'card_game_id': card_game_id, 'normalized_retry': retry_name})
                candidates = _search_candidates(retry_name, None)
        _log('chat_gate_bound_account_match', {'group_id': group_id, 'user_id': user_id, 'card_game_id': card_game_id, 'bound_game_id': bound_game_id, 'decision': 'allow'})
    else:
        hits: list[tuple[str, list[dict[str, Any]], bool]] = []
        for token in candidates_text:
            _log('group_card_candidate_lookup_started', {'group_id': group_id, 'user_id': user_id, 'card_game_id': token})
            rows = _search_candidates(token, None)
            used_norm = False
            if not rows:
                retry_name = re.sub(r'[^A-Za-z0-9]', '', token)
                if retry_name and retry_name != token:
                    rows = _search_candidates(retry_name, None)
                    if rows:
                        used_norm = True
                        _log('chat_gate_wotb_lookup_retry_normalized', {'group_id': group_id, 'user_id': user_id, 'card_game_id': token, 'normalized_retry': retry_name})
            if rows:
                _log('group_card_candidate_lookup_success', {'group_id': group_id, 'user_id': user_id, 'card_game_id': token, 'count': len(rows)})
                hits.append((token, rows, used_norm))
            else:
                _log('group_card_candidate_lookup_failed', {'group_id': group_id, 'user_id': user_id, 'card_game_id': token})
        if not hits:
            _log('chat_gate_wotb_lookup_failed', {'group_id': group_id, 'user_id': user_id, 'card_game_id': candidates_text[0], 'decision': 'deny'})
            return {
                'allowed': False,
                'reply': (
                    f'我从你的群名片里识别到游戏ID：{candidates_text[0]}，但 BlitzStars 暂时搜不到这个昵称喵。\n'
                    '请先确认游戏ID是否正确，并发送：@Alyx 绑定WOTB账号 你的游戏昵称\n'
                    '绑定成功后再和我聊天喵。'
                ),
                'decision': 'deny',
                'reply_type': 'bind_required_after_not_found',
            }
        if len(hits) > 1:
            _log('chat_gate_multiple_card_id_candidates', {'group_id': group_id, 'user_id': user_id, 'candidate_count': len(hits), 'decision': 'deny'})
            lines = ['我在你的名片里识别到多个可用游戏ID喵，请明确一个后再试：']
            for i, (t, _, _) in enumerate(hits[:3], 1):
                lines.append(f'{i}. {t}')
            return {'allowed': False, 'reply': '\n'.join(lines), 'decision': 'deny'}
        card_game_id, candidates, _ = hits[0]
        _log('chat_gate_card_game_id_extracted', {'group_id': group_id, 'user_id': user_id, 'card_game_id': card_game_id})
        _log('chat_gate_unbound_auto_bind_suggested', {'group_id': group_id, 'user_id': user_id, 'card_game_id': card_game_id, 'decision': 'auto_bind'})
        reply = suggest_auto_bind_for_unbound(context, content, preferred_game_id=card_game_id)
        return {'allowed': False, 'reply': reply, 'decision': 'auto_bind'}

    _log('chat_gate_wotb_lookup_success', {'group_id': group_id, 'user_id': user_id, 'card_game_id': card_game_id, 'count': len(candidates)})

    binding = _find_binding_for_user({'group_id': group_id, 'user_id': user_id}, user_id) or {}
    bound_game_id = str(binding.get('nickname') or '')

    cfg = _load_runtime_cfg().get('wotb_identity') if isinstance(_load_runtime_cfg(), dict) else {}
    cfg = cfg if isinstance(cfg, dict) else {}
    mapping = cfg.get('division_clan_map') if isinstance(cfg.get('division_clan_map'), dict) else {}
    policy = str(cfg.get('clan_mismatch_policy') or 'warn').strip().lower()
    division = _extract_card_division(context)
    actual_clan_tag = ''
    if candidates:
        actual_clan_tag = str(((candidates[0].get('clan') or {}).get('tag') if isinstance(candidates[0].get('clan'), dict) else '') or '')
    _log('chat_gate_division_clan_check', {'group_id': group_id, 'user_id': user_id, 'division': division, 'actual_clan_tag': actual_clan_tag, 'decision': 'check'})
    allowed_tags = mapping.get(division) if isinstance(mapping, dict) else None
    if isinstance(allowed_tags, list) and division:
        allowed_set = {str(x) for x in allowed_tags}
        if actual_clan_tag and actual_clan_tag not in allowed_set:
            _log('chat_gate_division_clan_mismatch', {'group_id': group_id, 'user_id': user_id, 'division': division, 'actual_clan_tag': actual_clan_tag, 'decision': policy})
            if policy == 'deny':
                return {'allowed': False, 'reply': '你的群名片分团和游戏账号当前所属军团不一致喵，请先修改名片或联系团长处理。', 'decision': 'deny'}
            return {'allowed': True, 'warn': '你的群名片分团和游戏账号当前所属军团不一致喵，请确认是否需要修改名片或重新绑定。', 'decision': 'warn'}
        _log('chat_gate_division_clan_match', {'group_id': group_id, 'user_id': user_id, 'division': division, 'actual_clan_tag': actual_clan_tag, 'decision': 'allow'})
    else:
        _log('chat_gate_division_clan_unknown_mapping', {'group_id': group_id, 'user_id': user_id, 'division': division, 'actual_clan_tag': actual_clan_tag, 'decision': 'warn'})

    _log('chat_gate_identity_allowed', {'group_id': group_id, 'user_id': user_id, 'card_game_id': card_game_id, 'bound_game_id': bound_game_id, 'actual_clan_tag': actual_clan_tag, 'division': division, 'decision': 'allow'})
    return {'allowed': True, 'decision': 'allow'}


def _summary_line_from_bundle(bundle: dict[str, Any]) -> dict[str, str]:
    profile = bundle.get('profile') or {}
    stats_all = ((profile.get('statistics') or {}).get('all') or {})
    stats_special = ((profile.get('statistics') or {}).get('special') or {})
    clan = bundle.get('clan_info') if isinstance(bundle.get('clan_info'), dict) else {}
    return {
        'nickname': str(profile.get('nickname') or ''),
        'server': _region_label(str(profile.get('region', '') or '')),
        'battles': _fmt_int(stats_all.get('battles')),
        'winrate': _fmt_float(stats_special.get('winrate'), 1, '%'),
        'avg_damage': _fmt_int(stats_special.get('dpb')),
        'clan': str(clan.get('clan_tag') or clan.get('tag') or '暂无'),
    }


def _parse_candidate_index(text: str) -> int:
    token = _extract_selection_token(text)
    if token and str(token).isdigit():
        try:
            return max(1, int(str(token)))
        except Exception:
            pass
    m = re.search(r'第\s*(\d+)\s*个', str(text or ''))
    if not m:
        return 1
    try:
        return max(1, int(m.group(1)))
    except Exception:
        return 1


def maybe_handle_auto_bind_confirmation(content: str, context: dict[str, Any]) -> dict[str, Any] | None:
    wotb_binding.configure(globals())
    return wotb_binding.maybe_handle_auto_bind_confirmation(content, context)



def suggest_auto_bind_for_unbound(context: dict[str, Any], content: str = '', preferred_game_id: str = '') -> str:
    wotb_binding.configure(globals())
    return wotb_binding.suggest_auto_bind_for_unbound(context, content, preferred_game_id)



def _suggest_autobind_for_mentioned_unbound(context: dict[str, Any], mention: dict[str, str]) -> str:
    group_id = str(context.get('group_id') or '').strip()
    actor_user_id = str(context.get('user_id') or '').strip()
    target_user_id = str(mention.get('user_id') or '').strip()
    if not is_deputy_or_above(actor_user_id):
        _log('wotb_query_mentioned_user_unbound', {'group_id': group_id, 'actor_user_id': actor_user_id, 'target_user_id': target_user_id, 'actor_role': 'normal', 'required_role': 'deputy_or_above', 'allowed': False})
        return '这个用户还没有绑定 WOTB 账号喵，请让 TA 发送 @Alyx 绑定WOTB账号 游戏昵称。'

    _log('wotb_query_mentioned_user_unbound', {'group_id': group_id, 'actor_user_id': actor_user_id, 'target_user_id': target_user_id, 'actor_role': ('leader' if is_leader_or_above(actor_user_id) else 'deputy'), 'required_role': 'deputy_or_above', 'allowed': True})
    _log('wotb_query_mentioned_user_card_lookup_started', {'group_id': group_id, 'actor_user_id': actor_user_id, 'target_user_id': target_user_id, 'source': 'leader_query_unbound_member'})
    card, nickname = _lookup_group_member_card(group_id, target_user_id)
    if not card and not nickname:
        return '这个用户还没有绑定 WOTB 账号喵，而且我暂时读取不到 TA 的群名片。'
    _log('wotb_query_mentioned_user_card_lookup_success', {'group_id': group_id, 'actor_user_id': actor_user_id, 'target_user_id': target_user_id, 'target_card': card[:80], 'source': 'leader_query_unbound_member'})

    fake_ctx = dict(context)
    fake_ctx['user_id'] = target_user_id
    fake_ctx['sender_card'] = card
    fake_ctx['nickname'] = nickname
    fake_ctx['display_name'] = mention.get('display') or nickname or target_user_id
    game_id = _extract_card_game_id(fake_ctx)
    if not game_id:
        _log('wotb_query_mentioned_user_autobind_suggestion_failed', {'group_id': group_id, 'actor_user_id': actor_user_id, 'target_user_id': target_user_id, 'reason': 'card_game_id_missing', 'source': 'leader_query_unbound_member'})
        return '这个用户还没有绑定 WOTB 账号喵，我暂时没能从 TA 的群名片识别出游戏ID。'

    _log('wotb_query_mentioned_user_autobind_suggestion_started', {'group_id': group_id, 'actor_user_id': actor_user_id, 'target_user_id': target_user_id, 'card_game_id': game_id, 'required_role': 'deputy_or_above', 'allowed': True, 'source': 'leader_query_unbound_member'})
    lookup = resolve_wotb_player(game_id, server=None, force_refresh=False, broad_search=True)
    candidates = list(lookup.get('candidates') or [])
    if not candidates:
        _log('wotb_query_mentioned_user_autobind_suggestion_failed', {'group_id': group_id, 'actor_user_id': actor_user_id, 'target_user_id': target_user_id, 'card_game_id': game_id, 'candidate_count': 0, 'source': 'leader_query_unbound_member'})
        return f'这个用户还没有绑定 WOTB 账号喵。我从 TA 的群名片识别到游戏ID：{game_id}，但 BlitzStars 暂时搜不到这个昵称。'

    packed: list[dict[str, Any]] = []
    for c in candidates[:5]:
        server = normalize_server(str(c.get('region', '') or c.get('server', ''))) or 'asia'
        nickname_c = str(c.get('canonical_nickname') or c.get('nickname') or game_id)
        account_id = int(c.get('account_id') or c.get('_id') or c.get('player_id') or 0)
        if not account_id:
            continue
        with contextlib.suppress(Exception):
            bundle = _build_profile_bundle(server, nickname_c, account_id)
            packed.append({'nickname': nickname_c, 'server': server, 'player_id': str(account_id), 'account_id': account_id, 'region': server, 'summary': _summary_line_from_bundle(bundle)})
    if not packed:
        return f'这个用户还没有绑定 WOTB 账号喵。我从 TA 的群名片识别到游戏ID：{game_id}，但 BlitzStars 暂时搜不到这个昵称。'

    key = _auto_key(group_id, target_user_id)
    pending_all = _purge_expired_auto_pending(_load_pending_auto_bindings())
    now = _utc_now()
    pending_all[key] = {
        'group_id': group_id,
        'target_user_id': target_user_id,
        'target_display_name': str(mention.get('display') or nickname or target_user_id),
        'requested_by_user_id': actor_user_id,
        'card_game_id': game_id,
        'candidates': packed,
        'created_at': now.isoformat(),
        'expires_at': (now + timedelta(minutes=10)).isoformat(),
        'source': 'leader_query_unbound_member',
    }
    _save_pending_auto_bindings(pending_all)
    _log('wotb_query_mentioned_user_autobind_suggestion_created', {'group_id': group_id, 'actor_user_id': actor_user_id, 'target_user_id': target_user_id, 'card_game_id': game_id, 'candidate_count': len(packed), 'source': 'leader_query_unbound_member', 'required_role': 'deputy_or_above', 'allowed': True})

    first = packed[0].get('summary', {}) if isinstance(packed[0].get('summary'), dict) else {}
    if len(packed) == 1:
        return (
            f"这个用户还没有绑定 WOTB 账号喵。\n我从 TA 的群名片识别到游戏ID：{game_id}，并查到：\n\n"
            f"{first.get('nickname','未知')} / {first.get('server','ASIA')}\n"
            f"所属军团：{first.get('clan','暂无')}\n"
            f"场次：{first.get('battles','暂无')}\n"
            f"胜率：{first.get('winrate','暂无')}\n"
            f"平均伤害：{first.get('avg_damage','暂无')}\n"
            f"WN8：{first.get('wn8','暂无')}\n\n"
            "如需绑定给该用户，请由本人回复“确认绑定”，或由副团长及以上发送：\n替 @用户 确认绑定"
        )
    return '这个用户还没有绑定 WOTB 账号喵。已识别到多个候选，请发送：替 @用户 确认绑定第1个'


def _save_bindings(data: dict[str, Any]) -> None:
    wotb_binding.configure(globals())
    return wotb_binding._save_bindings(data)



def _get_scope_bucket(bindings: dict[str, Any], context: dict[str, Any] | None) -> dict[str, Any]:
    scope = GLOBAL_BINDINGS_KEY
    bucket = bindings.setdefault(scope, {})
    if not isinstance(bucket, dict):
        bucket = {}
        bindings[scope] = bucket
    return bucket


def _get_scope_bindings(context: dict[str, Any] | None) -> dict[str, Any]:
    return _get_scope_bucket(_load_bindings(), context)


def _load_clan_history() -> dict[str, Any]:
    data = _load_json(CLAN_HISTORY_PATH, {})
    if not isinstance(data, dict):
        return {GLOBAL_CLAN_HISTORY_KEY: []}
    if GLOBAL_CLAN_HISTORY_KEY in data and isinstance(data.get(GLOBAL_CLAN_HISTORY_KEY), list):
        return data
    merged: list[dict[str, Any]] = []
    for _, changes in data.items():
        if not isinstance(changes, list):
            continue
        merged.extend([x for x in changes if isinstance(x, dict)])
    merged.sort(key=lambda item: str(item.get('detected_at', '') or ''))
    return {GLOBAL_CLAN_HISTORY_KEY: merged[-200:]}



def _load_pending(kind: str) -> dict[str, Any]:
    return wotb_pending.load_pending(kind, load_json=_load_json, pending_bind_path=PENDING_BIND_PATH, pending_query_path=PENDING_QUERY_PATH, pending_clan_query_path=PENDING_CLAN_QUERY_PATH)



def _load_pending_entry(kind: str, context: dict[str, Any]) -> tuple[dict[str, Any] | None, bool]:
    return wotb_pending.load_pending_entry(kind, context, load_json=_load_json, parse_iso=_parse_iso, utc_now=_utc_now, pending_ttl_seconds=PENDING_TTL_SECONDS, pending_bind_path=PENDING_BIND_PATH, pending_query_path=PENDING_QUERY_PATH, pending_clan_query_path=PENDING_CLAN_QUERY_PATH, save_json=_save_json)



def _store_pending_entry(kind: str, context: dict[str, Any], *, query: str, candidates: list[dict[str, Any]], server_hint: str | None = None, extra: dict[str, Any] | None = None) -> None:
    wotb_pending.store_pending_entry(kind, context, query=query, candidates=candidates, server_hint=server_hint, extra=extra, load_json=_load_json, save_json=_save_json, utc_now=_utc_now, pending_bind_path=PENDING_BIND_PATH, pending_query_path=PENDING_QUERY_PATH, pending_clan_query_path=PENDING_CLAN_QUERY_PATH)



def _clear_pending_entry(kind: str, context: dict[str, Any]) -> None:
    wotb_pending.clear_pending_entry(kind, context, load_json=_load_json, save_json=_save_json, pending_bind_path=PENDING_BIND_PATH, pending_query_path=PENDING_QUERY_PATH, pending_clan_query_path=PENDING_CLAN_QUERY_PATH)



def _load_pending_delegate_bindings() -> dict[str, Any]:
    return wotb_pending.load_pending_delegate_bindings(load_json=_load_json, pending_delegate_bind_path=PENDING_DELEGATE_BIND_PATH)



def _save_pending_delegate_bindings(data: dict[str, Any]) -> None:
    wotb_pending.save_pending_delegate_bindings(data, save_json=_save_json, pending_delegate_bind_path=PENDING_DELEGATE_BIND_PATH)


def _detail_context_group_key(context: dict[str, Any]) -> str:
    return str(context.get('group_id') or '').strip()



def _detail_query_bundle_snapshot(bundle: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(bundle, dict):
        return {}
    snapshot: dict[str, Any] = {}
    for key in ('profile', 'recent_activity', 'clan_info', 'period_stats', 'top_tanks', '_profile_source', '_field_sources', '_realtime_fetched_at'):
        value = bundle.get(key)
        if value in (None, ''):
            continue
        try:
            json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            continue
        snapshot[key] = value
    return snapshot


def _store_detail_query_context(context: dict[str, Any], *, nickname: str, server: str, player_id: str, source: str, bundle: dict[str, Any] | None = None) -> None:
    group_id = _detail_context_group_key(context)
    user_id = str(context.get('user_id') or '').strip()
    player_name = str(nickname or '').strip()
    if not user_id or not player_name:
        return
    now = _utc_now()
    payload = {
        'group_id': group_id,
        'user_id': user_id,
        'conversation_scope': 'group' if group_id else 'private',
        'player_name': player_name,
        'nickname_hint': player_name,
        'server': str(normalize_server(str(server or '')) or 'asia'),
        'player_id': str(player_id or ''),
        'account_id': str(player_id or ''),
        'source': str(source or ''),
        'created_at': now.isoformat(),
        'expires_at': (now + timedelta(seconds=PENDING_TTL_SECONDS)).isoformat(),
    }
    bundle_snapshot = _detail_query_bundle_snapshot(bundle)
    if bundle_snapshot:
        payload['bundle_snapshot'] = bundle_snapshot
    wotb_pending.store_detail_query(group_id, user_id, payload, load_json=_load_json, save_json=_save_json, pending_detail_query_path=PENDING_DETAIL_QUERY_PATH)
    _log('wotb_detail_query_context_stored', {'group_id': group_id, 'user_id': user_id, 'player_name': payload['player_name'], 'server': payload['server'], 'source': payload['source'], 'conversation_scope': payload['conversation_scope']})


def _load_detail_query_context(context: dict[str, Any]) -> tuple[dict[str, Any] | None, bool]:
    group_id = _detail_context_group_key(context)
    user_id = str(context.get('user_id') or '').strip()
    if not user_id:
        return None, False
    item, expired = wotb_pending.load_detail_query(group_id, user_id, load_json=_load_json, save_json=_save_json, parse_iso=_parse_iso, utc_now=_utc_now, pending_detail_query_path=PENDING_DETAIL_QUERY_PATH)
    return item, expired


def _detail_query_snapshot_bundle(pending: dict[str, Any] | None, *, nickname: str, server: str, player_id: str) -> dict[str, Any] | None:
    if not isinstance(pending, dict):
        return None
    snapshot = pending.get('bundle_snapshot')
    if not isinstance(snapshot, dict):
        return None
    profile = snapshot.get('profile') if isinstance(snapshot.get('profile'), dict) else {}
    if not profile:
        return None
    expected_id = str(player_id or pending.get('account_id') or '').strip()
    snapshot_id = str(profile.get('_id') or profile.get('account_id') or '').strip()
    if expected_id and snapshot_id and expected_id != snapshot_id:
        return None
    out = dict(snapshot)
    profile = dict(profile)
    profile.setdefault('nickname', nickname)
    profile.setdefault('region', normalize_server(str(server or '')) or 'asia')
    if expected_id and not profile.get('_id'):
        profile['_id'] = expected_id
    out['profile'] = profile
    out.setdefault('period_stats', {})
    out.setdefault('top_tanks', [])
    out.setdefault('recent_activity', {})
    out.setdefault('clan_info', {})
    return out



def _load_seen_bind_messages() -> dict[str, Any]:
    data = _load_json(SEEN_BIND_MESSAGES_PATH, {})
    return data if isinstance(data, dict) else {}


def _mark_seen_bind_message(message_id: str) -> None:
    if not message_id:
        return
    seen = _load_seen_bind_messages()
    now_iso = _utc_now().isoformat()
    seen[message_id] = {'seen_at': now_iso}
    cutoff = _utc_now() - timedelta(days=2)
    cleaned: dict[str, Any] = {}
    for mid, payload in seen.items():
        if not isinstance(payload, dict):
            continue
        ts = _parse_iso(str(payload.get('seen_at') or ''))
        if ts and ts < cutoff:
            continue
        cleaned[mid] = payload
    _save_json(SEEN_BIND_MESSAGES_PATH, cleaned)


def _is_seen_bind_message(message_id: str) -> bool:
    if not message_id:
        return False
    seen = _load_seen_bind_messages()
    return message_id in seen


def _cache_key(server: str, nickname: str, account_id: int | str | None = None) -> str:
    if account_id:
        return f'{str(server).lower()}:{str(account_id)}'
    return f'{str(server).lower()}:{str(nickname).lower()}'


def _load_cache() -> dict[str, Any]:
    return wotb_resolver.load_cache(load_json=_load_json, player_cache_path=PLAYER_CACHE_PATH)



def _save_cache(data: dict[str, Any]) -> None:
    wotb_resolver.save_cache(data, save_json=_save_json, player_cache_path=PLAYER_CACHE_PATH)



def _load_clan_cache() -> dict[str, Any]:
    return wotb_resolver.load_clan_cache(load_json=_load_json, clan_cache_path=CLAN_CACHE_PATH)



def _save_clan_cache(data: dict[str, Any]) -> None:
    wotb_resolver.save_clan_cache(data, save_json=_save_json, clan_cache_path=CLAN_CACHE_PATH)



def _clan_cache_key(server: str, clan_id_or_tag: int | str) -> str:
    return f"{str(server or '').lower()}:{str(clan_id_or_tag or '').lower()}"


def _clan_cache_get(server: str, clan_id_or_tag: int | str, *, force_refresh: bool = False) -> dict[str, Any] | None:
    return wotb_resolver.clan_cache_get(server, clan_id_or_tag, force_refresh=force_refresh, load_clan_cache_fn=_load_clan_cache, parse_iso=_parse_iso, utc_now=_utc_now, log=_log)



def _clan_cache_set(server: str, clan_id_or_tag: int | str, payload: dict[str, Any]) -> None:
    wotb_resolver.clan_cache_set(server, clan_id_or_tag, payload, load_clan_cache_fn=_load_clan_cache, save_clan_cache_fn=_save_clan_cache, utc_now=_utc_now)



def _cache_get(server: str, nickname: str, account_id: int | str | None = None) -> dict[str, Any] | None:
    cached = wotb_resolver.cache_get(server, nickname, account_id, load_cache_fn=_load_cache, cache_key_fn=_cache_key, utc_now=_utc_now, cache_ttl_seconds=CACHE_TTL_SECONDS)
    if cached:
        _log('wotb_identity_cache_used_for_account_id_only', {'server': server, 'nickname': nickname, 'account_id': str(account_id or '')})
    return cached



def _binding_role_snapshot_for_account(account_id: int | str, server: str | None = None) -> dict[str, Any]:
    aid = str(account_id or '').strip()
    normalized_server = normalize_server(str(server or '')) if server else None
    if not aid:
        return {}
    try:
        bindings = _load_bindings()
    except Exception:
        return {}
    for bucket in bindings.values() if isinstance(bindings, dict) else []:
        if not isinstance(bucket, dict):
            continue
        for row in bucket.values():
            if not isinstance(row, dict) or str(row.get('account_id') or row.get('player_id') or '').strip() != aid:
                continue
            if normalized_server and normalize_server(str(row.get('region') or row.get('server') or '')) != normalized_server:
                continue
            clan = row.get('clan') if isinstance(row.get('clan'), dict) else {}
            if not clan:
                continue
            role = str(clan.get('role') or '').strip()
            role_raw = str(clan.get('role_raw') or role).strip()
            clan_tag = str(clan.get('clan_tag') or clan.get('tag') or '').strip()
            clan_name = str(clan.get('clan_name') or clan.get('name') or '').strip()
            if role or clan_tag or clan_name:
                return {
                    'clan_tag': clan_tag,
                    'clan_name': clan_name,
                    'role': role or None,
                    'role_raw': role_raw or None,
                    'joined_at': clan.get('joined_at'),
                    'role_source': 'binding_snapshot',
                    'role_fetched_at': str(clan.get('role_fetched_at') or row.get('bound_at') or ''),
                    'role_error': '',
                }
    return {}


def _binding_role_snapshot_matches_current_clan(cached_role: dict[str, Any], clan_info: dict[str, Any]) -> bool:
    if not isinstance(cached_role, dict) or not isinstance(clan_info, dict):
        return False
    cached_tag = str(cached_role.get('clan_tag') or '').strip().upper()
    current_tag = str(clan_info.get('clan_tag') or '').strip().upper()
    if cached_tag and current_tag:
        return cached_tag == current_tag
    cached_name = str(cached_role.get('clan_name') or '').strip().lower()
    current_name = str(clan_info.get('clan_name') or '').strip().lower()
    if cached_name and current_name:
        return cached_name == current_name
    return False



def _fill_clan_name_from_rendered_tag(bundle: dict[str, Any], server: str) -> None:
    if not isinstance(bundle, dict):
        return
    clan_info = bundle.get('clan_info') if isinstance(bundle.get('clan_info'), dict) else {}
    tag = str(clan_info.get('clan_tag') or '').strip()
    if not tag or str(clan_info.get('clan_name') or '').strip():
        return
    profile: dict[str, Any] = {}
    with contextlib.suppress(Exception):
        candidates = search_clan_by_tag_or_name(tag, normalize_server(str(server or '')) or 'asia')
        exact = next((c for c in candidates if str(c.get('tag') or '').upper() == tag.upper()), candidates[0] if candidates else None)
        if isinstance(exact, dict):
            cid = exact.get('clan_id') or exact.get('tag') or tag
            profile = fetch_clan_profile(normalize_server(str(exact.get('server') or server or '')) or 'asia', cid) or {}
            if not profile:
                profile = exact
    name = str(profile.get('name') or '').strip()
    motto = str(profile.get('motto') or '').strip()
    if not name and not motto:
        return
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
    _log('wotb_rendered_clan_metadata_filled', {'server': str(server or ''), 'clan_tag': tag, 'clan_name': name, 'clan_motto': motto})

def _role_failure_cache_valid(clan_info: dict[str, Any]) -> bool:
    if not isinstance(clan_info, dict):
        return False
    checked_at = str(clan_info.get('role_fetched_at') or '')
    if not checked_at:
        return False
    try:
        age = (_utc_now() - datetime.fromisoformat(checked_at)).total_seconds()
    except Exception:
        return False
    return age <= ROLE_FAILURE_TTL_SECONDS and not clan_info.get('role') and str(clan_info.get('role_source') or '') == 'unavailable'


def _merge_clan_role(bundle: dict[str, Any], server: str, nickname: str, account_id: int | str, *, force_refresh: bool = False) -> dict[str, Any]:
    clan_info = bundle.setdefault('clan_info', {}) if isinstance(bundle, dict) else {}
    if not isinstance(clan_info, dict):
        clan_info = {}
        bundle['clan_info'] = clan_info
    if not clan_info.get('clan_id') and not clan_info.get('clan_tag'):
        clan_info.update({'role': None, 'role_raw': None, 'joined_at': None, 'role_source': 'unavailable', 'role_error': 'player_not_in_clan'})
        _log('wotb_clan_role_unavailable', {'server': server, 'nickname': nickname, 'account_id': str(account_id), 'reason': 'no_clan'})
        return bundle
    if not force_refresh and clan_info.get('role'):
        _log('wotb_clan_role_cached', {'server': server, 'nickname': nickname, 'account_id': str(account_id), 'role': clan_info.get('role')})
        return bundle
    if not force_refresh and _role_failure_cache_valid(clan_info):
        _log('wotb_clan_role_unavailable', {'server': server, 'nickname': nickname, 'account_id': str(account_id), 'reason': clan_info.get('role_error') or 'role_not_found'})
        return bundle
    _log('wotb_clan_role_fetch_started', {'server': server, 'nickname': nickname, 'account_id': str(account_id), 'clan_id': clan_info.get('clan_id'), 'clan_tag': clan_info.get('clan_tag')})
    result = fetch_clan_member_role(server, clan_info.get('clan_id') or clan_info.get('clan_tag'), account_id)
    if result.get('ok'):
        clan_info.update({
            'clan_tag': result.get('clan_tag') or clan_info.get('clan_tag'),
            'clan_name': result.get('clan_name') or clan_info.get('clan_name'),
            'role': result.get('role'),
            'role_raw': result.get('role_raw'),
            'joined_at': result.get('joined_at'),
            'role_source': result.get('source') or 'blitzstars',
            'role_fetched_at': result.get('fetched_at') or _utc_now().isoformat(),
            'role_error': '',
        })
        _log('wotb_clan_role_fetch_success', {'server': server, 'nickname': nickname, 'account_id': str(account_id), 'role': clan_info.get('role'), 'role_raw': clan_info.get('role_raw')})
    else:
        clan_info.update({
            'role': clan_info.get('role') or None,
            'role_raw': clan_info.get('role_raw') or None,
            'joined_at': clan_info.get('joined_at') or None,
            'role_source': 'unavailable',
            'role_fetched_at': _utc_now().isoformat(),
            'role_error': result.get('error') or 'role_not_found',
        })
        _log('wotb_clan_role_fetch_failed', {'server': server, 'nickname': nickname, 'account_id': str(account_id), 'error': clan_info.get('role_error')})
    return bundle


def _cache_set(server: str, nickname: str, account_id: int | str, data: dict[str, Any]) -> None:
    wotb_resolver.cache_set(server, nickname, account_id, data, load_cache_fn=_load_cache, save_cache_fn=_save_cache, cache_key_fn=_cache_key, utc_now=_utc_now)



def _get_tankopedia() -> dict[str, Any]:
    cached = _load_json(TANKOPEDIA_CACHE_PATH, {})
    if isinstance(cached, dict) and isinstance(cached.get('data'), dict) and cached.get('data'):
        return cached['data']
    try:
        data = fetch_tankopedia()
    except Exception:
        return {}
    _save_json(TANKOPEDIA_CACHE_PATH, {'fetched_at': _utc_now().isoformat(), 'data': data})
    return data if isinstance(data, dict) else {}


def _search_candidates(nickname: str, server: str | None = None) -> list[dict[str, Any]]:
    result = resolve_wotb_player(nickname, server=server, force_refresh=False, broad_search=True)
    return list(result.get('candidates') or [])



def _normalize_account_query_for_candidates(query: str) -> str:
    raw = str(query or '').strip()
    if not raw:
        return ''
    if _is_strict_queryable_game_nickname(raw):
        return raw
    trimmed = raw.strip('_-./ ')
    return trimmed or raw


def _candidate_battles_and_winrate(candidate: dict[str, Any]) -> tuple[int | None, float | None]:
    stats = candidate.get('statistics') if isinstance(candidate.get('statistics'), dict) else {}
    if not stats and isinstance(candidate.get('browser_profile'), dict):
        stats = candidate.get('browser_profile', {}).get('statistics') if isinstance(candidate.get('browser_profile', {}).get('statistics'), dict) else {}
    stats_all = stats.get('all') if isinstance(stats.get('all'), dict) else {}
    stats_special = stats.get('special') if isinstance(stats.get('special'), dict) else {}
    battles = _safe_int(stats_all.get('battles') if isinstance(stats_all, dict) else None)
    if battles is None:
        battles = _safe_int(stats.get('battles') if isinstance(stats, dict) else None)
    if battles is None:
        battles = _safe_int(candidate.get('battles'))
    winrate = _safe_float(stats_special.get('winrate') if isinstance(stats_special, dict) else None)
    if winrate is None:
        winrate = _safe_float(stats.get('winrate') if isinstance(stats, dict) else None)
    if winrate is None:
        winrate = _safe_float(candidate.get('winrate'))
    return battles, winrate


def _merge_candidate_stats(candidate: dict[str, Any], battles: int | None, winrate: float | None) -> dict[str, Any]:
    item = dict(candidate or {})
    stats = dict(item.get('statistics') or {}) if isinstance(item.get('statistics'), dict) else {}
    if battles is not None:
        stats['battles'] = battles
        item['battles'] = battles
    if winrate is not None:
        stats['winrate'] = winrate
        item['winrate'] = winrate
    item['statistics'] = stats
    return item


def _nickname_similarity_score(query_normalized: str, nickname_normalized: str) -> float:
    q = str(query_normalized or '').strip()
    n = str(nickname_normalized or '').strip()
    if not q or not n:
        return 0.0
    if q == n:
        return 1.0
    prefix = 0
    for qa, na in zip(q, n):
        if qa != na:
            break
        prefix += 1
    base = prefix / max(len(q), len(n), 1)
    if q in n or n in q:
        base = max(base, min(len(q), len(n)) / max(len(q), len(n), 1))
    return round(base, 4)


def _candidate_region_preference(server: str, preferred_region: str | None) -> int:
    normalized_server = normalize_server(str(server or '')) or ''
    preferred = normalize_server(str(preferred_region or '')) or ''
    if preferred:
        return 2 if normalized_server == preferred else 0
    return 1 if normalized_server == 'asia' else 0


def _materialize_account_candidate(candidate: dict[str, Any], *, raw_query: str, search_query: str, preferred_region: str | None, source_context: str) -> dict[str, Any]:
    item = dict(candidate or {})
    nickname = str(item.get('canonical_nickname') or item.get('display_nickname') or item.get('nickname') or '').strip()
    server = normalize_server(str(item.get('region') or item.get('server') or '')) or 'asia'
    account_id = _safe_int(item.get('account_id') or item.get('_id') or item.get('player_id'))
    battles, winrate = _candidate_battles_and_winrate(item)
    normalized_query = _normalize_identity_token(_normalize_account_query_for_candidates(raw_query))
    normalized_nickname = _normalize_identity_token(nickname)
    raw_exact = 1 if nickname.lower() == str(raw_query or '').strip().lower() else 0
    normalized_exact = 1 if normalized_query and normalized_nickname == normalized_query else 0
    has_battles = 1 if int(battles or 0) > 0 else 0
    region_pref = _candidate_region_preference(server, preferred_region)
    similarity = _nickname_similarity_score(normalized_query, normalized_nickname)
    score = (
        raw_exact * 1000.0
        + has_battles * 200.0
        + region_pref * 50.0
        + normalized_exact * 40.0
        + similarity * 10.0
        + min(int(battles or 0), 999999) / 1000.0
    )
    item.update({
        'nickname': nickname or str(raw_query or '').strip(),
        'canonical_nickname': nickname or str(raw_query or '').strip(),
        'display_nickname': nickname or str(raw_query or '').strip(),
        'region': server,
        'server': server,
        'account_id': account_id or item.get('account_id') or item.get('_id') or item.get('player_id'),
        '_id': account_id or item.get('_id') or item.get('account_id') or item.get('player_id'),
        'player_id': str(item.get('player_id') or account_id or item.get('_id') or item.get('account_id') or ''),
        'raw_query': str(raw_query or '').strip(),
        'search_query': str(search_query or '').strip(),
        'normalized_query': normalized_query,
        'source_context': source_context,
        'source': str(item.get('source') or item.get('matched_by') or 'wotb_search'),
        'match_type': str(item.get('match_type') or item.get('matched_by') or 'search'),
        'normalized_nickname': normalized_nickname,
        'raw_exact_match': bool(raw_exact),
        'normalized_exact_match': bool(normalized_exact),
        'has_battles': bool(has_battles),
        'region_preference': region_pref,
        'similarity': similarity,
        'score': round(score, 4),
    })
    return _merge_candidate_stats(item, battles, winrate)


def _sort_account_candidates(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        candidates,
        key=lambda item: (
            float(item.get('score') or 0.0),
            int(item.get('battles') or 0),
            1 if str(item.get('region') or '') == 'asia' else 0,
            str(item.get('nickname') or '').lower(),
        ),
        reverse=True,
    )


def _hydrate_account_candidates(candidates: list[dict[str, Any]], *, limit: int = 5, include_bundle: bool = False) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for idx, candidate in enumerate(candidates):
        item = dict(candidate or {})
        if idx < max(0, int(limit)):
            server = normalize_server(str(item.get('region') or item.get('server') or '')) or 'asia'
            nickname = str(item.get('canonical_nickname') or item.get('nickname') or '').strip()
            account_id = _safe_int(item.get('account_id') or item.get('_id') or item.get('player_id'))
            if nickname and account_id:
                try:
                    bundle = _build_profile_bundle(server, nickname, account_id, force_refresh=False)
                except Exception as exc:
                    _log('wotb_account_candidate_hydrate_failed', {
                        'nickname': nickname,
                        'server': server,
                        'account_id': str(account_id),
                        'reason': str(exc)[:160],
                    })
                    bundle = {}
                profile = bundle.get('profile') if isinstance(bundle.get('profile'), dict) else {}
                stats = (profile.get('statistics') or {}) if isinstance(profile, dict) else {}
                stats_all = (stats.get('all') or {}) if isinstance(stats.get('all'), dict) else {}
                stats_special = (stats.get('special') or {}) if isinstance(stats.get('special'), dict) else {}
                battles = _safe_int(stats_all.get('battles'))
                winrate = _safe_float(stats_special.get('winrate'))
                item = _merge_candidate_stats(item, battles, winrate)
                if profile:
                    item['nickname'] = str(profile.get('nickname') or item.get('nickname') or nickname)
                    item['canonical_nickname'] = str(profile.get('nickname') or item.get('canonical_nickname') or nickname)
                    item['display_nickname'] = str(profile.get('nickname') or item.get('display_nickname') or nickname)
                    item['region'] = normalize_server(str(profile.get('region') or item.get('region') or server)) or server
                    item['server'] = normalize_server(str(profile.get('region') or item.get('server') or server)) or server
                clan_info = bundle.get('clan_info') if isinstance(bundle.get('clan_info'), dict) else {}
                if clan_info:
                    item['clan'] = {
                        'tag': str(clan_info.get('clan_tag') or ''),
                        'name': str(clan_info.get('clan_name') or ''),
                        'role': str(clan_info.get('role') or ''),
                    }
                if include_bundle and bundle:
                    item['_profile_bundle'] = bundle
        out.append(item)
    return out


def _filter_candidates_by_region(candidates: list[dict[str, Any]], preferred_region: str | None) -> list[dict[str, Any]]:
    region = normalize_server(str(preferred_region or '')) if preferred_region else None
    if not region:
        return list(candidates or [])
    matched = [item for item in list(candidates or []) if normalize_server(str(item.get('region') or item.get('server') or '')) == region]
    return matched or list(candidates or [])


def _frontend_rendered_account_candidates(query: str, preferred_region: str | None) -> list[dict[str, Any]]:
    raw_query = str(query or '').strip()
    if not raw_query:
        return []
    servers = [normalize_server(str(preferred_region or ''))] if preferred_region else ['asia', 'eu', 'na', 'ru']
    out: list[dict[str, Any]] = []
    for server in [s for s in servers if s]:
        _log('wotb_account_candidates_frontend_fallback_started', {'query_raw': raw_query, 'server': server})
        try:
            rendered = fetch_player_profile_frontend(nickname=raw_query, server=server, timeout_ms=12000, log=_log)
        except Exception as exc:
            _log('wotb_account_candidates_frontend_fallback_failed', {'query_raw': raw_query, 'server': server, 'reason': str(exc)[:160]})
            continue
        if not isinstance(rendered, dict) or not rendered.get('ok'):
            _log('wotb_account_candidates_frontend_fallback_empty', {'query_raw': raw_query, 'server': server})
            continue
        profile = rendered.get('profile') if isinstance(rendered.get('profile'), dict) else {}
        account_id = _safe_int(profile.get('account_id') or rendered.get('account_id'))
        nickname = str(profile.get('nickname') or rendered.get('nickname') or raw_query).strip()
        region = normalize_server(str(profile.get('region') or server)) or server
        if not account_id or not nickname:
            _log('wotb_account_candidates_frontend_fallback_empty', {'query_raw': raw_query, 'server': server, 'reason': 'missing_identity'})
            continue
        clan = {
            'tag': str(profile.get('clan_tag') or ''),
            'name': str(profile.get('clan_name') or ''),
            'role': str(profile.get('clan_role') or ''),
        }
        candidate = {
            'account_id': account_id,
            '_id': account_id,
            'player_id': str(account_id),
            'nickname': nickname,
            'canonical_nickname': nickname,
            'display_nickname': nickname,
            'region': region,
            'server': region,
            'statistics': {
                'all': {'battles': _safe_int(profile.get('battles'))},
                'special': {'winrate': _safe_float(profile.get('winrate')), 'dpb': _safe_float(profile.get('avg_damage'))},
                'wn8': _safe_float(profile.get('wn8')),
            },
            'clan': clan,
            'source': 'blitzstars_frontend_rendered',
            'matched_by': 'frontend_rendered_profile',
            'match_type': 'frontend_rendered_profile',
            'browser_profile': {
                '_id': account_id,
                'nickname': nickname,
                'region': region,
                'statistics': {
                    'all': {'battles': _safe_int(profile.get('battles'))},
                    'special': {'winrate': _safe_float(profile.get('winrate')), 'dpb': _safe_float(profile.get('avg_damage'))},
                    'wn8': _safe_float(profile.get('wn8')),
                },
                'clan': clan,
            },
            'blitzstars_url': f'https://www.blitzstars.com/player/{region}/{quote(nickname)}',
        }
        _log('wotb_account_candidates_frontend_fallback_success', {'query_raw': raw_query, 'server': region, 'nickname': nickname, 'account_id': str(account_id)})
        out.append(candidate)
        break
    return out


def _should_auto_select_stats_candidate(candidates: list[dict[str, Any]], *, preferred_region: str | None = None) -> dict[str, Any] | None:
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        return None
    region = normalize_server(str(preferred_region or '')) if preferred_region else None
    top = candidates[0]
    second = candidates[1] if len(candidates) > 1 else None
    if region and normalize_server(str(top.get('region') or top.get('server') or '')) != region:
        return None
    top_score = float(top.get('score') or 0.0)
    next_score = float(second.get('score') or 0.0) if second else -1.0
    top_battles = int(top.get('battles') or 0)
    next_battles = int(second.get('battles') or 0) if second else 0
    if bool(top.get('raw_exact_match')) and top_battles > 0 and (not second or (not bool(second.get('raw_exact_match')) and (top_score - next_score >= 120.0 or next_battles == 0))):
        return top
    if bool(top.get('raw_exact_match')) and (not second or (not bool(second.get('raw_exact_match')) and top_score - next_score >= 120.0)):
        return top
    return None


def resolve_wotb_account_candidates(query: str, *, context: str, requester_id: str | None = None, target_user_id: str | None = None, preferred_region: str | None = None, hydrate: bool = True, hydrate_include_bundle: bool = False, allow_browser_profile: bool = True) -> list[dict[str, Any]]:
    raw_query = str(query or '').strip()
    canonical_query = _normalize_account_query_for_candidates(raw_query)
    normalized_preferred_region = normalize_server(str(preferred_region or '')) if preferred_region else None
    if not canonical_query:
        return []
    search_queries = [canonical_query]

    merged: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for search_query in search_queries:
        resolved = resolve_wotb_player(search_query, server=preferred_region, force_refresh=False, broad_search=True, allow_browser_profile=allow_browser_profile)
        for candidate in list(resolved.get('candidates') or []):
            item = _materialize_account_candidate(
                candidate,
                raw_query=raw_query,
                search_query=search_query,
                preferred_region=normalized_preferred_region,
                source_context=context,
            )
            candidate_identity = str(item.get('account_id') or item.get('player_id') or '')
            key = (candidate_identity, str(item.get('region') or item.get('server') or ''))
            if not all(key):
                continue
            if key in seen:
                continue
            seen.add(key)
            merged.append(item)

    if not merged and allow_browser_profile:
        for candidate in _frontend_rendered_account_candidates(canonical_query, normalized_preferred_region):
            item = _materialize_account_candidate(
                candidate,
                raw_query=raw_query,
                search_query=canonical_query,
                preferred_region=normalized_preferred_region,
                source_context=context,
            )
            candidate_identity = str(item.get('account_id') or item.get('player_id') or '')
            key = (candidate_identity, str(item.get('region') or item.get('server') or ''))
            if not all(key) or key in seen:
                continue
            seen.add(key)
            merged.append(item)

    if not merged:
        _log('wotb_account_candidates_resolve_failed', {
            'query_raw': raw_query,
            'query_canonical': canonical_query,
            'preferred_region': normalized_preferred_region,
            'context': context,
            'requester_id': str(requester_id or ''),
            'target_user_id': str(target_user_id or ''),
            'candidate_count': 0,
        })
        return []

    merged = _sort_account_candidates(merged)
    if hydrate:
        merged = _hydrate_account_candidates(merged, limit=5, include_bundle=hydrate_include_bundle)
    else:
        _log('wotb_account_candidates_hydrate_skipped', {
            'query_raw': raw_query,
            'query_canonical': canonical_query,
            'preferred_region': normalized_preferred_region,
            'context': context,
            'requester_id': str(requester_id or ''),
            'target_user_id': str(target_user_id or ''),
            'candidate_count': len(merged),
        })
    merged = _filter_candidates_by_region(merged, normalized_preferred_region)
    merged = [
        _materialize_account_candidate(
            item,
            raw_query=raw_query,
            search_query=str(item.get('search_query') or canonical_query),
            preferred_region=normalized_preferred_region,
            source_context=context,
        )
        for item in merged
    ]
    merged = _sort_account_candidates(merged)
    for idx, item in enumerate(merged, 1):
        item['rank'] = idx
    _log('wotb_account_candidates_resolved', {
        'query_raw': raw_query,
        'query_canonical': canonical_query,
        'preferred_region': normalized_preferred_region,
        'context': context,
        'requester_id': str(requester_id or ''),
        'target_user_id': str(target_user_id or ''),
        'candidate_count': len(merged),
        'top_candidates': [
            {
                'nickname': str(item.get('nickname') or ''),
                'region': str(item.get('region') or ''),
                'battles': item.get('battles'),
                'winrate': item.get('winrate'),
                'match_type': str(item.get('match_type') or ''),
                'score': item.get('score'),
            }
            for item in merged[:5]
        ],
    })
    return merged[:8]



def _nickname_variants(query_raw: str) -> list[str]:
    return wotb_resolver.nickname_variants(query_raw)



def resolve_wotb_player(query: str, server: str | None = None, force_refresh: bool = False, broad_search: bool = True, *, allow_browser_profile: bool = True) -> dict[str, Any]:
    return wotb_resolver.resolve_wotb_player(
        query,
        server=server,
        force_refresh=force_refresh,
        broad_search=broad_search,
        normalize_server=normalize_server,
        cache_get_fn=_cache_get,
        cache_set_fn=_cache_set,
        normalize_identity_token=_normalize_identity_token,
        search_player_by_nickname=search_player_by_nickname,
        log=_log,
        fetch_browser_profile_fn=_fetch_player_profile_with_browser if allow_browser_profile else _fetch_player_profile_with_browser_disabled,
        blitzstars_client_cls=BlitzStarsClient,
    )



def _fetch_player_profile_with_browser_disabled(url: str, query: str, server: str) -> dict[str, Any] | None:
    _log('wotb_browser_profile_fetch_disabled_for_api_only_query', {'url': str(url or '')[:220], 'query': str(query or ''), 'server': str(server or '')})
    return None


def _fetch_player_profile_with_browser(url: str, query: str, server: str) -> dict[str, Any] | None:
    return wotb_resolver.fetch_player_profile_with_browser(url, query, server, log=_log, safe_int=_safe_int, safe_float=_safe_float)



def _lookup_player_candidates(query_raw: str, server: str | None = None) -> dict[str, Any]:
    return wotb_resolver.lookup_player_candidates(query_raw, server=server, resolve_player_fn=resolve_wotb_player)



def _parse_server_and_name(raw: str) -> tuple[str | None, str]:
    text = str(raw or '').strip()
    if not text:
        return None, ''
    parts = text.split()
    if len(parts) >= 2:
        first = normalize_server(parts[0])
        last = normalize_server(parts[-1])
        if first:
            return first, ' '.join(parts[1:]).strip()
        if last:
            return last, ' '.join(parts[:-1]).strip()
    return None, text


def _is_strict_queryable_game_nickname(value: str) -> bool:
    raw = str(value or '').strip()
    if not raw:
        return False
    if any(ch.isspace() for ch in raw):
        return False
    return bool(STRICT_WOTB_NICKNAME_PATTERN.fullmatch(raw))


def _parse_strict_prefixed_player_query(raw: str, prefixes: tuple[str, ...]) -> tuple[str, str | None] | None:
    text = str(raw or '').strip()
    prefix = next((p for p in prefixes if text.startswith(p)), None)
    if not prefix:
        return None
    tail = str(text[len(prefix):] or '').strip()
    if not tail:
        return None
    server, query = _parse_server_and_name(tail)
    division_hint, query2 = _extract_division_hint_and_query(query)
    if division_hint:
        query = str(query2 or '').strip()
    if not _is_strict_queryable_game_nickname(query):
        _log('wotb_query_strict_gate_rejected', {'raw_content': text[:160], 'prefix': prefix, 'query': str(query or '')[:80], 'server': normalize_server(str(server or '')) if server else None})
        return None
    return query, server


def _extract_division_hint_and_query(target_text: str) -> tuple[str, str]:
    raw = str(target_text or '').strip()
    if not raw:
        return '', ''
    m = re.match(r'^(总部|[A-Za-z]团(?:动员兵|前线|后勤|侦察|突击)?|HHC-[A-Za-z0-9]+)\s+(.+)$', raw, flags=re.I)
    if m:
        return str(m.group(1) or '').strip(), str(m.group(2) or '').strip()
    m2 = re.match(r'^([A-Za-z]团)([A-Za-z0-9_\-].+)$', raw, flags=re.I)
    if m2:
        return str(m2.group(1) or '').strip(), str(m2.group(2) or '').strip()
    return '', raw


def _parse_player_refresh_command(text: str) -> dict[str, Any] | None:
    raw = str(text or '').strip()
    for prefix in PLAYER_FORCE_REFRESH_PREFIXES + PLAYER_REFRESH_PREFIXES:
        if not raw.startswith(prefix):
            continue
        tail = raw[len(prefix):].strip()
        if not tail:
            return None
        server, query = _parse_server_and_name(tail)
        query = str(query or '').strip()
        if not query:
            return None
        return {
            'intent': 'refresh_player_stats',
            'query': query,
            'server': normalize_server(str(server or '')) if server else None,
            'force_refresh': bool(prefix in PLAYER_FORCE_REFRESH_PREFIXES),
            'prefix': prefix,
            'raw_content': raw,
        }
    return None


def _parse_generic_query_command(text: str) -> tuple[str, str | None] | None:
    raw = str(text or '').strip()
    if not raw:
        return None
    if not GENERIC_QUERY_PREFIXES:
        return None
    # 避免与非 WOTB 命令冲突（例如：查看本周汇报状态）
    if raw.startswith(('查看', '生成本周汇报', '自动生成本周汇报', '检查群名片', '预览群名片', '执行群名片', '回滚上次群名片')):
        return None
    if any(raw.startswith(p) for p in (QUERY_PREFIXES + CLAN_QUERY_PREFIXES + BIND_PREFIXES + ADMIN_BIND_PREFIXES + ADMIN_REBIND_PREFIXES + ADMIN_UNBIND_PREFIXES + FORCE_REFRESH_PREFIXES + DELETE_BIND_PREFIXES + REFRESH_PREFIXES + COMPARE_REFRESH_PREFIXES + CLAN_REFRESH_PREFIXES)):
        return None
    parsed = _parse_strict_prefixed_player_query(raw, GENERIC_QUERY_PREFIXES)
    if not parsed:
        return None
    return parsed


def _looks_like_clan_tag_query(query: str) -> bool:
    q = str(query or '').strip()
    if not q:
        return False
    q_upper = q.upper()
    letters = sum(1 for ch in q if ch.isalpha())
    uppercase_letters = sum(1 for ch in q if ch.isalpha() and ch.isupper())
    mostly_upper = letters > 0 and (uppercase_letters / letters) >= 0.7
    has_hyphen = '-' in q
    valid_len = 2 <= len(q_upper) <= 8
    compact_tag_like = valid_len and bool(re.fullmatch(r'[A-Z0-9-]{2,8}', q_upper))
    if has_hyphen and valid_len and compact_tag_like:
        return True
    return mostly_upper and valid_len and compact_tag_like


def resolve_wotb_query_target(query: str, server: str | None = None) -> dict[str, Any]:
    return wotb_resolver.resolve_wotb_query_target(
        query,
        server=server,
        normalize_server=normalize_server,
        load_runtime_cfg=_load_runtime_cfg,
        looks_like_clan_tag_query=_looks_like_clan_tag_query,
        search_clan_by_tag_or_name=search_clan_by_tag_or_name,
        search_candidates_fn=lambda q, s: resolve_wotb_account_candidates(q, context='generic_query_target', preferred_region=s),
    )



def _handle_generic_query(context: dict[str, Any], text: str) -> str | None:
    parsed = _parse_generic_query_command(text)
    if not parsed:
        return None
    query, server = parsed
    _log('wotb_generic_query_requested', {'query': query, 'server': server})
    resolved = resolve_wotb_query_target(query, server)
    player_count = len(list(resolved.get('player_candidates') or []))
    clan_count = len(list(resolved.get('clan_candidates') or []))
    _log('wotb_generic_query_resolved', {
        'query': query,
        'server': resolved.get('server'),
        'target_type': resolved.get('target_type'),
        'reason': resolved.get('reason'),
        'player_candidate_count': player_count,
        'clan_candidate_count': clan_count,
    })

    target_type = str(resolved.get('target_type') or '')
    if target_type == 'ambiguous':
        _log('wotb_generic_query_ambiguous', {
            'query': query,
            'server': resolved.get('server'),
            'target_type': 'ambiguous',
            'reason': resolved.get('reason'),
            'player_candidate_count': player_count,
            'clan_candidate_count': clan_count,
        })
        return '这个关键词既可能是玩家，也可能是军团喵。\n如果要查玩家，请发送：查战绩 <关键词>\n如果要查军团，请发送：查军团 <关键词>'
    if target_type == 'clan':
        return _query_clan(context, f"查军团 {query}{(' ' + server) if server else ''}", force_refresh=False, include_members=False)
    if target_type == 'player':
        return _query_player(context, f"{query}{(' ' + server) if server else ''}", force_refresh=False)

    retry_queries: list[str] = []
    parts = [p for p in re.split(r'\s+', str(query or '').strip()) if p]
    if len(parts) >= 2:
        retry_queries.append(' '.join(parts[1:]).strip())
        retry_queries.append(parts[-1].strip())
    compact = str(query or '').strip()
    m = re.match(r'^[A-Za-z0-9\u4e00-\u9fa5]{1,6}(?:团|隊|队)\s+(.+)$', compact)
    if m:
        retry_queries.append(str(m.group(1) or '').strip())
    dedup_retry: list[str] = []
    seen_retry: set[str] = set()
    for rq in retry_queries:
        r = str(rq or '').strip()
        if not r or r == query or r in seen_retry:
            continue
        seen_retry.add(r)
        dedup_retry.append(r)

    for rq in dedup_retry[:3]:
        retry_resolved = resolve_wotb_query_target(rq, server)
        retry_target_type = str(retry_resolved.get('target_type') or '')
        _log('wotb_generic_query_retry_normalized', {
            'query': query,
            'retry_query': rq,
            'server': retry_resolved.get('server'),
            'target_type': retry_target_type,
            'reason': retry_resolved.get('reason'),
            'player_candidate_count': len(list(retry_resolved.get('player_candidates') or [])),
            'clan_candidate_count': len(list(retry_resolved.get('clan_candidates') or [])),
        })
        if retry_target_type == 'player':
            return _query_player(context, f"{rq}{(' ' + server) if server else ''}", force_refresh=False)
        if retry_target_type == 'clan':
            return _query_clan(context, f"查军团 {rq}{(' ' + server) if server else ''}", force_refresh=False, include_members=False)
        if retry_target_type == 'ambiguous':
            return '这个关键词既可能是玩家，也可能是军团喵。\n如果要查玩家，请发送：查战绩 <关键词>\n如果要查军团，请发送：查军团 <关键词>'

    _log('wotb_generic_query_not_found', {
        'query': query,
        'server': resolved.get('server'),
        'target_type': 'not_found',
        'reason': resolved.get('reason'),
        'player_candidate_count': player_count,
        'clan_candidate_count': clan_count,
    })
    return '没有查到相关玩家或军团喵，请检查拼写或指定服务器。'


def _candidate_stats(candidate: dict[str, Any]) -> tuple[int | None, float | None]:
    stats = candidate.get('statistics') or {}
    battles = stats.get('battles')
    winrate = stats.get('winrate')
    return battles, winrate


def _candidate_lines(candidates: list[dict[str, Any]]) -> list[str]:
    return wotb_formatter.candidate_lines(candidates, region_label=_region_label, fmt_int=_fmt_int, fmt_float=_fmt_float)



def format_bind_candidate_reply(candidates: list[dict[str, Any]], *, confirmation_example: str = '绑定第1个', server_example: str = '绑定 ASIA', title: str = '找到多个候选喵：') -> str:
    return '\n'.join([
        title,
        *_candidate_lines(candidates),
        '',
        f'请回复“{confirmation_example}”或“{server_example}”继续喵。',
    ])[:1400]



def _query_candidate_reply(query: str, candidates: list[dict[str, Any]], *, preferred_region: str | None = None) -> str:
    region = normalize_server(str(preferred_region or '')) if preferred_region else None
    display_query = str(query or '').strip() or '该昵称'
    lines: list[str] = []
    if region:
        lines.append(f'{_region_label(region)} 仍有多个 {display_query} 候选喵：')
    else:
        lines.append(f'找到多个 {display_query} 账号喵，请带服务器查询：')
    lines.extend(_candidate_lines(candidates))
    lines.append('')
    if region:
        lines.append(f'请回复“查战绩第1个”继续，或发送“查战绩 {display_query} {_region_label(region)} 第1个”。')
    else:
        lines.append('你可以这样问：')
        seen: set[str] = set()
        for item in candidates[:5]:
            server = _region_label(str(item.get('region', '') or item.get('server', '')))
            if not server or server in seen:
                continue
            seen.add(server)
            lines.append(f'查战绩 {display_query} {server}')
    return '\n'.join(lines)[:1400]



def _bind_candidate_reply(candidates: list[dict[str, Any]]) -> str:
    return format_bind_candidate_reply(candidates)



def _extract_selection_token(text: str) -> str | None:
    return wotb_pending.extract_selection_token(text)



def _selection_compact(text: str) -> str:
    return re.sub(r'\s+', '', str(text or '').strip()).translate(str.maketrans('０１２３４５６７８９', '0123456789')).strip('，。！？,.!?；;:：')



def _looks_like_query_selection(text: str, *, allow_generic: bool = False) -> bool:
    compact = _selection_compact(text)
    token = r'(?:\d+|asia|eu|na|ru|亚服|亚洲服|欧服|美服|俄服|cn|国服)'
    query_prefix = r'(?:查战绩|查询战绩|查wotb|查WOTB|查坦闪|查询坦闪|查闪击战|查询闪击战|查玩家)'
    if re.match(rf'^{query_prefix}第?{token}个?$', compact, re.I):
        return True
    if re.match(rf'^{query_prefix}.+第\d+个?$', compact, re.I):
        return True
    if allow_generic and re.match(rf'^(?:选择|选)第?{token}个?$', compact, re.I):
        return True
    return False


def _looks_like_bind_selection(text: str, *, allow_generic: bool = False) -> bool:
    compact = _selection_compact(text)
    token = r'(?:\d+|asia|eu|na|ru|亚服|亚洲服|欧服|美服|俄服|cn|国服)'
    bind_prefix = r'(?:确认绑定|替他确认绑定|确认给他绑定|帮他绑定这个|代绑|绑定)'
    if re.match(rf'^{bind_prefix}第?{token}个?$', compact, re.I):
        return True
    if allow_generic and re.match(rf'^(?:选择|选)第?{token}个?$', compact, re.I):
        return True
    return False


def _is_proxy_bind_selection(text: str) -> bool:
    compact = _selection_compact(text)
    return bool(re.match(r'^(替他确认绑定|确认给他绑定|帮他绑定这个|代绑)', compact, re.I))


def _pick_candidate(candidates: list[dict[str, Any]], token: str | None) -> dict[str, Any] | None:
    return wotb_pending.pick_candidate(candidates, token, normalize_server=normalize_server)



def _extract_nonbot_mentions(context: dict[str, Any], text: str) -> list[dict[str, str]]:
    mentions: list[dict[str, str]] = []
    seen: set[str] = set()
    for seg in context.get('message_segments', []) or []:
        if not isinstance(seg, dict) or seg.get('type') != 'at':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        qq = str(data.get('qq', '') or '').strip()
        if not qq or qq in seen:
            continue
        display = str(data.get('name') or data.get('display') or qq).strip() or qq
        seen.add(qq)
        mentions.append({'user_id': qq, 'display': display})
    return mentions


def _extract_target_mentioned_user(context: dict[str, Any], text: str) -> tuple[dict[str, str] | None, str]:
    mentions = _extract_nonbot_mentions(context, text)
    self_id = str(context.get('self_id') or context.get('bot_self_id') or '2267236706').strip()
    actor_user_id = str(context.get('user_id') or '').strip()
    non_bot = [m for m in mentions if str(m.get('user_id') or '') not in {self_id}]
    _log('wotb_mentioned_user_segments_debug', {
        'group_id': str(context.get('group_id') or ''),
        'actor_user_id': actor_user_id,
        'self_id': self_id,
        'raw_message': str(context.get('raw_text') or text or '')[:160],
        'at_targets': [str(m.get('user_id') or '') for m in mentions],
        'text_after_mentions': _strip_mentions(str(text or ''), context)[:160],
        'target_user_id_candidates': [str(m.get('user_id') or '') for m in non_bot],
        'target_user_id_selected': (str(non_bot[0].get('user_id') or '') if len(non_bot) == 1 else ''),
    })
    if len(non_bot) == 1:
        return non_bot[0], 'segment'
    if len(non_bot) > 1:
        return None, 'ambiguous'

    m = re.search(r'@([^\n]+)', str(text or ''))
    if not m:
        return None, 'none'
    display = str(m.group(1) or '').strip()
    display = re.sub(r'^(Alyx|alyx)\b', '', display).strip()
    if not display:
        return None, 'none'
    _log('wotb_mentioned_user_text_fallback_started', {'group_id': str(context.get('group_id') or ''), 'actor_user_id': actor_user_id, 'display': display[:80]})
    members = _lookup_group_member_list(str(context.get('group_id') or ''))
    if not members:
        return None, 'none'
    norm = display.lower().replace(' ', '')
    exact_card = [m for m in members if str(m.get('card') or '').strip() == display]
    exact_nick = [m for m in members if str(m.get('nickname') or '').strip() == display]
    contain = [m for m in members if norm and (norm in str(m.get('card') or '').lower().replace(' ', '') or norm in str(m.get('nickname') or '').lower().replace(' ', ''))]
    picked = exact_card or exact_nick or contain
    uniq = []
    seen = set()
    for it in picked:
        uid = str(it.get('user_id') or '').strip()
        if uid and uid not in seen and uid != self_id:
            seen.add(uid)
            uniq.append({'user_id': uid, 'display': str(it.get('card') or it.get('nickname') or uid)})
    if len(uniq) == 1:
        _log('wotb_mentioned_user_text_fallback_matched', {'group_id': str(context.get('group_id') or ''), 'actor_user_id': actor_user_id, 'target_user_id': uniq[0]['user_id'], 'display': display[:80]})
        return uniq[0], 'text_fallback'
    if len(uniq) > 1:
        _log('wotb_mentioned_user_text_fallback_ambiguous', {'group_id': str(context.get('group_id') or ''), 'actor_user_id': actor_user_id, 'display': display[:80], 'candidate_count': len(uniq)})
        return None, 'ambiguous'
    _log('wotb_mentioned_user_text_fallback_failed', {'group_id': str(context.get('group_id') or ''), 'actor_user_id': actor_user_id, 'display': display[:80]})
    return None, 'none'


def _strip_mentions(text: str, context: dict[str, Any]) -> str:
    stripped = str(text or '')
    for mention in _extract_nonbot_mentions(context, stripped):
        stripped = stripped.replace(f"@{mention['display']}", ' ')
        stripped = stripped.replace(f"@{mention['user_id']}", ' ')
    return re.sub(r'\s+', ' ', stripped).strip()


def _looks_like_mention_query(text: str, context: dict[str, Any]) -> bool:
    if not _extract_nonbot_mentions(context, text):
        return False
    stripped = _strip_mentions(text, context).strip()
    if not stripped:
        return False
    normalized = re.sub(r'[\s\t\r\n]+', '', stripped).lower()
    normalized = normalized.strip('：:，,。！？!?.、；;()（）[]【】<>《》"\'')
    if not normalized:
        return False
    if normalized in MENTION_QUERY_ALLOWED_PHRASES:
        return True
    return bool(re.fullmatch(r'(查|看看|查询)?(战绩|wotb|坦闪|闪击战)', normalized))


def _detect_query_target(text: str, context: dict[str, Any]) -> tuple[str, dict[str, Any] | None, tuple[str | None, str] | None] | None:
    mention, mention_source = _extract_target_mentioned_user(context, text)
    if mention_source == 'ambiguous':
        return 'multi_mention', None, None
    prefix = next((p for p in QUERY_PREFIXES if text.startswith(p)), None)
    raw_arg = text[len(prefix):].strip() if prefix else text
    server, nickname = _parse_server_and_name(_strip_mentions(raw_arg, context))
    filler = re.sub(r'[的\s]', '', nickname).lower()
    filler = filler.replace('战绩', '').replace('wotb', '').replace('坦闪', '').replace('闪击战', '').replace('看看', '').replace('查询', '')
    nickname = '' if not filler else nickname
    if mention and nickname:
        return 'ambiguous', mention, None
    if nickname:
        return 'nickname', None, (server, nickname)
    if mention:
        return 'mention', mention, (server, '')
    if mention_source == 'none' and '@' in str(text or ''):
        return 'mention_missing', None, None
    return None


def _find_binding_for_user(context: dict[str, Any], target_user_id: str) -> dict[str, Any] | None:
    bucket = _get_scope_bindings(context)
    binding = bucket.get(str(target_user_id))
    return binding if isinstance(binding, dict) else None


def _build_profile_bundle_impl(server: str, nickname: str, account_id: int | str, *, force_refresh: bool = False, purpose: str = WOTB_QUERY_PURPOSE_DAILY_FAST) -> dict[str, Any]:
    t0 = _utc_now()
    _log('wotb_dynamic_stats_cache_disabled', {'server': server, 'nickname': nickname, 'account_id': str(account_id), 'force_refresh': bool(force_refresh)})
    if str(os.getenv('WOTB_FORCE_PROFILE_FETCH_FAIL') or '').strip() == '1':
        raise RuntimeError('forced_test_failure')

    purpose = _normalize_profile_query_purpose(purpose)
    frontend_enabled = QUERY_PROVIDER == 'api_plus_frontend' or str(os.getenv('WOTB_ENABLE_FRONTEND_QUERY') or '').strip() == '1'
    frontend_timeout = 3500
    api_timeout = max(1.0, _API_TIMEOUT_MS / 1000.0)
    include_role = _purpose_requires_rendered_profile(purpose)

    _log('wotb_query_runtime_mode', {
        'server': server,
        'nickname': nickname,
        'account_id': str(account_id),
        'mode': 'api_plus_frontend' if frontend_enabled else 'api_only',
        'frontend_enabled': bool(frontend_enabled),
        'query_purpose': purpose,
        'rendered_profile_enabled': _purpose_requires_rendered_profile(purpose),
        'role_enrichment_enabled': bool(include_role),
        'rendered_clan_source': 'wotb_resolver.fetch_player_profile_with_browser',
    })

    rendered_profile: dict[str, Any] | None = None
    frontend_f: Future | None = None
    if frontend_enabled and str(os.getenv('WOTB_FORCE_FRONTEND_FAIL') or '').strip() != '1':
        frontend_f = _REALTIME_EXECUTOR.submit(fetch_frontend_last_battle_quick, nickname=nickname, account_id=account_id, server=server, timeout_ms=frontend_timeout, log=_log)

    api_f = _REALTIME_EXECUTOR.submit(_api_build_profile, server, account_id, 0, include_role)
    try:
        api_bundle = api_f.result(timeout=api_timeout)
    except FutureTimeout:
        _log('wotb_profile_api_step_failed', {
            'step': 'api_bundle_total',
            'server': str(server or ''),
            'account_id': str(account_id or ''),
            'elapsed_ms': int(api_timeout * 1000),
            'error_type': 'FutureTimeout',
            'error': 'api_profile_timeout',
        })
        raise RuntimeError('api_profile_timeout')

    profile = api_bundle.get('profile') if isinstance(api_bundle.get('profile'), dict) else {}
    stats = (profile.get('statistics') or {}) if isinstance(profile, dict) else {}
    stats_all = (stats.get('all') or {}) if isinstance(stats.get('all'), dict) else {}
    stats_special = (stats.get('special') or {}) if isinstance(stats.get('special'), dict) else {}
    clan = api_bundle.get('clan_info') if isinstance(api_bundle.get('clan_info'), dict) else {}

    bundle = {
        'profile': {
            '_id': _safe_int(profile.get('_id') or profile.get('account_id')) or _safe_int(account_id) or account_id,
            'nickname': str(profile.get('nickname') or nickname),
            'region': str(profile.get('region') or server),
            'statistics': {
                'all': {'battles': stats_all.get('battles')},
                'special': {'winrate': stats_special.get('winrate'), 'dpb': stats_special.get('dpb')},
                'wn8': stats.get('wn8'),
            },
            'last_battle_time': profile.get('last_battle_time'),
            'blitzstars_url': str(profile.get('blitzstars_url') or f'https://www.blitzstars.com/player/{server}/{nickname}'),
        },
        'recent_activity': {'activity_status': str(((api_bundle.get('recent_activity') or {}) if isinstance(api_bundle.get('recent_activity'), dict) else {}).get('activity_status') or '')},
        'clan_info': {
            'clan_id': clan.get('clan_id'),
            'clan_tag': str(clan.get('clan_tag') or ''),
            'clan_name': str(clan.get('clan_name') or ''),
            'role': str(clan.get('role') or ''),
            'role_raw': str(clan.get('role_raw') or clan.get('role') or ''),
            'joined_at': clan.get('joined_at'),
            'role_source': str(clan.get('role_source') or ''),
            'role_fetched_at': str(clan.get('role_fetched_at') or ''),
            'role_error': str(clan.get('role_error') or ''),
        },
        'period_stats': api_bundle.get('period_stats') if isinstance(api_bundle.get('period_stats'), dict) else {'30d': None, '60d': None, '90d': None},
        'top_tanks': list(api_bundle.get('top_tanks') or [])[:5] if isinstance(api_bundle.get('top_tanks'), list) else [],
    }

    core_missing = all([
        not ((bundle.get('profile') or {}).get('statistics') or {}).get('all', {}).get('battles'),
        not ((bundle.get('profile') or {}).get('statistics') or {}).get('special', {}).get('winrate'),
        not ((bundle.get('profile') or {}).get('statistics') or {}).get('wn8'),
    ])
    should_fetch_rendered = _purpose_requires_rendered_profile(purpose) or (core_missing and frontend_enabled)
    if should_fetch_rendered and str(os.getenv('WOTB_FORCE_FRONTEND_FAIL') or '').strip() != '1':
        with contextlib.suppress(Exception):
            rendered_profile = _fetch_player_profile_with_browser(
                f'https://www.blitzstars.com/player/{str(server or "asia").lower()}/{quote(str(nickname or ""))}',
                nickname,
                str(server or 'asia').lower(),
            )

    # Rendered clan authority is mandatory for admission/review style paths, and
    # frontend-enabled daily queries may use it when the API core profile is empty.
    bundle['_rendered_profile'] = rendered_profile if isinstance(rendered_profile, dict) else None
    if isinstance(rendered_profile, dict):
        wotb_resolver.apply_rendered_clan_authority(
            bundle,
            bundle.get('profile') if isinstance(bundle.get('profile'), dict) else {},
            rendered_profile,
            log=_log,
            event='wotb_query_rendered_clan_authority_applied',
            server=server,
            nickname=nickname,
        )
        _fill_clan_name_from_rendered_tag(bundle, server)

    if core_missing and isinstance(rendered_profile, dict):
        stats_r = (rendered_profile.get('statistics') or {}) if isinstance(rendered_profile.get('statistics'), dict) else {}
        stats_all_r = (stats_r.get('all') or {}) if isinstance(stats_r.get('all'), dict) else {}
        stats_special_r = (stats_r.get('special') or {}) if isinstance(stats_r.get('special'), dict) else {}
        bundle['profile']['statistics']['all']['battles'] = stats_all_r.get('battles') or bundle['profile']['statistics']['all']['battles']
        bundle['profile']['statistics']['special']['winrate'] = stats_special_r.get('winrate') or bundle['profile']['statistics']['special']['winrate']
        bundle['profile']['statistics']['special']['dpb'] = stats_special_r.get('dpb') or bundle['profile']['statistics']['special']['dpb']
        bundle['profile']['statistics']['wn8'] = stats_r.get('wn8') or bundle['profile']['statistics']['wn8']

    core_still_missing = all([
        not ((bundle.get('profile') or {}).get('statistics') or {}).get('all', {}).get('battles'),
        not ((bundle.get('profile') or {}).get('statistics') or {}).get('special', {}).get('winrate'),
        not ((bundle.get('profile') or {}).get('statistics') or {}).get('wn8'),
    ])
    if core_still_missing:
        reason = 'incomplete_profile_after_all_sources' if frontend_enabled else 'incomplete_profile_after_api_only'
        _log('wotb_realtime_profile_fetch_failed', {'server': server, 'nickname': nickname, 'account_id': str(account_id), 'reason': reason})
        raise RuntimeError(reason)

    rendered_clan = wotb_resolver.rendered_clan_from_profile(rendered_profile)
    rendered_source = str(rendered_clan.get('source') or 'browser_rendered_profile_empty')
    used_rendered = isinstance(rendered_profile, dict)
    api_profile_source = str(profile.get('source') or '')
    profile_source = 'api_plus_browser_rendered_clan' if used_rendered else ('wg_account_info' if api_profile_source == 'wg/account/info' else 'blitzstars_current_api_fallback')
    api_clan_role_source = str(clan.get('role_source') or '')
    clan_source = rendered_source if used_rendered else (api_clan_role_source if api_clan_role_source and api_clan_role_source != 'unavailable' else 'api_profile')
    stat_source = 'frontend_dom' if core_missing and used_rendered else 'api_profile'
    field_sources = {
        'battles': stat_source,
        'winrate': stat_source,
        'avg_damage': stat_source,
        'wn8': stat_source,
        'clan_tag': clan_source,
        'clan_name': clan_source,
        'clan_role': 'api_profile',
        'joined_at': 'api_profile',
        'periods.30d': 'api_detail',
        'periods.60d': 'api_detail',
        'periods.90d': 'api_detail',
        'top_tanks': 'api_detail',
        'last_battle': 'api_profile',
    }
    bundle['_profile_source'] = profile_source
    bundle['_query_purpose'] = purpose

    frontend_timeout_hit = False
    if frontend_f is not None:
        try:
            fq = frontend_f.result(timeout=max(1.0, frontend_timeout / 1000.0))
            if isinstance(fq, dict) and fq.get('ok') and fq.get('last_battle_ts'):
                bundle['profile']['last_battle_time'] = fq.get('last_battle_ts')
                field_sources['last_battle'] = 'frontend_network_last_battle'
                bundle['_profile_source'] = 'frontend_network_last_battle_plus_api_fill'
            else:
                field_sources['last_battle'] = 'api_profile'
        except Exception:
            frontend_timeout_hit = True
            field_sources['last_battle'] = 'api_profile'

    bundle['_field_sources'] = field_sources
    bundle['_realtime_profile_fetched'] = True
    bundle['_realtime_fetched_at'] = _utc_now().isoformat()

    total_ms = int((_utc_now() - t0).total_seconds() * 1000)
    _log('wotb_query_timing_summary', {'server': server, 'nickname': nickname, 'account_id': str(account_id), 'wotb_timing_total_ms': total_ms})
    _log('wotb_query_latency_optimized_summary', {
        'identity_ms': 0,
        'frontend_ms': 0,
        'api_profile_ms': 0,
        'api_detail_ms': 0,
        'merge_ms': 0,
        'formatter_ms': 0,
        'total_ms': total_ms,
        'frontend_timeout': bool(frontend_timeout_hit),
        'query_purpose': purpose,
        'rendered_profile_used': used_rendered,
        'api_timeout': False,
        'inflight_joined': False,
    })
    return bundle

def _build_profile_bundle(server: str, nickname: str, account_id: int | str, *, force_refresh: bool = False, purpose: str = WOTB_QUERY_PURPOSE_DAILY_FAST) -> dict[str, Any]:
    purpose = _normalize_profile_query_purpose(purpose)
    key = f"{str(server).lower()}:{str(account_id)}:{purpose}:profile"
    created = False
    with _INFLIGHT_LOCK:
        fut = _INFLIGHT.get(key)
        if fut is None or fut.done():
            fut = _REALTIME_EXECUTOR.submit(_build_profile_bundle_impl, server, nickname, account_id, force_refresh=force_refresh, purpose=purpose)
            _INFLIGHT[key] = fut
            created = True
            _log('wotb_realtime_inflight_created', {'key': key})
        else:
            _log('wotb_realtime_inflight_joined', {'key': key})
    try:
        return fut.result(timeout=max(1.0, _TOTAL_TIMEOUT_BASIC_MS / 1000.0))
    except FutureTimeout:
        _log('wotb_realtime_profile_fetch_failed', {
            'server': server,
            'nickname': nickname,
            'account_id': str(account_id),
            'reason': 'total_timeout',
            'purpose': purpose,
            'inflight_key': key,
            'created_by_call': bool(created),
            'future_done': bool(fut.done()),
        })
        raise RuntimeError('total_timeout')
    finally:
        if created:
            with _INFLIGHT_LOCK:
                old = _INFLIGHT.get(key)
                if old is fut:
                    _INFLIGHT.pop(key, None)
                    _log('wotb_realtime_inflight_cleared', {'key': key})


def _build_detail_profile_bundle(server: str, account_id: int | str, *, profile_source: str = 'detail_api_direct') -> dict[str, Any]:
    bundle = _api_build_profile(server, account_id, top_tank_limit=5)
    if isinstance(bundle, dict):
        bundle['_profile_source'] = profile_source
        bundle['_realtime_profile_fetched'] = True
        bundle['_realtime_fetched_at'] = _utc_now().isoformat()
    return bundle


def _profile_bundle_provenance(query: str, account_id: int | str, server: str, bundle: dict[str, Any]) -> dict[str, Any]:
    profile = bundle.get('profile') if isinstance(bundle.get('profile'), dict) else {}
    stats = (profile.get('statistics') or {}) if isinstance(profile, dict) else {}
    stats_all = (stats.get('all') or {}) if isinstance(stats.get('all'), dict) else {}
    stats_special = (stats.get('special') or {}) if isinstance(stats.get('special'), dict) else {}
    clan_info = bundle.get('clan_info') if isinstance(bundle.get('clan_info'), dict) else {}
    recent = bundle.get('recent_activity') if isinstance(bundle.get('recent_activity'), dict) else {}
    src = str(bundle.get('_profile_source') or 'unknown')
    fs = bundle.get('_field_sources') if isinstance(bundle.get('_field_sources'), dict) else {}

    def _src(v: Any, k: str) -> str:
        if v in (None, '', [], {}):
            return 'empty'
        return str(fs.get(k) or src)

    return {
        'query': str(query or ''),
        'account_id': str(account_id or ''),
        'server': str(server or ''),
        'realtime_profile_fetched': bool(bundle.get('_realtime_profile_fetched')),
        'realtime_fetched_at': str(bundle.get('_realtime_fetched_at') or ''),
        'formatter_input': {
            'nickname': {'value': profile.get('nickname'), 'source': _src(profile.get('nickname'), 'nickname')},
            'battles': {'value': stats_all.get('battles'), 'source': _src(stats_all.get('battles'), 'battles')},
            'winrate': {'value': stats_special.get('winrate'), 'source': _src(stats_special.get('winrate'), 'winrate')},
            'avg_damage': {'value': stats_special.get('dpb'), 'source': _src(stats_special.get('dpb'), 'avg_damage')},
            'wn8': {'value': stats.get('wn8'), 'source': _src(stats.get('wn8'), 'wn8')},
            'last_battle': {'value': profile.get('last_battle_time'), 'source': _src(profile.get('last_battle_time'), 'last_battle')},
            'clan_tag': {'value': clan_info.get('clan_tag'), 'source': _src(clan_info.get('clan_tag'), 'clan_tag')},
            'clan_name': {'value': clan_info.get('clan_name'), 'source': _src(clan_info.get('clan_name'), 'clan_name')},
            'clan_role': {'value': clan_info.get('role'), 'source': _src(clan_info.get('role'), 'clan_role')},
            'joined_at': {'value': clan_info.get('joined_at'), 'source': _src(clan_info.get('joined_at'), 'joined_at')},
            'activity_status': {'value': recent.get('activity_status'), 'source': _src(recent.get('activity_status'), 'activity_status')},
        },
    }


def _enforce_realtime_dynamic_fields(bundle: dict[str, Any], *, query: str, account_id: int | str, server: str) -> dict[str, Any]:
    prov = _profile_bundle_provenance(query, account_id, server, bundle)
    _log('wotb_profile_bundle_provenance', prov)
    _log('wotb_formatter_input_provenance', {'query': prov.get('query'), 'account_id': prov.get('account_id'), 'server': prov.get('server'), 'formatter_input': prov.get('formatter_input')})

    dropped: list[dict[str, Any]] = []
    src = str(bundle.get('_profile_source') or 'unknown')
    trusted_realtime_sources = {
        'frontend_network_merged',
        'frontend_network_merged_plus_api_fill',
        'frontend_network_last_battle_plus_api_fill',
        'frontend_dom',
        'frontend_dom_relative_time',
        'blitzstars_current_api_fallback',
        'wg_account_info',
        'api_plus_browser_rendered_clan',
    }
    if src not in trusted_realtime_sources:
        profile = bundle.get('profile') if isinstance(bundle.get('profile'), dict) else {}
        stats = (profile.get('statistics') or {}) if isinstance(profile, dict) else {}
        stats_all = (stats.get('all') or {}) if isinstance(stats.get('all'), dict) else {}
        stats_special = (stats.get('special') or {}) if isinstance(stats.get('special'), dict) else {}
        clan_info = bundle.get('clan_info') if isinstance(bundle.get('clan_info'), dict) else {}
        recent = bundle.get('recent_activity') if isinstance(bundle.get('recent_activity'), dict) else {}

        def _drop_if_present(container: dict[str, Any], key: str):
            if container.get(key) not in (None, '', [], {}):
                dropped.append({'field': key, 'source': src, 'value': str(container.get(key))[:120]})
            container[key] = None if key != 'activity_status' else ''

        _drop_if_present(stats_all, 'battles')
        _drop_if_present(stats_special, 'winrate')
        _drop_if_present(stats_special, 'dpb')
        _drop_if_present(stats, 'wn8')
        _drop_if_present(profile, 'last_battle_time')
        _drop_if_present(clan_info, 'clan_tag')
        _drop_if_present(clan_info, 'clan_name')
        _drop_if_present(clan_info, 'role')
        _drop_if_present(clan_info, 'joined_at')
        _drop_if_present(recent, 'activity_status')
        bundle['profile'] = profile
        bundle['clan_info'] = clan_info
        bundle['recent_activity'] = recent

    if dropped:
        _log('wotb_dynamic_field_non_realtime_detected', {'query': query, 'account_id': str(account_id), 'server': server, 'fields': dropped})
        _log('wotb_dynamic_field_non_realtime_dropped', {'query': query, 'account_id': str(account_id), 'server': server, 'fields': dropped})
    return bundle


def _record_clan_change(context: dict[str, Any], binding: dict[str, Any], profile: dict[str, Any], bundle: dict[str, Any]) -> str:
    clan_info = bundle.get('clan_info') if isinstance(bundle.get('clan_info'), dict) else {}
    current_clan = profile.get('clan') if isinstance(profile.get('clan'), dict) else {}
    new_clan = {
        'id': clan_info.get('clan_id') or current_clan.get('id'),
        'tag': clan_info.get('clan_tag') or current_clan.get('tag') or '',
        'name': clan_info.get('clan_name') or current_clan.get('name') or '',
    }
    raw_old_clan = binding.get('clan') or {}
    old_clan = {
        'id': raw_old_clan.get('id'),
        'tag': raw_old_clan.get('tag') or raw_old_clan.get('clan_tag') or '',
        'name': raw_old_clan.get('name') or raw_old_clan.get('clan_name') or '',
        'role': raw_old_clan.get('role') or '',
        'role_raw': raw_old_clan.get('role_raw') or '',
    }
    new_clan['role'] = clan_info.get('role') or ''
    new_clan['role_raw'] = clan_info.get('role_raw') or ''
    comparable_old = {'tag': old_clan.get('tag') or '', 'name': old_clan.get('name') or ''}
    comparable_new = {'tag': new_clan.get('tag') or '', 'name': new_clan.get('name') or ''}
    if any(comparable_old.values()) and comparable_old != comparable_new:
        history = _load_clan_history()
        scope = GLOBAL_CLAN_HISTORY_KEY
        changes = history.setdefault(scope, [])
        change = {
            'user_id': str(binding.get('user_id', '') or ''),
            'qq_display_name': binding.get('qq_display_name', ''),
            'nickname': binding.get('nickname', ''),
            'server': binding.get('region', ''),
            'old_clan': old_clan,
            'new_clan': new_clan,
            'detected_at': _utc_now().isoformat(),
        }
        changes.append(change)
        history[scope] = changes[-50:]
        _save_json(CLAN_HISTORY_PATH, history)
        return f"军团变动：上次 {old_clan.get('tag', '无')} → 当前 {new_clan.get('tag', '无')}，职位 {_role_display(new_clan.get('role'), new_clan.get('role_raw'))}，检测时间 {change['detected_at'][:16]}"
    if old_clan:
        return f"军团变动：无变化 / 职位 {_role_display(new_clan.get('role'), new_clan.get('role_raw'))}"
    return '军团变动：暂无历史记录'


def _update_binding_snapshot(context: dict[str, Any], binding: dict[str, Any], profile: dict[str, Any], bundle: dict[str, Any]) -> str:
    clan_change_text = _record_clan_change(context, binding, profile, bundle)
    # 绑定快照仅保留身份定位字段，不落地动态战绩字段
    binding['nickname'] = str(profile.get('nickname') or binding.get('nickname') or '')
    binding['region'] = str(profile.get('region') or binding.get('region') or '')
    if profile.get('_id'):
        binding['account_id'] = int(profile.get('_id') or binding.get('account_id') or 0)
        binding['player_id'] = str(profile.get('_id') or binding.get('player_id') or '')
    clan_info = bundle.get('clan_info') if isinstance(bundle.get('clan_info'), dict) else {}
    clan_snapshot = {
        'clan_id': clan_info.get('clan_id'),
        'clan_name': str(clan_info.get('clan_name') or ''),
        'clan_tag': str(clan_info.get('clan_tag') or ''),
        'role': str(clan_info.get('role') or ''),
        'role_raw': str(clan_info.get('role_raw') or clan_info.get('role') or ''),
        'joined_at': clan_info.get('joined_at'),
        'role_source': str(clan_info.get('role_source') or bundle.get('_profile_source') or 'api_profile'),
        'role_fetched_at': str(bundle.get('_realtime_fetched_at') or _utc_now().isoformat()),
        'role_error': '',
    }
    if clan_snapshot.get('clan_tag') or clan_snapshot.get('clan_name'):
        binding['clan'] = clan_snapshot
    else:
        binding.pop('clan', None)
    for k in ('last_battle_time', 'battles', 'winrate', 'last_profile_fetched_at'):
        binding.pop(k, None)
    return clan_change_text


def _management_hints(profile: dict[str, Any], period_stats: dict[str, Any], clan_change_text: str) -> list[str]:
    return wotb_formatter.management_hints(profile, period_stats, clan_change_text, days_since=_days_since, activity_status_from_days=activity_status_from_days)



def _format_period_line(label: str, stats: dict[str, Any] | None) -> str:
    if not stats or stats.get('battles') in (None, 0):
        return f'{label}: 暂无'
    return f"{label}: {_fmt_int(stats.get('battles'))} BATTLES / {_fmt_float(stats.get('winrate'), 1, '%')} / AVG DAMAGE {_fmt_int(stats.get('avg_damage'))}"


def _format_top_tanks(top_tanks: list[dict[str, Any]]) -> list[str]:
    if not top_tanks:
        return ['常用坦克：', '常用坦克 暂未获取到']
    lines = ['常用坦克：']
    for idx, tank in enumerate(top_tanks[:3], 1):
        extras = []
        if tank.get('mastery') is not None:
            extras.append(f"M{tank.get('mastery')}")
        if tank.get('tier') is not None:
            extras.append(f"T{tank.get('tier')}")
        extra_text = f" / {' '.join(extras)}" if extras else ''
        lines.append(
            f"{idx}. {tank.get('tank_name', '未知')}：{_fmt_float(tank.get('winrate'), 1, '%')} / {_fmt_int(tank.get('average_damage'))}均伤 / {_fmt_int(tank.get('battles'))}场{extra_text}"
        )
    return lines


def _format_profile_reply(bundle: dict[str, Any], *, clan_change_text: str = '军团变动：暂无历史记录') -> str:
    profile0 = bundle.get('profile') if isinstance(bundle.get('profile'), dict) else {}
    bundle = _enforce_realtime_dynamic_fields(
        bundle,
        query=str(profile0.get('nickname') or ''),
        account_id=str(profile0.get('_id') or ''),
        server=str(profile0.get('region') or ''),
    )
    _log('wotb_detail_query_hint_added', {'nickname': str(((bundle.get('profile') or {}).get('nickname') or '')), 'server': str(((bundle.get('profile') or {}).get('region') or ''))})
    return wotb_formatter.format_profile_reply(bundle, clan_change_text=clan_change_text, region_label=_region_label, fmt_int=_fmt_int, fmt_float=_fmt_float, fmt_date=_fmt_date, role_display=_role_display)



def _query_profile_by_candidate(context: dict[str, Any], candidate: dict[str, Any], *, force_refresh: bool = False, source: str = 'profile_query') -> str:
    _log('wotb_trace_identity_resolved', _trace_payload(context, query=str(candidate.get('query_raw') or candidate.get('canonical_nickname') or candidate.get('nickname') or ''), resolved_nickname=str(candidate.get('canonical_nickname') or candidate.get('nickname') or ''), account_id=str(candidate.get('account_id') or candidate.get('_id') or candidate.get('player_id') or ''), server=str(candidate.get('region') or candidate.get('server') or ''), identity_cache_used=bool(str(candidate.get('matched_by') or '') == 'identity_cache')))
    server = normalize_server(str(candidate.get('region', '') or candidate.get('server', ''))) or 'asia'
    nickname = str(candidate.get('canonical_nickname') or candidate.get('display_nickname') or candidate.get('nickname', '') or '')
    account_id = int(candidate.get('account_id') or candidate.get('_id') or candidate.get('player_id') or 0)
    if account_id <= 0 and isinstance(candidate.get('browser_profile'), dict):
        profile = dict(candidate.get('browser_profile') or {})
        profile.setdefault('nickname', nickname)
        profile.setdefault('region', server)
        bundle = {
            'profile': profile,
            'recent_activity': {'activity_status': str(profile.get('last_battle_time_text') or '暂无')},
            'clan_info': {
                'clan_tag': str(((profile.get('clan') or {}).get('tag') or '')).strip(),
                'clan_name': str(((profile.get('clan') or {}).get('name') or '')).strip(),
            },
            'period_stats': {'30d': None, '60d': None, '90d': None},
            'top_tanks': [],
        }
        _store_detail_query_context(context, nickname=str(profile.get('nickname') or nickname), server=server, player_id=str(profile.get('_id') or ''), source=source, bundle=bundle)
        return _format_profile_reply(bundle)
    if account_id <= 0:
        _log('wotb_trace_realtime_response_received', _trace_payload(context, query=nickname, account_id=str(account_id), server=server, source='current_api', success=False, reason='missing_account_id'))
        return '实时查询失败喵，暂时不能确认最新战绩，请稍后再试。'
    try:
        cached_bundle = candidate.get('_profile_bundle') if isinstance(candidate.get('_profile_bundle'), dict) else {}
        cached_profile = cached_bundle.get('profile') if isinstance(cached_bundle.get('profile'), dict) else {}
        cached_account_id = _safe_int(cached_profile.get('_id') or cached_profile.get('account_id'))
        if cached_bundle and not force_refresh and cached_account_id == account_id:
            bundle = cached_bundle
            _log('wotb_trace_realtime_response_reused_from_candidate', _trace_payload(context, query=nickname, account_id=str(account_id), server=server, fetched_at=str(bundle.get('_realtime_fetched_at') or ''), source='hydrated_candidate_bundle', success=True, clan_tag=str(((bundle.get('clan_info') or {}) if isinstance(bundle.get('clan_info'), dict) else {}).get('clan_tag') or '')))
        else:
            _log('wotb_trace_realtime_request_sent', _trace_payload(context, query=nickname, account_id=str(account_id), server=server, force_refresh=bool(force_refresh), source='current_api'))
            bundle = _build_profile_bundle(server, nickname, account_id, force_refresh=force_refresh)
            _log('wotb_trace_realtime_response_received', _trace_payload(context, query=nickname, account_id=str(account_id), server=server, fetched_at=str(bundle.get('_realtime_fetched_at') or ''), source='current_api', success=True))
    except Exception:
        _log('wotb_trace_realtime_response_received', _trace_payload(context, query=nickname, account_id=str(account_id), server=server, source='current_api', success=False))
        return '实时查询失败喵，暂时不能确认最新战绩，请稍后再试。'
    profile = bundle.get('profile') or {}
    bound_uid = _resolve_bound_user_id_from_bundle(context, bundle)
    if bound_uid:
        with contextlib.suppress(Exception):
            _sync_permissions_from_wotb_profile(context, bound_uid, profile, bundle, source='target_user_stats' if not force_refresh else 'force_refresh', emit_user_note=False)
        with contextlib.suppress(Exception):
            bindings = _load_bindings()
            bucket = _get_scope_bucket(bindings, context)
            row = bucket.get(str(bound_uid))
            if isinstance(row, dict):
                _update_binding_snapshot(context, row, profile, bundle)
                _save_bindings(bindings)
                _log('wotb_binding_snapshot_refreshed_from_query', {'user_id': str(bound_uid), 'account_id': str(profile.get('_id') or account_id), 'nickname': str(profile.get('nickname') or nickname), 'clan_tag': str(((bundle.get('clan_info') or {}) if isinstance(bundle, dict) else {}).get('clan_tag') or ''), 'source': source})
    _log('wotb_trace_profile_normalized', _trace_payload(context, query=nickname, resolved_nickname=str(profile.get('nickname') or nickname), account_id=str(profile.get('_id') or account_id), server=str(profile.get('region') or server), last_battle=_fmt_date(profile.get('last_battle_time'))))
    _store_detail_query_context(context, nickname=str(profile.get('nickname') or nickname), server=str(profile.get('region') or server), player_id=str(profile.get('_id') or account_id), source=source, bundle=bundle)
    reply = _format_profile_reply(bundle)
    _log('wotb_trace_reply_sent', _trace_payload(context, query=nickname, resolved_nickname=str(profile.get('nickname') or nickname), account_id=str(profile.get('_id') or account_id), server=str(profile.get('region') or server), reply_preview=str(reply)[:220]))
    return reply


def _bind_account(context: dict[str, Any], arg: str, *, target_user_id: str | None = None, target_display_name: str | None = None, allow_replace: bool = False, bypass_daily_limit: bool = False) -> str:
    wotb_binding.configure(globals())
    return wotb_binding._bind_account(context, arg, target_user_id=target_user_id, target_display_name=target_display_name, allow_replace=allow_replace, bypass_daily_limit=bypass_daily_limit)



def _finalize_bind_candidate(context: dict[str, Any], user_id: str, chosen: dict[str, Any], *, target_display_name: str | None = None, allow_replace: bool = False, bypass_daily_limit: bool = False) -> str:
    wotb_binding.configure(globals())
    return wotb_binding._finalize_bind_candidate(context, user_id, chosen, target_display_name=target_display_name, allow_replace=allow_replace, bypass_daily_limit=bypass_daily_limit)



def _format_card_identity_for_bind(context: dict[str, Any], binding: dict[str, Any]) -> str:
    card = str(context.get('sender_card') or context.get('nickname') or context.get('display_name') or '').strip()
    try:
        parsed = parse_group_card(card) if card else {}
    except Exception:
        parsed = {}
    division = str((parsed or {}).get('division') or '').strip()
    gid = str((parsed or {}).get('game_id') or binding.get('nickname') or '').strip()
    if division and gid:
        return f'{division} {gid}'
    if card:
        return card[:80]
    return '暂未获取到'


def format_wotb_bind_success_reply(target_user_display: str, card_display: str, profile: dict[str, Any], binding: dict[str, Any], bundle: dict[str, Any] | None = None) -> str:
    return wotb_formatter.format_wotb_bind_success_reply(target_user_display, card_display, profile, binding, bundle, region_label=_region_label, fmt_int=_fmt_int, fmt_float=_fmt_float, fmt_date=_fmt_date, log=_log)



def _normalize_role_for_grant(role: str) -> str:
    r = re.sub(r'\s+', ' ', str(role or '').strip().lower().replace('_', ' '))
    if r in {'commander', 'clan commander', 'leader', 'owner', 'commander 1'}:
        return 'leader'
    if r in {'executive officer', 'deputy commander', 'deputy', 'vice commander'}:
        return 'deputy'
    if r in {'member', 'private', 'recruit', 'soldier', 'unknown'}:
        return 'member'
    return 'unknown'


def _auto_grant_role_after_bind(context: dict[str, Any], user_id: str, profile: dict[str, Any], bundle: dict[str, Any]) -> str:
    wotb_binding.configure(globals())
    return wotb_binding._auto_grant_role_after_bind(context, user_id, profile, bundle)


def _sync_permissions_from_wotb_profile(context: dict[str, Any], user_id: str, profile: dict[str, Any], bundle: dict[str, Any], *, source: str, emit_user_note: bool = False) -> str:
    wotb_binding.configure(globals())
    return wotb_binding.sync_permissions_from_wotb_profile(
        str(user_id or ''),
        profile,
        bundle,
        source=source,
        actor_user_id=str((context or {}).get('user_id') or ''),
        group_id=str((context or {}).get('group_id') or ''),
        emit_user_note=emit_user_note,
    )


def _resolve_bound_user_id_from_bundle(context: dict[str, Any], bundle: dict[str, Any]) -> str:
    profile = bundle.get('profile') if isinstance(bundle.get('profile'), dict) else {}
    pid = str(profile.get('_id') or profile.get('account_id') or '').strip()
    if not pid:
        return ''
    bucket = _get_scope_bucket(_load_bindings(), context)
    hits: list[str] = []
    for uid, b in bucket.items():
        if not isinstance(b, dict):
            continue
        bid = str(b.get('account_id') or b.get('player_id') or '').strip()
        if bid and bid == pid:
            hits.append(str(uid))
    return hits[0] if len(hits) == 1 else ''



def _query_player(context: dict[str, Any], raw_arg: str, *, force_refresh: bool = False) -> str:
    target = _detect_query_target(raw_arg, context) if not any(raw_arg.startswith(p) for p in QUERY_PREFIXES) else _detect_query_target(raw_arg, context)
    if target:
        mode, mention, value = target
        if mode == 'multi_mention':
            return '我找到了多个可能的群员喵，请使用 QQ 的正式 @ 功能再试一次。'
        if mode == 'mention_missing':
            return '我没有识别到有效的 @用户喵，请使用 QQ 的正式 @ 功能指定成员。'
        if mode == 'ambiguous':
            return '请只提供昵称或@一个用户喵，别同时都给。'
        if mode == 'nickname':
            server, nickname = value or (None, '')
            division_hint, nickname_clean = _extract_division_hint_and_query(nickname)
            if division_hint:
                _log('wotb_query_division_prefix_detected', {'raw_target': str(nickname or '')[:120], 'division_hint': division_hint, 'nickname_query': nickname_clean, 'target_type': 'player'})
                _log('wotb_query_game_id_extracted_from_prefixed_text', {'raw_target': str(nickname or '')[:120], 'division_hint': division_hint, 'nickname_query': nickname_clean, 'target_type': 'player'})
                nickname = nickname_clean
            _log('wotb_player_query_parsed', {'raw_content': str(raw_arg or ''), 'query': str(nickname or ''), 'server': normalize_server(str(server or '')) if server else None})
            return _query_by_name(context, nickname, server, force_refresh=force_refresh, division_hint=division_hint)
        if mode == 'mention' and mention:
            binding = _find_binding_for_user(context, mention['user_id'])
            if not binding:
                return _suggest_autobind_for_mentioned_unbound(context, mention)
            return _with_wotb_stats_daily_pass(context, lambda: _query_bound_binding(context, binding, force_refresh=force_refresh), feature='WOTB 战绩查询')
    server, nickname = _parse_server_and_name(raw_arg)
    division_hint, nickname_clean = _extract_division_hint_and_query(nickname)
    if division_hint:
        _log('wotb_query_division_prefix_detected', {'raw_target': str(nickname or '')[:120], 'division_hint': division_hint, 'nickname_query': nickname_clean, 'target_type': 'player'})
        _log('wotb_query_game_id_extracted_from_prefixed_text', {'raw_target': str(nickname or '')[:120], 'division_hint': division_hint, 'nickname_query': nickname_clean, 'target_type': 'player'})
        nickname = nickname_clean
    _log('wotb_player_query_parsed', {'raw_content': str(raw_arg or ''), 'query': str(nickname or ''), 'server': normalize_server(str(server or '')) if server else None})
    return _query_by_name(context, nickname, server, force_refresh=force_refresh, division_hint=division_hint)


def _query_by_name(context: dict[str, Any], nickname: str, server: str | None, *, force_refresh: bool = False, division_hint: str = '') -> str:
    if not nickname:
        return '请告诉我要查的昵称喵，比如：查战绩 LeonYellow'
    normalized_server = normalize_server(str(server or '')) if server else None
    unified_candidates = list(resolve_wotb_account_candidates(
        nickname,
        context='stats_query',
        requester_id=str(context.get('user_id') or ''),
        target_user_id=str(context.get('user_id') or ''),
        preferred_region=normalized_server,
        hydrate=False,
    ) or [])
    if not unified_candidates:
        return '没找到这个玩家喵，请检查昵称或服务器。BlitzStars 查询网站：https://www.blitzstars.com/'
    candidates = unified_candidates
    auto_selected = _should_auto_select_stats_candidate(candidates, preferred_region=normalized_server)
    if auto_selected is not None:
        candidates = [auto_selected]
    if len(candidates) > 1:
        _store_pending_entry('query', context, query=nickname, candidates=candidates, server_hint=normalized_server)
        return _query_candidate_reply(nickname, candidates, preferred_region=normalized_server)
    if division_hint and candidates:
        actual = str((candidates[0].get('clan_tag') or candidates[0].get('clan') or '')).strip()
        evt = 'wotb_query_division_hint_match' if (actual and division_hint.lower() in actual.lower()) else 'wotb_query_division_hint_mismatch'
        _log(evt, {'raw_target': f'{division_hint} {nickname}'.strip(), 'division_hint': division_hint, 'nickname_query': nickname, 'actual_clan_tag': actual, 'target_type': 'player'})
    return _with_wotb_stats_daily_pass(context, lambda: _query_profile_by_candidate(context, candidates[0], force_refresh=force_refresh, source='profile_query'), feature='WOTB 战绩查询')


def _query_bound_binding(context: dict[str, Any], binding: dict[str, Any], *, force_refresh: bool = False) -> str:
    server = str(binding.get('region', '') or '')
    nickname = str(binding.get('nickname', '') or '')
    account_id = int(binding.get('account_id') or 0)
    try:
        bundle = _build_profile_bundle(server, nickname, account_id, force_refresh=force_refresh)
    except Exception:
        return '实时查询失败喵，暂时不能确认最新战绩，请稍后再试。'
    profile = bundle.get('profile') or {}
    clan_change_text = _update_binding_snapshot(context, binding, profile, bundle)
    bindings = _load_bindings()
    bucket = _get_scope_bucket(bindings, context)
    bucket[str(binding.get('user_id', ''))] = binding
    _save_bindings(bindings)
    with contextlib.suppress(Exception):
        note = _sync_permissions_from_wotb_profile(context, str(binding.get('user_id') or ''), profile, bundle, source='force_refresh' if force_refresh else 'query_bound_binding', emit_user_note=bool(str(binding.get('user_id') or '') == str(context.get('user_id') or '')))
    _store_detail_query_context(context, nickname=str((bundle.get('profile') or {}).get('nickname') or nickname), server=str((bundle.get('profile') or {}).get('region') or server), player_id=str((bundle.get('profile') or {}).get('_id') or account_id), source='my_stats', bundle=bundle)
    reply = _format_profile_reply(bundle, clan_change_text=clan_change_text)
    if note:
        reply = f"{reply}\n{note}"[:1400]
    return reply


def _parse_detail_command(text: str) -> tuple[bool, str]:
    raw = str(text or '').strip()
    compact = re.sub(r'\s+', '', raw)
    if raw in DETAIL_STATS_COMMANDS or compact in DETAIL_STATS_COMMANDS:
        return True, ''
    prefixes = ('详细战绩', '查看详细战绩', '战绩详情', '详细数据', '深度战绩', '详情战绩', '查详细战绩', '查战绩详情')
    for p in prefixes:
        if raw.startswith(p):
            return True, raw[len(p):].strip()
        if compact.startswith(p):
            return True, compact[len(p):].strip()
    return False, ''


def _handle_detail_stats(context: dict[str, Any], text: str) -> str:
    t0 = _utc_now()
    _log('wotb_detail_query_requested', {'group_id': str(context.get('group_id') or ''), 'user_id': str(context.get('user_id') or ''), 'content': text[:80]})
    hit, arg = _parse_detail_command(text)
    if not hit:
        return ''

    target_nickname = ''
    target_server = None
    target_player_id = ''
    pending_detail_context: dict[str, Any] | None = None
    mention_target = _detect_query_target(f'查战绩 {arg}'.strip(), context) if arg else None
    if mention_target and mention_target[0] == 'mention' and mention_target[1]:
        binding = _find_binding_for_user(context, mention_target[1]['user_id'])
        if binding:
            target_nickname = str(binding.get('nickname') or '')
            target_server = str(binding.get('region') or '')
            target_player_id = str(binding.get('account_id') or '')
        else:
            auto = _suggest_autobind_for_mentioned_unbound(context, mention_target[1])
            if '并匹配到 BlitzStars 昵称：' in str(auto or ''):
                m = re.search(r'并匹配到 BlitzStars 昵称：\s*([A-Za-z0-9_\-.]+)\s*/\s*([A-Za-z]+)', str(auto))
                if m:
                    target_nickname = m.group(1)
                    target_server = m.group(2)
    elif arg:
        s, n = _parse_server_and_name(arg)
        division_hint, nickname_clean = _extract_division_hint_and_query(n)
        target_nickname = str(nickname_clean or '').strip()
        target_server = s
        if division_hint:
            _log('wotb_query_division_prefix_detected', {'raw_target': str(n or '')[:120], 'division_hint': division_hint, 'nickname_query': target_nickname, 'target_type': 'player'})
            _log('wotb_query_game_id_extracted_from_prefixed_text', {'raw_target': str(n or '')[:120], 'division_hint': division_hint, 'nickname_query': target_nickname, 'target_type': 'player'})

    if not target_nickname:
        pending, expired = _load_detail_query_context(context)
        if pending:
            pending_detail_context = pending
            _log('wotb_detail_query_context_loaded', {'group_id': str(context.get('group_id') or ''), 'user_id': str(context.get('user_id') or ''), 'player_name': str(pending.get('player_name') or pending.get('nickname_hint') or ''), 'server': str(pending.get('server') or ''), 'source': str(pending.get('source') or ''), 'conversation_scope': str(pending.get('conversation_scope') or '')})
            target_nickname = str(pending.get('player_name') or pending.get('nickname_hint') or '')
            target_server = str(pending.get('server') or '')
            target_player_id = str(pending.get('account_id') or '')
        else:
            _log('wotb_detail_query_context_missing', {'group_id': str(context.get('group_id') or ''), 'user_id': str(context.get('user_id') or ''), 'expired': bool(expired)})
            return '请先查询一个玩家喵，例如：查战绩 LeonYellow，然后再回复：详细战绩。'

    if target_nickname and not str(target_player_id or '').isdigit():
        cands = list(resolve_wotb_account_candidates(
            target_nickname,
            context='detail_stats',
            requester_id=str(context.get('user_id') or ''),
            target_user_id=str(context.get('user_id') or ''),
            preferred_region=target_server,
        ) or [])
        if cands:
            pick = cands[0]
            target_nickname = str(pick.get('canonical_nickname') or pick.get('nickname') or target_nickname)
            target_server = str(pick.get('region') or pick.get('server') or target_server or '')
            target_player_id = str(pick.get('account_id') or pick.get('_id') or pick.get('player_id') or '')

    server_norm = normalize_server(str(target_server or '')) or 'asia'
    _log('wotb_detail_trace_started', {'trace_id': _get_trace_id(context), 'account_id': str(target_player_id or ''), 'server': server_norm, 'nickname': target_nickname})
    live_bundle: dict[str, Any] = {}

    def _build_detail_bundle(s: str, pid: int | str) -> dict[str, Any]:
        # Detail stats intentionally bypass the lightweight basic-query bundle.
        # It needs fresh API period_stats and top_tanks, so read the API detail path directly.
        bundle = _build_detail_profile_bundle(s, pid, profile_source='detail_api_direct')
        live_bundle.clear()
        live_bundle.update(bundle if isinstance(bundle, dict) else {})
        return bundle

    try:
        detail = wotb_resolver.fetch_player_detailed_stats(
            target_nickname,
            server_norm,
            player_id=target_player_id,
            force_refresh=False,
            build_profile_fn=_build_detail_bundle,
            normalize_server_fn=normalize_server,
            safe_int=_safe_int,
            safe_float=_safe_float,
            log=_log,
        )
        bundle = live_bundle
    except Exception:
        snapshot_bundle = _detail_query_snapshot_bundle(pending_detail_context, nickname=target_nickname, server=server_norm, player_id=target_player_id)
        if not snapshot_bundle:
            return '实时查询失败喵，暂时不能确认最新战绩，请稍后再试。'
        _log('wotb_detail_query_snapshot_used', {'trace_id': _get_trace_id(context), 'account_id': str(target_player_id or ''), 'server': server_norm, 'nickname': target_nickname})
        bundle = snapshot_bundle
        detail = wotb_resolver.fetch_player_detailed_stats(
            target_nickname,
            server_norm,
            player_id=target_player_id,
            force_refresh=False,
            build_profile_fn=lambda _s, _pid: bundle,
            normalize_server_fn=normalize_server,
            safe_int=_safe_int,
            safe_float=_safe_float,
            log=_log,
        )
    profile = bundle.get('profile') if isinstance(bundle.get('profile'), dict) else {'nickname': target_nickname, 'region': server_norm}
    _log('wotb_detail_formatter_input_provenance', {
        'trace_id': _get_trace_id(context),
        'account_id': str(profile.get('_id') or target_player_id or ''),
        'server': str(profile.get('region') or server_norm),
        'basic_profile_source': str(bundle.get('_profile_source') or ''),
        'detail_source': 'bundle.period_stats+top_tanks',
        'periods_output': detail.get('periods'),
        'top_tanks_output_count': len(list(detail.get('top_tanks') or [])),
        'field_sources': bundle.get('_field_sources') if isinstance(bundle.get('_field_sources'), dict) else {},
    })
    _log('wotb_query_timing_summary', {'trace_id': _get_trace_id(context), 'wotb_timing_total_ms': int((_utc_now() - t0).total_seconds() * 1000), 'query_type': 'detail'})
    return _with_wotb_stats_daily_pass(context, lambda: wotb_formatter.format_player_detail_stats_reply(profile, detail, region_label=_region_label, fmt_int=_fmt_int, fmt_float=_fmt_float, fmt_date=_fmt_date), feature='WOTB 详细战绩')


def _extract_compare_args(text: str) -> tuple[str | None, str | None] | None:
    raw = str(text or '').strip()
    if not raw:
        return None
    work = raw
    compare_prefixes = tuple(sorted(COMPARE_REFRESH_PREFIXES + WOTB_COMPARE_EXPLICIT_PREFIXES + ('对比', '比较'), key=len, reverse=True))
    for prefix in compare_prefixes:
        if work.startswith(prefix):
            work = work[len(prefix):].strip()
            break
    for suffix in ('战绩对比', '对比', '比较'):
        if work.endswith(suffix):
            work = work[:-len(suffix)].strip()
            break
    match = re.match(r'^(?P<a>.+?)\s*(?:和|跟|vs)\s*(?P<b>.+?)\s*(?:谁更强|谁厉害|谁更猛|谁更适合)?$', work, flags=re.I)
    if match:
        return match.group('a').strip(), match.group('b').strip()
    match = re.match(r'^(?P<a>.+?)\s*和\s*(?P<b>.+?)\s*(?:对比|比较)$', raw)
    if match:
        return match.group('a').strip(), match.group('b').strip()
    return None


def _compare_operand_has_mention(raw_operand: str, context: dict[str, Any]) -> bool:
    if not context:
        return False
    mentions, rest = _extract_operand_mentions(raw_operand, context)
    if len(mentions) != 1:
        return False
    return not str(rest or '').strip()


def _compare_operand_is_explicit_player(raw_operand: str, context: dict[str, Any] | None = None) -> bool:
    operand = str(raw_operand or '').strip()
    if not operand:
        return False
    compact = re.sub(r'\s+', '', operand)
    if compact in SELF_COMPARE_OPERANDS:
        return True
    if context and _compare_operand_has_mention(operand, context):
        return True
    _server, nickname = _parse_server_and_name(operand)
    return _is_strict_queryable_game_nickname(nickname)


def _looks_like_compare_command(text: str, context: dict[str, Any] | None = None) -> bool:
    raw = str(text or '').strip()
    if not raw or not any(keyword in raw for keyword in COMPARE_KEYWORDS):
        return False
    parsed = _extract_compare_args(raw)
    if not parsed:
        return False
    left, right = parsed
    if not left or not right:
        return False

    compact = re.sub(r'\s+', '', raw)
    lower = raw.lower()
    mentioned_users = _extract_nonbot_mentions(context or {}, raw) if context else []
    has_mention = bool(mentioned_users) or '@' in raw
    has_server = any(token in lower or token in raw for token in SERVER_TOKENS)
    has_stats_keyword = any(token in lower or token in raw for token in WOTB_STATS_SIGNAL_WORDS)
    explicit_player_operands = _compare_operand_is_explicit_player(left, context) and _compare_operand_is_explicit_player(right, context)
    has_explicit_prefix = any(compact.startswith(prefix) for prefix in WOTB_COMPARE_EXPLICIT_PREFIXES)

    player_signal = explicit_player_operands

    operand_tank_like = lambda s: bool(TANK_COMPARE_PATTERN.search(str(s or '').lower()) or any(h in str(s or '').lower() for h in TANK_COMPARE_HINTS))
    tank_guard = (operand_tank_like(left) and operand_tank_like(right)) or bool(TANK_COMPARE_PATTERN.search(lower))

    payload = {
        'content_preview': raw[:160],
        'player_signal': bool(player_signal),
        'explicit_player_operands': bool(explicit_player_operands),
        'tank_compare_guard': bool(tank_guard),
        'decision': 'return_none',
    }
    _log('wotb_compare_candidate_checked', payload)

    if not player_signal:
        _log('wotb_compare_rejected_no_player_signal', payload)
        # plain compare like: 对比 LeonYellow 和 youvery6 -> require explicit stats keyword
        if re.search(r'(对比|比较).+(和|跟|vs).+', raw, flags=re.I):
            _log('wotb_compare_rejected_ambiguous_plain_compare', payload)
        return False

    if tank_guard and not has_stats_keyword and not has_explicit_prefix:
        _log('wotb_compare_rejected_tank_compare', payload)
        return False

    payload['decision'] = 'trigger'
    _log('wotb_compare_triggered', payload)
    return True


def _extract_operand_mentions(raw_text: str, context: dict[str, Any]) -> tuple[list[str], str]:
    mentions: list[str] = []
    remaining = str(raw_text or '')
    for mention in _extract_nonbot_mentions(context, raw_text):
        marker_a = f"@{mention['display']}"
        marker_b = f"@{mention['user_id']}"
        touched = False
        if marker_a in remaining:
            remaining = remaining.replace(marker_a, ' ', 1)
            touched = True
        if marker_b in remaining:
            remaining = remaining.replace(marker_b, ' ', 1)
            touched = True
        if touched:
            mentions.append(mention['user_id'])
    return mentions, re.sub(r'\s+', ' ', remaining).strip()


def _make_compare_subject(kind: str, raw: str, **extra: Any) -> dict[str, Any]:
    data = {'kind': kind, 'raw': raw}
    data.update(extra)
    return data


def _compare_log_payload(context: dict[str, Any], **extra: Any) -> dict[str, Any]:
    payload = {
        'user_id': str(context.get('user_id', '') or ''),
        'group_id': str(context.get('group_id', '') or ''),
    }
    payload.update(extra)
    return payload


def _resolve_compare_subject(raw_text: str, context: dict[str, Any], *, actor: str, force_refresh: bool = False) -> tuple[dict[str, Any] | None, str | None]:
    cleaned = str(raw_text or '').strip()
    mentions, rest = _extract_operand_mentions(cleaned, context)
    if len(mentions) > 1:
        return None, '一次只能 @ 一个用户作为对比对象喵。'
    raw_compact = re.sub(r'\s+', '', cleaned)
    if raw_compact == '我' or raw_compact.startswith('我和'):
        binding = _find_binding_for_user(context, str(context.get('user_id', '') or ''))
        if not binding:
            return None, '你还没有绑定 WOTB 账号喵，先发送 @Alyx 绑定WOTB账号 昵称。'
        return _make_compare_subject('binding', raw_text, binding=binding, actor=actor, force_refresh=force_refresh), None
    if mentions:
        binding = _find_binding_for_user(context, mentions[0])
        if not binding:
            return None, '对方还没有绑定 WOTB 账号喵。'
        return _make_compare_subject('binding', raw_text, binding=binding, actor=actor, force_refresh=force_refresh), None
    server, nickname = _parse_server_and_name(rest or cleaned)
    if not nickname:
        return None, '请用：@Alyx 对比 玩家A 和 玩家B。'
    return _make_compare_subject('nickname', raw_text, nickname=nickname, server=server, actor=actor, force_refresh=force_refresh), None


def _load_compare_subject(subject: dict[str, Any], context: dict[str, Any], *, force_refresh: bool = False) -> tuple[dict[str, Any] | None, str | None]:
    actor = str(subject.get('actor', '') or '?')
    if subject.get('kind') == 'binding':
        binding = subject.get('binding') if isinstance(subject.get('binding'), dict) else None
        if not binding:
            _log('wotb_compare_profile_fetch_failed', _compare_log_payload(context, side=actor, reason='invalid_binding'))
            return None, '绑定信息无效喵。'
        server = str(binding.get('region', '') or '')
        nickname = str(binding.get('nickname', '') or '')
        account_id = int(binding.get('account_id') or 0)
        _log('wotb_compare_profile_fetch_started', _compare_log_payload(context, side=actor, source_type='binding', region=_region_label(server)))
        try:
            bundle = _build_detail_profile_bundle(server, account_id, profile_source='compare_detail_api_direct')
        except BlitzStarsUnavailable:
            _log('wotb_compare_profile_fetch_failed', _compare_log_payload(context, side=actor, source_type='binding', reason='blitzstars_unavailable', region=_region_label(server)))
            return None, f"BlitzStars 暂时查不到 {nickname or subject.get('raw', '其中一方')} 的数据喵，稍后再试。"
        _log('wotb_compare_detail_bundle_loaded', _compare_log_payload(context, side=actor, source_type='binding', region=_region_label(server), top_tanks_count=len(list(bundle.get('top_tanks') or [])), has_30d=bool(((bundle.get('period_stats') or {}).get('30d') or {}).get('battles'))))
        _log('wotb_compare_profile_fetch_success', _compare_log_payload(context, side=actor, source_type='binding', region=_region_label(server)))
        return {'source_type': 'binding', 'raw': subject.get('raw', ''), 'server': server, 'nickname': nickname, 'account_id': account_id, 'bundle': bundle, 'binding': binding}, None
    nickname = str(subject.get('nickname', '') or '')
    server = normalize_server(subject.get('server'))
    _log('wotb_compare_profile_fetch_started', _compare_log_payload(context, side=actor, source_type='nickname', region=_region_label(server or '')))
    try:
        candidates = _search_candidates(nickname, server)
    except BlitzStarsUnavailable:
        _log('wotb_compare_profile_fetch_failed', _compare_log_payload(context, side=actor, source_type='nickname', reason='blitzstars_unavailable', region=_region_label(server or '')))
        return None, f'BlitzStars 暂时查不到 {nickname} 的数据喵，稍后再试。'
    if not candidates:
        _log('wotb_compare_profile_fetch_failed', _compare_log_payload(context, side=actor, source_type='nickname', reason='not_found', region=_region_label(server or '')))
        return None, f'BlitzStars 暂时查不到 {nickname} 的数据喵，稍后再试。'
    if server:
        exact = [c for c in candidates if normalize_server(str(c.get('region', '') or c.get('server', ''))) == server]
        if len(exact) == 1:
            candidates = exact
        elif len(exact) > 1:
            candidates = exact
    if len(candidates) > 1:
        _log('wotb_compare_profile_fetch_failed', _compare_log_payload(context, side=actor, source_type='nickname', reason='multiple_candidates'))
        return None, f'这个昵称有多个候选，请指定服务器，例如：对比 {nickname} ASIA 和 另一个玩家。'
    chosen = candidates[0]
    resolved_server = normalize_server(str(chosen.get('region', '') or chosen.get('server', ''))) or 'asia'
    account_id = int(chosen.get('account_id') or chosen.get('_id') or chosen.get('player_id') or 0)
    resolved_nickname = str(chosen.get('nickname', '') or nickname)
    try:
        bundle = _build_detail_profile_bundle(resolved_server, account_id, profile_source='compare_detail_api_direct')
    except BlitzStarsUnavailable:
        _log('wotb_compare_profile_fetch_failed', _compare_log_payload(context, side=actor, source_type='nickname', reason='bundle_fetch_failed', region=_region_label(resolved_server)))
        return None, f'BlitzStars 暂时查不到 {resolved_nickname} 的数据喵，稍后再试。'
    _log('wotb_compare_detail_bundle_loaded', _compare_log_payload(context, side=actor, source_type='nickname', region=_region_label(resolved_server), top_tanks_count=len(list(bundle.get('top_tanks') or [])), has_30d=bool(((bundle.get('period_stats') or {}).get('30d') or {}).get('battles'))))
    _log('wotb_compare_profile_fetch_success', _compare_log_payload(context, side=actor, source_type='nickname', region=_region_label(resolved_server)))
    return {'source_type': 'nickname', 'raw': subject.get('raw', ''), 'server': resolved_server, 'nickname': resolved_nickname, 'account_id': account_id, 'bundle': bundle}, None


def _compare_player_struct(bundle: dict[str, Any]) -> dict[str, Any]:
    profile = bundle.get('profile') or {}
    stats_all = ((profile.get('statistics') or {}).get('all') or {})
    stats_special = ((profile.get('statistics') or {}).get('special') or {})
    clan_info = bundle.get('clan_info') or {}
    period_stats = bundle.get('period_stats') or {}
    top_tanks = []
    for item in list(bundle.get('top_tanks', []) or [])[:3]:
        if not isinstance(item, dict):
            continue
        top_tanks.append({
            'tank_name': item.get('tank_name'),
            'battles': item.get('battles'),
            'winrate': item.get('winrate'),
            'avg_damage': item.get('average_damage'),
            'wn8': item.get('wn8'),
        })
    battles = stats_all.get('battles')
    wins = stats_all.get('wins')
    damage_dealt = stats_all.get('damage_dealt')
    xp = stats_all.get('xp')
    survived = stats_all.get('survived_battles')
    computed_winrate = (float(wins) / float(battles) * 100) if battles and wins is not None else None
    computed_avg_damage = (float(damage_dealt) / float(battles)) if battles and damage_dealt is not None else None
    computed_avg_xp = (float(xp) / float(battles)) if battles and xp is not None else None
    computed_survival = (float(survived) / float(battles) * 100) if battles and survived is not None else None
    return {
        'nickname': profile.get('nickname'),
        'server': str(profile.get('region', '') or ''),
        'battles': battles,
        'winrate': stats_special.get('winrate') if stats_special.get('winrate') is not None else computed_winrate,
        'avg_damage': stats_special.get('dpb') if stats_special.get('dpb') is not None else computed_avg_damage,
        'wn8_or_winrate8': (profile.get('statistics') or {}).get('wn8'),
        'avg_xp': computed_avg_xp,
        'survival_rate': computed_survival,
        'last_battle_time': profile.get('last_battle_time'),
        'clan': {'tag': clan_info.get('clan_tag'), 'name': clan_info.get('clan_name')},
        'period_stats': {'30d': period_stats.get('30d') or {}},
        'top_tanks': top_tanks,
    }


def build_wotb_compare_context(player_a: dict[str, Any], player_b: dict[str, Any]) -> dict[str, Any]:
    a = _compare_player_struct(player_a.get('bundle') or {})
    b = _compare_player_struct(player_b.get('bundle') or {})
    last_a = _days_since(a.get('last_battle_time'))
    last_b = _days_since(b.get('last_battle_time'))

    def _diff(v1: Any, v2: Any) -> float | int | None:
        if v1 is None or v2 is None:
            return None
        try:
            if isinstance(v1, int) and isinstance(v2, int):
                return int(v1) - int(v2)
            return float(v1) - float(v2)
        except Exception:
            return None

    return {
        'player_a': a,
        'player_b': b,
        'diff': {
            'winrate_diff': _diff(a.get('winrate'), b.get('winrate')),
            'battles_diff': _diff(a.get('battles'), b.get('battles')),
            'avg_damage_diff': _diff(a.get('avg_damage'), b.get('avg_damage')),
            'wn8_diff': _diff(a.get('wn8_or_winrate8'), b.get('wn8_or_winrate8')),
            'activity_diff_days': _diff(last_a, last_b),
        },
    }


def _fmt_compare_last_battle(ts: Any) -> str:
    return _fmt_date(ts)


def _format_compare_base(context_data: dict[str, Any]) -> str:
    return wotb_formatter.format_compare_base(context_data, fmt_int=_fmt_int, fmt_float=_fmt_float, format_period_line=_format_period_line, fmt_date=_fmt_date)



def _format_compare_diff_line(label: str, value: Any, *, suffix: str = '', digits: int = 1, reverse_activity: bool = False) -> str:
    return wotb_formatter.format_compare_diff_line(label, value, suffix=suffix, digits=digits, reverse_activity=reverse_activity)



def _format_named_compare_diff_line(label: str, value: Any, left_name: str, right_name: str, *, suffix: str = '', digits: int = 1, reverse_activity: bool = False) -> str:
    return wotb_formatter.format_named_compare_diff_line(label, value, left_name, right_name, suffix=suffix, digits=digits, reverse_activity=reverse_activity)



def _compare_context_text(context_data: dict[str, Any]) -> str:
    return wotb_formatter.compare_context_text(context_data, region_label=_region_label, fmt_int=_fmt_int, fmt_float=_fmt_float, fmt_date=_fmt_date, format_period_line=_format_period_line)



def _looks_like_clan_selection(text: str, *, allow_generic: bool = False) -> bool:
    compact = _selection_compact(text)
    if re.match(r'^(?:查军团|查询军团|查战队|查询战队|查clan|clan|查)第?\d+个?$', compact, re.I):
        return True
    if allow_generic and re.match(r'^(?:选择|选)第?\d+个?$', compact, re.I):
        return True
    return False


def _extract_clan_query_args(raw: str) -> tuple[str | None, str, bool]:
    return wotb_resolver.extract_clan_query_args(raw, clan_query_prefixes=CLAN_QUERY_PREFIXES, parse_server_and_name=_parse_server_and_name)



def _clan_candidate_lines(candidates: list[dict[str, Any]]) -> list[str]:
    return wotb_formatter.clan_candidate_lines(candidates, region_label=_region_label, fmt_int=_fmt_int)



def _clan_candidate_reply(query: str, candidates: list[dict[str, Any]]) -> str:
    return wotb_formatter.clan_candidate_reply(query, candidates, region_label=_region_label, fmt_int=_fmt_int)



def _format_clan_reply(profile: dict[str, Any], members: list[dict[str, Any]], *, include_members: bool = False) -> str:
    return wotb_formatter.format_clan_reply(profile, members, include_members=include_members, region_label=_region_label, fmt_int=_fmt_int, fmt_float=_fmt_float, safe_int=_safe_int, build_clan_30d_stats=_build_clan_30d_stats, log=_log)



def _build_clan_30d_stats(members: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return wotb_resolver.build_clan_30d_stats(members, safe_int=_safe_int, safe_float=_safe_float)



def _extract_roles_from_members(profile: dict[str, Any], members: list[dict[str, Any]]) -> dict[str, Any]:
    leader = (profile.get('leader') or None) if isinstance(profile, dict) else None
    deputies = profile.get('deputies') if isinstance(profile.get('deputies'), list) else []
    if leader and deputies:
        return {'leader': leader, 'deputies': deputies}
    role_map_leader = {'commander', 'clan commander', 'leader'}
    role_map_deputy = {'executive officer', 'deputy commander', 'deputy'}
    got_leader = leader if isinstance(leader, dict) else None
    got_deputies = [x for x in deputies if isinstance(x, dict)]
    for m in members:
        if not isinstance(m, dict):
            continue
        role = str(m.get('role_raw') or '').strip().lower().replace('_', ' ')
        role = re.sub(r'\s+', ' ', role)
        nick = str(m.get('nickname') or '').strip()
        if not nick:
            continue
        row = {'nickname': nick, 'role': role or None}
        if role in role_map_leader and not got_leader:
            got_leader = row
        elif role in role_map_deputy:
            got_deputies.append(row)
    return {'leader': got_leader, 'deputies': got_deputies[:5]}


def _query_clan(context: dict[str, Any], raw_arg: str, *, force_refresh: bool = False, include_members: bool = False) -> str:
    server, query, include_members2 = _extract_clan_query_args(raw_arg)
    include_members = include_members or include_members2
    if not query:
        return '请告诉我要查的军团喵，比如：查军团 HHC ASIA'
    _log('wotb_clan_search_requested', {'query': query, 'server': server, 'include_members': include_members})
    _log('wotb_clan_search_started', {'query': query, 'server': server})
    candidates = search_clan_by_tag_or_name(query, server)
    _log('wotb_clan_search_result', {'query': query, 'server': server, 'count': len(candidates)})
    if not candidates:
        return '没找到这个军团喵，请检查军团tag/名称或服务器。'
    if len(candidates) > 1 and not server:
        _store_pending_entry('clan', context, query=query, candidates=candidates, server_hint=server, extra={'include_members': include_members})
        _log('wotb_clan_candidates_created', {'query': query, 'count': len(candidates)})
        return _clan_candidate_reply(query, candidates)
    chosen = candidates[0]
    chosen_server = normalize_server(str(chosen.get('server') or chosen.get('region') or '')) or server or 'asia'
    clan_id = chosen.get('clan_id') or chosen.get('tag') or query
    cached = _clan_cache_get(chosen_server, clan_id, force_refresh=force_refresh)
    if cached:
        profile = cached.get('clan_profile') or cached.get('profile') or {}
        members = cached.get('members') or []
        member_30d_stats = cached.get('member_30d_stats') or _build_clan_30d_stats(members)
    else:
        _log('wotb_clan_profile_fetch_started', {'server': chosen_server, 'clan_id': str(clan_id)})
        profile = fetch_clan_profile(chosen_server, clan_id)
        members = fetch_clan_members(chosen_server, clan_id)
        member_30d_stats = _build_clan_30d_stats(members)
        changes = fetch_clan_recent_changes(chosen_server, clan_id)
        if changes:
            _log('wotb_clan_history_change_detected', {'server': chosen_server, 'clan_id': str(clan_id), 'change_count': len(changes)})
        _clan_cache_set(chosen_server, clan_id, {'profile': profile, 'clan_profile': profile, 'members': members, 'member_30d_stats': member_30d_stats})
        _log('wotb_clan_profile_fetch_success', {'server': chosen_server, 'clan_id': str(clan_id), 'members': len(members)})
        _log('wotb_clan_members_fetch_success', {'server': chosen_server, 'clan_id': str(clan_id), 'members': len(members)})
    if not members:
        members = fetch_clan_members(chosen_server, clan_id)
        member_30d_stats = _build_clan_30d_stats(members)
    roles = _extract_roles_from_members(profile, members)
    profile['leader'] = roles.get('leader')
    profile['deputies'] = roles.get('deputies')
    _log('wotb_clan_motto_extracted', {'tag': str(profile.get('tag') or ''), 'server': str(profile.get('server') or ''), 'has_motto': bool(profile.get('motto'))})
    _log('wotb_clan_leader_extracted', {'tag': str(profile.get('tag') or ''), 'server': str(profile.get('server') or ''), 'leader_found': bool((profile.get('leader') or {}).get('nickname') if isinstance(profile.get('leader'), dict) else False)})
    _log('wotb_clan_deputies_extracted', {'tag': str(profile.get('tag') or ''), 'server': str(profile.get('server') or ''), 'deputy_count': len(profile.get('deputies') or []) if isinstance(profile.get('deputies'), list) else 0})
    if member_30d_stats:
        _log('wotb_clan_30d_stats_extracted', {'tag': str(profile.get('tag') or ''), 'server': str(profile.get('server') or ''), 'member_30d_count': len(member_30d_stats)})
    else:
        _log('wotb_clan_30d_stats_missing', {'tag': str(profile.get('tag') or ''), 'server': str(profile.get('server') or '')})
    return _format_clan_reply(profile, members, include_members=include_members)


def _query_clan_candidate(candidate: dict[str, Any], *, force_refresh: bool = False, include_members: bool = False) -> str:
    chosen_server = normalize_server(str(candidate.get('server') or candidate.get('region') or '')) or 'asia'
    clan_id = candidate.get('clan_id') or candidate.get('tag') or candidate.get('name') or ''
    cached = _clan_cache_get(chosen_server, clan_id, force_refresh=force_refresh)
    if cached:
        profile = cached.get('clan_profile') or cached.get('profile') or {}
        members = cached.get('members') or []
        member_30d_stats = cached.get('member_30d_stats') or _build_clan_30d_stats(members)
    else:
        _log('wotb_clan_profile_fetch_started', {'server': chosen_server, 'clan_id': str(clan_id)})
        profile = fetch_clan_profile(chosen_server, clan_id)
        members = fetch_clan_members(chosen_server, clan_id)
        member_30d_stats = _build_clan_30d_stats(members)
        changes = fetch_clan_recent_changes(chosen_server, clan_id)
        if changes:
            _log('wotb_clan_history_change_detected', {'server': chosen_server, 'clan_id': str(clan_id), 'change_count': len(changes)})
        _clan_cache_set(chosen_server, clan_id, {'profile': profile, 'clan_profile': profile, 'members': members, 'member_30d_stats': member_30d_stats})
        _log('wotb_clan_profile_fetch_success', {'server': chosen_server, 'clan_id': str(clan_id), 'members': len(members)})
        _log('wotb_clan_members_fetch_success', {'server': chosen_server, 'clan_id': str(clan_id), 'members': len(members)})
    if not members:
        members = fetch_clan_members(chosen_server, clan_id)
        member_30d_stats = _build_clan_30d_stats(members)
    roles = _extract_roles_from_members(profile, members)
    profile['leader'] = roles.get('leader')
    profile['deputies'] = roles.get('deputies')
    if member_30d_stats:
        _log('wotb_clan_30d_stats_extracted', {'tag': str(profile.get('tag') or ''), 'server': str(profile.get('server') or ''), 'member_30d_count': len(member_30d_stats)})
    else:
        _log('wotb_clan_30d_stats_missing', {'tag': str(profile.get('tag') or ''), 'server': str(profile.get('server') or '')})
    return _format_clan_reply(profile, members, include_members=include_members)


WOTB_COMPARE_COMPLETION_OPERATION = 'wotb_compare.complete.v1'


def _queue_compare_evaluation(
    context_data: dict[str, Any],
    context: dict[str, Any],
    base_reply: str,
) -> dict[str, Any]:
    prompt = (
        _compare_context_text(context_data)
        + '\n\n简短评价要求：只基于以上对比数据，用 3 到 6 句话直接评价。不要联网，不要编造缺失字段，不要用 A/B 代指，请直接使用玩家昵称。请同时参考 30 DAYS CHANGE 和 Top Tanks，并说明谁更强、谁更活跃、谁更适合军团任务/输出；如果数据不足，请明确说明。'
    )
    user_id = str(context.get('user_id') or '').strip()
    group_id = str(context.get('group_id') or '').strip()
    scene = 'group' if group_id else 'private'
    message_id = str(context.get('message_id') or '').strip() or f'wotb-compare-{uuid.uuid4().hex}'
    payload = {
        'content': prompt,
        'current_user_message': prompt,
        'task_type': 'wotb_compare',
        'requires_web': False,
        'message_id': message_id,
        'user': {'user_id': user_id, 'role': 'user'},
        'group': {'group_id': group_id, 'allowed': True},
        'conversation_context': {'recent': [], 'summary': ''},
        'raw_content': prompt,
        'source_facts': [],
        'knowledge_context': [],
        'current_speaker': {
            'user_id': user_id,
            'group_id': group_id,
            'display_name': str(context.get('display_name') or context.get('nickname') or user_id),
        },
        'answer_constraints': {
            'must_use_knowledge_context': False,
            'must_not_contradict_source_facts': True,
            'no_external_homonym': True,
        },
        'wotb_compare_context': context_data,
        'plugin_completion': {
            'plugin': 'wotb',
            'operation': WOTB_COMPARE_COMPLETION_OPERATION,
            'base_reply': str(base_reply or ''),
        },
        'reply_delivery': {
            'final_reply_only': True,
            'direct_bot_mention': scene == 'group',
            'mention_sender': scene == 'group',
        },
    }
    submitter = _MODEL_TASK_SUBMITTER
    if not callable(submitter):
        return {'queued': False, 'reason': 'air_mcp_submitter_unavailable'}
    try:
        result = submitter(
            payload,
            scene=scene,
            user_id=user_id,
            group_id=group_id,
            message_id=message_id,
            session_id='',
        )
    except Exception as exc:
        return {'queued': False, 'reason': exc.__class__.__name__}
    task_id = str((result or {}).get('task_id') or '') if isinstance(result, dict) else ''
    session_id = str((result or {}).get('session_id') or '') if isinstance(result, dict) else ''
    if not task_id or not session_id:
        return {'queued': False, 'reason': 'missing_submit_identity'}
    return {'queued': True, 'task_id': task_id, 'session_id': session_id}


def complete_compare_evaluation(completion: dict[str, Any], raw_output: str) -> dict[str, str]:
    if str(completion.get('operation') or '') != WOTB_COMPARE_COMPLETION_OPERATION:
        return {'status': 'invalid_completion', 'reply_text': ''}
    base_reply = str(completion.get('base_reply') or '').strip()
    evaluation = str(raw_output or '').strip()
    if not evaluation or evaluation in {
        'NO_REPLY', '__NO_REPLY__', '这个我现在不太确定喵。',
        '我想了一下但还没想好喵。', '我这边生成回复失败了喵，请稍后再试。',
    }:
        return {'status': 'fallback_base', 'reply_text': base_reply[:800]}
    return {
        'status': 'completed',
        'reply_text': f'{base_reply}\n\nAlyx 评价：\n{evaluation}'.strip()[:800],
    }


def _handle_compare(context: dict[str, Any], text: str, *, force_refresh: bool = False) -> dict[str, Any] | str:
    _log('wotb_compare_requested', _compare_log_payload(context, force_refresh=force_refresh))
    parsed = _extract_compare_args(text)
    if not parsed:
        _log('wotb_compare_parse_failed', _compare_log_payload(context))
        return '请用：@Alyx 对比 玩家A 和 玩家B。'
    left_raw, right_raw = parsed
    subject_a, error = _resolve_compare_subject(left_raw, context, actor='A', force_refresh=force_refresh)
    if error:
        _log('wotb_compare_parse_failed', _compare_log_payload(context, side='A', reason=error))
        return error
    _log('wotb_compare_target_resolved', _compare_log_payload(context, side='A', source_type=str(subject_a.get('kind', '') or 'unknown')))
    subject_b, error = _resolve_compare_subject(right_raw, context, actor='B', force_refresh=force_refresh)
    if error:
        _log('wotb_compare_parse_failed', _compare_log_payload(context, side='B', reason=error))
        return error
    _log('wotb_compare_target_resolved', _compare_log_payload(context, side='B', source_type=str(subject_b.get('kind', '') or 'unknown')))
    loaded_a, error_a = _load_compare_subject(subject_a or {}, context, force_refresh=force_refresh)
    loaded_b, error_b = _load_compare_subject(subject_b or {}, context, force_refresh=force_refresh)
    if error_a and error_b:
        return 'BlitzStars 暂时查不到其中一方数据喵，稍后再试。'
    if error_a:
        return error_a
    if error_b:
        return error_b
    compare_context = build_wotb_compare_context(loaded_a or {}, loaded_b or {})
    _log('wotb_compare_context_built', _compare_log_payload(context))
    charged = _with_wotb_stats_daily_pass(
        context,
        lambda: {'handled': True, 'reply': _format_compare_base(compare_context)[:800]},
        feature='WOTB 战绩对比',
    )
    if not isinstance(charged, dict):
        return charged
    base_reply = str(charged.get('reply') or '').strip()
    _log('wotb_compare_qqma_eval_started', _compare_log_payload(context))
    queued = _queue_compare_evaluation(compare_context, context, base_reply)
    if bool(queued.get('queued')):
        _log('wotb_compare_qqma_eval_queued', _compare_log_payload(
            context, task_id=str(queued.get('task_id') or ''),
            session_id=str(queued.get('session_id') or ''),
        ))
        return {'handled': True, 'reply': ''}
    _log('wotb_compare_qqma_eval_failed', _compare_log_payload(
        context, reason=str(queued.get('reason') or ''),
    ))
    _log('wotb_compare_fallback_used', _compare_log_payload(context))
    return charged


def _my_stats(context: dict[str, Any], *, force_refresh: bool = False) -> str:
    user_id = str(context.get('user_id', '') or '')
    bindings = _load_bindings()
    bucket = _get_scope_bucket(bindings, context)
    binding = bucket.get(user_id)
    if not isinstance(binding, dict):
        raise WotbCommandError('not_bound')
    if force_refresh:
        last_manual = str(binding.get('last_manual_refresh_at') or '')
        if last_manual:
            try:
                elapsed = (_utc_now() - datetime.fromisoformat(last_manual)).total_seconds()
                if elapsed < REFRESH_MIN_INTERVAL_SECONDS:
                    raise WotbCommandError('refresh_too_soon')
            except WotbCommandError:
                raise
            except Exception:
                pass
        binding['last_manual_refresh_at'] = _utc_now().isoformat()
        bucket[user_id] = binding
        _save_bindings(bindings)
    return _with_wotb_stats_daily_pass(context, lambda: _query_bound_binding(context, binding, force_refresh=force_refresh), feature='WOTB 我的战绩')


def _my_clan(context: dict[str, Any], *, force_refresh: bool = False) -> str:
    user_id = str(context.get('user_id', '') or '')
    bindings = _load_bindings()
    binding = _find_binding_for_user(context, user_id)
    if not binding:
        raise WotbCommandError('not_bound')
    server = normalize_server(str(binding.get('region') or binding.get('server') or '')) or 'asia'
    clan_tag = ''
    try:
        bundle = _build_profile_bundle(server, str(binding.get('nickname') or ''), int(binding.get('account_id') or 0), force_refresh=True)
        clan = (bundle.get('clan_info') or {}) if isinstance(bundle.get('clan_info'), dict) else {}
        clan_tag = str(clan.get('clan_tag') or clan.get('tag') or '').strip()
    except Exception:
        return '实时查询失败喵，暂时不能确认最新战绩，请稍后再试。'
    if not clan_tag:
        return '你当前没有可用的军团信息喵。'
    # 对齐普通“查军团”最新结果，避免绑定侧旧缓存导致场均等字段缺失。
    return _query_clan(context, f'查军团 {clan_tag} {server}', force_refresh=True if not force_refresh else force_refresh, include_members=False)


def _unbind_self(context: dict[str, Any]) -> str:
    wotb_binding.configure(globals())
    return wotb_binding._unbind_self(context)



def _clear_user_pending(context: dict[str, Any], target_user_id: str) -> None:
    wotb_pending.clear_user_pending(context, target_user_id, load_json=_load_json, save_json=_save_json, pending_bind_path=PENDING_BIND_PATH, pending_query_path=PENDING_QUERY_PATH, pending_clan_query_path=PENDING_CLAN_QUERY_PATH)



def _unbind_target(context: dict[str, Any], target_user_id: str) -> tuple[bool, bool]:
    wotb_binding.configure(globals())
    return wotb_binding._unbind_target(context, target_user_id)



def maybe_handle_unbind_command(content: str, context: dict[str, Any]) -> dict[str, Any] | None:
    wotb_binding.configure(globals())
    return wotb_binding.maybe_handle_unbind_command(content, context)



def _hydrate_binding(binding: dict[str, Any]) -> dict[str, Any]:
    _log('wotb_stale_profile_cache_ignored', {'user_id': str(binding.get('user_id') or ''), 'nickname': str(binding.get('nickname') or '')})
    return binding


def _list_bound_members(context: dict[str, Any]) -> str:
    bucket = _get_scope_bindings(context)
    if not bucket:
        return '当前还没有绑定 WOTB 成员喵。'
    lines = ['当前已绑定 WOTB 成员：']
    for user_id, binding in list(bucket.items())[:20]:
        binding = _hydrate_binding(dict(binding))
        clan = binding.get('clan') or {}
        lines.append(
            f"• {binding.get('qq_display_name', user_id)} | {binding.get('nickname', '未知')} / {_region_label(str(binding.get('region', '')))} | {clan.get('clan_tag') or clan.get('tag') or '暂无'} | 职位：{_role_display(clan.get('role'), clan.get('role_raw'))} | 最近游戏：{_fmt_date(binding.get('last_battle_time'))} | 胜率 {_fmt_float(binding.get('winrate'), 2, '%')} | 场次 {_fmt_int(binding.get('battles'))}"
        )
    return '\n'.join(lines)[:1400]


def _list_inactive_members(context: dict[str, Any]) -> str:
    bucket = _get_scope_bindings(context)
    if not bucket:
        return '当前还没有绑定 WOTB 成员喵。'
    groups = {30: [], 14: [], 7: []}
    for user_id, binding in bucket.items():
        binding = _hydrate_binding(dict(binding))
        days = _days_since(binding.get('last_battle_time'))
        if days is None:
            continue
        clan = binding.get('clan') or {}
        line = f"• {binding.get('qq_display_name', user_id)} | {binding.get('nickname', '未知')} / {_region_label(str(binding.get('region', '')))} | {clan.get('clan_tag') or clan.get('tag') or '暂无'} | 职位：{_role_display(clan.get('role'), clan.get('role_raw'))} | {days} 天"
        if days > 30:
            groups[30].append(line)
        elif days > 14:
            groups[14].append(line)
        elif days > 7:
            groups[7].append(line)
    lines = ['WOTB 未活跃成员：']
    for threshold in (30, 14, 7):
        lines.append(f'超过 {threshold} 天：')
        lines.extend(groups[threshold][:8] or ['• 无'])
    return '\n'.join(lines)[:1400]


def _recent_clan_changes(context: dict[str, Any]) -> str:
    history = _load_clan_history()
    changes = history.get(GLOBAL_CLAN_HISTORY_KEY, []) if isinstance(history, dict) else []
    if not changes:
        return '最近还没有记录到军团变动喵。'
    lines = ['最近军团变动：']
    for item in changes[-10:][::-1]:
        lines.append(
            f"• {item.get('qq_display_name', item.get('user_id', '未知'))} | {item.get('nickname', '未知')} | {item.get('old_clan', {}).get('tag', '无')} -> {item.get('new_clan', {}).get('tag', '无')} | 职位：{_role_display(item.get('new_clan', {}).get('role'), item.get('new_clan', {}).get('role_raw'))} | {str(item.get('detected_at', ''))[:16]}"
        )
    return '\n'.join(lines)[:1400]


def _member_summary(context: dict[str, Any]) -> str:
    bucket = _get_scope_bindings(context)
    if not bucket:
        return '当前还没有绑定 WOTB 成员喵。'
    active7 = active14 = active30 = 0
    clan_counter: Counter[str] = Counter()
    role_counter: Counter[str] = Counter()
    for _, raw_binding in bucket.items():
        binding = _hydrate_binding(dict(raw_binding))
        days = _days_since(binding.get('last_battle_time'))
        if days is not None and days <= 7:
            active7 += 1
        if days is not None and days <= 14:
            active14 += 1
        if days is not None and days <= 30:
            active30 += 1
        clan_tag = str((binding.get('clan') or {}).get('clan_tag') or (binding.get('clan') or {}).get('tag') or '暂无')
        clan_counter[clan_tag] += 1
        role_counter[_role_display((binding.get('clan') or {}).get('role'), (binding.get('clan') or {}).get('role_raw'))] += 1
    top_clans = ' / '.join(f'{tag}:{count}' for tag, count in clan_counter.most_common(3)) or '无'
    top_roles = ' / '.join(f'{role}:{count}' for role, count in role_counter.most_common(4)) or '无'
    return (
        'WOTB 成员摘要：\n'
        f'绑定人数：{len(bucket)}\n'
        f'7 天活跃：{active7}\n'
        f'14 天活跃：{active14}\n'
        f'30 天活跃：{active30}\n'
        f'主要军团：{top_clans}\n'
        f'职位分布：{top_roles}'
    )[:1400]


def _force_refresh_other(context: dict[str, Any], target_user_id: str) -> str:
    bindings = _load_bindings()
    bucket = _get_scope_bucket(bindings, context)
    binding = bucket.get(target_user_id)
    if not isinstance(binding, dict):
        return '没找到这个绑定用户喵。'
    _query_bound_binding(context, binding, force_refresh=True)
    return f"已刷新：{binding.get('nickname', '未知')} / {_region_label(str(binding.get('region', '')))}"


def _delete_other_binding(context: dict[str, Any], target_user_id: str) -> str:
    bindings = _load_bindings()
    bucket = _get_scope_bucket(bindings, context)
    if target_user_id not in bucket:
        return '没找到这个绑定用户喵。'
    bucket.pop(target_user_id, None)
    _save_bindings(bindings)
    return f'已删除 {target_user_id} 的 WOTB 绑定喵。'


def _admin_bind_other(context: dict[str, Any], raw_arg: str, *, allow_replace: bool, action_label: str) -> str:
    wotb_binding.configure(globals())
    return wotb_binding._admin_bind_other(context, raw_arg, allow_replace=allow_replace, action_label=action_label)



def _admin_unbind_other(context: dict[str, Any], raw_arg: str) -> str:
    wotb_binding.configure(globals())
    return wotb_binding._admin_unbind_other(context, raw_arg)



def _extract_target_id(text: str, prefixes: tuple[str, ...]) -> str:
    for prefix in prefixes:
        if text.startswith(prefix):
            return text[len(prefix):].strip()
    return ''


def _looks_like_bot_mention_as_admin_target(context: dict[str, Any], raw_arg: str) -> bool:
    text = str(raw_arg or '').strip()
    if text.startswith('@'):
        return False
    segments = [seg for seg in (context.get('message_segments', []) or []) if isinstance(seg, dict) and seg.get('type') == 'at']
    return len(segments) == 1 and bool(text)


def _extract_admin_target_and_arg(context: dict[str, Any], raw_arg: str) -> tuple[str | None, str | None, str | None]:
    text = str(raw_arg or '').strip()
    if not text:
        return None, None, 'missing_target'
    mentions = _extract_nonbot_mentions(context, text)
    if len(mentions) > 1:
        return None, None, 'multi_target'
    if mentions:
        mention = mentions[0]
        cleaned = _normalize_bind_nickname_arg(_strip_mentions(text, context).strip())
        if not cleaned:
            return mention['user_id'], mention.get('display') or mention['user_id'], None
        return mention['user_id'], mention.get('display') or mention['user_id'], cleaned
    parts = text.split(maxsplit=1)
    if not parts:
        return None, None, 'missing_target'
    if parts[0].isdigit():
        return parts[0], parts[0], parts[1].strip() if len(parts) > 1 else None
    return None, None, 'missing_target'


def _normalize_bind_nickname_arg(raw_arg: str) -> str:
    tokens = [t for t in str(raw_arg or '').strip().split() if t]
    if len(tokens) < 2:
        return str(raw_arg or '').strip()
    server_token = ''
    if normalize_server(tokens[-1]):
        server_token = tokens[-1]
        tokens = tokens[:-1]
    if len(tokens) >= 2 and tokens[-1] == tokens[-2]:
        tokens = tokens[:-1]
    if server_token:
        tokens.append(server_token)
    return ' '.join(tokens).strip()


def _admin_bind_usage(action: str) -> str:
    return f'请用“{action} <user_id> <昵称>”喵，也可以 @目标用户。'


def _parse_delegate_bind_command(context: dict[str, Any], text: str) -> dict[str, Any] | None:
    wotb_binding.configure(globals())
    return wotb_binding._parse_delegate_bind_command(context, text)



def _handle_delegate_bind_command(context: dict[str, Any], text: str) -> str | None:
    wotb_binding.configure(globals())
    return wotb_binding._handle_delegate_bind_command(context, text)



def _with_identity_warn(reply: str | dict[str, Any], ctx: dict[str, Any]) -> str | dict[str, Any]:
    warn = str(ctx.get('_identity_warn') or '').strip()
    if not warn:
        return reply
    if isinstance(reply, dict):
        text = str(reply.get('reply') or '').strip()
        if text:
            reply['reply'] = f"{warn}\n{text}"
        return reply
    text = str(reply or '').strip()
    return f"{warn}\n{text}" if text else warn


def _looks_like_wotb_command(text: str, context: dict[str, Any]) -> bool:
    if not text:
        return False
    prefix_groups = [
        QUERY_PREFIXES,
        CLAN_QUERY_PREFIXES,
        CLAN_REFRESH_PREFIXES,
        BIND_PREFIXES,
        ADMIN_BIND_PREFIXES,
        ADMIN_REBIND_PREFIXES,
        ADMIN_UNBIND_PREFIXES,
        FORCE_REFRESH_PREFIXES,
        DELETE_BIND_PREFIXES,
        REFRESH_PREFIXES,
        COMPARE_REFRESH_PREFIXES,
    ]
    if any(text.startswith(prefix) for prefix in QUERY_PREFIXES):
        if _looks_like_mention_query(text, context):
            return True
        if _parse_strict_prefixed_player_query(text, QUERY_PREFIXES):
            return True
        return False
    if _parse_strict_prefixed_player_query(text, GENERIC_QUERY_PREFIXES):
        return True
    if any(text.startswith(prefix) for prefixes in prefix_groups[1:] for prefix in prefixes):
        return True
    if _parse_delegate_bind_command(context, text):
        return True
    if text.startswith('代绑第') or text.startswith('绑定第'):
        return True
    if text in (MY_STATS_COMMANDS | DETAIL_STATS_COMMANDS | UNBIND_COMMANDS | LIST_BOUND_COMMANDS | INACTIVE_COMMANDS | CLAN_CHANGE_COMMANDS | SUMMARY_COMMANDS):
        return True
    if _looks_like_compare_command(text, context) or _looks_like_query_selection(text) or _looks_like_bind_selection(text) or _looks_like_clan_selection(text):
        return True
    if _parse_generic_query_command(text):
        return True
    if _parse_player_refresh_command(text):
        return True
    if _parse_detail_command(text)[0]:
        return True
    return _looks_like_mention_query(text, context)


def _is_unbound_autobind_bypass_text(text: str) -> bool:
    t = str(text or '').strip()
    if not t:
        return True
    if is_identity_bypass_command_text(t):
        return True
    if _parse_player_refresh_command(t):
        return True
    if t in {'help', '帮助'}:
        return True
    compact = re.sub(r'\s+', '', t)
    if '授权' in compact or '撤销' in compact:
        return True
    return False


def try_handle(content: str, context: dict | None = None) -> str | dict | None:
    text = str(content or '').strip()
    ctx = dict(context or {})
    _log('wotb_trace_started', _trace_payload(ctx, query=text[:160]))
    user_id = str(ctx.get('user_id', '') or '')
    scene = str(ctx.get('scene', '') or '')
    group_id = str(ctx.get('group_id', '') or '').strip()

    unbind_reply = maybe_handle_unbind_command(text, ctx)
    if isinstance(unbind_reply, dict) and unbind_reply.get('handled'):
        return unbind_reply

    delegate_bind_reply = _handle_delegate_bind_command(ctx, text)
    if isinstance(delegate_bind_reply, str):
        return {'handled': True, 'reply': delegate_bind_reply}

    auto_bind_confirm = maybe_handle_auto_bind_confirmation(text, ctx)
    if isinstance(auto_bind_confirm, dict) and auto_bind_confirm.get('handled'):
        return auto_bind_confirm

    if scene == 'group' and _looks_like_wotb_command(text, ctx) and not is_feature_enabled(group_id, 'wotb'):
        return {'handled': True, 'reply': '该群暂未开启 WOTB 功能喵。'}

    if scene == 'group' and _looks_like_wotb_command(text, ctx) and not has_user_binding(ctx, user_id) and not _is_unbound_autobind_bypass_text(text):
        reply = suggest_auto_bind_for_unbound(ctx, text)
        if any(x in str(reply or '') for x in ['你还没有绑定游戏ID喵', '我没能从你的群名片里识别出游戏ID喵']):
            _log('chat_gate_unbound_generic_reply_used', {'group_id': group_id, 'target_user_id': user_id, 'actor_user_id': user_id, 'content': text[:80]})
        return {'handled': True, 'reply': reply}

    if scene == 'group' and text in REFRESH_IDENTITY_INDEX_COMMANDS:
        if not _is_leader_or_above(user_id):
            return {'handled': True, 'reply': '这个管理指令现在只对团长及以上开放喵。'}
        payload = build_group_card_identity_index(group_id, force_refresh=True)
        idx = payload.get('index') if isinstance(payload.get('index'), dict) else {}
        dup = sum(1 for _, v in idx.items() if isinstance(v, dict) and bool(v.get('duplicate')))
        return {'handled': True, 'reply': f'已刷新群身份索引喵。识别到 {len(idx)} 个游戏ID，其中重复 {dup} 个。'}

    explicit_query = any(text.startswith(prefix) for prefix in QUERY_PREFIXES)
    needs_identity_gate = (
        text in MY_STATS_COMMANDS
        or _looks_like_compare_command(text, ctx)
        or _looks_like_mention_query(text, ctx)
        or text.startswith('刷新我的战绩')
        or text.startswith('刷新我的WOTB')
    )
    if scene == 'group' and needs_identity_gate:
        gate = identity_gate_check(group_id, user_id, text, explicit_query=explicit_query)
        if not gate.get('allowed', True):
            return {'handled': True, 'reply': str(gate.get('reply') or '身份校验未通过喵。')}
        if gate.get('action') == 'warn' and gate.get('warn'):
            ctx['_identity_warn'] = str(gate.get('warn') or '')

    query_pending, query_expired = _load_pending_entry('query', ctx)
    bind_pending, bind_expired = _load_pending_entry('bind', ctx)
    clan_pending, clan_expired = _load_pending_entry('clan', ctx)
    wotb_pending.purge_expired_detail_queries(load_json=_load_json, save_json=_save_json, parse_iso=_parse_iso, utc_now=_utc_now, pending_detail_query_path=PENDING_DETAIL_QUERY_PATH)
    delegate_pending_all = _load_pending_delegate_bindings()
    delegate_pending = delegate_pending_all.get(_pending_key(ctx)) if isinstance(delegate_pending_all.get(_pending_key(ctx)), dict) else None
    if not bind_pending and delegate_pending:
        bind_pending = dict(delegate_pending)
        bind_pending['command_type'] = 'proxy_bind'
        bind_pending['operator_user_id'] = str(delegate_pending.get('actor_user_id') or '')
        bind_pending['_legacy_delegate_pending'] = True
    if clan_expired:
        _log('wotb_clan_candidate_pending_expired', {'group_id': str(ctx.get('group_id') or ''), 'user_id': user_id})

    if query_pending and bind_pending and any(text.startswith(prefix) for prefix in GENERIC_SELECTION_PREFIXES):
        return '你现在同时有查询候选和绑定候选，请说“绑定第1个”或“查战绩 LeonYellow ASIA”喵。'

    if query_pending and clan_pending and any(text.startswith(prefix) for prefix in GENERIC_SELECTION_PREFIXES):
        return '当前同时有玩家和军团候选，请说“查军团第1个”或“查战绩第1个”喵。'

    if _looks_like_bind_selection(text, allow_generic=bool(bind_pending)):
        if not bind_pending:
            if bind_expired:
                return '绑定候选已过期喵，请重新发送昵称。'
            if _is_proxy_bind_selection(text):
                return '当前没有待确认的代绑候选喵，请先发送：代绑账号 @用户 游戏昵称。'
            return '当前没有待确认的绑定候选喵，请先发送：绑定账号 游戏昵称。'

        command_type = str(bind_pending.get('command_type') or '').strip() or ('proxy_bind' if str(bind_pending.get('target_user_id') or '') and str(bind_pending.get('target_user_id') or '') != str(bind_pending.get('operator_user_id') or bind_pending.get('target_user_id') or '') else 'self_bind')
        operator_user_id = str(bind_pending.get('operator_user_id') or ctx.get('user_id') or '')
        target_user_id = str(bind_pending.get('target_user_id') or ctx.get('user_id') or '')
        actor_user_id = str(ctx.get('user_id') or '')
        if command_type == 'proxy_bind' and operator_user_id and actor_user_id != operator_user_id:
            return '只有发起代绑的人可以选择候选喵。'

        candidates = list(bind_pending.get('candidates', []) or [])
        token = _extract_selection_token(text)
        chosen = _pick_candidate(candidates, token)
        if not chosen:
            if token and str(token).isdigit() and candidates:
                return f'候选编号超出范围喵，请在 1 到 {len(candidates)} 之间选择。'
            if command_type == 'proxy_bind':
                return format_bind_candidate_reply(candidates, confirmation_example='代绑第1个', server_example='代绑 ASIA')
            return _bind_candidate_reply(candidates)

        _clear_pending_entry('bind', ctx)
        if bind_pending.get('_legacy_delegate_pending'):
            delegate_pending_all.pop(_pending_key(ctx), None)
            _save_pending_delegate_bindings(delegate_pending_all)
        reply = _finalize_bind_candidate(
            ctx,
            target_user_id,
            chosen,
            target_display_name=str(bind_pending.get('target_display_name') or ''),
            allow_replace=bool(bind_pending.get('allow_replace', command_type == 'proxy_bind')),
            bypass_daily_limit=bool(bind_pending.get('bypass_daily_limit', command_type == 'proxy_bind')),
        )
        if command_type == 'proxy_bind':
            _log('wotb_delegate_bind_success', {
                'target_user_id': target_user_id,
                'query': str(bind_pending.get('query') or ''),
                'server': str(bind_pending.get('server_hint') or ''),
                'by_role': 'leader_or_above',
                'via_pending_choice': True,
            })
        return reply

    if query_pending and _looks_like_query_selection(text, allow_generic=True):
        chosen = _pick_candidate(list(query_pending.get('candidates', []) or []), _extract_selection_token(text))
        if chosen:
            _clear_pending_entry('query', ctx)
            return _query_profile_by_candidate(ctx, chosen, source='profile_query')
        return _query_candidate_reply(
            str(query_pending.get('query', '昵称') or '昵称'),
            list(query_pending.get('candidates', []) or []),
            preferred_region=str(query_pending.get('server_hint') or '') or None,
        )

    if _looks_like_clan_selection(text, allow_generic=bool(clan_pending)):
        if not clan_pending:
            _log('wotb_clan_candidate_pending_missing', {'group_id': str(ctx.get('group_id') or ''), 'user_id': user_id, 'text': text[:80]})
            return '当前没有待选择的军团候选喵，请先发送：查军团 军团名。' if not clan_expired else '军团候选已过期喵，请重新查一次军团。'
        idx_token = _extract_selection_token(text)
        idx_val = int(idx_token) if (idx_token or '').isdigit() else None
        _log('wotb_clan_candidate_select_requested', {
            'group_id': str(ctx.get('group_id') or ''),
            'user_id': user_id,
            'index': idx_val,
            'candidate_count': len(list(clan_pending.get('candidates', []) or [])),
        })
        chosen = _pick_candidate(list(clan_pending.get('candidates', []) or []), _extract_selection_token(text))
        if chosen:
            _clear_pending_entry('clan', ctx)
            _log('wotb_clan_candidate_selected', {
                'group_id': str(ctx.get('group_id') or ''),
                'user_id': user_id,
                'index': idx_val,
                'candidate_count': len(list(clan_pending.get('candidates', []) or [])),
                'selected_tag': str(chosen.get('tag') or ''),
                'selected_server': str(chosen.get('server') or chosen.get('region') or ''),
            })
            return _query_clan_candidate(chosen, force_refresh=False, include_members=bool(clan_pending.get('include_members')))
        _log('wotb_clan_candidate_index_invalid', {
            'group_id': str(ctx.get('group_id') or ''),
            'user_id': user_id,
            'index': idx_val,
            'candidate_count': len(list(clan_pending.get('candidates', []) or [])),
        })
        return '没有这个编号喵，请选择列表中的编号。'

    if bind_pending and _looks_like_bind_selection(text, allow_generic=True):
        chosen = _pick_candidate(list(bind_pending.get('candidates', []) or []), _extract_selection_token(text))
        if chosen:
            _clear_pending_entry('bind', ctx)
            return _finalize_bind_candidate(
                ctx,
                str(bind_pending.get('target_user_id') or user_id),
                chosen,
                target_display_name=str(bind_pending.get('target_display_name') or ''),
                allow_replace=bool(bind_pending.get('allow_replace', False)),
                bypass_daily_limit=bool(bind_pending.get('bypass_daily_limit', False)),
            )
        return _bind_candidate_reply(list(bind_pending.get('candidates', []) or []))

    for prefix in COMPARE_REFRESH_PREFIXES:
        if text.startswith(prefix):
            if scene == 'group' and not is_feature_enabled(group_id, 'wotb_compare'):
                return {'handled': True, 'reply': '该群暂未开启 WOTB 对比功能喵。'}
            return _with_identity_warn(_handle_compare(ctx, text, force_refresh=True), ctx)

    if _looks_like_compare_command(text, ctx):
        if scene == 'group' and not is_feature_enabled(group_id, 'wotb_compare'):
            return {'handled': True, 'reply': '该群暂未开启 WOTB 对比功能喵。'}
        return _with_identity_warn(_handle_compare(ctx, text, force_refresh=False), ctx)

    if _parse_detail_command(text)[0]:
        try:
            return _with_identity_warn(_handle_detail_stats(ctx, text), ctx)
        except BlitzStarsUnavailable:
            _log('wotb_detail_stats_fetch_failed', {'group_id': str(ctx.get('group_id') or ''), 'user_id': str(ctx.get('user_id') or ''), 'reason': 'unavailable'})
            return 'BlitzStars 暂时查不到详细战绩喵，稍后再试。'
        except Exception as exc:
            _log('wotb_detail_stats_fetch_failed', {'group_id': str(ctx.get('group_id') or ''), 'user_id': str(ctx.get('user_id') or ''), 'reason': str(exc)[:120]})
            return '详细战绩暂时获取失败喵，请稍后再试。'

    for prefix in QUERY_PREFIXES:
        if text.startswith(prefix):
            if _looks_like_mention_query(text, ctx):
                try:
                    return _with_identity_warn(_query_player(ctx, text, force_refresh=False), ctx)
                except BlitzStarsUnavailable:
                    return 'BlitzStars 暂时查不到这个账号喵，稍后再试。'
            parsed = _parse_strict_prefixed_player_query(text, QUERY_PREFIXES)
            if not parsed:
                _log('wotb_query_strict_gate_skipped', {'raw_content': text[:160], 'prefix': prefix})
                return None
            query, server = parsed
            try:
                return _query_by_name(ctx, query, server, force_refresh=False)
            except BlitzStarsUnavailable:
                return 'BlitzStars 暂时查不到这个账号喵，稍后再试。'

    for prefix in CLAN_QUERY_PREFIXES:
        if text.startswith(prefix):
            if scene == 'group' and not is_feature_enabled(group_id, 'wotb_clan_search'):
                return {'handled': True, 'reply': '该群暂未开启 WOTB 军团查询功能喵。'}
            try:
                return _query_clan(ctx, text, force_refresh=False, include_members=('成员' in prefix))
            except BlitzStarsUnavailable:
                _log('wotb_clan_profile_fetch_failed', {'query': text[:80], 'reason': 'unavailable'})
                return 'BlitzStars 暂时查不到这个军团喵，稍后再试。'

    refresh_cmd = _parse_player_refresh_command(text)
    if refresh_cmd:
        _log('wotb_skill_route_claimed', {
            'raw_content': str(refresh_cmd.get('raw_content') or text),
            'query': str(refresh_cmd.get('query') or ''),
            'server': refresh_cmd.get('server'),
            'force_refresh': bool(refresh_cmd.get('force_refresh')),
            'claimed_by_skill': True,
        })
        _log('wotb_refresh_command_parsed', {
            'raw_content': str(refresh_cmd.get('raw_content') or text),
            'query': str(refresh_cmd.get('query') or ''),
            'server': refresh_cmd.get('server'),
            'force_refresh': bool(refresh_cmd.get('force_refresh')),
        })
        try:
            _log('wotb_refresh_force_started', {
                'raw_content': str(refresh_cmd.get('raw_content') or text),
                'query': str(refresh_cmd.get('query') or ''),
                'server': refresh_cmd.get('server'),
                'force_refresh': bool(refresh_cmd.get('force_refresh')),
            })
            lookup = resolve_wotb_player(
                str(refresh_cmd.get('query') or ''),
                server=refresh_cmd.get('server'),
                force_refresh=True,
                broad_search=True,
            )
            candidates = list(lookup.get('candidates') or [])
            if not candidates:
                reason = str(lookup.get('resolve_reason') or '')
                _log('wotb_refresh_force_failed', {
                    'raw_content': str(refresh_cmd.get('raw_content') or text),
                    'query': str(refresh_cmd.get('query') or ''),
                    'server': refresh_cmd.get('server'),
                    'force_refresh': True,
                    'reason': reason or 'not_found',
                })
                return '没找到这个玩家喵，请检查昵称或服务器。BlitzStars 查询网站：https://www.blitzstars.com/'
            selected = candidates[0]
            _log('wotb_refresh_force_success', {
                'raw_content': str(refresh_cmd.get('raw_content') or text),
                'query': str(refresh_cmd.get('query') or ''),
                'server': refresh_cmd.get('server'),
                'force_refresh': True,
                'selected_nickname': str(selected.get('canonical_nickname') or selected.get('nickname') or ''),
                'selected_server': normalize_server(str(selected.get('region') or selected.get('server') or '')),
            })
            return _with_wotb_stats_daily_pass(ctx, lambda: _query_profile_by_candidate(ctx, selected, force_refresh=True, source='profile_query'), feature='WOTB 刷新战绩')
        except BlitzStarsUnavailable:
            _log('wotb_refresh_force_failed', {
                'raw_content': str(refresh_cmd.get('raw_content') or text),
                'query': str(refresh_cmd.get('query') or ''),
                'server': refresh_cmd.get('server'),
                'force_refresh': True,
                'reason': 'unavailable',
            })
            return 'BlitzStars 暂时查不到这个账号喵，稍后再试。'

    generic_query = _parse_generic_query_command(text)
    if generic_query:
        try:
            generic_reply = _handle_generic_query(ctx, text)
            if generic_reply:
                return generic_reply
        except BlitzStarsUnavailable:
            return 'BlitzStars 暂时查不到这个账号/军团喵，稍后再试。'

    if text in MY_STATS_COMMANDS:
        try:
            return _with_identity_warn(_my_stats(ctx), ctx)
        except BlitzStarsUnavailable:
            return 'BlitzStars 暂时查不到这个账号喵，稍后再试。'
        except WotbCommandError:
            return '你还没绑定 WOTB 账号喵。'

    if text in MY_CLAN_COMMANDS:
        try:
            return _with_identity_warn(_my_clan(ctx), ctx)
        except BlitzStarsUnavailable:
            return 'BlitzStars 暂时查不到这个军团喵，稍后再试。'
        except WotbCommandError:
            return '你还没绑定 WOTB 账号喵。'

    for prefix in ADMIN_REBIND_PREFIXES:
        if text.startswith(prefix):
            if not _is_leader_or_above(user_id):
                return '这个管理指令现在只对团长及以上开放喵。'
            try:
                return _admin_bind_other(ctx, text[len(prefix):].strip(), allow_replace=True, action_label=prefix)
            except BlitzStarsUnavailable:
                return 'BlitzStars 暂时查不到这个账号喵，稍后再试。'

    for prefix in ADMIN_BIND_PREFIXES:
        if text.startswith(prefix):
            if not _is_leader_or_above(user_id):
                return '这个管理指令现在只对团长及以上开放喵。'
            try:
                return _admin_bind_other(ctx, text[len(prefix):].strip(), allow_replace=False, action_label=prefix)
            except BlitzStarsUnavailable:
                return 'BlitzStars 暂时查不到这个账号喵，稍后再试。'

    for prefix in BIND_PREFIXES:
        if text.startswith(prefix):
            try:
                bind_arg_raw = _normalize_bind_nickname_arg(text[len(prefix):].strip())
                bot_id = str(ctx.get('self_id') or ctx.get('bot_self_id') or '2267236706')
                if any(m['user_id'] != bot_id for m in _extract_nonbot_mentions(ctx, bind_arg_raw)):
                    return _admin_bind_other(ctx, bind_arg_raw, allow_replace=False, action_label=prefix)
                s_bind, n_bind = _parse_server_and_name(bind_arg_raw)
                division_hint, nickname_clean = _extract_division_hint_and_query(n_bind)
                bind_arg = (f"{s_bind} {nickname_clean}".strip() if s_bind else nickname_clean) if nickname_clean else bind_arg_raw
                if division_hint:
                    _log('wotb_query_division_prefix_detected', {'raw_target': bind_arg_raw[:120], 'division_hint': division_hint, 'nickname_query': nickname_clean, 'target_type': 'player'})
                    _log('wotb_query_game_id_extracted_from_prefixed_text', {'raw_target': bind_arg_raw[:120], 'division_hint': division_hint, 'nickname_query': nickname_clean, 'target_type': 'player'})
                return _bind_account(ctx, bind_arg)
            except BlitzStarsUnavailable:
                return 'BlitzStars 暂时查不到这个账号喵，稍后再试。'

    for prefix in ADMIN_UNBIND_PREFIXES:
        if text.startswith(prefix):
            if not _is_leader_or_above(user_id):
                return '这个管理指令现在只对团长及以上开放喵。'
            return _admin_unbind_other(ctx, text[len(prefix):].strip())

    if text in UNBIND_COMMANDS:
        return _unbind_self(ctx)

    if _looks_like_mention_query(text, ctx):
        try:
            return _with_identity_warn(_query_player(ctx, text, force_refresh=False), ctx)
        except BlitzStarsUnavailable:
            return 'BlitzStars 暂时查不到这个账号喵，稍后再试。'

    if _looks_like_query_selection(text) and not query_pending:
        return '上一次查询候选已经过期喵，请重新输入昵称。' if query_expired or True else None

    if _looks_like_clan_selection(text) and not clan_pending:
        return '上一次军团候选已经过期喵，请重新输入军团名。' if clan_expired or True else None

    if _looks_like_bind_selection(text) and not bind_pending:
        return '没有可继续绑定的候选喵，请先发昵称。' if bind_expired or True else None

    if text in LIST_BOUND_COMMANDS:
        return _list_bound_members(ctx) if _is_leader_or_above(user_id) else '这个管理指令现在只对团长及以上开放喵。'

    if text in INACTIVE_COMMANDS:
        return _list_inactive_members(ctx) if _is_leader_or_above(user_id) else '这个管理指令现在只对团长及以上开放喵。'

    if text in CLAN_CHANGE_COMMANDS:
        return _recent_clan_changes(ctx) if _is_leader_or_above(user_id) else '这个管理指令现在只对团长及以上开放喵。'

    if text in SUMMARY_COMMANDS:
        return _member_summary(ctx) if _is_leader_or_above(user_id) else '这个管理指令现在只对团长及以上开放喵。'

    for prefix in FORCE_REFRESH_PREFIXES:
        if text.startswith(prefix):
            if not _is_leader_or_above(user_id):
                return '这个管理指令现在只对团长及以上开放喵。'
            target = _extract_target_id(text, FORCE_REFRESH_PREFIXES)
            if not target.isdigit():
                return '请给我要刷新的 user_id 喵。'
            try:
                return _force_refresh_other(ctx, target)
            except BlitzStarsUnavailable:
                return 'BlitzStars 暂时查不到这个账号喵，稍后再试。'

    for prefix in DELETE_BIND_PREFIXES:
        if text.startswith(prefix):
            if not _is_leader_or_above(user_id):
                return '这个管理指令现在只对团长及以上开放喵。'
            target = _extract_target_id(text, DELETE_BIND_PREFIXES)
            if not target.isdigit():
                return '请给我要删除绑定的 user_id 喵。'
            return _delete_other_binding(ctx, target)

    for prefix in REFRESH_PREFIXES:
        if text.startswith(prefix):
            arg = text[len(prefix):].strip()
            try:
                if not arg or prefix in {'刷新我的战绩', '刷新我的WOTB'}:
                    return _with_identity_warn(_my_stats(ctx, force_refresh=True), ctx)
                return _query_player(ctx, arg, force_refresh=True)
            except WotbCommandError as exc:
                if str(exc) == 'refresh_too_soon':
                    return '手动刷新太频繁了喵，10 分钟后再试。'
                return '你还没绑定 WOTB 账号喵。'
            except BlitzStarsUnavailable:
                return 'BlitzStars 暂时查不到这个账号喵，稍后再试。'

    for prefix in CLAN_REFRESH_PREFIXES:
        if text.startswith(prefix):
            arg = text[len(prefix):].strip()
            if not arg:
                return '请告诉我要刷新的军团喵，比如：刷新军团 HHC ASIA'
            if not _is_leader_or_above(user_id):
                cooldown = _load_json(STATE_DIR / 'clan_refresh_cooldown.json', {})
                key = _pending_key(ctx)
                last = _parse_iso(str((cooldown.get(key) or {}).get('at') or '')) if isinstance(cooldown.get(key), dict) else None
                if last and (_utc_now() - last).total_seconds() < 600:
                    return '手动刷新太频繁了喵，10 分钟后再试。'
                cooldown[key] = {'at': _utc_now().isoformat()}
                _save_json(STATE_DIR / 'clan_refresh_cooldown.json', cooldown)
            try:
                return _query_clan(ctx, f'查军团 {arg}', force_refresh=True, include_members=('成员' in arg))
            except BlitzStarsUnavailable:
                _log('wotb_clan_profile_fetch_failed', {'query': arg[:80], 'reason': 'refresh_unavailable'})
                return 'BlitzStars 暂时查不到这个军团喵，稍后再试。'

    if re.match(r'^查\s+\S+', text) and not any(text.startswith(p) for p in QUERY_PREFIXES + CLAN_QUERY_PREFIXES):
        return None

    return None
