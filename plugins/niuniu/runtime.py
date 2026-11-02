from __future__ import annotations

import fcntl
import hashlib
import json
import os
import random
import re
import tempfile
import time
import calendar
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from alyx_interaction_runtime.app.audit_logger import audit, preview_text, safe_group_id, safe_user_id
from alyx_interaction_runtime.app.group_registry import is_feature_enabled
from plugins.economy.asset_market import NIUNIU_ITEM_CAP, NIUNIU_ITEM_PRICES
from plugins.economy.state.merit_economy import EconomyError, fund_grant_user, fund_receive_user
from plugins.economy.merit_messages import append_merit_balance_hint
from plugins.economy.state.merit_wallet import MeritError, deduct_merit, get_wallet
from alyx_interaction_runtime.app.snowluma_account_runtime import is_bot_user_id
from alyx_interaction_runtime.app.snowluma_client import get_snowluma_client
from plugins.economy.state.user_warehouse import ITEM_CATALOG, WarehouseError, add_item as warehouse_add_item, apply_changes as warehouse_apply_changes, get_warehouse as warehouse_get_warehouse, item_category as warehouse_item_category, item_label as warehouse_item_label, remove_item as warehouse_remove_item, summary as warehouse_summary
from alyx_interaction_runtime.app.time_service import beijing_now
from alyx_interaction_runtime.app.config_service import get_state_root

BOT_QQ_IDS = {'2267236706'}  # Legacy public constant; runtime checks use is_bot_user_id().

SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'alyx_interaction_runtime'
STATE_DIR = get_state_root() / 'plugins' / 'niuniu'
STATE_PATH = STATE_DIR / 'niuniu_duel.json'
LOCK_PATH = STATE_DIR / 'niuniu_duel.lock'


def configure_state_dir(state_dir: str | Path | None) -> None:
    """Bind all mutable niuniu state to the plugin-owned runtime directory."""
    global STATE_DIR, STATE_PATH, LOCK_PATH
    root = Path(state_dir) if state_dir else get_state_root() / 'plugins' / 'niuniu'
    if not root.is_absolute():
        root = SERVICE_ROOT.parent / root
    STATE_DIR = root.resolve()
    STATE_PATH = STATE_DIR / 'niuniu_duel.json'
    LOCK_PATH = STATE_DIR / 'niuniu_duel.lock'

FEATURE_NAME = 'niuniu_duel'
GLOBAL_GROUP_ID = '__global__'
FATIGUE_MAX_VALUE = 20
FATIGUE_RECOVERY_SECONDS = 120
NIUNIU_INITIAL_POWER = 60
FATIGUE_LIGHT_THRESHOLD = 10
FATIGUE_HEAVY_THRESHOLD = 5
FATIGUE_LIGHT_EFFECTIVE_RATE = 0.80
FATIGUE_HEAVY_EFFECTIVE_RATE = 0.50
FATIGUE_SHRINK_BASE_CHANCE = 0.12
FATIGUE_SHRINK_STEP_CHANCE = 0.04
FATIGUE_SHRINK_MAX_CHANCE = 0.45
NIUNIU_USER_COOLDOWN_SECONDS = 5
NIUNIU_SEASON_POWER_RESET_BRACKETS = (
    (160, 160),
    (130, 130),
    (105, 105),
    (0, NIUNIU_INITIAL_POWER),
)
DUEL_CLOSE_DIFF_MAX = 9
DUEL_BASE_WIN_RATE = 50.0
DUEL_ADVANTAGE_RATE_PER_LENGTH = 0.2
DUEL_ADVANTAGE_CAP = 20.0
INJECT_BASE_ML = 10.0
INJECT_VARIANCE_PERCENT = 100.0
INJECT_POWER_SCALE_PER_100 = 1.0
TARGETED_INJECTION_MERIT_COST = 1
BLOWOUT_RECOVERY_MERIT_COST = 10
DUEL_MERIT_DELTA = 1
DUEL_DAILY_MERIT_NET_MAX = 10
DUEL_DAILY_MERIT_NET_MIN = -10

HELP_COMMANDS = {'牛牛帮助', '牛子帮助', '牛牛决斗帮助', '牛牛菜单'}
PROFILE_COMMANDS = {'我的牛牛', '牛牛', '牛子', '查看牛牛'}
TARGET_PROFILE_COMMANDS = {'他的牛牛', '她的牛牛', 'ta的牛牛'}
RANK_COMMANDS = {'牛牛榜', '牛牛排行', '牛子榜', '牛子排行'}
INJECT_COMMANDS = {'注入'}
INJECT_RANK_COMMANDS = {'注入排行榜', '今日注入排行榜', '注入排行'}
# 牛牛每日签到不再有独立入口；唯一全局签到入口是鹿管签到。
DAILY_COMMANDS: set[str] = set()
RECORD_COMMANDS = {'牛牛记录', '牛牛战报', '牛牛历史', '牛子记录', '牛牛战绩', '牛子战绩'}
RESET_COMMANDS = {'重开牛牛', '重置牛牛', '牛牛重开', '牛子重开'}
WEEK_RANK_COMMANDS = {'牛牛周榜', '牛子周榜'}
MONTH_RANK_COMMANDS = {'牛牛月榜', '牛子月榜'}
SEASON_COMMANDS = {'牛牛赛季', '牛牛冠军', '牛子赛季'}
INVENTORY_COMMANDS = {'牛牛道具', '牛子道具'}
USE_ITEM_PREFIXES = ('使用道具', '使用')
SHOP_COMMANDS = {'牛牛商店', '牛子商店'}
TITLE_COMMANDS = {'牛牛称号', '牛子称号'}
BLOWOUT_RECOVERY_COMMANDS = {'牛牛补缸', '牛子补缸', '补缸', '补牛牛', '补回牛牛', '补回牛子', '修复爆缸', '爆缸补回'}
BOND_PREFIXES = ('牛牛贴贴', '牛子贴贴', '贴贴', '牛牛合体', '牛子合体')
DUEL_PREFIXES = ('牛牛决斗', '牛子决斗', '决斗')
BOUNTY_PREFIXES = ('悬赏', '牛牛悬赏', '牛子悬赏', '牛牛通缉', '牛子通缉')
CANCEL_BOUNTY_PREFIXES = ('撤回悬赏', '取消悬赏', '撤销悬赏', '撤回牛牛悬赏', '取消牛牛悬赏', '撤销牛牛悬赏', '撤回牛子悬赏', '取消牛子悬赏', '撤销牛子悬赏')
CUT_PREFIXES = ('剪牛牛', '剪牛子', '剪注射器')

ITEM_NAMES = {
    item_id.split(':', 1)[1]: warehouse_item_label(item_id)
    for item_id in ITEM_CATALOG
    if item_id.startswith('niuniu:')
}
ITEM_POOL = tuple(ITEM_NAMES.keys())
LEGACY_ITEM_SLUGS = {'magnifier': 'viagra'}
SHOP_ITEM_PRICES = dict(NIUNIU_ITEM_PRICES)
BOUNTY_MIN_MERIT = 2
BOUNTY_MAX_MERIT = 10
BOUNTY_RECYCLE_MERIT = 1
BOUNTY_DEFEATED_LOSS_RATE = 0.10
SHOP_ITEM_ALIASES = {
    '伟哥': 'viagra',
    '护裆': 'guard',
    '护裆卡': 'guard',
    '偷牛卡': 'steal',
    '锁长卡': 'lock',
    '锁长': 'lock',
    '锁牛卡': 'lock',
    '锁牛': 'lock',
    '反转卡': 'reflect',
    '反转': 'reflect',
}
PENDING_EFFECT_NAMES = dict(ITEM_NAMES)
EXERCISE_DELTA_MIN = -1
EXERCISE_DELTA_POWER_DIVISOR = 1000
EXERCISE_FATIGUE_SHRINK_CHANCE_MULTIPLIER = 2.0
EXERCISE_FATIGUE_SHRINK_MIN = 1
EXERCISE_FATIGUE_SHRINK_MAX = 5
NIUNIU_BLOWOUT_CHANCE_PER_POWER = 0.0001
NIUNIU_BLOWOUT_MAX_CHANCE = 1.0
DUEL_ACTOR_WIN_GAIN_RATE = 0.05
DUEL_ACTOR_LOSS_RATE = 0.05
DUEL_TARGET_WIN_GAIN_RATE = 0.02
DUEL_TARGET_LOSS_RATE = 0.02
BOND_SUCCESS_DELTA = 5
BOND_CRASH_DELTA = -5
VIAGRA_EFFECTIVE_BONUS = 15
GUARD_LOSS_REDUCTION = 5
STEAL_EXTRA_POINTS = 3
ITEM_EFFECT_DUEL_ROUNDS = 5


def _now() -> datetime:
    return beijing_now()


def _iso(dt: datetime | None = None) -> str:
    return (dt or _now()).isoformat(timespec='seconds')


def _date_key(dt: datetime | None = None) -> str:
    d = dt or _now()
    return f'{d.year:04d}-{d.month:02d}-{d.day:02d}'


def _week_key(dt: datetime | None = None) -> str:
    d = dt or _now()
    year, week, _weekday = d.isocalendar()
    return f'{year:04d}-W{week:02d}'


def _month_key(dt: datetime | None = None) -> str:
    d = dt or _now()
    return f'{d.year:04d}-{d.month:02d}'


def _canonical_item_slug(item: str) -> str:
    raw = str(item or '').strip()
    if raw == 'lock_gain_block':
        return 'lock'
    return LEGACY_ITEM_SLUGS.get(raw, raw)


def _month_date_range_text(dt: datetime | None = None) -> str:
    d = dt or _now()
    last_day = calendar.monthrange(d.year, d.month)[1]
    return f'{d.year:04d}-{d.month:02d}-01 至 {d.year:04d}-{d.month:02d}-{last_day:02d}'


def _season_title() -> str:
    return f'本赛季牛牛榜（{_month_date_range_text()}）'


def _seconds_until_user_action_ready(user: dict[str, Any], now: datetime | None = None) -> int:
    raw = str(user.get('last_niuniu_action_at') or user.get('last_duel_at') or '').strip()
    if not raw:
        return 0
    try:
        last = datetime.fromisoformat(raw)
    except Exception:
        return 0
    current = now or _now()
    if current.tzinfo is not None and last.tzinfo is None:
        last = last.replace(tzinfo=current.tzinfo)
    elif current.tzinfo is None and last.tzinfo is not None:
        current = current.replace(tzinfo=last.tzinfo)
    remaining = NIUNIU_USER_COOLDOWN_SECONDS - int((current - last).total_seconds())
    return max(0, remaining)


def _mark_user_action(user: dict[str, Any], at: str | None = None) -> None:
    stamp = at or _iso()
    user['last_niuniu_action_at'] = stamp
    user.pop('last_duel_at', None)


def _cooldown_reply(seconds: int) -> str:
    return f'牛牛冷却中，{max(1, int(seconds or 1))} 秒后再来喵。'


def _empty_state() -> dict[str, Any]:
    return {'version': 1, 'groups': {}}


def _quarantine_invalid_state(exc: Exception) -> dict[str, Any]:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    corrupt = STATE_PATH.with_name(f'niuniu_duel.json.corrupt.{time.time_ns()}')
    if STATE_PATH.exists():
        STATE_PATH.replace(corrupt)
    audit(
        'niuniu_state_corrupt_recovered',
        reason=type(exc).__name__,
        detail=preview_text(str(exc), 180),
        corrupt_path=str(corrupt),
    )
    return _empty_state()


def _load_unlocked() -> dict[str, Any]:
    if not STATE_PATH.exists():
        return _empty_state()
    try:
        data = json.loads(STATE_PATH.read_text(encoding='utf-8'))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        return _quarantine_invalid_state(exc)
    if not isinstance(data, dict):
        return _quarantine_invalid_state(ValueError('state root must be an object'))
    groups = data.get('groups', {})
    if not isinstance(groups, dict):
        return _quarantine_invalid_state(ValueError('state groups must be an object'))
    data.setdefault('version', 1)
    data['groups'] = groups
    return data


