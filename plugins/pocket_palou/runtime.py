from __future__ import annotations

import fcntl
import hashlib
import json
import os
import random
import re
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from alyx_plugin_sdk import FrameworkBridge

from plugins.economy.asset_market import PALOU_ITEM_PRICES
from alyx_interaction_runtime.app.audit_logger import audit, preview_text, safe_group_id, safe_user_id
from alyx_interaction_runtime.app.group_registry import get_groups_for_feature, is_feature_enabled
from plugins.economy.state.merit_economy import EconomyError
from alyx_interaction_runtime.app.snowluma_account_runtime import bot_user_ids, is_bot_user_id
from alyx_interaction_runtime.app.snowluma_client import get_snowluma_client
from alyx_interaction_runtime.app.time_service import beijing_now
from alyx_interaction_runtime.app.config_service import get_state_root
from plugins.economy.state.user_warehouse import WarehouseError, apply_changes as warehouse_apply_changes, item_count as warehouse_item_count
from plugins.niuniu import runtime as niuniu_duel
from plugins.farm.render import _download_avatar as download_avatar_icon, _font as load_farm_cjk_font, render_farm_inventory_template

BOT_QQ_IDS = {'2267236706'}  # Legacy public constant; runtime checks use is_bot_user_id().

_FRAMEWORK_BRIDGE: FrameworkBridge | None = None
_ECONOMY_SERVICE: Any | None = None
_PROFILE_SERVICE: Any | None = None


def configure_profile_service(service: Any | None) -> None:
    global _PROFILE_SERVICE
    _PROFILE_SERVICE = service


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


def configure_framework_bridge(bridge: FrameworkBridge | None) -> None:
    global _FRAMEWORK_BRIDGE
    _FRAMEWORK_BRIDGE = bridge


def _framework_bridge() -> FrameworkBridge:
    if _FRAMEWORK_BRIDGE is None:
        raise RuntimeError('pocket palou framework bridge is not configured')
    return _FRAMEWORK_BRIDGE


