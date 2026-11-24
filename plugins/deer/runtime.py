from __future__ import annotations

import calendar
import fcntl
import json
import os
import random
import re
import tempfile
import urllib.request
import hashlib
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageOps
from alyx_plugin_sdk import FrameworkBridge

from alyx_interaction_runtime.app.audit_logger import audit, preview_text, safe_group_id, safe_user_id
from alyx_interaction_runtime.app.group_registry import is_feature_enabled
from plugins.economy.state.merit_economy import EconomyError
from plugins.economy.merit_messages import append_merit_balance_hint
from plugins.economy.state.merit_wallet import MeritError
from alyx_interaction_runtime.app.time_service import beijing_now
from alyx_interaction_runtime.app.config_service import get_state_root

SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'alyx_interaction_runtime'
_FRAMEWORK_BRIDGE: FrameworkBridge | None = None
_WOTB_SERVICE: Any | None = None
_ECONOMY_SERVICE: Any | None = None


def configure_economy_service(service: Any | None) -> None:
    global _ECONOMY_SERVICE
    _ECONOMY_SERVICE = service


def fund_receive_user(*args: Any, **kwargs: Any):
    if _ECONOMY_SERVICE is None:
        raise EconomyError('economy service unavailable')
    return _ECONOMY_SERVICE.fund_receive_user(*args, **kwargs)


def fund_grant_user(*args: Any, **kwargs: Any):
    if _ECONOMY_SERVICE is None:
        raise EconomyError('economy service unavailable')
    return _ECONOMY_SERVICE.fund_grant_user(*args, **kwargs)


def configure_wotb_service(service: Any | None) -> None:
    global _WOTB_SERVICE
    _WOTB_SERVICE = service


def configure_framework_bridge(bridge: FrameworkBridge | None) -> None:
    global _FRAMEWORK_BRIDGE
    _FRAMEWORK_BRIDGE = bridge


def _framework_bridge() -> FrameworkBridge:
    if _FRAMEWORK_BRIDGE is None:
        raise RuntimeError('deer framework bridge is not configured')
    return _FRAMEWORK_BRIDGE