def _save_unlocked(data: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix='niuniu_duel.', suffix='.tmp', dir=str(STATE_PATH.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.write('\n')
        os.replace(tmp_name, STATE_PATH)
    finally:
        try:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
        except Exception:
            pass


class _StateLock:
    def __enter__(self):
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        self._fh = LOCK_PATH.open('a+', encoding='utf-8')
        fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally:
            self._fh.close()


def _group(data: dict[str, Any], group_id: str) -> dict[str, Any]:
    groups = data.setdefault('groups', {})
    group = groups.setdefault(GLOBAL_GROUP_ID, {'users': {}, 'duels': []})
    group.setdefault('users', {})
    group.setdefault('duels', [])
    group.setdefault('seasons', {})
    group.setdefault('champions', [])
    group.setdefault('bounties', {})
    return group


def _state_scope_id(group_id: str | None = None) -> str:
    return GLOBAL_GROUP_ID


def _base_power(group_id: str, user_id: str) -> int:
    return NIUNIU_INITIAL_POWER


def _int_value(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return default


def _season_reset_power(old_power: int) -> int:
    power = _int_value(old_power, 0)
    for floor, reset_power in NIUNIU_SEASON_POWER_RESET_BRACKETS:
        if power >= floor:
            return reset_power
    return NIUNIU_INITIAL_POWER


def _apply_season_rollover(user: dict[str, Any], group_id: str, user_id: str) -> bool:
    current_season = _month_key()
    previous_season = str(user.get('season_started_at') or '').strip()
    if not previous_season:
        user['season_started_at'] = current_season
        return False
    if previous_season == current_season:
        return False

    old_power = _int_value(user.get('power'), _base_power(group_id, user_id))
    new_power = _season_reset_power(old_power)
    user['power'] = new_power
    user['season_started_at'] = current_season
    user['longest_ever'] = max(_int_value(user.get('longest_ever'), old_power), old_power, new_power)
    audit(
        'niuniu_season_rollover',
        group_id=safe_group_id(group_id),
        user_id=safe_user_id(user_id),
        previous_season=preview_text(previous_season, 20),
        current_season=preview_text(current_season, 20),
        old_power=old_power,
        new_power=new_power,
    )
    return True


def _user(group: dict[str, Any], group_id: str, user_id: str, name: str = '') -> dict[str, Any]:
    users = group.setdefault('users', {})
    user = users.setdefault(user_id, {
        'name': name or user_id,
        'created_at': _iso(),
        'last_seen_at': _iso(),
        'power': _base_power(group_id, user_id),
        'user_id': user_id,
        'wins': 0,
        'losses': 0,
        'draws': 0,
        'streak': 0,
        'best_streak': 0,
        'daily_duels': {},
        'daily_targets': {},
    })
    user['user_id'] = user_id
    seen_groups = user.setdefault('seen_group_ids', [])
    if not isinstance(seen_groups, list):
        seen_groups = []
        user['seen_group_ids'] = seen_groups
    gid = str(group_id or '').strip()
    if gid and gid != GLOBAL_GROUP_ID and gid not in seen_groups:
        seen_groups.append(gid)
    if name:
        user['name'] = name
    user.setdefault('name', name or user_id)
    user.setdefault('created_at', _iso())
    user['last_seen_at'] = _iso()
    user.setdefault('power', _base_power(group_id, user_id))
    user.setdefault('season_started_at', _month_key())
    _apply_season_rollover(user, group_id, user_id)
    user.setdefault('wins', 0)
    user.setdefault('losses', 0)
    user.setdefault('draws', 0)
    user.setdefault('streak', 0)
    user.setdefault('best_streak', 0)
    user.setdefault('daily_duels', {})
    user.setdefault('daily_targets', {})
    legacy_inventory = user.pop('inventory', None)
    if isinstance(legacy_inventory, dict):
        for legacy_item, legacy_count in legacy_inventory.items():
            canonical_item = _canonical_item_slug(str(legacy_item or ''))
            if canonical_item in ITEM_NAMES:
                try:
                    amount = int(legacy_count or 0)
                except Exception:
                    amount = 0
                if amount > 0:
                    try:
                        warehouse_add_item(user_id, _warehouse_item_id(canonical_item), amount, source='niuniu_legacy_inventory_migration')
                    except WarehouseError:
                        pass
    user.setdefault('pending_items', {})
    user.setdefault('daily_rewards', {})
    user.setdefault('daily_exercises', {})
    user.setdefault('fatigue', {})
    _fatigue_value(user)
    user.setdefault('season_stats', {})
    user.setdefault('biggest_win_margin', 0)
    user.setdefault('biggest_loss_margin', 0)
    user.setdefault('longest_ever', int(user.get('power') or _base_power(group_id, user_id)))
    return user


def _display_name(ctx: dict[str, Any], fallback: str = '') -> str:
    for key in ('sender_card', 'display_name', 'nickname'):
        v = str(ctx.get(key) or '').strip()
        if v:
            return v[:40]
    return fallback[:40] if fallback else ''


def _extract_mentions(ctx: dict[str, Any]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for seg in ctx.get('message_segments', []) or []:
        if not isinstance(seg, dict) or seg.get('type') != 'at':
            continue
        data = seg.get('data') if isinstance(seg.get('data'), dict) else {}
        qq = str(data.get('qq') or data.get('id') or '').strip()
        if not qq or is_bot_user_id(qq) or qq in seen:
            continue
        name = str(data.get('card') or data.get('display') or data.get('name') or qq).strip()
        out.append({'user_id': qq, 'name': name[:40]})
        seen.add(qq)
    return out


def _strip_at_text(text: str, ctx: dict[str, Any]) -> str:
    result = str(text or '').strip()
    for seg in ctx.get('message_segments', []) or []:
        if not isinstance(seg, dict) or seg.get('type') != 'at':
            continue
        data = seg.get('data') if isinstance(seg.get('data'), dict) else {}
        tokens = [str(data.get(k) or '').strip() for k in ('name', 'display', 'card', 'qq', 'id')]
        for token in tokens:
            if token:
                result = result.replace(f'@{token}', ' ')
    result = re.sub(r'\[CQ:at,[^\]]+\]', ' ', result)
    return re.sub(r'\s+', ' ', result).strip()


def _normalized_command_text(text: str) -> str:
    return re.sub(r'\s+', '', str(text or '')).lower()


def _matches_command_prefix(compact: str, prefixes: tuple[str, ...]) -> bool:
    normalized = _normalized_command_text(compact)
    return any(normalized.startswith(_normalized_command_text(prefix)) for prefix in prefixes)


def _parse_bounty_merit_amount(text: str) -> int | None:
    match = re.search(r'([1-9]\d*)\s*(?:功勋|勋)?', str(text or ''))
    return int(match.group(1)) if match else None


def _use_item_text_from_body(body: str) -> str:
    raw = str(body or '').strip()
    if _shop_item_id(raw):
        return raw
    compact = _normalized_command_text(raw)
    for alias in sorted(SHOP_ITEM_ALIASES, key=lambda value: len(_normalized_command_text(value)), reverse=True):
        normalized_alias = _normalized_command_text(alias)
        if compact.startswith(f'{normalized_alias}@'):
            return alias
    return raw


def _parse(text: str, ctx: dict[str, Any]) -> dict[str, Any] | None:
    clean = _strip_at_text(text, ctx)
    mentions = _extract_mentions(ctx)
    if not mentions:
        seen_text_mentions: set[str] = set()
        for qq in re.findall(r'@(\d{5,12})', str(text or '')):
            if is_bot_user_id(qq) or qq in seen_text_mentions:
                continue
            seen_text_mentions.add(qq)
            mentions.append({'user_id': qq, 'name': qq})
    for mention in mentions:
        for token in (str(mention.get('user_id') or '').strip(), str(mention.get('name') or '').strip()):
            if token:
                clean = clean.replace(f'@{token}', ' ')
    clean = re.sub(r'\s+', ' ', clean).strip()
    compact = _normalized_command_text(clean)
    if compact in HELP_COMMANDS:
        return {'kind': 'help', 'mentions': mentions}
    if compact in PROFILE_COMMANDS:
        return {'kind': 'profile', 'mentions': mentions}
    if mentions and compact in TARGET_PROFILE_COMMANDS:
        return {'kind': 'profile', 'mentions': mentions}
    if compact in RANK_COMMANDS:
        return {'kind': 'rank', 'mentions': mentions}
    if compact in INJECT_RANK_COMMANDS:
        return {'kind': 'inject_rank', 'mentions': mentions}
    if compact in INJECT_COMMANDS:
        return {'kind': 'inject', 'mentions': mentions}
    if compact in WEEK_RANK_COMMANDS:
        return {'kind': 'week_rank', 'mentions': mentions}
    if compact in MONTH_RANK_COMMANDS:
        return {'kind': 'month_rank', 'mentions': mentions}
    if compact in SEASON_COMMANDS:
        return {'kind': 'season', 'mentions': mentions}
    if compact in DAILY_COMMANDS:
        return {'kind': 'daily', 'mentions': mentions}
    if compact in RECORD_COMMANDS:
        return {'kind': 'records', 'mentions': mentions}
    if compact in INVENTORY_COMMANDS:
        return {'kind': 'inventory', 'mentions': mentions}
    for prefix in USE_ITEM_PREFIXES:
        normalized_prefix = _normalized_command_text(prefix)
        if compact.startswith(normalized_prefix):
            item_text = _use_item_text_from_body(compact[len(normalized_prefix):])
            if prefix == '使用' and not _shop_item_id(item_text):
                continue
            return {'kind': 'use_item', 'item_text': item_text, 'mentions': mentions}
    if compact in SHOP_COMMANDS:
        return {'kind': 'shop', 'mentions': mentions}
    if compact in TITLE_COMMANDS:
        return {'kind': 'title', 'mentions': mentions}
    if compact in BLOWOUT_RECOVERY_COMMANDS:
        return {'kind': 'blowout_recovery', 'mentions': mentions}
    if compact in RESET_COMMANDS:
        return {'kind': 'reset', 'mentions': mentions}
    if mentions and _matches_command_prefix(compact, BOND_PREFIXES):
        return {'kind': 'bond', 'mentions': mentions}
    if mentions and _matches_command_prefix(compact, CANCEL_BOUNTY_PREFIXES):
        return {'kind': 'cancel_bounty', 'mentions': mentions}
    if mentions and _matches_command_prefix(compact, BOUNTY_PREFIXES):
        return {'kind': 'bounty', 'mentions': mentions, 'amount': _parse_bounty_merit_amount(clean)}
    if mentions and _matches_command_prefix(compact, CUT_PREFIXES):
        return {'kind': 'cut', 'mentions': mentions}
    if mentions and _matches_command_prefix(compact, DUEL_PREFIXES):
        return {'kind': 'duel', 'mentions': mentions}
    return None


def is_injection_command_text(text: str, context: dict[str, Any] | None = None) -> bool:
    parsed = _parse(str(text or ''), context or {})
    return bool(isinstance(parsed, dict) and str(parsed.get('kind') or '') == 'inject')


def _plain_name(user_id: str, fallback: str = '') -> str:
    name = str(fallback or '').strip()
    uid = str(user_id or '').strip()
    return (name or uid or '你')[:40]


def _is_numeric_fallback(user_id: str, name: str = '') -> bool:
    uid = str(user_id or '').strip()
    display = str(name or '').strip()
    return bool(uid) and (not display or display == uid or display.isdigit())


def _resolve_group_member_display_name(group_id: str, user_id: str, fallback: str = '') -> str:
    gid = str(group_id or '').strip()
    uid = str(user_id or '').strip()
    fallback_name = str(fallback or '').strip()[:40]
    if not gid or not uid:
        return fallback_name
    try:
        res = get_snowluma_client().get_group_member_info(gid, uid, no_cache=False)
        body = res.get('body') if isinstance(res.get('body'), dict) else {}
        data = body.get('data') if isinstance(body.get('data'), dict) else body
        if isinstance(data, dict):
            card = str(data.get('card') or '').strip()
            if card and card != uid:
                audit('niuniu_target_name_resolved', group_id=safe_group_id(gid), user_id=safe_user_id(uid), name=preview_text(card, 80), source='sender_card')
                return card[:40]
            if _is_numeric_fallback(uid, fallback_name):
                nickname = str(data.get('nickname') or '').strip()
                if nickname and nickname != uid:
                    audit('niuniu_target_name_resolved', group_id=safe_group_id(gid), user_id=safe_user_id(uid), name=preview_text(nickname, 80), source='nickname_fallback')
                    return nickname[:40]
    except Exception as exc:
        audit('niuniu_target_name_resolve_failed', group_id=safe_group_id(gid), user_id=safe_user_id(uid), error=preview_text(str(exc), 120))
    return fallback_name


def _extract_group_member_list(response: dict[str, Any]) -> list[dict[str, Any]]:
    body = response.get('body') if isinstance(response, dict) else {}
    if isinstance(body, dict):
        data = body.get('data')
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict)]
    if isinstance(body, list):
        return [x for x in body if isinstance(x, dict)]
    data = response.get('data') if isinstance(response, dict) else None
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    return []


def _member_list_user_id(member: dict[str, Any]) -> str:
    for key in ('user_id', 'qq', 'uin'):
        value = str(member.get(key) or '').strip()
        if value:
            return value
    return ''


def _member_list_display_name(member: dict[str, Any], user_id: str) -> str:
    for key in ('card', 'card_name', 'nickname', 'nick', 'user_name'):
        value = str(member.get(key) or '').strip()
        if value and value != user_id:
            return value[:40]
    return user_id


def _current_group_members_by_id(group_id: str) -> dict[str, dict[str, Any]]:
    gid = str(group_id or '').strip()
    if not gid or gid == GLOBAL_GROUP_ID or not gid.isdigit():
        return {}
    try:
        res = get_snowluma_client().get_group_member_list(gid)
    except Exception as exc:
        audit('niuniu_group_member_list_failed', group_id=safe_group_id(gid), error=preview_text(str(exc), 120))
        return {}
    if not bool(res.get('ok')):
        audit('niuniu_group_member_list_failed', group_id=safe_group_id(gid), error=preview_text(str((res or {}).get('error') or ''), 120))
        return {}
    members: dict[str, dict[str, Any]] = {}
    for member in _extract_group_member_list(res):
        uid = _member_list_user_id(member)
        if uid:
            members[uid] = member
    return members


def _leading_sender_name(user_id: str, fallback: str = '') -> str:
    return f'@{_plain_name(user_id, fallback)}'


def _title_for_user(user: dict[str, Any]) -> str:
    power = int(user.get('power') or 0)
    wins = int(user.get('wins') or 0)
    losses = int(user.get('losses') or 0)
    streak = int(user.get('streak') or 0)
    if power >= 160 or streak >= 8:
        return '宇宙牛牛'
    if power >= 130 or wins >= 25:
        return '牛牛王'
    if power >= 105 or streak >= 5:
        return '巨牛战士'
    if losses >= wins + 8:
        return '逆风小牛'
    if power <= 35:
        return '迷你牛'
    return '普通牛牛'


def _daily_modifier(group_id: str, user_id: str, day: str | None = None) -> tuple[int, str]:
    return 0, '稳定发挥'


def _daily_count(user: dict[str, Any], key: str, today: str) -> int:
    values = user.get(key) if isinstance(user.get(key), dict) else {}
    try:
        return int(values.get(today) or 0)
    except Exception:
        return 0


def _fatigue_actions(user: dict[str, Any], today: str | None = None) -> int:
    key = today or _date_key()
    return (
        _daily_count(user, 'daily_duels', key)
        + _daily_count(user, 'daily_exercises', key)
        + _daily_count(user, 'daily_injections_done', key)
    )


def _fatigue_value(user: dict[str, Any], now: datetime | None = None) -> int:
    current = now or _now()
    today = _date_key(current)
    state = user.get('fatigue') if isinstance(user.get('fatigue'), dict) else {}
    if str(state.get('day') or '') != today:
        state = {'day': today, 'value': FATIGUE_MAX_VALUE, 'updated_at': _iso(current)}
    raw_value = state.get('value')
    if raw_value is None or raw_value == '':
        raw_value = FATIGUE_MAX_VALUE
    try:
        value = int(raw_value)
    except Exception:
        value = FATIGUE_MAX_VALUE
    value = max(0, min(FATIGUE_MAX_VALUE, value))
    updated_at = str(state.get('updated_at') or '')
    try:
        last = datetime.fromisoformat(updated_at) if updated_at else current
        if current.tzinfo is not None and last.tzinfo is None:
            last = last.replace(tzinfo=current.tzinfo)
        elif current.tzinfo is None and last.tzinfo is not None:
            current = current.replace(tzinfo=last.tzinfo)
    except Exception:
        last = current
    recovered = max(0, int((current - last).total_seconds()) // FATIGUE_RECOVERY_SECONDS)
    if recovered > 0:
        value = min(FATIGUE_MAX_VALUE, value + recovered)
        last = last + timedelta(seconds=recovered * FATIGUE_RECOVERY_SECONDS)
    state['day'] = today
    state['value'] = value
    state['updated_at'] = _iso(last)
    user['fatigue'] = state
    return value


def _consume_fatigue(user: dict[str, Any], amount: int = 1, now: datetime | None = None) -> int:
    current = now or _now()
    value = max(0, _fatigue_value(user, current) - max(0, int(amount or 0)))
    user['fatigue'] = {'day': _date_key(current), 'value': value, 'updated_at': _iso(current)}
    return value


def _fatigue_empty_reply(user_id: str, name: str, user: dict[str, Any]) -> str:
    value = _fatigue_value(user)
    return (
        f'{_leading_sender_name(user_id, name)} 你已经累趴了喵，疲劳值 {value}/{FATIGUE_MAX_VALUE}，现在不能继续行动。'
        f'等疲劳恢复后再来，每 {FATIGUE_RECOVERY_SECONDS // 60} 分钟恢复 1 点。'
    )


def _fatigue_level(user: dict[str, Any], today: str | None = None) -> int:
    value = _fatigue_value(user)
    if value <= FATIGUE_HEAVY_THRESHOLD:
        return 2
    if value <= FATIGUE_LIGHT_THRESHOLD:
        return 1
    return 0


def _fatigue_shrink_chance(level: int) -> float:
    if level <= 0:
        return 0.0
    return min(FATIGUE_SHRINK_MAX_CHANCE, FATIGUE_SHRINK_BASE_CHANCE + max(0, level - 1) * FATIGUE_SHRINK_STEP_CHANCE)


def _exercise_fatigue_shrink_chance(level: int) -> float:
    if level <= 0:
        return 0.0
    return min(FATIGUE_SHRINK_MAX_CHANCE, _fatigue_shrink_chance(level) * EXERCISE_FATIGUE_SHRINK_CHANCE_MULTIPLIER)


def _exercise_fatigue_shrink_amount(rng: Any, level: int) -> int:
    cap = EXERCISE_FATIGUE_SHRINK_MAX if int(level or 0) >= 2 else min(3, EXERCISE_FATIGUE_SHRINK_MAX)
    return int(rng.randint(EXERCISE_FATIGUE_SHRINK_MIN, max(EXERCISE_FATIGUE_SHRINK_MIN, cap)))


def _fatigue_label(level: int) -> str:
    if level <= 0:
        return '无疲劳'
    if level == 1:
        return '轻度疲劳'
    return '重度疲劳'


def _fatigue_effective_rate(level: int) -> float:
    if level >= 2:
        return FATIGUE_HEAVY_EFFECTIVE_RATE
    if level == 1:
        return FATIGUE_LIGHT_EFFECTIVE_RATE
    return 1.0


def _fatigue_effect_text(level: int) -> str:
    if level >= 2:
        return '状态明显下滑'
    if level == 1:
        return '状态略有下滑'
    return '状态正常'


def _apply_fatigue_to_win_probability(base_actor_probability: float, actor_fatigue_level: int, target_fatigue_level: int) -> float:
    actor_weight = max(0.0, min(100.0, float(base_actor_probability))) * _fatigue_effective_rate(actor_fatigue_level)
    target_weight = max(0.0, min(100.0, 100.0 - float(base_actor_probability))) * _fatigue_effective_rate(target_fatigue_level)
    total = actor_weight + target_weight
    if total <= 0:
        return 50.0
    return max(0.0, min(100.0, actor_weight / total * 100.0))


def _niuniu_blowout_chance(power: int) -> float:
    length = max(1, int(power or 0))
    chance = length * NIUNIU_BLOWOUT_CHANCE_PER_POWER
    return min(NIUNIU_BLOWOUT_MAX_CHANCE, chance)


def _fatigue_blowout_multiplier(level: int) -> float:
    if level >= 2:
        return 5.0
    if level == 1:
        return 2.0
    return 1.0


def _blowout_recovery_hint() -> str:
    return f'发送“牛牛补缸”可花费 {BLOWOUT_RECOVERY_MERIT_COST} 功勋补回本次损失。'


def _apply_length_blowout(
    user: dict[str, Any],
    basis_power: int,
    rng: Any,
    notes: list[str] | None = None,
    label: str = '',
    fatigue_level: int = 0,
) -> bool:
    chance = min(NIUNIU_BLOWOUT_MAX_CHANCE, _niuniu_blowout_chance(basis_power) * _fatigue_blowout_multiplier(fatigue_level))
    if rng.random() >= chance:
        return False
    current_power = max(1, int(user.get('power') or basis_power))
    next_power = max(1, current_power // 2)
    if notes is not None and next_power < current_power and _has_item_effect(user, 'lock'):
        notes.append(f'{label} 的锁长卡触发，爆缸减长无效。')
        return True
    user['power'] = next_power
    if next_power < current_power:
        user['pending_blowout_recovery'] = {
            'loss': current_power - next_power,
            'before_power': current_power,
            'after_power': next_power,
            'at': _iso(),
        }
    return True


def _bump_daily_counter(user: dict[str, Any], key: str, today: str, amount: int = 1) -> int:
    values = user.setdefault(key, {})
    if not isinstance(values, dict):
        values = {}
        user[key] = values
    values[today] = int(values.get(today) or 0) + int(amount or 1)
    return int(values[today])


def _duel_merit_count(user: dict[str, Any], key: str, today: str) -> int:
    values = user.get(key) if isinstance(user.get(key), dict) else {}
    try:
        return max(0, int(values.get(today) or 0))
    except Exception:
        return 0


def _duel_merit_net(user: dict[str, Any], today: str) -> int:
    values = user.get('daily_duel_merit_net') if isinstance(user.get('daily_duel_merit_net'), dict) else {}
    if today in values:
        try:
            return int(values.get(today) or 0)
        except Exception:
            return 0
    return _duel_merit_count(user, 'daily_duel_merit_gained', today) - _duel_merit_count(user, 'daily_duel_merit_lost', today)


def _record_duel_merit_net(user: dict[str, Any], today: str, delta: int) -> int:
    values = user.setdefault('daily_duel_merit_net', {})
    if not isinstance(values, dict):
        values = {}
        user['daily_duel_merit_net'] = values
    values[today] = _duel_merit_net(user, today) + int(delta or 0)
    return int(values[today])


def _apply_duel_merit_result(
    *,
    winner: dict[str, Any],
    winner_id: str,
    winner_label: str,
    loser: dict[str, Any],
    loser_id: str,
    loser_label: str,
    today: str,
    notes: list[str],
) -> dict[str, int]:
    if not (str(winner_id or '').isdigit() and str(loser_id or '').isdigit()):
        return {}
    deltas: dict[str, int] = {}
    loser_charged = False
    if _has_item_effect(loser, 'guard'):
        notes.append(f'{loser_label} 的护裆触发，本次失败不扣功勋。')
    elif (loser_net := _duel_merit_net(loser, today)) <= DUEL_DAILY_MERIT_NET_MIN:
        notes.append(f'{loser_label} 今日牛牛决斗功勋净值已达 {DUEL_DAILY_MERIT_NET_MIN} 下限，本次失败不再扣功勋。')
    else:
        try:
            deduct_merit(loser_id, DUEL_MERIT_DELTA, f'牛牛决斗失败：{winner_label}', loser_id, tx_type='niuniu_duel_loss')
            loser_charged = True
            loser_net = _record_duel_merit_net(loser, today, -DUEL_MERIT_DELTA)
            deltas['loser'] = -DUEL_MERIT_DELTA
            deltas['loser_net'] = loser_net
        except MeritError:
            notes.append(f'{loser_label} 功勋不足，本次失败不扣功勋。')

    if not loser_charged:
        notes.append(f'因{loser_label}本次未扣功勋，{winner_label}本次不获得功勋。')
        return deltas

    winner_net = _duel_merit_net(winner, today)
    if winner_net >= DUEL_DAILY_MERIT_NET_MAX:
        notes.append(f'{winner_label} 今日牛牛决斗功勋净值已达 +{DUEL_DAILY_MERIT_NET_MAX} 上限，本次获胜不再增加。')
        return deltas
    try:
        fund_grant_user(winner_id, DUEL_MERIT_DELTA, f'牛牛决斗获胜：{loser_label}', 'niuniu_duel', tx_type='niuniu_duel_win')
        winner_net = _record_duel_merit_net(winner, today, DUEL_MERIT_DELTA)
        deltas['winner'] = DUEL_MERIT_DELTA
        deltas['winner_net'] = winner_net
    except (EconomyError, MeritError) as exc:
        audit('niuniu_duel_merit_grant_failed', user_id=safe_user_id(winner_id), reason=preview_text(str(exc), 120))
        notes.append(f'{winner_label} 获胜功勋发放失败，稍后可找管理核对。')
    return deltas


def _bounty_payout_amount(amount: int) -> int:
    return max(1, int(amount or 0) - BOUNTY_RECYCLE_MERIT)


def _bounty_recycled_amount(amount: int) -> int:
    return max(0, int(amount or 0) - _bounty_payout_amount(amount))


def _active_bounty(bounties: dict[str, Any], user_id: str) -> dict[str, Any] | None:
    bounty = bounties.get(user_id)
    if not isinstance(bounty, dict):
        return None
    amount = int(bounty.get('amount_merit') or 0)
    return bounty if amount > 0 else None


def _bounty_defeated_loss_delta(bounties: dict[str, Any], defeated_id: str, defeated_power: int) -> int:
    if not _active_bounty(bounties, defeated_id):
        return 0
    return _duel_scaled_delta(defeated_power, BOUNTY_DEFEATED_LOSS_RATE)


def _apply_bounty_result(
    *,
    bounties: dict[str, Any],
    defeated_id: str,
    defeated_label: str,
    winner_id: str,
    winner_label: str,
    notes: list[str],
) -> str:
    bounty = _active_bounty(bounties, defeated_id)
    if not bounty:
        if defeated_id in bounties:
            bounties.pop(defeated_id, None)
        return ''
    amount = int(bounty.get('amount_merit') or 0)
    payout = _bounty_payout_amount(amount)
    recycled = _bounty_recycled_amount(amount)
    issuer_label = _plain_name(str(bounty.get('by') or ''), str(bounty.get('by_name') or ''))
    bounties.pop(defeated_id, None)
    if not str(winner_id or '').isdigit():
        notes.append(f'悬赏达成：{defeated_label} 被击败，但胜者不是有效功勋账户，{amount} 功勋留在军团基金。')
        return ''
    try:
        fund_grant_user(winner_id, payout, f'牛牛悬赏达成：击败 {defeated_label}', 'niuniu_bounty', tx_type='niuniu_bounty_payout')
    except (EconomyError, MeritError) as exc:
        audit('niuniu_bounty_payout_failed', user_id=safe_user_id(winner_id), target_user_id=safe_user_id(defeated_id), amount_merit=amount, payout_merit=payout, reason=preview_text(str(exc), 120))
        notes.append(f'悬赏达成：{defeated_label} 被击败，但赏金发放失败，稍后可找管理核对。')
        return ''
    audit('niuniu_bounty_completed', target_user_id=safe_user_id(defeated_id), user_id=safe_user_id(winner_id), amount_merit=amount, payout_merit=payout, recycled_merit=recycled)
    return f'\n悬赏达成：{defeated_label} 被击败，{winner_label} 获得 {payout} 功勋赏金；{recycled} 功勋回收至军团基金。发布者：{issuer_label}。'


def _effective_power(group_id: str, user_id: str, user: dict[str, Any], *, today: str | None = None) -> int:
    key = today or _date_key()
    modifier, _fortune = _daily_modifier(group_id, user_id, key)
    base = int(user.get('power') or _base_power(group_id, user_id)) + modifier
    rate = _fatigue_effective_rate(_fatigue_level(user, key))
    return max(1, int(base * rate))


def _koishi_duel_win_probability(actor_power: int, target_power: int) -> float:
    diff = int(actor_power or 0) - int(target_power or 0)
    abs_diff = abs(diff)
    if abs_diff <= DUEL_CLOSE_DIFF_MAX:
        return DUEL_BASE_WIN_RATE
    advantage = min(DUEL_ADVANTAGE_CAP, abs_diff * DUEL_ADVANTAGE_RATE_PER_LENGTH)
    probability = DUEL_BASE_WIN_RATE + advantage if diff > 0 else DUEL_BASE_WIN_RATE - advantage
    return max(0.0, min(100.0, float(probability)))


def _duel_scaled_delta(power: int, rate: float) -> int:
    return max(1, int(round(max(1, int(power or 0)) * float(rate))))


def _exercise_delta(power: int, rng: Any) -> int:
    upper = max(EXERCISE_DELTA_MIN, int(EXERCISE_DELTA_POWER_DIVISOR / max(1, int(power or 0))))
    return int(rng.randint(EXERCISE_DELTA_MIN, upper))


def _duel_result_from_probability(actor_win_probability: float, roll: float, forced_result: str = '') -> str:
    if forced_result in {'actor_win', 'target_win'}:
        return forced_result
    return 'actor_win' if float(roll) < actor_win_probability else 'target_win'


def _duel_judgement_values(actor_win_probability: float, probability_roll: float, result: str) -> tuple[int, int]:
    actor_score = int(round(float(actor_win_probability) + (50.0 - float(probability_roll))))
    target_score = int(round((100.0 - float(actor_win_probability)) + (float(probability_roll) - 50.0)))
    actor_score = max(1, min(99, actor_score))
    target_score = max(1, min(99, target_score))
    if result == 'actor_win' and actor_score <= target_score:
        actor_score = min(99, target_score + 1)
    elif result == 'target_win' and target_score <= actor_score:
        target_score = min(99, actor_score + 1)
    return actor_score, target_score


def _warehouse_item_id(item: str) -> str:
    return f'niuniu:{_canonical_item_slug(item)}'


def _clamp_niuniu_item_cap(user_id: str) -> dict[str, int]:
    uid = str(user_id or '').strip()
    if not uid:
        return {}
    try:
        row = warehouse_get_warehouse(uid)
    except WarehouseError:
        return {}
    items = row.get('items') if isinstance(row.get('items'), dict) else {}
    removes: dict[str, int] = {}
    for item in ITEM_NAMES:
        item_id = _warehouse_item_id(item)
        rec = items.get(item_id)
        count = int((rec or {}).get('count', 0) or 0) if isinstance(rec, dict) else 0
        if count > NIUNIU_ITEM_CAP:
            removes[item_id] = count - NIUNIU_ITEM_CAP
    if not removes:
        return {}
    try:
        warehouse_apply_changes(uid, removes=removes, reason='niuniu_item_cap_reclaim')
    except WarehouseError:
        return {}
    return removes


def _format_reclaimed_niuniu_items(removes: dict[str, int]) -> str:
    parts = []
    for item_id, amount in sorted((removes or {}).items(), key=lambda kv: warehouse_item_label(kv[0])):
        if int(amount or 0) > 0:
            parts.append(f'{warehouse_item_label(item_id)}×{int(amount)}')
    return '、'.join(parts)


def _add_item(user: dict[str, Any], item: str, amount: int = 1) -> None:
    item = _canonical_item_slug(item)
    if item not in ITEM_NAMES:
        return
    uid = str(user.get('user_id') or '')
    if not uid:
        return
    try:
        warehouse_add_item(uid, _warehouse_item_id(item), int(amount or 1), source='niuniu')
        _clamp_niuniu_item_cap(uid)
    except WarehouseError:
        pass


def _pending_items(user: dict[str, Any]) -> dict[str, int]:
    pending = user.setdefault('pending_items', {})
    if not isinstance(pending, dict):
        pending = {}
        user['pending_items'] = pending
    for legacy, canonical in LEGACY_ITEM_SLUGS.items():
        legacy_count = int(pending.pop(legacy, 0) or 0)
        if legacy_count > 0:
            pending[canonical] = int(pending.get(canonical) or 0) + legacy_count
    legacy_lock_rounds = int(pending.pop('lock_gain_block', 0) or 0)
    if legacy_lock_rounds > 0:
        pending['lock'] = max(int(pending.get('lock') or 0), legacy_lock_rounds)
    return pending


def _has_item_effect(user: dict[str, Any], item: str) -> bool:
    item = _canonical_item_slug(item)
    pending = _pending_items(user)
    return int(pending.get(item) or 0) > 0


def _item_effect_remaining(user: dict[str, Any], item: str) -> int:
    item = _canonical_item_slug(item)
    pending = _pending_items(user)
    return max(0, int(pending.get(item) or 0))


def _add_item_effect_rounds(user: dict[str, Any], item: str, rounds: int = ITEM_EFFECT_DUEL_ROUNDS) -> int:
    item = _canonical_item_slug(item)
    pending = _pending_items(user)
    pending[item] = max(1, int(rounds or 1))
    return int(pending[item])


def _advance_duel_item_effects(user: dict[str, Any], *, exclude_items: set[str] | None = None) -> None:
    excluded = {_canonical_item_slug(item) for item in (exclude_items or set())}
    pending = _pending_items(user)
    for item in tuple(pending):
        if item not in PENDING_EFFECT_NAMES:
            continue
        if item in excluded:
            continue
        remaining = int(pending.get(item) or 0) - 1
        if remaining > 0:
            pending[item] = remaining
        else:
            pending.pop(item, None)


def _advance_item_effect(user: dict[str, Any], item: str) -> None:
    item = _canonical_item_slug(item)
    pending = _pending_items(user)
    if item not in PENDING_EFFECT_NAMES:
        return
    remaining = int(pending.get(item) or 0) - 1
    if remaining > 0:
        pending[item] = remaining
    else:
        pending.pop(item, None)


def _item_summary_for_user_id(user_id: str) -> str:
    try:
        return warehouse_summary(user_id, category='牛牛决斗')
    except WarehouseError:
        return '暂无道具'


def _pending_summary(user: dict[str, Any]) -> str:
    parts = []
    for key, value in sorted(_pending_items(user).items()):
        if key not in PENDING_EFFECT_NAMES or int(value or 0) <= 0:
            continue
        parts.append(f'{PENDING_EFFECT_NAMES[key]}{int(value)}局')
    return '、'.join(parts) if parts else '暂无'


def _award_daily_item(user: dict[str, Any], group_id: str, user_id: str, today: str) -> str:
    rewards = user.setdefault('daily_rewards', {})
    if not isinstance(rewards, dict):
        rewards = {}
        user['daily_rewards'] = rewards
    if rewards.get(today):
        return ''
    seed = hashlib.sha256(f'niuniu-item:{_state_scope_id(group_id)}:{user_id}:{today}'.encode('utf-8', 'ignore')).digest()
    item = ITEM_POOL[int.from_bytes(seed[:2], 'big') % len(ITEM_POOL)]
    _add_item(user, item, 1)
    rewards[today] = item
    return ITEM_NAMES[item]


def _season_user_stats(user: dict[str, Any], key: str) -> dict[str, int]:
    seasons = user.setdefault('season_stats', {})
    if not isinstance(seasons, dict):
        seasons = {}
        user['season_stats'] = seasons
    row = seasons.setdefault(key, {'wins': 0, 'losses': 0, 'draws': 0, 'points': 0})
    if not isinstance(row, dict):
        row = {'wins': 0, 'losses': 0, 'draws': 0, 'points': 0}
        seasons[key] = row
    return row


def _record_season_result(actor: dict[str, Any], target: dict[str, Any], result: str) -> None:
    for key in (_month_key(),):
        a = _season_user_stats(actor, key)
        t = _season_user_stats(target, key)
        if result == 'actor_win':
            a['wins'] = int(a.get('wins') or 0) + 1
            a['points'] = int(a.get('points') or 0) + 3
            t['losses'] = int(t.get('losses') or 0) + 1
        elif result == 'target_win':
            t['wins'] = int(t.get('wins') or 0) + 1
            t['points'] = int(t.get('points') or 0) + 3
            a['losses'] = int(a.get('losses') or 0) + 1
        else:
            a['draws'] = int(a.get('draws') or 0) + 1
            t['draws'] = int(t.get('draws') or 0) + 1
            a['points'] = int(a.get('points') or 0) + 1
            t['points'] = int(t.get('points') or 0) + 1


def _help_text() -> str:
    return (
        '【牛牛决斗｜新手教学】\n\n'
        '怎么开始\n'
        '1. 发送“我的牛牛”查看自己的长度和战绩。\n'
        '2. 发送“鹿”进行今日签到；当天再次“鹿”可继续触发牛牛锻炼。\n'
        '3. 发送“牛牛决斗 @对方”发起决斗。\n\n'
        '常用指令\n'
        '• 我的牛牛 / 牛牛：查看状态\n'
        '• 牛牛决斗 @用户：主动挑战\n'
        '• 注入 @用户：指定注入，消耗 1 功勋并发送对方头像；注入：随机注入，不消耗功勋\n'
        '• 注入排行榜 / 注入排行：查看今日输出榜和吃货榜\n'
        '• 牛牛道具：查看道具和已装备道具\n'
        '• 牛牛商店：查看可购买道具\n'
        '• 购买 伟哥 / 购买伟哥：购买道具到“我的资产”\n'
        f'• 使用道具 护裆 / 使用护裆：装备到之后 {ITEM_EFFECT_DUEL_ROUNDS} 局决斗，失败减长并免扣功勋\n'
        f'• 使用道具 锁长卡 / 使用锁牛卡 @用户：同一张锁长卡，{ITEM_EFFECT_DUEL_ROUNDS} 局内长度不增不减\n'
        '• 牛牛战绩 / 牛牛记录：查看最近战报\n'
        '• 牛牛榜 / 牛牛月榜 / 牛牛赛季：查看榜单\n'
        f'• 悬赏 @用户 5功勋：挂悬赏，赏金 {BOUNTY_MIN_MERIT}-{BOUNTY_MAX_MERIT} 功勋；目标被击败后胜者获得赏金\n'
        '• 撤回悬赏 @用户：撤回自己发布的悬赏并退回赏金\n'
        f'• 牛牛补缸：爆缸后花费 {BLOWOUT_RECOVERY_MERIT_COST} 功勋补回本次损失长度\n'
        '• 牛牛贴贴 @用户 / 牛牛合体 @用户：双人互动\n'
        '• 重开牛牛：重置长度和战绩\n\n'
        '示例\n'
        '• 我的牛牛\n'
        '• 牛牛决斗 @张三\n'
        '• 购买护裆\n'
        '• 使用护裆\n\n'
        '提示：疲劳低时会影响状态；决斗内部概率不会在战报里展开。'
    )[:1200]


def _profile_reply(group_id: str, user_id: str, name: str, *, viewer_id: str = '', viewer_name: str = '') -> str:
    today = _date_key()
    with _StateLock():
        data = _load_unlocked()
        group = _group(data, group_id)
        user = _user(group, group_id, user_id, name)
        pending = _pending_summary(user)
        _save_unlocked(data)
    wins = int(user.get('wins') or 0)
    losses = int(user.get('losses') or 0)
    draws = int(user.get('draws') or 0)
    total = wins + losses + draws
    rate = f'{(wins / total * 100):.1f}%' if total else '暂无'
    modifier, fortune = _daily_modifier(group_id, user_id, today)
    fatigue_value = _fatigue_value(user)
    fatigue = _fatigue_level(user, today)
    effective = _effective_power(group_id, user_id, user, today=today)
    prefix_id = viewer_id or user_id
    prefix_name = viewer_name or name
    subject = _plain_name(user_id, name)
    title = '你的牛牛' if not viewer_id or viewer_id == user_id else f'{subject} 的牛牛'
    sign = '+' if modifier >= 0 else ''
    return (
        f'{_leading_sender_name(prefix_id, prefix_name)} {title}长度：{int(user.get("power") or 0)}（今日 {sign}{modifier}，实战 {effective}，{fortune}）\n'
        f'称号：{_title_for_user(user)}\n'
        f'疲劳：{_fatigue_label(fatigue)}（疲劳值 {fatigue_value}/{FATIGUE_MAX_VALUE}，每 {FATIGUE_RECOVERY_SECONDS // 60} 分钟恢复 1）\n'
        f'正在使用道具：{pending}\n'
        f'战绩：{wins}胜 / {losses}负 / {draws}平，共 {total} 场，胜率 {rate}\n'
        f'当前连胜：{int(user.get("streak") or 0)}，最高连胜：{int(user.get("best_streak") or 0)}\n'
        f'最大胜差：{int(user.get("biggest_win_margin") or 0)}，最大败差：{int(user.get("biggest_loss_margin") or 0)}\n'
        '发送“牛牛帮助”查看完整玩法和道具说明。'
    )[:1200]


def build_deer_checkin_niuniu_text(
    group_id: str,
    user_id: str,
    name: str,
    *,
    actor_id: str = '',
    actor_name: str = '',
    subject_prefix: str = '',
) -> str:
    today = _date_key()
    rng = random.SystemRandom()
    actor_id = str(actor_id or '').strip()
    actor_name = str(actor_name or '').strip()
    with _StateLock():
        data = _load_unlocked()
        group = _group(data, group_id)
        user = _user(group, group_id, user_id, name)
        fatigue_user = user
        fatigue_user_id = user_id
        fatigue_user_name = name
        helped_by_other = bool(actor_id and actor_id != user_id)
        if helped_by_other:
            fatigue_user = _user(group, group_id, actor_id, actor_name or actor_id)
            fatigue_user_id = actor_id
            fatigue_user_name = actor_name or actor_id
        cooldown_left = _seconds_until_user_action_ready(fatigue_user)
        if cooldown_left > 0:
            _save_unlocked(data)
            return _cooldown_reply(cooldown_left)
        if _fatigue_value(fatigue_user) <= 0:
            reply = _fatigue_empty_reply(fatigue_user_id, fatigue_user_name, fatigue_user)
            _save_unlocked(data)
            return reply
        before = int(user.get('power') or _base_power(group_id, user_id))
        _bump_daily_counter(fatigue_user, 'daily_exercises', today, 1)
        fatigue_value = _consume_fatigue(fatigue_user, 1)
        fatigue = _fatigue_level(fatigue_user, today)
        gain_blocked = _has_item_effect(user, 'lock')
        if gain_blocked:
            result_text = f'锻炼完成，但被锁长卡锁定，本次长度不变。'
            user['power'] = before
        elif _apply_length_blowout(user, before, rng, fatigue_level=fatigue):
            result_text = f'小概率事件：爆缸！牛牛长度直接变成一半。{_blowout_recovery_hint()}'
        elif fatigue > 0 and rng.random() < _exercise_fatigue_shrink_chance(fatigue):
            shrink = min(before - 1, _exercise_fatigue_shrink_amount(rng, fatigue))
            user['power'] = max(1, before - max(0, shrink))
            result_text = f'疲劳反噬，长度 {-max(0, shrink):+d}。'
        else:
            delta = _exercise_delta(before, rng)
            result_text = f'锻炼完成，长度变化 {delta:+d}。'
            user['power'] = max(1, before + delta)
        if gain_blocked:
            _advance_item_effect(user, 'lock')
        user['longest_ever'] = max(int(user.get('longest_ever') or 0), int(user.get('power') or 0))
        _award_daily_item(user, group_id, user_id, today)
        actions = _fatigue_actions(fatigue_user, today)
        fatigue_value = _fatigue_value(fatigue_user)
        fatigue = _fatigue_level(fatigue_user, today)
        _mark_user_action(fatigue_user)
        base = int(user.get('power') or 0)
        _save_unlocked(data)
    fatigue_text = f'{_fatigue_label(fatigue)}（疲劳值 {fatigue_value}/{FATIGUE_MAX_VALUE}，今日行动 {actions}，{_fatigue_effect_text(fatigue)}）'
    fatigue_label = '帮鹿者疲劳' if helped_by_other else '疲劳'
    subject = str(subject_prefix or '').strip() or _leading_sender_name(user_id, name)
    return (
        f'【牛牛锻炼】{subject} {result_text}当前长度 {base}（{before}->{base}）\n'
        f'{fatigue_label}：{fatigue_text}'
    )[:800]


def _inventory_reply(group_id: str, user_id: str, name: str) -> str:
    reclaimed = _clamp_niuniu_item_cap(user_id)
    with _StateLock():
        data = _load_unlocked()
        group = _group(data, group_id)
        user = _user(group, group_id, user_id, name)
        pending = _pending_summary(user)
        _save_unlocked(data)
    summary = _item_summary_for_user_id(user_id)
    reclaimed_text = f'\n已收回超出上限的牛牛道具：{_format_reclaimed_niuniu_items(reclaimed)}。' if reclaimed else ''
    return f'{_leading_sender_name(user_id, name)} 你的牛牛道具：{summary}\n当前决斗效果：{pending}{reclaimed_text}\n使用：使用道具 伟哥 / 护裆 / 偷牛卡 / 锁长卡 / 反转卡。'


def _shop_lines() -> list[str]:
    rows = ['【牛牛商店】']
    order = ['viagra', 'guard', 'steal', 'lock', 'reflect']
    effects = {
        'viagra': f'{ITEM_EFFECT_DUEL_ROUNDS} 局内决斗临场 +{VIAGRA_EFFECTIVE_BONUS}',
        'guard': f'{ITEM_EFFECT_DUEL_ROUNDS} 局内失败减伤 {GUARD_LOSS_REDUCTION}，并免扣失败功勋',
        'steal': f'{ITEM_EFFECT_DUEL_ROUNDS} 局内胜利额外偷取 {STEAL_EXTRA_POINTS} 点',
        'lock': f'{ITEM_EFFECT_DUEL_ROUNDS} 局内长度不增不减；可自用，也可 @用户 使用',
        'reflect': f'{ITEM_EFFECT_DUEL_ROUNDS} 局内反转双方决斗结果',
    }
    for item in order:
        rows.append(f'- {ITEM_NAMES[item]}：{SHOP_ITEM_PRICES[item]} 功勋（{effects[item]}）')
    rows.append(f'持有上限：每种牛牛道具每人最多 {NIUNIU_ITEM_CAP} 个，多出的会收回')
    rows.append('购买：购买 伟哥 / 购买 护裆 / 购买 偷牛卡 / 购买 锁长卡 / 购买 反转卡')
    return rows


def _shop_reply(user_id: str, name: str) -> str:
    try:
        wallet = get_wallet(user_id)
        available = int(wallet.get('available', 0) or 0)
    except MeritError:
        available = 0
    return f'{_leading_sender_name(user_id, name)} 当前可用功勋：{available}\n' + '\n'.join(_shop_lines())


def _shop_item_id(item_text: str) -> str:
    raw = str(item_text or '').strip()
    raw = re.sub(r'^(买|购买)', '', raw)
    raw = raw.replace('一个', '').replace('一张', '').replace('1个', '').replace('1张', '').strip()
    return SHOP_ITEM_ALIASES.get(raw, '')


def _use_item_reply(group_id: str, user_id: str, name: str, item_text: str, *, target_id: str = '', target_name: str = '') -> str:
    item = _shop_item_id(item_text)
    if not item:
        return '格式：使用道具 伟哥 / 护裆 / 偷牛卡 / 锁长卡 / 反转卡'
    if target_id and item != 'lock':
        return f'{_leading_sender_name(user_id, name)} 只有锁长卡支持 @用户 使用喵。'
    _clamp_niuniu_item_cap(user_id)
    item_name = ITEM_NAMES[item]
    with _StateLock():
        data = _load_unlocked()
        group = _group(data, group_id)
        user = _user(group, group_id, user_id, name)
        if target_id:
            target = _user(group, group_id, target_id, target_name or target_id)
            remaining = _item_effect_remaining(target, 'lock')
            if remaining > 0:
                return f'{_leading_sender_name(user_id, name)} {_plain_name(target_id, target_name)} 已有 {item_name} 效果生效中，剩余 {remaining} 局；同一个道具当前只能生效一个喵。'
            try:
                warehouse_remove_item(user_id, _warehouse_item_id(item), 1, reason='use_next_niuniu_duel')
            except WarehouseError:
                return f'{_leading_sender_name(user_id, name)} 资产里没有 {item_name} 喵。发送“牛牛商店”可以购买。'
            _add_item_effect_rounds(target, 'lock')
            pending_text = _pending_summary(target)
        else:
            remaining = _item_effect_remaining(user, item)
            if remaining > 0:
                return f'{_leading_sender_name(user_id, name)} {item_name} 已在生效中，剩余 {remaining} 局；同一个道具当前只能生效一个喵。'
            try:
                warehouse_remove_item(user_id, _warehouse_item_id(item), 1, reason='use_next_niuniu_duel')
            except WarehouseError:
                return f'{_leading_sender_name(user_id, name)} 资产里没有 {item_name} 喵。发送“牛牛商店”可以购买。'
            _add_item_effect_rounds(user, item)
            pending_text = _pending_summary(user)
        _save_unlocked(data)
    audit('niuniu_item_armed', group_id=safe_group_id(group_id), user_id=safe_user_id(user_id), item=item, target_user_id=safe_user_id(target_id) if target_id else '')
    if target_id:
        return f'{_leading_sender_name(user_id, name)} 已对 {_plain_name(target_id, target_name)} 使用 {item_name}，TA {ITEM_EFFECT_DUEL_ROUNDS} 局内长度不增不减。\n目标当前效果：{pending_text}'
    return f'{_leading_sender_name(user_id, name)} 已使用 {item_name}，效果持续之后 {ITEM_EFFECT_DUEL_ROUNDS} 局牛牛决斗。\n当前决斗效果：{pending_text}'



def _records_reply(group_id: str, user_id: str = '', name: str = '') -> str:
    with _StateLock():
        data = _load_unlocked()
        group = _group(data, group_id)
        users = group.get('users') if isinstance(group.get('users'), dict) else {}
        duels = list(group.get('duels') or [])[-5:]
        me = users.get(user_id) if user_id and isinstance(users.get(user_id), dict) else None
    lines: list[str] = []
    if me:
        wins = int(me.get('wins') or 0)
        losses = int(me.get('losses') or 0)
        draws = int(me.get('draws') or 0)
        total = wins + losses + draws
        rate = f'{(wins / total * 100):.1f}%' if total else '暂无'
        lines.append(f'{_leading_sender_name(user_id, name)} 个人战绩：{wins}胜{losses}负{draws}平，胜率 {rate}，连胜 {int(me.get("streak") or 0)}')
    if not duels:
        lines.append('全局还没有牛牛决斗记录喵。')
        return '\n'.join(lines)[:1200]
    labels = {'actor_win': '挑战者胜', 'target_win': '被挑战者胜', 'draw': '平手'}
    lines.append('【最近牛牛战报】')
    for item in reversed(duels):
        if not isinstance(item, dict):
            continue
        actor_id = str(item.get('actor_id') or '')
        target_id = str(item.get('target_id') or '')
        actor = users.get(actor_id) if isinstance(users.get(actor_id), dict) else {}
        target = users.get(target_id) if isinstance(users.get(target_id), dict) else {}
        actor_name = _plain_name(actor_id, str(actor.get('name') or item.get('actor_name') or actor_id))
        target_name = _plain_name(target_id, str(target.get('name') or item.get('target_name') or target_id))
        result = labels.get(str(item.get('result') or ''), '未知')
        event = str(item.get('event') or '')
        event_text = f'，事件：{event}' if event else ''
        stats_text = _duel_record_stats_line(item)
        lines.append(f'- {actor_name} vs {target_name}：{int(item.get("actor_roll") or 0)}:{int(item.get("target_roll") or 0)}，{result}{event_text}{stats_text}')
    return '\n'.join(lines)[:1200]


def _rank_rows(group_id: str, group: dict[str, Any], *, season_key: str = '') -> list[tuple[int, int, int, int, str, str]]:
    rows = []
    for uid, user in (group.get('users') or {}).items():
        if not isinstance(user, dict):
            continue
        if season_key:
            stats = _season_user_stats(user, season_key)
            points = int(stats.get('points') or 0)
            wins = int(stats.get('wins') or 0)
            losses = int(stats.get('losses') or 0)
            total = wins + losses + int(stats.get('draws') or 0)
            score = points
        else:
            wins = int(user.get('wins') or 0)
            losses = int(user.get('losses') or 0)
            total = wins + losses + int(user.get('draws') or 0)
            score = int(user.get('power') or 0)
        rows.append((score, wins, -losses, total, str(uid), str(user.get('name') or '').strip()))
    rows.sort(reverse=True)
    return rows


def _rank_reply(group_id: str, *, season_key: str = '', title: str = '全局牛牛榜') -> str:
    with _StateLock():
        data = _load_unlocked()
        group = _group(data, group_id)
        rows = _rank_rows(group_id, group, season_key=season_key)
        bounties = group.get('bounties') if isinstance(group.get('bounties'), dict) else {}
    if not rows:
        return '全局还没有牛牛记录喵。'
    lines = [f'【{title}】']
    medals = ['🥇', '🥈', '🥉']
    circled = {4: '④', 5: '⑤', 6: '⑥', 7: '⑦', 8: '⑧', 9: '⑨', 10: '⑩'}
    for idx, (score, wins, neg_losses, total, uid, name) in enumerate(rows[:10], 1):
        losses = -neg_losses
        prefix = medals[idx - 1] if idx <= 3 else circled.get(idx, f'{idx}.')
        bounty = _active_bounty(bounties, uid)
        bounty_suffix = f'（悬赏{int(bounty.get("amount_merit") or 0)}功勋）' if bounty else ''
        display_name = f'{_plain_name(uid, name)}{bounty_suffix}'
        if season_key:
            lines.append(f'{prefix} {display_name}：赛季积分 {score}，{wins}胜{losses}负，共{total}场')
        else:
            lines.append(f'{prefix} {display_name}：长度 {score}，称号 {_title_for_user({"power": score, "wins": wins, "losses": losses})}，{wins}胜{losses}负，共{total}场')
    return '\n'.join(lines)[:1200]


def _season_reply(group_id: str) -> str:
    season = _month_key()
    with _StateLock():
        data = _load_unlocked()
        group = _group(data, group_id)
        rows = _rank_rows(group_id, group, season_key=season)
    if not rows or rows[0][0] <= 0:
        top = '暂无积分'
    else:
        score, wins, neg_losses, total, uid, name = rows[0]
        top = f'{_plain_name(uid, name)} {score}分（{wins}胜{-neg_losses}负，共{total}场）'
    return f'【牛牛赛季】\n当前赛季：{season}（{_month_date_range_text()}，每月一个赛季，初始长度 {NIUNIU_INITIAL_POWER}）\n赛季第一：{top}\n发送 牛牛月榜 查看完整赛季榜单。'


def _reset_reply(group_id: str, user_id: str, name: str) -> str:
    with _StateLock():
        data = _load_unlocked()
        group = _group(data, group_id)
        users = group.setdefault('users', {})
        existing = users.get(user_id) if isinstance(users.get(user_id), dict) else {}
        legacy = existing.get('legacy_koishi') if isinstance(existing, dict) else None
        created_at = existing.get('created_at') if isinstance(existing, dict) else None
        daily_rewards = existing.get('daily_rewards') if isinstance(existing, dict) and isinstance(existing.get('daily_rewards'), dict) else {}
        new_power = _base_power(group_id, user_id)
        users[user_id] = {
            'user_id': user_id,
            'name': name or user_id,
            'created_at': created_at or _iso(),
            'last_seen_at': _iso(),
            'power': new_power,
            'wins': 0,
            'losses': 0,
            'draws': 0,
            'streak': 0,
            'best_streak': 0,
            'daily_duels': {},
            'daily_targets': {},
            'fatigue': {'day': _date_key(), 'value': FATIGUE_MAX_VALUE, 'updated_at': _iso()},
            'pending_items': {},
            'daily_rewards': dict(daily_rewards),
            'daily_exercises': {},
            'season_stats': {},
            'biggest_win_margin': 0,
            'biggest_loss_margin': 0,
            'longest_ever': new_power,
            'season_started_at': _month_key(),
            'reset_at': _iso(),
        }
        if legacy is not None:
            users[user_id]['legacy_koishi'] = legacy
        _save_unlocked(data)
    return f'{_leading_sender_name(user_id, name)} 已重开牛牛：新长度 {new_power}，战绩、赛季、已装备道具和今日次数已清零喵；我的资产不会清空，今日道具领取记录也不会重置。'


def _can_cut_niuniu(actor_id: str, ctx: dict[str, Any]) -> bool:
    return is_bot_user_id(actor_id)


def _cut_reply(group_id: str, actor_id: str, actor_name: str, target_id: str, target_name: str, ctx: dict[str, Any] | None = None) -> str:
    if not _can_cut_niuniu(actor_id, ctx or {}):
        return f'{_leading_sender_name(actor_id, actor_name)} 剪刀现在归 Alyx 保管，不能给群友手动用喵。'
    if actor_id == target_id:
        return f'{_leading_sender_name(actor_id, actor_name)} 猫猫不能剪自己喵。'
    with _StateLock():
        data = _load_unlocked()
        group = _group(data, group_id)
        _user(group, group_id, actor_id, actor_name)
        target = _user(group, group_id, target_id, target_name)
        before = max(1, int(target.get('power') or _base_power(group_id, target_id)))
        after = max(1, before // 2)
        target['power'] = after
        target['longest_ever'] = max(int(target.get('longest_ever') or 0), before)
        cuts = group.setdefault('cuts', [])
        if isinstance(cuts, list):
            cuts.append({
                'at': _iso(),
                'actor_id': actor_id,
                'actor_name': _plain_name(actor_id, actor_name),
                'target_id': target_id,
                'target_name': _plain_name(target_id, target_name),
                'before_power': before,
                'after_power': after,
            })
            del cuts[:-200]
        _save_unlocked(data)
    audit('niuniu_cut_done', group_id=safe_group_id(group_id), user_id=safe_user_id(actor_id), target_user_id=safe_user_id(target_id), before_power=before, after_power=after)
    return f'{_leading_sender_name(actor_id, actor_name)}【剪牛牛】✂️\n已把 {_plain_name(target_id, target_name)} 的注射器剪掉喵。\n长度 {before}->{after}。'


def apply_alyx_moderation_penalty(group_id: str, target_id: str, target_name: str = '', *, lock_rounds: int = 0, reason: str = '') -> dict[str, Any]:
    gid = str(group_id or '').strip()
    uid = str(target_id or '').strip()
    if not gid or not uid:
        return {'ok': False, 'reason': 'missing_group_or_target'}
    with _StateLock():
        data = _load_unlocked()
        group = _group(data, gid)
        target = _user(group, gid, uid, target_name)
        before = max(1, int(target.get('power') or _base_power(gid, uid)))
        after = max(1, before // 2)
        target['power'] = after
        target['longest_ever'] = max(int(target.get('longest_ever') or 0), before)
        rounds = max(0, min(99, int(lock_rounds or 0)))
        if rounds:
            _add_item_effect_rounds(target, 'lock', rounds)
        cuts = group.setdefault('cuts', [])
        if isinstance(cuts, list):
            cuts.append({
                'at': _iso(),
                'actor_id': '2267236706',
                'actor_name': 'Alyx',
                'target_id': uid,
                'target_name': _plain_name(uid, target_name),
                'before_power': before,
                'after_power': after,
                'lock_rounds': rounds,
                'reason': preview_text(reason, 160),
                'source': 'qqma_moderation',
            })
            del cuts[:-200]
        _save_unlocked(data)
    audit('niuniu_alyx_moderation_penalty_done', group_id=safe_group_id(gid), target_user_id=safe_user_id(uid), before_power=before, after_power=after, lock_rounds=rounds)
    return {'ok': True, 'target_user_id': uid, 'before_power': before, 'after_power': after, 'lock_rounds': rounds}


def _apply_loss_power(user: dict[str, Any], old_power: int, delta: int, notes: list[str], label: str) -> int:
    if _has_item_effect(user, 'lock'):
        notes.append(f'{label} 的锁长卡触发，本次长度不变。')
        return old_power
    if _has_item_effect(user, 'guard'):
        reduced = max(0, delta - GUARD_LOSS_REDUCTION)
        notes.append(f'{label} 的护裆触发，损失减少到 {reduced}。')
        return max(1, old_power - reduced)
    return max(1, old_power - delta)


def _apply_gain_power(user: dict[str, Any], old_power: int, gain: int, notes: list[str], label: str) -> int:
    if int(gain or 0) > 0 and _has_item_effect(user, 'lock'):
        notes.append(f'{label} 的锁长卡触发，本次长度不变。')
        return old_power
    return max(1, old_power + max(0, int(gain or 0)))


def _duel_identity_text(name: str) -> str:
    text = re.sub(r'\s+', '', str(name or '').strip()).lower()
    return text if text and not text.isdigit() else ''


def _is_self_duel(actor_id: str, actor_name: str, target_id: str, target_name: str) -> bool:
    actor_uid = str(actor_id or '').strip()
    target_uid = str(target_id or '').strip()
    if actor_uid and target_uid and actor_uid == target_uid:
        return True
    actor_identity = _duel_identity_text(actor_name)
    target_identity = _duel_identity_text(target_name)
    return bool(actor_identity and target_identity and actor_identity == target_identity)


def _duel_merit_line(delta: int | None, net: int | None = None) -> str:
    if delta is None or int(delta) == 0:
        return ''
    net_text = '' if net is None else f'(今日净值{int(net):+d})'
    return f'\n功勋 {int(delta):+d}{net_text}'


def _duel_stats_text(*, actor_label: str, target_label: str, actor_power: int, target_power: int, actor_final_power: int, target_final_power: int, actor_judgement: int, target_judgement: int, result: str, merit_deltas: dict[str, int] | None = None, pre_result_note: str = '') -> str:
    actor_delta = int(actor_final_power) - int(actor_power)
    target_delta = int(target_final_power) - int(target_power)
    merit_deltas = merit_deltas if isinstance(merit_deltas, dict) else {}
    if result == 'actor_win':
        winner_label, winner_power, winner_delta = actor_label, int(actor_final_power), actor_delta
        loser_label, loser_power, loser_delta = target_label, int(target_final_power), target_delta
        result_text = f'(胜方)🎉{winner_label}胜出！'
    else:
        winner_label, winner_power, winner_delta = target_label, int(target_final_power), target_delta
        loser_label, loser_power, loser_delta = actor_label, int(actor_final_power), actor_delta
        result_text = f'(胜方)🎉{winner_label}反杀成功！'
    note_line = f'{str(pre_result_note).strip()}\n' if str(pre_result_note).strip() else ''
    return (
        f'{actor_label}(本轮判定{int(actor_judgement)})\n'
        '⚔️\n'
        f'{target_label}(本轮判定{int(target_judgement)})\n'
        '————————————\n'
        f'{note_line}'
        f'{result_text}\n'
        f'长度 {winner_power} ({winner_delta:+d})'
        f'{_duel_merit_line(merit_deltas.get("winner"), merit_deltas.get("winner_net"))}\n'
        f'(败方)🐷{loser_label}\n'
        f'长度 {loser_power} ({loser_delta:+d})'
        f'{_duel_merit_line(merit_deltas.get("loser"), merit_deltas.get("loser_net"))}'
    )


def _duel_record_stats_line(item: dict[str, Any]) -> str:
    actor_final_power = item.get('actor_final_power')
    target_final_power = item.get('target_final_power')
    actor_roll = item.get('actor_roll')
    target_roll = item.get('target_roll')
    parts = []
    if actor_roll is not None and target_roll is not None:
        parts.append(f'本轮判定 {int(round(float(actor_roll)))} / {int(round(float(target_roll)))}')
    if actor_final_power is not None and target_final_power is not None:
        parts.append(f'长度 {int(actor_final_power)} / {int(target_final_power)}')
    return ('，' + '，'.join(parts)) if parts else ''


def _duel_note_text(notes: list[str]) -> str:
    lines: list[str] = []
    seen: set[str] = set()
    for note in notes:
        line = str(note or '').strip()
        if not line or line in seen:
            continue
        seen.add(line)
        lines.append(line)
    return ('\n' + '\n'.join(lines)) if lines else ''


def _duel(group_id: str, actor_id: str, actor_name: str, target_id: str, target_name: str) -> str:
    actor_label = _plain_name(actor_id, actor_name)
    target_label = _plain_name(target_id, target_name)
    actor_prefix = _leading_sender_name(actor_id, actor_name)
    if _is_self_duel(actor_id, actor_name, target_id, target_name):
        return f'{actor_prefix} 不能和自己牛牛决斗喵。'
    today = _date_key()
    rng = random.SystemRandom()
    with _StateLock():
        data = _load_unlocked()
        group = _group(data, group_id)
        actor = _user(group, group_id, actor_id, actor_name)
        cooldown_left = _seconds_until_user_action_ready(actor)
        if cooldown_left > 0:
            return _cooldown_reply(cooldown_left)
        if _fatigue_value(actor) <= 0:
            reply = _fatigue_empty_reply(actor_id, actor_name, actor)
            _save_unlocked(data)
            return reply
        target = _user(group, group_id, target_id, target_name)
        if _fatigue_level(target, today) >= 2:
            _save_unlocked(data)
            return f'{actor_prefix} {_plain_name(target_id, target_name)} 已经重度疲劳，不能被挑战喵。让 TA 歇一会儿。'
        actor_power = int(actor.get('power') or _base_power(group_id, actor_id))
        target_power = int(target.get('power') or _base_power(group_id, target_id))
        actor_fatigue = _fatigue_level(actor, today)
        target_fatigue = _fatigue_level(target, today)
        notes: list[str] = []
        bounties = group.setdefault('bounties', {})
        actor_duel_power = actor_power
        target_duel_power = target_power
        if _has_item_effect(actor, 'viagra'):
            actor_duel_power += VIAGRA_EFFECTIVE_BONUS
            notes.append(f'{actor_label} 使用伟哥，临场长度 +{VIAGRA_EFFECTIVE_BONUS}。')
        if _has_item_effect(target, 'viagra'):
            target_duel_power += VIAGRA_EFFECTIVE_BONUS
            notes.append(f'{target_label} 使用伟哥，临场长度 +{VIAGRA_EFFECTIVE_BONUS}。')
        base_actor_win_probability = _koishi_duel_win_probability(actor_duel_power, target_duel_power)
        actor_win_probability = _apply_fatigue_to_win_probability(base_actor_win_probability, actor_fatigue, target_fatigue)
        probability_roll = rng.random() * 100
        original_result = _duel_result_from_probability(actor_win_probability, probability_roll)
        forced_result = ''
        event = ''
        pre_result_note = ''
        actor_reflect_active = _has_item_effect(actor, 'reflect')
        target_reflect_active = _has_item_effect(target, 'reflect')
        if actor_reflect_active and target_reflect_active:
            event = '反转抵消'
            pre_result_note = f'{actor_label} 和 {target_label} 的反转卡同时触发，效果互相抵消。'
        elif actor_reflect_active:
            event = '反转'
            forced_result = 'target_win' if original_result == 'actor_win' else 'actor_win'
            pre_result_note = f'{actor_label} 的反转卡触发，双方决斗结果反转。'
        elif target_reflect_active:
            event = '反转'
            forced_result = 'target_win' if original_result == 'actor_win' else 'actor_win'
            pre_result_note = f'{target_label} 的反转卡触发，双方决斗结果反转。'

        _bump_daily_counter(actor, 'daily_duels', today, 1)
        actor_fatigue_after = _consume_fatigue(actor, 1)
        margin = abs(actor_duel_power - target_duel_power)
        result = _duel_result_from_probability(actor_win_probability, probability_roll, forced_result)
        merit_deltas: dict[str, int] = {}
        actor_guard_triggered = False
        target_guard_triggered = False
        if result == 'actor_win':
            target_guard_triggered = _has_item_effect(target, 'guard')
            actor['wins'] = int(actor.get('wins') or 0) + 1
            target['losses'] = int(target.get('losses') or 0) + 1
            actor['streak'] = int(actor.get('streak') or 0) + 1
            target['streak'] = 0
            actor['best_streak'] = max(int(actor.get('best_streak') or 0), int(actor.get('streak') or 0))
            actor['biggest_win_margin'] = max(int(actor.get('biggest_win_margin') or 0), margin)
            target['biggest_loss_margin'] = max(int(target.get('biggest_loss_margin') or 0), margin)
            actor_gain = _duel_scaled_delta(target_power, DUEL_ACTOR_WIN_GAIN_RATE)
            target_loss = _duel_scaled_delta(target_power, DUEL_TARGET_LOSS_RATE)
            bounty_loss = _bounty_defeated_loss_delta(bounties, target_id, target_power)
            if bounty_loss > 0:
                target_loss += bounty_loss
                notes.append(f'{target_label} 身上有悬赏，被击败额外减长 {bounty_loss}。')
            if _has_item_effect(actor, 'steal'):
                actor_gain += STEAL_EXTRA_POINTS
                target_loss += STEAL_EXTRA_POINTS
                notes.append(f'{actor_label} 的偷牛卡触发，额外偷取 {STEAL_EXTRA_POINTS} 点。')
            actor['power'] = _apply_gain_power(actor, actor_power, actor_gain, notes, actor_label)
            target['power'] = _apply_loss_power(target, target_power, target_loss, notes, target_label)
            merit_deltas = _apply_duel_merit_result(
                winner=actor,
                winner_id=actor_id,
                winner_label=actor_label,
                loser=target,
                loser_id=target_id,
                loser_label=target_label,
                today=today,
                notes=notes,
            )
        else:
            actor_guard_triggered = _has_item_effect(actor, 'guard')
            actor['losses'] = int(actor.get('losses') or 0) + 1
            target['wins'] = int(target.get('wins') or 0) + 1
            actor['streak'] = 0
            target['streak'] = int(target.get('streak') or 0) + 1
            target['best_streak'] = max(int(target.get('best_streak') or 0), int(target.get('streak') or 0))
            target['biggest_win_margin'] = max(int(target.get('biggest_win_margin') or 0), margin)
            actor['biggest_loss_margin'] = max(int(actor.get('biggest_loss_margin') or 0), margin)
            target_gain = _duel_scaled_delta(actor_power, DUEL_TARGET_WIN_GAIN_RATE)
            actor_loss = _duel_scaled_delta(actor_power, DUEL_ACTOR_LOSS_RATE)
            bounty_loss = _bounty_defeated_loss_delta(bounties, actor_id, actor_power)
            if bounty_loss > 0:
                actor_loss += bounty_loss
                notes.append(f'{actor_label} 身上有悬赏，被击败额外减长 {bounty_loss}。')
            if _has_item_effect(target, 'steal'):
                target_gain += STEAL_EXTRA_POINTS
                actor_loss += STEAL_EXTRA_POINTS
                notes.append(f'{target_label} 的偷牛卡触发，额外偷取 {STEAL_EXTRA_POINTS} 点。')
            actor['power'] = _apply_loss_power(actor, actor_power, actor_loss, notes, actor_label)
            target['power'] = _apply_gain_power(target, target_power, target_gain, notes, target_label)
            merit_deltas = _apply_duel_merit_result(
                winner=target,
                winner_id=target_id,
                winner_label=target_label,
                loser=actor,
                loser_id=actor_id,
                loser_label=actor_label,
                today=today,
                notes=notes,
            )

        for user_obj, label, before_power in ((actor, actor_label, actor_power), (target, target_label, target_power)):
            level = _fatigue_level(user_obj, today)
            if _has_item_effect(user_obj, 'lock'):
                notes.append(f'{label} 的锁长卡触发，赛后长度不变。')
            elif level > 0 and rng.random() < _fatigue_shrink_chance(level):
                current_power = int(user_obj.get('power') or before_power)
                shrink = min(current_power - 1, rng.randint(1, min(3, max(1, level))))
                if shrink > 0:
                    user_obj['power'] = max(1, current_power - shrink)
                    notes.append(f'{label} 疲劳反噬，赛后长度额外 -{shrink}。')
                before_blowout_power = int(user_obj.get('power') or before_power)
                if _apply_length_blowout(user_obj, before_power, rng, notes, label, level):
                    after_blowout_power = int(user_obj.get('power') or before_blowout_power)
                    if after_blowout_power < before_blowout_power:
                        notes.append(f'{label} 爆缸！赛后长度直接变成一半。{_blowout_recovery_hint()}')
            else:
                before_blowout_power = int(user_obj.get('power') or before_power)
                if _apply_length_blowout(user_obj, before_power, rng, notes, label, level):
                    after_blowout_power = int(user_obj.get('power') or before_blowout_power)
                    if after_blowout_power < before_blowout_power:
                        notes.append(f'{label} 爆缸！赛后长度直接变成一半。{_blowout_recovery_hint()}')
        for u in (actor, target):
            u['longest_ever'] = max(int(u.get('longest_ever') or 0), int(u.get('power') or 0))
        _advance_duel_item_effects(actor, exclude_items=set() if actor_guard_triggered else {'guard'})
        _advance_duel_item_effects(target, exclude_items=set() if target_guard_triggered else {'guard'})
        _record_season_result(actor, target, result)
        actor_final_power = int(actor.get('power') or actor_power)
        target_final_power = int(target.get('power') or target_power)
        judgement_result = original_result if event == '反转' else result
        actor_judgement, target_judgement = _duel_judgement_values(actor_win_probability, probability_roll, judgement_result)
        stats_text = _duel_stats_text(
            actor_label=actor_label,
            target_label=target_label,
            actor_power=actor_power,
            target_power=target_power,
            actor_final_power=actor_final_power,
            target_final_power=target_final_power,
            actor_judgement=actor_judgement,
            target_judgement=target_judgement,
            result=result,
            merit_deltas=merit_deltas,
            pre_result_note=pre_result_note,
        )
        bounty_text = _apply_bounty_result(
            bounties=bounties,
            defeated_id=target_id if result == 'actor_win' else actor_id,
            defeated_label=target_label if result == 'actor_win' else actor_label,
            winner_id=actor_id if result == 'actor_win' else target_id,
            winner_label=actor_label if result == 'actor_win' else target_label,
            notes=notes,
        )

        duel_at = _iso()
        _mark_user_action(actor, duel_at)
        group.setdefault('duels', []).append({
            'at': duel_at,
            'actor_id': actor_id,
            'target_id': target_id,
            'actor_name': actor_label,
            'target_name': target_label,
            'actor_roll': actor_judgement,
            'target_roll': target_judgement,
            'actor_win_probability': round(actor_win_probability, 2),
            'actor_power': actor_power,
            'target_power': target_power,
            'actor_duel_power': actor_duel_power,
            'target_duel_power': target_duel_power,
            'actor_final_power': actor_final_power,
            'target_final_power': target_final_power,
            'probability_roll': round(probability_roll, 2),
            'result': result,
            'event': event,
        })
        if len(group['duels']) > 200:
            group['duels'] = group['duels'][-200:]
        _save_unlocked(data)

    note_text = _duel_note_text(notes)
    return (
        f'{actor_prefix}【牛牛决斗】\n'
        f'{stats_text}{note_text}{bounty_text}'
    )[:1200]



def _avatar_media_url(user_id: str) -> str:
    uid = re.sub(r'\D+', '', str(user_id or ''))
    return f'https://q1.qlogo.cn/g?b=qq&nk={uid}&s=640' if uid else ''


def _injection_amount_ml(actor_power: int, *, roll: float | None = None) -> float:
    ratio = random.random() if roll is None else max(0.0, min(1.0, float(roll)))
    min_base = INJECT_BASE_ML * (1 - INJECT_VARIANCE_PERCENT / 100.0)
    max_base = INJECT_BASE_ML * (1 + INJECT_VARIANCE_PERCENT / 100.0)
    base = min_base + ratio * (max_base - min_base)
    scale = max(0.1, 1.0 + max(0, int(actor_power or 0)) / 100.0 * INJECT_POWER_SCALE_PER_100)
    return round(max(0.01, base * scale), 2)


def _inject_candidates(users: dict[str, Any], *, actor_id: str, current_members: dict[str, dict[str, Any]]) -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    candidates: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    for uid, member in current_members.items():
        uid = str(uid or '').strip()
        if not uid or uid == str(actor_id or '').strip() or is_bot_user_id(uid):
            continue
        user = users.get(uid) if isinstance(users.get(uid), dict) else {}
        candidates.append((uid, user, member))
    return candidates


def _choose_inject_candidate(candidates: list[tuple[str, dict[str, Any], dict[str, Any]]], *, rng: random.Random) -> tuple[str, dict[str, Any], dict[str, Any]] | None:
    shuffled = list(candidates)
    rng.shuffle(shuffled)
    return shuffled[0] if shuffled else None


def _inject_reply(group_id: str, actor_id: str, actor_name: str, target_id: str = '', target_name: str = '', *, rng: random.Random | None = None) -> dict[str, Any]:
    today = _date_key()
    rand = rng or random.SystemRandom()
    is_targeted = bool(str(target_id or '').strip())
    merit_wallet_after: int | None = None
    with _StateLock():
        data = _load_unlocked()
        group = _group(data, group_id)
        actor = _user(group, group_id, actor_id, actor_name)
        cooldown_left = _seconds_until_user_action_ready(actor)
        if cooldown_left > 0:
            _save_unlocked(data)
            return {'reply': _cooldown_reply(cooldown_left)}
        if _fatigue_value(actor) <= 0:
            reply = _fatigue_empty_reply(actor_id, actor_name, actor)
            _save_unlocked(data)
            return {'reply': reply}
        users = group.setdefault('users', {})
        resolved_target_id = str(target_id or '').strip()
        target: dict[str, Any] | None = None
        current_members = _current_group_members_by_id(group_id)
        if resolved_target_id:
            if resolved_target_id == str(actor_id or '').strip():
                _save_unlocked(data)
                return {'reply': f'{_leading_sender_name(actor_id, actor_name)} 不允许自己注入自己哦，换一个群友吧。'}
            if resolved_target_id not in current_members:
                _save_unlocked(data)
                return {'reply': f'{_leading_sender_name(actor_id, actor_name)} 这个目标现在不在本群，换一个群友吧。'}
            member = current_members.get(resolved_target_id, {})
            resolved_target_name = _plain_name(resolved_target_id, _member_list_display_name(member, resolved_target_id))
        else:
            candidates = _inject_candidates(users, actor_id=actor_id, current_members=current_members)
            chosen = _choose_inject_candidate(candidates, rng=rand)
            if not chosen:
                _save_unlocked(data)
                return {'reply': f'{_leading_sender_name(actor_id, actor_name)} 暂时没有可随机注入的群友喵。'}
            resolved_target_id, _target_state, member = chosen
            resolved_target_name = _plain_name(resolved_target_id, _member_list_display_name(member, resolved_target_id))
            target = _user(group, group_id, resolved_target_id, resolved_target_name)
        if is_targeted:
            try:
                wallet, _tx = fund_receive_user(actor_id, TARGETED_INJECTION_MERIT_COST, f'牛牛指定注入：{resolved_target_name}', actor_id, tx_type='niuniu_targeted_injection')
                merit_wallet_after = int(wallet.get('available', 0) or 0)
            except (EconomyError, MeritError):
                try:
                    available = int(get_wallet(actor_id).get('available', 0) or 0)
                except MeritError:
                    available = 0
                _save_unlocked(data)
                return {'reply': append_merit_balance_hint(f'{_leading_sender_name(actor_id, actor_name)} 功勋不够喵。指定注入需要 {TARGETED_INJECTION_MERIT_COST} 功勋，你当前可用 {available}。发送“注入”可随机注入且不消耗功勋。')}
            target = _user(group, group_id, resolved_target_id, target_name or resolved_target_id)
            resolved_target_name = _plain_name(resolved_target_id, str(target.get('name') or target_name or resolved_target_id))
        if target is None:
            _save_unlocked(data)
            return {'reply': f'{_leading_sender_name(actor_id, actor_name)} 注入目标异常喵，请稍后再试。'}
        actor_power = int(actor.get('power') or _base_power(group_id, actor_id))
        actor_fatigue_after = _consume_fatigue(actor, 1)
        _bump_daily_counter(actor, 'daily_injections_done', today, 1)
        _mark_user_action(actor)
        amount = _injection_amount_ml(actor_power, roll=rand.random())
        daily = target.setdefault('daily_injections', {})
        if not isinstance(daily, dict):
            daily = {}
            target['daily_injections'] = daily
        total = round(float(daily.get(today) or 0.0) + amount, 2)
        daily[today] = total
        injections = group.setdefault('injections', [])
        if isinstance(injections, list):
            injections.append({
                'at': _iso(),
                'day': today,
                'actor_id': actor_id,
                'actor_name': _plain_name(actor_id, actor_name),
                'target_id': resolved_target_id,
                'target_name': resolved_target_name,
                'actor_power': actor_power,
                'amount_ml': amount,
                'target_daily_total_ml': total,
                'actor_fatigue_after': actor_fatigue_after,
            })
            del injections[:-200]
        _save_unlocked(data)
    intro = '现在咱将随机抽取一位幸运群友送给 ' + _plain_name(actor_id, actor_name) + '！' if not str(target_id or '').strip() else _plain_name(actor_id, actor_name) + ' 锁定了注入目标！'
    text = (
        f'{_leading_sender_name(actor_id, actor_name)}【注入】💉\n'
        f'{intro}\n'
        '————————————\n'
        f'发起方：{_plain_name(actor_id, actor_name)}\n'
        f'目标：{resolved_target_name}\n'
        f'本次注入：{amount:.2f} mL 脱氧核糖核酸 ✨\n'
        f'今日累计：{total:.2f} mL 脱氧核糖核酸\n'
        '————————————\n'
        f'牛牛长度：{actor_power}\n'
        f'疲劳消耗：-1（剩余 {actor_fatigue_after}/{FATIGUE_MAX_VALUE}）\n'
        + (f'指定注入消耗：-{TARGETED_INJECTION_MERIT_COST} 功勋（剩余 {merit_wallet_after}）\n' if is_targeted else '')
        + '长度越长，单次注入量越高喵。'
    )
    avatar = _avatar_media_url(resolved_target_id)
    if avatar:
        text = f'{text}\nMEDIA:{avatar}'
    audit('niuniu_injection_done', group_id=safe_group_id(group_id), user_id=safe_user_id(actor_id), target_user_id=safe_user_id(resolved_target_id), actor_power=actor_power, amount_ml=amount, target_daily_total_ml=total, actor_fatigue_after=actor_fatigue_after, targeted=is_targeted, cost_merit=TARGETED_INJECTION_MERIT_COST if is_targeted else 0)
    return {'reply': text, 'mentions': [actor_id, resolved_target_id]}


def _inject_rank_reply(group_id: str) -> str:
    today = _date_key()
    with _StateLock():
        data = _load_unlocked()
        group = _group(data, group_id)
        injections = group.get('injections') if isinstance(group.get('injections'), list) else []
        actor_totals: dict[str, list[Any]] = {}
        target_totals: dict[str, list[Any]] = {}
        for event in injections:
            if not isinstance(event, dict) or str(event.get('day') or '') != today:
                continue
            try:
                amount = float(event.get('amount_ml') or 0.0)
            except (TypeError, ValueError):
                continue
            if amount <= 0:
                continue
            actor_id = str(event.get('actor_id') or '').strip()
            target_id = str(event.get('target_id') or '').strip()
            if actor_id:
                row = actor_totals.setdefault(actor_id, [0.0, str(event.get('actor_name') or actor_id)])
                row[0] = round(float(row[0]) + amount, 2)
            if target_id:
                row = target_totals.setdefault(target_id, [0.0, str(event.get('target_name') or target_id)])
                row[0] = round(float(row[0]) + amount, 2)
    actor_rows = sorted(((float(v[0]), uid, str(v[1])) for uid, v in actor_totals.items()), key=lambda item: item[0], reverse=True)
    target_rows = sorted(((float(v[0]), uid, str(v[1])) for uid, v in target_totals.items()), key=lambda item: item[0], reverse=True)
    if not actor_rows and not target_rows:
        return '今日还没有注入记录喵。发送“注入 @用户”或“注入”开始。'
    lines = ['【今日注入排行榜】', '【输出榜】']
    for idx, (amount, uid, name) in enumerate(actor_rows[:5], 1):
        title = '（今日火力王）' if idx == 1 else ''
        lines.append(f'{idx}. {_plain_name(uid, name)}{title}：{amount:.2f} mL')
    lines.extend(['', '【吃货榜】'])
    for idx, (amount, uid, name) in enumerate(target_rows[:5], 1):
        title = '（今日榨汁机）' if idx == 1 else ''
        lines.append(f'{idx}. {_plain_name(uid, name)}{title}：{amount:.2f} mL')
    return '\n'.join(lines)[:1000]

def _bounty_reply(group_id: str, actor_id: str, actor_name: str, target_id: str, target_name: str, amount: int | None = None) -> str:
    if actor_id == target_id:
        return f'{_leading_sender_name(actor_id, actor_name)} 不能悬赏自己喵。'
    if amount is None:
        return f'{_leading_sender_name(actor_id, actor_name)} 格式：悬赏 @用户 5功勋，赏金范围 {BOUNTY_MIN_MERIT}-{BOUNTY_MAX_MERIT} 功勋。'
    cost = int(amount)
    if cost < BOUNTY_MIN_MERIT or cost > BOUNTY_MAX_MERIT:
        return f'{_leading_sender_name(actor_id, actor_name)} 悬赏金额只能是 {BOUNTY_MIN_MERIT}-{BOUNTY_MAX_MERIT} 功勋喵。'
    payout = _bounty_payout_amount(cost)
    recycled = _bounty_recycled_amount(cost)
    try:
        wallet, _tx = fund_receive_user(actor_id, cost, f'牛牛悬赏：{_plain_name(target_id, target_name)}', actor_id, tx_type='niuniu_bounty_create')
    except (EconomyError, MeritError):
        try:
            available = int(get_wallet(actor_id).get('available', 0) or 0)
        except MeritError:
            available = 0
        return append_merit_balance_hint(f'{_leading_sender_name(actor_id, actor_name)} 功勋不够喵。悬赏需要 {cost} 功勋，你当前可用 {available}。')
    with _StateLock():
        data = _load_unlocked()
        group = _group(data, group_id)
        _user(group, group_id, actor_id, actor_name)
        _user(group, group_id, target_id, target_name)
        group.setdefault('bounties', {})[target_id] = {
            'by': actor_id,
            'by_name': actor_name,
            'target_name': target_name,
            'amount_merit': cost,
            'payout_merit': payout,
            'recycled_merit': recycled,
            'at': _iso(),
        }
        _save_unlocked(data)
    audit('niuniu_bounty_created', group_id=safe_group_id(group_id), user_id=safe_user_id(actor_id), target_user_id=safe_user_id(target_id), cost_merit=cost, payout_merit=payout, recycled_merit=recycled)
    return f'{_leading_sender_name(actor_id, actor_name)} 已悬赏 {_plain_name(target_id, target_name)}：赏金 {cost} 功勋已进入军团基金。下一位在牛牛决斗中击败 TA 的人将获得赏金。剩余功勋 {int(wallet.get("available", 0) or 0)}。'


def _cancel_bounty_reply(group_id: str, actor_id: str, actor_name: str, target_id: str, target_name: str) -> str:
    prefix = _leading_sender_name(actor_id, actor_name)
    target_label = _plain_name(target_id, target_name)
    with _StateLock():
        data = _load_unlocked()
        group = _group(data, group_id)
        bounties = group.setdefault('bounties', {})
        bounty = _active_bounty(bounties, target_id)
        if not bounty:
            _save_unlocked(data)
            return f'{prefix} {target_label} 身上没有可撤回的悬赏喵。'
        issuer_id = str(bounty.get('by') or '').strip()
        if issuer_id != actor_id:
            issuer_label = _plain_name(issuer_id, str(bounty.get('by_name') or ''))
            _save_unlocked(data)
            return f'{prefix} 这条悬赏是 {issuer_label} 发布的，只能由发布者撤回喵。'
        amount = int(bounty.get('amount_merit') or 0)
        try:
            wallet, _tx = fund_grant_user(actor_id, amount, f'牛牛撤回悬赏：{target_label}', 'niuniu_bounty', tx_type='niuniu_bounty_cancel')
        except (EconomyError, MeritError) as exc:
            audit('niuniu_bounty_cancel_refund_failed', group_id=safe_group_id(group_id), user_id=safe_user_id(actor_id), target_user_id=safe_user_id(target_id), amount_merit=amount, reason=preview_text(str(exc), 120))
            return f'{prefix} 撤回悬赏失败，赏金退回没完成，稍后找管理核对喵。'
        bounties.pop(target_id, None)
        _save_unlocked(data)
    audit('niuniu_bounty_cancelled', group_id=safe_group_id(group_id), user_id=safe_user_id(actor_id), target_user_id=safe_user_id(target_id), amount_merit=amount)
    return f'{prefix} 已撤回对 {target_label} 的悬赏，退回 {amount} 功勋。剩余功勋 {int(wallet.get("available", 0) or 0)}。'


def _blowout_recovery_reply(group_id: str, payer_id: str, payer_name: str, target_id: str = '', target_name: str = '') -> str:
    payer_id = str(payer_id or '').strip()
    target_id = str(target_id or '').strip() or payer_id
    target_name = str(target_name or '').strip() or target_id
    self_recovery = target_id == payer_id
    prefix = _leading_sender_name(payer_id, payer_name)
    with _StateLock():
        data = _load_unlocked()
        group = _group(data, group_id)
        user = _user(group, group_id, target_id, target_name)
        pending = user.get('pending_blowout_recovery') if isinstance(user.get('pending_blowout_recovery'), dict) else {}
        loss = int((pending or {}).get('loss') or 0)
        if loss <= 0:
            _save_unlocked(data)
            if self_recovery:
                return f'{prefix} 现在没有可补回的爆缸损失喵。'
            return f'{prefix} {_plain_name(target_id, target_name)} 现在没有可补回的爆缸损失喵。'
        try:
            reason = '牛牛爆缸补回' if self_recovery else f'牛牛爆缸补回：{_plain_name(target_id, target_name)}'
            wallet, _tx = fund_receive_user(payer_id, BLOWOUT_RECOVERY_MERIT_COST, reason, payer_id, tx_type='niuniu_blowout_recovery')
            wallet_after = int(wallet.get('available', 0) or 0)
        except (EconomyError, MeritError):
            try:
                available = int(get_wallet(payer_id).get('available', 0) or 0)
            except MeritError:
                available = 0
            _save_unlocked(data)
            return append_merit_balance_hint(f'{prefix} 功勋不够喵。爆缸补回需要 {BLOWOUT_RECOVERY_MERIT_COST} 功勋，你当前可用 {available}。')
        before = max(1, int(user.get('power') or _base_power(group_id, target_id)))
        after = before + loss
        user['power'] = after
        user['longest_ever'] = max(int(user.get('longest_ever') or 0), after)
        user.pop('pending_blowout_recovery', None)
        _save_unlocked(data)
    audit(
        'niuniu_blowout_recovered',
        group_id=safe_group_id(group_id),
        user_id=safe_user_id(target_id),
        operator_user_id=safe_user_id(payer_id),
        cost_merit=BLOWOUT_RECOVERY_MERIT_COST,
        recovered_length=loss,
        before_power=before,
        after_power=after,
    )
    if self_recovery:
        return f'{prefix} 已花费 {BLOWOUT_RECOVERY_MERIT_COST} 功勋补回本次爆缸损失 {loss} 点，长度 {before}->{after}。剩余功勋 {wallet_after}。'
    return f'{prefix} 已花费 {BLOWOUT_RECOVERY_MERIT_COST} 功勋帮 {_plain_name(target_id, target_name)} 补回本次爆缸损失 {loss} 点，长度 {before}->{after}。剩余功勋 {wallet_after}。'


def _bond_reply(group_id: str, actor_id: str, actor_name: str, target_id: str, target_name: str) -> str:
    if actor_id == target_id:
        return f'{_leading_sender_name(actor_id, actor_name)} 自己贴自己也不是不行，但不计入事件喵。'
    rng = random.SystemRandom()
    with _StateLock():
        data = _load_unlocked()
        group = _group(data, group_id)
        actor = _user(group, group_id, actor_id, actor_name)
        target = _user(group, group_id, target_id, target_name)
        roll = rng.randint(1, 100)
        if roll <= 55:
            actor['power'] = max(1, int(actor.get('power') or 0) + BOND_SUCCESS_DELTA)
            target['power'] = max(1, int(target.get('power') or 0) + BOND_SUCCESS_DELTA)
            text = f'贴贴成功，双方心情变好，长度都 {BOND_SUCCESS_DELTA:+d}。'
        elif roll <= 85:
            text = '贴贴失败，双方尴尬对视，什么都没发生。'
        else:
            actor['power'] = max(1, int(actor.get('power') or 0) + BOND_CRASH_DELTA)
            target['power'] = max(1, int(target.get('power') or 0) + BOND_CRASH_DELTA)
            text = f'合体失败撞到一起，双方长度都 {BOND_CRASH_DELTA:+d}。'
        _save_unlocked(data)
    return f'{_leading_sender_name(actor_id, actor_name)} 【牛牛贴贴】\n{_plain_name(actor_id, actor_name)} × {_plain_name(target_id, target_name)}\n{text}'


def try_handle(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    ctx = context or {}
    text = str(content or '').strip()
    parsed = _parse(text, ctx)
    if not parsed:
        return None
    scene = str(ctx.get('scene') or '')
    group_id = str(ctx.get('group_id') or '').strip()
    user_id = str(ctx.get('user_id') or '').strip()
    if scene == 'group':
        if not group_id or not is_feature_enabled(group_id, FEATURE_NAME):
            return None
    elif scene == 'private':
        group_id = GLOBAL_GROUP_ID
    else:
        return None
    if not user_id:
        return {'handled': True, 'reply': '用户信息不完整，牛牛决斗不了喵。'}
    actor_name = _display_name(ctx, user_id)
    mentions = parsed.get('mentions') or []
    kind = str(parsed.get('kind') or '')
    audit('niuniu_duel_requested', group_id=safe_group_id(group_id), user_id=safe_user_id(user_id), kind=kind, content=preview_text(text, 120))

    if kind == 'help':
        return {'handled': True, 'reply': _help_text()}
    if kind == 'profile':
        if len(mentions) > 1:
            return {'handled': True, 'reply': '一次只能查看一个人的牛牛喵。'}
        if len(mentions) == 1:
            target = mentions[0]
            target_id = str(target.get('user_id') or '').strip()
            target_name = _resolve_group_member_display_name(group_id, target_id, str(target.get('name') or target_id)) or target_id
            return {'handled': True, 'reply': _profile_reply(group_id, target_id, target_name, viewer_id=user_id, viewer_name=actor_name), 'mentions': [user_id]}
        return {'handled': True, 'reply': _profile_reply(group_id, user_id, actor_name), 'mentions': [user_id]}
    if kind == 'rank':
        return {'handled': True, 'reply': _rank_reply(group_id)}
    if kind == 'inject_rank':
        return {'handled': True, 'reply': _inject_rank_reply(group_id)}
    if kind == 'inject':
        if len(mentions) > 1:
            return {'handled': True, 'reply': '一次只能注入一个群友喵。'}
        if len(mentions) == 1:
            target = mentions[0]
            target_id = str(target.get('user_id') or '').strip()
            target_name = _resolve_group_member_display_name(group_id, target_id, str(target.get('name') or target_id)) or target_id
            result = _inject_reply(group_id, user_id, actor_name, target_id, target_name)
        else:
            result = _inject_reply(group_id, user_id, actor_name)
        return {'handled': True, 'reply': str(result.get('reply') or ''), 'mentions': result.get('mentions') or [user_id]}
    if kind == 'week_rank':
        return {'handled': True, 'reply': _rank_reply(group_id, season_key=_month_key(), title=_season_title())}
    if kind == 'month_rank':
        return {'handled': True, 'reply': _rank_reply(group_id, season_key=_month_key(), title=_season_title())}
    if kind == 'season':
        return {'handled': True, 'reply': _season_reply(group_id)}
    if kind == 'inventory':
        return {'handled': True, 'reply': _inventory_reply(group_id, user_id, actor_name), 'mentions': [user_id]}
    if kind == 'shop':
        return {'handled': True, 'reply': _shop_reply(user_id, actor_name), 'mentions': [user_id]}
    if kind == 'use_item':
        if len(mentions) > 1:
            return {'handled': True, 'reply': '一次只能对一个成员使用牛牛道具喵。', 'mentions': [user_id]}
        target_id = ''
        target_name = ''
        if len(mentions) == 1:
            target = mentions[0]
            target_id = str(target.get('user_id') or '').strip()
            target_name = _resolve_group_member_display_name(group_id, target_id, str(target.get('name') or target_id)) or target_id
        reply = _use_item_reply(group_id, user_id, actor_name, str(parsed.get('item_text') or ''), target_id=target_id, target_name=target_name)
        return {'handled': True, 'reply': reply, 'mentions': [uid for uid in (user_id, target_id) if uid]}
    if kind == 'title':
        return {'handled': True, 'reply': _profile_reply(group_id, user_id, actor_name), 'mentions': [user_id]}
    if kind == 'blowout_recovery':
        if len(mentions) > 1:
            return {'handled': True, 'reply': '一次只能帮一个群友补缸喵。', 'mentions': [user_id]}
        target_id = ''
        target_name = ''
        if len(mentions) == 1:
            target = mentions[0]
            target_id = str(target.get('user_id') or '').strip()
            target_name = _resolve_group_member_display_name(group_id, target_id, str(target.get('name') or target_id)) or target_id
        reply = _blowout_recovery_reply(group_id, user_id, actor_name, target_id=target_id, target_name=target_name)
        return {'handled': True, 'reply': reply, 'mentions': [uid for uid in (user_id, target_id) if uid]}
    if kind == 'records':
        return {'handled': True, 'reply': _records_reply(group_id, user_id, actor_name), 'mentions': [user_id]}
    if kind == 'reset':
        if mentions:
            return {'handled': True, 'reply': '重开牛牛只能重开自己的牛牛喵；不要 @别人，避免误操作。', 'mentions': [user_id]}
        return {'handled': True, 'reply': _reset_reply(group_id, user_id, actor_name), 'mentions': [user_id]}
    if kind in {'duel', 'bounty', 'cancel_bounty', 'bond', 'cut'}:
        if len(mentions) != 1:
            return {'handled': True, 'reply': '这个牛牛指令需要 @一个成员喵。'}
        target = mentions[0]
        target_id = str(target.get('user_id') or '').strip()
        target_name = _resolve_group_member_display_name(group_id, target_id, str(target.get('name') or target_id))
        if kind == 'bounty':
            return {'handled': True, 'reply': _bounty_reply(group_id, user_id, actor_name, target_id, target_name or target_id, parsed.get('amount')), 'mentions': [user_id, target_id]}
        if kind == 'cancel_bounty':
            return {'handled': True, 'reply': _cancel_bounty_reply(group_id, user_id, actor_name, target_id, target_name or target_id), 'mentions': [user_id, target_id]}
        if kind == 'bond':
            return {'handled': True, 'reply': _bond_reply(group_id, user_id, actor_name, target_id, target_name or target_id), 'mentions': [user_id, target_id]}
        if kind == 'cut':
            return {'handled': True, 'reply': _cut_reply(group_id, user_id, actor_name, target_id, target_name or target_id, ctx), 'mentions': [user_id, target_id]}
        return {'handled': True, 'reply': _duel(group_id, user_id, actor_name, target_id, target_name or target_id), 'mentions': [user_id, target_id]}
    return None