def send_group_text(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _framework_bridge().send_group_text(*args, **kwargs)

try:
    from PIL import Image, ImageDraw, ImageFont
except Exception:  # pragma: no cover - runtime fallback when Pillow is unavailable.
    Image = ImageDraw = ImageFont = None  # type: ignore[assignment]

SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'alyx_interaction_runtime'
STATE_DIR = get_state_root() / 'plugins' / 'pocket_palou'
STATE_PATH = STATE_DIR / 'pocket_palou.json'
LOCK_PATH = STATE_DIR / 'pocket_palou.lock'
ASSET_ICON_DIR = SERVICE_ROOT / 'assets' / 'farm' / 'asset_items'
ASSET_ICON_MANIFEST_PATH = ASSET_ICON_DIR / 'manifest.json'
PALOU_AVATAR_ICON_DIR = STATE_DIR / 'pocket_palou_avatar_icons'
GYM_ASSET_DIR = SERVICE_ROOT / 'assets' / 'pocket_palou'
GYM_LEADER_ASSET_DIR = GYM_ASSET_DIR / 'gym_leaders'
GYM_BADGE_ASSET_DIR = GYM_ASSET_DIR / 'gym_badges'


def configure_state_dir(state_dir: str | Path | None) -> None:
    """Bind all mutable pocket-palou state to the plugin-owned runtime directory."""
    global STATE_DIR, STATE_PATH, LOCK_PATH, PALOU_AVATAR_ICON_DIR
    root = Path(state_dir) if state_dir else get_state_root() / 'plugins' / 'pocket_palou'
    if not root.is_absolute():
        root = SERVICE_ROOT.parent / root
    STATE_DIR = root.resolve()
    STATE_PATH = STATE_DIR / 'pocket_palou.json'
    LOCK_PATH = STATE_DIR / 'pocket_palou.lock'
    PALOU_AVATAR_ICON_DIR = STATE_DIR / 'pocket_palou_avatar_icons'

FEATURE_NAME = 'pocket_palou'
GLOBAL_GROUP_ID = '__global__'
MASTER_USER_IDS: set[str] = set()
MAX_LEVEL = 50
NO_ESCAPE_HOURS = 24
ESCAPE_COOLDOWN_HOURS = 24
DEFENSE_HOURS = 24
WORK_HOURS = 1
LEGENDARY_ANNOUNCEMENT_COOLDOWN_HOURS = 24
LEGENDARY_ANNOUNCEMENT_HOUR_BEIJING = 0
LIVE_IDENTITY_CACHE_TTL_SECONDS = 300
MAX_OWNED_PALOUS = 3
INITIAL_PALOU_COINS = 100
PALOU_COIN_PER_MERIT = 10
WITHDRAW_PALOU_COIN_PER_MERIT = 100
DAILY_WITHDRAW_MERIT_CAP = 5
DUEL_PALOU_COIN_REWARD = 10
DAILY_DUEL_PALOU_COIN_NET_MAX = 50
DAILY_DUEL_PALOU_COIN_NET_MIN = -50
DUEL_WIN_RATE_MIN = 5
DUEL_WIN_RATE_MAX = 90
DAILY_GYM_CHALLENGE_CAP = 3
DAILY_WORK_CAP = 3
PALOU_TYPES: dict[str, dict[str, str]] = {
    'niuma': {'name': '牛马系', 'beats': 'mowan'},
    'mowan': {'name': '魔丸系', 'beats': 'maodie'},
    'maodie': {'name': '耄耋系', 'beats': 'niuma'},
}
PALOU_TYPE_ORDER = ('niuma', 'mowan', 'maodie')

BALLS: dict[str, dict[str, Any]] = {
    'normal': {'name': '帕佬球', 'capture': 40, 'escape': 30, 'item_id': 'palou:ball:normal'},
    'advanced': {'name': '高级帕佬球', 'capture': 60, 'escape': 20, 'item_id': 'palou:ball:advanced'},
    'super': {'name': '超级帕佬球', 'capture': 80, 'escape': 10, 'item_id': 'palou:ball:super'},
    'master': {'name': '大师帕佬球', 'capture': 100, 'escape': 0, 'item_id': 'palou:ball:master'},
}
_LIVE_IDENTITY_CACHE_LOCK = threading.RLock()
_GROUP_MEMBER_IDENTITY_CACHE: dict[str, tuple[float, dict[str, dict[str, Any]]]] = {}
_STRANGER_IDENTITY_CACHE: dict[str, tuple[float, str]] = {}


BALL_ORDER = ('normal', 'advanced', 'super', 'master')
BALL_ALIASES = {
    '帕佬球': 'normal',
    '帕鲁球': 'normal',
    '普通帕佬球': 'normal',
    '普通帕鲁球': 'normal',
    '高级帕佬球': 'advanced',
    '高级帕鲁球': 'advanced',
    '超级帕佬球': 'super',
    '超级帕鲁球': 'super',
    '大师帕佬球': 'master',
    '大师帕鲁球': 'master',
    '大师球': 'master',
}
STARTER_ITEMS = {'palou:ball:normal': 3}

ATTRIBUTE_SKILLS: dict[str, dict[int, tuple[str, str, str]]] = {
    'niuma': {
        30: ('工位撞击', '早八突刺', '外卖回旋'),
        40: ('地铁冲锋', '咖啡拳击', '卡点突袭'),
        50: ('周报拍击', '摸鱼反打', '会议连斩'),
        60: ('加班重拳', 'KPI飞踢', '需求乱斩'),
        80: ('通勤暴走', '老板压掌', '日报重锤'),
        90: ('绩效锁喉', '工牌切割', '预算蒸发斩'),
        100: ('需求风暴', '团建重压', '排期爆破'),
        120: ('版本回滚斩', '凌晨上线炮', '背锅护盾撞'),
        150: ('大饼陨石', '裁员警报拳', 'PPT终结光线'),
        200: ('牛马解放', '老板破防波', '工位核爆射线'),
    },
    'mowan': {
        30: ('奶瓶撞击', '作业突刺', '糖丸飞弹'),
        40: ('蹦床冲锋', '哭闹拳击', '贴纸回旋'),
        50: ('积木拍击', '橡皮反打', '童谣连斩'),
        60: ('饭勺重拳', '水枪飞踢', '作业乱斩'),
        80: ('滑梯暴走', '糖霜压掌', '午睡重锤'),
        90: ('玩具锁喉', '蜡笔切割', '饼干蒸发斩'),
        100: ('哭包风暴', '积木重压', '书包爆破'),
        120: ('奶嘴回滚斩', '夜醒上线炮', '尿布护盾撞'),
        150: ('糖果陨石', '家长会警报拳', '动画片终结光线'),
        200: ('魔丸解放', '班主任破防波', '婴儿车核爆射线'),
    },
    'maodie': {
        30: ('拐杖撞击', '晨练突刺', '蒲扇回旋'),
        40: ('广场冲锋', '保温杯拳击', '早市突袭'),
        50: ('药盒拍击', '太极反打', '评书连斩'),
        60: ('血压重拳', '健步飞踢', '退休乱斩'),
        80: ('公交暴走', '老花压掌', '养生重锤'),
        90: ('拐杖锁喉', '棋盘切割', '降压蒸发斩'),
        100: ('唠叨风暴', '广场舞重压', '保健品爆破'),
        120: ('医保回滚斩', '凌晨早市炮', '棉袄护盾撞'),
        150: ('寿桃陨石', '体检警报拳', '夕阳红终结光线'),
        200: ('耄耋解放', '小区破防波', '拐杖核爆射线'),
    },
}
AUTO_SKILL_LEVELS = {0: 30, 10: 50, 20: 80, 30: 100, 40: 150}
TM_UNLOCKS = {40: 0, 60: 10, 90: 20, 120: 30, 200: 40}
TM_ITEM_IDS = {
    ('niuma', power): f'palou:tm:{power}' for power in TM_UNLOCKS
} | {
    (slug, power): f'palou:tm:{slug}:{power}'
    for slug in ('mowan', 'maodie')
    for power in TM_UNLOCKS
}
USABLE_ITEM_ALIASES = {
    '初级经验秘药': 'palou:item:level_elixir',
    '经验秘药': 'palou:item:level_elixir',
    '初级经验提升秘药': 'palou:item:level_elixir',
    '经验提升秘药': 'palou:item:level_elixir',
    '初级秘药': 'palou:item:level_elixir',
    '秘药': 'palou:item:level_elixir',
    '赎身契': 'palou:item:release_contract',
    '防御立场': 'palou:item:defense_stance',
}

HELP_COMMANDS = {'帕佬帮助', '口袋帕佬帮助', '帕鲁帮助'}
STATUS_COMMANDS = {'我的帕佬', '帕佬状态', '口袋帕佬'}
SHOP_COMMANDS = {'帕佬商店', '口袋帕佬商店'}
GYM_LIST_COMMANDS = {'道馆列表', '帕佬道馆列表', '口袋帕佬道馆列表'}
ESCAPE_COMMANDS = {'逃跑', '帕佬逃跑'}
LEGENDARY_COMMANDS = {'神兽帕佬', '神兽帕佬榜'}
RECHARGE_PREFIXES = ('帕佬币充值', '充值帕佬币')
WITHDRAW_PREFIXES = ('帕佬币提现', '提现帕佬币')
CAPTURE_PREFIXES = ('捕捉', '收服')
DUEL_PREFIXES = ('帕佬对决', '口袋帕佬对决', '对决')
WORK_PREFIXES = ('打工', '帕佬打工')
ALL_WORK_COMMANDS = {'全体出动', '帕佬全体出动'}
LEARN_PREFIXES = ('学习',)
BATTLE_PREFIXES = ('出战', '帕佬出战')
RELEASE_PREFIXES = ('放生', '释放')
GYM_PREFIXES = ('挑战道馆', '道馆挑战', '挑战')
GYM_CONFIRM_COMMANDS = {'确认', '确认挑战', '开打', '进入战斗'}

GYMS: tuple[dict[str, Any], ...] = (
    {
        'id': 'mowan_1',
        'badge': '奶嘴魔丸徽章',
        'name': '魔丸幼稚园道馆',
        'aliases': ('1', '第一', '魔丸', '魔丸道馆', '幼稚园'),
        'types': ('mowan',),
        'trainer_level': 10,
        'leader_level': 12,
        'leader': '糖丸园长',
        'line': '小朋友，先把奶瓶放下，再来接我的糖丸终结光线。',
    },
    {
        'id': 'niuma_2',
        'badge': '工牌牛马徽章',
        'name': '牛马写字楼道馆',
        'aliases': ('2', '第二', '牛马', '牛马道馆', '写字楼'),
        'types': ('niuma',),
        'trainer_level': 20,
        'leader_level': 22,
        'leader': '绩效总监',
        'line': '进了我的写字楼，就别想准点下班。确认开打，我给你排期爆破。',
    },
    {
        'id': 'maodie_3',
        'badge': '蒲扇耄耋徽章',
        'name': '耄耋夕阳红道馆',
        'aliases': ('3', '第三', '耄耋', '耄耋道馆', '夕阳红'),
        'types': ('maodie',),
        'trainer_level': 30,
        'leader_level': 32,
        'leader': '广场舞宗师',
        'line': '年轻人，听完这段养生重锤，再决定要不要确认。',
    },
    {
        'id': 'mowan_niuma_4',
        'badge': '奶瓶工牌徽章',
        'name': '魔丸牛马托管道馆',
        'aliases': ('4', '第四', '魔丸牛马', '托管'),
        'types': ('mowan', 'niuma'),
        'trainer_level': 40,
        'leader_level': 42,
        'leader': '早教主管',
        'line': '这里一边哄娃一边赶需求，确认后别哭。',
    },
    {
        'id': 'niuma_maodie_5',
        'badge': '工牌蒲扇徽章',
        'name': '牛马耄耋交接班道馆',
        'aliases': ('5', '第五', '牛马耄耋', '交接班'),
        'types': ('niuma', 'maodie'),
        'trainer_level': 40,
        'leader_level': 42,
        'leader': '退休返聘王',
        'line': '我年轻时也加班，现在轮到你接班。确认吧。',
    },
    {
        'id': 'maodie_mowan_6',
        'badge': '隔代魔丸徽章',
        'name': '耄耋魔丸隔代亲道馆',
        'aliases': ('6', '第六', '耄耋魔丸', '隔代亲'),
        'types': ('maodie', 'mowan'),
        'trainer_level': 40,
        'leader_level': 42,
        'leader': '带娃太上皇',
        'line': '一手蒲扇一手奶瓶，确认开打就别想全身而退。',
    },
)

GYM_TRAINER_PALOU_NAMES: dict[str, tuple[str, ...]] = {
    'mowan': ('奶嘴突击魔丸', '作业冲锋魔丸', '蹦床小霸王'),
    'niuma': ('工位冲锋牛马', '地铁突击牛马', '工牌重拳牛马'),
    'maodie': ('蒲扇突击耄耋', '晨练撞击耄耋', '保温杯重拳耄耋'),
}

GYM_LEADER_PALOU_NAMES: dict[str, tuple[str, ...]] = {
    'mowan_1': ('糖丸园长的奶嘴霸王',),
    'niuma_2': ('绩效总监的工牌终结兽',),
    'maodie_3': ('广场舞宗师的蒲扇太极王',),
    'mowan_niuma_4': ('早教主管的托管魔丸王', '早教主管的加班牛马兽'),
    'niuma_maodie_5': ('退休返聘王的交接牛马', '退休返聘王的晨练耄耋'),
    'maodie_mowan_6': ('带娃太上皇的蒲扇耄耋', '带娃太上皇的奶瓶魔丸'),
}

GYM_TRAINER_TM_POWER = 60
GYM_LEADER_TM_POWER = 120


def _now() -> datetime:
    return beijing_now()


def _iso(dt: datetime | None = None) -> str:
    return (dt or _now()).isoformat(timespec='seconds')


def _parse_iso(value: Any) -> datetime | None:
    raw = str(value or '').strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except Exception:
        return None


def _empty_state() -> dict[str, Any]:
    return {'version': 1, 'users': {}, 'groups': {}}


def _load_unlocked() -> dict[str, Any]:
    try:
        if not STATE_PATH.exists():
            return _empty_state()
        data = json.loads(STATE_PATH.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            return _empty_state()
        data.setdefault('version', 1)
        data.setdefault('users', {})
        data.setdefault('groups', {})
        _repair_bugged_self_tm_learns(data)
        _repair_skill_names_for_current_type(data)
        return data
    except Exception as exc:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        corrupt = STATE_PATH.with_name(f'pocket_palou.json.corrupt.{int(_now().timestamp())}')
        try:
            if STATE_PATH.exists():
                STATE_PATH.replace(corrupt)
        except Exception:
            pass
        audit('pocket_palou_state_corrupt_recovered', reason=type(exc).__name__, corrupt_path=str(corrupt))
        return _empty_state()


def _save_unlocked(data: dict[str, Any]) -> None:
    state_parent = STATE_PATH.parent
    state_parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix='pocket_palou.', suffix='.tmp', dir=str(state_parent))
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


def _compact_text(text: str) -> str:
    return re.sub(r'\s+', '', str(text or '').strip())


def _strip_bot_at(text: str, ctx: dict[str, Any]) -> str:
    result = str(text or '').strip()
    for seg in ctx.get('message_segments', []) or []:
        if not isinstance(seg, dict) or seg.get('type') != 'at':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        qq = str(data.get('qq') or '').strip()
        if is_bot_user_id(qq):
            for token in (str(data.get('name') or ''), qq, str(data.get('display') or '')):
                token = token.strip()
                if token:
                    result = result.replace(f'@{token}', '').strip()
    return result.strip()


def _extract_mentions(ctx: dict[str, Any]) -> list[dict[str, str]]:
    mentions: list[dict[str, str]] = []
    seen: set[str] = set()
    for seg in ctx.get('message_segments', []) or []:
        if not isinstance(seg, dict) or seg.get('type') != 'at':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        qq = str(data.get('qq') or '').strip()
        if not qq or is_bot_user_id(qq) or qq in seen:
            continue
        seen.add(qq)
        name = str(data.get('card') or data.get('name') or data.get('display') or data.get('nickname') or qq).strip()
        mentions.append({'user_id': qq, 'name': name[:40] or qq})
    return mentions


def _display_name(ctx: dict[str, Any], fallback: str = '') -> str:
    return str(ctx.get('sender_card') or ctx.get('display_name') or ctx.get('nickname') or ctx.get('sender_name') or fallback).strip()[:40] or str(fallback or '你')


def _plain_name(user_id: str, fallback: str = '') -> str:
    uid = str(user_id or '').strip()
    value = str(fallback or '').strip()
    if value and value != uid:
        return value[:40]
    return '群友'


def _profile_display_name(user_id: str, group_id: str = '') -> str:
    if _PROFILE_SERVICE is None:
        return ''
    try:
        return str(_PROFILE_SERVICE.display_name_for_user(
            user_id=str(user_id or ''), group_id=str(group_id or ''), include_nickname=True,
        ) or '')[:40]
    except Exception:
        return ''


def _cached_group_member_identities(group_id: str) -> tuple[dict[str, dict[str, Any]], bool]:
    gid = str(group_id or '').strip()
    now = time.monotonic()
    with _LIVE_IDENTITY_CACHE_LOCK:
        cached = _GROUP_MEMBER_IDENTITY_CACHE.get(gid)
        if cached and cached[0] > now:
            return cached[1], True
    try:
        result = get_snowluma_client().get_group_member_identities(gid)
    except Exception:
        return {}, False
    members = result.get('members') if isinstance(result, dict) else None
    if not bool(result.get('ok')) or not isinstance(members, dict):
        return {}, False
    normalized = {str(uid): row for uid, row in members.items() if isinstance(row, dict)}
    with _LIVE_IDENTITY_CACHE_LOCK:
        _GROUP_MEMBER_IDENTITY_CACHE[gid] = (now + LIVE_IDENTITY_CACHE_TTL_SECONDS, normalized)
    return normalized, True


def _cached_stranger_nickname(user_id: str) -> str:
    uid = str(user_id or '').strip()
    now = time.monotonic()
    with _LIVE_IDENTITY_CACHE_LOCK:
        cached = _STRANGER_IDENTITY_CACHE.get(uid)
        if cached and cached[0] > now:
            return cached[1]
    value = ''
    try:
        stranger = get_snowluma_client().get_stranger_identity(uid)
        if bool(stranger.get('ok')):
            value = str(stranger.get('nickname') or '').strip()
    except Exception:
        value = ''
    if value == uid:
        value = ''
    with _LIVE_IDENTITY_CACHE_LOCK:
        _STRANGER_IDENTITY_CACHE[uid] = (now + LIVE_IDENTITY_CACHE_TTL_SECONDS, value[:40])
    return value[:40]


def _live_display_name(user_id: str, group_id: str = '') -> str:
    """Resolve current group-card/nickname with batched, short-lived identity caches."""
    uid = str(user_id or '').strip()
    gid = str(group_id or '').strip()
    if not uid.isdigit():
        return ''
    if gid.isdigit():
        members, loaded = _cached_group_member_identities(gid)
        if loaded:
            member = members.get(uid) or {}
        else:
            try:
                member = get_snowluma_client().get_group_member_identity(gid, uid)
            except Exception:
                member = {}
        if bool(member) and (loaded or bool(member.get('ok'))):
            for key in ('card', 'nickname'):
                value = str(member.get(key) or '').strip()
                if value and value != uid:
                    return value[:40]
    return _cached_stranger_nickname(uid)


def _prewarm_live_identity_cache(user_ids: list[str], group_ids: list[str]) -> None:
    """Move roster/nickname I/O outside the persistent Palou state lock."""
    for group_id in group_ids:
        if str(group_id or '').isdigit():
            _cached_group_member_identities(str(group_id))
    for user_id in user_ids:
        if str(user_id or '').isdigit():
            _cached_stranger_nickname(str(user_id))


def _user_label(data: dict[str, Any], user_id: str, group_id: str = '', fallback: str = '') -> str:
    uid = str(user_id or '').strip()
    user = (data.get('users') or {}).get(uid) if isinstance(data.get('users'), dict) else {}
    stored = str((user or {}).get('name') or '').strip() if isinstance(user, dict) else ''
    for candidate in (_live_display_name(uid, group_id), _profile_display_name(uid, group_id), stored, fallback):
        label = _plain_name(uid, str(candidate or ''))
        if label != '群友':
            return label
    return f'QQ用户{uid}' if uid else '未知用户'


def _user(data: dict[str, Any], user_id: str, name: str = '') -> dict[str, Any]:
    users = data.setdefault('users', {})
    palou_type = _type_choice(user_id, salt='base')
    user = users.setdefault(user_id, {
        'user_id': user_id,
        'name': name or user_id,
        'created_at': _iso(),
        'level': 0,
        'exp': 0,
        'base_type': palou_type,
        'skill_type': palou_type,
        'skill_power': 30,
        'skill_name': _skill_choice(30, user_id, salt='init', skill_type=palou_type),
        'palou_coins': INITIAL_PALOU_COINS,
        'stats': {},
    })
    user['user_id'] = user_id
    if name:
        user['name'] = name
    user.setdefault('name', name or user_id)
    user.setdefault('created_at', _iso())
    user.setdefault('level', 0)
    user.setdefault('exp', 0)
    user['base_type'] = _normalize_type(user.get('base_type') or user.get('palou_type') or palou_type)
    user['skill_type'] = _normalize_type(user.get('skill_type') or user.get('base_type') or palou_type)
    user.setdefault('skill_power', 30)
    user.setdefault('skill_name', _skill_choice(int(user.get('skill_power') or 30), user_id, salt='init', skill_type=str(user.get('skill_type') or 'niuma')))
    _repair_skill_name_for_current_type(user, user_id)
    user['palou_coins'] = max(0, int(user.get('palou_coins', INITIAL_PALOU_COINS) or 0))
    user.setdefault('stats', {})
    user['last_seen_at'] = _iso()
    return user


def _owned_palou_ids(user: dict[str, Any]) -> list[str]:
    ids: list[str] = []
    raw = user.get('trainer_palou_user_ids')
    if isinstance(raw, list):
        ids.extend(str(x).strip() for x in raw)
    legacy = str(user.get('trainer_palou_user_id') or '').strip()
    if legacy:
        ids.append(legacy)
    result: list[str] = []
    seen: set[str] = set()
    for uid in ids:
        if uid and uid not in seen:
            seen.add(uid)
            result.append(uid)
    return result[:MAX_OWNED_PALOUS]


def _set_owned_palou_ids(user: dict[str, Any], ids: list[str]) -> None:
    cleaned: list[str] = []
    seen: set[str] = set()
    for uid in ids:
        text = str(uid or '').strip()
        if text and text not in seen:
            seen.add(text)
            cleaned.append(text)
    cleaned = cleaned[:MAX_OWNED_PALOUS]
    user['trainer_palou_user_ids'] = cleaned
    if cleaned:
        user['trainer_palou_user_id'] = cleaned[0]
        active = str(user.get('active_palou_user_id') or '').strip()
        if active not in cleaned:
            user['active_palou_user_id'] = cleaned[0]
    else:
        user.pop('trainer_palou_user_id', None)
        user.pop('active_palou_user_id', None)


def _active_palou_id(user: dict[str, Any]) -> str:
    owned = _owned_palou_ids(user)
    active = str(user.get('active_palou_user_id') or '').strip()
    if active in owned:
        return active
    if owned:
        user['active_palou_user_id'] = owned[0]
        return owned[0]
    user.pop('active_palou_user_id', None)
    return ''


def _is_owned_by(user: dict[str, Any], palou_id: str) -> bool:
    return str(palou_id or '').strip() in _owned_palou_ids(user)


def _valid_owned_palou_ids(data: dict[str, Any], trainer_id: str, trainer: dict[str, Any]) -> list[str]:
    users = data.get('users') if isinstance(data.get('users'), dict) else {}
    result: list[str] = []
    for palou_id in _owned_palou_ids(trainer):
        palou = users.get(str(palou_id))
        if isinstance(palou, dict) and str(palou.get('owner_user_id') or '').strip() == str(trainer_id or '').strip():
            result.append(str(palou_id))
    return result


def _is_trainer(data: dict[str, Any], trainer_id: str, trainer: dict[str, Any]) -> bool:
    return bool(_valid_owned_palou_ids(data, trainer_id, trainer))


def _palou_coin_balance(user: dict[str, Any]) -> int:
    user['palou_coins'] = max(0, int(user.get('palou_coins', INITIAL_PALOU_COINS) or 0))
    return int(user['palou_coins'])


def _add_palou_coins(user: dict[str, Any], amount: int) -> int:
    user['palou_coins'] = _palou_coin_balance(user) + max(0, int(amount or 0))
    return int(user['palou_coins'])


def _spend_palou_coins(user: dict[str, Any], amount: int) -> bool:
    cost = max(0, int(amount or 0))
    if _palou_coin_balance(user) < cost:
        return False
    user['palou_coins'] = _palou_coin_balance(user) - cost
    return True


def _daily_palou_coin_count(user: dict[str, Any], key: str, today: str) -> int:
    values = user.get(key) if isinstance(user.get(key), dict) else {}
    try:
        return max(0, int(values.get(today) or 0))
    except Exception:
        return 0


def _daily_palou_coin_net(user: dict[str, Any], today: str) -> int:
    values = user.get('daily_palou_coin_net') if isinstance(user.get('daily_palou_coin_net'), dict) else {}
    if today in values:
        try:
            return int(values.get(today) or 0)
        except Exception:
            return 0
    return _daily_palou_coin_count(user, 'daily_palou_coin_gained', today) - _daily_palou_coin_count(user, 'daily_palou_coin_lost', today)


def _record_daily_palou_coin_net(user: dict[str, Any], today: str, delta: int) -> int:
    values = user.setdefault('daily_palou_coin_net', {})
    if not isinstance(values, dict):
        values = {}
        user['daily_palou_coin_net'] = values
    values[today] = _daily_palou_coin_net(user, today) + int(delta or 0)
    return int(values[today])


def _transfer_palou_coins(
    winner: dict[str, Any],
    loser: dict[str, Any],
    amount: int,
    *,
    winner_is_trainer: bool,
    loser_is_trainer: bool,
) -> dict[str, Any]:
    if not winner_is_trainer:
        return {'amount': 0, 'reason': '胜方不是训练师，本次不获得帕佬币。'}
    if not loser_is_trainer:
        return {'amount': 0, 'reason': '败方不是训练师，本次不转移帕佬币。'}
    today = _now().date().isoformat()
    winner_net = _daily_palou_coin_net(winner, today)
    loser_net = _daily_palou_coin_net(loser, today)
    winner_left = max(0, DAILY_DUEL_PALOU_COIN_NET_MAX - winner_net)
    loser_left = max(0, loser_net - DAILY_DUEL_PALOU_COIN_NET_MIN)
    if winner_left <= 0:
        return {'amount': 0, 'reason': f'胜方今日帕佬币净获取已达 +{DAILY_DUEL_PALOU_COIN_NET_MAX} 上限。', 'winner_daily_net': winner_net, 'loser_daily_net': loser_net}
    if loser_left <= 0:
        return {'amount': 0, 'reason': f'败方今日帕佬币净获取已达 {DAILY_DUEL_PALOU_COIN_NET_MIN} 下限，本次失败不再扣帕佬币。', 'winner_daily_net': winner_net, 'loser_daily_net': loser_net}
    reward = min(max(0, int(amount or 0)), _palou_coin_balance(loser), winner_left, loser_left)
    if reward <= 0:
        return {'amount': 0, 'reason': '对方帕佬币已空，本次没有赢取帕佬币。', 'winner_daily_net': winner_net, 'loser_daily_net': loser_net}
    _spend_palou_coins(loser, reward)
    _add_palou_coins(winner, reward)
    winner_daily_net = _record_daily_palou_coin_net(winner, today, reward)
    loser_daily_net = _record_daily_palou_coin_net(loser, today, -reward)
    return {'amount': reward, 'reason': '', 'winner_daily_net': winner_daily_net, 'loser_daily_net': loser_daily_net}


def _gym_daily_state(user: dict[str, Any]) -> dict[str, Any]:
    today = _now().date().isoformat()
    daily = user.setdefault('gym_daily_challenges', {})
    if not isinstance(daily, dict):
        daily = {}
        user['gym_daily_challenges'] = daily
    if daily.get('date') != today:
        daily.clear()
        daily['date'] = today
        daily['count'] = 0
    return daily


def _gym_daily_challenge_count(user: dict[str, Any]) -> int:
    return int(_gym_daily_state(user).get('count', 0) or 0)


def _record_gym_daily_challenge(user: dict[str, Any]) -> int:
    daily = _gym_daily_state(user)
    daily['count'] = int(daily.get('count', 0) or 0) + 1
    return int(daily['count'])


def _work_daily_state(palou: dict[str, Any]) -> dict[str, Any]:
    today = _now().date().isoformat()
    daily = palou.setdefault('palou_work_daily', {})
    if not isinstance(daily, dict):
        daily = {}
        palou['palou_work_daily'] = daily
    if daily.get('date') != today:
        daily.clear()
        daily['date'] = today
        daily['count'] = 0
    return daily


def _work_daily_count(palou: dict[str, Any]) -> int:
    return int(_work_daily_state(palou).get('count', 0) or 0)


def _record_work_daily(palou: dict[str, Any]) -> int:
    daily = _work_daily_state(palou)
    daily['count'] = int(daily.get('count', 0) or 0) + 1
    return int(daily['count'])


def _repair_bugged_self_tm_learns(data: dict[str, Any]) -> int:
    repaired = 0
    users = data.get('users') if isinstance(data.get('users'), dict) else {}
    for uid, trainer in users.items():
        if not isinstance(trainer, dict) or trainer.get('bugged_self_tm_repaired'):
            continue
        power = int(trainer.get('skill_power', 30) or 30)
        if power not in TM_UNLOCKS:
            continue
        palou_id = _active_palou_id(trainer)
        if not palou_id or str(palou_id) == str(uid):
            continue
        palou = users.get(str(palou_id))
        if not isinstance(palou, dict):
            continue
        if str(palou.get('owner_user_id') or '').strip() != str(uid):
            continue
        if int(palou.get('level', 0) or 0) < int(TM_UNLOCKS[power]):
            continue
        if int(palou.get('skill_power', 30) or 30) >= power:
            continue
        palou['skill_power'] = power
        palou['skill_type'] = _normalize_type(trainer.get('skill_type') or 'niuma')
        palou['skill_name'] = str(trainer.get('skill_name') or _skill_choice(power, str(palou_id), salt='repaired_tm', skill_type=palou.get('skill_type')))
        _reset_skill_to_level(trainer)
        trainer['bugged_self_tm_repaired'] = True
        repaired += 1
    return repaired


def _group(data: dict[str, Any], group_id: str) -> dict[str, Any]:
    groups = data.setdefault('groups', {})
    group = groups.setdefault(str(group_id or GLOBAL_GROUP_ID), {'duels': [], 'captures': []})
    group.setdefault('duels', [])
    group.setdefault('captures', [])
    return group


def _stat(user: dict[str, Any], key: str, amount: int = 1) -> None:
    stats = user.setdefault('stats', {})
    stats[key] = int(stats.get(key, 0) or 0) + int(amount)


def _normalize_type(value: Any) -> str:
    text = _compact_text(str(value or ''))
    aliases = {
        '牛马': 'niuma',
        '牛马系': 'niuma',
        'niuma': 'niuma',
        '魔丸': 'mowan',
        '魔丸系': 'mowan',
        'mowan': 'mowan',
        '耄耋': 'maodie',
        '耄耋系': 'maodie',
        'maodie': 'maodie',
    }
    return aliases.get(text, 'niuma')


def _type_name(skill_type: Any) -> str:
    return PALOU_TYPES.get(_normalize_type(skill_type), PALOU_TYPES['niuma'])['name']


def _type_choice(user_id: str = '', *, salt: str = '') -> str:
    seed = hashlib.sha256(f'{user_id}:palou_type:{salt}'.encode('utf-8')).hexdigest()
    return PALOU_TYPE_ORDER[int(seed[:8], 16) % len(PALOU_TYPE_ORDER)]


def _skill_choices(power: int, skill_type: Any = 'niuma') -> tuple[str, str, str]:
    table = ATTRIBUTE_SKILLS.get(_normalize_type(skill_type), ATTRIBUTE_SKILLS['niuma'])
    return table.get(int(power), table[30])


def _skill_choice(power: int, user_id: str = '', *, salt: str = '', skill_type: Any = 'niuma') -> str:
    choices = _skill_choices(power, skill_type)
    seed = hashlib.sha256(f'{user_id}:{_normalize_type(skill_type)}:{power}:{salt}'.encode('utf-8')).hexdigest()
    return choices[int(seed[:8], 16) % len(choices)]


def _repair_skill_name_for_current_type(user: dict[str, Any], user_id: str = '') -> bool:
    skill_type = _normalize_type(user.get('skill_type') or user.get('base_type') or 'niuma')
    try:
        power = int(user.get('skill_power') or 30)
    except Exception:
        power = 30
    user['skill_type'] = skill_type
    user['skill_power'] = power
    current = str(user.get('skill_name') or '').strip()
    if current in _skill_choices(power, skill_type):
        return False
    user['skill_name'] = _skill_choice(power, str(user_id or user.get('user_id') or ''), salt='skill_type_repair', skill_type=skill_type)
    return True


def _repair_skill_names_for_current_type(data: dict[str, Any]) -> int:
    users = data.get('users') if isinstance(data.get('users'), dict) else {}
    repaired = 0
    for uid, user in users.items():
        if not isinstance(user, dict):
            continue
        base_type = _normalize_type(user.get('base_type') or user.get('palou_type') or _type_choice(str(uid), salt='base'))
        user['base_type'] = base_type
        user['skill_type'] = _normalize_type(user.get('skill_type') or base_type)
        if _repair_skill_name_for_current_type(user, str(uid)):
            repaired += 1
    return repaired


def _random_skill(power: int, rng: Any | None = None, skill_type: Any = 'niuma') -> str:
    return (rng or random.SystemRandom()).choice(_skill_choices(power, skill_type))


def _auto_skill_power_for_level(level: int) -> int:
    lv = max(0, int(level or 0))
    result = 30
    for threshold, power in sorted(AUTO_SKILL_LEVELS.items()):
        if lv >= threshold:
            result = power
    return result


def _exp_required(level: int) -> int:
    return (max(0, int(level or 0)) + 1) * 5


def _grant_exp(user: dict[str, Any], exp: int, rng: Any | None = None) -> dict[str, Any]:
    if int(user.get('level', 0) or 0) >= MAX_LEVEL or int(exp or 0) <= 0:
        return {'gained': 0, 'levels': 0, 'skills': []}
    user['exp'] = int(user.get('exp', 0) or 0) + int(exp)
    levels = 0
    skills: list[str] = []
    while int(user.get('level', 0) or 0) < MAX_LEVEL:
        need = _exp_required(int(user.get('level', 0) or 0))
        if int(user.get('exp', 0) or 0) < need:
            break
        user['exp'] = int(user.get('exp', 0) or 0) - need
        user['level'] = int(user.get('level', 0) or 0) + 1
        levels += 1
        if int(user['level']) in AUTO_SKILL_LEVELS and int(user['level']) != 0:
            power = AUTO_SKILL_LEVELS[int(user['level'])]
            skill_type = _normalize_type(user.get('base_type'))
            user['skill_power'] = power
            user['skill_type'] = skill_type
            user['skill_name'] = _random_skill(power, rng, skill_type)
            skills.append(str(user['skill_name']))
    if int(user.get('level', 0) or 0) >= MAX_LEVEL:
        user['level'] = MAX_LEVEL
        user['exp'] = 0
    return {'gained': int(exp), 'levels': levels, 'skills': skills}


def _reset_skill_to_level(user: dict[str, Any], rng: Any | None = None) -> None:
    power = _auto_skill_power_for_level(int(user.get('level', 0) or 0))
    skill_type = _normalize_type(user.get('base_type'))
    user['skill_power'] = power
    user['skill_type'] = skill_type
    user['skill_name'] = _random_skill(power, rng, skill_type)


def _ball_slug_from_text(text: str) -> str | None:
    compact = _compact_text(text)
    aliases = sorted(BALL_ALIASES.items(), key=lambda item: len(_compact_text(item[0])), reverse=True)
    for name, slug in aliases:
        if _compact_text(name) in compact:
            return slug
    return None


def _normalize_ball(text: str) -> str:
    slug = _ball_slug_from_text(text)
    if slug:
        return slug
    return 'normal'


def _tm_request(text: str) -> tuple[str, int] | None:
    raw = str(text or '')
    m = re.search(r'(牛马|魔丸|耄耋)?\s*(40|60|90|120|200)\s*技能机', raw)
    if not m:
        return None
    if not m.group(1):
        return None
    skill_type = _normalize_type(m.group(1))
    return skill_type, int(m.group(2))


def _tm_power(text: str) -> int | None:
    req = _tm_request(text)
    return req[1] if req else None


def _clamp(value: int | float, low: int, high: int) -> int:
    return max(low, min(high, int(value)))


def _niuniu_lengths(group_id: str, user_ids: list[str] | tuple[str, ...] | set[str]) -> dict[str, int]:
    ids = [str(uid or '').strip() for uid in user_ids if str(uid or '').strip()]
    try:
        with niuniu_duel._StateLock():
            data = niuniu_duel._load_unlocked()
            group = (data.get('groups') or {}).get(niuniu_duel.GLOBAL_GROUP_ID) or {}
            users = group.get('users') or {}
            result: dict[str, int] = {}
            for uid in ids:
                user = users.get(uid) or {}
                result[uid] = max(1, int(user.get('power') or niuniu_duel.NIUNIU_INITIAL_POWER))
            return result
    except Exception:
        return {uid: niuniu_duel.NIUNIU_INITIAL_POWER for uid in ids}


def niuniu_length(group_id: str, user_id: str) -> int:
    return _niuniu_lengths(group_id, [str(user_id or '')]).get(str(user_id or '').strip(), niuniu_duel.NIUNIU_INITIAL_POWER)


def capture_rate(ball_slug: str, length: int, level: int) -> int:
    ball = BALLS.get(ball_slug, BALLS['normal'])
    return _clamp(int(ball['capture']) - int(length // 10) - int(level), 1, 100)


def escape_rate(ball_slug: str, length: int, level: int) -> int:
    ball = BALLS.get(ball_slug, BALLS['normal'])
    return _clamp(int(ball['escape']) + int(length // 10) + int(level), 0, 95)


def _ensure_starter_items(data: dict[str, Any], user_id: str, name: str = '') -> None:
    user = _user(data, user_id, name)
    if bool(user.get('starter_granted')):
        return
    try:
        warehouse_apply_changes(user_id, adds=dict(STARTER_ITEMS), source='pocket_palou_starter', reason='pocket_palou_starter')
        user['starter_granted'] = True
    except WarehouseError:
        pass


def _is_owned(user: dict[str, Any]) -> bool:
    return bool(str(user.get('owner_user_id') or '').strip())


def _is_protected_target(user_id: str) -> bool:
    return str(user_id or '').strip() in MASTER_USER_IDS | bot_user_ids()


def _avatar_media_url(user_id: str) -> str:
    uid = str(user_id or '').strip()
    return f'https://q1.qlogo.cn/g?b=qq&nk={uid}&s=640' if uid else ''


def _placeholder_avatar_icon_path(user_id: str, name: str = '') -> str:
    if Image is None or ImageDraw is None:
        return ''
    uid = str(user_id or '').strip() or 'unknown'
    label = str(name or uid or '帕').strip()[:2] or '帕'
    PALOU_AVATAR_ICON_DIR.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(f'{uid}|{label}'.encode('utf-8')).hexdigest()[:12]
    path = PALOU_AVATAR_ICON_DIR / f'palou_avatar_{key}.png'
    if path.exists():
        return str(path)
    img = Image.new('RGBA', (96, 96), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((4, 4, 92, 92), radius=18, fill=(255, 221, 159), outline=(126, 65, 18), width=4)
    d.ellipse((20, 14, 76, 70), fill=(124, 165, 106), outline=(67, 88, 55), width=3)
    d.rectangle((28, 60, 68, 86), fill=(92, 124, 84), outline=(67, 88, 55), width=2)
    font = load_farm_cjk_font(22)
    d.text((48, 43), label, font=font, fill=(255, 244, 207), anchor='mm', stroke_width=1, stroke_fill=(67, 38, 20))
    img.save(path)
    return str(path)


def _palou_avatar_icon_path(user_id: str, name: str = '') -> str:
    try:
        avatar_path = download_avatar_icon(user_id)
        if avatar_path and Path(avatar_path).exists():
            return str(avatar_path)
    except Exception:
        pass
    return _placeholder_avatar_icon_path(user_id, name)


def _available_skill_unlock(level: int) -> str:
    unlocks = [
        f'{power}技能机'
        for power, required in sorted(TM_UNLOCKS.items())
        if int(level or 0) >= required
    ]
    return '、'.join(unlocks) if unlocks else '暂无'


def _level_exp_text(user: dict[str, Any]) -> str:
    level = int(user.get('level', 0) or 0)
    exp = int(user.get('exp', 0) or 0)
    need = _exp_required(level) if level < MAX_LEVEL else 0
    return f'Lv{level}/{MAX_LEVEL}｜经验 {exp}/{need}'


def _skill_text(user: dict[str, Any]) -> str:
    return f'{_type_name(user.get("skill_type"))}「{user.get("skill_name")}」（威力{int(user.get("skill_power", 30) or 30)}）'


def _combat_skill_type(user: dict[str, Any]) -> str:
    return _normalize_type(user.get('skill_type') or user.get('base_type') or 'niuma')


def _combat_snapshot(user: dict[str, Any]) -> dict[str, Any]:
    return {
        'level': int(user.get('level', 0) or 0),
        'skill_power': int(user.get('skill_power', 30) or 30),
        'skill_type': _combat_skill_type(user),
        'skill_name': str(user.get('skill_name') or _skill_choice(int(user.get('skill_power', 30) or 30), str(user.get('user_id') or ''), skill_type=_combat_skill_type(user))),
        'base_type': _normalize_type(user.get('base_type')),
    }


def _type_text(user: dict[str, Any]) -> str:
    return f'底层{_type_name(user.get("base_type"))}'


def _help_text() -> str:
    return (
        '🟡【口袋帕佬】\n'
        '📍 状态\n'
        '├ 我的帕佬 / 帕佬状态：查看完整持有列表、头像、帕佬币、默认出战和打工状态\n'
        '└ 神兽帕佬：查看本群最难捕捉前三名；每日公告会附训练师排行\n\n'
        '🎯 捕捉与逃跑\n'
        '├ 捕捉 @用户 [帕佬球]：不写球时自动使用资产里最低级可用球\n'
        '├ 放生 @帕佬用户：让自己持有的帕佬重获自由\n'
        '└ 逃跑：被捕捉后每 24h 尝试一次，成功后等级减半并回滚技能\n\n'
        '🥊 对决与成长\n'
        '├ 帕佬对决 @训练师 / 对决 @训练师：有出战帕佬用帕佬，没有则本人参战；不能 @自己持有的帕佬\n'
        '├ 出战 @帕佬用户：设置默认对决帕佬\n'
        '├ 学习 牛马60技能机 @帕佬用户：让指定自有帕佬学习对应属性技能机\n'
        f'├ 打工 @帕佬用户：派自己的帕佬打工 1 小时，每只每天最多 {DAILY_WORK_CAP} 次，到点结算并提醒\n'
        '└ 全体出动：派所有空闲帕佬同时打工\n\n'
        '🏟️ 道馆\n'
        '├ 道馆列表：查看可挑战道馆、属性、NPC 等级和徽章\n'
        f'└ 挑战道馆 / 道馆挑战：连续挑战属性道馆，每人每天最多 {DAILY_GYM_CHALLENGE_CAP} 次，获胜得徽章和帕佬币\n\n'
        '🛒 商店\n'
        f'├ 帕佬币充值 10：1 功勋 = 10 帕佬币；帕佬币提现 {WITHDRAW_PALOU_COIN_PER_MERIT}:1，每日最多 {DAILY_WITHDRAW_MERIT_CAP} 功勋\n'
        '├ 帕佬商店：用帕佬币购买帕佬球、三系技能机、初级经验秘药、赎身契、防御立场\n'
        '└ 使用 初级经验秘药 / 赎身契 / 防御立场'
    )


def help_text() -> str:
    return _help_text()


def _shop_rows() -> list[dict[str, str]]:
    rows = [
        {'section': '帕佬球', 'name': '帕佬球', 'meta': '捕捉40%｜逃跑30%', 'price': '10 帕佬币', 'desc': '基础捕捉球', 'tag': '球', 'owned': ''},
        {'section': '帕佬球', 'name': '高级帕佬球', 'meta': '捕捉60%｜逃跑20%', 'price': '30 帕佬币', 'desc': '更稳一点的捕捉球', 'tag': '球', 'owned': ''},
        {'section': '帕佬球', 'name': '超级帕佬球', 'meta': '捕捉80%｜逃跑10%', 'price': '60 帕佬币', 'desc': '高级捕捉球', 'tag': '球', 'owned': ''},
        {'section': '帕佬球', 'name': '大师帕佬球', 'meta': '捕捉100%｜不可逃跑', 'price': f'{PALOU_ITEM_PRICES["ball:master"]} 帕佬币', 'desc': '收服后永久封锁逃跑与赎身契', 'tag': '球', 'owned': ''},
        {'section': '道具', 'name': '初级经验秘药', 'meta': '+20exp', 'price': '50 帕佬币', 'desc': '帕佬经验增加 20 exp', 'tag': '道具', 'owned': ''},
        {'section': '道具', 'name': '赎身契', 'meta': '非大师球100%逃离', 'price': '300 帕佬币', 'desc': '解除主人关系，等级减半；大师球无效', 'tag': '道具', 'owned': ''},
        {'section': '道具', 'name': '防御立场', 'meta': '24h保护', 'price': '60 帕佬币', 'desc': '24h 内无法被捕捉', 'tag': '道具', 'owned': ''},
    ]
    type_sections = {'niuma': '牛马技能机', 'mowan': '魔丸技能机', 'maodie': '耄耋技能机'}
    prices = {40: 20, 60: 40, 90: 60, 120: 80, 200: 120}
    for slug in PALOU_TYPE_ORDER:
        for power, required in sorted(TM_UNLOCKS.items()):
            rows.insert(-3, {
                'section': type_sections[slug],
                'name': f'{_type_name(slug).replace("系", "")}{power}技能机',
                'meta': '初始可学' if required <= 0 else f'Lv{required}',
                'price': f'{prices[power]} 帕佬币',
                'desc': f'随机获得{_type_name(slug)} {power} 威力技能',
                'tag': '技能',
                'owned': '',
            })
    for row in rows:
        row['icon'] = _asset_icon_path(row['name'])
    return rows


def _asset_icon_path(name: str) -> str:
    try:
        manifest = json.loads(ASSET_ICON_MANIFEST_PATH.read_text(encoding='utf-8'))
    except Exception:
        return ''
    key = str(name or '').strip()
    row = manifest.get(key) if isinstance(manifest, dict) else None
    if not isinstance(row, dict):
        m = re.match(r'^(?:牛马|魔丸|耄耋)(40|60|90|120|200)技能机$', key)
        row = manifest.get(f'{m.group(1)}技能机') if m and isinstance(manifest, dict) else None
    if not isinstance(row, dict):
        return ''
    path = ASSET_ICON_DIR / str(row.get('file') or '')
    return str(path) if path.exists() else ''


def _shop_reply() -> str:
    try:
        media_path = render_farm_inventory_template(
            '帕佬商店',
            _shop_rows(),
            subtitle='口袋帕佬｜帕佬币购买',
            footer='帕佬币充值10｜购买牛马60技能机｜学习牛马60技能机@帕佬｜挑战道馆',
            columns=3,
        )
    except Exception:
        media_path = ''
    if media_path:
        return f'MEDIA:{media_path}'
    lines = ['【帕佬商店】']
    for row in _shop_rows():
        lines.append(f"{row['name']}：{row['price']}｜{row['meta']}")
    return '\n'.join(lines)


def _gym_list_rows(user: dict[str, Any]) -> list[dict[str, str]]:
    badges = set(_gym_badges(user))
    next_badge = ''
    for gym in GYMS:
        if str(gym.get('badge')) not in badges:
            next_badge = str(gym.get('badge'))
            break
    rows: list[dict[str, str]] = []
    for idx, gym in enumerate(GYMS, 1):
        badge = str(gym.get('badge') or '')
        trainer_level = int(gym.get('trainer_level', 0) or 0)
        leader_level = int(gym.get('leader_level', 0) or 0)
        status = '已获得' if badge in badges else ('推荐' if badge == next_badge else '可挑战')
        rows.append({
            'section': '帕佬道馆',
            'name': f'{idx}. {gym["name"]}',
            'meta': f'{_gym_type_label(gym)}｜{status}',
            'price': '',
            'desc': f'训练师 Lv{trainer_level}/牛牛100×2｜馆长 Lv{leader_level}/牛牛200｜徽章 {badge}',
            'tag': status,
            'owned': '',
            'icon': _gym_badge_icon_path(gym),
        })
    return rows


def _gym_list_reply(data: dict[str, Any], user_id: str, name: str) -> str:
    user = _user(data, user_id, name)
    rows = _gym_list_rows(user)
    try:
        media_path = render_farm_inventory_template(
            '帕佬道馆列表',
            rows,
            subtitle=f'已获得 {len(_gym_badges(user))}/{len(GYMS)} 枚徽章',
            footer='挑战道馆｜挑战魔丸道馆｜挑战牛马道馆｜挑战耄耋道馆｜馆长战回复 确认',
            columns=2,
        )
    except Exception:
        media_path = ''
    if media_path:
        return f'MEDIA:{media_path}'
    lines = ['【帕佬道馆列表】']
    for row in rows:
        lines.append(f"{row['name']}｜{row['meta']}｜{row['desc']}")
    return '\n'.join(lines)


def _work_status_text(palou: dict[str, Any]) -> str:
    work_until = _parse_iso(palou.get('work_until'))
    if not work_until or work_until <= _now():
        return ''
    reward = _stored_work_coin_reward(palou)
    reward_text = f'｜预计+{reward}帕佬币' if reward > 0 else ''
    return f'打工中至 {work_until.strftime("%m-%d %H:%M")}{reward_text}'


def _status_rows(data: dict[str, Any], group_id: str, user_id: str, user: dict[str, Any], palou_ids: list[str], active_id: str, owner_id: str) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    badges = _gym_badges(user)
    if badges:
        first_gym = _gym_for_badge(badges[0])
        rows.append({
            'section': '道馆徽章',
            'name': '、'.join(badges),
            'meta': f'已获得 {len(badges)}/{len(GYMS)}',
            'price': '',
            'desc': '发送 道馆列表 查看可挑战道馆；发送 挑战道馆 继续挑战',
            'tag': '徽章',
            'owned': '',
            'icon': (_gym_badge_icon_path(first_gym) if first_gym else '') or _asset_icon_path('大师帕佬球') or _palou_avatar_icon_path(user_id, user.get('name')),
        })
    for idx, palou_id in enumerate(palou_ids, 1):
        palou = _user(data, palou_id)
        _settle_work_if_ready(data, palou_id, group_id)
        palou_label = _user_label(data, palou_id, group_id, palou.get('name'))
        tag = '出战' if palou_id == active_id else '帕佬'
        work_text = _work_status_text(palou)
        desc = f'{_type_text(palou)}｜技能 {_skill_text(palou)}｜可学 {_available_skill_unlock(int(palou.get("level", 0) or 0))}'
        if work_text:
            desc = f'{desc}｜{work_text}'
        rows.append({
            'section': '持有帕佬',
            'name': f'{idx}. {palou_label}',
            'meta': f'{_level_exp_text(palou)}｜牛牛{niuniu_length(group_id, palou_id)}',
            'price': '',
            'desc': desc,
            'tag': tag,
            'owned': '',
            'icon': _palou_avatar_icon_path(palou_id, palou_label),
        })
    if not rows:
        trainer_label = _user_label(data, user_id, group_id, user.get('name'))
        rows.append({
            'section': '持有帕佬',
            'name': '暂无帕佬',
            'meta': f'{trainer_label} 还没有收服帕佬',
            'price': '',
            'desc': '发送 捕捉 @用户 可开始收服第一个帕佬',
            'tag': '空位',
            'owned': '',
            'icon': _palou_avatar_icon_path(user_id, trainer_label),
        })
    if owner_id:
        rows.append({
            'section': '我作为帕佬',
            'name': _user_label(data, user_id, group_id, user.get('name')),
            'meta': f'被 {_user_label(data, owner_id, group_id)} 收服｜牛牛{niuniu_length(group_id, user_id)}',
            'price': '',
            'desc': f'{_level_exp_text(user)}｜{_type_text(user)}｜技能 {_skill_text(user)}',
            'tag': '被收服',
            'owned': '',
            'icon': _palou_avatar_icon_path(user_id, user.get('name')),
        })
    return rows


def _trainer_duel_record(data: dict[str, Any], trainer_id: str, trainer: dict[str, Any]) -> dict[str, int]:
    users = data.get('users') if isinstance(data.get('users'), dict) else {}
    wins = 0
    losses = 0
    for palou_id in _valid_owned_palou_ids(data, trainer_id, trainer):
        palou = users.get(palou_id)
        stats = palou.get('stats') if isinstance(palou, dict) and isinstance(palou.get('stats'), dict) else {}
        wins += int(stats.get('duel_wins', 0) or 0)
        losses += int(stats.get('duel_losses', 0) or 0)
    # Recovery may prove an exact trainer aggregate without proving which one
    # of several Palou owned each historical result. Keep that remainder at
    # trainer scope so totals stay truthful without fabricating per-Palou stats.
    wins += max(0, int(trainer.get('recovery_unattributed_duel_wins', 0) or 0))
    losses += max(0, int(trainer.get('recovery_unattributed_duel_losses', 0) or 0))
    return {'wins': wins, 'losses': losses}


def _trainer_win_rate_text(data: dict[str, Any], trainer_id: str, trainer: dict[str, Any]) -> str:
    record = _trainer_duel_record(data, trainer_id, trainer)
    wins = int(record.get('wins', 0) or 0)
    losses = int(record.get('losses', 0) or 0)
    total = wins + losses
    if total <= 0:
        return '胜率 暂无'
    return f'胜率 {wins * 100 / total:.1f}%（{wins}胜{losses}负）'


def _status_text_reply(data: dict[str, Any], group_id: str, user_id: str, user: dict[str, Any], palou_ids: list[str], active_id: str, owner_id: str) -> str:
    trainer_label = _user_label(data, user_id, group_id, user.get('name'))
    lines = [
        f'【{trainer_label}的帕佬】',
        f'帕佬币：{_palou_coin_balance(user)}｜持有 {len(palou_ids)}/{MAX_OWNED_PALOUS}｜{_trainer_win_rate_text(data, user_id, user)}',
    ]
    badges = _gym_badges(user)
    lines.append(f'道馆徽章：{"、".join(badges) if badges else "暂无"}')
    if palou_ids:
        for idx, palou_id in enumerate(palou_ids, 1):
            palou = _user(data, palou_id)
            _settle_work_if_ready(data, palou_id, group_id)
            marker = '｜出战' if palou_id == active_id else ''
            work_text = _work_status_text(palou)
            work_suffix = f'｜{work_text}' if work_text else ''
            lines.append(
                f'{idx}. {_user_label(data, palou_id, group_id, palou.get("name"))}{marker}｜'
                f'{_level_exp_text(palou)}｜牛牛{niuniu_length(group_id, palou_id)}｜{_type_text(palou)}｜技能 {_skill_text(palou)}｜'
                f'可学 {_available_skill_unlock(int(palou.get("level", 0) or 0))}{work_suffix}'
            )
        lines.append('指令：出战 @帕佬用户｜学习 牛马60技能机 @帕佬用户｜打工 @帕佬用户｜挑战道馆')
    else:
        lines.append('训练师持有：暂无')
        lines.append('提示：捕捉 @用户 帕佬球 可以收服第一个帕佬。')
    if owner_id:
        lines.append(
            f'你作为帕佬：被 {_user_label(data, owner_id, group_id)} 收服｜'
            f'{_level_exp_text(user)}｜牛牛{niuniu_length(group_id, user_id)}｜{_type_text(user)}｜技能 {_skill_text(user)}'
        )
    else:
        lines.append('你作为帕佬：自由')
    return '\n'.join(lines)


def _status_reply(data: dict[str, Any], group_id: str, user_id: str, name: str) -> str:
    user = _user(data, user_id, name)
    _settle_work_if_ready(data, user_id, group_id)
    palou_ids = _owned_palou_ids(user)
    _set_owned_palou_ids(user, palou_ids)
    active_id = _active_palou_id(user)
    owner_id = str(user.get('owner_user_id') or '').strip()
    trainer_label = _user_label(data, user_id, group_id, user.get('name'))
    rows = _status_rows(data, group_id, user_id, user, palou_ids, active_id, owner_id)
    try:
        media_path = render_farm_inventory_template(
            f'{trainer_label}的帕佬',
            rows,
            subtitle=f'帕佬币 {_palou_coin_balance(user)}｜持有 {len(palou_ids)}/{MAX_OWNED_PALOUS}｜{_trainer_win_rate_text(data, user_id, user)}',
            footer='出战@帕佬｜学习牛马60技能机@帕佬｜打工@帕佬｜挑战道馆',
            columns=1,
            min_canvas_height=360,
        )
    except Exception:
        media_path = ''
    if media_path:
        return f'MEDIA:{media_path}'
    return _status_text_reply(data, group_id, user_id, user, palou_ids, active_id, owner_id)


def _lowest_available_ball_slug(user_id: str) -> str | None:
    for slug in BALL_ORDER:
        item_id = str((BALLS.get(slug) or {}).get('item_id') or '')
        if item_id and warehouse_item_count(user_id, item_id) > 0:
            return slug
    return None


def _capture_reply(data: dict[str, Any], group_id: str, actor_id: str, actor_name: str, target_id: str, target_name: str, ball_slug: str | None, rng: Any | None = None) -> str:
    if actor_id == target_id:
        return '不能捕捉自己喵。'
    if _is_protected_target(target_id):
        return '这个目标有保护光环，不能捕捉喵。'
    actor = _user(data, actor_id, actor_name)
    target = _user(data, target_id, target_name)
    _settle_work_if_ready(data, actor_id, group_id)
    _settle_work_if_ready(data, target_id, group_id)
    owned_ids = _owned_palou_ids(actor)
    current_owner_id = str(target.get('owner_user_id') or '').strip()
    target_label = _user_label(data, target_id, group_id, target.get("name"))
    if current_owner_id == actor_id:
        return f'{target_label} 已经是你的帕佬了喵。'
    if current_owner_id:
        return f'{target_label} 已经被收服了喵。'
    if len(owned_ids) >= MAX_OWNED_PALOUS:
        return f'你已经有 {MAX_OWNED_PALOUS} 个帕佬了喵，训练师持有已满。'
    defense_until = _parse_iso(target.get('defense_until'))
    if defense_until and defense_until > _now():
        return f'{target_label} 正在防御立场中，暂时无法捕捉。'
    _ensure_starter_items(data, actor_id, actor_name)
    selected_slug = str(ball_slug or '').strip() or (_lowest_available_ball_slug(actor_id) or '')
    if not selected_slug:
        return '你没有可用的帕佬球喵。发送“帕佬商店”购买。'
    ball = BALLS.get(selected_slug, BALLS['normal'])
    item_id = str(ball['item_id'])
    if warehouse_item_count(actor_id, item_id) <= 0:
        return f'你没有 {ball["name"]} 喵。发送“帕佬商店”购买。'
    length = niuniu_length(group_id, target_id)
    rate = capture_rate(selected_slug, length, int(target.get('level', 0) or 0))
    try:
        warehouse_apply_changes(actor_id, removes={item_id: 1}, reason='pocket_palou_capture')
    except WarehouseError:
        return f'你没有 {ball["name"]} 喵。发送“帕佬商店”购买。'
    roll = (rng or random.SystemRandom()).randint(1, 100)
    if roll > rate:
        _stat(actor, 'capture_failed')
        return f'捕捉失败：{target_label} 挣脱了 {ball["name"]}！成功率 {rate}%｜本次判定 {roll}。'
    _set_owned_palou_ids(actor, [*owned_ids, target_id])
    actor.setdefault('active_palou_user_id', target_id)
    target['owner_user_id'] = actor_id
    target['captured_at'] = _iso()
    target['no_escape_until'] = _iso(_now() + timedelta(hours=NO_ESCAPE_HOURS))
    target['ball_type'] = selected_slug
    _stat(actor, 'captures')
    _stat(target, 'times_captured')
    _group(data, group_id).setdefault('captures', []).append({'at': _iso(), 'actor_id': actor_id, 'target_id': target_id, 'ball': selected_slug, 'rate': rate, 'roll': roll})
    avatar = _avatar_media_url(target_id)
    reply = f'捕捉成功！{_user_label(data, actor_id, group_id, actor.get("name"))} 用 {ball["name"]} 收服了 {target_label}。\n成功率 {rate}%｜本次判定 {roll}｜24h 内不可逃跑。'
    return f'{reply}\nMEDIA:{avatar}' if avatar else reply


def _escape_success(data: dict[str, Any], user_id: str, rng: Any | None = None, group_id: str = '') -> str:
    user = _user(data, user_id)
    owner_id = str(user.get('owner_user_id') or '').strip()
    owner = data.get('users', {}).get(owner_id, {}) if owner_id else {}
    if owner_id and isinstance(owner, dict):
        _set_owned_palou_ids(owner, [uid for uid in _owned_palou_ids(owner) if uid != user_id])
    user.pop('owner_user_id', None)
    user.pop('captured_at', None)
    user.pop('no_escape_until', None)
    user.pop('ball_type', None)
    user['level'] = max(0, int(user.get('level', 0) or 0) // 2)
    user['exp'] = 0
    _reset_skill_to_level(user, rng)
    _stat(user, 'escapes')
    return f'逃跑成功！{_user_label(data, user_id, group_id, user.get("name"))} 重获自由，等级减半为 Lv{int(user.get("level", 0) or 0)}，技能回滚为 {user.get("skill_name")}（威力{user.get("skill_power")}）。'


def _master_ball_escape_denial(user: dict[str, Any]) -> str | None:
    if str(user.get('ball_type') or '').strip() == 'master':
        return '大师帕佬球会永久封锁逃跑，赎身契也无法解除喵。'
    return None


def _escape_reply(data: dict[str, Any], group_id: str, user_id: str, name: str, rng: Any | None = None) -> str:
    user = _user(data, user_id, name)
    if not _is_owned(user):
        return '你现在是自由帕佬，不需要逃跑喵。'
    master_ball_denial = _master_ball_escape_denial(user)
    if master_ball_denial:
        return master_ball_denial
    now = _now()
    no_escape_until = _parse_iso(user.get('no_escape_until'))
    if no_escape_until and no_escape_until > now:
        return f'刚被捕捉的 24h 内不能逃跑喵，解禁时间：{no_escape_until.strftime("%m-%d %H:%M")}。'
    last = _parse_iso(user.get('last_escape_attempt_at'))
    if last and last + timedelta(hours=ESCAPE_COOLDOWN_HOURS) > now:
        nxt = last + timedelta(hours=ESCAPE_COOLDOWN_HOURS)
        return f'逃跑每天只能尝试一次喵，下次可尝试：{nxt.strftime("%m-%d %H:%M")}。'
    user['last_escape_attempt_at'] = _iso(now)
    ball_slug = str(user.get('ball_type') or 'normal')
    length = niuniu_length(group_id, user_id)
    rate = escape_rate(ball_slug, length, int(user.get('level', 0) or 0))
    roll = (rng or random.SystemRandom()).randint(1, 100)
    if roll <= rate:
        return _escape_success(data, user_id, rng, group_id)
    _stat(user, 'escape_failed')
    return f'逃跑失败：{_user_label(data, user_id, group_id, user.get("name"))} 被主人按回球里了。逃跑率 {rate}%｜本次判定 {roll}。'


def _release_reply(data: dict[str, Any], group_id: str, actor_id: str, actor_name: str, target_id: str, target_name: str) -> str:
    trainer = _user(data, actor_id, actor_name)
    palou = _user(data, target_id, target_name)
    if not _is_owned_by(trainer, target_id) or str(palou.get('owner_user_id') or '').strip() != actor_id:
        return '只能放生自己持有的帕佬喵。'
    _set_owned_palou_ids(trainer, [uid for uid in _owned_palou_ids(trainer) if uid != target_id])
    palou.pop('owner_user_id', None)
    palou.pop('captured_at', None)
    palou.pop('no_escape_until', None)
    palou.pop('ball_type', None)
    _stat(trainer, 'releases')
    _stat(palou, 'times_released')
    _group(data, group_id).setdefault('releases', []).append({'at': _iso(), 'actor_id': actor_id, 'target_id': target_id})
    return f'放生成功：{_user_label(data, target_id, group_id, palou.get("name"))} 重获自由。'


def _type_multiplier(attack_type: Any, defend_type: Any) -> int:
    atk = _normalize_type(attack_type)
    target = _normalize_type(defend_type)
    return 2 if PALOU_TYPES.get(atk, {}).get('beats') == target else 1


def _combat_components(length: int, level: int, skill_power: int, rng: Any | None = None, *, skill_type: Any = 'niuma', target_type: Any = 'niuma') -> dict[str, float | int | str]:
    jitter = (rng or random.SystemRandom()).uniform(-10, 10)
    length_score = min(int(length), 500) / 500 * 100
    level_score = int(level) / MAX_LEVEL * 100
    multiplier = _type_multiplier(skill_type, target_type)
    effective_skill_power = int(skill_power) * multiplier
    skill_score = effective_skill_power / 200 * 100
    return {
        'length': int(length),
        'level': int(level),
        'skill_power': int(skill_power),
        'skill_type': _normalize_type(skill_type),
        'target_type': _normalize_type(target_type),
        'type_multiplier': multiplier,
        'effective_skill_power': effective_skill_power,
        'length_score': round(length_score, 2),
        'level_score': round(level_score, 2),
        'skill_score': round(skill_score, 2),
        'jitter': round(float(jitter), 2),
        'score': round(length_score + level_score + skill_score + jitter, 2),
    }


def _combat_score(length: int, level: int, skill_power: int, rng: Any | None = None) -> float:
    return float(_combat_components(length, level, skill_power, rng)['score'])


def _duel_win_rate(actor_score: float, target_score: float) -> float:
    raw = 50 + (float(actor_score) - float(target_score)) * 0.35
    return round(float(max(DUEL_WIN_RATE_MIN, min(DUEL_WIN_RATE_MAX, raw))), 2)


def _duel_reply(data: dict[str, Any], group_id: str, actor_id: str, actor_name: str, target_id: str, target_name: str, rng: Any | None = None, *, explicit: bool = True) -> str | None:
    actor = _user(data, actor_id, actor_name)
    target = _user(data, target_id, target_name)
    if _is_owned_by(actor, target_id) and str(target.get('owner_user_id') or '').strip() == actor_id:
        return '不能和自己持有的帕佬对决喵。请 @其他训练师，或用“出战 @帕佬用户”切换默认帕佬。'
    actor_palou_id = _active_palou_id(actor) or actor_id
    target_palou_id = _active_palou_id(target) or target_id
    actor_palou = _user(data, actor_palou_id)
    target_palou = _user(data, target_palou_id)
    rand = rng or random.SystemRandom()
    lengths = _niuniu_lengths(group_id, [actor_palou_id, target_palou_id])
    a_len = lengths.get(actor_palou_id, niuniu_duel.NIUNIU_INITIAL_POWER)
    t_len = lengths.get(target_palou_id, niuniu_duel.NIUNIU_INITIAL_POWER)
    actor_snapshot = _combat_snapshot(actor_palou)
    target_snapshot = _combat_snapshot(target_palou)
    a_combat = _combat_components(
        a_len,
        int(actor_snapshot['level']),
        int(actor_snapshot['skill_power']),
        rand,
        skill_type=actor_snapshot['skill_type'],
        target_type=target_snapshot['skill_type'],
    )
    t_combat = _combat_components(
        t_len,
        int(target_snapshot['level']),
        int(target_snapshot['skill_power']),
        rand,
        skill_type=target_snapshot['skill_type'],
        target_type=actor_snapshot['skill_type'],
    )
    a_score = float(a_combat['score'])
    t_score = float(t_combat['score'])
    win_rate = _duel_win_rate(a_score, t_score)
    roll = round(float(rand.uniform(0, 100)), 2)
    actor_win = roll <= win_rate
    winner_palou = actor_palou if actor_win else target_palou
    loser_palou = target_palou if actor_win else actor_palou
    winner_trainer = actor if actor_win else target
    loser_trainer = target if actor_win else actor
    winner_trainer_id = actor_id if actor_win else target_id
    loser_trainer_id = target_id if actor_win else actor_id
    winner_id = actor_palou_id if actor_win else target_palou_id
    loser_id = target_palou_id if actor_win else actor_palou_id
    winner_level = int(winner_palou.get('level', 0) or 0)
    loser_level = int(loser_palou.get('level', 0) or 0)
    exp_gain = 0 if loser_level < winner_level - 10 else 1 + max(0, loser_level - winner_level)
    exp_result = _grant_exp(winner_palou, exp_gain, rand)
    winner_is_trainer = _is_trainer(data, winner_trainer_id, winner_trainer)
    loser_is_trainer = _is_trainer(data, loser_trainer_id, loser_trainer)
    if actor_win and winner_is_trainer and loser_is_trainer and winner_level > loser_level + 5:
        coin_result = {'amount': 0, 'reason': '主动挑战方帕佬等级高出对手超过5级，本次不获得帕佬币。'}
    else:
        coin_result = _transfer_palou_coins(
            winner_trainer,
            loser_trainer,
            DUEL_PALOU_COIN_REWARD,
            winner_is_trainer=winner_is_trainer,
            loser_is_trainer=loser_is_trainer,
        )
    coin_reward = int(coin_result.get('amount', 0) or 0)
    _stat(winner_palou, 'duel_wins')
    _stat(loser_palou, 'duel_losses')
    _group(data, group_id).setdefault('duels', []).append({
        'at': _iso(),
        'actor_id': actor_id,
        'target_id': target_id,
        'actor_palou_id': actor_palou_id,
        'target_palou_id': target_palou_id,
        'actor_snapshot': actor_snapshot,
        'target_snapshot': target_snapshot,
        'actor_combat': a_combat,
        'target_combat': t_combat,
        'actor_win_rate': win_rate,
        'roll': roll,
        'actor_win': actor_win,
        'winner_palou_id': winner_id,
        'loser_palou_id': loser_id,
        'exp': exp_gain,
        'palou_coin_reward': coin_reward,
        'palou_coin_result': coin_result,
    })
    winner_name = _user_label(data, winner_id, group_id, winner_palou.get('name'))
    loser_name = _user_label(data, loser_id, group_id, loser_palou.get('name'))
    exp_line = f'获得 {exp_gain} exp' if exp_gain else '等级压制过大，本次不获得经验'
    level_line = f"，升级 +{exp_result['levels']}" if int(exp_result.get('levels') or 0) else ''
    skill_line = f"，新技能：{'、'.join(exp_result.get('skills') or [])}" if exp_result.get('skills') else ''
    actor_type_hint = '｜克制×2' if int(a_combat.get('type_multiplier', 1) or 1) > 1 else ''
    target_type_hint = '｜克制×2' if int(t_combat.get('type_multiplier', 1) or 1) > 1 else ''
    if coin_reward:
        coin_line = (
            f'赢取 {coin_reward} 帕佬币'
            f'（胜方今日净值 {int(coin_result.get("winner_daily_net", 0) or 0):+d}/{DAILY_DUEL_PALOU_COIN_NET_MAX}，'
            f'败方今日净值 {int(coin_result.get("loser_daily_net", 0) or 0):+d}/{DAILY_DUEL_PALOU_COIN_NET_MAX}）'
        )
    else:
        coin_line = str(coin_result.get('reason') or '本次没有赢取帕佬币').rstrip('。')
    return (
        '【帕佬对决】\n'
        f'⚔️ {_user_label(data, actor_palou_id, group_id, actor_palou.get("name"))} Lv{actor_snapshot["level"]} 使用{_type_name(actor_snapshot["skill_type"])}技能「{actor_snapshot["skill_name"]}」{actor_type_hint} vs '
        f'{_user_label(data, target_palou_id, group_id, target_palou.get("name"))} Lv{target_snapshot["level"]} 使用{_type_name(target_snapshot["skill_type"])}技能「{target_snapshot["skill_name"]}」{target_type_hint}\n'
        '————————————\n'
        f'📊 发起方胜率 {win_rate}%｜判定 {roll}｜战力 {a_score:.1f}:{t_score:.1f}\n'
        '————————————\n'
        f'🎉 {winner_name}击败 {loser_name}\n'
        f'🎁 {winner_name} {exp_line}{level_line}{skill_line}，{coin_line}。'
    )


def _gym_target_text(text: str) -> str:
    raw = str(text or '').strip()
    for prefix in sorted(GYM_PREFIXES, key=len, reverse=True):
        if raw.startswith(prefix):
            return raw[len(prefix):].strip()
    return raw


def _gym_by_text(text: str, user: dict[str, Any] | None = None) -> dict[str, Any] | None:
    compact = _compact_text(_gym_target_text(text)) or _compact_text(text)
    matches: list[tuple[int, int, int, dict[str, Any]]] = []
    for idx, gym in enumerate(GYMS):
        tokens = [str(gym['name']), str(gym['badge']), *(str(x) for x in gym.get('aliases', ()))]
        for token in tokens:
            token_compact = _compact_text(token)
            if not token_compact or token_compact not in compact:
                continue
            exact_rank = 1 if token_compact == compact else 0
            matches.append((exact_rank, len(token_compact), -idx, gym))
    if matches:
        return max(matches, key=lambda item: (item[0], item[1], item[2]))[3]
    badges = set(str(x) for x in ((user or {}).get('gym_badges') or []) if x)
    for gym in GYMS:
        if str(gym['badge']) not in badges:
            return gym
    return GYMS[-1] if GYMS else None


def _gym_type_label(gym: dict[str, Any]) -> str:
    return '+'.join(_type_name(x).replace('系', '') for x in gym.get('types', ('niuma',)))


def _gym_asset_path(directory: Path, gym: dict[str, Any]) -> str:
    path = directory / f'{gym["id"]}.png'
    return str(path) if path.exists() else ''


def _gym_badge_icon_path(gym: dict[str, Any]) -> str:
    return _gym_asset_path(GYM_BADGE_ASSET_DIR, gym)


def _gym_for_badge(badge: str) -> dict[str, Any] | None:
    target = str(badge or '').strip()
    return next((gym for gym in GYMS if str(gym.get('badge')) == target), None)


def _gym_npc_palou_name(gym: dict[str, Any], npc_kind: str, idx: int, skill_type: str) -> str:
    if str(npc_kind) == '馆长':
        names = GYM_LEADER_PALOU_NAMES.get(str(gym.get('id')) or '')
        if names:
            return str(names[max(0, int(idx or 1) - 1) % len(names)])
    names = GYM_TRAINER_PALOU_NAMES.get(_normalize_type(skill_type), GYM_TRAINER_PALOU_NAMES['niuma'])
    return str(names[max(0, int(idx or 1) - 1) % len(names)])


def _gym_npc_skill_power(npc_kind: str) -> int:
    return GYM_LEADER_TM_POWER if str(npc_kind) == '馆长' else GYM_TRAINER_TM_POWER


def _gym_leader_art_path(gym: dict[str, Any]) -> str:
    image2_path = _gym_asset_path(GYM_LEADER_ASSET_DIR, gym)
    if image2_path:
        return image2_path
    if Image is None or ImageDraw is None:
        return ''
    art_dir = STATE_DIR / 'pocket_palou_gym_leaders'
    art_dir.mkdir(parents=True, exist_ok=True)
    path = art_dir / f'{gym["id"]}.png'
    if path.exists():
        return str(path)
    palette = {
        'mowan': ((255, 214, 229), (191, 72, 132)),
        'niuma': ((213, 225, 255), (62, 88, 168)),
        'maodie': ((238, 225, 189), (126, 92, 40)),
    }
    first_type = str((gym.get('types') or ('niuma',))[0])
    bg, fg = palette.get(first_type, palette['niuma'])
    img = Image.new('RGBA', (720, 420), bg + (255,))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((24, 24, 696, 396), radius=28, fill=(255, 248, 225), outline=fg, width=6)
    d.ellipse((420, 64, 640, 284), fill=fg + (255,), outline=(68, 48, 32), width=5)
    d.rectangle((470, 250, 590, 350), fill=fg + (230,), outline=(68, 48, 32), width=4)
    title_font = load_farm_cjk_font(34)
    body_font = load_farm_cjk_font(24)
    d.text((60, 80), str(gym['name']), font=title_font, fill=(48, 38, 30))
    d.text((60, 136), f"馆长：{gym['leader']}", font=body_font, fill=fg)
    d.text((60, 188), f"徽章：{gym['badge']}", font=body_font, fill=(72, 58, 40))
    d.text((60, 244), '回复“确认”进入馆长战', font=body_font, fill=(72, 58, 40))
    img.save(path)
    return str(path)


def _npc_palou(gym: dict[str, Any], npc_kind: str, idx: int, skill_type: str, level: int, length: int) -> dict[str, Any]:
    power = _gym_npc_skill_power(npc_kind)
    return {
        'id': f'npc:{gym["id"]}:{npc_kind}:{idx}:{skill_type}',
        'name': _gym_npc_palou_name(gym, npc_kind, idx, skill_type),
        'base_type': skill_type,
        'skill_type': skill_type,
        'level': level,
        'exp': 0,
        'skill_power': power,
        'skill_name': _skill_choice(power, f'{gym["id"]}:{npc_kind}:{idx}', salt='gym', skill_type=skill_type),
        'length': length,
        'stats': {},
    }


def _gym_npcs(gym: dict[str, Any], *, leader_only: bool = False) -> list[dict[str, Any]]:
    types = tuple(str(x) for x in gym.get('types', ('niuma',)))
    trainer_level = int(gym.get('trainer_level', 10) or 10)
    leader_level = int(gym.get('leader_level', trainer_level + 2) or trainer_level + 2)
    rows: list[dict[str, Any]] = []
    if not leader_only:
        rows.append({'name': f'{gym["name"]}一号训练师', 'kind': '训练师', 'reward': 20, 'palous': [_npc_palou(gym, '训练师', 1, types[0], trainer_level, 100)]})
        rows.append({'name': f'{gym["name"]}二号训练师', 'kind': '训练师', 'reward': 20, 'palous': [_npc_palou(gym, '训练师', 2, types[-1], trainer_level, 100)]})
    leader_palous = [_npc_palou(gym, '馆长', idx + 1, skill_type, leader_level, 200) for idx, skill_type in enumerate(types)]
    rows.append({'name': str(gym['leader']), 'kind': '馆长', 'reward': 50, 'palous': leader_palous})
    return rows


def _trainer_roster(
    data: dict[str, Any],
    trainer_id: str,
    trainer: dict[str, Any],
    roster_ids: list[str] | tuple[str, ...] | None = None,
) -> list[tuple[str, dict[str, Any], int]]:
    users = data.get('users') if isinstance(data.get('users'), dict) else {}
    owned_ids = _valid_owned_palou_ids(data, trainer_id, trainer)
    if roster_ids is not None:
        ids = [str(pid) for pid in roster_ids if str(pid) in owned_ids]
    else:
        active_id = _active_palou_id(trainer)
        ids = []
        if active_id and active_id in owned_ids:
            ids.append(active_id)
        ids.extend(pid for pid in owned_ids if pid not in ids)
    roster: list[tuple[str, dict[str, Any], int]] = []
    for palou_id in ids[:MAX_OWNED_PALOUS]:
        palou = _user(data, palou_id)
        roster.append((palou_id, palou, niuniu_length(GLOBAL_GROUP_ID, palou_id)))
    return roster


def _battle_once(attacker: dict[str, Any], attacker_length: int, defender: dict[str, Any], defender_length: int, rng: Any) -> dict[str, Any]:
    attacker_snapshot = _combat_snapshot(attacker)
    defender_snapshot = _combat_snapshot(defender)
    a_combat = _combat_components(
        attacker_length,
        int(attacker_snapshot['level']),
        int(attacker_snapshot['skill_power']),
        rng,
        skill_type=attacker_snapshot['skill_type'],
        target_type=defender_snapshot['skill_type'],
    )
    d_combat = _combat_components(
        defender_length,
        int(defender_snapshot['level']),
        int(defender_snapshot['skill_power']),
        rng,
        skill_type=defender_snapshot['skill_type'],
        target_type=attacker_snapshot['skill_type'],
    )
    win_rate = _duel_win_rate(float(a_combat['score']), float(d_combat['score']))
    roll = round(float(rng.uniform(0, 100)), 2)
    return {
        'attacker_snapshot': attacker_snapshot,
        'defender_snapshot': defender_snapshot,
        'attacker_combat': a_combat,
        'defender_combat': d_combat,
        'win_rate': win_rate,
        'roll': roll,
        'attacker_win': roll <= win_rate,
    }


def _gym_battle_lines(
    *,
    palou_label: str,
    npc_label: str,
    result: dict[str, Any],
    exp_result: dict[str, Any] | None = None,
) -> list[str]:
    attacker = result.get('attacker_snapshot') if isinstance(result.get('attacker_snapshot'), dict) else {}
    defender = result.get('defender_snapshot') if isinstance(result.get('defender_snapshot'), dict) else {}
    a_combat = result.get('attacker_combat') if isinstance(result.get('attacker_combat'), dict) else {}
    d_combat = result.get('defender_combat') if isinstance(result.get('defender_combat'), dict) else {}
    actor_hint = '｜克制×2' if int(a_combat.get('type_multiplier', 1) or 1) > 1 else ''
    target_hint = '｜被克制' if int(d_combat.get('type_multiplier', 1) or 1) > 1 else ''
    header = (
        f'  {palou_label} Lv{int(attacker.get("level", 0) or 0)} 使用{_type_name(attacker.get("skill_type"))}技能「{attacker.get("skill_name", "")}」'
        f' vs {npc_label} Lv{int(defender.get("level", 0) or 0)} 使用{_type_name(defender.get("skill_type"))}技能「{defender.get("skill_name", "")}」'
    )
    verdict = '胜利' if result.get('attacker_win') else '败北'
    exp_text = ''
    if exp_result:
        level_text = f'，升级+{int(exp_result.get("levels", 0) or 0)}' if int(exp_result.get('levels', 0) or 0) else ''
        skill_text = f'，新技能：{"、".join(exp_result.get("skills") or [])}' if exp_result.get('skills') else ''
        exp_text = f'｜获得{int(exp_result.get("gained", 0) or 0)}exp{level_text}{skill_text}'
    return [
        f'  ⚔️ {header.strip()}',
        '  ————————————',
        f'  📊 胜率 {result["win_rate"]}%｜判定 {result["roll"]}｜战力 {a_combat.get("score")}:{d_combat.get("score")}{actor_hint}{target_hint}',
        '  ————————————',
        f'  🎉 结果：{palou_label}{verdict}{exp_text}',
    ]


def _run_gym_npcs(
    data: dict[str, Any],
    group_id: str,
    trainer_id: str,
    trainer_name: str,
    gym: dict[str, Any],
    npcs: list[dict[str, Any]],
    rng: Any | None = None,
    *,
    roster_ids: list[str] | None = None,
    defeated_palou_ids: list[str] | None = None,
) -> dict[str, Any]:
    trainer = _user(data, trainer_id, trainer_name)
    roster = _trainer_roster(data, trainer_id, trainer, roster_ids)
    if not roster:
        return {'ok': False, 'lines': ['你还没有可挑战道馆的帕佬喵。']}
    rand = rng or random.SystemRandom()
    active_index = 0
    lines: list[str] = []
    earned = 0
    defeated: list[str] = []
    defeated_ids = {str(pid) for pid in (defeated_palou_ids or []) if str(pid)}
    roster_order = [pid for pid, _palou, _length in roster]
    for npc in npcs:
        lines.append(f'【挑战 {npc["name"]}】')
        for npc_palou in npc.get('palous') or []:
            npc_alive = True
            while npc_alive:
                while active_index < len(roster) and roster[active_index][0] in defeated_ids:
                    active_index += 1
                if active_index >= len(roster):
                    return {
                        'ok': False,
                        'lines': [*lines, '你的帕佬队伍已经全灭，道馆挑战失败。'],
                        'earned': earned,
                        'defeated': defeated,
                        'defeated_palou_ids': list(defeated_ids),
                        'roster_palou_ids': roster_order,
                    }
                palou_id, palou, length = roster[active_index]
                result = _battle_once(palou, length, npc_palou, int(npc_palou.get('length', 100) or 100), rand)
                palou_label = _user_label(data, palou_id, group_id, palou.get('name'))
                npc_label = str(npc_palou.get('name') or 'NPC帕佬')
                if result['attacker_win']:
                    exp_result = _grant_exp(palou, 1 + max(0, int(npc_palou.get('level', 0) or 0) - int(palou.get('level', 0) or 0)), rand)
                    defeated.append(npc_label)
                    lines.extend(_gym_battle_lines(palou_label=palou_label, npc_label=npc_label, result=result, exp_result=exp_result))
                    npc_alive = False
                else:
                    lines.extend(_gym_battle_lines(palou_label=palou_label, npc_label=npc_label, result=result))
                    lines.append(f'  {palou_label} 行动力耗尽，本次道馆挑战不能继续出战。')
                    defeated_ids.add(palou_id)
                    active_index += 1
        reward = int(npc.get('reward', 0) or 0)
        if reward:
            _add_palou_coins(trainer, reward)
            earned += reward
            lines.append(f'  战胜{npc["kind"]}，获得 {reward} 帕佬币。')
    return {'ok': True, 'lines': lines, 'earned': earned, 'defeated': defeated, 'defeated_palou_ids': list(defeated_ids), 'roster_palou_ids': roster_order}


def _gym_badges(user: dict[str, Any]) -> list[str]:
    raw = user.get('gym_badges')
    if not isinstance(raw, list):
        return []
    result: list[str] = []
    for badge in raw:
        text = str(badge or '').strip()
        if text and text not in result:
            result.append(text)
    return result


def _gym_start_reply(data: dict[str, Any], group_id: str, user_id: str, name: str, text: str, rng: Any | None = None) -> str:
    trainer = _user(data, user_id, name)
    gym = _gym_by_text(text, trainer)
    if not gym:
        return '暂时没有可挑战的道馆喵。'
    if str(gym['badge']) in _gym_badges(trainer):
        return f'你已经拥有 {gym["badge"]} 了喵。换下一个道馆吧。'
    if not _trainer_roster(data, user_id, trainer):
        return '你还没有可挑战道馆的帕佬喵。'
    current_count = _gym_daily_challenge_count(trainer)
    if current_count >= DAILY_GYM_CHALLENGE_CAP:
        return f'今日道馆挑战次数已用完喵（{current_count}/{DAILY_GYM_CHALLENGE_CAP}）。北京时间 0 点后再来。'
    challenge_count = _record_gym_daily_challenge(trainer)
    pre = _run_gym_npcs(data, group_id, user_id, name, gym, _gym_npcs(gym)[:2], rng)
    if not pre.get('ok'):
        return f'【{gym["name"]}】\n今日道馆挑战 {challenge_count}/{DAILY_GYM_CHALLENGE_CAP}\n' + '\n'.join(pre.get('lines') or [])
    pending = {
        'gym_id': str(gym['id']),
        'group_id': group_id,
        'started_at': _iso(),
        'expires_at': _iso(_now() + timedelta(minutes=10)),
        'roster_palou_ids': list(pre.get('roster_palou_ids') or []),
        'defeated_palou_ids': list(pre.get('defeated_palou_ids') or []),
    }
    trainer['pending_gym_challenge'] = pending
    art = _gym_leader_art_path(gym)
    text_reply = (
        f'【{gym["name"]}】\n'
        f'今日道馆挑战 {challenge_count}/{DAILY_GYM_CHALLENGE_CAP}\n'
        + '\n'.join(pre.get('lines') or [])
        + f'\n\n馆长 {gym["leader"]} 登场：{gym["line"]}\n回复“确认”进入馆长战。'
    )
    return f'MEDIA:{art}\n{text_reply}' if art else text_reply


def _gym_confirm_reply(data: dict[str, Any], group_id: str, user_id: str, name: str, rng: Any | None = None) -> str | None:
    trainer = _user(data, user_id, name)
    pending = trainer.get('pending_gym_challenge') if isinstance(trainer.get('pending_gym_challenge'), dict) else {}
    if not pending:
        return None
    expires = _parse_iso(pending.get('expires_at'))
    if expires and expires < _now():
        trainer.pop('pending_gym_challenge', None)
        return '道馆挑战确认已过期喵，请重新发送“挑战道馆”。'
    if str(pending.get('group_id') or '') != str(group_id):
        return None
    gym = next((row for row in GYMS if str(row.get('id')) == str(pending.get('gym_id'))), None)
    if not gym:
        trainer.pop('pending_gym_challenge', None)
        return '道馆挑战状态异常，已清理，请重新挑战。'
    result = _run_gym_npcs(
        data,
        group_id,
        user_id,
        name,
        gym,
        _gym_npcs(gym, leader_only=True),
        rng,
        roster_ids=[str(x) for x in (pending.get('roster_palou_ids') or [])],
        defeated_palou_ids=[str(x) for x in (pending.get('defeated_palou_ids') or [])],
    )
    trainer.pop('pending_gym_challenge', None)
    lines = [f'【{gym["name"]}馆长战】', *(result.get('lines') or [])]
    if result.get('ok'):
        badges = _gym_badges(trainer)
        if str(gym['badge']) not in badges:
            badges.append(str(gym['badge']))
        trainer['gym_badges'] = badges
        lines.append(f'挑战成功！获得徽章：{gym["badge"]}。')
        _group(data, group_id).setdefault('gym_challenges', []).append({'at': _iso(), 'user_id': user_id, 'gym_id': gym['id'], 'ok': True, 'badge': gym['badge']})
    else:
        lines.append('馆长战失败，徽章未获得。')
        _group(data, group_id).setdefault('gym_challenges', []).append({'at': _iso(), 'user_id': user_id, 'gym_id': gym['id'], 'ok': False})
    return '\n'.join(lines)


def _gym_success_announcement_text(data: dict[str, Any], source_group_id: str, user_id: str, record: dict[str, Any]) -> str:
    gym = next((row for row in GYMS if str(row.get('id')) == str(record.get('gym_id'))), None)
    user = _user(data, user_id)
    trainer_label = _user_label(data, user_id, source_group_id, user.get('name'))
    gym_name = str((gym or {}).get('name') or record.get('gym_id') or '未知道馆')
    leader = str((gym or {}).get('leader') or '馆长')
    badge = str(record.get('badge') or (gym or {}).get('badge') or '道馆徽章')
    return f'【帕佬道馆全局通告】\n{trainer_label} 通关 {gym_name}，击败馆长 {leader}，获得徽章：{badge}。'


def _send_gym_success_announcement(
    data: dict[str, Any],
    source_group_id: str,
    user_id: str,
    record: dict[str, Any],
    *,
    send_func: Any | None = None,
) -> dict[str, int]:
    text = _gym_success_announcement_text(data, source_group_id, user_id, record)
    sender = send_func or send_group_text
    sent = 0
    failed = 0
    for gid in get_groups_for_feature(FEATURE_NAME):
        target_group_id = str(gid or '').strip()
        if not target_group_id:
            continue
        try:
            result = sender(
                target_group_id,
                text,
                source='pocket_palou_gym_success_announcement',
                context={'group_id': target_group_id, 'source_group_id': source_group_id, 'user_id': user_id, 'gym_id': str(record.get('gym_id') or ''), 'at': str(record.get('at') or '')},
                dedupe_ttl_seconds=3600,
            )
            if isinstance(result, dict) and result.get('success') is False:
                failed += 1
            else:
                sent += 1
        except Exception as exc:
            failed += 1
            audit('pocket_palou_gym_success_announcement_failed', group_id=safe_group_id(target_group_id), user_id=safe_user_id(user_id), error_type=exc.__class__.__name__, error_message=str(exc)[:200])
    return {'sent': sent, 'failed': failed}


def _battle_reply(data: dict[str, Any], group_id: str, user_id: str, name: str, target_id: str, target_name: str) -> str:
    trainer = _user(data, user_id, name)
    target = _user(data, target_id, target_name)
    if not _is_owned_by(trainer, target_id):
        return '只能设置自己持有的帕佬出战喵。'
    _set_owned_palou_ids(trainer, _owned_palou_ids(trainer))
    trainer['active_palou_user_id'] = target_id
    return f'出战设置完成：{_user_label(data, target_id, group_id, target.get("name"))} 成为默认对决帕佬。'


def _learn_reply(data: dict[str, Any], group_id: str, user_id: str, name: str, text: str, mentions: list[dict[str, str]], rng: Any | None = None) -> str:
    trainer = _user(data, user_id, name)
    if len(mentions) != 1:
        return '格式：学习 牛马/魔丸/耄耋 40/60/90/120/200技能机 @自己的帕佬。'
    palou_id = str((mentions[0] or {}).get('user_id') or '').strip()
    palou_name = str((mentions[0] or {}).get('name') or palou_id)
    palou = _user(data, palou_id, palou_name)
    if not _is_owned_by(trainer, palou_id):
        return '只能让自己持有的帕佬学习技能机喵。'
    tm = _tm_request(text)
    if tm is None:
        return '格式：学习 牛马/魔丸/耄耋 40/60/90/120/200技能机 @自己的帕佬。'
    skill_type, power = tm
    required = TM_UNLOCKS[power]
    palou_label = _user_label(data, palou_id, group_id, palou.get('name'))
    if int(palou.get('level', 0) or 0) < required:
        return f'{palou_label} 等级不足喵。学习 {power}技能机 需要先达到 Lv{required}。'
    item_id = TM_ITEM_IDS[(skill_type, power)]
    if warehouse_item_count(user_id, item_id) <= 0:
        return f'你没有 {_type_name(skill_type).replace("系", "")}{power}技能机 喵。'
    try:
        warehouse_apply_changes(user_id, removes={item_id: 1}, reason='pocket_palou_learn_tm')
    except WarehouseError:
        return f'你没有 {_type_name(skill_type).replace("系", "")}{power}技能机 喵。'
    palou['skill_power'] = power
    palou['skill_type'] = skill_type
    palou['skill_name'] = _random_skill(power, rng, skill_type)
    return f'学习成功：{palou_label} 学会了 {_type_name(skill_type)}技能「{palou["skill_name"]}」（威力{power}）。底层属性仍为 {_type_name(palou.get("base_type"))}。'


def usable_item_names() -> set[str]:
    return set(USABLE_ITEM_ALIASES)


def spend_palou_coins_for_purchase(user_id: str, amount: int, reason: str) -> tuple[dict[str, Any], dict[str, Any]]:
    uid = str(user_id or '').strip()
    cost = max(0, int(amount or 0))
    with _StateLock():
        data = _load_unlocked()
        user = _user(data, uid, uid)
        if not _spend_palou_coins(user, cost):
            raise WarehouseError('insufficient palou coins')
        tx = {'tx_id': f'pocket_palou:{uid}:{int(_now().timestamp())}', 'amount': cost, 'reason': reason, 'currency': 'palou_coin'}
        _save_unlocked(data)
        return {'palou_coins': _palou_coin_balance(user), 'available': _palou_coin_balance(user)}, tx


def _amount_from_text(text: str, prefixes: tuple[str, ...], default: int = 1) -> int:
    raw = str(text or '').strip()
    for prefix in prefixes:
        if raw.startswith(prefix):
            raw = raw.replace(prefix, '', 1).strip()
            break
    m = re.search(r'\d+', raw)
    return int(m.group(0)) if m else int(default)


def _recharge_reply(data: dict[str, Any], uid: str, name: str, text: str) -> str:
    user = _user(data, uid, name)
    merit = _amount_from_text(text, RECHARGE_PREFIXES, 1)
    if merit <= 0:
        return f'格式：帕佬币充值 <功勋数>，1 功勋 = {PALOU_COIN_PER_MERIT} 帕佬币。'
    try:
        wallet, _ = fund_receive_user(uid, merit, f'口袋帕佬币充值 {merit}', operator_user_id=uid, tx_type='palou_coin_recharge')
    except EconomyError as exc:
        if 'insufficient' in str(exc).lower() or '不足' in str(exc):
            return f'功勋不足喵。充值 {merit} 功勋可获得 {merit * PALOU_COIN_PER_MERIT} 帕佬币。'
        return '军团基金入账失败，充值暂未执行喵。'
    coins = merit * PALOU_COIN_PER_MERIT
    _add_palou_coins(user, coins)
    return f'充值成功：消耗 {merit} 功勋，获得 {coins} 帕佬币。当前帕佬币 {_palou_coin_balance(user)}，剩余功勋 {int(wallet.get("available", 0) or 0)}。'


def _daily_withdraw_left(user: dict[str, Any]) -> int:
    today = _now().date().isoformat()
    daily = user.setdefault('palou_withdraw_daily', {})
    if not isinstance(daily, dict):
        daily = {}
        user['palou_withdraw_daily'] = daily
    if daily.get('date') != today:
        daily.clear()
        daily['date'] = today
        daily['withdrawn_merit'] = 0
    return max(0, DAILY_WITHDRAW_MERIT_CAP - int(daily.get('withdrawn_merit', 0) or 0))


def _withdraw_reply(data: dict[str, Any], uid: str, name: str, text: str) -> str:
    user = _user(data, uid, name)
    merit = _amount_from_text(text, WITHDRAW_PREFIXES, 1)
    if merit <= 0:
        return f'格式：帕佬币提现 <功勋数>；{WITHDRAW_PALOU_COIN_PER_MERIT} 帕佬币 = 1 功勋，每日最多提现 {DAILY_WITHDRAW_MERIT_CAP} 功勋。'
    left = _daily_withdraw_left(user)
    if left <= 0:
        return f'今日提现额度已用完喵，每日最多 {DAILY_WITHDRAW_MERIT_CAP} 功勋。'
    merit = min(merit, left)
    cost = merit * WITHDRAW_PALOU_COIN_PER_MERIT
    balance = _palou_coin_balance(user)
    if balance < cost:
        return f'帕佬币不足喵。提现 {merit} 功勋需要 {cost} 帕佬币，你现在有 {balance}。'
    try:
        wallet, _ = fund_grant_user(uid, merit, f'口袋帕佬币提现 {merit}', operator_user_id='pocket_palou', tx_type='palou_coin_withdraw')
    except EconomyError as exc:
        if '军团基金余额不足' in str(exc):
            return '军团基金余额不足，提现暂未执行喵。'
        return '功勋发放失败，提现暂未执行喵。'
    _spend_palou_coins(user, cost)
    daily = user.setdefault('palou_withdraw_daily', {})
    if daily.get('date') != _now().date().isoformat():
        daily.clear()
        daily['date'] = _now().date().isoformat()
        daily['withdrawn_merit'] = 0
    daily['withdrawn_merit'] = int(daily.get('withdrawn_merit', 0) or 0) + merit
    user['updated_at'] = _iso()
    return f'提现成功：消耗 {cost} 帕佬币，获得 {merit} 功勋。今日剩余可提现 {_daily_withdraw_left(user)} 功勋，当前帕佬币 {_palou_coin_balance(user)}，功勋余额 {int(wallet.get("available", 0) or 0)}。'


def use_global_item(user_id: str, name: str, display_name: str = '') -> str | None:
    item_id = USABLE_ITEM_ALIASES.get(_compact_text(name))
    if not item_id:
        return None
    uid = str(user_id or '').strip()
    with _StateLock():
        data = _load_unlocked()
        user = _user(data, uid, display_name or uid)
        if warehouse_item_count(uid, item_id) <= 0:
            return f'资产里没有 {name} 喵。'
        if item_id == 'palou:item:level_elixir':
            palou_id = _active_palou_id(user)
            if not palou_id:
                return '你还没有出战帕佬喵，先捕捉并出战一个再使用初级经验秘药。'
            palou = _user(data, palou_id)
            if int(palou.get('level', 0) or 0) >= MAX_LEVEL:
                return '已经 Lv50 了喵，初级经验秘药不再生效。'
            try:
                warehouse_apply_changes(uid, removes={item_id: 1}, reason='pocket_palou_use_item')
            except WarehouseError:
                return f'资产里没有 {name} 喵。'
            before_level = int(palou.get('level', 0) or 0)
            exp_result = _grant_exp(palou, 20, random.SystemRandom())
            level_line = f'，升级 +{int(exp_result.get("levels", 0) or 0)}' if int(exp_result.get('levels', 0) or 0) else ''
            skill_line = f'，新技能：{"、".join(exp_result.get("skills") or [])}' if exp_result.get('skills') else ''
            reply = (
                f'已使用初级经验秘药：{_user_label(data, palou_id, fallback=palou.get("name"))} '
                f'+20 exp，Lv{before_level}->Lv{int(palou.get("level", 0) or 0)}{level_line}{skill_line}，'
                f'当前 {_level_exp_text(palou)}。'
            )
        elif item_id == 'palou:item:release_contract':
            if not _is_owned(user):
                return '你现在是自由帕佬，赎身契先收着更合适喵。'
            master_ball_denial = _master_ball_escape_denial(user)
            if master_ball_denial:
                return master_ball_denial
            try:
                warehouse_apply_changes(uid, removes={item_id: 1}, reason='pocket_palou_use_item')
            except WarehouseError:
                return f'资产里没有 {name} 喵。'
            reply = _escape_success(data, uid)
        else:
            defense_until = _parse_iso(user.get('defense_until'))
            if defense_until and defense_until > _now():
                return f'防御立场已经展开中喵，持续到 {defense_until.strftime("%m-%d %H:%M")}。'
            try:
                warehouse_apply_changes(uid, removes={item_id: 1}, reason='pocket_palou_use_item')
            except WarehouseError:
                return f'资产里没有 {name} 喵。'
            user['defense_until'] = _iso(_now() + timedelta(hours=DEFENSE_HOURS))
            reply = f'已展开防御立场：{_user_label(data, uid, fallback=user.get("name"))} 24h 内无法被捕捉。'
        _save_unlocked(data)
    return reply


def _work_reward(length: int) -> int:
    return 1 + max(0, int(length) // 100)


def _work_coin_reward(length: int) -> int:
    return _work_reward(length) * PALOU_COIN_PER_MERIT


def _stored_work_coin_reward(palou: dict[str, Any]) -> int:
    if int(palou.get('work_reward_palou_coins', 0) or 0) > 0:
        return int(palou.get('work_reward_palou_coins', 0) or 0)
    legacy_merit = int(palou.get('work_reward', 0) or 0)
    return legacy_merit * PALOU_COIN_PER_MERIT if legacy_merit > 0 else 0


def _start_work_assignment(palou: dict[str, Any], *, owner_id: str, group_id: str, reward: int) -> int:
    count = _record_work_daily(palou)
    palou['work_until'] = _iso(_now() + timedelta(hours=WORK_HOURS))
    palou['work_owner_user_id'] = owner_id
    palou['work_group_id'] = group_id
    palou['work_reward_palou_coins'] = int(reward)
    palou.pop('work_reward', None)
    return count


def _settle_work_if_ready(data: dict[str, Any], palou_id: str, group_id: str = '') -> str:
    palou = data.get('users', {}).get(str(palou_id or ''))
    if not isinstance(palou, dict):
        return ''
    work_until = _parse_iso(palou.get('work_until'))
    owner_id = str(palou.get('work_owner_user_id') or '').strip()
    if not work_until or work_until > _now() or not owner_id:
        return ''
    reward = _stored_work_coin_reward(palou) or _work_coin_reward(niuniu_length(GLOBAL_GROUP_ID, str(palou_id)))
    palou.pop('work_until', None)
    palou.pop('work_owner_user_id', None)
    palou.pop('work_group_id', None)
    palou.pop('work_reward', None)
    palou.pop('work_reward_palou_coins', None)
    owner = _user(data, owner_id)
    _add_palou_coins(owner, reward)
    _stat(palou, 'work_done')
    return f'{_user_label(data, str(palou_id), group_id, palou.get("name"))} 打工完成，给主人带回 {reward} 帕佬币。'


def _work_reply(data: dict[str, Any], group_id: str, actor_id: str, actor_name: str, target_id: str, target_name: str) -> str:
    actor = _user(data, actor_id, actor_name)
    target = _user(data, target_id, target_name)
    if not _is_owned_by(actor, target_id):
        return '只能派自己的帕佬去大鸟转转转酒吧打工喵。'
    completed = _settle_work_if_ready(data, target_id, group_id)
    if completed:
        return completed
    if _parse_iso(target.get('work_until')) and _parse_iso(target.get('work_until')) > _now():
        return f'{_user_label(data, target_id, group_id, target.get("name"))} 已经在打工了喵。'
    current_count = _work_daily_count(target)
    if current_count >= DAILY_WORK_CAP:
        return f'{_user_label(data, target_id, group_id, target.get("name"))} 今日打工次数已用完喵（{current_count}/{DAILY_WORK_CAP}）。北京时间 0 点后再来。'
    reward = _work_coin_reward(niuniu_length(group_id, target_id))
    count = _start_work_assignment(target, owner_id=actor_id, group_id=group_id, reward=reward)
    return f'已派 {_user_label(data, target_id, group_id, target.get("name"))} 去大鸟转转转酒吧打工 1 小时，预计收益 {reward} 帕佬币。今日打工 {count}/{DAILY_WORK_CAP}，打工不会被对决打断。'


def _all_work_reply(data: dict[str, Any], group_id: str, actor_id: str, actor_name: str) -> str:
    actor = _user(data, actor_id, actor_name)
    palou_ids = _valid_owned_palou_ids(data, actor_id, actor)
    if not palou_ids:
        return '你还没有可派出的帕佬喵。'
    started: list[str] = []
    busy: list[str] = []
    capped: list[str] = []
    settled: list[str] = []
    for palou_id in palou_ids:
        palou = _user(data, palou_id)
        completed = _settle_work_if_ready(data, palou_id, group_id)
        if completed:
            settled.append(completed)
        work_until = _parse_iso(palou.get('work_until'))
        if work_until and work_until > _now():
            busy.append(_user_label(data, palou_id, group_id, palou.get('name')))
            continue
        current_count = _work_daily_count(palou)
        if current_count >= DAILY_WORK_CAP:
            capped.append(f'{_user_label(data, palou_id, group_id, palou.get("name"))}({current_count}/{DAILY_WORK_CAP})')
            continue
        reward = _work_coin_reward(niuniu_length(group_id, palou_id))
        count = _start_work_assignment(palou, owner_id=actor_id, group_id=group_id, reward=reward)
        started.append(f'{_user_label(data, palou_id, group_id, palou.get("name"))}(+{reward}帕佬币，{count}/{DAILY_WORK_CAP})')
    lines = ['【全体出动】']
    if started:
        lines.append('已派出：' + '、'.join(started))
        lines.append('1 小时后自动结算并提醒。')
    if busy:
        lines.append('已在打工：' + '、'.join(busy))
    if capped:
        lines.append('今日次数已满：' + '、'.join(capped))
    if settled:
        lines.extend(settled)
    if not started and (busy or capped):
        lines.append('没有新的空闲帕佬可派出喵。')
    return '\n'.join(lines)


def work_completion_tick(*, dry_run: bool = False, send_func: Any | None = None) -> dict[str, Any]:
    due: list[dict[str, str]] = []
    checked = 0
    settled = 0
    missing_group = 0
    with _StateLock():
        data = _load_unlocked()
        for palou_id, palou in list((data.get('users') or {}).items()):
            if not isinstance(palou, dict):
                continue
            work_until = _parse_iso(palou.get('work_until'))
            owner_id = str(palou.get('work_owner_user_id') or '').strip()
            group_id = str(palou.get('work_group_id') or '').strip()
            if not work_until or not owner_id:
                continue
            checked += 1
            if work_until > _now():
                continue
            if not group_id:
                missing_group += 1
                continue
            if dry_run:
                due.append({'group_id': group_id, 'owner_id': owner_id, 'palou_id': str(palou_id), 'text': ''})
                continue
            text = _settle_work_if_ready(data, str(palou_id), group_id)
            if not text:
                continue
            settled += 1
            due.append({'group_id': group_id, 'owner_id': owner_id, 'palou_id': str(palou_id), 'text': text})
        _save_unlocked(data)
    if dry_run:
        return {'checked': checked, 'due': len(due), 'settled': 0, 'sent': 0, 'failed': 0, 'missing_group': missing_group, 'dry_run': True}
    sender = send_func or send_group_text
    sent = 0
    failed = 0
    for row in due:
        if not is_feature_enabled(row['group_id'], FEATURE_NAME):
            continue
        try:
            result = sender(
                row['group_id'],
                row['text'],
                source='pocket_palou_work_complete',
                context={'group_id': row['group_id'], 'palou_id': row['palou_id'], 'owner_id': row['owner_id']},
                dedupe_ttl_seconds=3600,
                mention_user_ids=[row['owner_id']],
            )
            ok = bool((result or {}).get('success', True))
        except Exception as exc:
            ok = False
            audit('pocket_palou_work_complete_send_failed', group_id=safe_group_id(row['group_id']), user_id=safe_user_id(row['owner_id']), error_type=exc.__class__.__name__, error_message=str(exc)[:200])
        if ok:
            sent += 1
        else:
            failed += 1
    return {'checked': checked, 'due': len(due), 'settled': settled, 'sent': sent, 'failed': failed, 'missing_group': missing_group, 'dry_run': False}


def _legendary_rows(data: dict[str, Any], group_id: str) -> list[dict[str, Any]]:
    rows = []
    for uid, user in (data.get('users') or {}).items():
        if not isinstance(user, dict) or _is_protected_target(str(uid)):
            continue
        length = niuniu_length(group_id, str(uid))
        level = int(user.get('level', 0) or 0)
        rows.append({'uid': str(uid), 'name': _user_label(data, str(uid), group_id, user.get('name')), 'length': length, 'level': level, 'score': int(length // 10) + level})
    return sorted(rows, key=lambda r: (r['score'], r['length'], r['level']), reverse=True)[:3]


def _legendary_signature(data: dict[str, Any], group_id: str) -> str:
    return '|'.join(str(row['uid']) for row in _legendary_rows(data, group_id))


def _legendary_reply(data: dict[str, Any], group_id: str) -> str:
    top = _legendary_rows(data, group_id)
    if not top:
        return '本群还没有神兽帕佬候选喵。先让大家玩起来。'
    lines = ['【神兽帕佬 TOP3】']
    lines.extend(_legendary_rank_lines(top))
    return '\n'.join(lines)


def _legendary_rank_lines(rows: list[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for idx, row in enumerate(rows, 1):
        rate = capture_rate('master', int(row['length']), int(row['level']))
        lines.append(f'{idx}. {row["name"]}｜牛牛{row["length"]}｜Lv{row["level"]}｜大师帕佬球捕捉率 {rate}%')
    return lines


def _trainer_rank_rows(data: dict[str, Any], group_id: str) -> list[dict[str, Any]]:
    users = data.get('users') or {}
    rows: list[dict[str, Any]] = []
    if not isinstance(users, dict):
        return rows
    for uid, trainer in users.items():
        if not isinstance(trainer, dict):
            continue
        owned_ids = [
            palou_id for palou_id in _owned_palou_ids(trainer)
            if isinstance(users.get(palou_id), dict) and str(users[palou_id].get('owner_user_id') or '').strip() == str(uid)
        ]
        if not owned_ids:
            continue
        palous = [users[palou_id] for palou_id in owned_ids]
        level_sum = sum(int(palou.get('level', 0) or 0) for palou in palous)
        wins = int(_trainer_duel_record(data, str(uid), trainer).get('wins', 0) or 0)
        coins = _palou_coin_balance(trainer)
        score = len(owned_ids) * 50 + level_sum * 3 + wins * 20 + coins // 10
        rows.append({
            'uid': str(uid),
            'name': _user_label(data, str(uid), group_id, trainer.get('name')),
            'owned': len(owned_ids),
            'level_sum': level_sum,
            'wins': wins,
            'coins': coins,
            'score': score,
        })
    return sorted(rows, key=lambda r: (r['score'], r['wins'], r['level_sum'], r['owned'], r['coins']), reverse=True)[:3]


def _trainer_rank_reply(data: dict[str, Any], group_id: str) -> str:
    top = _trainer_rank_rows(data, group_id)
    if not top:
        return '【训练师排行 TOP3】\n暂无训练师上榜。'
    lines = ['【训练师排行 TOP3】']
    for idx, row in enumerate(top, 1):
        lines.append(f'{idx}. {row["name"]}｜持有{row["owned"]}只｜总Lv{row["level_sum"]}｜胜场{row["wins"]}｜{row["coins"]}帕佬币')
    return '\n'.join(lines)


def _legendary_announcement_due(group: dict[str, Any], signature: str = '', now: datetime | None = None) -> bool:
    return bool(_legendary_announcement_kind(group, signature, now))


def _legendary_announcement_kind(group: dict[str, Any], signature: str = '', now: datetime | None = None) -> str:
    current = now or _now()
    last = _parse_iso(group.get('legendary_announced_at'))
    if not last:
        return 'daily'
    if last.date().isoformat() != current.date().isoformat() and current.hour >= LEGENDARY_ANNOUNCEMENT_HOUR_BEIJING:
        return 'daily'
    last_signature = str(group.get('legendary_signature') or '').strip()
    if signature and last_signature and signature != last_signature:
        return 'update'
    return ''


def _legendary_announcement_text(data: dict[str, Any], group_id: str) -> str:
    reply = _legendary_reply(data, group_id)
    if 'TOP3' not in reply:
        return ''
    trainer_rank = _trainer_rank_reply(data, group_id)
    return '【今日帕佬公告】\n' + '\n'.join(reply.splitlines()[1:]) + '\n\n' + trainer_rank


def _legendary_update_announcement_text(data: dict[str, Any], group_id: str, previous_signature: str = '') -> str:
    rows = _legendary_rows(data, group_id)
    if not rows:
        return ''
    previous = [uid for uid in str(previous_signature or '').split('|') if uid]
    changes: list[str] = []
    for idx, row in enumerate(rows, 1):
        uid = str(row['uid'])
        if uid not in previous:
            changes.append(f'{row["name"]}上升到第{idx}位')
            continue
        old_idx = previous.index(uid) + 1
        if idx < old_idx:
            changes.append(f'{row["name"]}上升到第{idx}位')
    if not changes:
        changes.append('神兽榜排名发生变化')
    return '【神兽榜更新】\n' + '\n'.join(changes) + '\n目前排名：\n' + '\n'.join(_legendary_rank_lines(rows))


def legendary_announcement_tick(*, dry_run: bool = False, send_func: Any | None = None) -> dict[str, Any]:
    groups = [str(group_id) for group_id in get_groups_for_feature(FEATURE_NAME)]
    checked = 0
    due: list[dict[str, str]] = []
    now = _now()
    with _StateLock():
        prewarm_data = _load_unlocked()
        prewarm_user_ids = [str(uid) for uid in (prewarm_data.get('users') or {}).keys()]
    _prewarm_live_identity_cache(prewarm_user_ids, [str(group_id) for group_id in groups])
    with _StateLock():
        data = _load_unlocked()
        for gid in groups:
            group = _group(data, gid)
            checked += 1
            signature = _legendary_signature(data, gid)
            kind = _legendary_announcement_kind(group, signature, now)
            if not kind:
                continue
            previous_signature = str(group.get('legendary_signature') or '').strip()
            text = (
                _legendary_update_announcement_text(data, gid, previous_signature)
                if kind == 'update'
                else _legendary_announcement_text(data, gid)
            )
            if text:
                due.append({'group_id': gid, 'text': text, 'signature': signature, 'kind': kind})
        if dry_run:
            _save_unlocked(data)
            return {'checked': checked, 'due': len(due), 'sent': 0, 'failed': 0, 'dry_run': True, 'groups': [row['group_id'] for row in due]}
    sender = send_func or send_group_text
    sent = 0
    failed = 0
    for row in due:
        gid = row['group_id']
        text = row['text']
        try:
            result = sender(gid, text, source='pocket_palou_legendary_announcement', context={'group_id': gid}, dedupe_ttl_seconds=LEGENDARY_ANNOUNCEMENT_COOLDOWN_HOURS * 3600)
            ok = bool((result or {}).get('success'))
        except Exception as exc:
            ok = False
            audit('pocket_palou_legendary_announcement_failed', group_id=safe_group_id(gid), error_type=exc.__class__.__name__, error_message=str(exc)[:200])
        if not ok:
            failed += 1
            continue
        sent += 1
        with _StateLock():
            data = _load_unlocked()
            group = _group(data, gid)
            group['legendary_announced_at'] = _iso(now)
            group['legendary_signature'] = str(row.get('signature') or _legendary_signature(data, gid))
            _save_unlocked(data)
    return {'checked': checked, 'due': len(due), 'sent': sent, 'failed': failed, 'dry_run': False, 'groups': [row['group_id'] for row in due]}


def _parse_kind(text: str, ctx: dict[str, Any]) -> dict[str, Any] | None:
    clean = _strip_bot_at(text, ctx)
    compact = _compact_text(clean)
    mentions = _extract_mentions(ctx)
    if compact in {_compact_text(x) for x in HELP_COMMANDS}:
        return {'kind': 'help', 'mentions': mentions}
    if compact in {_compact_text(x) for x in STATUS_COMMANDS}:
        return {'kind': 'status', 'mentions': mentions}
    if compact in {_compact_text(x) for x in SHOP_COMMANDS}:
        return {'kind': 'shop', 'mentions': mentions}
    if compact in {_compact_text(x) for x in GYM_LIST_COMMANDS}:
        return {'kind': 'gym_list', 'mentions': mentions}
    if compact in {_compact_text(x) for x in ESCAPE_COMMANDS}:
        return {'kind': 'escape', 'mentions': mentions}
    if compact in {_compact_text(x) for x in LEGENDARY_COMMANDS}:
        return {'kind': 'legendary', 'mentions': mentions}
    if compact in {_compact_text(x) for x in ALL_WORK_COMMANDS}:
        return {'kind': 'all_work', 'mentions': mentions}
    if compact in {_compact_text(x) for x in GYM_CONFIRM_COMMANDS}:
        return {'kind': 'gym_confirm', 'mentions': mentions}
    for prefix in RECHARGE_PREFIXES:
        if compact.startswith(_compact_text(prefix)):
            return {'kind': 'recharge', 'mentions': mentions, 'text': clean}
    for prefix in WITHDRAW_PREFIXES:
        if compact.startswith(_compact_text(prefix)):
            return {'kind': 'withdraw', 'mentions': mentions, 'text': clean}
    for prefix in CAPTURE_PREFIXES:
        if compact.startswith(_compact_text(prefix)) and mentions:
            return {'kind': 'capture', 'mentions': mentions, 'ball': _ball_slug_from_text(clean)}
    for prefix in DUEL_PREFIXES:
        if compact.startswith(_compact_text(prefix)) and mentions:
            return {'kind': 'duel', 'mentions': mentions, 'explicit': prefix != '对决'}
    for prefix in WORK_PREFIXES:
        if compact.startswith(_compact_text(prefix)) and mentions:
            return {'kind': 'work', 'mentions': mentions}
    for prefix in BATTLE_PREFIXES:
        if compact.startswith(_compact_text(prefix)) and mentions:
            return {'kind': 'battle', 'mentions': mentions}
    for prefix in RELEASE_PREFIXES:
        if compact.startswith(_compact_text(prefix)) and mentions:
            return {'kind': 'release', 'mentions': mentions}
    for prefix in GYM_PREFIXES:
        if compact.startswith(_compact_text(prefix)):
            return {'kind': 'gym_start', 'mentions': mentions, 'text': clean}
    for prefix in LEARN_PREFIXES:
        if compact.startswith(_compact_text(prefix)):
            return {'kind': 'learn', 'mentions': mentions, 'text': clean}
    return None


def try_handle(content: str, context: dict[str, Any] | None = None) -> dict[str, Any] | None:
    ctx = context or {}
    text = str(content or '').strip()
    parsed = _parse_kind(text, ctx)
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
        return {'handled': True, 'reply': '用户信息不完整，不能操作帕佬喵。'}
    actor_name = _display_name(ctx, user_id)
    mentions = parsed.get('mentions') or []
    kind = str(parsed.get('kind') or '')
    if kind in {'recharge', 'withdraw'}:
        enabled = ctx.get('_palou_economy_enabled')
        if enabled is not True:
            reply = '经济服务暂不可用，请稍后再试喵。' if enabled is None and '_palou_economy_enabled' in ctx else '此处未开启经济插件，无法进行功勋兑换喵。'
            return {'handled': True, 'reply': reply}
    audit('pocket_palou_requested', group_id=safe_group_id(group_id), user_id=safe_user_id(user_id), kind=kind, content=preview_text(text, 120))

    post_gym_success_records: list[dict[str, Any]] = []
    with _StateLock():
        data = _load_unlocked()
        _ensure_starter_items(data, user_id, actor_name)
        if kind == 'help':
            reply = help_text()
        elif kind == 'shop':
            reply = _shop_reply()
        elif kind == 'gym_list':
            reply = _gym_list_reply(data, user_id, actor_name)
        elif kind == 'status':
            reply = _status_reply(data, group_id, user_id, actor_name)
        elif kind == 'escape':
            reply = _escape_reply(data, group_id, user_id, actor_name)
        elif kind == 'legendary':
            reply = _legendary_reply(data, group_id)
        elif kind == 'recharge':
            reply = _recharge_reply(data, user_id, actor_name, str(parsed.get('text') or text))
        elif kind == 'withdraw':
            reply = _withdraw_reply(data, user_id, actor_name, str(parsed.get('text') or text))
        elif kind == 'learn':
            reply = _learn_reply(data, group_id, user_id, actor_name, str(parsed.get('text') or text), mentions)
        elif kind == 'all_work':
            reply = _all_work_reply(data, group_id, user_id, actor_name)
        elif kind == 'gym_start':
            reply = _gym_start_reply(data, group_id, user_id, actor_name, str(parsed.get('text') or text))
        elif kind == 'gym_confirm':
            gym_records = _group(data, group_id).setdefault('gym_challenges', [])
            before_gym_records = len(gym_records)
            reply = _gym_confirm_reply(data, group_id, user_id, actor_name)
            if reply is None:
                return None
            new_records = gym_records[before_gym_records:]
            post_gym_success_records = [dict(row) for row in new_records if isinstance(row, dict) and row.get('ok') is True]
        else:
            if len(mentions) != 1:
                return {'handled': True, 'reply': '这个帕佬指令需要 @一个成员喵。'}
            target = mentions[0]
            target_id = str(target.get('user_id') or '').strip()
            target_name = str(target.get('name') or target_id)
            if kind == 'capture':
                parsed_ball = parsed.get('ball')
                reply = _capture_reply(data, group_id, user_id, actor_name, target_id, target_name, str(parsed_ball) if parsed_ball else None)
            elif kind == 'duel':
                reply = _duel_reply(data, group_id, user_id, actor_name, target_id, target_name, explicit=bool(parsed.get('explicit', True)))
                if reply is None:
                    return None
            elif kind == 'work':
                reply = _work_reply(data, group_id, user_id, actor_name, target_id, target_name)
            elif kind == 'battle':
                reply = _battle_reply(data, group_id, user_id, actor_name, target_id, target_name)
            elif kind == 'release':
                reply = _release_reply(data, group_id, user_id, actor_name, target_id, target_name)
            else:
                return None
        _save_unlocked(data)
    for record in post_gym_success_records:
        _send_gym_success_announcement(data, group_id, user_id, record)
    return {'handled': True, 'reply': reply, 'mentions': [user_id]}