def send_group_segments(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _framework_bridge().send_group_segments(*args, **kwargs)


STATE_DIR = get_state_root() / 'plugins' / 'deer'
STATE_PATH = STATE_DIR / 'deer_checkin.json'
LOCK_PATH = STATE_DIR / 'deer_checkin.lock'
IMAGE_DIR = STATE_DIR / 'deer_checkin_images'
AVATAR_DIR = STATE_DIR / 'deer_checkin_avatars'
ASSET_DIR = SERVICE_ROOT / 'assets' / 'deer_checkin'
STICKER_DIR = SERVICE_ROOT / 'assets' / 'stickers'


def configure_state_dir(state_dir: str | Path | None) -> None:
    """Bind all mutable deer state to the plugin-owned runtime directory."""
    global STATE_DIR, STATE_PATH, LOCK_PATH, IMAGE_DIR, AVATAR_DIR
    root = Path(state_dir) if state_dir else get_state_root() / 'plugins' / 'deer'
    if not root.is_absolute():
        root = SERVICE_ROOT.parent / root
    STATE_DIR = root.resolve()
    STATE_PATH = STATE_DIR / 'deer_checkin.json'
    LOCK_PATH = STATE_DIR / 'deer_checkin.lock'
    IMAGE_DIR = STATE_DIR / 'deer_checkin_images'
    AVATAR_DIR = STATE_DIR / 'deer_checkin_avatars'

BOT_QQ_IDS = {'2267236706'}
FEATURE_NAME = 'deer_checkin'
GLOBAL_PRIVATE_SCOPE_ID = '__private__'
SIGN_COMMANDS = {'🦌', '鹿', '鹿管', '签到'}
HELP_SIGN_COMMANDS = {'帮鹿', '帮🦌'}
CALENDAR_COMMANDS = {'看鹿', '看🦌', '看看日历', '查看日历'}
RANK_COMMANDS = {'鹿榜', '🦌榜', '鹿管排行榜'}
MONTH_RANK_COMMANDS = {'本月鹿榜', '本月🦌榜', '本月鹿管排行榜'}
MAKEUP_COMMANDS = {'补🦌', '补鹿'}
CANCEL_COMMANDS = {'戒🦌', '戒鹿', '寸止'}
LOCK_COMMANDS = {'鹿锁', '锁鹿', '鹿管上锁'}
UNLOCK_COMMANDS = {'鹿解锁', '解锁鹿', '鹿管解锁'}
HELP_COMMANDS = {'鹿帮助', '鹿管帮助', '🦌帮助'}

MAX_SELF_CHECKIN_PER_DAY = 1
MAX_HELP_CHECKIN_PER_DAY = 5
LEADERBOARD_LIMIT = 10
MAX_CANCEL_PER_DAY = 1
MERIT_BASE_REWARD = 1
MERIT_MONTHLY_FULL_ATTENDANCE_REWARD = 5
MAKEUP_MERIT_COST = 10
ALYX_SIGNED_TIPS = [
    '今天也有好好鹿呢，哼。',
    '明天也要加油鹿哦，臭杂鱼。',
    '勉强算你今天有努力啦，喵。',
    '小鹿印章盖好了，不许偷懒喵。',
    '继续保持，别让猫猫失望哦。',
    '今天的鹿已收到，尾巴勉强给你摇一下。',
    '哼，这次表现还不错，明天也要来。',
    '鹿完就去好好打坦克，别发呆喵。',
]
ALYX_UNSIGNED_TIPS = [
    '今天还没有鹿，快来签到喵。',
    '还没鹿呢，臭杂鱼别偷懒。',
    '猫猫盯着你呢，今天的鹿还没补上。',
    '空着的日子会被猫猫记小本本喵。',
]


def _now() -> datetime:
    return beijing_now()


def _iso(dt: datetime | None = None) -> str:
    return (dt or _now()).isoformat(timespec='seconds')


def _month_key(dt: datetime | None = None) -> str:
    d = dt or _now()
    return f'{d.year:04d}-{d.month:02d}'


def _empty_state() -> dict[str, Any]:
    return {'version': 2, 'users': {}}


def _load_unlocked() -> dict[str, Any]:
    try:
        if not STATE_PATH.exists():
            return _empty_state()
        data = json.loads(STATE_PATH.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            return _empty_state()
        return _normalize_state(data)
    except Exception as exc:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        corrupt = STATE_PATH.with_name(f'deer_checkin.json.corrupt.{int(_now().timestamp())}')
        try:
            if STATE_PATH.exists():
                STATE_PATH.replace(corrupt)
        except Exception:
            pass
        audit('deer_state_corrupt_recovered', reason=type(exc).__name__, corrupt_path=str(corrupt))
        return _empty_state()


def _save_unlocked(data: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix='deer_checkin.', suffix='.tmp', dir=str(STATE_PATH.parent))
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


def _merge_user_state(dst: dict[str, Any], src: dict[str, Any]) -> None:
    if not isinstance(src, dict):
        return
    if str(src.get('name') or '').strip():
        dst['name'] = str(src.get('name')).strip()
    for key in ('first_seen_at', 'last_seen_at'):
        value = str(src.get(key) or '').strip()
        if value and (not str(dst.get(key) or '').strip() or (key == 'last_seen_at' and value > str(dst.get(key) or '')) or (key == 'first_seen_at' and value < str(dst.get(key) or value))):
            dst[key] = value
    if src.get('allow_help') is False:
        dst['allow_help'] = False
    for item in list(src.get('items') or []):
        if item not in dst.setdefault('items', []):
            dst['items'].append(item)
    months = dst.setdefault('months', {})
    for month_key, src_month in (src.get('months') or {}).items():
        if not isinstance(src_month, dict):
            continue
        month = months.setdefault(str(month_key), {'days': {}, 'total': 0})
        month['recovery_unattributed_count'] = max(
            int(month.get('recovery_unattributed_count', 0) or 0),
            int(src_month.get('recovery_unattributed_count', 0) or 0),
        )
        days = month.setdefault('days', {})
        for day_key, src_rec in (src_month.get('days') or {}).items():
            if not isinstance(src_rec, dict):
                continue
            rec = days.setdefault(str(day_key), {'count': 0, 'by': [], 'updated_at': _iso()})
            rec['count'] = max(1, int(rec.get('count') or 0), int(src_rec.get('count') or 0))
            by = rec.setdefault('by', [])
            for actor in list(src_rec.get('by') or []):
                if actor not in by:
                    by.append(actor)
            updated = str(src_rec.get('updated_at') or '')
            if updated and updated > str(rec.get('updated_at') or ''):
                rec['updated_at'] = updated
    for map_key in ('help_given', 'cancel_used'):
        target = dst.setdefault(map_key, {})
        for key, value in (src.get(map_key) or {}).items():
            try:
                target[str(key)] = max(int(target.get(str(key)) or 0), int(value or 0))
            except Exception:
                continue
    merit_granted = dst.setdefault('merit_granted', {})
    for key, value in (src.get('merit_granted') or {}).items():
        date_key = str(key or '').strip()
        if not date_key:
            continue
        stamp = str(value or '').strip() or _iso()
        old_stamp = str(merit_granted.get(date_key) or '')
        merit_granted[date_key] = max(old_stamp, stamp) if old_stamp else stamp
    full_attendance = dst.setdefault('monthly_full_attendance_granted', {})
    for key, value in (src.get('monthly_full_attendance_granted') or {}).items():
        month_key = str(key or '').strip()
        if not month_key:
            continue
        stamp = str(value or '').strip() or _iso()
        old_stamp = str(full_attendance.get(month_key) or '')
        full_attendance[month_key] = max(old_stamp, stamp) if old_stamp else stamp
    _recount_user(dst)


def _normalize_user_row(user_id: str, name: str = '') -> dict[str, Any]:
    return {
        'name': name or user_id,
        'first_seen_at': _iso(),
        'last_seen_at': _iso(),
        'allow_help': True,
        'items': [],
        'months': {},
        'total_all_time': 0,
        'help_given': {},
        'cancel_used': {},
        'merit_granted': {},
        'monthly_full_attendance_granted': {},
    }


def _normalize_state(data: dict[str, Any]) -> dict[str, Any]:
    normalized = {'version': 2, 'users': {}}
    users = normalized['users']
    for uid, src in (data.get('users') or {}).items():
        user_id = str(uid or '').strip()
        if not user_id:
            continue
        dst = users.setdefault(user_id, _normalize_user_row(user_id))
        _merge_user_state(dst, src)
    for group in (data.get('groups') or {}).values():
        if not isinstance(group, dict):
            continue
        for uid, src in (group.get('users') or {}).items():
            user_id = str(uid or '').strip()
            if not user_id:
                continue
            dst = users.setdefault(user_id, _normalize_user_row(user_id))
            _merge_user_state(dst, src)
    return normalized


def _users(data: dict[str, Any]) -> dict[str, Any]:
    data.setdefault('version', 2)
    users = data.setdefault('users', {})
    if not isinstance(users, dict):
        users = {}
        data['users'] = users
    data.pop('groups', None)
    return users


def _user(data: dict[str, Any], user_id: str, name: str = '') -> dict[str, Any]:
    users = _users(data)
    user = users.setdefault(user_id, _normalize_user_row(user_id, name))
    if not isinstance(user, dict):
        user = _normalize_user_row(user_id, name)
        users[user_id] = user
    if name:
        user['name'] = name
    user.setdefault('name', name or user_id)
    user.setdefault('first_seen_at', _iso())
    user['last_seen_at'] = _iso()
    user.setdefault('allow_help', True)
    user.setdefault('items', [])
    user.setdefault('months', {})
    user.setdefault('total_all_time', 0)
    user.setdefault('help_given', {})
    user.setdefault('cancel_used', {})
    user.setdefault('merit_granted', {})
    user.setdefault('monthly_full_attendance_granted', {})
    return user


def _month(user: dict[str, Any], key: str) -> dict[str, Any]:
    months = user.setdefault('months', {})
    month = months.setdefault(key, {'days': {}, 'total': 0})
    month.setdefault('days', {})
    month.setdefault('total', 0)
    return month


def _recount_user(user: dict[str, Any]) -> None:
    total_all = 0
    for month in (user.get('months') or {}).values():
        if not isinstance(month, dict):
            continue
        total = max(0, int(month.get('recovery_unattributed_count', 0) or 0))
        for rec in (month.get('days') or {}).values():
            if isinstance(rec, dict):
                total += int(rec.get('count') or 0)
            else:
                total += 1
        month['total'] = total
        total_all += total
    user['total_all_time'] = total_all


def _month_entry_for_date(user: dict[str, Any], date_value) -> dict[str, Any]:
    key = f'{date_value.year:04d}-{date_value.month:02d}'
    month = (user.get('months') or {}).get(key)
    return month if isinstance(month, dict) else {}


def _has_signed_on_date(user: dict[str, Any], date_value) -> bool:
    month = _month_entry_for_date(user, date_value)
    rec = (month.get('days') or {}).get(str(date_value.day)) if isinstance(month.get('days'), dict) else None
    return isinstance(rec, dict) and int(rec.get('count') or 0) > 0


def _current_streak_days(user: dict[str, Any], today_date) -> int:
    streak = 0
    cursor = today_date
    while _has_signed_on_date(user, cursor):
        streak += 1
        cursor = cursor - timedelta(days=1)
        if streak >= 366:
            break
    return streak


def _daily_checkin_order(data: dict[str, Any], month_key: str, day_key: str) -> int:
    order = 0
    for user in (data.get('users') or {}).values():
        if not isinstance(user, dict):
            continue
        month = (user.get('months') or {}).get(month_key)
        if not isinstance(month, dict):
            continue
        rec = (month.get('days') or {}).get(day_key)
        if isinstance(rec, dict) and int(rec.get('count') or 0) > 0:
            order += 1
    return order


def _month_day_count(month_key: str) -> int:
    try:
        year, month = [int(x) for x in str(month_key or '').split('-', 1)]
        return calendar.monthrange(year, month)[1]
    except Exception:
        return 0


def _has_month_full_attendance(user: dict[str, Any], month_key: str) -> bool:
    total_days = _month_day_count(month_key)
    if total_days <= 0:
        return False
    days = _signed_days(user, month_key)
    return all(days.get(day, 0) > 0 for day in range(1, total_days + 1))


def _grant_deer_merit(user_id: str, streak: int, *, monthly_full_attendance: bool = False) -> tuple[int, int, int | None]:
    monthly_bonus = MERIT_MONTHLY_FULL_ATTENDANCE_REWARD if monthly_full_attendance else 0
    amount = MERIT_BASE_REWARD + monthly_bonus
    reason = f'鹿管每日签到：连续 {streak} 天'
    if monthly_bonus:
        reason += f'；每月全勤额外 +{monthly_bonus}'
    wallet, _tx = fund_grant_user(user_id, amount, reason, user_id, tx_type='checkin')
    return MERIT_BASE_REWARD, monthly_bonus, int(wallet.get('available', 0) or 0)


def _asset_has_deer_merit_grant(user_id: str, date_key: str) -> bool:
    uid = str(user_id or '').strip()
    day = str(date_key or '').strip()
    if not uid or not day:
        return False
    try:
        if _ECONOMY_SERVICE is None:
            raise RuntimeError('economy service unavailable')
        return bool(_ECONOMY_SERVICE.has_asset_transaction(uid, tx_type='checkin', created_prefix=day, reason_prefix='鹿管每日签到'))
    except Exception as exc:
        audit('deer_merit_existing_check_failed', target_id=safe_user_id(uid), date_key=day, reason=type(exc).__name__)
        raise


def _asset_has_deer_monthly_full_attendance_grant(user_id: str, month_key: str) -> bool:
    uid = str(user_id or '').strip()
    month = str(month_key or '').strip()
    if not uid or not month:
        return False
    try:
        if _ECONOMY_SERVICE is None:
            raise RuntimeError('economy service unavailable')
        return bool(_ECONOMY_SERVICE.has_asset_transaction(uid, tx_type='checkin', created_prefix=month, reason_contains='每月全勤'))
    except Exception as exc:
        audit('deer_monthly_full_attendance_existing_check_failed', target_id=safe_user_id(uid), month_key=month, reason=type(exc).__name__)
        raise


def _mark_deer_merit_granted(user_id: str, name: str, date_key: str, *, monthly_full_attendance_key: str = '') -> None:
    uid = str(user_id or '').strip()
    day = str(date_key or '').strip()
    if not uid or not day:
        return
    month = str(monthly_full_attendance_key or '').strip()
    with _StateLock():
        data = _load_unlocked()
        user = _user(data, uid, name)
        user.setdefault('merit_granted', {})[day] = _iso()
        if month:
            user.setdefault('monthly_full_attendance_granted', {})[month] = _iso()
        _save_unlocked(data)


def _display_name(ctx: dict[str, Any], fallback: str = '') -> str:
    for key in ('sender_card', 'display_name', 'nickname'):
        v = str(ctx.get(key) or '').strip()
        if v:
            return v[:40]
    return fallback[:40] if fallback else ''


def _extract_mentions(ctx: dict[str, Any]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for seg in ctx.get('message_segments', []) or []:
        if not isinstance(seg, dict) or seg.get('type') != 'at':
            continue
        data = seg.get('data') if isinstance(seg.get('data'), dict) else {}
        qq = str(data.get('qq') or data.get('id') or '').strip()
        if not qq or qq in BOT_QQ_IDS:
            continue
        name = str(data.get('name') or data.get('display') or data.get('card') or qq).strip()
        if qq not in {x['user_id'] for x in out}:
            out.append({'user_id': qq, 'name': name[:40]})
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


def _parse(text: str, ctx: dict[str, Any]) -> dict[str, Any] | None:
    clean = _strip_at_text(text, ctx)
    mentions = _extract_mentions(ctx)
    if clean in SIGN_COMMANDS:
        return {'kind': 'help_sign' if mentions else 'sign', 'mentions': mentions}
    if clean in HELP_SIGN_COMMANDS:
        return {'kind': 'help_sign', 'mentions': mentions}
    if clean in CALENDAR_COMMANDS:
        return {'kind': 'calendar', 'mentions': mentions}
    if clean in RANK_COMMANDS:
        return {'kind': 'rank', 'mentions': mentions}
    if clean in MONTH_RANK_COMMANDS:
        return {'kind': 'month_rank', 'mentions': mentions}
    m = re.match(r'^(补🦌|补鹿)\s*([0-9]{1,2})$', clean)
    if m:
        return {'kind': 'makeup', 'day': int(m.group(2)), 'mentions': mentions}
    m = re.match(r'^(戒🦌|戒鹿|寸止)(?:\s*([0-9]{1,2}))?$', clean)
    if m:
        return {'kind': 'cancel', 'day': int(m.group(2) or _now().day), 'mentions': mentions}
    if clean in LOCK_COMMANDS:
        return {'kind': 'lock', 'mentions': mentions}
    if clean in UNLOCK_COMMANDS:
        return {'kind': 'unlock', 'mentions': mentions}
    if clean in HELP_COMMANDS:
        return {'kind': 'help', 'mentions': mentions}
    return None


def _stable_tip(pool: list[str], *, user_id: str, month_key: str, signed_count: int) -> str:
    if not pool:
        return ''
    seed = f'{user_id}:{month_key}:{signed_count}'.encode('utf-8', 'ignore')
    h = hashlib.sha256(seed).digest()[0]
    return pool[h % len(pool)]


def _load_wotb_binding(user_id: str) -> dict[str, Any] | None:
    uid = str(user_id or '').strip()
    if not uid:
        return None
    try:
        if _WOTB_SERVICE is None:
            return None
        item = _WOTB_SERVICE.global_binding_for_user(uid)
        if isinstance(item, dict) and str(item.get('nickname') or '').strip():
            return item
    except Exception as exc:
        audit('deer_wotb_binding_check_failed', user_id=safe_user_id(uid), error=preview_text(str(exc), 160))
    return None


def _require_wotb_binding(group_id: str, user_id: str, *, context: dict[str, Any], content: str, target_label: str = '你') -> dict[str, Any] | None:
    binding = _load_wotb_binding(user_id)
    if binding:
        audit('deer_wotb_binding_gate_allowed', group_id=safe_group_id(group_id), user_id=safe_user_id(user_id), nickname=preview_text(str(binding.get('nickname') or ''), 80))
        return None
    audit('deer_wotb_binding_gate_denied', group_id=safe_group_id(group_id), user_id=safe_user_id(user_id))
    if target_label == '对方':
        return {'handled': True, 'reply': '这个用户还没有绑定 WOTB 账号喵，请让 TA 发送 @Alyx 绑定WOTB账号 游戏昵称。'}
    if _WOTB_SERVICE is None:
        return {'handled': True, 'reply': 'WOTB 绑定服务暂不可用，请稍后再试喵。'}
    try:
        reply = _WOTB_SERVICE.suggest_auto_bind_for_unbound(dict(context or {}), content)
    except Exception as exc:
        audit('deer_wotb_binding_suggestion_failed', error_type=exc.__class__.__name__)
        return {'handled': True, 'reply': 'WOTB 绑定服务暂不可用，请稍后再试喵。'}
    return {'handled': True, 'reply': str(reply or '')}


def _signed_days(user: dict[str, Any], key: str) -> dict[int, int]:
    month = (user.get('months') or {}).get(key) or {}
    out: dict[int, int] = {}
    for k, rec in (month.get('days') or {}).items():
        try:
            day = int(k)
        except Exception:
            continue
        out[day] = int((rec or {}).get('count') or 1) if isinstance(rec, dict) else 1
    return out


def _system_font_candidates(filename: str) -> list[Path]:
    """Return the same Windows font from native Windows and WSL runtimes."""
    name = str(filename or '').strip()
    if not name:
        return []
    roots: list[Path] = []
    windir = str(os.environ.get('WINDIR') or '').strip()
    if windir:
        roots.append(Path(windir) / 'Fonts')
    roots.extend((Path('C:/Windows/Fonts'), Path('/mnt/c/Windows/Fonts')))
    paths: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        path = root / name
        key = str(path).replace('\\', '/').lower()
        if key in seen:
            continue
        seen.add(key)
        paths.append(path)
    return paths


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    bundled_cjk = SERVICE_ROOT / 'assets' / 'farm' / 'fonts' / 'NotoSansCJK-Regular.ttc'
    candidates = [
        ASSET_DIR / ('font-bold.ttf' if bold else 'font.ttf'),
        # AIR already ships this font for the farm renderer. Reuse the same
        # tracked asset so Deer rendering does not depend on host/container
        # system fonts or a deer-specific asset directory being present.
        bundled_cjk,
        # The renderer runs natively on Windows in production and from WSL in
        # development; both must resolve the same CJK font rather than falling
        # through to DejaVu/tofu glyphs.
        *_system_font_candidates('msyhbd.ttc' if bold else 'msyh.ttc'),
        *_system_font_candidates('NotoSansSC-VF.ttf'),
        *_system_font_candidates('simhei.ttf'),
        *_system_font_candidates('simsun.ttc'),
        Path('/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc' if bold else '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc'),
        Path('/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc' if bold else '/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc'),
        Path('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf' if bold else '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'),
    ]
    for p in candidates:
        try:
            if p.exists():
                return ImageFont.truetype(str(p), size)
        except Exception:
            continue
    return ImageFont.load_default()


def _emoji_font(size: int = 52) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        ASSET_DIR / 'emoji.ttf',
        *_system_font_candidates('seguiemj.ttf'),
        Path('/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf'),
    ]
    # NotoColorEmoji commonly only accepts fixed strike sizes; try 109 as fallback.
    sizes = [size, 64, 72, 96, 109, 128, 48, 40, 32]
    for p in candidates:
        try:
            if not p.exists():
                continue
            for s in sizes:
                try:
                    return ImageFont.truetype(str(p), s)
                except Exception:
                    continue
        except Exception:
            continue
    return _font(size, True)


def _draw_emoji(draw: ImageDraw.ImageDraw, xy: tuple[float, float], glyph: str, size: int) -> bool:
    """Draw a calendar decoration from its canonical emoji glyph."""
    font = _emoji_font(size)
    try:
        draw.text(xy, glyph, font=font, embedded_color=True)
        return True
    except TypeError:
        try:
            draw.text(xy, glyph, font=font)
            return True
        except Exception as exc:
            audit('deer_calendar_emoji_draw_failed', glyph=glyph, error=preview_text(str(exc), 160))
    except Exception as exc:
        audit('deer_calendar_emoji_draw_failed', glyph=glyph, error=preview_text(str(exc), 160))
    return False


def _rounded(draw: ImageDraw.ImageDraw, xy: tuple[int, int, int, int], radius: int, fill, outline=None, width: int = 1) -> None:
    draw.rounded_rectangle(xy, radius=radius, fill=fill, outline=outline, width=width)


def _rounded_overlay(base: Image.Image, xy: tuple[int, int, int, int], radius: int, fill, outline=None, width: int = 1) -> None:
    # Draw translucent rounded blocks by compositing an overlay onto the already-rendered background.
    # Direct ImageDraw RGBA fills can leave flat pale rectangles after RGB export; alpha_composite keeps
    # the Alyx meme visible underneath the calendar date cells.
    overlay = Image.new('RGBA', base.size, (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    od.rounded_rectangle(xy, radius=radius, fill=fill, outline=outline, width=width)
    base.alpha_composite(overlay)



def _avatar_cache_path(user_id: str) -> Path:
    safe = re.sub(r'[^0-9A-Za-z_-]+', '_', str(user_id or '').strip() or 'unknown')
    return AVATAR_DIR / f'{safe}.jpg'


def _download_avatar(user_id: str) -> Path | None:
    uid = str(user_id or '').strip()
    if not uid or not uid.isdigit():
        return None
    AVATAR_DIR.mkdir(parents=True, exist_ok=True)
    path = _avatar_cache_path(uid)
    try:
        if path.exists() and path.stat().st_size > 200:
            return path
    except Exception:
        pass
    urls = [
        f'https://q1.qlogo.cn/g?b=qq&nk={uid}&s=640',
        f'https://q.qlogo.cn/headimg_dl?dst_uin={uid}&spec=640&img_type=jpg',
    ]
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'AlyxInteractionRuntime-DeerCheckin/1.0'})
            with urllib.request.urlopen(req, timeout=5) as resp:
                raw = resp.read(1024 * 512)
            if len(raw) < 200:
                continue
            tmp = path.with_suffix('.tmp')
            tmp.write_bytes(raw)
            # Validate as image before accepting.
            with Image.open(tmp) as im:
                im.verify()
            os.replace(tmp, path)
            return path
        except Exception as exc:
            audit('deer_avatar_fetch_failed', user_id=safe_user_id(uid), error=preview_text(str(exc), 180))
            try:
                tmp = path.with_suffix('.tmp')
                if tmp.exists():
                    tmp.unlink()
            except Exception:
                pass
            continue
    return path if path.exists() else None


def _draw_avatar(base: Image.Image, draw: ImageDraw.ImageDraw, user_id: str, name: str, xy: tuple[int, int], size: int) -> None:
    x, y = xy
    fill = (255, 231, 204, 255)
    outline = (235, 184, 145, 255)
    draw.ellipse((x - 3, y - 3, x + size + 3, y + size + 3), fill=(255, 247, 238, 255), outline=outline, width=2)
    avatar_path = _download_avatar(user_id)
    if avatar_path:
        try:
            av = Image.open(avatar_path).convert('RGBA').resize((size, size), Image.LANCZOS)
            mask = Image.new('L', (size, size), 0)
            md = ImageDraw.Draw(mask)
            md.ellipse((0, 0, size - 1, size - 1), fill=255)
            base.paste(av, (x, y), mask)
            return
        except Exception as exc:
            audit('deer_avatar_draw_failed', user_id=safe_user_id(user_id), error=preview_text(str(exc), 180))
    draw.ellipse((x, y, x + size, y + size), fill=fill, outline=outline, width=1)
    label = (str(name or user_id or '?').strip()[:1] or '?').upper()
    f = _font(max(20, size // 2), True)
    try:
        bbox = draw.textbbox((0, 0), label, font=f)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    except Exception:
        tw, th = size // 2, size // 2
    draw.text((x + (size - tw) / 2, y + (size - th) / 2 - 1), label, fill=(126, 76, 48, 255), font=f)


def _paste_asset(base: Image.Image, name: str, box: tuple[int, int, int, int], alpha: int = 255) -> bool:
    path = ASSET_DIR / name
    if not path.exists():
        return False
    try:
        img = Image.open(path).convert('RGBA')
        img.thumbnail((box[2] - box[0], box[3] - box[1]), Image.LANCZOS)
        if alpha < 255:
            a = img.getchannel('A').point(lambda p: int(p * alpha / 255))
            img.putalpha(a)
        x = box[0] + ((box[2] - box[0]) - img.width) // 2
        y = box[1] + ((box[3] - box[1]) - img.height) // 2
        base.alpha_composite(img, (x, y))
        return True
    except Exception:
        return False


def _alyx_meme_paths() -> list[Path]:
    alyx_self_dir = STICKER_DIR / 'alyx_self'
    if not alyx_self_dir.exists():
        return []
    exts = {'.png', '.jpg', '.jpeg', '.webp'}
    return sorted(
        p for p in alyx_self_dir.iterdir()
        if p.is_file() and p.suffix.lower() in exts and p.name.lower().startswith('alyx_')
    )


def _paste_random_alyx_meme_background(base: Image.Image, box: tuple[int, int, int, int], *, alpha: int = 120, radius: int = 34) -> Path | None:
    paths = _alyx_meme_paths()
    if not paths:
        return None
    chosen = random.SystemRandom().choice(paths)
    try:
        img = Image.open(chosen).convert('RGBA')
        target_size = (max(1, box[2] - box[0]), max(1, box[3] - box[1]))
        bg = ImageOps.fit(img, target_size, method=Image.LANCZOS, centering=(0.5, 0.42))
        bg_alpha = bg.getchannel('A').point(lambda p: int(p * alpha / 255))
        mask = Image.new('L', target_size, 0)
        mask_draw = ImageDraw.Draw(mask)
        mask_draw.rounded_rectangle((0, 0, target_size[0] - 1, target_size[1] - 1), radius=radius, fill=255)
        bg.putalpha(Image.composite(bg_alpha, Image.new('L', target_size, 0), mask))
        base.alpha_composite(bg, (box[0], box[1]))
        return chosen
    except Exception as exc:
        audit('deer_alyx_meme_background_failed', path=str(chosen), error=preview_text(str(exc), 180))
        return None


def _render_calendar(group_id: str, user_id: str, user: dict[str, Any], target_month: str | None = None) -> Path:
    now = _now()
    key = target_month or _month_key(now)
    year, month_no = [int(x) for x in key.split('-', 1)]
    days = _signed_days(user, key)
    cal = calendar.Calendar(firstweekday=0)
    weeks = cal.monthdayscalendar(year, month_no)
    while len(weeks) < 6:
        weeks.append([0] * 7)

    IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    out = IMAGE_DIR / f'{group_id}_{user_id}_{key}.png'
    w, h = 960, 720
    img = Image.new('RGBA', (w, h), (250, 242, 232, 255))
    draw = ImageDraw.Draw(img)

    # warm gradient background
    for y in range(h):
        r = int(255 - y * 18 / h)
        g = int(244 - y * 34 / h)
        b = int(226 - y * 42 / h)
        draw.line([(0, y), (w, y)], fill=(r, g, b, 255))
    _paste_asset(img, 'background.png', (0, 0, w, h), alpha=120)

    draw = ImageDraw.Draw(img)

    # Two-layer rounded frame: the Alyx meme background is clipped to the inner rounded card.
    _rounded(draw, (24, 22, 936, 704), 42, (255, 255, 255, 58), (216, 158, 112, 235), 3)
    _rounded(draw, (42, 36, 918, 684), 34, (255, 255, 255, 130), (235, 184, 145, 255), 3)
    alyx_bg = _paste_random_alyx_meme_background(img, (42, 36, 918, 684), alpha=124, radius=34)
    draw = ImageDraw.Draw(img)
    _rounded(draw, (24, 22, 936, 704), 42, None, (216, 158, 112, 235), 3)
    _rounded(draw, (42, 36, 918, 684), 34, None, (235, 184, 145, 255), 3)
    _rounded(draw, (70, 70, 890, 166), 26, (255, 248, 238, 238), None)

    name = str(user.get('name') or user_id)[:24]
    month_total = int(((user.get('months') or {}).get(key) or {}).get('total') or 0)
    total_all = int(user.get('total_all_time') or 0)
    title_font = _font(42, True)
    sub_font = _font(24)
    small_font = _font(19)
    day_font = _font(24, True)
    num_font = _font(30, True)
    tiny_font = _font(16)

    # Header: large avatar aligned with the combined title/subtitle height; text sits to the right.
    _draw_avatar(img, draw, user_id, name, (96, 86), 72)
    draw.text((186, 82), 'HHC猎鹿日历', fill=(105, 64, 42, 255), font=title_font)
    draw.text((188, 130), f'{name} · {year}年{month_no:02d}月', fill=(126, 89, 63, 255), font=sub_font)
    _rounded(draw, (610, 88, 860, 146), 20, (255, 224, 190, 235), None)
    draw.text((634, 104), f'本月 {month_total} 次 · 总计 {total_all} 次', fill=(133, 72, 45, 255), font=small_font)

    grid_y = 204
    cell_w, cell_h = 108, 66
    gap_x, gap_y = 6, 10
    grid_total_w = 7 * cell_w + 6 * gap_x
    grid_x = int((w - grid_total_w) / 2)
    week_names = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']
    for i, label in enumerate(week_names):
        x = grid_x + i * (cell_w + gap_x)
        fill = (180, 90, 72, 255) if i >= 5 else (116, 86, 68, 255)
        bbox = draw.textbbox((0, 0), label, font=day_font)
        tw = bbox[2] - bbox[0]
        draw.text((x + (cell_w - tw) / 2, grid_y - 38), label, fill=fill, font=day_font)

    today_key = _month_key(now)
    today = now.day if key == today_key else -1
    for r, week in enumerate(weeks):
        for c, day in enumerate(week):
            x = grid_x + c * (cell_w + gap_x)
            y = grid_y + r * (cell_h + gap_y)
            if day == 0:
                continue
            is_weekend = c >= 5
            signed = day in days
            is_today = day == today
            fill = (255, 250, 244, 146) if not is_weekend else (255, 244, 233, 138)
            outline = (246, 196, 123, 255) if is_today else (233, 205, 178, 255)
            width = 4 if is_today else 1
            if signed:
                fill = (255, 236, 220, 168)
            _rounded_overlay(img, (x, y, x + cell_w, y + cell_h), 18, fill, outline, width)
            draw = ImageDraw.Draw(img)
            num_fill = (126, 76, 48, 255) if signed else ((152, 105, 82, 255) if day <= now.day or key != today_key else (190, 172, 156, 255))
            draw.text((x + 14, y + 14), str(day), fill=num_fill, font=num_font)
            if signed:
                # Deer stamp: prefer the requested 🦌 mark instead of the old check mark.
                stamp_cx = x + cell_w - 30
                stamp_cy = y + 35
                draw.ellipse((stamp_cx - 25, stamp_cy - 25, stamp_cx + 25, stamp_cy + 25), fill=(210, 92, 62, 232), outline=(255, 235, 210, 255), width=2)
                deer_font = _emoji_font(36)
                try:
                    bbox = draw.textbbox((0, 0), '🦌', font=deer_font, embedded_color=True)
                    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
                    _draw_emoji(draw, (stamp_cx - tw / 2, stamp_cy - th / 2 - 1), '🦌', 36)
                except Exception:
                    _draw_emoji(draw, (x + 56, y + 10), '🦌', 36)
                if days.get(day, 1) > 1:
                    draw.text((x + 76, y + 42), f'x{days[day]}', fill=(144, 62, 47, 255), font=tiny_font)

    _rounded(draw, (82, 642, 878, 672), 14, (255, 244, 230, 230), None)
    tip = _stable_tip(ALYX_SIGNED_TIPS if today in days else ALYX_UNSIGNED_TIPS, user_id=user_id, month_key=key, signed_count=month_total)
    draw.text((110, 647), tip, fill=(132, 82, 56, 255), font=small_font)

    _draw_emoji(draw, (786, 520), '🌲', 116)
    _draw_emoji(draw, (812, 580), '🦌', 68)

    img.convert('RGB').save(out, 'PNG', optimize=True)
    audit('deer_calendar_render_success', group_id=safe_group_id(group_id), user_id=safe_user_id(user_id), path=str(out), month=key, alyx_background=str(alyx_bg) if alyx_bg else '', decoration_source='emoji')
    return out


def _mention(user_id: str, fallback: str = '') -> str:
    uid = str(user_id or '').strip()
    return f'@{uid}' if uid else (str(fallback or '').strip() or '你')


def _build_duplicate_deer_niuniu_text(
    group_id: str,
    target_id: str,
    name: str,
    *,
    actor_id: str = '',
    actor_name: str = '',
    target_prefix: str = '',
) -> str:
    if str(group_id or '').strip() != GLOBAL_PRIVATE_SCOPE_ID and not is_feature_enabled(group_id, 'niuniu_duel'):
        return ''
    try:
        from plugins.niuniu.runtime import build_deer_checkin_niuniu_text
        text = build_deer_checkin_niuniu_text(
            group_id,
            target_id,
            name,
            actor_id=actor_id,
            actor_name=actor_name,
            subject_prefix=target_prefix,
        )
        audit('deer_duplicate_niuniu_exercise_success', group_id=safe_group_id(group_id), target_id=safe_user_id(target_id))
        return text
    except Exception as exc:
        audit('deer_duplicate_niuniu_exercise_failed', group_id=safe_group_id(group_id), target_id=safe_user_id(target_id), reason=type(exc).__name__)
        return '【牛牛锻炼】暂时失败，已记录待查。'


def _sign(group_id: str, actor_id: str, actor_name: str, target_id: str, target_name: str, *, is_help: bool, economy_enabled: bool = True) -> str:
    today = _now().day
    month_key = _month_key()
    day_key = str(today)
    duplicate_prefix = ''
    niuniu_name = target_name if is_help else actor_name
    with _StateLock():
        data = _load_unlocked()
        actor = _user(data, actor_id, actor_name)
        target = _user(data, target_id, target_name)
        if is_help and not bool(target.get('allow_help', True)):
            return f'{_mention(target_id, target.get("name") or target_id)} 戴着锁，不让别人帮鹿喵。'
        if is_help:
            help_key = f'{month_key}-{today:02d}'
            help_given = actor.setdefault('help_given', {})
            if int(help_given.get(help_key) or 0) >= MAX_HELP_CHECKIN_PER_DAY:
                return f'{_mention(actor_id, actor_name)} 你今天帮别人鹿的次数已经到上限 {MAX_HELP_CHECKIN_PER_DAY} 次了喵。'
        month = _month(target, month_key)
        days = month.setdefault('days', {})
        rec = days.get(day_key)
        if isinstance(rec, dict) and int(rec.get('count') or 0) >= MAX_SELF_CHECKIN_PER_DAY:
            prefix = _mention(target_id, target_name) if is_help else _mention(actor_id, actor_name)
            who = 'TA今天' if is_help else '你今天'
            duplicate_prefix = f'{prefix} {who}已经鹿过了喵。'
        else:
            if not isinstance(rec, dict):
                rec = {'count': 0, 'by': [], 'updated_at': _iso()}
            rec['count'] = int(rec.get('count') or 0) + 1
            by = rec.setdefault('by', [])
            if actor_id not in by:
                by.append(actor_id)
            rec['updated_at'] = _iso()
            days[day_key] = rec
            if is_help:
                help_key = f'{month_key}-{today:02d}'
                actor.setdefault('help_given', {})[help_key] = int(actor.get('help_given', {}).get(help_key) or 0) + 1
            _recount_user(target)
            if actor_id != target_id:
                _recount_user(actor)
            today_date = _now().date()
            streak = _current_streak_days(target, today_date)
            checkin_order = _daily_checkin_order(data, month_key, day_key)
            merit_date_key = today_date.isoformat()
            merit_already_granted = bool(target.setdefault('merit_granted', {}).get(merit_date_key))
            monthly_full_attendance_already_granted = bool(
                target.setdefault('monthly_full_attendance_granted', {}).get(month_key)
            )
            monthly_full_attendance_due = (
                _has_month_full_attendance(target, month_key)
                and not monthly_full_attendance_already_granted
            )
            _save_unlocked(data)
    if duplicate_prefix:
        target_prefix = _mention(target_id, target_name) if is_help else ''
        niuniu_text = _build_duplicate_deer_niuniu_text(
            group_id,
            target_id,
            niuniu_name,
            actor_id=actor_id,
            actor_name=actor_name,
            target_prefix=target_prefix,
        )
        if niuniu_text:
            return niuniu_text
        return duplicate_prefix
    audit('deer_checkin_success', group_id=safe_group_id(group_id), actor_id=safe_user_id(actor_id), target_id=safe_user_id(target_id), is_help=bool(is_help))
    if not economy_enabled:
        tips = '发送[看鹿][鹿榜]查看签到日历和排行'
        if is_help:
            return f'{_mention(target_id, target_name)} 今日第{checkin_order}个鹿管签到喵。已帮你鹿了一下。连续 {streak} 天。\n{tips}'
        return f'{_mention(actor_id, actor_name)} 今日第{checkin_order}个鹿管签到喵。连续 {streak} 天。\n{tips}'
    try:
        monthly_full_attendance_asset_granted = _asset_has_deer_monthly_full_attendance_grant(target_id, month_key) if monthly_full_attendance_due else False
        already_granted = merit_already_granted or _asset_has_deer_merit_grant(target_id, merit_date_key)
    except Exception as exc:
        audit('deer_merit_verification_failed', group_id=safe_group_id(group_id), target_id=safe_user_id(target_id), reason=type(exc).__name__)
        tips = '功勋核验暂不可用，本次未发放。\n发送[看鹿][鹿榜]查看签到日历和排行'
        if is_help:
            return f'{_mention(target_id, target_name)} 今日第{checkin_order}个鹿管签到喵。已帮你鹿了一下。连续 {streak} 天。\n{tips}'
        return f'{_mention(actor_id, actor_name)} 今日第{checkin_order}个鹿管签到喵。连续 {streak} 天。\n{tips}'
    monthly_full_attendance_pending = monthly_full_attendance_due and not monthly_full_attendance_asset_granted
    if already_granted:
        _mark_deer_merit_granted(
            target_id,
            target_name,
            merit_date_key,
            monthly_full_attendance_key=month_key if monthly_full_attendance_asset_granted else '',
        )
        merit_text = '今日鹿管功勋已发放过，本次不重复发放。'
    else:
        try:
            merit_amount, monthly_bonus, merit_available = _grant_deer_merit(
                target_id,
                streak,
                monthly_full_attendance=monthly_full_attendance_pending,
            )
            _mark_deer_merit_granted(
                target_id,
                target_name,
                merit_date_key,
                monthly_full_attendance_key=month_key if monthly_full_attendance_pending else '',
            )
            merit_text = f'功勋 +{merit_amount}'
            if monthly_bonus:
                merit_text += f'，每月全勤 +{monthly_bonus}'
            merit_text += f'，当前可用 {merit_available}。'
        except (MeritError, EconomyError) as exc:
            audit('deer_merit_grant_failed', group_id=safe_group_id(group_id), target_id=safe_user_id(target_id), reason=type(exc).__name__)
            merit_text = '功勋发放暂时失败，已记录待查。'
    tips = '发送[看鹿][鹿榜]查看签到日历和排行'
    if is_help:
        base = f'{_mention(target_id, target_name)} 今日第{checkin_order}个鹿管签到喵。已帮你鹿了一下。连续 {streak} 天，{merit_text}\n{tips}'
        return base
    base = f'{_mention(actor_id, actor_name)} 今日第{checkin_order}个鹿管签到喵。连续 {streak} 天，{merit_text}\n{tips}'
    return base


def _makeup(group_id: str, user_id: str, name: str, day: int, *, economy_enabled: bool = True) -> str:
    now = _now()
    if day < 1 or day > calendar.monthrange(now.year, now.month)[1]:
        return '日期不对喵，请输入本月 1 到月底之间的数字。'
    if day > now.day:
        return '未来的日子还不能补鹿喵。'
    month_key = _month_key(now)
    with _StateLock():
        data = _load_unlocked()
        user = _user(data, user_id, name)
        month = _month(user, month_key)
        days = month.setdefault('days', {})
        key = str(day)
        if key in days:
            return f'{day} 号已经鹿过了，不用补喵。'
        if economy_enabled:
            try:
                fund_receive_user(user_id, MAKEUP_MERIT_COST, f'鹿管补签：{month_key}-{day:02d}', operator_user_id=user_id, tx_type='deer_makeup')
            except EconomyError as exc:
                audit('deer_makeup_merit_deduct_failed', group_id=safe_group_id(group_id), user_id=safe_user_id(user_id), day=int(day), reason=preview_text(str(exc), 120))
                return append_merit_balance_hint(f'补鹿需要 {MAKEUP_MERIT_COST} 功勋，余额不足或扣除失败喵。')
        days[key] = {'count': 1, 'by': [user_id], 'updated_at': _iso()}
        _recount_user(user)
        _save_unlocked(data)
    audit('deer_makeup_success', group_id=safe_group_id(group_id), user_id=safe_user_id(user_id), day=int(day), merit_cost=MAKEUP_MERIT_COST if economy_enabled else 0)
    if not economy_enabled:
        return f'补鹿成功：已补 {month_key}-{day:02d}喵。'
    return f'补鹿成功：已补 {month_key}-{day:02d}，消耗 {MAKEUP_MERIT_COST} 功勋喵。'


def _cancel(group_id: str, user_id: str, name: str, day: int) -> str:
    now = _now()
    if day < 1 or day > calendar.monthrange(now.year, now.month)[1]:
        return f'{_mention(user_id, name)} 日期不对喵，请输入本月 1 到月底之间的数字。'
    if day > now.day:
        return f'{_mention(user_id, name)} 未来的日子还没鹿，不能戒喵。'
    month_key = _month_key(now)
    with _StateLock():
        data = _load_unlocked()
        user = _user(data, user_id, name)
        cancel_key = now.strftime('%Y-%m-%d')
        cancel_used = user.setdefault('cancel_used', {})
        if int(cancel_used.get(cancel_key) or 0) >= MAX_CANCEL_PER_DAY:
            return f'{_mention(user_id, name)} 你今天已经寸止过一次了，明天再说喵。'
        month = _month(user, month_key)
        days = month.setdefault('days', {})
        key = str(day)
        if key not in days:
            return f'{_mention(user_id, name)} {day} 号本来就没鹿过喵。'
        del days[key]
        cancel_used[cancel_key] = int(cancel_used.get(cancel_key) or 0) + 1
        _recount_user(user)
        _save_unlocked(data)
    audit('deer_cancel_success', group_id=safe_group_id(group_id), user_id=safe_user_id(user_id), day=int(day), cancel_key=cancel_key)
    return f'{_mention(user_id, name)} 已戒掉 {month_key}-{day:02d} 这次鹿喵。'


def _set_help_lock(group_id: str, user_id: str, name: str, *, allow_help: bool) -> str:
    with _StateLock():
        data = _load_unlocked()
        user = _user(data, user_id, name)
        user['allow_help'] = bool(allow_help)
        _save_unlocked(data)
    audit('deer_help_lock_changed', group_id=safe_group_id(group_id), user_id=safe_user_id(user_id), allow_help=bool(allow_help))
    if allow_help:
        return f'{_mention(user_id, name)} 已解锁，别人可以帮你鹿了喵。'
    return f'{_mention(user_id, name)} 已上锁，别人暂时不能帮你鹿了喵。'


def _help_text() -> str:
    return '\n'.join([
        '【鹿管签到｜新手教学】',
        '',
        '怎么开始',
        '1. 发送“签到”、“鹿”或“🦌”完成今日签到。',
        '2. 发送“看鹿”查看自己的签到日历。',
        '3. 发送“鹿榜”查看总次数排行榜。',
        '',
        '常用指令',
        '• 签到 / 鹿 / 🦌 / 鹿管：今日签到；重复鹿触发牛牛锻炼',
        '• 鹿 @用户 / 帮鹿 @用户：帮别人签到',
        '• 看鹿 / 看鹿 @用户：查看自己或他人的日历',
        '• 鹿榜：查看总次数排行榜',
        '• 本月鹿榜：查看本月排行榜',
        '• 补鹿 15：补本月某天',
        '• 戒鹿 15 / 寸止 15：取消本月某天，每天最多一次',
        '• 鹿锁 / 鹿解锁：禁止或允许别人帮你鹿',
        '',
        '示例',
        '• 鹿',
        '• 看鹿',
        '• 补鹿 15',
        '• 鹿 @张三',
    ])


def _rank(group_id: str, *, scope: str = 'all_time') -> str:
    month_key = _month_key()
    with _StateLock():
        data = _load_unlocked()
        users = (_users(data) or {}).items()
        rows = []
        for uid, user in users:
            if scope == 'month':
                month = ((user or {}).get('months') or {}).get(month_key) or {}
                total = int(month.get('total') or 0)
            else:
                total = int((user or {}).get('total_all_time') or 0)
            if total > 0:
                rows.append((total, str((user or {}).get('name') or uid), str(uid)))
    rows.sort(key=lambda x: (-x[0], x[1]))
    if not rows:
        return '本月还没人鹿过喵。' if scope == 'month' else '还没人鹿过喵。'
    title = f'鹿管本月排行榜 · {month_key}' if scope == 'month' else '鹿管总排行榜'
    lines = [title]
    medals = ['🥇', '🥈', '🥉']
    for i, (total, name, _uid) in enumerate(rows[:LEADERBOARD_LIMIT], 1):
        prefix = medals[i - 1] if i <= 3 else f'{i}.'
        lines.append(f'{prefix} {name}：{total} 次')
    return '\n'.join(lines)


def _calendar_makeup_hint() -> str:
    return f'【补鹿】消耗{MAKEUP_MERIT_COST}功勋补签，指令[补鹿 15]'


def _calendar_message_segments(target_id: str, target_name: str, image_path: str) -> list[dict[str, Any]]:
    name = str(target_name or target_id or '').strip() or str(target_id or '')
    return [
        {'type': 'at', 'data': {'qq': str(target_id or '')}},
        {'type': 'text', 'data': {'text': f' {name} 的鹿管日历喵：\n'}},
        {'type': 'image', 'data': {'file': str(image_path or '')}},
        {'type': 'text', 'data': {'text': f'\n{_calendar_makeup_hint()}'}},
    ]


def _calendar(group_id: str, target_id: str, target_name: str, *, dry_run: bool, private: bool = False) -> dict[str, Any]:
    with _StateLock():
        data = _load_unlocked()
        user = _user(data, target_id, target_name)
        _recount_user(user)
        _save_unlocked(data)
        # copy through JSON to detach from locked state before rendering
        user_copy = json.loads(json.dumps(user, ensure_ascii=False))
    audit('deer_calendar_render_started', group_id=safe_group_id(group_id), user_id=safe_user_id(target_id))
    path = _render_calendar(group_id, target_id, user_copy)
    if dry_run:
        return {'handled': True, 'reply': f'[dry_run] 已生成鹿管日历：{path}\n{_calendar_makeup_hint()}'}
    if private:
        return {'handled': True, 'reply': f'鹿管日历喵。\nMEDIA:{path}\n{_calendar_makeup_hint()}'}
    segments = _calendar_message_segments(target_id, str(user_copy.get('name') or target_name or target_id), str(path))
    res = send_group_segments(group_id, segments, source='deer_checkin')
    audit('deer_calendar_send_result', group_id=safe_group_id(group_id), user_id=safe_user_id(target_id), success=bool(res.get('success')), result=preview_text(str(res), 300))
    if not res.get('success'):
        return {'handled': True, 'action': 'image_send_failed'}
    return {'handled': True, 'action': 'image_sent'}


def try_handle(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    ctx = context or {}
    scene = str(ctx.get('scene') or '').strip()
    if scene not in {'group', 'private'}:
        return None
    text = str(content or '').strip()
    parsed = _parse(text, ctx)
    if not parsed:
        return None

    group_id = str(ctx.get('group_id') or '').strip()
    user_id = str(ctx.get('user_id') or '').strip()
    is_private = scene == 'private'
    if is_private:
        group_id = GLOBAL_PRIVATE_SCOPE_ID
    elif not group_id or not is_feature_enabled(group_id, FEATURE_NAME):
        return None
    if not user_id:
        return {'handled': True, 'reply': '群或用户信息不完整，鹿不了喵。'}
    actor_name = _display_name(ctx, user_id)
    mentions = parsed.get('mentions') or []
    dry_run = bool(ctx.get('dry_run'))
    audit('deer_checkin_requested', group_id=safe_group_id(group_id), user_id=safe_user_id(user_id), kind=str(parsed.get('kind') or ''), content=preview_text(text, 120))

    kind = parsed['kind']
    if '_deer_economy_enabled' in ctx and ctx['_deer_economy_enabled'] is None and kind in {'sign', 'help_sign', 'makeup'}:
        return {'handled': True, 'reply': '经济服务暂不可用，请稍后再试喵。'}
    economy_enabled = ctx.get('_deer_economy_enabled') is True
    if kind in {'help_sign', 'calendar'}:
        if len(mentions) > 1:
            return {'handled': True, 'reply': '一次只能指定一个人喵。'}
    if kind == 'help':
        return {'handled': True, 'reply': _help_text()}
    if kind == 'help_sign':
        gate = _require_wotb_binding(group_id, user_id, context=ctx, content=text)
        if gate:
            return gate
        if not mentions:
            return {'handled': True, 'reply': '要帮谁鹿？请 @一个成员喵。'}
        target = mentions[0]
        if target['user_id'] == user_id:
            return {'handled': True, 'reply': _sign(group_id, user_id, actor_name, user_id, actor_name, is_help=False, economy_enabled=economy_enabled)}
        target_gate = _require_wotb_binding(group_id, target['user_id'], context=ctx, content=text, target_label='对方')
        if target_gate:
            return target_gate
        return {
            'handled': True,
            'reply': _sign(group_id, user_id, actor_name, target['user_id'], target.get('name') or target['user_id'], is_help=True, economy_enabled=economy_enabled),
            'reply_delivery': {'suppress_quote': True},
        }
    if kind == 'sign':
        gate = _require_wotb_binding(group_id, user_id, context=ctx, content=text)
        if gate:
            return gate
        return {'handled': True, 'reply': _sign(group_id, user_id, actor_name, user_id, actor_name, is_help=False, economy_enabled=economy_enabled)}
    if kind == 'calendar':
        target_id = user_id
        target_name = actor_name
        if mentions:
            target_id = mentions[0]['user_id']
            target_name = mentions[0].get('name') or target_id
        return _calendar(group_id, target_id, target_name, dry_run=dry_run, private=is_private)
    if kind == 'rank':
        return {'handled': True, 'reply': _rank(group_id)}
    if kind == 'month_rank':
        return {'handled': True, 'reply': _rank(group_id, scope='month')}
    if kind == 'makeup':
        gate = _require_wotb_binding(group_id, user_id, context=ctx, content=text)
        if gate:
            return gate
        if mentions:
            return {'handled': True, 'reply': '第一版只允许给自己补鹿，不支持帮别人补签喵。'}
        return {'handled': True, 'reply': _makeup(group_id, user_id, actor_name, int(parsed.get('day') or 0), economy_enabled=economy_enabled)}
    if kind == 'cancel':
        gate = _require_wotb_binding(group_id, user_id, context=ctx, content=text)
        if gate:
            return gate
        if mentions:
            return {'handled': True, 'reply': '只能戒自己的鹿，不支持帮别人寸止喵。'}
        return {'handled': True, 'reply': _cancel(group_id, user_id, actor_name, int(parsed.get('day') or 0))}
    if kind == 'lock':
        gate = _require_wotb_binding(group_id, user_id, context=ctx, content=text)
        if gate:
            return gate
        if mentions:
            return {'handled': True, 'reply': '鹿锁只能给自己开关喵。'}
        return {'handled': True, 'reply': _set_help_lock(group_id, user_id, actor_name, allow_help=False)}
    if kind == 'unlock':
        gate = _require_wotb_binding(group_id, user_id, context=ctx, content=text)
        if gate:
            return gate
        if mentions:
            return {'handled': True, 'reply': '鹿锁只能给自己开关喵。'}
        return {'handled': True, 'reply': _set_help_lock(group_id, user_id, actor_name, allow_help=True)}
    return None
