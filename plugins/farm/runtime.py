from __future__ import annotations

import fcntl
import hashlib
import json
import os
import random
import re
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont
from alyx_plugin_sdk import FrameworkBridge

from alyx_interaction_runtime.app.group_registry import is_feature_enabled
from alyx_interaction_runtime.app.audit_logger import audit, safe_group_id, safe_user_id
from plugins.economy.state.merit_economy import EconomyError
from plugins.economy.merit_messages import append_merit_balance_hint
from alyx_interaction_runtime.app.time_service import beijing_date_str, beijing_iso, beijing_now
from plugins.economy.state.user_warehouse import FARM_CATEGORY as FARM_WAREHOUSE_CATEGORY, SPECIAL_CATEGORY as SPECIAL_WAREHOUSE_CATEGORY, WarehouseError, apply_changes as warehouse_apply_changes, get_warehouse as warehouse_get, item_category as warehouse_item_category, item_count as warehouse_item_count, item_label as warehouse_item_label
from plugins.farm.render import farm_selection_background_paths, fishing_scene_background_path, render_farm_inventory_template, render_farm_status_image, render_farm_tv_image
from alyx_interaction_runtime.app.config_service import get_state_root

SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'alyx_interaction_runtime'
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
_WOTB_SERVICE: Any | None = None


def configure_framework_bridge(bridge: FrameworkBridge | None) -> None:
    global _FRAMEWORK_BRIDGE
    _FRAMEWORK_BRIDGE = bridge


def configure_wotb_service(service: Any | None) -> None:
    global _WOTB_SERVICE
    _WOTB_SERVICE = service


def _framework_bridge() -> FrameworkBridge:
    if _FRAMEWORK_BRIDGE is None:
        raise RuntimeError('farm framework bridge is not configured')
    return _FRAMEWORK_BRIDGE


def send_group_text(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _framework_bridge().send_group_text(*args, **kwargs)


STATE_DIR = get_state_root() / 'plugins' / 'farm'
STATE_PATH = STATE_DIR / 'ironblood_farm.json'
LOCK_PATH = STATE_DIR / 'ironblood_farm.lock'


def configure_state_dir(state_dir: str | Path | None) -> None:
    """Bind all mutable farm state to the plugin-owned runtime directory."""
    global STATE_DIR, STATE_PATH, LOCK_PATH
    root = Path(state_dir) if state_dir else get_state_root() / 'plugins' / 'farm'
    if not root.is_absolute():
        root = SERVICE_ROOT.parent / root
    STATE_DIR = root.resolve()
    STATE_PATH = STATE_DIR / 'ironblood_farm.json'
    LOCK_PATH = STATE_DIR / 'ironblood_farm.lock'
SHOP_ICON_DIR = SERVICE_ROOT / 'assets' / 'farm' / 'shop_items'
SHOP_ICON_MANIFEST_PATH = SHOP_ICON_DIR / 'manifest.json'
ASSET_ICON_DIR = SERVICE_ROOT / 'assets' / 'farm' / 'asset_items'
ASSET_ICON_MANIFEST_PATH = ASSET_ICON_DIR / 'manifest.json'
NPC_PORTRAIT_DIR = SERVICE_ROOT / 'assets' / 'farm' / 'npc_portraits'
BUILDING_ICON_DIR = SERVICE_ROOT / 'assets' / 'farm' / 'building_items'
NPC_PORTRAIT_MANIFEST_PATH = NPC_PORTRAIT_DIR / 'manifest.json'
_SHOP_ICON_MANIFEST_CACHE: dict[str, Any] | None = None
_ASSET_ICON_MANIFEST_CACHE: dict[str, Any] | None = None
_NPC_PORTRAIT_MANIFEST_CACHE: dict[str, Any] | None = None
DAILY_ENERGY = 10
ENERGY_RECOVER_SECONDS = 20 * 60
HOUSE_ENERGY_RECOVER_REDUCTION_RATE = 0.10
HOUSE_MIN_ENERGY_RECOVER_RATE = 0.50
HOUSE_BASE_SLOTS = 3
WITHER_AFTER_READY_SECONDS = 12 * 60 * 60
STEAL_EXPOSE_SECONDS = 10 * 60
STEAL_COOLDOWN_SECONDS = 10 * 60
SCARECROW_MAX_STACKS = 4
SCARECROW_STEAL_BLOCK_RATE = 0.20
SCARECROW_PRICE_INCREMENT = 20
CARE_SPEEDUP_RATE = 0.05
RAIN_AUTO_WATER_WEATHERS = {'小雨', '暴雨'}
ORDER_REQUEST_COUNT_RANGE = (2, 5)
CONTINUOUS_CROP_DISEASE_RATE = 0.15
CONTINUOUS_CROP_DISEASE_MAX = 0.60
CONTINUOUS_CROP_YIELD_PENALTY_MAX = 3
CONTINUOUS_CROP_PENALTY_START_STREAK = 2
DAILY_WITHDRAW_MERIT_CAP = 5
RECHARGE_FARM_COIN_PER_MERIT = 50
WITHDRAW_FARM_COIN_PER_MERIT = 100
INITIAL_FARM_COINS = 20
TERRAIN_SWITCH_COST = 999
NEW_USER_FREE_TERRAIN_CHANGES = 2
NEWBIE_FARM_TUTOR_PORTRAIT_PATH = NPC_PORTRAIT_DIR / 'newbie_catgirl_teacher.jpg'
NEWBIE_FARM_TUTOR_LINES = [
    '先去「农场商店」买种子。',
    '发送「种田 小麦」把第一块田种起来。',
    '成熟后发送「收获」，作物会进农场仓库。',
    '没体力也能看「钓鱼」「农场仓库」「农场帮助」。',
]
INITIAL_FIELDS = 1
MAX_FIELDS = 6
FIELD_BASE_COST = 100
FIELD_COST_INCREMENT = 20
BOT_QQ_IDS = {'2267236706'}

HELP_COMMANDS = {'农场帮助', '铁血农场帮助'}
STATUS_COMMANDS = {'铁血农场', '我的农场', '农场'}
OTHER_STATUS_COMMANDS = {'他的农场', '她的农场', 'ta的农场', 'TA的农场', '对方农场'}
FARM_COMMANDS = {'种田', '农场种田', '种植', '农场种植'}
HARVEST_COMMANDS = {'收获', '农场收获', '收菜'}
CROP_REMINDER_COMMANDS = {'土豆好了提醒我', '作物好了提醒我', '成熟了提醒我', '作物成熟提醒我', '农场成熟提醒'}
CARE_COMMANDS = {'施肥', '浇水', '农场施肥', '农场浇水'}
CARE_BOTH_COMMANDS = {'施肥浇水', '浇水施肥', '农场施肥浇水', '农场浇水施肥'}
STEAL_COMMANDS = {'偷菜', '农场偷菜'}
BUY_FIELD_COMMANDS = {'购买农田', '扩建农田', '农场扩建'}
FISH_COMMANDS = {'钓鱼', '农场钓鱼'}
FISH_CHUM_PREFIXES = ('打窝', '农场打窝')
FISHING_SPOT_COMMANDS = {'钓点', '农场钓点', '钓鱼点', '渔场'}
FISHING_CONTEST_COMMANDS = {'钓鱼大赛', '农场钓鱼大赛', '今日钓鱼大赛'}
SHOP_COMMANDS = {'农场商店'}
CROP_SHOP_COMMANDS = {'农场作物', '农场种子', '作物商店', '种子商店', '农场作物商店', '农场种子商店'}
FISHING_SHOP_COMMANDS = {'农场渔具', '渔具商店', '农场渔具商店', '农场渔业商店', '渔业商店'}
FURNITURE_COMMANDS = {'农场家具', '铁血农场家具', '家具商店', '小屋家具'}
BUILDING_COMMANDS = {'农场建筑', '农场建筑列表', '铁血农场建筑'}
SPECIALIZATION_COMMANDS = {'农场专精', '铁血农场专精'}
NPC_COMMANDS = {'农场委托', '农场剧情', '今日委托'}
NPC_STATUS_COMMANDS = {'农场NPC'}
NPC_VISIT_COMMANDS = {'农场来访', '接待来访', '婉拒来访'}
NPC_WEEKLY_COMMANDS = {'农场周闻'}
NPC_ENCOUNTER_PREFIX = '偶遇'
NPC_ENCOUNTER_EXPIRE_SECONDS = 30 * 60
NPC_COMMISSION_BIAS_CAP = 5
NPC_ACCEPT_PREFIXES = ('接委托', '接订单')
NPC_SUBMIT_COMMANDS = {'交委托', '交订单'}
NPC_DROP_COMMANDS = {'放弃委托', '放弃订单'}
PROCESS_COMMANDS = {'农场加工', '加工'}
DISASTER_COMMANDS = {'农场灾害', '农场保险', '购买保险'}
HOUSE_COMMANDS = {'农场小屋', '我的小屋', '小屋'}
SELL_COMMANDS = {'出售', '出售收成', '出售农产', '出售作物', '出售渔获', '出售垃圾', '出售杂物'}
ORDER_COMMANDS = {'农场订单', '今日订单'}
ORDER_ALIAS_TO_COMMISSION_COMMANDS = {'农场订单', '今日订单', '接订单', '交订单'}
LOGISTICS_COMMANDS = {'军团后勤', '军团后勤订单', '后勤订单', '查看后勤订单'}
SELL_PREFIXES = ('出售收成', '出售农产', '出售作物', '出售渔获', '出售垃圾', '出售杂物', '出售')
SELL_CATEGORY_ALIASES = {
    '作物': 'crop',
    '农作物': 'crop',
    '渔获': 'fish',
    '鱼获': 'fish',
    '鱼类': 'fish',
    '垃圾': 'junk',
    '杂物': 'junk',
}
BUILDING_UPGRADE_PREFIXES = ('升级建筑', '农场升级建筑', '农场升级', '升级')
HOUSE_EXPAND_PREFIXES = ('扩建小屋', '农场扩建小屋')
SPECIALIZATION_PREFIXES = ('选择专精', '农场选择专精', '切换专精', '农场切换专精')
PROCESS_PREFIXES = ('农场加工', '加工')
LOGISTICS_SUBMIT_PREFIXES = ('后勤提交', '提交后勤', '军团后勤提交', '提交军团后勤')
RECHARGE_PREFIXES = ('农场币充值', '充值农场币')
WITHDRAW_PREFIXES = ('农场币提现', '提现农场币')
DEX_COMMANDS = {'农场图鉴'}
RANK_COMMANDS = {'农场排行', '农场排行榜'}
TERRAIN_SELECTION_COMMANDS = {'农场地选择', '选择农场地'}
TERRAIN_COMMANDS = {'农场地形', '农场背景', '切换地形', '切换背景'}
TERRAIN_PREFIXES = ('农场地形', '农场背景', '切换地形', '切换背景')
TERRAIN_BUILDING_PREFIXES = ('农场建筑 地形', '农场建筑 背景', '农场建筑 农场地形')
TERRAIN_LABELS = {'valley': '山谷', 'river': '河畔', 'plains': '平原'}
TERRAIN_ALIASES = {
    '山谷': 'valley', '山谷农场': 'valley', '默认': 'valley', '默认农场': 'valley',
    '河畔': 'river', '河畔农场': 'river', '河边': 'river', '河岸': 'river',
    '平原': 'plains', '平原农场': 'plains', '草原': 'plains',
}
TV_COMMANDS = {'农场电视', '农场TV', '铁血农场电视', '农场预报', '农场天气', '农场日历'}
TV_COMMAND_PATTERN = re.compile(rf"^({'|'.join(re.escape(cmd) for cmd in sorted(TV_COMMANDS, key=len, reverse=True))})\s*\d{{1,2}}")
DEX_DISPLAY_KINDS = ('作物', '变异作物', '加工品', '鱼类', '杂物')

CROPS = [
    {'name': '小麦', 'value': 12, 'weight': 24}, {'name': '土豆', 'value': 13, 'weight': 20},
    {'name': '番茄', 'value': 14, 'weight': 16}, {'name': '玉米', 'value': 15, 'weight': 14},
    {'name': '南瓜', 'value': 19, 'weight': 8}, {'name': '草莓', 'value': 21, 'weight': 6},
    {'name': '铁血辣椒', 'value': 29, 'weight': 3}, {'name': '银叶白菜', 'value': 36, 'weight': 2},
    {'name': '黄金麦穗', 'value': 55, 'weight': 1},
    {'name': '水稻', 'value': 14, 'weight': 14}, {'name': '胡萝卜', 'value': 15, 'weight': 12},
    {'name': '甜菜', 'value': 17, 'weight': 9}, {'name': '军需豆', 'value': 20, 'weight': 7},
]
CROP_GROW_MINUTES = {
    '小麦': 30, '土豆': 45, '番茄': 60, '玉米': 90, '南瓜': 135,
    '草莓': 180, '铁血辣椒': 270, '银叶白菜': 360, '黄金麦穗': 540,
    '水稻': 75, '胡萝卜': 105, '甜菜': 150, '军需豆': 225,
}
CROP_BY_NAME = {str(item['name']): item for item in CROPS}
SEED_NAMES = {f'{name}种子' for name in CROP_BY_NAME}
STARTER_SEEDS = {'小麦种子': 3, '土豆种子': 2}
FISH = [
    {'name': '泥鳅', 'value': 6, 'weight': 30}, {'name': '鲫鱼', 'value': 7, 'weight': 26},
    {'name': '鲤鱼', 'value': 9, 'weight': 22}, {'name': '青鱼', 'value': 10, 'weight': 18},
    {'name': '鲈鱼', 'value': 11, 'weight': 16}, {'name': '黑鱼', 'value': 13, 'weight': 10},
    {'name': '鳗鱼', 'value': 14, 'weight': 8}, {'name': '锦鲤', 'value': 16, 'weight': 4},
    {'name': '虹鳟', 'value': 18, 'weight': 5}, {'name': '银鳞鱼', 'value': 20, 'weight': 3},
    {'name': '军港鲶', 'value': 22, 'weight': 3}, {'name': '炮弹河豚', 'value': 24, 'weight': 2},
    {'name': '夜光鳐', 'value': 28, 'weight': 2}, {'name': '蓝晶鲑', 'value': 32, 'weight': 1},
    {'name': '铁血锦鲤', 'value': 34, 'weight': 1}, {'name': '装甲鲟鱼', 'value': 38, 'weight': 1},
]
FISH_KING_CHANCE = 0.01
SEASONAL_FISH_KINGS = {
    'spring': {'name': '春潮鱼王', 'value': 90, 'season': '春季'},
    'summer': {'name': '炎夏鱼王', 'value': 90, 'season': '夏季'},
    'autumn': {'name': '秋汛鱼王', 'value': 90, 'season': '秋季'},
    'winter': {'name': '寒渊鱼王', 'value': 90, 'season': '冬季'},
}
FISH_KING_NAMES = {str(item['name']) for item in SEASONAL_FISH_KINGS.values()}
FISH_KING_VALUES = {str(item['name']): int(item['value']) for item in SEASONAL_FISH_KINGS.values()}
FISH_KING_ORDER = {str(item['name']): idx for idx, item in enumerate(SEASONAL_FISH_KINGS.values())}
JUNK = [
    {'name': '破履带', 'value': 2, 'weight': 6}, {'name': '旧靴子', 'value': 1, 'weight': 8},
    {'name': '螺丝', 'value': 1, 'weight': 10}, {'name': '旧战报', 'value': 1, 'weight': 4},
    {'name': '补给箱', 'value': 4, 'weight': 2},
]
FISHING_BAITS = {
    '普通鱼饵': {'price': 20, 'bonus': 0, 'junk_delta': 0.00, 'rare_bonus': 0, 'rare_weight_mult': 0.20, 'common_fish_pool': True, 'quality_bonus': 0, 'king_mult': 0.60, 'size_mult': 1.00, 'desc': '低成本入门鱼饵，主要出普通鱼和普通品质'},

    '高级鱼饵': {'price': 40, 'bonus': 5, 'junk_delta': -0.09, 'rare_bonus': 8, 'quality_bonus': 6, 'king_mult': 2.00, 'size_mult': 1.04, 'desc': '提高上钩稳定性、稀有率和高品质概率'},
    '夜光鱼饵': {'price': 100, 'bonus': 16, 'junk_delta': -0.20, 'rare_bonus': 26, 'quality_bonus': 16, 'king_mult': 5.00, 'size_mult': 1.12, 'spot': '深水区', 'spot_bonus': 12, 'spot_junk_delta': -0.08, 'spot_rare_bonus': 16, 'spot_quality_bonus': 12, 'spot_king_mult': 2.00, 'spot_size_mult': 1.12, 'desc': '深水区专用顶级鱼饵，显著提高鱼王感、品质和成群上钩'},
    '军需鱼饵': {'price': 90, 'bonus': 11, 'junk_delta': -0.17, 'rare_bonus': 18, 'quality_bonus': 11, 'king_mult': 3.40, 'size_mult': 1.12, 'spot': '废弃码头', 'spot_bonus': 8, 'spot_junk_delta': -0.08, 'spot_rare_bonus': 12, 'spot_quality_bonus': 8, 'spot_king_mult': 1.60, 'spot_size_mult': 1.06, 'desc': '废弃码头专用高阶鱼饵，压低垃圾率并提高大鱼/补给收益'},
}
FISHING_BAIT_ALIASES = {'鱼饵': '普通鱼饵', '普通饵': '普通鱼饵', '高级饵': '高级鱼饵', '夜光饵': '夜光鱼饵', '军需饵': '军需鱼饵'}
FISHING_BAIT_EFFECT_USES = 10
NO_BAIT_JUNK_RATE_PENALTY = 0.12
FISH_EMPTY_RATE_BASE = 0.80
FISHING_EMPTY_RATE_BAIT_MULTIPLIERS = {
    '普通鱼饵': 0.25,
    '高级鱼饵': 0.20,
    '夜光鱼饵': 0.07,
    '军需鱼饵': 0.08,
}
FISH_CHUM_BAIT_COST = 1
FISH_CHUM_USES = 10
FISHING_CHUM_EFFECTS = {
    '普通鱼饵': {'empty_mult': 0.16, 'junk_delta': -0.10, 'rare_bonus': 8, 'quality_bonus': 6, 'king_mult': 10.00, 'king_cap': 0.10, 'desc': '稳窝：提高上钩稳定性，并提升普通窝子的品质收益'},
    '高级鱼饵': {'empty_mult': 0.10, 'junk_delta': -0.12, 'rare_bonus': 15, 'quality_bonus': 12, 'king_mult': 12.00, 'king_cap': 0.16, 'desc': '精窝：明显提升稀有鱼/品质鱼概率，并提高稳定收益'},
    '夜光鱼饵': {'empty_mult': 0.001, 'junk_delta': -0.30, 'rare_bonus': 80, 'quality_bonus': 70, 'king_mult': 1000.00, 'king_cap': 1.00, 'spot': '深水区', 'spot_junk_delta': -0.25, 'spot_quality_bonus': 70, 'spot_rare_bonus': 70, 'spot_king_mult': 2.00, 'desc': '夜窝：深水区鱼王感大幅提升，稳定高阶收益'},
    '军需鱼饵': {'empty_mult': 0.005, 'junk_delta': -0.25, 'rare_bonus': 80, 'quality_bonus': 70, 'king_mult': 200.00, 'king_cap': 0.82, 'size_mult': 1.12, 'spot': '废弃码头', 'spot_junk_delta': -0.20, 'spot_quality_bonus': 70, 'spot_rare_bonus': 70, 'spot_king_mult': 2.00, 'desc': '重窝：废弃码头垃圾率显著下降，高价值鱼获更稳定'},
}

FISHING_SPOTS = {
    '池塘': {
        'level': 0, 'pond': 0, 'bonus': 0, 'junk_delta': 0.04, 'size_mult': 1.00,
        'fish_weights': {'泥鳅': 1.4, '鲫鱼': 2.4, '鲤鱼': 1.6, '青鱼': 0.5, '锦鲤': 0.7},
        'desc': '浅水静水钓点，鲫鱼/泥鳅/鲤鱼主场，偶有青鱼，适合补基础鱼', 'scene': 'pond',
    },
    '河湾': {
        'level': 2, 'pond': 1, 'bonus': 1, 'junk_delta': -0.01, 'size_mult': 1.04,
        'fish_weights': {'鲫鱼': 0.8, '鲤鱼': 1.2, '青鱼': 2.1, '鲈鱼': 1.9, '黑鱼': 1.4, '鳗鱼': 1.0, '虹鳟': 1.0},
        'desc': '回水与缓流交界，青鱼/鲈鱼更集中，兼顾河湾常见鱼', 'scene': 'riverbend',
    },
    '废弃码头': {
        'level': 5, 'pond': 2, 'bonus': 3, 'junk_delta': 0.06, 'size_mult': 1.14,
        'fish_weights': {'鲈鱼': 1.1, '黑鱼': 1.8, '鳗鱼': 1.4, '银鳞鱼': 1.6, '军港鲶': 2.3, '炮弹河豚': 1.8, '装甲鲟鱼': 0.9},
        'desc': '木桩阴影和军港杂物区，黑鱼/鲶鱼/河豚更容易出', 'scene': 'dock',
    },
    '深水区': {
        'level': 10, 'pond': 0, 'level_only': True, 'bonus': 5, 'junk_delta': -0.04, 'size_mult': 1.28,
        'fish_weights': {'虹鳟': 1.4, '银鳞鱼': 1.7, '军港鲶': 1.1, '炮弹河豚': 1.3, '夜光鳐': 2.6, '蓝晶鲑': 2.8, '铁血锦鲤': 1.9, '装甲鲟鱼': 2.4},
        'desc': '深水冷水与暗礁区，高价值深水鱼集中，适合夜光鱼饵', 'scene': 'deepwater',
    },
}
for _spot in FISHING_SPOTS.values():
    _spot['fish'] = tuple(_spot.get('fish_weights', {}).keys())
FISHING_SCENES = {
    'pond': {'name': '池塘', 'terrain': 'valley', 'mood': '木栈小池、浅水睡莲、近景芦苇', 'morning': '薄雾和暖金晨光', 'noon': '清亮水面和短影', 'evening': '橙紫晚霞与萤火', 'rainy': '雨圈、水草低垂、木牌湿亮'},
    'riverbend': {'name': '河湾', 'terrain': 'river', 'mood': '弯曲河岸、卵石滩、远处农田', 'morning': '河雾贴水', 'noon': '高光碎波', 'evening': '芦苇剪影', 'rainy': '水位微涨、雨幕连到远岸'},
    'dock': {'name': '废弃码头', 'terrain': 'river', 'mood': '旧木桩、铁血补给箱、锈链', 'morning': '冷雾和旧灯', 'noon': '硬光照出斑驳木板', 'evening': '港灯初亮', 'rainy': '暴雨、湿木板、远处补给灯'},
    'deepwater': {'name': '深水区', 'terrain': 'plains', 'mood': '深蓝水面、浮标、远岸暗礁', 'morning': '蓝灰晨雾', 'noon': '深水反光', 'evening': '暗紫水色和鱼影', 'rainy': '厚云压低、雨点击出大圆纹'},
}
FISHING_SPOT_ALIASES = {'鱼塘': '池塘', '池子': '池塘', '河边': '河湾', '码头': '废弃码头', '深水': '深水区'}
FISH_SIZE_CM = {'泥鳅': (10, 28), '鲫鱼': (12, 32), '鲤鱼': (25, 70), '青鱼': (35, 95), '鲈鱼': (22, 62), '黑鱼': (30, 90), '鳗鱼': (35, 95), '锦鲤': (28, 88), '虹鳟': (32, 82), '银鳞鱼': (45, 120), '军港鲶': (50, 135), '炮弹河豚': (18, 48), '夜光鳐': (60, 150), '蓝晶鲑': (55, 140), '铁血锦鲤': (70, 160), '装甲鲟鱼': (90, 220), '春潮鱼王': (180, 320), '炎夏鱼王': (180, 320), '秋汛鱼王': (180, 320), '寒渊鱼王': (180, 320)}
SHOP = {
    '普通鱼饵': {'price': 20, 'kind': 'item', 'item': '普通鱼饵', 'desc': '接下来10次钓鱼小幅提高稳定性'},
    '高级鱼饵': {'price': 40, 'kind': 'item', 'item': '高级鱼饵', 'desc': '接下来10次钓鱼稀有率提升'},
    '夜光鱼饵': {'price': 100, 'kind': 'item', 'item': '夜光鱼饵', 'desc': '接下来10次强化稀有鱼/鱼王感，深水区效果更强'},
    '军需鱼饵': {'price': 90, 'kind': 'item', 'item': '军需鱼饵', 'desc': '接下来10次压低垃圾率并强化大鱼，废弃码头效果更强'},
    '丰收肥料': {'price': 18, 'kind': 'item', 'item': '丰收肥料', 'desc': '下次收获只提升稀有率'},
    '幸运水桶': {'price': 18, 'kind': 'buff', 'buff': 'lucky_bucket', 'desc': '今日钓鱼垃圾率下降'},
    '温室券': {'price': 30, 'kind': 'item', 'item': '温室券', 'desc': '下次播种立即成熟'},
    '自动照料卡': {'price': 24, 'kind': 'item', 'item': '自动照料卡', 'desc': '今日前 3 次种田不消耗行动力'},
    '活力饮料': {'price': 10, 'kind': 'item', 'item': '活力饮料', 'desc': '使用后恢复 1 点行动力'},
    '稻草人': {'price': 100, 'kind': 'defense', 'desc': '永久防偷概率 +20%，最多叠加 4 个'},
    '小麦种子': {'price': 5, 'kind': 'seed', 'seed': '小麦种子', 'count': 3, 'desc': '获得小麦种子×3'},
    '土豆种子': {'price': 6, 'kind': 'seed', 'seed': '土豆种子', 'count': 3, 'desc': '获得土豆种子×3'},
    '番茄种子': {'price': 10, 'kind': 'seed', 'seed': '番茄种子', 'count': 3, 'desc': '获得番茄种子×3'},
    '玉米种子': {'price': 12, 'kind': 'seed', 'seed': '玉米种子', 'count': 3, 'desc': '获得玉米种子×3'},
    '水稻种子': {'price': 11, 'kind': 'seed', 'seed': '水稻种子', 'count': 3, 'desc': '获得水稻种子×3'},
    '胡萝卜种子': {'price': 13, 'kind': 'seed', 'seed': '胡萝卜种子', 'count': 3, 'desc': '获得胡萝卜种子×3'},
    '甜菜种子': {'price': 16, 'kind': 'seed', 'seed': '甜菜种子', 'count': 3, 'desc': '获得甜菜种子×3'},
    '军需豆种子': {'price': 19, 'kind': 'seed', 'seed': '军需豆种子', 'count': 3, 'desc': '获得军需豆种子×3'},
    '南瓜种子': {'price': 22, 'kind': 'seed', 'seed': '南瓜种子', 'count': 3, 'desc': '获得南瓜种子×3'},
    '草莓种子': {'price': 29, 'kind': 'seed', 'seed': '草莓种子', 'count': 3, 'desc': '获得草莓种子×3'},
    '铁血辣椒种子': {'price': 47, 'kind': 'seed', 'seed': '铁血辣椒种子', 'count': 3, 'desc': '获得铁血辣椒种子×3'},
    '银叶白菜种子': {'price': 63, 'kind': 'seed', 'seed': '银叶白菜种子', 'count': 3, 'desc': '获得银叶白菜种子×3'},
    '黄金麦穗种子': {'price': 117, 'kind': 'seed', 'seed': '黄金麦穗种子', 'count': 3, 'desc': '获得黄金麦穗种子×3'},
}

FURNITURE = {
    '简易木桌': {'price': 30, 'slot': '桌子', 'tier': 1, 'desc': '朴素但可靠的农场桌'},
    '橡木餐桌': {'price': 90, 'slot': '桌子', 'tier': 2, 'desc': '更体面的会客餐桌'},
    '指挥官长桌': {'price': 180, 'slot': '桌子', 'tier': 3, 'desc': '适合摊开订单和图鉴的长桌'},
    '草垫小床': {'price': 40, 'slot': '床铺', 'tier': 1, 'desc': '能睡，但会扎背'},
    '木架单人床': {'price': 110, 'slot': '床铺', 'tier': 2, 'desc': '恢复感明显更强'},
    '铁血软床': {'price': 220, 'slot': '床铺', 'tier': 3, 'desc': '小屋里最想赖床的位置'},
    '旧木柜': {'price': 35, 'slot': '柜子', 'tier': 1, 'desc': '存放种子和旧战报'},
    '玻璃展示柜': {'price': 120, 'slot': '柜子', 'tier': 2, 'desc': '适合展示图鉴收藏'},
    '军需收藏柜': {'price': 240, 'slot': '柜子', 'tier': 3, 'desc': '小屋收藏核心家具'},
    '纸糊灯笼': {'price': 25, 'slot': '灯具', 'tier': 1, 'desc': '照亮一点点夜色'},
    '暖光台灯': {'price': 80, 'slot': '灯具', 'tier': 2, 'desc': '小屋氛围提升'},
    '战术吊灯': {'price': 160, 'slot': '灯具', 'tier': 3, 'desc': '又亮又有仪式感'},
}
for _name, _item in FURNITURE.items():
    SHOP[_name] = {'price': int(_item['price']), 'kind': 'furniture', 'furniture': _name, 'desc': _item['desc']}

FISHING_RODS = (
    {'name': '竹制鱼竿', 'price': 80, 'level': 1, 'bonus': 1, 'desc': '入门鱼竿，钓鱼品质小幅提升'},
    {'name': '铁制鱼竿', 'price': 180, 'level': 2, 'bonus': 2, 'desc': '结实耐用，进一步降低断线风险'},
    {'name': '复合鱼竿', 'price': 280, 'level': 3, 'bonus': 3, 'desc': '复合材料鱼竿，兼顾强度和灵敏度'},
    {'name': '碳纤维鱼竿', 'price': 400, 'level': 4, 'bonus': 4, 'desc': '轻量高敏，提升稀有鱼判定'},
    {'name': '金色鱼竿', 'price': 560, 'level': 5, 'bonus': 5, 'desc': '高级鱼竿，永久提升钓鱼品质'},
    {'name': '钛合金鱼竿', 'price': 760, 'level': 6, 'bonus': 6, 'desc': '强度拉满，深水拉扯更稳'},
    {'name': '深海鱼竿', 'price': 1000, 'level': 7, 'bonus': 7, 'desc': '专为深水大鱼准备，品质与尺寸判定更强'},
    {'name': '铁血鱼王竿', 'price': 1300, 'level': 8, 'bonus': 8, 'desc': '鱼王级终阶钓竿，后勤渔夫的最高配置'},
)
FISHING_ROD_BY_NAME = {str(item['name']): item for item in FISHING_RODS}
FISHING_ROD_BY_LEVEL = {int(item['level']): item for item in FISHING_RODS}
MAX_FISHING_ROD_LEVEL = max(FISHING_ROD_BY_LEVEL)
for _rod in FISHING_RODS:
    SHOP[str(_rod['name'])] = {'price': int(_rod['price']), 'kind': 'rod_upgrade', 'rod': str(_rod['name']), 'desc': str(_rod['desc'])}

SHOP_ALIASES = {'鱼饵': '普通鱼饵', '普通饵': '普通鱼饵', '高级饵': '高级鱼饵', '夜光饵': '夜光鱼饵', '军需饵': '军需鱼饵', '肥料': '丰收肥料', '水桶': '幸运水桶', '温室': '温室券', '照料卡': '自动照料卡', '饮料': '活力饮料', '活力': '活力饮料', '体力饮料': '活力饮料', '稻草': '稻草人', '防偷': '稻草人', '鱼竿': '鱼竿', '钓竿': '鱼竿', '钓鱼竿': '鱼竿', '复合竿': '复合鱼竿', '碳纤维竿': '碳纤维鱼竿', '碳竿': '碳纤维鱼竿', '钛竿': '钛合金鱼竿', '钛合金竿': '钛合金鱼竿', '深海竿': '深海鱼竿', '鱼王竿': '铁血鱼王竿', '铁血竿': '铁血鱼王竿', '小麦': '小麦种子', '土豆': '土豆种子', '番茄': '番茄种子', '玉米': '玉米种子', '水稻': '水稻种子', '稻米': '水稻种子', '胡萝卜': '胡萝卜种子', '甜菜': '甜菜种子', '军需豆': '军需豆种子', '南瓜': '南瓜种子', '草莓': '草莓种子', '铁血辣椒': '铁血辣椒种子', '辣椒': '铁血辣椒种子', '银叶白菜': '银叶白菜种子', '白菜': '银叶白菜种子', '黄金麦穗': '黄金麦穗种子', '麦穗': '黄金麦穗种子', '木桌': '简易木桌', '桌子': '简易木桌', '床': '草垫小床', '床铺': '草垫小床', '柜子': '旧木柜', '灯': '纸糊灯笼', '灯具': '纸糊灯笼'}

BUILDINGS = {
    '谷仓': {'max': 3, 'costs': [80, 160, 300], 'desc': '每日订单奖励 +5%/级'},
    '温室': {'max': 3, 'costs': [100, 200, 360], 'desc': '作物成熟时间 -5%/级，轻微抗灾'},
    '鱼塘': {'max': 3, 'costs': [90, 180, 320], 'desc': '钓鱼品质/稀有率 +1/级'},
    '加工坊': {'max': 5, 'costs': [120, 240, 420, 680, 980], 'desc': '解锁料理/军需品加工'},
    '保险站': {'max': 3, 'costs': [70, 140, 260], 'desc': '降低每日保险价格'},
    '农场小屋': {'max': 5, 'costs': [80, 160, 260, 380, 520], 'desc': '展示位 +1/级，体力恢复时间 -10%/级'},
}
BUILDING_ALIASES = {'仓库': '谷仓', '温室大棚': '温室', '鱼池': '鱼塘', '工坊': '加工坊', '厨房': '加工坊', '保险': '保险站', '小屋': '农场小屋', '房子': '农场小屋', '农舍': '农场小屋'}
SPECIALIZATIONS = {
    '种植户': '作物成熟更快，收获品质略升。',
    '渔夫': '钓鱼稀有率/品质更高。',
    '后勤官': '订单和委托农场币奖励更高。',
    '工匠': '加工有概率额外产出。',
}
SPECIALIZATION_ALIASES = {'种植': '种植户', '农夫': '种植户', '钓鱼': '渔夫', '钓手': '渔夫', '后勤': '后勤官', '后勤员': '后勤官', '后勤官': '后勤官', '商人': '后勤官', '加工': '工匠', '厨师': '工匠'}
SPECIALIZATION_SWITCH_COST = 80
SPECIALIZATION_SKILL = {'种植户': 'planting', '渔夫': 'fishing', '后勤官': 'logistics', '工匠': 'crafting'}
SKILL_LABELS = {'planting': '种植', 'fishing': '钓鱼', 'logistics': '后勤', 'crafting': '工匠'}
CROP_PLANTING_LEVEL_UNLOCKS = {
    '南瓜': 3,
    '甜菜': 3,
    '草莓': 5,
    '军需豆': 5,
    '铁血辣椒': 7,
    '银叶白菜': 8,
    '黄金麦穗': 10,
}
PROCESSED_PRODUCTS = {
    '军需面包': 40, '番茄鱼汤': 35, '军需饭团': 44,
    '泥鳅豆腐汤': 48, '战地炖菜': 47, '青鱼饭盒': 48, '黑鱼煲': 62, '南瓜派': 82,
    '草莓果酱': 86, '胡萝卜浓汤': 64, '甜菜糖浆': 56,
    '锦鲤便当': 52, '鳗鱼饭': 74, '虹鳟沙拉': 82, '铁血豆罐头': 84, '丰收餐包': 109,
    '辣椒炖鱼': 128, '银叶菜卷': 142, '银鳞鱼排': 134, '军港鲶锅': 148, '河豚刺身': 156,
    '夜光鳐烧': 246, '蓝晶鲑排': 268, '铁血锦鲤宴': 292, '装甲鲟鱼排': 328, '黄金麦穗饼': 238, '突击口粮': 352,
}
PROCESS_RECIPES = {
    '军需面包': {'level': 1, 'req': {'小麦': 2}, 'out': {'军需面包': 1}},
    '番茄鱼汤': {'level': 1, 'req': {'番茄': 1, '鲫鱼': 1}, 'out': {'番茄鱼汤': 1}},
    '军需饭团': {'level': 1, 'req': {'水稻': 2}, 'out': {'军需饭团': 1}},
    '泥鳅豆腐汤': {'level': 2, 'req': {'泥鳅': 2, '军需豆': 1}, 'out': {'泥鳅豆腐汤': 1}},
    '战地炖菜': {'level': 2, 'req': {'土豆': 1, '玉米': 1}, 'out': {'战地炖菜': 1}},
    '锦鲤便当': {'level': 3, 'req': {'锦鲤': 1, '番茄': 1}, 'out': {'锦鲤便当': 1}},
    '青鱼饭盒': {'level': 2, 'req': {'青鱼': 1, '水稻': 1}, 'out': {'青鱼饭盒': 1}},
    '黑鱼煲': {'level': 2, 'req': {'黑鱼': 1, '胡萝卜': 1}, 'out': {'黑鱼煲': 1}},
    '鳗鱼饭': {'level': 3, 'req': {'鳗鱼': 1, '水稻': 2}, 'out': {'鳗鱼饭': 1}},
    '南瓜派': {'level': 2, 'req': {'南瓜': 1, '小麦': 1}, 'out': {'南瓜派': 1}},
    '虹鳟沙拉': {'level': 3, 'req': {'虹鳟': 1, '银叶白菜': 1}, 'out': {'虹鳟沙拉': 1}},
    '草莓果酱': {'level': 2, 'req': {'草莓': 2, '甜菜': 1}, 'out': {'草莓果酱': 1}},
    '胡萝卜浓汤': {'level': 2, 'req': {'胡萝卜': 2, '土豆': 1}, 'out': {'胡萝卜浓汤': 1}},
    '甜菜糖浆': {'level': 2, 'req': {'甜菜': 2}, 'out': {'甜菜糖浆': 1}},
    '铁血豆罐头': {'level': 3, 'req': {'军需豆': 2, '番茄': 1}, 'out': {'铁血豆罐头': 1}},
    '丰收餐包': {'level': 3, 'req': {'军需面包': 1, '战地炖菜': 1}, 'out': {'丰收餐包': 1}},
    '辣椒炖鱼': {'level': 4, 'req': {'铁血辣椒': 1, '鲈鱼': 1, '番茄': 1}, 'out': {'辣椒炖鱼': 1}},
    '银叶菜卷': {'level': 4, 'req': {'银叶白菜': 2, '军需豆': 1, '胡萝卜': 1}, 'out': {'银叶菜卷': 1}},
    '银鳞鱼排': {'level': 4, 'req': {'银鳞鱼': 1, '玉米': 1, '甜菜': 1}, 'out': {'银鳞鱼排': 1}},
    '军港鲶锅': {'level': 4, 'req': {'军港鲶': 1, '土豆': 1, '军需豆': 1}, 'out': {'军港鲶锅': 1}},
    '河豚刺身': {'level': 4, 'req': {'炮弹河豚': 1, '甜菜': 1, '水稻': 1}, 'out': {'河豚刺身': 1}},
    '夜光鳐烧': {'level': 5, 'req': {'夜光鳐': 1, '铁血辣椒': 1, '银叶白菜': 1, '甜菜糖浆': 1}, 'out': {'夜光鳐烧': 1}},
    '蓝晶鲑排': {'level': 5, 'req': {'蓝晶鲑': 1, '银叶白菜': 1, '胡萝卜浓汤': 1, '草莓': 1}, 'out': {'蓝晶鲑排': 1}},
    '铁血锦鲤宴': {'level': 5, 'req': {'铁血锦鲤': 1, '草莓果酱': 1, '黄金麦穗': 1, '军需豆': 1}, 'out': {'铁血锦鲤宴': 1}},
    '装甲鲟鱼排': {'level': 5, 'req': {'装甲鲟鱼': 1, '黄金麦穗': 1, '南瓜派': 1, '铁血辣椒': 1}, 'out': {'装甲鲟鱼排': 1}},
    '黄金麦穗饼': {'level': 5, 'req': {'黄金麦穗': 1, '小麦': 2, '甜菜糖浆': 1, '草莓': 1}, 'out': {'黄金麦穗饼': 1}},
    '突击口粮': {'level': 5, 'req': {'军需饭团': 1, '铁血豆罐头': 1, '甜菜糖浆': 1, '辣椒炖鱼': 1}, 'out': {'突击口粮': 1}},
}
SUPPLY_CRATE_BASIC_SEEDS = ('小麦种子', '土豆种子', '番茄种子', '玉米种子', '水稻种子', '胡萝卜种子')
SUPPLY_CRATE_ADVANCED_SEEDS = ('甜菜种子', '军需豆种子', '南瓜种子', '草莓种子', '铁血辣椒种子', '银叶白菜种子', '黄金麦穗种子')
SUPPLY_CRATE_PROCESSED_PRODUCTS = tuple(PROCESSED_PRODUCTS)
SUPPLY_CRATE_LOOT_TABLE = (
    {'kind': 'basic_seed', 'label': '基础种子', 'weight': 42, 'items': SUPPLY_CRATE_BASIC_SEEDS, 'count': 3},
    {'kind': 'normal_bait', 'label': '普通鱼饵', 'weight': 34, 'items': ('普通鱼饵',), 'count': 1},
    {'kind': 'advanced_seed', 'label': '高级种子', 'weight': 12, 'items': SUPPLY_CRATE_ADVANCED_SEEDS, 'count': 2},
    {'kind': 'processed_product', 'label': '加工品', 'weight': 8, 'items': SUPPLY_CRATE_PROCESSED_PRODUCTS, 'count': 1},
    {'kind': 'advanced_bait', 'label': '高级鱼饵', 'weight': 4, 'items': ('高级鱼饵',), 'count': 1},
)

CROP_MUTATIONS = {
    '小麦': {'name': '金芒小麦', 'value': 22},
    '玉米': {'name': '爆裂玉米', 'value': 26},
    '南瓜': {'name': '巨型南瓜', 'value': 34},
    '草莓': {'name': '水晶草莓', 'value': 38},
    '水稻': {'name': '月光稻', 'value': 24},
    '胡萝卜': {'name': '装甲胡萝卜', 'value': 26},
    '甜菜': {'name': '赤晶甜菜', 'value': 30},
    '军需豆': {'name': '铁血军需豆', 'value': 35},
}
MUTATION_VALUES = {str(v['name']): int(v['value']) for v in CROP_MUTATIONS.values()}
CROP_ROTATION_FAMILIES = {
    '小麦': '谷物', '玉米': '谷物', '水稻': '谷物', '黄金麦穗': '谷物',
    '土豆': '根茎', '胡萝卜': '根茎', '甜菜': '根茎',
    '番茄': '果菜', '南瓜': '果菜', '草莓': '果菜', '铁血辣椒': '果菜', '银叶白菜': '叶菜', '军需豆': '豆类',
}


NPC_PROFILES = {
    'laozhou': {'name': '老周', 'role': '退役渔夫', 'visual': '旧雨衣、竹篓、总是带着补丁渔帽', 'tone': '慢半拍但很可靠', 'encounter': '在水边修网，问你要不要顺手分拣今日鱼获。'},
    'miaomiao': {'name': '喵喵', 'role': '黑市猫娘', 'visual': '短斗篷、纸箱、尾巴挂着小价签', 'tone': '嘴上嫌麻烦但会偷偷打折', 'encounter': '抱着临时货箱从仓库后门钻出来，递来一张皱巴巴的小单。'},
    'laotie': {'name': '老铁', 'role': '后勤调度员', 'visual': '夹板账本、军绿色围裙、袖口沾着面粉', 'tone': '严肃吐槽役', 'encounter': '站在委托板前核对账目，发现少了一个能跑腿的人。'},
}
NPC_ENCOUNTER_SCENES = {
    'farm': {'name': '田埂偶遇', 'beats': ['擦亮田边木牌', '一起清点成熟作物', '把多余补给记进明日委托偏置']},
    'fish': {'name': '水边偶遇', 'beats': ['检查鱼线', '分拣渔获和杂物', '把好钓点写进小纸条']},
}

NPCS = [
    {'name': '猫猫军需官', 'req': {'军需面包': 1}, 'reward': 18, 'line': '军需处需要一份能边巡逻边吃的干粮。'},
    {'name': '鹿鹿巡田员', 'req': {'番茄': 2, '土豆': 1}, 'reward': 22, 'line': '鹿鹿说田边补给要颜色好看一点。'},
    {'name': '老渔夫', 'req': {'鲤鱼': 1, '螺丝': 1}, 'reward': 24, 'line': '老渔夫想修鱼竿，顺便加一道菜。'},
    {'name': '分团炊事班', 'req': {'战地炖菜': 1}, 'reward': 30, 'line': '炊事班今天缺一锅热乎的。'},
    {'name': '仓库管理员', 'req': {'小麦': 2, '玉米': 1}, 'reward': 20, 'line': '仓库要补一批耐放粮，账本空了一格。'},
    {'name': '前线炊事员', 'req': {'军需饭团': 1}, 'reward': 24, 'line': '前线夜训加餐，最好是拿了就能走的饭团。'},
    {'name': '修械班长', 'req': {'螺丝': 2, '铁血豆罐头': 1}, 'reward': 44, 'line': '修械班说扳手能借，夜宵得自带。'},
    {'name': '巡逻小队', 'req': {'胡萝卜浓汤': 1, '鲫鱼': 1}, 'reward': 32, 'line': '巡逻回来想喝点热的，顺便补一条鱼。'},
    {'name': '港口搬运队', 'req': {'鲈鱼': 1, '土豆': 2}, 'reward': 28, 'line': '港口今天风大，搬运队点名要管饱。'},
    {'name': '研究员猫猫', 'req': {'甜菜糖浆': 1, '番茄': 1}, 'reward': 42, 'line': '研究员说样本要甜一点，报告会写得快一点。'},
    {'name': '军需电台', 'req': {'水稻': 2, '鳗鱼': 1}, 'reward': 36, 'line': '电台夜班申请加餐，理由是信号太苦。'},
    {'name': '后勤医务室', 'req': {'胡萝卜': 2, '甜菜': 1}, 'reward': 36, 'line': '医务室要一批颜色健康的补给，越新鲜越好。'},
    {'name': '甜品补给员', 'req': {'南瓜派': 1, '草莓果酱': 1}, 'reward': 58, 'line': '甜品补给员说士气也是后勤的一部分。'},
    {'name': '辣味炊事班', 'req': {'辣椒炖鱼': 1, '银叶菜卷': 1}, 'reward': 66, 'line': '炊事班想试试能把全队辣醒的新菜单。'},
    {'name': '精锐巡逻队', 'req': {'青鱼饭盒': 1, '黑鱼煲': 1}, 'reward': 62, 'line': '精锐巡逻队点名要耐饿又热乎的补给。'},
    {'name': '深水渔获商', 'req': {'银鳞鱼排': 1, '虹鳟沙拉': 1}, 'reward': 72, 'line': '渔获商说今天要收一批能摆上台面的深水菜。'},
    {'name': '港区夜班', 'req': {'军港鲶锅': 1, '鳗鱼饭': 1}, 'reward': 78, 'line': '港区夜班申请高热量夜宵，理由非常充分。'},
    {'name': '危险食材研究组', 'req': {'河豚刺身': 1, '夜光鳐烧': 1}, 'reward': 94, 'line': '研究组把危险食材写得像正式实验项目。'},
    {'name': '高级宴席筹备员', 'req': {'蓝晶鲑排': 1, '铁血锦鲤宴': 1}, 'reward': 110, 'line': '筹备员说这桌菜要拿得出手，最好还能镇住场子。'},
    {'name': '装甲补给专员', 'req': {'装甲鲟鱼排': 1, '黄金麦穗饼': 1}, 'reward': 126, 'line': '装甲补给专员坚持认为硬菜就该有硬名字。'},
    {'name': '高阶作物采购员', 'req': {'银叶白菜': 2, '黄金麦穗': 1}, 'reward': 82, 'line': '采购员要一批看起来就很贵的高阶作物。'},
    {'name': '鱼塘质检员', 'req': {'泥鳅': 2, '青鱼': 1, '黑鱼': 1}, 'reward': 44, 'line': '质检员说低阶鱼也要进账，别只盯着稀有货。'},
]
ORDER_EVENTS = [
    {'title': '基础口粮补给', 'line': '后勤板上贴着一张规规矩矩的口粮单。'},
    {'title': '夜训加餐', 'line': '夜训队伍提前敲碗，想要一点能马上入口的补给。'},
    {'title': '码头临时采购', 'line': '码头风大，搬运队把采购单压在鱼篓下面。'},
    {'title': '炊事班缺货', 'line': '炊事班锅已经热了，只差你这批材料。'},
    {'title': '仓库盘点缺口', 'line': '仓库管理员拿着铅笔，把缺口圈了三遍。'},
    {'title': '巡逻便当', 'line': '巡逻小队说今天路线长，想带点耐吃的。'},
    {'title': '猫猫特别订单', 'line': '猫猫军需官在订单角落画了一个小鱼干印章。'},
    {'title': '分团小灶', 'line': '分团今天想开小灶，要求不高：能吃、管饱、最好好吃。'},
    {'title': '雨天储备', 'line': '天气潮湿，后勤处想提前补一批备用物资。'},
    {'title': '训练场补给', 'line': '训练场打完一轮，大家一致认为补给比口号更重要。'},
]
DISASTERS = [
    {'name': '平稳日', 'desc': '没有灾害，适合正常生产。', 'kind': 'none'},
    {'name': '虫害预警', 'desc': '未投保时作物品质加成 -2，且每块成熟农田先减产 1 份。', 'kind': 'harvest_loss'},
    {'name': '旱情', 'desc': '未投保时作物成熟时间 +25%，手动施肥/浇水加速效果减半。', 'kind': 'growth_slow'},
    {'name': '暴雨积水', 'desc': '未投保时钓鱼判定 -4，空军率额外 +12%。', 'kind': 'fish_penalty'},
]
DISASTER_EFFECTS = {
    'growth_slow': {'growth_rate_add': 0.25, 'care_speedup_multiplier': 0.50},
    'harvest_loss': {'crop_quality_bonus_delta': -2, 'crop_yield_penalty': 1},
    'fish_penalty': {'fish_bonus_delta': -4, 'fish_empty_rate_add': 0.12},
}

WEATHERS = [
    ('晴天', '平平无奇，适合养老。', 0, 0), ('小雨', '作物产量略升。', 1, 0),
    ('和风', '风平浪静，种田和钓鱼都顺手。', 1, 1),
    ('暴雨', '鱼更活跃，田里有点泥。', 0, 1), ('大风', '鱼线有点飘。', 0, -1),
    ('丰收日', '作物额外丰收。', 1, 0), ('寒潮', '稀有鱼出没，作物无额外加成。', 0, 2),
]

FARM_EVENTS = [
    '猫猫帮你赶走了虫子，田里安静得像刚开完会。', '鹿路过啃了一口菜，又心虚地留下几粒种子。',
    '军需处路过巡田，夸你这块地很有后勤精神。', '雨后疯长，一片叶子支棱起来了。',
    '虫害来袭，但被你及时拍散。', '田里挖出一枚旧螺丝，似乎来自某辆退役坦克。',
    '牛牛路过踩歪了田埂，但土壤意外松软了。', '神秘商人留下了一包看不懂标签的种子。',
    '资产盘点发现漏记的收成。', '分团采购员说今天菜相不错。',
    '农场广播点名表扬你：摸鱼也要有纪律。', '铁血丰收旗在田边飘了一下。',
    '你认真除草，草认真装死。', '一阵风吹过，麦穗像在敬礼。',
    '后勤小队帮你搬了一趟筐。', '田里长出奇怪的辣椒，闻起来很有战斗力。',
    '隔壁鱼塘的水汽让作物精神不少。', '你发现一小块肥沃黑土。',
    '猫猫巡视完毕，批准这块地继续生产。', '鹿叼来一张“丰收许可证”。',
    '田边出现神秘脚印，看起来像军靴也像鸭掌。', '一只麻雀偷看了你的作业式种田流程。',
    '后勤账本上多了一行：今日表现稳定。', '小型彩虹落在田埂上。',
    '你把稻草人摆得很有威慑力。', '一块石头被你挪开，下面全是好土。',
    '风把旧战报吹进田里，作物读完更努力了。', '今天没有意外，这本身就是好事。',
    '远处传来训练声，作物假装自己也在出勤。', '你给田浇水，田回报你一点安心。',
    '田埂边的小旗被风吹直，看起来很像一次迷你阅兵。', '你检查排水沟，发现它今天比群聊还通畅。',
    '一只猫蹲在田边监工，表情像在审核预算。', '农田边的木牌被你擦亮，作物看起来更有归属感。',
    '你把土块敲碎，土块表示下次一定配合。', '远处传来集合号，叶子们整齐地抖了一下。',
    '你巡视一圈，没有发现虫害，发现自己有点像老干部。', '田里冒出一阵清新的泥土味，适合继续劳动。',
    '风从田垄穿过去，留下整齐的沙沙声。', '你给作物讲了一段战术课，作物沉默但看似听懂了。',
    '旁边的牌子写着“禁止摸鱼”，但鱼塘方向传来可疑水声。', '你把工具摆整齐，后勤精神在此刻具象化。',
    '一片叶子长得很有纪律，甚至像在站岗。', '土壤松软得刚刚好，适合让今天慢慢变好。',
    '你绕着农田走了一圈，确认每块地都还在认真上班。', '小风吹过，稻草人的帽子歪出一点威严。',
    '田边路过一队蚂蚁，纪律性强得令人沉默。', '你发现今天的田很安静，像一份没有 bug 的代码。',
]
FISH_LINE_BREAK_EVENTS = [
    '大鱼猛地一拽，鱼线啪地断开，本轮钓鱼没有收获。',
    '水下黑影拖着钩子一闪而过，鱼线断了，只剩你和风沉默对视。',
    '鱼竿猛弯，鱼线承受不住断开了，本轮空手而归。',
    '浮漂猛地下沉又弹起，鱼线留下最后一句“告辞”。',
    '你刚想发力，鱼线先一步下班了。',
    '鱼竿剧烈一抖，本轮只钓上来一声叹气。',
    '水面平静下来，仿佛刚才什么都没发生，除了鱼线。',
    '一阵大风配合水下拉扯，鱼线当场选择退休。',
]

FISH_EVENTS = [
    '大鱼上钩，鱼竿弯成了问号。', '你钓到一只旧靴子，它看起来资历很老。',
    '水面金光一闪，鱼群开始加班。', '鱼线差点断了，但你稳住了。',
    '钓上来一张旧战报，湿得很有历史感。', '鱼开始盯着你，局势一度反客为主。',
    '鹿把鱼竿叼走三秒，又假装无事发生地还回来。', '补给箱浮上水面，后勤味很重。',
    '你今天没有空军，值得写进小日记。', '风很大，但你依旧稳如老干部。',
    '水草缠住鱼钩，顺便送你一点材料。', '鱼群开会决定派一条代表上岸。',
    '一条鱼试图装作水草，被你识破。', '你钓到一枚螺丝，鱼塘成分复杂。',
    '传说鱼影掠过水面，大家都假装很冷静。', '猫猫在旁边监工，鱼不敢太嚣张。',
    '水面冒泡，像有人在底下开锅。', '你甩竿的姿势得到了空气认可。',
    '今日风向适合摸鱼，也适合真的钓鱼。', '一条小鱼带路，后面跟着更大的。',
    '你把耐心扔进水里，捞上来一条鱼。', '鱼钩钩住旧履带，历史沉甸甸。',
    '河面安静得像群里没人说话。', '你听见水里有“咕嘟”一声。',
    '神秘涟漪出现，鱼篓突然有了期待。', '一只鸭子路过，对你的技术表示中立。',
    '远征补给漂到岸边。', '鱼塘今日营业，欢迎后勤人员。',
    '你盯着浮漂太久，浮漂也开始盯你。', '水下闪过银光，像一枚小勋章。',
    '浮漂轻轻晃了一下，像是在试探你的耐心。', '岸边的猫看了你一眼，决定暂时不发表意见。',
    '你调整了一下鱼线，动作专业得让空气点头。', '水面掠过一圈波纹，像有人在下面开小会。',
    '鱼竿安静三秒后突然有了想法。', '你把鱼篓摆正，仪式感提升了 1 点。',
    '一只小鸟停在岸边，围观你的后勤摸鱼工作。', '水草晃了晃，像在给你发暗号。',
    '你听见远处有人训练，近处只有水声认真营业。', '鱼钩入水的声音很轻，像一次低调出勤。',
    '岸边泥土有点滑，你稳住了，姿势还算体面。', '水面反光刺眼，鱼群趁机假装不存在。',
    '你把耐心续上，浮漂也稍微认真了一点。', '一圈涟漪扩散开来，像鱼塘在刷新状态。',
    '旁边的鸭子路过，留下一个不太可信的战术建议。', '你感觉鱼就在附近，只是它还没想好台词。',
    '风把水面吹皱，像一张写满待办的纸。', '鱼竿微微发沉，你和水下开始短暂谈判。',
]
FISHING_SPOT_EVENTS = {
    '池塘': [
        '池塘边的浮萍轻轻分开，像给鱼钩让出一条小路。',
        '浅水里冒出一串小泡泡，入门钓点今天很配合。',
        '田边水车慢慢转着，鱼漂也跟着稳稳点头。',
        '一只青蛙跳上岸边石头，对你的抛竿姿势表示围观。',
        '池塘水面平得像后勤账本，偶尔被小鱼划出一条线。',
        '岸边草叶晃了一下，像在提醒你别太用力。',
        '小鱼在浅水区绕了一圈，像是在试探新来的钓手。',
        '池塘边的木牌吱呀一声，写着“稳定发挥也是发挥”。',
    ],
    '河湾': [
        '河湾回流轻轻打转，把鱼线带出一道弯弯的弧。',
        '水流从石缝间穿过，像在低声通报鱼群位置。',
        '河湾拐角泛起银光，一小群鱼顺流巡逻。',
        '漂来的树叶绕着浮漂转了一圈，像临时侦察兵。',
        '远处水声忽快忽慢，河湾今天有点活泼。',
        '鱼线被缓流轻轻牵走，你顺势调整了角度。',
        '河岸泥印很新，似乎刚有鹿来这里喝水。',
        '回水处忽然一沉，像有什么在下面换班。',
    ],
    '废弃码头': [
        '废弃码头的木桩晃了一下，水下像藏着旧补给。',
        '锈链碰到岸边，叮当一声，把鱼群吓得重新排队。',
        '水面漂来一小片油光，码头味和后勤味都很重。',
        '旧缆绳缠住鱼线片刻，你把它稳稳解开。',
        '码头阴影下闪过黑影，像一辆小坦克从水里路过。',
        '废木板下面冒出气泡，似乎有鱼在检查库存。',
        '一个破浮标撞上岸边，提醒你这里杂物也很多。',
        '码头尽头传来吱呀声，像旧时代在给你打拍子。',
    ],
    '深水区': [
        '深水区的浮漂猛地一顿，水下黑影慢慢掠过。',
        '寒意从鱼线传上来，像深处有什么正在观察你。',
        '远处水面忽然隆起又平复，大家都假装没看见。',
        '深水回声很低，鱼竿每一次颤动都显得更认真。',
        '银色涟漪从深处扩散，像一枚沉默的勋章。',
        '你感觉鱼线另一端不是鱼，是一场小型拉锯战。',
        '深水区风声变轻，浮漂却突然有了重量。',
        '水下传来沉闷一拽，你和未知大鱼短暂对峙。',
    ],
}
ENERGY_REWARD_EVENTS = {'后勤小队回来蹭饭，顺手帮你干了一点活。', '小型彩虹落在田埂上，今天适合许愿。', '一块石头被你挪开，下面全是好土。'}
RARE_EVENTS = ['农场流星雨擦过天边，今晚适合收藏。', '隐藏鱼塘短暂开放，只有老农能看见路。', '神秘商人打了个折又消失了。', '黄金麦穗在阳光下闪了一下。', '铁血锦鲤跃出水面，像在点名。']

FARM_EVENT_CHANCE = 0.35
FARM_RARE_EVENT_CHANCE = 0.05
FARM_EVENT_COIN_REWARD = 5
FARM_RARE_EVENT_COIN_REWARD = 3
COMMISSION_ENERGY_COIN_VALUE = 8
COMMISSION_DAILY_MULTIPLIER = 1.10
COMMISSION_PROCESSED_MULTIPLIER = 1.15
COMMISSION_WEEKLY_MULTIPLIER = 1.20
WEEKLY_COMMISSION_VERSION = 2
WEEKLY_COMMISSION_LEVEL_COUNTS = {
    1: (3, 5),
    2: (2, 4),
    3: (2, 3),
    4: (1, 2),
    5: (1, 2),
}
LOGISTICS_REWARD_POOL = 3000
LOGISTICS_REWARD_VALUE_RATE = 0.85
LOGISTICS_PARTICIPATION_REWARD = 60
LOGISTICS_TOP_REWARDS = (300, 180, 120)
LOGISTICS_TARGET_POOL = [
    ('小麦', 180), ('土豆', 150), ('番茄', 120), ('玉米', 100),
    ('鲫鱼', 120), ('鲤鱼', 100), ('鲈鱼', 70), ('螺丝', 70), ('旧战报', 45), ('补给箱', 25),
]
LOGISTICS_VALUE = {x['name']: int(x['value']) for x in CROPS + FISH + JUNK}
LOGISTICS_VALUE.update(FISH_KING_VALUES)
QUALITY_PREFIXES = ('极品', '精品', '优质')


def _fish_product_names() -> set[str]:
    return {str(x['name']) for x in FISH} | set(FISH_KING_VALUES)
QUALITY_MULTIPLIER = {'普通': 1.0, '优质': 1.5, '精品': 2.0, '极品': 2.5}
SKILL_EXP_PER_ACTION = 1
SKILL_LEVEL_THRESHOLDS = (0, 20, 45, 75, 110, 150, 195, 245, 300, 360, 430, 520, 630, 760, 910, 1080)
MAX_SKILL_LEVEL = len(SKILL_LEVEL_THRESHOLDS) - 1
NON_SPECIALIZED_SKILL_LEVEL_CAP = 10
SPECIALIZATION_BONUS_EVERY = 2
PLANTING_GROWTH_REDUCTION_PER_LEVEL = 0.012
MAX_GROWTH_REDUCTION_RATE = 0.35

class _StateLock:
    def __enter__(self):
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        self._fh = LOCK_PATH.open('a+', encoding='utf-8')
        fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)
        return self
    def __exit__(self, exc_type, exc, tb):
        try: fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally: self._fh.close()


class FarmStateError(RuntimeError):
    pass


def _empty() -> dict[str, Any]:
    return {'version': 1, 'users': {}, 'global': {}}


def _invalid_state_path() -> Path:
    stamp = beijing_now().strftime('%Y%m%d-%H%M%S')
    return STATE_PATH.with_name(f'{STATE_PATH.name}.invalid-{stamp}')


def _load() -> dict[str, Any]:
    if not STATE_PATH.exists():
        return _empty()
    try:
        data = json.loads(STATE_PATH.read_text(encoding='utf-8'))
    except Exception as exc:
        try:
            _invalid_state_path().write_bytes(STATE_PATH.read_bytes())
        except Exception:
            pass
        raise FarmStateError('铁血农场状态文件读取失败，已停止本次写入以保护玩家数据。') from exc
    if not isinstance(data, dict) or not isinstance(data.get('users'), dict) or not isinstance(data.get('global', {}), dict):
        try:
            _invalid_state_path().write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        except Exception:
            pass
        raise FarmStateError('铁血农场状态文件结构异常，已停止本次写入以保护玩家数据。')
    return data


def _save(data: dict[str, Any]) -> None:
    state_parent = STATE_PATH.parent
    state_parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='ironblood_farm.', suffix='.tmp', dir=str(state_parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.write('\n')
        os.replace(tmp, STATE_PATH)
    finally:
        try:
            if os.path.exists(tmp): os.unlink(tmp)
        except Exception: pass


def _rng_for(*parts: str) -> random.Random:
    seed = hashlib.sha256('|'.join(parts).encode('utf-8')).hexdigest()
    return random.Random(int(seed[:16], 16))


def _today() -> str:
    return beijing_date_str()


def _season_key(today: str | None = None) -> str:
    month = int(str(today or _today())[5:7])
    if month in {2, 3, 4}:
        return 'spring'
    if month in {5, 6, 7}:
        return 'summer'
    if month in {8, 9, 10}:
        return 'autumn'
    return 'winter'


def _seasonal_fish_king(today: str | None = None) -> dict[str, Any]:
    return dict(SEASONAL_FISH_KINGS[_season_key(today)])


def _weather(today: str) -> tuple[str, str, int, int]:
    rng = _rng_for('weather', today)
    return rng.choice(WEATHERS)


def _festival(today: str) -> str:
    now = beijing_now()
    md = today[5:]
    if md in {'01-01', '10-01'}:
        return '节日补给：随机事件更容易给小惊喜。'
    if today.endswith('-01'):
        return '月初军需：后勤处发布月初采购公告，但农场币不做倍数结算。'
    if now.weekday() >= 5:
        return '周末摸鱼：钓鱼稀有感略升。'
    if today.endswith('-01'):
        return '月初军需：订单农场币更受重视。'
    return '无特殊节日。'


def _festival_for_date(day: datetime) -> str:
    today = day.date().isoformat()
    md = today[5:]
    if md in {'01-01', '10-01'}:
        return '节日补给：随机事件更容易给小惊喜。'
    if today.endswith('-01'):
        return '月初军需：后勤处发布月初采购公告，但农场币不做倍数结算。'
    if day.weekday() >= 5:
        return '周末摸鱼：钓鱼稀有感略升。'
    if today.endswith('-01'):
        return '月初军需：订单农场币更受重视。'
    return '无特殊节日。'


def _bonus_text(crop_bonus: int, fish_bonus: int) -> str:
    parts = []
    if int(crop_bonus or 0):
        parts.append(f'作物{int(crop_bonus):+d}')
    if int(fish_bonus or 0):
        parts.append(f'钓鱼{int(fish_bonus):+d}')
    return '｜'.join(parts) if parts else '无加成'


FARM_TV_TIP = '提示：小雨/暴雨自动浇水；周末钓鱼稀有感略升。'


def _farm_tv_rows() -> list[dict[str, str]]:
    start = beijing_now()
    rows: list[dict[str, str]] = []
    for offset in range(3):
        day = start + timedelta(days=offset)
        date_key = day.date().isoformat()
        weather, desc, crop_bonus, fish_bonus = _weather(date_key)
        rows.append({
            'label': '今天' if offset == 0 else '明天' if offset == 1 else '后天',
            'date': day.strftime('%m-%d'),
            'weather': str(weather),
            'desc': str(desc),
            'bonus': _bonus_text(crop_bonus, fish_bonus),
            'festival': _festival_for_date(day),
        })
    return rows


def _farm_tv() -> str:
    rows = _farm_tv_rows()
    today = rows[0] if rows else {}
    host_lines = [
        '各位农场主早上好，后勤频道开始播报。',
        f"今天{today.get('weather', '')}：{today.get('desc', '')}",
        f"今日重点：{today.get('bonus', '无加成')}。{today.get('festival', '')}",
    ]
    try:
        media_path = render_farm_tv_image(rows, headline='铁血农场电视｜后勤频道', host_lines=host_lines, footer=FARM_TV_TIP)
    except Exception:
        media_path = ''
    if media_path:
        return f'MEDIA:{media_path}'
    return '农场电视暂时无信号，请稍后再试。'


def _strip_bot_at(text: str, ctx: dict[str, Any]) -> str:
    result = str(text or '').strip()
    for seg in ctx.get('message_segments', []) or []:
        if not isinstance(seg, dict) or seg.get('type') != 'at':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        qq = str(data.get('qq') or '').strip()
        if qq in BOT_QQ_IDS:
            for token in (str(data.get('name') or ''), qq, str(data.get('display') or '')):
                if token.strip():
                    result = result.replace(f'@{token.strip()}', '').strip()
    return result


def _display_name(ctx: dict[str, Any], user_id: str) -> str:
    for key in ('sender_card', 'card', 'display_name', 'sender_name', 'nickname'):
        value = str((ctx or {}).get(key) or '').strip()
        if value and value != str(user_id or '').strip():
            return value[:40]
    return str(user_id or '农场主')[:40]


def _safe_positive_int(value: Any, default: int) -> int:
    try:
        parsed = int(value)
        return parsed if parsed > 0 else int(default)
    except Exception:
        return int(default)


def _safe_nonnegative_int(value: Any, default: int = 0) -> int:
    try:
        return max(0, int(value))
    except Exception:
        return max(0, int(default))


def _split_trailing_count(arg: str, *, default: int = 1, max_count: int = 99) -> tuple[str, int]:
    raw = str(arg or '').strip()
    if not raw:
        return '', max(1, min(max_count, int(default or 1)))
    m = re.match(r'^(?P<name>.+?)(?:\s*[×xX*]\s*|\s+)(?P<count>\d{1,3})$', raw)
    if not m:
        return raw, max(1, min(max_count, int(default or 1)))
    return m.group('name').strip(), max(1, min(max_count, int(m.group('count'))))


def _starter_fields(count: int = INITIAL_FIELDS) -> list[dict[str, Any]]:
    return [{'slot': idx, 'crop': '', 'seed': '', 'planted_at': '', 'ready_at': ''} for idx in range(1, max(1, int(count)) + 1)]


def _normalize_buildings(u: dict[str, Any]) -> dict[str, int]:
    raw = u.get('buildings') if isinstance(u.get('buildings'), dict) else {}
    buildings: dict[str, int] = {}
    for name, spec in BUILDINGS.items():
        buildings[name] = max(0, min(int(spec.get('max', 0) or 0), _safe_nonnegative_int(raw.get(name), 0)))
    u['buildings'] = buildings
    return buildings


def _building_level(u: dict[str, Any], name: str) -> int:
    return int(_normalize_buildings(u).get(name, 0) or 0)


def _normalize_house(u: dict[str, Any]) -> dict[str, Any]:
    raw = u.get('house') if isinstance(u.get('house'), dict) else {}
    raw_furniture = raw.get('furniture') if isinstance(raw.get('furniture'), dict) else {}
    furniture = {}
    for slot, item_name in raw_furniture.items():
        name = str(item_name or '').strip()
        spec = FURNITURE.get(name)
        if spec and str(spec.get('slot')) == str(slot):
            furniture[str(slot)] = name
    house = {
        'furniture': furniture,
    }
    u['house'] = house
    return house


def _house_furniture(u: dict[str, Any]) -> dict[str, str]:
    furniture = _normalize_house(u).setdefault('furniture', {})
    return furniture if isinstance(furniture, dict) else {}


def _house_slot_capacity(u: dict[str, Any]) -> int:
    return HOUSE_BASE_SLOTS + _building_level(u, '农场小屋')


def _energy_recover_seconds(u: dict[str, Any]) -> int:
    level = _building_level(u, '农场小屋')
    rate = max(HOUSE_MIN_ENERGY_RECOVER_RATE, 1.0 - level * HOUSE_ENERGY_RECOVER_REDUCTION_RATE)
    return max(1, int(ENERGY_RECOVER_SECONDS * rate))


def _specialization(u: dict[str, Any]) -> str:
    value = str(u.get('specialization') or '').strip()
    value = SPECIALIZATION_ALIASES.get(value, value)
    if value not in SPECIALIZATIONS:
        value = ''
    u['specialization'] = value
    return value


def _daily_disaster(uid: str, today: str | None = None) -> dict[str, str]:
    date_key = today or _today()
    weather_name = _weather(date_key)[0]
    disaster_by_kind = {str(item.get('kind')): item for item in DISASTERS}
    none = disaster_by_kind['none']
    pools: dict[str, tuple[list[dict[str, str]], list[int]]] = {
        '晴天': ([none, disaster_by_kind['growth_slow']], [45, 55]),
        '小雨': ([none, disaster_by_kind['harvest_loss']], [80, 20]),
        '暴雨': ([none, disaster_by_kind['fish_penalty']], [25, 75]),
        '大风': ([none], [1]),
        '丰收日': ([none, disaster_by_kind['harvest_loss']], [55, 45]),
        '寒潮': ([none], [1]),
    }
    choices, weights = pools.get(weather_name, ([none], [1]))
    rng = _rng_for('farm_disaster', str(uid or ''), date_key, weather_name)
    disaster = dict(rng.choices(choices, weights=weights, k=1)[0])
    disaster['weather'] = weather_name
    return disaster


def _has_insurance_today(u: dict[str, Any]) -> bool:
    return str(u.get('insurance_date') or '') == _today()


def _insurance_cost(u: dict[str, Any]) -> int:
    return max(6, 12 - _building_level(u, '保险站') * 2)


def _disaster_penalty_active(uid: str, u: dict[str, Any], kind: str) -> bool:
    disaster = _daily_disaster(uid)
    if str(disaster.get('kind') or '') != kind:
        return False
    if _has_insurance_today(u):
        return False
    if kind == 'growth_slow' and _building_level(u, '温室') >= 2:
        return False
    return True


def _new_user(uid: str, name: str) -> dict[str, Any]:
    return {
        'user_id': uid, 'name': name, 'farm_coins': INITIAL_FARM_COINS, 'energy_date': '', 'energy': DAILY_ENERGY, 'energy_updated_at': beijing_iso(),
        'inventory_migrated_to_warehouse': True, 'fields': _starter_fields(), 'dex': {}, 'stats': {}, 'buffs': {}, 'permanent': {},
        'buildings': {}, 'house': {}, 'specialization': '', 'npc_commission': {}, 'npc_meta': {}, 'insurance_date': '',
        'terrain': 'valley', 'terrain_free_changes': NEW_USER_FREE_TERRAIN_CHANGES,
        'title': '新手农夫', 'order': {}, 'withdraw_daily': {}, 'created_at': beijing_iso(), 'updated_at': beijing_iso(),
    }


def _normalize_fields(u: dict[str, Any]) -> list[dict[str, Any]]:
    raw = u.get('fields') if isinstance(u.get('fields'), list) else []
    fields: list[dict[str, Any]] = []
    for idx, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            item = {}
        fields.append({
            'slot': _safe_positive_int(item.get('slot'), idx),
            'crop': str(item.get('crop') or ''),
            'seed': str(item.get('seed') or ''),
            'planted_at': str(item.get('planted_at') or ''),
            'ready_at': str(item.get('ready_at') or ''),
            'base_ready_at': str(item.get('base_ready_at') or ''),
            'care_speedups': [str(v) for v in item.get('care_speedups', []) if str(v) in {'施肥', '浇水'}] if isinstance(item.get('care_speedups'), list) else [],
            'last_crop': str(item.get('last_crop') or ''),
            'last_family': str(item.get('last_family') or ''),
            'same_crop_streak': _safe_positive_int(item.get('same_crop_streak'), 0),
            'rotation_streak': _safe_positive_int(item.get('rotation_streak'), 1),
            'rotation_bonus': bool(item.get('rotation_bonus', False)),
            'disease_chance': max(0.0, min(CONTINUOUS_CROP_DISEASE_MAX, float(item.get('disease_chance') or 0.0))),
            'continuous_yield_penalty': min(CONTINUOUS_CROP_YIELD_PENALTY_MAX, _safe_positive_int(item.get('continuous_yield_penalty'), 0)),
            'reminder_group_id': str(item.get('reminder_group_id') or ''),
            'reminder_user_id': str(item.get('reminder_user_id') or ''),
            'reminder_requested_at': str(item.get('reminder_requested_at') or ''),
            'reminder_sent_at': str(item.get('reminder_sent_at') or ''),
        })
    if not fields:
        fields = _starter_fields()
    fields = sorted(fields, key=lambda x: _safe_positive_int(x.get('slot'), 0))[:MAX_FIELDS]
    for idx, field in enumerate(fields, start=1):
        field['slot'] = idx
    u['fields'] = fields
    return fields


def _user(data: dict[str, Any], uid: str, name: str, *, initialize: bool = True) -> dict[str, Any]:
    users = data.setdefault('users', {})
    is_new = not isinstance(users.get(uid), dict)
    u = users.get(uid) if isinstance(users.get(uid), dict) else _new_user(uid, name)
    u['name'] = name or u.get('name') or uid
    if is_new:
        u['starter_seeds_granted'] = False
        u['terrain_free_changes'] = NEW_USER_FREE_TERRAIN_CHANGES
        u['farm_initialized'] = False
    else:
        u['terrain_free_changes'] = max(0, int(u.get('terrain_free_changes', 0) or 0))
        if 'farm_initialized' not in u:
            u['farm_initialized'] = True
    if initialize:
        u['farm_initialized'] = True
    u['terrain'] = str(u.get('terrain') or 'valley') if str(u.get('terrain') or 'valley') in TERRAIN_LABELS else 'valley'
    u['farm_coins'] = max(0, int(u.get('farm_coins', 0) or 0))
    _migrate_inventory_to_warehouse(uid, u)
    _normalize_fields(u)
    _normalize_buildings(u)
    _normalize_house(u)
    _specialization(u)
    _ensure_starter_seeds(uid, u)
    _repair_dex_from_warehouse(uid, u)
    _refresh_daily_and_recover_energy(u)
    users[uid] = u
    return u


def _split_quality_name(name: str) -> tuple[str, str]:
    text = str(name or '').strip()
    for prefix in QUALITY_PREFIXES:
        if text.startswith(prefix):
            base = text[len(prefix):]
            if base in CROP_BY_NAME or base in _fish_product_names():
                return prefix, base
    return '普通', text


def _quality_item_name(base_name: str, quality: str) -> str:
    q = str(quality or '普通')
    return str(base_name or '') if q == '普通' else f'{q}{base_name}'


def _farm_item_id(name: str) -> str:
    text = str(name or '').strip()
    quality, base = _split_quality_name(text)
    if text in SEED_NAMES:
        return f'farm:seed:{_seed_crop_name(text)}'
    if text in MUTATION_VALUES:
        return f'farm:cropm:{text}'
    if base in CROP_BY_NAME:
        return f'farm:crop:{base}' if quality == '普通' else f'farm:cropq:{quality}:{base}'
    if base in _fish_product_names():
        return f'farm:fish:{base}' if quality == '普通' else f'farm:fishq:{quality}:{base}'
    if text in {str(x['name']) for x in JUNK}:
        return f'farm:junk:{text}'
    return f'farm:item:{text}'


def _warehouse_count(user_id: str, name: str) -> int:
    return warehouse_item_count(user_id, _farm_item_id(name))


def _is_base_product_name(name: str) -> bool:
    base = _split_quality_name(name)[1]
    return base in CROP_BY_NAME or base in _fish_product_names() or base in {str(x['name']) for x in JUNK} or base in PROCESSED_PRODUCTS or str(name or '').strip() in MUTATION_VALUES


def _dex_kind_for_product_name(name: str) -> str:
    quality, base = _split_quality_name(name)
    if base in CROP_BY_NAME:
        return '作物'
    if base in _fish_product_names():
        return '鱼类'
    if quality == '普通' and str(name or '').strip() in {str(x['name']) for x in JUNK}:
        return '杂物'
    if quality == '普通' and str(name or '').strip() in PROCESSED_PRODUCTS:
        return '加工品'
    if quality == '普通' and str(name or '').strip() in MUTATION_VALUES:
        return '变异作物'
    return ''


def _repair_dex_from_warehouse(user_id: str, u: dict[str, Any]) -> bool:
    dex = u.setdefault('dex', {})
    if not isinstance(dex, dict):
        dex = {}
        u['dex'] = dex
    changed = False
    for name, count in _farm_warehouse_items(user_id, include_special=True).items():
        kind = _dex_kind_for_product_name(name)
        if not kind:
            continue
        bucket = dex.setdefault(kind, {})
        if not isinstance(bucket, dict):
            bucket = {}
            dex[kind] = bucket
            changed = True
        existing = int(bucket.get(name, 0) or 0)
        if existing <= 0:
            bucket[name] = max(1, int(count or 1))
            changed = True
    return changed


def _warehouse_count_base(user_id: str, base_name: str) -> int:
    base = _split_quality_name(base_name)[1]
    if not _is_base_product_name(base):
        return 0
    return sum(count for name, count in _farm_warehouse_items(user_id).items() if _split_quality_name(name)[1] == base and _is_base_product_name(name))


def _warehouse_base_remove_plan(user_id: str, base_amounts: dict[str, int]) -> dict[str, int]:
    quality_order = {'普通': 0, '优质': 1, '精品': 2, '极品': 3}
    available: dict[str, list[dict[str, Any]]] = {}
    for name, count in _farm_warehouse_items(user_id).items():
        quality, item_base = _split_quality_name(name)
        if not _is_base_product_name(name) or int(count or 0) <= 0:
            continue
        available.setdefault(item_base, []).append({'quality': quality, 'name': name, 'count': int(count)})
    for rows in available.values():
        rows.sort(key=lambda row: (quality_order.get(str(row.get('quality') or ''), 9), str(row.get('name') or '')))
    removes: dict[str, int] = {}
    for requested_name, requested_amount in base_amounts.items():
        need = max(0, int(requested_amount or 0))
        if need <= 0:
            continue
        base = _split_quality_name(requested_name)[1]
        if not _is_base_product_name(base):
            raise WarehouseError('not a farm product')
        for row in available.get(base, []):
            count = max(0, int(row.get('count', 0) or 0))
            take = min(need, count)
            if take <= 0:
                continue
            item_id = _farm_item_id(str(row.get('name') or ''))
            removes[item_id] = int(removes.get(item_id, 0) or 0) + take
            row['count'] = count - take
            need -= take
            if need <= 0:
                break
        if need > 0:
            raise WarehouseError('insufficient base items')
    return removes


def _warehouse_remove_bases(user_id: str, base_amounts: dict[str, int], *, reason: str = 'ironblood_farm') -> dict[str, int]:
    removes = _warehouse_base_remove_plan(user_id, base_amounts)
    if removes:
        warehouse_apply_changes(user_id, removes=removes, reason=reason)
    return removes


def _warehouse_remove_base(user_id: str, base_name: str, amount: int, *, reason: str = 'ironblood_farm') -> dict[str, int]:
    return _warehouse_remove_bases(user_id, {base_name: max(0, int(amount or 0))}, reason=reason)


def _warehouse_add(user_id: str, name: str, amount: int, *, source: str = 'ironblood_farm') -> None:
    if int(amount or 0) <= 0:
        return
    warehouse_apply_changes(user_id, adds={_farm_item_id(name): int(amount)}, source=source)


def _warehouse_remove(user_id: str, name: str, amount: int, *, reason: str = 'ironblood_farm') -> bool:
    if int(amount or 0) <= 0:
        return True
    try:
        warehouse_apply_changes(user_id, removes={_farm_item_id(name): int(amount)}, reason=reason)
        return True
    except WarehouseError:
        return False


def _supply_crate_reward(rng: Any | None = None) -> tuple[str, int, str]:
    picker = rng or random.SystemRandom()
    row = picker.choices(SUPPLY_CRATE_LOOT_TABLE, weights=[int(item['weight']) for item in SUPPLY_CRATE_LOOT_TABLE], k=1)[0]
    name = str(picker.choice(tuple(row['items'])))
    return name, int(row['count']), str(row['label'])


def _farm_warehouse_items(user_id: str, *, include_special: bool = False) -> dict[str, int]:
    try:
        row = warehouse_get(user_id)
    except WarehouseError:
        return {}
    items = row.get('items') if isinstance(row.get('items'), dict) else {}
    out: dict[str, int] = {}
    for item_id, rec in items.items():
        item_id = str(item_id or '').strip()
        if not item_id.startswith('farm:') or not isinstance(rec, dict):
            continue
        category = warehouse_item_category(item_id)
        if category == SPECIAL_WAREHOUSE_CATEGORY and not include_special:
            continue
        if category not in {FARM_WAREHOUSE_CATEGORY, SPECIAL_WAREHOUSE_CATEGORY}:
            continue
        count = int(rec.get('count', 0) or 0)
        if count > 0:
            out[str(warehouse_item_label(item_id))] = count
    return out


def _migrate_inventory_to_warehouse(user_id: str, u: dict[str, Any]) -> None:
    inv = u.get('inventory') if isinstance(u.get('inventory'), dict) else {}
    if not inv and u.get('inventory_migrated_to_warehouse'):
        return
    for name, amount in list(inv.items()):
        try:
            count = int(amount or 0)
        except Exception:
            count = 0
        if count > 0:
            _warehouse_add(user_id, str(name), count, source='ironblood_farm_inventory_migration')
    u['inventory'] = {}
    u['inventory_migrated_to_warehouse'] = True


def _has_planted_fields(u: dict[str, Any]) -> bool:
    return any(str(field.get('crop') or '') for field in _normalize_fields(u))


def _has_farm_activity(u: dict[str, Any]) -> bool:
    stats = u.get('stats') if isinstance(u.get('stats'), dict) else {}
    return any(int(v or 0) > 0 for v in stats.values() if isinstance(v, int | float)) or _has_planted_fields(u)


def _ensure_starter_seeds(user_id: str, u: dict[str, Any]) -> None:
    if not u.get('starter_seeds_granted'):
        for name, count in STARTER_SEEDS.items():
            _warehouse_add(user_id, name, count, source='ironblood_farm_starter_seeds')
        u['starter_seeds_granted'] = True
        return
    if u.get('starter_seeds_remediated'):
        return
    has_any_seed = any(_warehouse_count(user_id, name) > 0 for name in STARTER_SEEDS)
    has_any_farm_item = bool(_farm_warehouse_items(user_id))
    if not has_any_seed and not has_any_farm_item and not _has_farm_activity(u):
        for name, count in STARTER_SEEDS.items():
            _warehouse_add(user_id, name, count, source='ironblood_farm_starter_seed_remediation')
        u['starter_seeds_remediated'] = True


def _stat(u: dict[str, Any], key: str, amount: int = 1) -> None:
    stats = u.setdefault('stats', {})
    stats[key] = int(stats.get(key, 0) or 0) + amount


def _skill_exp(u: dict[str, Any], skill: str) -> int:
    skills = u.setdefault('skills', {})
    if skill == 'crafting' and 'crafting' not in skills and 'processing' in skills:
        skills['crafting'] = skills.get('processing')
    exp = _safe_nonnegative_int(skills.get(skill, 0), 0)
    skills[skill] = exp
    return exp


def _skill_level_from_exp(exp: int) -> int:
    value = max(0, int(exp or 0))
    level = 0
    for idx, threshold in enumerate(SKILL_LEVEL_THRESHOLDS):
        if value >= int(threshold):
            level = idx
        else:
            break
    return min(MAX_SKILL_LEVEL, level)


def _specialized_skill(u: dict[str, Any]) -> str:
    return SPECIALIZATION_SKILL.get(_specialization(u), '')


def _skill_level_cap(u: dict[str, Any], skill: str) -> int:
    return MAX_SKILL_LEVEL if _specialized_skill(u) == skill else NON_SPECIALIZED_SKILL_LEVEL_CAP


def _effective_skill_level(u: dict[str, Any], skill: str) -> int:
    return min(_skill_level_from_exp(_skill_exp(u, skill)), _skill_level_cap(u, skill))


def _skill_level(u: dict[str, Any], skill: str) -> int:
    return _effective_skill_level(u, skill)


def _gain_skill(u: dict[str, Any], skill: str, amount: int = SKILL_EXP_PER_ACTION) -> tuple[int, int]:
    skills = u.setdefault('skills', {})
    gained = max(0, int(amount or 0))
    if gained and _specialized_skill(u) == skill:
        progress = int(u.get('specialization_bonus_progress', 0) or 0) + gained
        bonus = progress // SPECIALIZATION_BONUS_EVERY
        u['specialization_bonus_progress'] = progress % SPECIALIZATION_BONUS_EVERY
        gained += bonus
    exp = _skill_exp(u, skill) + gained
    skills[skill] = exp
    return exp, _effective_skill_level(u, skill)


def _skill_text(u: dict[str, Any]) -> str:
    parts: list[str] = []
    focused = _specialized_skill(u)
    for key in ('planting', 'fishing', 'logistics', 'crafting'):
        exp = _skill_exp(u, key)
        level = _skill_level(u, key)
        mark = '*' if key == focused else ''
        parts.append(f'{SKILL_LABELS[key]}Lv{level}{mark}({exp})')
    return '｜'.join(parts)


def _crop_unlock_level(crop_name: str) -> int:
    return int(CROP_PLANTING_LEVEL_UNLOCKS.get(str(crop_name or ''), 0) or 0)


def _crop_unlock_text(crop_name: str) -> str:
    level = _crop_unlock_level(crop_name)
    return f'种植Lv{level}' if level > 0 else '无门槛'


def _crop_unlock_block_reason(u: dict[str, Any], crop_name: str) -> str:
    level = _crop_unlock_level(crop_name)
    if level <= 0:
        return ''
    current_level = _skill_level(u, 'planting')
    if current_level >= level:
        return ''
    return f'{crop_name} 需要种植Lv{level}解锁；当前种植Lv{current_level}。'


def _growth_reduction_rate(planting_level: int) -> float:
    return min(MAX_GROWTH_REDUCTION_RATE, max(0, int(planting_level or 0)) * PLANTING_GROWTH_REDUCTION_PER_LEVEL)


def _growth_minutes_for(crop_name: str, planting_level: int) -> int:
    base = int(CROP_GROW_MINUTES.get(crop_name, 30))
    return max(1, int(base * (1 - _growth_reduction_rate(planting_level))))


def _growth_minutes_for_user(crop_name: str, planting_level: int, uid: str, u: dict[str, Any]) -> int:
    minutes = _growth_minutes_for(crop_name, planting_level)
    rate = 1.0 - _building_level(u, '温室') * 0.05
    if _disaster_penalty_active(uid, u, 'growth_slow'):
        rate += float(DISASTER_EFFECTS['growth_slow']['growth_rate_add'])
    minutes = max(1, int(minutes * max(0.40, rate)))
    return max(1, minutes)


def _growth_speed_text(base_minutes: int, minutes: int, planting_level: int) -> str:
    rate_percent = _growth_reduction_rate(planting_level) * 100
    if rate_percent <= 0:
        return f'成熟时间：{base_minutes}分钟。'
    return f'成熟时间：-{rate_percent:.1f}%（{base_minutes}→{minutes}分钟）。'


def _choose_quality(skill_level: int, bonus: int = 0) -> str:
    # 回调：提升高等级/鱼饵/打窝/鱼竿对高品质的影响，但避免旧版失控飙升。
    level = max(0, int(skill_level or 0))
    extra = max(0, int(bonus or 0))
    level_tier = min(8, level // 2)
    extra_tier = min(10, extra // 2)
    normal_drop = level_tier * 3 + extra_tier * 5
    weights = {
        '普通': max(24, 90 - normal_drop),
        '优质': 8 + level_tier * 2 + extra_tier * 4,
        '精品': 1 + level_tier + max(0, extra_tier - 1) * 2,
        '极品': max(1, 1 + (level_tier // 3) + (extra_tier // 2)),
    }
    return random.SystemRandom().choices(list(weights), weights=list(weights.values()), k=1)[0]


def _quality_value(name: str, base_value: int) -> int:
    quality, _ = _split_quality_name(name)
    return max(1, int(round(int(base_value or 1) * float(QUALITY_MULTIPLIER.get(quality, 1.0)))))


def _dex(u: dict[str, Any], kind: str, name: str) -> bool:
    dex = u.setdefault('dex', {})
    bucket = dex.setdefault(kind, {})
    first = not bucket.get(name)
    bucket[name] = int(bucket.get(name, 0) or 0) + 1
    return first


def _dex_name_sort_key(kind: str, name: str) -> tuple[int, int, int, str]:
    text = str(name or '').strip()
    quality, base = _split_quality_name(text)
    quality_rank = {'普通': 0, '优质': 1, '精品': 2, '极品': 3}.get(quality, 9)
    crop_order = {str(item['name']): idx for idx, item in enumerate(CROPS)}
    fish_order = {str(item['name']): idx for idx, item in enumerate(FISH)}
    junk_order = {str(item['name']): idx for idx, item in enumerate(JUNK)}
    if kind == '作物' and base in crop_order:
        return (0, crop_order[base], quality_rank, text)
    if kind == '鱼类':
        if base in fish_order:
            return (0, fish_order[base], quality_rank, text)
        if text in FISH_KING_ORDER:
            return (1, FISH_KING_ORDER[text], 0, text)
    if kind == '杂物' and base in junk_order:
        return (0, junk_order[base], quality_rank, text)
    return (9, 9999, quality_rank, text)


def _dex_names_by_kind(u: dict[str, Any]) -> dict[str, list[str]]:
    dex = u.get('dex', {}) if isinstance(u.get('dex'), dict) else {}
    rows: dict[str, list[str]] = {}
    for kind in DEX_DISPLAY_KINDS:
        bucket = dex.get(kind) if isinstance(dex.get(kind), dict) else {}
        rows[kind] = sorted((str(name) for name in bucket.keys()), key=lambda name: _dex_name_sort_key(kind, name))
    for kind, bucket in sorted(dex.items()):
        if kind in rows or not isinstance(bucket, dict):
            continue
        kind_text = str(kind)
        rows[kind_text] = sorted((str(name) for name in bucket.keys()), key=lambda name: _dex_name_sort_key(kind_text, name))
    return rows


def _dex_total(u: dict[str, Any]) -> int:
    return sum(len(names) for names in _dex_names_by_kind(u).values())


def _choose_weighted(items: list[dict[str, Any]], bonus: int = 0) -> dict[str, Any]:
    weighted = []
    for item in items:
        w = int(item['weight'])
        if w <= 4:
            w += max(0, bonus)
        weighted.append(max(1, w))
    return random.SystemRandom().choices(items, weights=weighted, k=1)[0]


def _parse_dt(value: Any) -> datetime | None:
    try:
        text = str(value or '').strip()
        if not text:
            return None
        return datetime.fromisoformat(text)
    except Exception:
        return None


def _refresh_daily_and_recover_energy(u: dict[str, Any]) -> None:
    now = beijing_now()
    today = _today()
    current = max(0, min(DAILY_ENERGY, int(u.get('energy', DAILY_ENERGY) or 0)))
    if u.get('energy_date') != today:
        u['energy_date'] = today
        current = DAILY_ENERGY
        buffs = u.setdefault('buffs', {})
        buffs.pop('lucky_bucket', None)
        buffs.pop('auto_care_used', None)
        buffs.pop('auto_care_ready', None)
        buffs.pop('auto_care_date', None)
        buffs.pop('auto_care_uses_left', None)
        buffs.pop('energy_drink_date', None)
        buffs.pop('energy_drink_uses', None)
        u['energy_updated_at'] = now.isoformat(timespec='seconds')
    else:
        updated_at = _parse_dt(u.get('energy_updated_at')) or now
        if current < DAILY_ENERGY:
            elapsed = max(0, int((now - updated_at).total_seconds()))
            gained = elapsed // _energy_recover_seconds(u)
            if gained > 0:
                current = min(DAILY_ENERGY, current + gained)
                updated_at = updated_at + timedelta(seconds=gained * _energy_recover_seconds(u))
        else:
            updated_at = now
        u['energy_updated_at'] = updated_at.isoformat(timespec='seconds')
    u['energy'] = current


def _add_energy(u: dict[str, Any], amount: int = 1) -> int:
    _refresh_daily_and_recover_energy(u)
    before = int(u.get('energy', 0) or 0)
    u['energy'] = min(DAILY_ENERGY, before + max(0, int(amount or 0)))
    if int(u.get('energy', 0) or 0) >= DAILY_ENERGY:
        u['energy_updated_at'] = beijing_now().isoformat(timespec='seconds')
    return int(u.get('energy', 0) or 0) - before


def _energy_next_recover_text(u: dict[str, Any]) -> str:
    current = int(u.get('energy', 0) or 0)
    if current >= DAILY_ENERGY:
        return '已满'
    updated_at = _parse_dt(u.get('energy_updated_at')) or beijing_now()
    next_at = updated_at + timedelta(seconds=_energy_recover_seconds(u))
    seconds = max(0, int((next_at - beijing_now()).total_seconds()))
    minutes = max(1, (seconds + 59) // 60)
    return f'约 {minutes} 分钟后 +1'


def _consume_energy(u: dict[str, Any], amount: int = 1) -> bool:
    _refresh_daily_and_recover_energy(u)
    before = int(u.get('energy', 0) or 0)
    if before < amount:
        return False
    after = max(0, before - int(amount or 0))
    u['energy'] = after
    if before >= DAILY_ENERGY and after < DAILY_ENERGY:
        u['energy_updated_at'] = beijing_now().isoformat(timespec='seconds')
    return True


def _title(u: dict[str, Any]) -> str:
    s = u.setdefault('stats', {})
    dex_count = _dex_total(u)
    title = '新手农夫'
    streak = int(s.get('order_streak', 0) or 0)
    if int(s.get('orders_done', 0)) >= 7: title = '后勤模范'
    if streak >= 3: title = '连续履约人'
    if streak >= 7: title = '委托连胜王'
    if int(s.get('legendary_fish', 0)) > 0: title = '铁血钓王'
    if int(s.get('farm_coins_earned', 0)) >= 1000: title = '后勤富农'
    if dex_count >= 20: title = '图鉴收藏家'
    if int(s.get('golden_wheat', 0)) > 0: title = '黄金麦田主'
    if int(s.get('crop_mutations', 0)) >= 3: title = '变异农艺师'
    if int(s.get('continuous_crops', 0)) >= 5: title = '连作赌徒'
    if int(s.get('rotation_bonus', 0)) >= 8: title = '轮作规划师'
    if int(s.get('building_upgrades', 0)) >= 5: title = '农场工程师'
    if int(s.get('npc_commissions_done', 0)) >= 10: title = '剧情跑腿王'
    u['title'] = title
    return title


def _daily_withdraw_left(u: dict[str, Any]) -> int:
    today = _today()
    daily = u.setdefault('withdraw_daily', {})
    if daily.get('date') != today:
        daily.clear(); daily['date'] = today; daily['withdrawn_merit'] = 0
    return max(0, DAILY_WITHDRAW_MERIT_CAP - int(daily.get('withdrawn_merit', 0) or 0))


def _farm_coin_balance(u: dict[str, Any]) -> int:
    u['farm_coins'] = max(0, int(u.get('farm_coins', 0) or 0))
    return int(u['farm_coins'])


def _add_farm_coins(u: dict[str, Any], amount: int, *, count_as_earned: bool = True) -> int:
    amt = max(0, int(amount or 0))
    u['farm_coins'] = _farm_coin_balance(u) + amt
    if amt and count_as_earned:
        _stat(u, 'farm_coins_earned', amt)
    return int(u['farm_coins'])


def _spend_farm_coins(u: dict[str, Any], amount: int) -> bool:
    amt = max(0, int(amount or 0))
    if _farm_coin_balance(u) < amt:
        return False
    u['farm_coins'] = _farm_coin_balance(u) - amt
    return True


def _help() -> str:
    return (
        '【铁血农场｜新手教学】\n\n'
        '怎么开始\n'
        '1. 发送“我的农场”开垦并查看状态。\n'
        '2. 发送“农场作物”看种子，再发送“购买 小麦种子 3”。\n'
        '3. 发送“种植 小麦 3”，成熟后发送“收获”。\n'
        '4. 等成熟或缺农场币时，发送“钓鱼”赚一点启动资金。\n\n'
        '常用指令\n'
        '• 我的农场 / 农场：查看天气、行动力、农场币和田地状态\n'
        '• 农场商店：查看入口；农场作物：买种子；农场渔具：买鱼饵/钓竿\n'
        '• 购买 <物品> [数量]：购买种子或道具，例如 购买 小麦种子 3\n'
        '• 种田/种植 <作物> [数量]：播种，例如 种植 小麦 3\n'
        '• 施肥 / 浇水 / 施肥浇水：加速成熟\n'
        '• 收获：收取成熟作物\n'
        '• 钓鱼：消耗行动力，获得鱼获、杂物或农场币收益\n\n'
        '卖出和查看\n'
        '• 出售收成：一键出售作物、鱼获和杂物\n'
        '• 出售作物 / 出售渔获 / 出售垃圾：按类别出售\n'
        '• 出售 <物品名> [数量]：指定出售，例如 出售 小麦 1\n'
        '• 农场仓库：查看库存；钓点：查看可用钓点\n\n'
        '示例\n'
        '• 我的农场\n'
        '• 购买 小麦种子 3\n'
        '• 种植 小麦 3\n'
        '• 施肥浇水\n'
        '• 收获\n'
        '• 出售作物\n'
        '• 钓鱼\n\n'
        '发送“help 铁血农场 展开”查看完整指令列表。'
    )[:1200]


def _parse_beijing_iso(value: str):
    try:
        return datetime.fromisoformat(str(value or ''))
    except Exception:
        return None


def _format_beijing_time(dt) -> str:
    return dt.strftime('%m-%d %H:%M')


def _wither_at(ready_at: datetime) -> datetime:
    return ready_at + timedelta(seconds=WITHER_AFTER_READY_SECONDS)


def _steal_expose_at(ready_at: datetime) -> datetime:
    return ready_at + timedelta(seconds=STEAL_EXPOSE_SECONDS)


def _wither_window_text(ready_at: datetime) -> str:
    return _format_beijing_time(_wither_at(ready_at))


def _clear_field(field: dict[str, Any]) -> None:
    field.update({'crop': '', 'seed': '', 'planted_at': '', 'ready_at': '', 'base_ready_at': '', 'care_speedups': [], 'rotation_bonus': False, 'disease_chance': 0.0, 'continuous_yield_penalty': 0})
    for key in ('reminder_group_id', 'reminder_user_id', 'reminder_requested_at', 'reminder_sent_at'):
        field.pop(key, None)


def _set_crop_reminder(uid: str, u: dict[str, Any], ctx: dict[str, Any]) -> str:
    group_id = str(ctx.get('group_id') or '').strip()
    if str(ctx.get('scene') or '') != 'group' or not group_id:
        return '请在想接收提醒的群里发送“作物好了提醒我”喵。'
    active = [field for field in _normalize_fields(u) if str(field.get('crop') or '').strip() and _parse_beijing_iso(str(field.get('ready_at') or ''))]
    if not active:
        return '当前没有正在生长的作物可设置提醒喵。'
    requested_at = beijing_iso()
    for field in active:
        field['reminder_group_id'] = group_id
        field['reminder_user_id'] = str(uid)
        field['reminder_requested_at'] = requested_at
        field['reminder_sent_at'] = ''
    crops: dict[str, int] = {}
    for field in active:
        crop = str(field.get('crop') or '')
        crops[crop] = crops.get(crop, 0) + 1
    crop_text = '、'.join(f'{name}×{count}' if count > 1 else name for name, count in crops.items())
    return f'记住了：{crop_text}成熟后会在本群提醒你喵。'


def crop_completion_tick(*, dry_run: bool = False, send_func: Any | None = None, now: datetime | None = None) -> dict[str, Any]:
    current = now or beijing_now()
    due_by_target: dict[tuple[str, str], list[dict[str, str]]] = {}
    checked = 0
    with _StateLock():
        data = _load()
        for uid, user in (data.get('users') or {}).items():
            if not isinstance(user, dict):
                continue
            for field in _normalize_fields(user):
                group_id = str(field.get('reminder_group_id') or '').strip()
                reminder_uid = str(field.get('reminder_user_id') or uid).strip()
                ready_at_text = str(field.get('ready_at') or '')
                ready_at = _parse_beijing_iso(ready_at_text)
                if not group_id or not reminder_uid or not ready_at or str(field.get('reminder_sent_at') or '').strip():
                    continue
                checked += 1
                if ready_at > current:
                    continue
                due_by_target.setdefault((group_id, reminder_uid), []).append({
                    'slot': str(field.get('slot') or ''),
                    'crop': str(field.get('crop') or ''),
                    'ready_at': ready_at_text,
                    'requested_at': str(field.get('reminder_requested_at') or ''),
                })
    due_count = sum(len(rows) for rows in due_by_target.values())
    if dry_run:
        return {'checked': checked, 'due': due_count, 'sent': 0, 'failed': 0, 'dry_run': True}
    sender = send_func or send_group_text
    sent = 0
    failed = 0
    for (group_id, reminder_uid), rows in due_by_target.items():
        crops: dict[str, int] = {}
        for row in rows:
            crop = row['crop']
            crops[crop] = crops.get(crop, 0) + 1
        crop_text = '、'.join(f'{name}×{count}' if count > 1 else name for name, count in crops.items())
        text = f'农场提醒：{crop_text}已经成熟，可以发送“收获”啦。'
        try:
            result = sender(
                group_id,
                text,
                source='farm_crop_complete',
                context={'group_id': group_id, 'owner_id': reminder_uid, 'fields': [row['slot'] for row in rows]},
                dedupe_ttl_seconds=3600,
                mention_user_ids=[reminder_uid],
            )
            ok = bool((result or {}).get('success', True))
        except Exception as exc:
            ok = False
            audit('farm_crop_complete_send_failed', group_id=safe_group_id(group_id), user_id=safe_user_id(reminder_uid), error_type=exc.__class__.__name__, error_message=str(exc)[:200])
        if not ok:
            failed += 1
            continue
        sent += 1
        sent_at = beijing_iso()
        with _StateLock():
            data = _load()
            user = (data.get('users') or {}).get(reminder_uid)
            if isinstance(user, dict):
                fields = _normalize_fields(user)
                row_keys = {(row['slot'], row['ready_at'], row['requested_at']) for row in rows}
                for field in fields:
                    key = (str(field.get('slot') or ''), str(field.get('ready_at') or ''), str(field.get('reminder_requested_at') or ''))
                    if key in row_keys and str(field.get('reminder_group_id') or '') == group_id:
                        field['reminder_sent_at'] = sent_at
                _save(data)
    return {'checked': checked, 'due': due_count, 'sent': sent, 'failed': failed, 'dry_run': False}


def _extract_mentioned_user_ids(context: dict[str, Any]) -> list[str]:
    ids: list[str] = []
    for seg in context.get('message_segments', []) or []:
        if not isinstance(seg, dict) or seg.get('type') != 'at':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        qq = str(data.get('qq') or data.get('user_id') or '').strip()
        if qq and qq != '2267236706' and qq not in ids:
            ids.append(qq)
    return ids


def _mentioned_user_display(context: dict[str, Any], user_id: str) -> str:
    target = str(user_id or '').strip()
    for seg in context.get('message_segments', []) or []:
        if not isinstance(seg, dict) or seg.get('type') != 'at':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        qq = str(data.get('qq') or data.get('user_id') or '').strip()
        if qq != target:
            continue
        for key in ('card', 'display', 'name', 'nickname'):
            value = str(data.get(key) or '').strip()
            if value and value != target:
                return value[:40]
    return ''


def _profile_display_name(user_id: str, group_id: str = '') -> str:
    if _PROFILE_SERVICE is None:
        return ''
    try:
        return str(_PROFILE_SERVICE.display_name_for_user(
            user_id=str(user_id or ''), group_id=str(group_id or ''), include_nickname=False,
        ) or '')[:40]
    except Exception:
        return ''


def _target_display_name(context: dict[str, Any], user_id: str, stored_name: str = '') -> str:
    uid = str(user_id or '').strip()
    for candidate in (
        _mentioned_user_display(context, uid),
        _profile_display_name(uid, str((context or {}).get('group_id') or '')),
        str(stored_name or '').strip(),
    ):
        if candidate and candidate != uid:
            return candidate[:40]
    return uid


def _strip_mentions(text: str, context: dict[str, Any]) -> str:
    result = str(text or '')
    for seg in context.get('message_segments', []) or []:
        if isinstance(seg, dict) and seg.get('type') == 'at':
            data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
            for token in [str(data.get('name') or ''), str(data.get('qq') or ''), str(data.get('display') or '')]:
                token = token.strip()
                if token:
                    result = result.replace(f'@{token}', '').strip()
    return result.strip()


def _clear_withered_fields(u: dict[str, Any], now: datetime | None = None) -> list[str]:
    current = now or beijing_now()
    withered: list[str] = []
    for field in _normalize_fields(u):
        crop = str(field.get('crop') or '')
        if not crop:
            continue
        ready_at = _parse_beijing_iso(str(field.get('ready_at') or ''))
        if ready_at and current > _wither_at(ready_at):
            withered.append(f'{field.get("slot")}.{crop}')
            _clear_field(field)
    if withered:
        _stat(u, 'withered_crops', len(withered))
        u['updated_at'] = beijing_iso()
    return withered


def _seed_crop_name(seed_name: str) -> str:
    text = str(seed_name or '').strip()
    return text[:-2] if text.endswith('种子') else text


def _seed_name_for_crop(crop_name: str) -> str:
    return f'{str(crop_name or "").strip()}种子'


def _available_seeds(user_id: str) -> list[tuple[str, int]]:
    rows = [(name, _warehouse_count(user_id, name)) for name in sorted(SEED_NAMES) if _warehouse_count(user_id, name) > 0]
    return rows


def _field_line(field: dict[str, Any], now: datetime | None = None) -> str:
    current = now or beijing_now()
    slot = _safe_positive_int(field.get('slot'), 0)
    crop = str(field.get('crop') or '')
    if not crop:
        return f'{slot}号：空地'
    ready_at = _parse_beijing_iso(str(field.get('ready_at') or ''))
    if ready_at and ready_at <= current:
        return f'{slot}号：{crop}已成熟｜枯萎 {_wither_window_text(ready_at)}'
    if ready_at:
        return f'{slot}号：{crop}成熟 {_format_beijing_time(ready_at)}'
    return f'{slot}号：{crop}生长中'


def _field_summary(u: dict[str, Any]) -> str:
    now = beijing_now()
    _clear_withered_fields(u, now)
    return '\n'.join(_field_line(field, now) for field in _normalize_fields(u))


def _other_status_target_user_id(text: str, ctx: dict[str, Any]) -> str:
    mentions = _extract_mentioned_user_ids(ctx)
    if len(mentions) > 1:
        return '__MULTI__'
    if mentions:
        return mentions[0]
    raw = str(text or '').strip()
    for prefix in OTHER_STATUS_COMMANDS:
        if raw.startswith(prefix):
            raw = raw[len(prefix):].strip()
            break
    raw = _strip_mentions(raw, ctx)
    digits = ''.join(ch for ch in raw if ch.isdigit())
    return digits


def _other_status(data: dict[str, Any], ctx: dict[str, Any], text: str) -> str:
    target_uid = _other_status_target_user_id(text, ctx)
    if target_uid == '__MULTI__':
        return '一次只能查看一个人的农场喵。'
    if not target_uid:
        return '请 @一个农场主，例如：他的农场 @用户。'
    users = data.get('users', {}) if isinstance(data.get('users'), dict) else {}
    target = users.get(target_uid)
    if not isinstance(target, dict):
        return '对方还没有农场喵。'
    display = _mentioned_user_display(ctx, target_uid)
    if display and not str(target.get('name') or '').strip():
        target['name'] = display
    _normalize_fields(target)
    _repair_dex_from_warehouse(target_uid, target)
    _refresh_daily_and_recover_energy(target)
    return _status(target_uid, target)


def _font(size: int, bold: bool = False):
    candidates = [
        SERVICE_ROOT / 'assets' / 'farm' / 'fonts' / 'NotoSansCJK-Regular.ttc',
        Path('/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc'),
        Path('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf' if bold else '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'),
    ]
    for path in candidates:
        try:
            if path.exists():
                return ImageFont.truetype(str(path), size=size)
        except Exception:
            continue
    return ImageFont.load_default()


def _farm_selection_asset_signature(paths: dict[str, Path]) -> str:
    parts: list[str] = []
    for key in ('valley', 'river', 'plains'):
        path = Path(paths[key])
        try:
            stat = path.stat()
            parts.append(f'{key}:{path.name}:{stat.st_size}:{stat.st_mtime_ns}')
        except OSError:
            parts.append(f'{key}:{path.name}:missing')
    return hashlib.sha256('|'.join(parts).encode('utf-8')).hexdigest()[:12]


def _render_farm_selection_image() -> Path:
    IMAGE_DIR = STATE_DIR / 'farm_selection_images'
    IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    paths = farm_selection_background_paths()
    asset_sig = _farm_selection_asset_signature(paths)
    out = IMAGE_DIR / f'farm_terrain_selection_v4_{asset_sig}.jpg'
    if out.exists() and out.stat().st_size > 1000:
        return out
    labels = [('valley', '山谷农场'), ('river', '河畔农场'), ('plains', '平原农场')]
    thumb_w, thumb_h = 720, 405
    footer_h = 104
    canvas = Image.new('RGB', (thumb_w, thumb_h * 3 + footer_h), (244, 218, 177))
    draw = ImageDraw.Draw(canvas)
    title_font = _font(34, True)
    hint_font = _font(28)
    label_font = _font(30, True)
    for idx, (key, label) in enumerate(labels):
        y = idx * thumb_h
        try:
            im = Image.open(paths[key]).convert('RGB').resize((thumb_w, thumb_h), Image.Resampling.LANCZOS)
        except Exception:
            im = Image.new('RGB', (thumb_w, thumb_h), (132, 176, 106))
        canvas.paste(im, (0, y))
        draw.rectangle((0, y, thumb_w - 1, y + thumb_h - 1), outline=(104, 62, 34), width=5)
        draw.rounded_rectangle((24, y + 24, 210, y + 74), radius=15, fill=(255, 238, 196), outline=(120, 76, 40), width=2)
        draw.text((50, y + 31), label, font=label_font, fill=(92, 52, 28))
    footer_y = thumb_h * 3
    draw.rectangle((0, footer_y, thumb_w, footer_y + footer_h), fill=(255, 238, 196), outline=(120, 76, 40), width=4)
    draw.text((28, footer_y + 16), '请选择你的初始农场地', font=title_font, fill=(92, 52, 28))
    draw.text((28, footer_y + 58), '回复：选择农场地 山谷 / 河畔 / 平原', font=hint_font, fill=(120, 72, 40))
    canvas.save(out, 'JPEG', quality=86, optimize=True, progressive=True)
    return out


def _farm_selection_reply() -> str:
    try:
        return f'MEDIA:{_render_farm_selection_image()}'
    except Exception:
        return '请选择你的初始农场地：山谷｜河畔｜平原。回复：选择农场地 山谷/河畔/平原'


def _scarecrow_count(u: dict[str, Any]) -> int:
    return min(SCARECROW_MAX_STACKS, max(0, int((u or {}).setdefault('permanent', {}).get('稻草人', 0) or 0)))


def _player_status_text(u: dict[str, Any]) -> str:
    spec = _specialization(u) or '未选择'
    skill = _specialized_skill(u)
    if skill:
        return f'{spec}Lv{_skill_level(u, skill)}'
    return f'{spec}Lv0'


def _newbie_farm_tutorial_panel() -> dict[str, Any]:
    return {
        'title': '猫娘新手教学',
        'speaker': '喵～农场开好啦，我来教你第一轮操作：',
        'portrait_path': str(NEWBIE_FARM_TUTOR_PORTRAIT_PATH),
        'lines': list(NEWBIE_FARM_TUTOR_LINES),
    }


def _farm_scene_hud_reply(
    user_id: str,
    u: dict[str, Any],
    info_lines: list[str],
    *,
    center_text_lines: list[str] | None = None,
    center_dialogue_panel: dict[str, Any] | None = None,
) -> str:
    today = _today(); weather, desc, _, _ = _weather(today)
    try:
        media_path = render_farm_status_image(
            user_id=str(user_id or ''),
            user_name=str(u.get('name') or '农场主'),
            weather=str(weather),
            energy=int(u.get('energy', 0) or 0),
            energy_max=DAILY_ENERGY,
            farm_coins=_farm_coin_balance(u),
            fields=_normalize_fields(u),
            status_lines=[],
            house_level=_building_level(u, '农场小屋'),
            weather_desc=str(desc),
            energy_recover_text=_energy_next_recover_text(u),
            terrain=_terrain_key(u),
            game_info_lines=info_lines,
            center_text_lines=list(center_text_lines or []),
            center_dialogue_panel=dict(center_dialogue_panel or {}),
            scarecrow_count=_scarecrow_count(u),
            player_status_text=_player_status_text(u),
            achievement_title=_title(u),
        )
    except Exception:
        media_path = ''
    if media_path:
        return f'MEDIA:{media_path}'
    fallback_lines = list(info_lines or []) + list(center_text_lines or [])
    if center_dialogue_panel:
        fallback_lines.extend([str(center_dialogue_panel.get('title') or ''), str(center_dialogue_panel.get('speaker') or '')])
        fallback_lines.extend(str(x) for x in center_dialogue_panel.get('lines') or [])
    return '\n'.join(x for x in fallback_lines if str(x).strip())[:1000]


def _npc_base_name(npc: str) -> str:
    text = str(npc or '').strip()
    text = re.sub(r'[（(].*?[）)]', '', text).strip()
    aliases = {'猫猫军需官': '喵喵', '研究员猫猫': '喵喵', '老渔夫': '老周', '港口搬运队': '老周', '老铁调度': '老铁'}
    return aliases.get(text, text)


def _npc_portrait_manifest() -> dict[str, Any]:
    global _NPC_PORTRAIT_MANIFEST_CACHE
    if _NPC_PORTRAIT_MANIFEST_CACHE is not None:
        return _NPC_PORTRAIT_MANIFEST_CACHE
    try:
        raw = json.loads(NPC_PORTRAIT_MANIFEST_PATH.read_text(encoding='utf-8'))
    except Exception:
        raw = {}
    _NPC_PORTRAIT_MANIFEST_CACHE = raw if isinstance(raw, dict) else {}
    return _NPC_PORTRAIT_MANIFEST_CACHE


def _npc_id_by_name(name: str) -> str:
    text = str(name or '').strip()
    for key, profile in NPC_PROFILES.items():
        if text == str(profile.get('name') or '') or text == key:
            return str(key)
    mapping = {'老周': 'laozhou', '喵喵': 'miaomiao', '老铁': 'laotie'}
    return mapping.get(text, text)


def _npc_portrait_path(npc: str, *, head: bool = False) -> str:
    key = _npc_id_by_name(npc)
    row = _npc_portrait_manifest().get(key) or _npc_portrait_manifest().get(str(npc or '').strip())
    if not isinstance(row, dict):
        return ''
    file_name = str(row.get('head' if head else 'full') or row.get('full') or '').strip()
    path = NPC_PORTRAIT_DIR / file_name if file_name else None
    return str(path) if path and path.exists() else ''


def _npc_event_hud_reply(user_id: str, u: dict[str, Any], npc: str, info_lines: list[str]) -> str:
    today = _today(); weather, desc, _, _ = _weather(today)
    try:
        media_path = render_farm_status_image(
            user_id=str(user_id or ''),
            user_name=str(u.get('name') or '农场主'),
            weather=str(weather),
            energy=int(u.get('energy', 0) or 0),
            energy_max=DAILY_ENERGY,
            farm_coins=_farm_coin_balance(u),
            fields=[],
            status_lines=[],
            house_level=_building_level(u, '农场小屋'),
            weather_desc=str(desc),
            energy_recover_text=_energy_next_recover_text(u),
            terrain=_terrain_key(u),
            game_info_lines=info_lines,
            scarecrow_count=0,
            player_status_text=_player_status_text(u),
            achievement_title=_title(u),
            npc_portrait_path=_npc_portrait_path(npc),
            draw_fields=False,
        )
    except Exception:
        media_path = ''
    if media_path:
        return f'MEDIA:{media_path}'
    return '\n'.join(info_lines)[:1000]


def _fishing_equipment_lines(rod_label: str, bait_name: str, chum_bait: str, fishing_level: int, fishing_exp: int) -> list[str]:
    lines = [
        '【钓鱼装备】',
        f'鱼竿：{rod_label or "无竿"}',
    ]
    if not str(bait_name or '').strip():
        lines.append('鱼饵：无饵')
    if not str(chum_bait or '').strip():
        lines.append('打窝：未打窝')
    lines.append(f'技能：钓鱼Lv{int(fishing_level or 0)}({int(fishing_exp or 0)})')
    return lines


def _fishing_catch_panel(title: str, subtitle: str = '', lines: list[str] | None = None, icon_name: str = '') -> dict[str, Any]:
    return {
        'title': str(title or ''),
        'subtitle': str(subtitle or ''),
        'lines': [str(x) for x in (lines or []) if str(x).strip()],
        'icon_path': _asset_icon_path(icon_name) if icon_name else '',
    }


def _fishing_scene_hud_reply(user_id: str, u: dict[str, Any], spot_name: str, info_lines: list[str], *, equipment_lines: list[str] | None = None, catch_panel: dict[str, Any] | None = None) -> str:
    today = _today(); weather, desc, _, _ = _weather(today)
    spot = FISHING_SPOTS.get(_normalize_fishing_spot(spot_name), FISHING_SPOTS['池塘'])
    scene = str(spot.get('scene') or 'pond')
    try:
        bg_path = fishing_scene_background_path(scene, str(weather), '')
    except Exception:
        bg_path = None
    weather_desc = str(desc or '')
    try:
        media_path = render_farm_status_image(
            user_id=str(user_id or ''),
            user_name=str(u.get('name') or '农场主'),
            weather=str(weather),
            energy=int(u.get('energy', 0) or 0),
            energy_max=DAILY_ENERGY,
            farm_coins=_farm_coin_balance(u),
            fields=[],
            status_lines=[],
            house_level=_building_level(u, '农场小屋'),
            weather_desc=weather_desc,
            energy_recover_text=_energy_next_recover_text(u),
            terrain=_terrain_key(u),
            game_info_lines=info_lines,
            scarecrow_count=0,
            player_status_text=_player_status_text(u),
            achievement_title=_title(u),
            background_path=str(bg_path or ''),
            draw_fields=False,
            right_info_lines=equipment_lines or [],
            center_item_panel=catch_panel or {},
        )
    except Exception:
        media_path = ''
    if media_path:
        return f'MEDIA:{media_path}'
    return '\n'.join(info_lines)[:1200]


def _terrain_key(u: dict[str, Any]) -> str:
    key = str((u or {}).get('terrain') or 'valley').strip()
    return key if key in TERRAIN_LABELS else 'valley'


def _terrain_label(u: dict[str, Any] | str) -> str:
    key = _terrain_key(u) if isinstance(u, dict) else str(u or 'valley')
    return TERRAIN_LABELS.get(key, TERRAIN_LABELS['valley'])


def _terrain_reply(u: dict[str, Any], text: str) -> str:
    raw = str(text or '').strip()
    is_building_action = False
    arg = ''
    for prefix in TERRAIN_BUILDING_PREFIXES:
        if raw.startswith(prefix):
            is_building_action = True
            arg = raw[len(prefix):].strip()
            break
    if not is_building_action:
        for prefix in TERRAIN_PREFIXES:
            if raw.startswith(prefix):
                arg = raw[len(prefix):].strip()
                break
    if not arg:
        free_left = max(0, int(u.get('terrain_free_changes', 0) or 0))
        free_text = f'｜新手免费次数 {free_left}' if free_left else ''
        return f'当前农场地形：{_terrain_label(u)}。切换请通过【农场建筑】：农场建筑 地形 山谷/河畔/平原（{TERRAIN_SWITCH_COST} 农场币{free_text}）。'
    key = TERRAIN_ALIASES.get(arg)
    if not key:
        return '可选农场地形：山谷｜河畔｜平原。例：农场建筑 地形 河畔'
    current = _terrain_key(u)
    if current == key:
        return f'当前已经是{TERRAIN_LABELS[key]}农场。'
    if not is_building_action:
        return f'地形切换只能通过【农场建筑】执行：农场建筑 地形 {TERRAIN_LABELS[key]}（{TERRAIN_SWITCH_COST} 农场币；新手免费次数除外）。'
    free_left = max(0, int(u.get('terrain_free_changes', 0) or 0))
    if free_left > 0:
        u['terrain_free_changes'] = free_left - 1
        u['terrain'] = key
        u['updated_at'] = beijing_iso()
        return f'农场地形已切换为：{TERRAIN_LABELS[key]}（使用新手免费次数，剩余 {u["terrain_free_changes"]} 次）。'
    if not _spend_farm_coins(u, TERRAIN_SWITCH_COST):
        return f'农场币不足喵。通过【农场建筑】切换地形需要 {TERRAIN_SWITCH_COST} 农场币，你现在有 {_farm_coin_balance(u)}。'
    u['terrain'] = key
    u['updated_at'] = beijing_iso()
    return f'农场地形已切换为：{TERRAIN_LABELS[key]}（-{TERRAIN_SWITCH_COST} 农场币，剩余 {_farm_coin_balance(u)}）。'


def _status(user_id: str, u: dict[str, Any]) -> str:
    today = _today(); weather, desc, _, _ = _weather(today)
    rain_watered = _apply_weather_auto_watering(u)
    rain_text = f'雨天照料：已自动浇水 {rain_watered} 块农田。\n' if rain_watered else ('雨天照料：小雨/暴雨会自动为未成熟农田浇水。\n' if weather in RAIN_AUTO_WATER_WEATHERS else '')
    wh = _farm_warehouse_items(user_id)
    crops = sum(count for name, count in wh.items() if _split_quality_name(name)[1] in CROP_BY_NAME)
    fish = sum(count for name, count in wh.items() if _split_quality_name(name)[1] in {str(x['name']) for x in FISH})
    seeds = sum(int(wh.get(x, 0) or 0) for x in SEED_NAMES)
    dex_count = _dex_total(u)
    scarecrow_count = _scarecrow_count(u)
    defense_text = f'稻草人 {scarecrow_count}/{SCARECROW_MAX_STACKS}｜防偷 {int(scarecrow_count * SCARECROW_STEAL_BLOCK_RATE * 100)}%'
    building_text = '｜'.join(f'{k}Lv{v}' for k, v in _normalize_buildings(u).items() if int(v or 0) > 0) or '暂无'
    disaster = _daily_disaster(user_id, today)
    spec_text = _specialization(u) or '未选择'
    fields_text_lines = _field_summary(u).splitlines()
    status_lines = [
        f'节日：{_festival(today)}｜恢复：{_energy_next_recover_text(u)}（{_energy_recover_seconds(u)//60}分钟）',
        f'成长：{_skill_text(u)}｜专精：{spec_text}',
        f'设施：{building_text}｜地形：{_terrain_label(u)}',
        f'风险：{disaster["name"]}（随天气：{disaster.get("weather", weather)}）｜{"已投保" if _has_insurance_today(u) else "未投保"}',
        f'防护：{defense_text}',
        f'仓库：种子{seeds}｜作物{crops}｜鱼获{fish}｜图鉴{dex_count}',
    ] + [f'田{line}' if line and line[0].isdigit() else line for line in fields_text_lines[:4]]

    planted_count = sum(1 for field in _normalize_fields(u) if str(field.get('crop') or '').strip())

    media_path = ''
    try:
        media_path = render_farm_status_image(
            user_id=str(user_id or ''),
            user_name=str(u.get('name') or '农场主'),
            weather=str(weather),
            energy=int(u.get('energy', 0) or 0),
            energy_max=DAILY_ENERGY,
            farm_coins=_farm_coin_balance(u),
            fields=_normalize_fields(u),
            status_lines=status_lines,
            house_level=_building_level(u, '农场小屋'),
            weather_desc=str(desc),
            energy_recover_text=_energy_next_recover_text(u),
            terrain=_terrain_key(u),
            scarecrow_count=_scarecrow_count(u),
            player_status_text=_player_status_text(u),
            achievement_title=_title(u),
        )
    except Exception:
        media_path = ''
    if media_path:
        return f'MEDIA:{media_path}'
    return (f'【铁血农场】{u.get("name", "农场主")}｜{_title(u)}\n'
            f'【天气】{weather}｜{desc}｜节日：{_festival(today)}\n'
            f'{rain_text}'
            f'【体力】{int(u.get("energy", 0))}/{DAILY_ENERGY}｜恢复：{_energy_next_recover_text(u)}｜间隔：{_energy_recover_seconds(u)//60}分钟\n'
            f'【经济】农场币：{_farm_coin_balance(u)}｜今日可提现：{_daily_withdraw_left(u)} 功勋\n'
            f'【成长】{_skill_text(u)}｜专精：{spec_text}\n'
            f'【设施】{building_text}\n'
            f'【风险】{disaster["name"]}（随天气：{disaster.get("weather", weather)}）｜{"已投保" if _has_insurance_today(u) else "未投保"}\n'
            f'【防护】{defense_text}\n'
            f'【农田】\n{_field_summary(u)}\n'
            f'【仓库】种子 {seeds}｜作物 {crops}｜鱼获 {fish}｜图鉴 {dex_count}')[:1200]


def _maybe_farm_event() -> str:
    rng = random.SystemRandom()
    if rng.random() >= FARM_EVENT_CHANCE:
        return ''
    return rng.choice(FARM_EVENTS + (RARE_EVENTS if rng.random() < FARM_RARE_EVENT_CHANCE else []))


def _event_reward(uid: str, u: dict[str, Any], event: str, kind: str) -> str:
    rewards: list[str] = []
    adds: dict[str, int] = {}
    coins = 0
    energy = 0
    if '鹿路过' in event or '丰收许可证' in event:
        adds[_farm_item_id('小麦种子')] = adds.get(_farm_item_id('小麦种子'), 0) + 1
    if '旧螺丝' in event or '螺丝' in event:
        adds[_farm_item_id('螺丝')] = adds.get(_farm_item_id('螺丝'), 0) + 1
    if '神秘商人留下' in event:
        seed = random.SystemRandom().choice(['小麦种子', '土豆种子', '番茄种子', '玉米种子'])
        adds[_farm_item_id(seed)] = adds.get(_farm_item_id(seed), 0) + 1
    if '资产盘点' in event or '分团采购员' in event or '后勤账本' in event:
        coins += FARM_EVENT_COIN_REWARD
    if event in ENERGY_REWARD_EVENTS or '肥沃黑土' in event:
        energy += 1
    if '补给箱浮上' in event or '远征补给' in event:
        adds[_farm_item_id('补给箱')] = adds.get(_farm_item_id('补给箱'), 0) + 1
    if '旧靴子' in event:
        adds[_farm_item_id('旧靴子')] = adds.get(_farm_item_id('旧靴子'), 0) + 1
    if '旧战报' in event:
        adds[_farm_item_id('旧战报')] = adds.get(_farm_item_id('旧战报'), 0) + 1
    if '水草' in event:
        adds[_farm_item_id('螺丝')] = adds.get(_farm_item_id('螺丝'), 0) + 1
    if '农场流星雨' in event:
        coins += FARM_RARE_EVENT_COIN_REWARD
    if '隐藏鱼塘' in event:
        adds[_farm_item_id('高级鱼饵')] = adds.get(_farm_item_id('高级鱼饵'), 0) + 1
    if '打了个折' in event:
        coins += FARM_EVENT_COIN_REWARD
    if '黄金麦穗' in event:
        adds[_farm_item_id('黄金麦穗')] = adds.get(_farm_item_id('黄金麦穗'), 0) + 1
    if '铁血锦鲤' in event:
        adds[_farm_item_id('铁血锦鲤')] = adds.get(_farm_item_id('铁血锦鲤'), 0) + 1
    if adds:
        try:
            warehouse_apply_changes(uid, adds=adds, source=f'farm_{kind}_event_reward')
            rewards.extend(f'{warehouse_item_label(item_id)}×{amount}' for item_id, amount in adds.items())
        except WarehouseError:
            rewards.append('奖励发放失败')
    if coins > 0:
        _add_farm_coins(u, coins)
        rewards.append(f'农场币×{coins}')
    if energy > 0:
        gained = _add_energy(u, energy)
        if gained > 0:
            rewards.append(f'行动力+{gained}')
    return '奖励：' + '、'.join(rewards) if rewards else '奖励：无'


def _plant_request(text: str) -> tuple[str, int]:
    requested = re.sub(r'^(农场种田|农场种植|种田|种植)\s*', '', str(text or '').strip()).strip()
    if not requested:
        return '', 1
    return _split_trailing_count(requested, max_count=20)


def _crop_family(crop_name: str) -> str:
    return str(CROP_ROTATION_FAMILIES.get(str(crop_name or ''), str(crop_name or '')))


def _continuous_crop_yield_penalty(streak: int) -> int:
    if int(streak or 0) < CONTINUOUS_CROP_PENALTY_START_STREAK:
        return 0
    return min(CONTINUOUS_CROP_YIELD_PENALTY_MAX, 1 + max(0, int(streak or 0) - CONTINUOUS_CROP_PENALTY_START_STREAK) // 2)


def _plant_rotation_effect(u: dict[str, Any], field: dict[str, Any], crop_name: str) -> tuple[str, int, float, bool, int]:
    last_crop = str(field.get('last_crop') or '')
    last_family = str(field.get('last_family') or '')
    family = _crop_family(crop_name)
    if last_crop == crop_name:
        streak = int(field.get('same_crop_streak', 1) or 1) + 1
    else:
        streak = 1
    disease_chance = 0.0
    rotation_bonus = False
    yield_penalty = 0
    note = ''
    if streak >= CONTINUOUS_CROP_PENALTY_START_STREAK:
        disease_chance = min(CONTINUOUS_CROP_DISEASE_MAX, CONTINUOUS_CROP_DISEASE_RATE * (streak - CONTINUOUS_CROP_PENALTY_START_STREAK + 1))
        yield_penalty = _continuous_crop_yield_penalty(streak)
        note = f'连作预警：{crop_name} 已连续 {streak} 茬，收获时固定减产最多 {yield_penalty} 份，另有 {int(disease_chance * 100)}% 病虫害减产风险。'
        _stat(u, 'continuous_crops')
    elif last_family and last_family != family:
        rotation_bonus = True
        note = f'轮作加成：{last_family}→{family}，本茬作物变异率略升。'
        _stat(u, 'rotation_bonus')
    field.update({'last_crop': crop_name, 'last_family': family, 'same_crop_streak': streak})
    return note, streak, disease_chance, rotation_bonus, yield_penalty


def _crop_mutation_chance(planting_level: int, rotation_bonus: bool = False, rare_bonus: int = 0) -> float:
    chance = 0.008 + min(0.025, max(0, int(planting_level or 0)) * 0.003)
    if rotation_bonus:
        chance += 0.007
    chance += min(0.025, max(0, int(rare_bonus or 0)) * 0.005)
    return chance


def _crop_mutation_name(crop_name: str, planting_level: int, rotation_bonus: bool = False, rare_bonus: int = 0) -> str:
    spec = CROP_MUTATIONS.get(str(crop_name or ''))
    if not spec:
        return ''
    if random.SystemRandom().random() < _crop_mutation_chance(planting_level, rotation_bonus=rotation_bonus, rare_bonus=rare_bonus):
        return str(spec.get('name') or '')
    return ''


def _farm(uid: str, u: dict[str, Any], text: str = '') -> str:
    fields = _normalize_fields(u)
    empty_fields = [item for item in fields if not str(item.get('crop') or '')]
    if not empty_fields:
        return '农田都种满了喵。到点发送“收获”，或发送“购买农田”扩建。'
    seeds = _available_seeds(uid)
    if not seeds:
        return '资产里没有种子喵。发送“农场商店”购买种子。'
    requested, requested_count = _plant_request(text)
    if not requested and len(seeds) > 1:
        options = '、'.join(f'{_seed_crop_name(name)}×{count}' for name, count in seeds)
        return f'你有多种作物种子：{options}\n请发送“种田 作物名”或“种植 作物名”，例如：种植 小麦。'
    crop_name = requested or _seed_crop_name(seeds[0][0])
    if crop_name.endswith('种子'):
        crop_name = _seed_crop_name(crop_name)
    if crop_name not in CROP_BY_NAME:
        return '没有这种作物种子喵。可种：' + '、'.join(_seed_crop_name(name) for name, _ in seeds)
    unlock_reason = _crop_unlock_block_reason(u, crop_name)
    if unlock_reason:
        return unlock_reason
    seed_name = _seed_name_for_crop(crop_name)
    seed_count = _warehouse_count(uid, seed_name)
    plant_count = int(requested_count or 1)
    if seed_count < plant_count:
        return f'你只有{seed_name}×{seed_count}，不能一次种 {plant_count} 片喵。'
    if len(empty_fields) < plant_count:
        return f'空农田只有 {len(empty_fields)} 块，不能一次种 {plant_count} 片喵。'
    buffs = u.setdefault('buffs', {})
    today = _today()
    auto_care_uses_left = int(buffs.get('auto_care_uses_left', 0) or 0) if buffs.get('auto_care_date') == today else 0
    paid_count = max(0, plant_count - max(0, auto_care_uses_left))
    if int(u.get('energy', 0) or 0) < paid_count:
        return f'行动力不足：批量种植需要 {paid_count} 点行动力（自动照料可免 {min(plant_count, max(0, auto_care_uses_left))} 次），当前 {int(u.get("energy", 0) or 0)}/{DAILY_ENERGY}，{_energy_next_recover_text(u)}。'
    try:
        warehouse_apply_changes(uid, removes={_farm_item_id(seed_name): plant_count}, reason='farm_plant')
    except WarehouseError:
        return '资产物品不足，播种失败喵。'

    event_lines: list[str] = []
    now = beijing_now()
    batch_planting_level = _effective_skill_level(u, 'planting')
    batch_growth_minutes = _growth_minutes_for_user(crop_name, batch_planting_level, uid, u)
    greenhouse_available = bool(buffs.get('greenhouse_ready'))
    for idx in range(plant_count):
        field = empty_fields[idx]
        _rotation_note, rotation_streak, disease_chance, rotation_bonus, yield_penalty = _plant_rotation_effect(u, field, crop_name)
        free = auto_care_uses_left > 0
        use_greenhouse = greenhouse_available and idx == 0
        if free:
            auto_care_uses_left = max(0, auto_care_uses_left - 1)
            buffs['auto_care_date'] = today
            buffs['auto_care_uses_left'] = auto_care_uses_left
            if auto_care_uses_left <= 0:
                buffs.pop('auto_care_ready', None)
                buffs['auto_care_used'] = today
        else:
            _consume_energy(u)
        if use_greenhouse:
            buffs.pop('greenhouse_ready', None)
            greenhouse_available = False
        _gain_skill(u, 'planting')
        minutes = 0 if use_greenhouse else batch_growth_minutes
        ready_at = now + timedelta(minutes=minutes)
        ready_stamp = ready_at.isoformat(timespec='seconds')
        field.update({'crop': crop_name, 'seed': seed_name, 'planted_at': now.isoformat(timespec='seconds'), 'ready_at': ready_stamp, 'base_ready_at': ready_stamp, 'care_speedups': [], 'rotation_streak': rotation_streak, 'rotation_bonus': rotation_bonus, 'disease_chance': disease_chance, 'continuous_yield_penalty': yield_penalty})
        event = _maybe_farm_event()
        if event:
            _event_reward(uid, u, event, 'plant')
            if len(event_lines) < 3:
                event_lines.append(event)
        _stat(u, 'farm_actions')
    _apply_weather_auto_watering(u, now)
    u['fields'] = fields
    u['updated_at'] = beijing_iso()
    count_text = f'×{plant_count}' if plant_count > 1 else ''
    info = [f'种植：{crop_name}{count_text}'] + [f'事件：{line}' for line in event_lines[:3]]
    return _farm_scene_hud_reply(uid, u, info)


def _care_actions(text: str) -> list[str]:
    clean = re.sub(r'\s+', '', str(text or ''))
    for prefix in sorted(CARE_BOTH_COMMANDS, key=len, reverse=True):
        if clean.startswith(prefix):
            return ['施肥', '浇水']
    for prefix in sorted(CARE_COMMANDS, key=len, reverse=True):
        if clean.startswith(prefix):
            return ['施肥'] if '施肥' in prefix else ['浇水']
    return []


def _is_care_command(text: str) -> bool:
    return bool(_care_actions(text))


def _care_target(data: dict[str, Any], ctx: dict[str, Any], actor_uid: str, actor_name: str) -> tuple[str, dict[str, Any], str, bool] | str:
    mentions = _extract_mentioned_user_ids(ctx)
    if len(mentions) > 1:
        return '一次只能帮一个人施肥/浇水喵。'
    if not mentions:
        return actor_uid, _user(data, actor_uid, actor_name), actor_name, False
    target_uid = mentions[0]
    target_name = _mentioned_user_display(ctx, target_uid) or target_uid
    return target_uid, _user(data, target_uid, target_name), target_name, target_uid != actor_uid


def _apply_care_speedups_to_field(field: dict[str, Any], actions: list[str], now: datetime, *, speedup_multiplier: float = 1.0) -> dict[str, Any]:
    crop_name = str(field.get('crop') or '')
    if not crop_name:
        return {'changed': False, 'reason': 'empty'}
    planted_at = _parse_beijing_iso(str(field.get('planted_at') or ''))
    ready_at = _parse_beijing_iso(str(field.get('ready_at') or ''))
    if not planted_at or not ready_at or ready_at <= now:
        return {'changed': False, 'reason': 'ready'}
    used = [str(v) for v in field.get('care_speedups', []) if str(v) in {'施肥', '浇水'}]
    newly_used = [action for action in actions if action in {'施肥', '浇水'} and action not in used]
    if not newly_used:
        return {'changed': False, 'reason': 'used'}
    base_ready_at = _parse_beijing_iso(str(field.get('base_ready_at') or '')) or ready_at
    base_seconds = max(60, int((base_ready_at - planted_at).total_seconds()))
    used.extend(newly_used)
    used = [action for action in ('施肥', '浇水') if action in used]
    speedup_rate = min(0.90, CARE_SPEEDUP_RATE * len(used) * max(0.0, float(speedup_multiplier or 1.0)))
    new_ready_at = planted_at + timedelta(seconds=max(0, int(base_seconds * (1 - speedup_rate))))
    if new_ready_at < now:
        new_ready_at = now
    field['base_ready_at'] = base_ready_at.isoformat(timespec='seconds')
    field['ready_at'] = new_ready_at.isoformat(timespec='seconds')
    field['care_speedups'] = used
    return {'changed': True, 'crop': crop_name, 'newly_used': newly_used, 'ready_at': new_ready_at}


def _is_rain_auto_water_day(date_key: str | None = None) -> bool:
    weather_name = _weather(date_key or _today())[0]
    return weather_name in RAIN_AUTO_WATER_WEATHERS


def _apply_weather_auto_watering(u: dict[str, Any], now: datetime | None = None) -> int:
    if not _is_rain_auto_water_day():
        return 0
    current = now or beijing_now()
    changed = 0
    for field in _normalize_fields(u):
        ret = _apply_care_speedups_to_field(field, ['浇水'], current)
        if bool(ret.get('changed')):
            changed += 1
    if changed:
        u['updated_at'] = beijing_iso()
    return changed


def _care_crop(uid: str, u: dict[str, Any], data: dict[str, Any], ctx: dict[str, Any], text: str) -> str:
    actions = _care_actions(_strip_mentions(text, ctx)) or _care_actions(text)
    if not actions:
        return '格式：施肥 / 浇水 / 施肥浇水，可 @用户 帮忙操作。'
    actor_uid = str(ctx.get('user_id') or uid)
    actor_name = _display_name(ctx, actor_uid)
    target_info = _care_target(data, ctx, actor_uid, actor_name)
    if isinstance(target_info, str):
        return target_info
    target_uid, target_user, target_name, helping = target_info
    now = beijing_now()
    withered = _clear_withered_fields(target_user, now)
    _apply_weather_auto_watering(target_user, now)
    changed: list[str] = []
    skipped_used = 0
    skipped_ready = 0
    for field in _normalize_fields(target_user):
        speedup_multiplier = float(DISASTER_EFFECTS['growth_slow']['care_speedup_multiplier']) if _disaster_penalty_active(target_uid, target_user, 'growth_slow') else 1.0
        ret = _apply_care_speedups_to_field(field, actions, now, speedup_multiplier=speedup_multiplier)
        if ret.get('reason') == 'empty':
            continue
        if ret.get('reason') == 'ready':
            skipped_ready += 1
            continue
        if ret.get('reason') == 'used':
            skipped_used += 1
            continue
        if not bool(ret.get('changed')):
            continue
        newly_used = [str(v) for v in ret.get('newly_used', [])]
        changed.append(f'{field["slot"]}号：{ret.get("crop")}{"/".join(newly_used)} → {_format_beijing_time(ret.get("ready_at"))}')
    target_user['updated_at'] = beijing_iso()
    if not changed:
        prefix = f'枯萎清理：{"、".join(withered)}。\n' if withered else ''
        if skipped_used:
            return f'{prefix}可加速的作物都已经用过这次操作了喵。每个作物施肥/浇水各只能一次。'
        if skipped_ready:
            return f'{prefix}当前作物已经成熟或没有可加速作物喵。'
        return f'{prefix}没有已播种的农田可操作喵。'
    _stat(target_user, 'care_actions', len(changed))
    event = _maybe_farm_event()
    if event:
        _event_reward(uid, target_user, event, 'care')
    info = [f'{action}成功' for action in actions]
    if event:
        info.append(f'事件：{event}')
    return _farm_scene_hud_reply(target_uid, target_user, info)


def _crop_harvest_items(crop_name: str, planting_level: int, crop_bonus: int, *, rare_bonus: int = 0, disease_chance: float = 0.0, rotation_bonus: bool = False, continuous_yield_penalty: int = 0, disaster_yield_penalty: int = 0) -> tuple[dict[str, int], dict[str, int], bool, list[str], int, int]:
    # Balance path: fertilizer only buffs mutation rarity; weather may buff quality. Neither changes quantity.
    qty = 1
    applied_disaster_yield_penalty = min(max(0, int(disaster_yield_penalty or 0)), qty)
    qty = max(0, qty - applied_disaster_yield_penalty)
    applied_continuous_yield_penalty = min(max(0, int(continuous_yield_penalty or 0)), qty)
    qty = max(0, qty - applied_continuous_yield_penalty)
    disease_hit = bool(qty > 0 and float(disease_chance or 0.0) > 0 and random.SystemRandom().random() < float(disease_chance or 0.0))
    if disease_hit:
        qty = max(0, qty - 1)
    adds: dict[str, int] = {}
    quality_counts: dict[str, int] = {}
    mutations: list[str] = []
    for _ in range(qty):
        mutation = _crop_mutation_name(crop_name, planting_level, rotation_bonus=rotation_bonus, rare_bonus=rare_bonus)
        if mutation:
            item_name = mutation
            mutations.append(mutation)
        else:
            quality = _choose_quality(planting_level, bonus=max(0, crop_bonus))
            item_name = _quality_item_name(crop_name, quality)
        adds[_farm_item_id(item_name)] = adds.get(_farm_item_id(item_name), 0) + 1
        quality_counts[item_name] = quality_counts.get(item_name, 0) + 1
    return adds, quality_counts, disease_hit, mutations, applied_continuous_yield_penalty, applied_disaster_yield_penalty


def _yield_penalty_text(continuous_yield_penalty: int, disaster_yield_penalty: int) -> str:
    parts: list[str] = []
    if int(disaster_yield_penalty or 0) > 0:
        parts.append(f'（虫害减产-{int(disaster_yield_penalty)}份）')
    if int(continuous_yield_penalty or 0) > 0:
        parts.append(f'（连作减产-{int(continuous_yield_penalty)}份）')
    return ''.join(parts)


def _quality_counts_text(quality_counts: dict[str, int]) -> str:
    return '、'.join(f'{name}×{amount}' for name, amount in quality_counts.items())


def _harvest(uid: str, u: dict[str, Any]) -> str:
    now = beijing_now()
    withered = _clear_withered_fields(u, now)
    weather, _, crop_bonus, _ = _weather(_today())
    disaster_harvest_active = _disaster_penalty_active(uid, u, 'harvest_loss')
    disaster_yield_penalty = 0
    if disaster_harvest_active:
        crop_bonus = max(0, int(crop_bonus or 0) + int(DISASTER_EFFECTS['harvest_loss']['crop_quality_bonus_delta']))
        disaster_yield_penalty = int(DISASTER_EFFECTS['harvest_loss']['crop_yield_penalty'])
    _apply_weather_auto_watering(u, now)
    harvested: list[str] = []
    first_unlocks: list[str] = []
    harvested_fields: list[dict[str, Any]] = []
    total_adds: dict[str, int] = {}
    fertilizer_used = False
    weather_quality_bonus_active = False
    for field in _normalize_fields(u):
        crop_name = str(field.get('crop') or '')
        if not crop_name:
            continue
        ready_at = _parse_beijing_iso(str(field.get('ready_at') or ''))
        if not ready_at or ready_at > now or now > _wither_at(ready_at):
            continue
        use_fertilizer = bool(u.setdefault('buffs', {}).get('fertilizer_ready'))
        planting_level = _skill_level(u, 'planting')
        rare_bonus = 4 if use_fertilizer else 0
        quality_bonus = crop_bonus
        rotation_bonus = bool(field.get('rotation_bonus', False))
        continuous_yield_penalty = min(CONTINUOUS_CROP_YIELD_PENALTY_MAX, _safe_positive_int(field.get('continuous_yield_penalty'), 0))
        adds, quality_counts, disease_hit, mutations, applied_continuous_yield_penalty, applied_disaster_yield_penalty = _crop_harvest_items(crop_name, planting_level, quality_bonus, rare_bonus=rare_bonus, disease_chance=float(field.get('disease_chance', 0) or 0), rotation_bonus=rotation_bonus, continuous_yield_penalty=continuous_yield_penalty, disaster_yield_penalty=disaster_yield_penalty)
        for item_id, amount in adds.items():
            total_adds[item_id] = total_adds.get(item_id, 0) + int(amount)
        if use_fertilizer:
            fertilizer_used = True
        weather_quality_bonus_active = weather_quality_bonus_active or (int(crop_bonus or 0) > 0)
        quality_text = _quality_counts_text(quality_counts)
        penalty_text = _yield_penalty_text(applied_continuous_yield_penalty, applied_disaster_yield_penalty)
        disease_text = '（连作病虫害-1份）' if disease_hit else ''
        mutation_text = '｜变异' if mutations else ''
        harvested.append(f'{field["slot"]}号{quality_text}{penalty_text}{disease_text}{mutation_text}')
        if applied_continuous_yield_penalty:
            _stat(u, 'continuous_crop_yield_penalties', applied_continuous_yield_penalty)
        if applied_disaster_yield_penalty:
            _stat(u, 'disaster_crop_yield_penalties', applied_disaster_yield_penalty)
        if disease_hit:
            _stat(u, 'crop_disease_hits')
        for mutation_name in mutations:
            _stat(u, 'crop_mutations')
            if _dex(u, '变异作物', mutation_name):
                first_unlocks.append(mutation_name)
        harvested_fields.append(field)
        if crop_name == '黄金麦穗':
            _stat(u, 'golden_wheat')
        if _dex(u, '作物', crop_name):
            first_unlocks.append(crop_name)
    if not harvested:
        info = []
        if withered:
            info.append(f'枯萎清理：{"、".join(withered)}')
        info.append('还没有成熟作物')
        field_lines = [line for line in _field_summary(u).splitlines() if line.strip()]
        info.extend([f'田{line}' if line and line[0].isdigit() else line for line in field_lines[:3]])
        return _farm_scene_hud_reply(uid, u, info)
    try:
        warehouse_apply_changes(uid, adds=total_adds, reason='farm_harvest', source='farm_harvest')
    except WarehouseError:
        return '资产结算失败，收获暂未执行喵。'
    for field in harvested_fields:
        _clear_field(field)
    if fertilizer_used:
        u.setdefault('buffs', {}).pop('fertilizer_ready', None)
    _stat(u, 'harvest_actions')
    _title(u); u['updated_at'] = beijing_iso()
    extra = f'\n首次解锁图鉴：{"、".join(first_unlocks)}。' if first_unlocks else ''
    if crop_bonus > 0 and weather_quality_bonus_active:
        extra += f'\n天气加成：{weather} 仅提升了作物品质概率，不再额外增加产量份数。'
    if fertilizer_used:
        extra += '\n丰收肥料：本次仅提升稀有率，没有增加产量份数。'
    event = _maybe_farm_event()
    if event:
        _event_reward(uid, u, event, 'harvest')
    harvest_text = '、'.join(harvested[:3])
    if len(harvested) > 3:
        harvest_text += f'等{len(harvested)}项'
    info = [f'收获：{harvest_text}']
    if event:
        info.append(f'事件：{event}')
    return _farm_scene_hud_reply(uid, u, info)


def _steal_target_user_id(text: str, ctx: dict[str, Any]) -> str:
    mentions = _extract_mentioned_user_ids(ctx)
    if len(mentions) > 1:
        return '__MULTI__'
    if mentions:
        return mentions[0]
    raw = str(text or '').strip()
    for prefix in STEAL_COMMANDS:
        if raw.startswith(prefix):
            raw = raw[len(prefix):].strip()
            break
    raw = _strip_mentions(raw, ctx)
    digits = ''.join(ch for ch in raw if ch.isdigit())
    return digits


def _steal_crop(uid: str, thief: dict[str, Any], data: dict[str, Any], ctx: dict[str, Any], text: str) -> str:
    target_uid = _steal_target_user_id(text, ctx)
    if target_uid == '__MULTI__':
        return '一次只能偷一个人的菜喵。'
    if not target_uid:
        return '请 @一个农场主，例如：偷菜 @用户。'
    if target_uid == uid:
        return '不能偷自己的菜喵，成熟了直接“收获”就好。'
    users = data.get('users', {}) if isinstance(data.get('users'), dict) else {}
    target = users.get(target_uid)
    if not isinstance(target, dict):
        return '对方还没有农场喵。'
    now = beijing_now()
    target_name = _target_display_name(ctx, target_uid, str(target.get('name') or ''))
    if target_name and target_name != str(target.get('name') or ''):
        target['name'] = target_name
    withered = _clear_withered_fields(target, now)
    _, _, crop_bonus, _ = _weather(_today())
    candidates: list[dict[str, Any]] = []
    for field in _normalize_fields(target):
        crop_name = str(field.get('crop') or '')
        if not crop_name:
            continue
        ready_at = _parse_beijing_iso(str(field.get('ready_at') or ''))
        if not ready_at or ready_at > now or now < _steal_expose_at(ready_at) or now > _wither_at(ready_at):
            continue
        candidates.append({'field': field, 'crop': crop_name, 'value': int(CROP_BY_NAME.get(crop_name, {}).get('value', 0) or 0)})
    if not candidates:
        prefix = f'顺手清理了对方枯萎作物：{"、".join(withered)}。\n' if withered else ''
        return f'{prefix}对方没有成熟超过 10 分钟且未枯萎的作物可偷喵。'
    target_protected_at = _parse_beijing_iso(str(target.get('last_stolen_at') or ''))
    if target_protected_at:
        wait = STEAL_COOLDOWN_SECONDS - int((now - target_protected_at).total_seconds())
        if wait > 0:
            return f'{target_name} 正在偷菜保护中喵（10分钟）。还需约 {max(1, (wait + 59) // 60)} 分钟。'
    if int(thief.get('energy', 0) or 0) < 1:
        return f'行动力用完了，{_energy_next_recover_text(thief)}。'
    _consume_energy(thief)
    scarecrow_count = min(SCARECROW_MAX_STACKS, max(0, int(target.setdefault('permanent', {}).get('稻草人', 0) or 0)))
    block_rate = scarecrow_count * SCARECROW_STEAL_BLOCK_RATE
    if scarecrow_count > 0 and random.SystemRandom().random() < block_rate:
        _stat(thief, 'steal_blocked')
        _stat(target, 'scarecrow_blocks')
        thief['updated_at'] = beijing_iso(); target['updated_at'] = beijing_iso()
        withered_text = f'\n顺手清理枯萎：{"、".join(withered)}。' if withered else ''
        return f'【铁血农场｜偷菜】{target_name} 的稻草人吓退了你，本次偷菜失败。\n行动力：{int(thief.get("energy", 0))}/{DAILY_ENERGY}｜恢复：{_energy_next_recover_text(thief)}{withered_text}'[:1000]
    chosen = sorted(candidates, key=lambda item: (-int(item['value']), _safe_positive_int(item['field'].get('slot'), 0)))[0]
    field = chosen['field']
    crop_name = str(chosen['crop'])
    adds, quality_counts, _disease_hit, _mutations, _applied_continuous_yield_penalty, _applied_disaster_yield_penalty = _crop_harvest_items(crop_name, _skill_level(target, 'planting'), crop_bonus)
    try:
        warehouse_apply_changes(uid, adds=adds, reason='farm_steal', source='farm_steal')
    except WarehouseError:
        return '资产结算失败，偷菜暂未执行喵。'
    first_unlocks: list[str] = []
    if _dex(thief, '作物', crop_name):
        first_unlocks.append(crop_name)
    stolen_text = f'{field["slot"]}号{_quality_counts_text(quality_counts)}'
    _clear_field(field)
    _stat(thief, 'steal_actions')
    _stat(target, 'crops_stolen', 1)
    target['last_stolen_at'] = beijing_iso()
    thief['updated_at'] = beijing_iso(); target['updated_at'] = beijing_iso()
    extra = f'\n首次解锁图鉴：{"、".join(first_unlocks)}。' if first_unlocks else ''
    withered_text = f'\n顺手清理枯萎：{"、".join(withered)}。' if withered else ''
    return f'【铁血农场｜偷菜】从 {target_name} 的农田偷到：{stolen_text}。{extra}\n行动力：{int(thief.get("energy", 0))}/{DAILY_ENERGY}｜恢复：{_energy_next_recover_text(thief)}{withered_text}'[:1000]


def _buy_field(uid: str, u: dict[str, Any]) -> str:
    fields = _normalize_fields(u)
    if len(fields) >= MAX_FIELDS:
        return f'农田已达到上限 {MAX_FIELDS} 块喵。'
    cost = FIELD_BASE_COST + (len(fields) - 1) * FIELD_COST_INCREMENT
    if not _spend_farm_coins(u, cost):
        return f'农场币不足喵。购买第 {len(fields)+1} 块农田需要 {cost} 农场币，你现在有 {_farm_coin_balance(u)}。'
    fields.append({'slot': len(fields) + 1, 'crop': '', 'seed': '', 'planted_at': '', 'ready_at': ''})
    u['fields'] = fields
    u['updated_at'] = beijing_iso()
    return f'购买成功！新增 {len(fields)} 号农田，花费 {cost} 农场币，剩余 {_farm_coin_balance(u)}。\n当前农田：\n{_field_summary(u)}'



def _house_furniture_candidates(u: dict[str, Any]) -> list[str]:
    stats = u.get('stats') if isinstance(u.get('stats'), dict) else {}
    dex = u.get('dex') if isinstance(u.get('dex'), dict) else {}
    dex_total = _dex_total(u)
    owned = [name for _slot, name in sorted(_house_furniture(u).items())]
    items = owned + ['新手木桌']
    if int(stats.get('orders_done', 0) or 0) > 0:
        items.append('订单夹板')
    if int(stats.get('harvest_actions', 0) or 0) >= 10:
        items.append('丰收相框')
    if int(stats.get('fish_actions', 0) or 0) >= 10:
        items.append('鱼拓挂画')
    if int(stats.get('process_actions', 0) or 0) > 0:
        items.append('迷你加工台')
    if dex_total >= 10:
        items.append('图鉴展示柜')
    if dex_total >= 20:
        items.append('珍藏标本架')
    if int(stats.get('legendary_fish', 0) or 0) > 0:
        items.append('传说鱼缸')
    if int(stats.get('building_upgrades', 0) or 0) >= 5:
        items.append('建筑师工具墙')
    if int(stats.get('npc_commissions_done', 0) or 0) >= 5:
        items.append('NPC感谢信墙')
    return items


def _house_achievements(u: dict[str, Any]) -> list[str]:
    stats = u.get('stats') if isinstance(u.get('stats'), dict) else {}
    achievements: list[str] = []
    checks = [
        ('订单达人', int(stats.get('orders_done', 0) or 0) >= 5),
        ('钓鱼老手', int(stats.get('fish_actions', 0) or 0) >= 20),
        ('勤劳农夫', int(stats.get('harvest_actions', 0) or 0) >= 20),
        ('加工能手', int(stats.get('process_actions', 0) or 0) >= 10),
        ('委托跑腿王', int(stats.get('npc_commissions_done', 0) or 0) >= 10),
        ('农场工程师', int(stats.get('building_upgrades', 0) or 0) >= 5),
    ]
    for name, ok in checks:
        if ok:
            achievements.append(name)
    return achievements


def _house_reply(u: dict[str, Any]) -> str:
    level = _building_level(u, '农场小屋')
    slots = _house_slot_capacity(u)
    furniture = _house_furniture_candidates(u)
    shown = furniture[:slots]
    hidden = max(0, len(furniture) - len(shown))
    achievements = _house_achievements(u)
    dex = u.get('dex') if isinstance(u.get('dex'), dict) else {}
    dex_total = _dex_total(u)
    if level >= BUILDINGS['农场小屋']['max']:
        upgrade_text = '升级：已满级，展示位已达上限。'
    else:
        cost = BUILDINGS['农场小屋']['costs'][level]
        upgrade_text = f'升级：发送“升级建筑 农场小屋”增加 1 个展示位并提高恢复速度（{cost} 农场币）。'
    return (f'【农场小屋】Lv{level}/{BUILDINGS["农场小屋"]["max"]}｜展示位 {slots}（基础{HOUSE_BASE_SLOTS}+升级{level}）\n'
            f'体力恢复：每 {_energy_recover_seconds(u)//60} 分钟 +1\n'
            f'家具：{("、".join(shown) if shown else "暂无")} {f"（另有{hidden}件待展示）" if hidden else ""}\n'
            f'成就：{("、".join(achievements[:8]) if achievements else "暂无成就，继续种田/钓鱼/订单解锁")}\n'
            f'图鉴：已解锁 {dex_total} 项｜发送“农场图鉴”查看详情\n'
            f'{upgrade_text}')[:1200]

def _buildings_reply(u: dict[str, Any]) -> str:
    media = _buildings_media(u)
    if media:
        return media
    buildings = _normalize_buildings(u)
    lines = ['【铁血农场｜建筑】']
    for name, spec in BUILDINGS.items():
        level = int(buildings.get(name, 0) or 0)
        costs = list(spec.get('costs') or [])
        next_text = '满级' if level >= int(spec.get('max', 0) or 0) else f'升级 {costs[level]} 农场币'
        lines.append(f'• {name} Lv{level}/{spec["max"]}｜{spec["desc"]}｜{next_text}')
    free_left = max(0, int(u.get('terrain_free_changes', 0) or 0))
    free_text = f'｜新手免费 {free_left} 次' if free_left else ''
    lines.append(f'• 地形 当前{_terrain_label(u)}｜山谷/河畔/平原｜切换 {TERRAIN_SWITCH_COST} 农场币{free_text}')
    lines.append('升级：升级建筑 <建筑名>，例如：升级建筑 加工坊')
    lines.append('地形：农场建筑 地形 <山谷/河畔/平原>')
    return '\n'.join(lines)[:1200]


def _upgrade_building(u: dict[str, Any], text: str) -> str:
    arg = str(text or '').strip()
    for prefix in BUILDING_UPGRADE_PREFIXES:
        if arg.startswith(prefix):
            arg = arg[len(prefix):].strip()
            break
    name = BUILDING_ALIASES.get(arg, arg)
    if name not in BUILDINGS:
        return '要升级哪个建筑喵？可选：' + '、'.join(BUILDINGS)
    buildings = _normalize_buildings(u)
    level = int(buildings.get(name, 0) or 0)
    spec = BUILDINGS[name]
    if level >= int(spec.get('max', 0) or 0):
        return f'{name} 已满级喵。'
    costs = list(spec.get('costs') or [])
    cost = int(costs[level])
    if not _spend_farm_coins(u, cost):
        return f'农场币不足喵。{name} 升到 Lv{level + 1} 需要 {cost}，你现在有 {_farm_coin_balance(u)}。'
    buildings[name] = level + 1
    u['updated_at'] = beijing_iso()
    _stat(u, 'building_upgrades')
    _gain_skill(u, 'crafting')
    return f'建筑升级完成：{name} Lv{level + 1}/{spec["max"]}（-{cost} 农场币，剩余 {_farm_coin_balance(u)}）。效果：{spec["desc"]}'


def _specialization_reply(u: dict[str, Any]) -> str:
    current = _specialization(u) or '未选择'
    lines = [f'【铁血农场｜专精】当前：{current}｜主修技能获得 +50% 熟练度｜主修上限Lv{MAX_SKILL_LEVEL}，非主修上限Lv{NON_SPECIALIZED_SKILL_LEVEL_CAP}']
    for name, desc in SPECIALIZATIONS.items():
        skill = SPECIALIZATION_SKILL.get(name, '')
        level = _skill_level(u, skill) if skill else 0
        cap = _skill_level_cap(u, skill) if skill else NON_SPECIALIZED_SKILL_LEVEL_CAP
        lines.append(f'• {name}：{desc}｜对应{SKILL_LABELS.get(skill, skill)}Lv{level}/上限{cap}')
    lines.append(f'非主修经验可继续累计但效果最高到 Lv{NON_SPECIALIZED_SKILL_LEVEL_CAP}；首次选择免费；切换专精 {SPECIALIZATION_SWITCH_COST} 农场币。指令：选择专精 <名称>')
    return '\n'.join(lines)[:1200]


def _choose_specialization(u: dict[str, Any], text: str) -> str:
    arg = str(text or '').strip()
    for prefix in SPECIALIZATION_PREFIXES:
        if arg.startswith(prefix):
            arg = arg[len(prefix):].strip()
            break
    name = SPECIALIZATION_ALIASES.get(arg, arg)
    if name not in SPECIALIZATIONS:
        return '可选专精：' + '、'.join(SPECIALIZATIONS)
    current = _specialization(u)
    if current == name:
        return f'你当前已经是{name}专精喵。'
    if current and not _spend_farm_coins(u, SPECIALIZATION_SWITCH_COST):
        return f'切换专精需要 {SPECIALIZATION_SWITCH_COST} 农场币，你现在有 {_farm_coin_balance(u)}。'
    u['specialization'] = name
    u['specialization_bonus_progress'] = 0
    u['updated_at'] = beijing_iso()
    cost_text = '免费' if not current else f'-{SPECIALIZATION_SWITCH_COST} 农场币'
    return f'专精已设为：{name}（{cost_text}）。{SPECIALIZATIONS[name]}'


_BUILDING_ICON_MANIFEST_CACHE: dict[str, Any] | None = None
_BUILDING_ICON_SLUGS = {
    '谷仓': 'barn',
    '温室': 'greenhouse',
    '鱼塘': 'fish_pond',
    '加工坊': 'workshop',
    '保险站': 'insurance_booth',
    '农场小屋': 'farm_cottage',
}


def _building_icon_manifest() -> dict[str, Any]:
    global _BUILDING_ICON_MANIFEST_CACHE
    if _BUILDING_ICON_MANIFEST_CACHE is not None:
        return _BUILDING_ICON_MANIFEST_CACHE
    path = BUILDING_ICON_DIR / 'manifest.json'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        data = {}
    _BUILDING_ICON_MANIFEST_CACHE = data if isinstance(data, dict) else {}
    return _BUILDING_ICON_MANIFEST_CACHE


def _building_icon_path(name: str) -> str:
    clean = str(name or '').strip()
    row = _building_icon_manifest().get(clean) or _building_icon_manifest().get(_BUILDING_ICON_SLUGS.get(clean, clean))
    filename = ''
    if isinstance(row, dict):
        filename = str(row.get('file') or row.get('icon') or '')
    elif isinstance(row, str):
        filename = row
    path = BUILDING_ICON_DIR / filename if filename else BUILDING_ICON_DIR / f'{_BUILDING_ICON_SLUGS.get(clean, clean)}.png'
    return str(path) if path.exists() else ''


def _process_template_rows(u: dict[str, Any]) -> list[dict[str, Any]]:
    workshop = _building_level(u, '加工坊')
    rows: list[dict[str, Any]] = []
    for name, recipe in PROCESS_RECIPES.items():
        need_level = int(recipe.get('level', 1) or 1)
        req = ' + '.join(f'{k}×{v}' for k, v in dict(recipe.get('req') or {}).items())
        out = ' + '.join(f'{k}×{v}' for k, v in dict(recipe.get('out') or {}).items())
        unlocked = workshop >= need_level
        rows.append({
            'section': '加工配方',
            'name': name,
            'meta': f'加工坊 Lv{need_level}｜{("可做" if unlocked else "未解锁")}',
            'price': '行动力 1/份',
            'desc': f'{req} → {out}',
            'tag': '可做' if unlocked else '锁定',
            'owned': '',
            'icon': _asset_icon_path(name),
        })
    return rows


def _process_list_media(u: dict[str, Any]) -> str:
    return _render_shop_inventory(
        '铁血农场｜加工',
        _process_template_rows(u),
        subtitle=f'加工坊 Lv{_building_level(u, "加工坊")}｜每份消耗 1 行动力',
        footer='指令：加工 <成品名> [数量]',
        columns=2,
    )


def _building_template_rows(u: dict[str, Any]) -> list[dict[str, Any]]:
    buildings = _normalize_buildings(u)
    rows: list[dict[str, Any]] = []
    for name, spec in BUILDINGS.items():
        level = int(buildings.get(name, 0) or 0)
        max_level = int(spec.get('max', 0) or 0)
        costs = list(spec.get('costs') or [])
        next_text = '满级' if level >= max_level else f'{int(costs[level])} 农场币'
        rows.append({
            'section': '建筑',
            'name': name,
            'meta': f'Lv{level}/{max_level}',
            'price': next_text,
            'desc': str(spec.get('desc') or ''),
            'tag': '满级' if level >= max_level else '可升级',
            'owned': '',
            'icon': _building_icon_path(name),
        })
    free_left = max(0, int(u.get('terrain_free_changes', 0) or 0))
    rows.append({
        'section': '地形',
        'name': f'当前：{_terrain_label(u)}',
        'meta': '山谷 / 河畔 / 平原',
        'price': f'{TERRAIN_SWITCH_COST} 农场币' + (f'｜免费{free_left}次' if free_left else ''),
        'desc': '切换农场背景地形，不影响生产数值。',
        'tag': '地形',
        'owned': '',
        'icon': '',
    })
    return rows


def _buildings_media(u: dict[str, Any]) -> str:
    return _render_shop_inventory(
        '铁血农场｜建筑',
        _building_template_rows(u),
        subtitle=f'当前地形：{_terrain_label(u)}｜农场币 {_farm_coin_balance(u)}',
        footer='升级建筑 <建筑名>｜农场建筑 地形 <山谷/河畔/平原>',
        columns=2,
    )


def _recipe_text(name: str, recipe: dict[str, Any]) -> str:
    req = ' + '.join(f'{k}×{v}' for k, v in dict(recipe.get('req') or {}).items())
    out = ' + '.join(f'{k}×{v}' for k, v in dict(recipe.get('out') or {}).items())
    return f'{name}｜加工坊Lv{int(recipe.get("level", 1))}｜{req} → {out}'


def _process_reply(uid: str, u: dict[str, Any], text: str) -> str:
    arg = str(text or '').strip()
    for prefix in PROCESS_PREFIXES:
        if arg.startswith(prefix):
            arg = arg[len(prefix):].strip()
            break
    workshop = _building_level(u, '加工坊')
    if not arg:
        media = _process_list_media(u)
        if media:
            return media
        lines = [f'【铁血农场｜加工】加工坊 Lv{workshop}']
        for name, recipe in PROCESS_RECIPES.items():
            mark = '可做' if workshop >= int(recipe.get('level', 1)) else '未解锁'
            lines.append(f'• {_recipe_text(name, recipe)}｜{mark}')
        lines.append('指令：加工 <成品名> [数量]，每份消耗 1 行动力。')
        return '\n'.join(lines)[:1200]
    name, count = _split_trailing_count(arg, max_count=99)
    if name not in PROCESS_RECIPES:
        return '没有这个加工配方喵。发送“农场加工”查看。'
    recipe = PROCESS_RECIPES[name]
    need_level = int(recipe.get('level', 1))
    if workshop < need_level:
        return f'{name} 需要加工坊 Lv{need_level}，当前 Lv{workshop}。'
    if int(u.get('energy', 0) or 0) < count:
        return f'行动力不足：加工 {name}×{count} 需要 {count} 点，当前 {int(u.get("energy", 0) or 0)}/{DAILY_ENERGY}，{_energy_next_recover_text(u)}。'
    req_single = {str(k): int(v) for k, v in dict(recipe.get('req') or {}).items()}
    req = {k: v * count for k, v in req_single.items()}
    missing = [f'{k}×{v - _warehouse_count_base(uid, k)}' for k, v in req.items() if _warehouse_count_base(uid, k) < v]
    if missing:
        return f'材料不足：还缺 {"、".join(missing)}。'
    out_single = {str(k): int(v) for k, v in dict(recipe.get('out') or {}).items()}
    out: dict[str, int] = {k: v * count for k, v in out_single.items()}
    crafting_level = _skill_level(u, 'crafting')
    bonus_count = 0
    if crafting_level >= 3:
        chance = min(0.30, 0.05 + crafting_level * 0.02)
        for _ in range(count):
            if random.SystemRandom().random() < chance:
                bonus_count += 1
        if bonus_count > 0:
            first_key = next(iter(out))
            out[first_key] += bonus_count
    removes = _warehouse_base_remove_plan(uid, req)
    adds = {_farm_item_id(k): v for k, v in out.items()}
    try:
        warehouse_apply_changes(uid, removes=removes, adds=adds, reason='farm_process', source='farm_process')
    except WarehouseError:
        return '加工结算失败，材料未消耗喵。'
    for _ in range(count):
        _consume_energy(u)
    for item in out:
        _dex(u, '加工品', item)
    for _ in range(count):
        _gain_skill(u, 'crafting')
    _stat(u, 'process_actions', count)
    u['updated_at'] = beijing_iso()
    out_text = '、'.join(f'{k}×{v}' for k, v in out.items())
    bonus_text = f'（工匠额外 +{bonus_count}）' if bonus_count else ''
    title = '批量加工' if count > 1 else '加工'
    return f'【铁血农场｜{title}】完成 {name}×{count}：获得 {out_text}{bonus_text}。行动力：{int(u.get("energy", 0))}/{DAILY_ENERGY}｜恢复：{_energy_next_recover_text(u)}'


WEEKLY_COMMISSION_THEMES = {
    'mon': {'npc': '老铁（周一调度）', 'line': '周一开工，老铁要你先把基础补给备齐。', 'req': {'小麦': 2, '土豆': 1}, 'farm_coins': 26},
    'wed': {'npc': '喵喵（周三突发）', 'line': '周三半程突发，喵喵要一份应急物资。', 'req': {'番茄': 1, '鲫鱼': 1}, 'farm_coins': 30},
    'sun': {'npc': '老周（周末收束）', 'line': '周末结算前，老周想收最后一批渔获。', 'req': {'鲤鱼': 1, '鲈鱼': 1}, 'farm_coins': 34},
}


def _weekly_theme_key_for_now() -> str:
    wd = int(beijing_now().weekday())
    if wd == 0:
        return 'mon'
    if wd == 2:
        return 'wed'
    if wd >= 5:
        return 'sun'
    return ''


def _weekly_themed_commission() -> dict[str, Any] | None:
    key = _weekly_theme_key_for_now()
    if not key:
        return None
    tpl = WEEKLY_COMMISSION_THEMES.get(key)
    if not isinstance(tpl, dict):
        return None
    return {
        'id': 'weekly',
        'npc': str(tpl.get('npc') or '周闻委托'),
        'line': str(tpl.get('line') or ''),
        'req': {str(k): int(v) for k, v in dict(tpl.get('req') or {}).items()},
        'farm_coins': int(tpl.get('farm_coins') or 28),
        'done': False,
    }


def _daily_commission(uid: str, today: str | None = None) -> dict[str, Any]:
    date_key = today or _today()
    rng = _rng_for('farm_npc_commission', uid, date_key)
    npc = dict(rng.choice(NPCS))
    return {'date': date_key, 'npc': npc['name'], 'line': npc['line'], 'req': dict(npc['req']), 'farm_coins': int(npc['reward']), 'done': False}


def _logistics_reward_rate(u: dict[str, Any]) -> float:
    return min(0.20, _skill_level(u, 'logistics') * 0.02)


def _commission_reward(u: dict[str, Any], base: int, *, npc_multiplier: float = 1.0) -> int:
    return int(round(int(base) * (1 + _logistics_reward_rate(u)) * float(npc_multiplier or 1.0)))


def _farm_coin_reward_note(base: int, *, warehouse_level: int = 0, logistics_level: int = 0, npc_multiplier: float = 1.0, npc_level: str = '') -> str:
    parts: list[str] = [f'基础{int(base or 0)}']
    if int(warehouse_level or 0) > 0:
        parts.append(f'谷仓+{int(warehouse_level) * 5}%')
    if int(logistics_level or 0) > 0:
        parts.append(f'后勤Lv{int(logistics_level)}+{min(20, int(logistics_level) * 2)}%')
    if float(npc_multiplier or 1.0) > 1.0:
        parts.append(f'NPC关系({npc_level or "熟悉"})×{float(npc_multiplier):.1f}')
    return f'（{"，".join(parts)}）'


def _commission_alias_note(source_command: str) -> str:
    return '\n（订单已并入委托板）' if str(source_command or '').strip() in ORDER_ALIAS_TO_COMMISSION_COMMANDS else ''


def _base_item_value(name: str) -> int:
    base_values = {x['name']: int(x['value']) for x in CROPS + FISH + JUNK}
    base_values.update(FISH_KING_VALUES)
    base_values.update(MUTATION_VALUES)
    base_values.update(PROCESSED_PRODUCTS)
    quality, base_name = _split_quality_name(name)
    if base_name in PROCESSED_PRODUCTS and quality == '普通':
        return int(PROCESSED_PRODUCTS[base_name])
    if base_name not in base_values:
        return 0
    return _quality_value(name, int(base_values[base_name]))


def _production_energy_units(name: str, _seen: set[str] | None = None) -> int:
    base_name = _split_quality_name(name)[1]
    seen = set(_seen or set())
    if base_name in seen:
        return 0
    if base_name in PROCESSED_PRODUCTS:
        seen.add(base_name)
        recipe = PROCESS_RECIPES.get(base_name) if isinstance(PROCESS_RECIPES.get(base_name), dict) else {}
        req = recipe.get('req') if isinstance(recipe.get('req'), dict) else {}
        ingredient_units = sum(_production_energy_units(str(k), seen) * max(0, int(v or 0)) for k, v in req.items())
        return 1 + ingredient_units
    if base_name in CROP_BY_NAME or base_name in _fish_product_names() or base_name in {str(x['name']) for x in JUNK} or base_name in FISH_KING_VALUES or base_name in MUTATION_VALUES:
        return 1
    return 0


def _commission_req_material_value(req: dict[str, int]) -> int:
    return sum(_base_item_value(str(k)) * max(0, int(v or 0)) for k, v in dict(req or {}).items())


def _commission_req_energy_value(req: dict[str, int]) -> int:
    units = sum(_production_energy_units(str(k)) * max(0, int(v or 0)) for k, v in dict(req or {}).items())
    return units * COMMISSION_ENERGY_COIN_VALUE


def _commission_req_has_processed(req: dict[str, int]) -> bool:
    return any(_split_quality_name(str(k))[1] in PROCESSED_PRODUCTS for k in dict(req or {}))


def _commission_economy_reward(req: dict[str, int], *, kind: str = 'daily') -> int:
    clean_req = {str(k): max(0, int(v or 0)) for k, v in dict(req or {}).items() if int(v or 0) > 0}
    if not clean_req:
        return 0
    material_value = _commission_req_material_value(clean_req)
    energy_value = _commission_req_energy_value(clean_req)
    multiplier = COMMISSION_WEEKLY_MULTIPLIER if str(kind or '') == 'weekly' else COMMISSION_DAILY_MULTIPLIER
    if _commission_req_has_processed(clean_req):
        multiplier = max(multiplier, COMMISSION_PROCESSED_MULTIPLIER)
    return max(1, int(round((material_value + energy_value) * multiplier)))


def _commission_item_base_reward(item: dict[str, Any], *, kind: str = '') -> int:
    req = item.get('req') if isinstance(item.get('req'), dict) else {}
    computed = _commission_economy_reward(req, kind=kind or str(item.get('kind') or 'daily'))
    stored = max(0, int(item.get('farm_coins') or item.get('coins') or 0))
    return max(stored, computed or stored or 20)


def _npc_meta(u: dict[str, Any]) -> dict[str, Any]:
    meta = u.setdefault('npc_meta', {})
    if not isinstance(meta, dict):
        meta = {}
        u['npc_meta'] = meta
    aff = meta.setdefault('affinity', {})
    if not isinstance(aff, dict):
        aff = {}
        meta['affinity'] = aff
    names = meta.setdefault('npc_names', {})
    if not isinstance(names, dict):
        names = {}
        meta['npc_names'] = names
    visit = meta.setdefault('visit', {'active': None, 'last_trigger_at': '', 'today_count': 0, 'today': _today()})
    if not isinstance(visit, dict):
        visit = {'active': None, 'last_trigger_at': '', 'today_count': 0, 'today': _today()}
        meta['visit'] = visit
    weekly = meta.setdefault('weekly_story', {'week_key': '', 'stage_flags': {'mon': False, 'wed': False, 'sun': False}, 'ending_claimed': False})
    if not isinstance(weekly, dict):
        weekly = {'week_key': '', 'stage_flags': {'mon': False, 'wed': False, 'sun': False}, 'ending_claimed': False}
        meta['weekly_story'] = weekly
    return meta


def _npc_relation_level(score: int) -> str:
    if score >= 50:
        return '朋友'
    if score >= 20:
        return '熟悉'
    return '陌生'


def _npc_relation_multiplier(score: int) -> float:
    if score >= 50:
        return 1.20
    if score >= 20:
        return 1.10
    return 1.00


def _npc_id_by_name(name: str) -> str:
    text = str(name or '').strip()
    if '老周' in text:
        return 'laozhou'
    if '喵喵' in text:
        return 'miaomiao'
    if '老铁' in text:
        return 'laotie'
    clean = re.sub(r'\s+', '', text)
    if not clean:
        return ''
    return 'npc_' + hashlib.sha1(clean.encode('utf-8')).hexdigest()[:12]


def _remember_npc_name(u: dict[str, Any], npc_name: str) -> str:
    npc_id = _npc_id_by_name(npc_name)
    if not npc_id:
        return ''
    meta = _npc_meta(u)
    names = meta.setdefault('npc_names', {})
    if isinstance(names, dict):
        names[npc_id] = str(npc_name or '').strip()[:40]
    return npc_id


def _add_npc_relation(u: dict[str, Any], npc_name: str, delta: int) -> tuple[int, int]:
    npc_id = _remember_npc_name(u, npc_name)
    if not npc_id or int(delta or 0) <= 0:
        return 0, 0
    meta = _npc_meta(u)
    aff = meta.setdefault('affinity', {})
    if not isinstance(aff, dict):
        aff = {}
        meta['affinity'] = aff
    old = int(aff.get(npc_id, 0) or 0)
    new = old + int(delta)
    aff[npc_id] = new
    return old, new


def _commission_relation_gain(item: dict[str, Any]) -> int:
    return 3 if str(item.get('kind') or '') == 'weekly' else 1


def _commission_npc_weight(npc_name: str, bias: dict[str, Any] | None = None) -> int:
    base = 1
    if not isinstance(bias, dict):
        return base
    npc_id = _npc_id_by_name(npc_name)
    if not npc_id:
        return base
    bonus = int(bias.get(npc_id, 0) or 0)
    return max(1, base + max(0, bonus))


def _rollover_commission_bias(meta: dict[str, Any], today: str) -> dict[str, Any]:
    bias = meta.get('commission_bias') if isinstance(meta.get('commission_bias'), dict) else {}
    bias_date = str(meta.get('commission_bias_date') or '')
    if not bias:
        return {}
    if bias_date == today:
        return {str(k): max(0, int(v or 0)) for k, v in bias.items() if int(v or 0) > 0}
    # day passed: decay by 1 then keep for current day
    decayed = {str(k): max(0, int(v or 0) - 1) for k, v in bias.items()}
    decayed = {k: v for k, v in decayed.items() if v > 0}
    meta['commission_bias'] = decayed
    meta['commission_bias_date'] = today
    return decayed


def _npc_name_by_id(npc_id: str, meta: dict[str, Any] | None = None) -> str:
    key = str(npc_id or '').strip().lower()
    fixed = {'laozhou': '老周', 'miaomiao': '喵喵', 'laotie': '老铁'}
    if key in fixed:
        return fixed[key]
    names = (meta or {}).get('npc_names') if isinstance(meta, dict) else {}
    if isinstance(names, dict):
        name = str(names.get(key) or '').strip()
        if name:
            return name
    return key or '未知'


def _npc_relation_info(u: dict[str, Any], npc_name: str) -> tuple[str, int, float]:
    meta = _npc_meta(u)
    aff = meta.get('affinity') if isinstance(meta.get('affinity'), dict) else {}
    npc_id = _remember_npc_name(u, npc_name)
    score = int(aff.get(npc_id, 0) or 0) if npc_id else 0
    level = _npc_relation_level(score)
    return level, score, _npc_relation_multiplier(score)


def _cleanup_expired_encounter(meta: dict[str, Any]) -> None:
    enc = meta.get('encounter') if isinstance(meta.get('encounter'), dict) else {}
    active = enc.get('active') if isinstance(enc.get('active'), dict) else None
    if not active:
        return
    created = str(active.get('created_at') or '')
    if not created:
        return
    dt = _parse_beijing_iso(created)
    if not dt:
        return
    if (beijing_now() - dt).total_seconds() >= NPC_ENCOUNTER_EXPIRE_SECONDS:
        enc['active'] = None
        meta['encounter'] = enc


def _npc_status(u: dict[str, Any]) -> str:
    meta = _npc_meta(u)
    aff = meta.get('affinity') if isinstance(meta.get('affinity'), dict) else {}
    rows = [('laozhou', '老周（渔夫）'), ('miaomiao', '喵喵（黑市猫娘）'), ('laotie', '老铁（后勤）')]
    names = meta.get('npc_names') if isinstance(meta.get('npc_names'), dict) else {}
    aff_rows = meta.get('affinity') if isinstance(meta.get('affinity'), dict) else {}
    for key, score in sorted(aff_rows.items(), key=lambda kv: int(kv[1] or 0), reverse=True):
        skey = str(key or '')
        if skey in {'laozhou', 'miaomiao', 'laotie'}:
            continue
        label = str(names.get(skey) or skey).strip()
        if label:
            rows.append((skey, label[:40]))
    enc = meta.get('encounter') if isinstance(meta.get('encounter'), dict) else {}
    if str(enc.get('date') or '') != _today():
        enc = {'date': _today(), 'active': None, 'count': 0}
        meta['encounter'] = enc
    _cleanup_expired_encounter(meta)
    enc = meta.get('encounter') if isinstance(meta.get('encounter'), dict) else {}
    lines = ['【铁血农场｜NPC关系】']
    for key, name in rows:
        score = int(aff.get(key, 0) or 0)
        lines.append(f'- {name}：{_npc_relation_level(score)}（好感 {score}）')
    lines.append(f'今日偶遇：{int(enc.get("count", 0) or 0)}/2')
    if isinstance(enc.get('active'), dict):
        created = _parse_beijing_iso(str((enc.get('active') or {}).get('created_at') or ''))
        left = ''
        if created:
            remain = max(0, NPC_ENCOUNTER_EXPIRE_SECONDS - int((beijing_now() - created).total_seconds()))
            left = f'（约剩 {remain//60} 分钟）'
        lines.append(f'当前有待处理偶遇{left}：发送「偶遇」查看并选择。')
    return '\n'.join(lines)


def _npc_visit_reply(user_id: str, u: dict[str, Any], text: str) -> str:
    meta = _npc_meta(u)
    visit = meta.get('visit') if isinstance(meta.get('visit'), dict) else {}
    today = _today()
    if str(visit.get('today') or '') != today:
        visit['today'] = today
        visit['today_count'] = 0
    active = visit.get('active') if isinstance(visit.get('active'), dict) else None
    cmd = str(text or '').strip()
    if cmd == '农场来访':
        if active:
            return _npc_event_hud_reply(user_id, u, str(active.get('npc_name') or '访客'), ['【农场来访】', f"{active.get('npc_name', '访客')}：{active.get('line', '')}", '可用：接待来访 / 婉拒来访'])
        if int(visit.get('today_count', 0) or 0) >= 3:
            return '【农场来访】今天已经没有新的访客了喵。'
        candidates = [
            {'npc_id': 'laozhou', 'npc_name': '老周', 'line': '老周扛着渔网来问：要不要帮我清点今天的鱼获？', 'coin': 16, 'aff': 3},
            {'npc_id': 'miaomiao', 'npc_name': '喵喵', 'line': '喵喵抱着纸箱凑过来：我这里有点临时活，接不接？', 'coin': 14, 'aff': 3},
            {'npc_id': 'laotie', 'npc_name': '老铁', 'line': '老铁翻着账本叹气：仓库盘点缺人，来搭把手？', 'coin': 18, 'aff': 2},
        ]
        pick = random.SystemRandom().choice(candidates)
        visit['active'] = pick
        visit['today_count'] = int(visit.get('today_count', 0) or 0) + 1
        visit['last_trigger_at'] = beijing_iso()
        u['updated_at'] = beijing_iso()
        return _npc_event_hud_reply(user_id, u, str(pick.get('npc_name') or '访客'), ['【农场来访】', f"{pick['npc_name']}来访：{pick['line']}", '可用：接待来访 / 婉拒来访'])
    if not active:
        return '当前没有待处理来访，发送「农场来访」看看今天谁会来。'
    if cmd == '婉拒来访':
        who = str(active.get('npc_name') or '访客')
        visit['active'] = None
        u['updated_at'] = beijing_iso()
        return _npc_event_hud_reply(user_id, u, who, ['【农场来访】', f'婉拒了 {who} 的来访', '对方点点头离开了。'])
    if cmd == '接待来访':
        who = str(active.get('npc_name') or '访客')
        coin = int(active.get('coin', 12) or 12)
        aff_delta = int(active.get('aff', 2) or 2)
        npc_id = str(active.get('npc_id') or '')
        _add_farm_coins(u, coin)
        aff = meta.get('affinity') if isinstance(meta.get('affinity'), dict) else {}
        aff[npc_id] = int(aff.get(npc_id, 0) or 0) + aff_delta
        if npc_id:
            tomorrow = (beijing_now() + timedelta(days=1)).strftime('%Y-%m-%d')
            old_date = str(meta.get('commission_bias_date') or '')
            bias = meta.get('commission_bias') if isinstance(meta.get('commission_bias'), dict) else {}
            if old_date != tomorrow:
                bias = {}
            bias[npc_id] = min(NPC_COMMISSION_BIAS_CAP, int(bias.get(npc_id, 0) or 0) + 3)
            meta['commission_bias_date'] = tomorrow
            meta['commission_bias'] = bias
        visit['active'] = None
        _stat(u, 'npc_visits_hosted')
        u['updated_at'] = beijing_iso()
        return _npc_event_hud_reply(user_id, u, who, ['【农场来访】', f'接待了 {who}', f'获得农场币 {coin}', f'{who} 好感 +{aff_delta}'])
    return '可用：农场来访 / 接待来访 / 婉拒来访'


def _npc_weekly_story_reply(u: dict[str, Any]) -> str:
    meta = _npc_meta(u)
    weekly = meta.get('weekly_story') if isinstance(meta.get('weekly_story'), dict) else {}
    now = beijing_now()
    week_key = now.strftime('%G-W%V')
    if str(weekly.get('week_key') or '') != week_key:
        weekly['week_key'] = week_key
        weekly['stage_flags'] = {'mon': False, 'wed': False, 'sun': False}
        weekly['ending_claimed'] = False
    flags = weekly.get('stage_flags') if isinstance(weekly.get('stage_flags'), dict) else {'mon': False, 'wed': False, 'sun': False}
    wd = int(now.weekday())
    if wd == 0:
        flags['mon'] = True
    elif wd == 2:
        flags['wed'] = True
    elif wd >= 5:
        flags['sun'] = True
    weekly['stage_flags'] = flags
    done = [k for k in ('mon', 'wed', 'sun') if flags.get(k)]
    lines = ['【铁血农场｜农场周闻】', f"本周进度：{len(done)}/3（周一/周三/周末）"]
    lines.append(f"- 周一引子：{'已解锁' if flags.get('mon') else '未解锁'}")
    lines.append(f"- 周三冲突：{'已解锁' if flags.get('wed') else '未解锁'}")
    lines.append(f"- 周末收束：{'已解锁' if flags.get('sun') else '未解锁'}")
    if len(done) == 3 and not bool(weekly.get('ending_claimed', False)):
        _add_farm_coins(u, 28)
        weekly['ending_claimed'] = True
        lines.append('周闻三段已完成：获得周结奖励 农场币 28。')
    u['updated_at'] = beijing_iso()
    return '\n'.join(lines)


def _commission_week_key(today: str | None = None) -> str:
    d = datetime.fromisoformat(str(today or _today()))
    year, week, _ = d.isocalendar()
    return f'{year}-W{week:02d}'


def _weekly_processed_pool_by_level() -> dict[int, list[str]]:
    pools: dict[int, list[str]] = {level: [] for level in WEEKLY_COMMISSION_LEVEL_COUNTS}
    for name, recipe in PROCESS_RECIPES.items():
        level = int(recipe.get('level', 1) or 1)
        if level in pools:
            pools[level].append(name)
    return pools


def _weekly_commission_requirements(rng: random.Random) -> dict[str, int]:
    req: dict[str, int] = {}
    pools = _weekly_processed_pool_by_level()
    for level in sorted(WEEKLY_COMMISSION_LEVEL_COUNTS):
        pool = pools.get(level) or []
        if not pool:
            continue
        name = rng.choice(pool)
        low, high = WEEKLY_COMMISSION_LEVEL_COUNTS[level]
        req[name] = int(rng.randint(int(low), int(high)))
    return req or {'军需面包': 3, '战地炖菜': 2, '丰收餐包': 2, '辣椒炖鱼': 1, '突击口粮': 1}


def _weekly_commission_item(u: dict[str, Any], today: str) -> dict[str, Any]:
    key = _commission_week_key(today)
    weekly = u.get('npc_weekly_commission') if isinstance(u.get('npc_weekly_commission'), dict) else {}
    if str(weekly.get('week_key') or '') == key and int(weekly.get('version') or 0) == WEEKLY_COMMISSION_VERSION and isinstance(weekly.get('item'), dict):
        return weekly['item']
    rng = _rng_for('farm_weekly_commission', str(u.get('user_id') or ''), key, str(WEEKLY_COMMISSION_VERSION))
    req = _weekly_commission_requirements(rng)
    item = {
        'id': 'w1',
        'kind': 'weekly',
        'npc': '周委托｜军团后勤部',
        'line': '一整周的大单子，适合分两三天慢慢攒加工品。',
        'req': req,
        'farm_coins': max(220, _commission_economy_reward(req, kind='weekly')),
        'done': False,
    }
    u['npc_weekly_commission'] = {'week_key': key, 'version': WEEKLY_COMMISSION_VERSION, 'item': item}
    return item


def _accepted_commission_ids(board: dict[str, Any]) -> list[str]:
    ids = [str(x) for x in (board.get('accepted_ids') if isinstance(board.get('accepted_ids'), list) else []) if str(x).strip()]
    legacy = str(board.get('accepted_id') or '').strip()
    if legacy and legacy not in ids:
        ids.append(legacy)
    board['accepted_ids'] = ids
    board['accepted_id'] = ids[0] if ids else ''
    return ids


def _sync_weekly_commission_board_item(board: dict[str, Any], weekly: dict[str, Any]) -> None:
    weekly_id = str(weekly.get('id') or '')
    items = [x for x in list(board.get('list') or []) if isinstance(x, dict)]
    synced: list[dict[str, Any]] = []
    replaced = False
    for item in items:
        if str(item.get('id') or '') == weekly_id:
            current = dict(weekly)
            current['done'] = bool(item.get('done', False))
            synced.append(current)
            replaced = True
        else:
            synced.append(item)
    if weekly_id and not replaced:
        synced.append(weekly)
    board['list'] = synced


def _daily_commission_board(uid: str, u: dict[str, Any], today: str) -> dict[str, Any]:
    board = u.get('npc_commission_board')
    if isinstance(board, dict) and str(board.get('date') or '') == today:
        weekly = _weekly_commission_item(u, today)
        _sync_weekly_commission_board_item(board, weekly)
        _accepted_commission_ids(board)
        return board
    legacy = u.get('npc_commission') if isinstance(u.get('npc_commission'), dict) and str(u.get('npc_commission', {}).get('date') or '') == today else None
    rng = _rng_for('farm_npc_commission_board', uid, today)
    meta = _npc_meta(u)
    bias = _rollover_commission_bias(meta, today)
    weighted_npcs = list(NPCS)
    weights = [_commission_npc_weight(str(item.get('name') or ''), bias) for item in weighted_npcs]
    picked = [dict(rng.choices(weighted_npcs, weights=weights, k=1)[0]) for _ in range(3)]
    items: list[dict[str, Any]] = []
    for idx, npc in enumerate(picked, start=1):
        items.append({
            'id': f'c{idx}',
            'npc': str(npc.get('name') or f'委托人{idx}'),
            'line': str(npc.get('line') or ''),
            'req': {str(k): int(v) for k, v in dict(npc.get('req') or {}).items()},
            'farm_coins': max(int(npc.get('reward') or 20), _commission_economy_reward({str(k): int(v) for k, v in dict(npc.get('req') or {}).items()}, kind='daily')),
            'done': False,
        })
    if isinstance(legacy, dict):
        items[0].update({
            'npc': str(legacy.get('npc') or items[0]['npc']),
            'line': str(legacy.get('line') or items[0]['line']),
            'req': {str(k): int(v) for k, v in dict(legacy.get('req') or {}).items()},
            'farm_coins': max(int(legacy.get('farm_coins') or items[0]['farm_coins']), _commission_economy_reward({str(k): int(v) for k, v in dict(legacy.get('req') or {}).items()}, kind='daily')),
            'done': bool(legacy.get('done', False)),
        })
    themed = _weekly_themed_commission()
    if isinstance(themed, dict):
        items[0] = themed
    items.append(_weekly_commission_item(u, today))
    board = {'date': today, 'list': items, 'accepted_id': '', 'accepted_ids': [], 'completed_ids': []}
    u['npc_commission_board'] = board
    return board


def _format_commission_line(uid: str, u: dict[str, Any], item: dict[str, Any], index: int, accepted_id: str | list[str]) -> str:
    req = {str(k): int(v) for k, v in dict(item.get('req') or {}).items()}
    req_text = ' + '.join(f'{k}×{v}' for k, v in req.items())
    base_reward = _commission_item_base_reward(item)
    npc_name = str(item.get('npc') or '')
    npc_level, npc_score, npc_multiplier = _npc_relation_info(u, npc_name)
    reward = _commission_reward(u, base_reward, npc_multiplier=npc_multiplier)
    accepted_ids = set(accepted_id if isinstance(accepted_id, list) else [str(accepted_id or '')])
    status = '✅已完成' if bool(item.get('done', False)) else ('🎯已接取' if str(item.get('id') or '') in accepted_ids else '可接取')
    missing = [f'{k}×{v - _warehouse_count_base(uid, k)}' for k, v in req.items() if _warehouse_count_base(uid, k) < v]
    missing_text = '' if not missing else f'｜缺：{"、".join(missing)}'
    return f"{index}. {item.get('npc','委托人')}｜{status}｜关系：{npc_level}({npc_score})\n   需求：{req_text}\n   奖励：农场币 {reward}{missing_text}"


def _npc_commission_board_text(uid: str, u: dict[str, Any], *, source_command: str = '') -> str:
    today = _today()
    board = _daily_commission_board(uid, u, today)
    accepted_id = _accepted_commission_ids(board)
    items = [x for x in list(board.get('list') or []) if isinstance(x, dict)]
    lines = ['【今日委托板】可用：接委托 <编号>｜交委托｜放弃委托']
    meta = _npc_meta(u)
    today_bias = _rollover_commission_bias(meta, _today())
    if today_bias:
        bias_text = '、'.join(f"{_npc_name_by_id(k)}+{int(v)}" for k, v in sorted(today_bias.items()))
        lines.append(f'今日NPC权重偏置：{bias_text}')
    for idx, item in enumerate(items, start=1):
        lines.append(_format_commission_line(uid, u, item, idx, accepted_id))
    lines.append(_commission_alias_note(source_command).strip())
    return '\n'.join([x for x in lines if str(x).strip()])


def _commission_template_rows(uid: str, u: dict[str, Any], items: list[dict[str, Any]], accepted_id: str | list[str]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for idx, item in enumerate(items, start=1):
        req = {str(k): int(v) for k, v in dict(item.get('req') or {}).items()}
        req_text = ' + '.join(f'{k}×{v}' for k, v in req.items())
        missing = [f'{k}×{v - _warehouse_count_base(uid, k)}' for k, v in req.items() if _warehouse_count_base(uid, k) < v]
        base_reward = _commission_item_base_reward(item)
        npc_name = str(item.get('npc') or '委托人')
        npc_level, npc_score, npc_multiplier = _npc_relation_info(u, npc_name)
        reward = _commission_reward(u, base_reward, npc_multiplier=npc_multiplier)
        accepted_ids = set(accepted_id if isinstance(accepted_id, list) else [str(accepted_id or '')])
        status = '已完成' if bool(item.get('done', False)) else ('已接取' if str(item.get('id') or '') in accepted_ids else '可接取')
        first_req = next(iter(req), '')
        task_line = str(item.get('line') or '').strip()
        req_line = f'需求：{req_text}' + (f'｜缺：{"、".join(missing)}' if missing else '')
        rows.append({
            'section': '今日委托',
            'name': f'{idx}. {npc_name}',
            'meta': f'{status}｜关系 {npc_level}({npc_score})',
            'price': f'农场币 {reward}',
            'desc': f'{task_line}｜{req_line}' if task_line else req_line,
            'tag': status,
            'owned': '',
            'icon': _npc_portrait_path(npc_name, head=True) or _asset_icon_path(first_req),
        })
    return rows


def _npc_commission_board_media(uid: str, u: dict[str, Any], *, source_command: str = '') -> str:
    today = _today()
    board = _daily_commission_board(uid, u, today)
    accepted_id = _accepted_commission_ids(board)
    items = [x for x in list(board.get('list') or []) if isinstance(x, dict)]
    meta = _npc_meta(u)
    today_bias = _rollover_commission_bias(meta, today)
    bias_text = ''
    if today_bias:
        bias_text = '｜偏置 ' + '、'.join(f"{_npc_name_by_id(k)}+{int(v)}" for k, v in sorted(today_bias.items()))
    alias = _commission_alias_note(source_command).strip('\n')
    footer = '接委托 <编号>｜交委托｜放弃委托' + (f'｜{alias}' if alias else '')
    media = _render_shop_inventory(
        '今日委托板｜NPC',
        _commission_template_rows(uid, u, items, accepted_id),
        subtitle=f'{today}{bias_text}',
        footer=footer,
        columns=1,
    )
    return media


def _complete_commission_item(uid: str, u: dict[str, Any], board: dict[str, Any], item: dict[str, Any], today: str, *, source_command: str = '') -> tuple[bool, str]:
    req = {str(k): int(v) for k, v in dict(item.get('req') or {}).items()}
    req_text = ' + '.join(f'{k}×{v}' for k, v in req.items())
    missing = [f'{k}×{v - _warehouse_count_base(uid, k)}' for k, v in req.items() if _warehouse_count_base(uid, k) < v]
    if missing:
        return False, f"{item.get('npc','委托人')} 缺：{'、'.join(missing)}"
    try:
        _warehouse_remove_bases(uid, req, reason='farm_npc_commission')
    except WarehouseError:
        return False, f"{item.get('npc','委托人')} 材料不足"
    base_reward = _commission_item_base_reward(item)
    npc_name = str(item.get('npc') or '')
    npc_level, _npc_score, npc_multiplier = _npc_relation_info(u, npc_name)
    reward = _commission_reward(u, base_reward, npc_multiplier=npc_multiplier)
    reward_note = _farm_coin_reward_note(base_reward, logistics_level=_skill_level(u, 'logistics'), npc_multiplier=npc_multiplier, npc_level=npc_level)
    _add_farm_coins(u, reward)
    item['done'] = True
    completed = board.get('completed_ids') if isinstance(board.get('completed_ids'), list) else []
    item_id = str(item.get('id') or '')
    if item_id and item_id not in completed:
        completed.append(item_id)
    board['completed_ids'] = completed
    ids = [x for x in _accepted_commission_ids(board) if x != item_id]
    board['accepted_ids'] = ids
    board['accepted_id'] = ids[0] if ids else ''
    relation_gain = _commission_relation_gain(item)
    _old_relation, new_relation = _add_npc_relation(u, npc_name, relation_gain)
    _stat(u, 'npc_commissions_done')
    _gain_skill(u, 'logistics')
    _title(u)
    alias_note = _commission_alias_note(source_command)
    relation_note = f' NPC好感 +{relation_gain}（当前{new_relation}）。' if relation_gain else ''
    return True, f"【{'周委托' if str(item.get('kind') or '') == 'weekly' else '今日委托'}｜{item.get('npc','委托人')}】完成！交付：{req_text}；获得农场币 {reward}{reward_note}。{relation_note}{alias_note}".strip()


def _npc_accept_commission(uid: str, u: dict[str, Any], text: str) -> str:
    m = re.match(r'^(接委托|接订单)\s*(\d+)?', str(text or '').strip())
    if not m or not m.group(2):
        return '用法：接委托 <编号>（例如：接委托 2）'
    idx = int(m.group(2))
    today = _today()
    board = _daily_commission_board(uid, u, today)
    items = [x for x in list(board.get('list') or []) if isinstance(x, dict)]
    if idx < 1 or idx > len(items):
        return f'编号无效，当前可选 1~{len(items)}。'
    target = items[idx - 1]
    if bool(target.get('done', False)):
        return '这条委托已经完成啦，换一条吧。'
    accepted_ids = _accepted_commission_ids(board)
    target_id = str(target.get('id') or '')
    if target_id and target_id not in accepted_ids:
        accepted_ids.append(target_id)
    board['accepted_ids'] = accepted_ids
    board['accepted_id'] = accepted_ids[0] if accepted_ids else ''
    ok, result = _complete_commission_item(uid, u, board, target, today)
    u['updated_at'] = beijing_iso()
    if ok:
        return f"已接取 {idx} 号委托：{target.get('npc','委托人')}。\n材料已满足，自动交付：\n{result}"
    return f"已接取 {idx} 号委托：{target.get('npc','委托人')}。\n{result}\n可继续接其他委托，材料齐后发送“交委托”。"


def _npc_drop_commission(uid: str, u: dict[str, Any]) -> str:
    board = _daily_commission_board(uid, u, _today())
    accepted_ids = _accepted_commission_ids(board)
    if not accepted_ids:
        return '当前没有已接取委托。'
    board['accepted_ids'] = []
    board['accepted_id'] = ''
    u['updated_at'] = beijing_iso()
    return f'已放弃 {len(accepted_ids)} 个已接取委托，可重新接取其他编号。'


def _npc_submit_commission(uid: str, u: dict[str, Any], *, source_command: str = '') -> str:
    today = _today()
    board = _daily_commission_board(uid, u, today)
    accepted_ids = _accepted_commission_ids(board)
    items = [x for x in list(board.get('list') or []) if isinstance(x, dict)]
    if not accepted_ids:
        return '你还没接委托，先发送「接委托 <编号>」。'
    completed_lines: list[str] = []
    missing_lines: list[str] = []
    for item_id in list(accepted_ids):
        item = next((x for x in items if str(x.get('id') or '') == item_id), None)
        if not isinstance(item, dict) or bool(item.get('done', False)):
            board['accepted_ids'] = [x for x in _accepted_commission_ids(board) if x != item_id]
            continue
        ok, line = _complete_commission_item(uid, u, board, item, today, source_command=source_command)
        if ok:
            completed_lines.append(line)
        else:
            missing_lines.append(line)
    u['updated_at'] = beijing_iso()
    if completed_lines:
        tail = ('\n未完成：\n' + '\n'.join(missing_lines)) if missing_lines else ''
        return '\n'.join(completed_lines) + tail
    return '材料不足，当前还不能交付：\n' + '\n'.join(missing_lines)


def _encounter_candidates(kind: str) -> list[dict[str, Any]]:
    if kind == 'fish':
        return [
            {'npc_id': 'laozhou', 'npc': '老周', 'line': '老周递来一把旧鱼钩：要稳一点，还是赌大货？', 'opt1': {'text': '稳一点', 'coin': 10, 'aff': 1}, 'opt2': {'text': '赌大货', 'coin': 0, 'aff': 2, 'chance': 0.45, 'coin_win': 24}},
            {'npc_id': 'miaomiao', 'npc': '喵喵', 'line': '喵喵悄悄问：要不要换条偏门水路？', 'opt1': {'text': '保守走原路', 'coin': 8, 'aff': 1}, 'opt2': {'text': '走偏门', 'coin': 0, 'aff': 2, 'chance': 0.4, 'coin_win': 26}},
        ]
    return [
        {'npc_id': 'laotie', 'npc': '老铁', 'line': '老铁抱着账本问：先补仓，还是先冲高价作物？', 'opt1': {'text': '先补仓', 'coin': 10, 'aff': 1}, 'opt2': {'text': '冲高价', 'coin': 0, 'aff': 2, 'chance': 0.4, 'coin_win': 22}},
        {'npc_id': 'miaomiao', 'npc': '喵喵', 'line': '喵喵把纸箱推来：要不要试试临时交换种子？', 'opt1': {'text': '稳妥交换', 'coin': 9, 'aff': 1}, 'opt2': {'text': '激进加码', 'coin': 0, 'aff': 2, 'chance': 0.38, 'coin_win': 24}},
    ]


def _maybe_trigger_npc_encounter(u: dict[str, Any], kind: str) -> str:
    meta = _npc_meta(u)
    enc = meta.get('encounter') if isinstance(meta.get('encounter'), dict) else {}
    if str(enc.get('date') or '') != _today():
        enc = {'date': _today(), 'active': None, 'count': 0}
        meta['encounter'] = enc
    _cleanup_expired_encounter(meta)
    enc = meta.get('encounter') if isinstance(meta.get('encounter'), dict) else {}
    if enc.get('active'):
        return ''
    if int(enc.get('count', 0) or 0) >= 2:
        return ''
    if random.SystemRandom().random() > 0.12:
        return ''
    candidate = random.SystemRandom().choice(_encounter_candidates(kind))
    candidate['created_at'] = beijing_iso()
    enc['active'] = candidate
    enc['count'] = int(enc.get('count', 0) or 0) + 1
    u['updated_at'] = beijing_iso()
    return f"\n【NPC偶遇】{candidate.get('npc','访客')}：{candidate.get('line','')}\n发送「偶遇 1」选择{candidate.get('opt1',{}).get('text','方案1')}，或「偶遇 2」选择{candidate.get('opt2',{}).get('text','方案2')}。"


def _resolve_npc_encounter(user_id: str, u: dict[str, Any], text: str) -> str:
    cmd = str(text or '').strip()
    meta = _npc_meta(u)
    _cleanup_expired_encounter(meta)
    enc = meta.get('encounter') if isinstance(meta.get('encounter'), dict) else {}
    active = enc.get('active') if isinstance(enc.get('active'), dict) else None
    if cmd == '偶遇':
        if not active:
            return '当前没有待选择的偶遇事件。'
        return _npc_event_hud_reply(user_id, u, str(active.get('npc') or '访客'), ['【NPC偶遇】', f"{active.get('npc','访客')}：{active.get('line','')}", '发送「偶遇 1」或「偶遇 2」进行选择'])
    m = re.match(r'^偶遇(?:选择)?\s*([12])$', cmd)
    if not m:
        return '用法：偶遇 / 偶遇 1 / 偶遇 2'
    if not active:
        return '当前没有待选择的偶遇事件。'
    pick = 'opt1' if m.group(1) == '1' else 'opt2'
    opt = active.get(pick) if isinstance(active.get(pick), dict) else {}
    coin = int(opt.get('coin', 0) or 0)
    aff = int(opt.get('aff', 0) or 0)
    npc_name = str(active.get('npc') or '')
    npc_level, _npc_score, npc_mul = _npc_relation_info(u, npc_name)
    if pick == 'opt2' and float(opt.get('chance', 1.0) or 1.0) < 1.0:
        if random.SystemRandom().random() <= float(opt.get('chance', 0.0) or 0.0):
            coin += int(opt.get('coin_win', 0) or 0)
        else:
            coin += 4
    if coin > 0:
        coin = int(round(coin * npc_mul))
        _add_farm_coins(u, coin)
    npc_id = str(active.get('npc_id') or '')
    if npc_id and aff:
        meta.setdefault('affinity', {})
        if isinstance(meta.get('affinity'), dict):
            meta['affinity'][npc_id] = int(meta['affinity'].get(npc_id, 0) or 0) + aff
    if npc_id:
        tomorrow = (beijing_now() + timedelta(days=1)).strftime('%Y-%m-%d')
        old_date = str(meta.get('commission_bias_date') or '')
        bias = meta.get('commission_bias') if isinstance(meta.get('commission_bias'), dict) else {}
        if old_date != tomorrow:
            bias = {}
        bias[npc_id] = min(NPC_COMMISSION_BIAS_CAP, int(bias.get(npc_id, 0) or 0) + 1)
        meta['commission_bias_date'] = tomorrow
        meta['commission_bias'] = bias
    enc['active'] = None
    _stat(u, 'npc_encounters_resolved')
    u['updated_at'] = beijing_iso()
    return _npc_event_hud_reply(user_id, u, npc_name, ['【NPC偶遇】', f"选择：{opt.get('text','方案')}", f'获得农场币 {coin}（关系：{npc_level}）', f'NPC好感 +{aff}'])


def _npc_commission(uid: str, u: dict[str, Any], *, source_command: str = '') -> str:
    cmd = str(source_command or '').strip()
    if any(cmd.startswith(prefix) for prefix in NPC_ACCEPT_PREFIXES):
        return _npc_accept_commission(uid, u, cmd)
    if cmd in NPC_SUBMIT_COMMANDS:
        return _npc_submit_commission(uid, u, source_command=cmd)
    if cmd in NPC_DROP_COMMANDS:
        return _npc_drop_commission(uid, u)
    media = _npc_commission_board_media(uid, u, source_command=cmd)
    return media or _npc_commission_board_text(uid, u, source_command=cmd)


def _disaster_reply(uid: str, u: dict[str, Any], text: str) -> str:
    disaster = _daily_disaster(uid)
    insured = _has_insurance_today(u)
    cost = _insurance_cost(u)
    buy_intent = str(text or '').strip() == '购买保险'
    if buy_intent:
        if insured:
            return '今天已经购买过农场保险喵。'
        if not _spend_farm_coins(u, cost):
            return f'农场币不足喵。今日保险需要 {cost}，你现在有 {_farm_coin_balance(u)}。'
        u['insurance_date'] = _today()
        u['updated_at'] = beijing_iso()
        return f'已购买今日农场保险（-{cost} 农场币）。今日灾害：{disaster["name"]}（随天气：{disaster.get("weather", "")}）｜{disaster["desc"]}'
    status = '已投保' if insured else f'未投保，可发送“购买保险”（{cost} 农场币）'
    return f'【铁血农场｜灾害保险】今日：{disaster["name"]}（随天气：{disaster.get("weather", "")}）\n影响：{disaster["desc"]}\n保险：{status}'



def _fishing_rod_level(u: dict[str, Any]) -> int:
    permanent = u.setdefault('permanent', {})
    level = max(0, min(MAX_FISHING_ROD_LEVEL, _safe_nonnegative_int(permanent.get('fishing_rod_level'), 0)))
    if level <= 0 and permanent.get('金色鱼竿'):
        level = MAX_FISHING_ROD_LEVEL
    for rod_name, spec in FISHING_ROD_BY_NAME.items():
        if permanent.get(rod_name):
            level = max(level, int(spec['level']))
    permanent['fishing_rod_level'] = level
    for rod_name in FISHING_ROD_BY_NAME:
        permanent.pop(rod_name, None)
    permanent.pop('金色鱼竿', None)
    return level


def _current_fishing_rod(u: dict[str, Any]) -> dict[str, Any] | None:
    return FISHING_ROD_BY_LEVEL.get(_fishing_rod_level(u))


def _next_fishing_rod(u: dict[str, Any]) -> dict[str, Any] | None:
    return FISHING_ROD_BY_LEVEL.get(_fishing_rod_level(u) + 1)


def _normalize_shop_item_name(u: dict[str, Any], name: str) -> str:
    raw = str(name or '').strip()
    alias = SHOP_ALIASES.get(raw, raw)
    if alias == '鱼竿':
        next_rod = _next_fishing_rod(u)
        return str(next_rod['name']) if next_rod else str(FISHING_ROD_BY_LEVEL[MAX_FISHING_ROD_LEVEL]['name'])
    return alias


def _normalize_fishing_spot(name: str) -> str:
    raw = str(name or '').strip()
    return FISHING_SPOT_ALIASES.get(raw, raw) if raw else '池塘'


def _normalize_fishing_bait(name: str) -> str:
    raw = str(name or '').strip()
    return FISHING_BAIT_ALIASES.get(raw, raw)


def _parse_fishing_request(text: str) -> tuple[str, str]:
    raw = re.sub(r'^(农场钓鱼|钓鱼)\s*', '', str(text or '').strip()).strip()
    spot = '池塘'
    bait = ''
    if raw:
        for token in re.split(r'\s+', raw):
            value = token.strip()
            if not value:
                continue
            nspot = _normalize_fishing_spot(value)
            nbait = _normalize_fishing_bait(value)
            if nspot in FISHING_SPOTS:
                spot = nspot
            elif nbait in FISHING_BAITS:
                bait = nbait
    return spot, bait


def _fish_spot_unlocked(u: dict[str, Any], spot_name: str, fishing_level: int) -> tuple[bool, str]:
    spot = FISHING_SPOTS.get(spot_name) or FISHING_SPOTS['池塘']
    req_level = int(spot.get('level') or 0)
    req_pond = int(spot.get('pond') or 0)
    pond = _building_level(u, '鱼塘')
    if bool(spot.get('level_only')):
        if fishing_level >= req_level:
            return True, ''
        return False, f'{spot_name} 需要钓鱼Lv{req_level}后解锁，当前钓鱼Lv{fishing_level}。'
    if fishing_level >= req_level or pond >= req_pond:
        return True, ''
    return False, f'{spot_name} 需要钓鱼Lv{req_level}或鱼塘Lv{req_pond}，当前钓鱼Lv{fishing_level}、鱼塘Lv{pond}。'


def _unlocked_fishing_spot_names(u: dict[str, Any], fishing_level: int | None = None) -> list[str]:
    level = _skill_level(u, 'fishing') if fishing_level is None else int(fishing_level or 0)
    return [name for name in FISHING_SPOTS if _fish_spot_unlocked(u, name, level)[0]]


def _other_fishing_spots_hint(u: dict[str, Any], current_spot: str, fishing_level: int | None = None) -> str:
    others = [name for name in _unlocked_fishing_spot_names(u, fishing_level) if name != current_spot]
    if not others:
        return '其他钓点：暂无，发送“钓点”查看解锁条件。'
    return f'其他钓点：{"、".join(others)}。发送“钓鱼 钓点名”切换。'


def _fishing_spots_reply(u: dict[str, Any]) -> str:
    level = _skill_level(u, 'fishing')
    pond = _building_level(u, '鱼塘')
    lines = ['【铁血农场｜钓点】']
    for name, spec in FISHING_SPOTS.items():
        ok, _reason = _fish_spot_unlocked(u, name, level)
        lock = '已解锁' if ok else (f'需钓鱼Lv{int(spec.get("level") or 0)}' if spec.get('level_only') else f'需钓鱼Lv{int(spec.get("level") or 0)}/鱼塘Lv{int(spec.get("pond") or 0)}')
        fish_names = '、'.join(str(x) for x in spec.get('fish', []))
        lines.append(f'• {name}｜{lock}｜{spec.get("desc", "")}｜鱼：{fish_names}')
    lines.append('用法：钓鱼 [钓点] [鱼饵]，例：钓鱼 深水区 夜光鱼饵')
    return '\n'.join(lines)[:1200]


def _active_fishing_tide(data: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(data, dict):
        return None
    tide = data.get('fishing_tide') if isinstance(data.get('fishing_tide'), dict) else None
    if not tide:
        return None
    expires = _parse_dt(tide.get('expires_at'))
    if not expires or expires <= beijing_now():
        data.pop('fishing_tide', None)
        return None
    return tide


def _maybe_start_fishing_tide(data: dict[str, Any] | None, spot_name: str) -> dict[str, Any] | None:
    tide = _active_fishing_tide(data)
    if tide or not isinstance(data, dict):
        return tide
    if random.SystemRandom().random() >= 0.035:
        return None
    fish_names = sorted(FISHING_SPOTS.get(spot_name, FISHING_SPOTS['池塘']).get('fish', []))
    target = random.SystemRandom().choice(fish_names or [str(FISH[0]['name'])])
    tide = {'fish': target, 'spot': spot_name, 'started_at': beijing_iso(), 'expires_at': (beijing_now() + timedelta(minutes=30)).isoformat(timespec='seconds')}
    data['fishing_tide'] = tide
    return tide


def _spot_fish_pool(spot: dict[str, Any]) -> list[dict[str, Any]]:
    habitat_weights = spot.get('fish_weights') if isinstance(spot.get('fish_weights'), dict) else {}
    allowed = list(habitat_weights.keys()) or list(spot.get('fish') or [])
    by_name = {str(item.get('name')): item for item in FISH}
    pool: list[dict[str, Any]] = []
    for name in allowed:
        base = by_name.get(str(name))
        if not base:
            continue
        item = dict(base)
        base_weight = float(base.get('weight') or 1)
        item['base_weight'] = base_weight
        item['weight'] = base_weight * max(0.05, float(habitat_weights.get(str(name), 1.0) or 1.0))
        pool.append(item)
    return pool or [dict(item, base_weight=float(item.get('weight') or 1)) for item in FISH]


def _fish_probability_table(spot_name: str, *, bonus: int = 0, preferred: str = '') -> dict[str, float]:
    spot = FISHING_SPOTS.get(_normalize_fishing_spot(spot_name), FISHING_SPOTS['池塘'])
    weights: dict[str, float] = {}
    for item in _spot_fish_pool(spot):
        w = float(item.get('weight') or 1.0)
        if float(item.get('base_weight', item.get('weight') or 1.0)) <= 4:
            w += max(0, int(bonus or 0))
        if preferred and str(item.get('name')) == preferred:
            w *= 3
        weights[str(item.get('name'))] = max(0.01, w)
    total = sum(weights.values()) or 1.0
    return {name: weight / total for name, weight in weights.items()}


def _common_fish_pool() -> list[dict[str, Any]]:
    return [dict(item, base_weight=float(item.get('weight') or 1)) for item in FISH if int(item.get('value') or 0) <= 7]


def _choose_weighted_fish(pool: list[dict[str, Any]], bonus: int = 0, preferred: str = '', rare_weight_mult: float = 1.0) -> dict[str, Any]:
    weighted = []
    rare_mult = max(0.01, float(rare_weight_mult or 1.0))
    for item in pool:
        w = float(item.get('weight') or 1.0)
        if float(item.get('base_weight', item.get('weight') or 1.0)) <= 4:
            w = (w + max(0, bonus)) * rare_mult
        if preferred and str(item.get('name')) == preferred:
            w *= 3
        weighted.append(max(0.01, w))
    return random.SystemRandom().choices(pool, weights=weighted, k=1)[0]


def _fish_size_cm(base_name: str, quality: str, *, size_mult: float, fishing_level: int) -> int:
    lo, hi = FISH_SIZE_CM.get(base_name, (10, 40))
    roll = random.SystemRandom().uniform(float(lo), float(hi))
    q_mult = {'普通': 1.0, '优质': 1.08, '精品': 1.18, '极品': 1.32, '鱼王': 1.0}.get(quality, 1.0)
    level_mult = 1.0 + min(0.20, max(0, int(fishing_level or 0)) * 0.015)
    return max(1, int(round(roll * q_mult * max(0.5, size_mult) * level_mult)))


def _record_fish_size(u: dict[str, Any], base_name: str, item_name: str, size_cm: int) -> tuple[bool, int]:
    records = u.setdefault('fishing_records', {})
    row = records.get(base_name) if isinstance(records.get(base_name), dict) else {}
    old = int(row.get('size_cm', 0) or 0)
    if int(size_cm or 0) > old:
        records[base_name] = {'item': item_name, 'size_cm': int(size_cm), 'caught_at': beijing_iso()}
        stats = u.setdefault('stats', {})
        if int(size_cm) > int(stats.get('max_fish_size_cm', 0) or 0):
            stats['max_fish_size_cm'] = int(size_cm)
            stats['max_fish_name'] = item_name
        return True, old
    return False, old


def _record_daily_fishing(u: dict[str, Any], item_name: str, size_cm: int, *, fish_king: bool = False, junk: bool = False) -> None:
    today = _today()
    daily = u.setdefault('fishing_daily', {})
    if daily.get('date') != today:
        daily.clear(); daily['date'] = today; daily['max_size_cm'] = 0; daily['max_name'] = ''; daily['total_size_cm'] = 0; daily['fish_count'] = 0; daily['fish_kings'] = 0; daily['junk_count'] = 0
    if junk:
        daily['junk_count'] = int(daily.get('junk_count', 0) or 0) + 1
        return
    size = max(0, int(size_cm or 0))
    daily['fish_count'] = int(daily.get('fish_count', 0) or 0) + 1
    daily['total_size_cm'] = int(daily.get('total_size_cm', 0) or 0) + size
    if fish_king:
        daily['fish_kings'] = int(daily.get('fish_kings', 0) or 0) + 1
    if size > int(daily.get('max_size_cm', 0) or 0):
        daily['max_size_cm'] = size
        daily['max_name'] = item_name


def _fishing_adventure(uid: str, u: dict[str, Any], spot_name: str) -> str:
    r = random.SystemRandom().random()
    if r >= 0.13:
        return ''
    if r < 0.035:
        coins = random.SystemRandom().randint(3, 8)
        _add_farm_coins(u, coins)
        _stat(u, 'fishing_adventures')
        return f'奇遇：捞到漂流瓶，里面夹着 {coins} 农场币。'
    if r < 0.065:
        try:
            warehouse_apply_changes(uid, adds={_farm_item_id('补给箱'): 1}, reason='farm_fishing_adventure', source='farm_fishing')
        except WarehouseError:
            return '奇遇：军需箱漂到岸边，但资产登记失败，暂未入库。'
        _dex(u, '杂物', '补给箱'); _stat(u, 'fishing_adventures')
        return '奇遇：钓到军需箱×1，后勤味很重。'
    if r < 0.095:
        try:
            warehouse_apply_changes(uid, adds={_farm_item_id('旧靴子'): 1}, reason='farm_fishing_adventure', source='farm_fishing')
        except WarehouseError:
            return '奇遇：钓到别人的鞋，但资产登记失败，暂未入库。'
        _dex(u, '杂物', '旧靴子'); _stat(u, 'fishing_adventures')
        return '奇遇：额外钓到旧靴子×1，看起来资历很老。'
    _stat(u, 'big_fish_escaped')
    return f'奇遇：{spot_name} 有大鱼擦线而过，没上岸，但你的钓鱼熟练度涨了一点。'


def _fishing_event_pool(spot_name: str, *, include_rare: bool = True) -> list[str]:
    spot_events = list(FISHING_SPOT_EVENTS.get(str(spot_name or '').strip(), []))
    events = spot_events + list(FISH_EVENTS)
    if include_rare and random.SystemRandom().random() < 0.08:
        events += list(RARE_EVENTS)
    return events or list(FISH_EVENTS)


def _fish_line_break_chance(bonus: int, use_bait: bool, fishing_level: int = 0, break_delta: float = 0.0) -> float:
    chance = 0.04
    chance += max(0, -int(bonus or 0)) * 0.01
    chance -= max(0, int(bonus or 0)) * 0.005
    chance -= max(0, int(fishing_level or 0)) * 0.0005
    chance += float(break_delta or 0.0)
    if use_bait:
        chance *= 0.5
    return max(0.005, min(0.08, chance))


def _active_fishing_bait(u: dict[str, Any]) -> tuple[str, int]:
    buffs = u.setdefault('buffs', {})
    bait = _normalize_fishing_bait(str(buffs.get('bait_ready') or '').strip())
    if bait not in FISHING_BAITS:
        buffs.pop('bait_ready', None)
        buffs.pop('bait_uses_left', None)
        return '', 0
    try:
        uses_left = int(buffs.get('bait_uses_left', 0) or 0)
    except Exception:
        uses_left = 0
    # Legacy bait_ready entries were single-use. Keep that explicit migration
    # bounded to the active bait state instead of adding a second bait path.
    if uses_left <= 0:
        uses_left = 1
        buffs['bait_uses_left'] = uses_left
    return bait, uses_left


def _activate_fishing_bait(u: dict[str, Any], bait_name: str) -> None:
    buffs = u.setdefault('buffs', {})
    buffs['bait_ready'] = bait_name
    buffs['bait_uses_left'] = FISHING_BAIT_EFFECT_USES


def _consume_active_fishing_bait_use(u: dict[str, Any]) -> tuple[str, int]:
    bait, uses_left = _active_fishing_bait(u)
    if not bait:
        return '', 0
    uses_left = max(0, uses_left - 1)
    buffs = u.setdefault('buffs', {})
    if uses_left <= 0:
        buffs.pop('bait_ready', None)
        buffs.pop('bait_uses_left', None)
    else:
        buffs['bait_ready'] = bait
        buffs['bait_uses_left'] = uses_left
    return bait, uses_left


def _bait_effect_text(bait_name: str, uses_left: int) -> str:
    if not bait_name:
        return ''
    return f'鱼饵：{bait_name}\n剩余 {max(0, int(uses_left or 0))}/{FISHING_BAIT_EFFECT_USES} 次'


def _active_fishing_chum(u: dict[str, Any]) -> tuple[str, int]:
    buffs = u.setdefault('buffs', {})
    bait = _normalize_fishing_bait(str(buffs.get('chum_bait') or '').strip())
    if bait not in FISHING_BAITS:
        buffs.pop('chum_bait', None)
        buffs.pop('chum_uses_left', None)
        return '', 0
    try:
        uses_left = int(buffs.get('chum_uses_left', 0) or 0)
    except Exception:
        uses_left = 0
    if uses_left <= 0:
        buffs.pop('chum_bait', None)
        buffs.pop('chum_uses_left', None)
        return '', 0
    return bait, uses_left


def _activate_fishing_chum(u: dict[str, Any], bait_name: str) -> None:
    buffs = u.setdefault('buffs', {})
    buffs['chum_bait'] = bait_name
    buffs['chum_uses_left'] = FISH_CHUM_USES


def _consume_active_fishing_chum_use(u: dict[str, Any]) -> tuple[str, int]:
    bait, uses_left = _active_fishing_chum(u)
    if not bait:
        return '', 0
    uses_left = max(0, uses_left - 1)
    buffs = u.setdefault('buffs', {})
    if uses_left <= 0:
        buffs.pop('chum_bait', None)
        buffs.pop('chum_uses_left', None)
    else:
        buffs['chum_bait'] = bait
        buffs['chum_uses_left'] = uses_left
    return bait, uses_left


def _apply_spot_specific_fishing_effect(spec: dict[str, Any], spot_name: str = '') -> dict[str, Any]:
    if not spec or not spot_name or spec.get('spot') != spot_name:
        return spec
    spec['bonus'] = int(spec.get('bonus') or 0) + int(spec.get('spot_bonus') or 0)
    spec['junk_delta'] = float(spec.get('junk_delta') or 0.0) + float(spec.get('spot_junk_delta') or 0.0)
    spec['rare_bonus'] = int(spec.get('rare_bonus') or 0) + int(spec.get('spot_rare_bonus') or 0)
    spec['quality_bonus'] = int(spec.get('quality_bonus') or 0) + int(spec.get('spot_quality_bonus') or 0)
    spec['king_mult'] = float(spec.get('king_mult') or 1.0) * float(spec.get('spot_king_mult') or 1.0)
    spec['size_mult'] = float(spec.get('size_mult') or 1.0) * float(spec.get('spot_size_mult') or 1.0)
    return spec


def _fishing_bait_spec(bait_name: str, spot_name: str = '') -> dict[str, Any]:
    return _apply_spot_specific_fishing_effect(dict(FISHING_BAITS.get(_normalize_fishing_bait(bait_name), {})), spot_name)


def _fishing_chum_spec(bait_name: str, spot_name: str = '') -> dict[str, Any]:
    return _apply_spot_specific_fishing_effect(dict(FISHING_CHUM_EFFECTS.get(_normalize_fishing_bait(bait_name), {})), spot_name)


def _chum_effect_text(bait_name: str, uses_left: int) -> str:
    if not bait_name:
        return ''
    return f'打窝：{bait_name}\n剩余 {max(0, int(uses_left or 0))}/{FISH_CHUM_USES} 次'


def _fish_empty_rate(*, bait_name: str = '', chum_spec: dict[str, Any] | None = None) -> float:
    rate = FISH_EMPTY_RATE_BASE
    if chum_spec:
        rate *= float(chum_spec.get('empty_mult') or 1.0)
    normalized_bait = _normalize_fishing_bait(bait_name)
    if normalized_bait:
        rate *= float(FISHING_EMPTY_RATE_BAIT_MULTIPLIERS.get(normalized_bait, 1.0))
    return max(0.01, min(0.80, rate))


def _chum_fishing(uid: str, u: dict[str, Any], text: str) -> str:
    raw = re.sub(r'^(农场打窝|打窝)\s*', '', str(text or '').strip()).strip()
    bait_name = _normalize_fishing_bait(raw or '普通鱼饵')
    if bait_name not in FISHING_BAITS:
        return '没有这种鱼饵喵。打窝可用：普通鱼饵、高级鱼饵、夜光鱼饵、军需鱼饵。'
    active_bait, uses_left = _active_fishing_chum(u)
    if active_bait:
        return f'{active_bait} 的窝子还在生效中，剩余 {uses_left}/{FISH_CHUM_USES} 次钓鱼。用完后再重新打窝喵。'
    try:
        warehouse_apply_changes(uid, removes={_farm_item_id(bait_name): FISH_CHUM_BAIT_COST}, reason='farm_fishing_chum', source='farm_fishing')
    except WarehouseError:
        return f'资产里 {bait_name} 不足，打窝需要消耗 {FISH_CHUM_BAIT_COST} 个。'
    _activate_fishing_chum(u, bait_name)
    u['updated_at'] = beijing_iso()
    spec = _fishing_chum_spec(bait_name)
    desc = str(spec.get('desc') or '提高上钩率') if spec else '提高上钩率'
    return f'已打窝：消耗 {bait_name}×{FISH_CHUM_BAIT_COST}，接下来 {FISH_CHUM_USES} 次钓鱼生效：{desc}。可和钓鱼鱼饵叠加。'


def _fish(uid: str, u: dict[str, Any], text: str = '钓鱼', data: dict[str, Any] | None = None) -> str:
    fishing_level_before = _skill_level(u, 'fishing')
    spot_name, bait_name = _parse_fishing_request(text)
    ok, reason = _fish_spot_unlocked(u, spot_name, fishing_level_before)
    if not ok:
        return _fishing_scene_hud_reply(uid, u, spot_name, ['【铁血农场｜钓鱼】', str(reason), '发送“钓点”查看可用钓点'])
    weather, _, _, fish_bonus = _weather(_today())
    energy_cost = 1
    if int(u.get('energy', 0) or 0) < energy_cost:
        return _fishing_scene_hud_reply(uid, u, spot_name, ['【铁血农场｜钓鱼】', f'行动力不足：需要 {energy_cost} 点', f'恢复：{_energy_next_recover_text(u)}'])
    spot = FISHING_SPOTS.get(spot_name, FISHING_SPOTS['池塘'])
    bait_spec: dict[str, Any] = {}
    active_bait, active_bait_uses = _active_fishing_bait(u)
    requested_bait = _normalize_fishing_bait(bait_name) if bait_name else ''
    if requested_bait:
        bait_spec = FISHING_BAITS.get(requested_bait, {})
        if not bait_spec:
            return _fishing_scene_hud_reply(uid, u, spot_name, ['【钓鱼】鱼饵无效', '可用：普通鱼饵、高级鱼饵、夜光鱼饵、军需鱼饵'])
        if active_bait and active_bait != requested_bait:
            return _fishing_scene_hud_reply(uid, u, spot_name, ['【钓鱼】鱼饵仍在生效', f'{active_bait} 剩余 {active_bait_uses}/{FISHING_BAIT_EFFECT_USES} 次', '用完后再切换鱼饵喵'])
        if not active_bait:
            try:
                warehouse_apply_changes(uid, removes={_farm_item_id(requested_bait): 1}, reason='farm_fishing_bait_activate', source='farm_fishing')
            except WarehouseError:
                return _fishing_scene_hud_reply(uid, u, spot_name, ['【钓鱼】鱼饵不足', f'资产里没有 {requested_bait}', f'可购买 {requested_bait}，或直接钓鱼 {spot_name}'])
            _activate_fishing_bait(u, requested_bait)
            active_bait, active_bait_uses = requested_bait, FISHING_BAIT_EFFECT_USES
        bait_name = active_bait
        bait_spec = _fishing_bait_spec(bait_name, spot_name)
    elif active_bait:
        bait_name = active_bait
        bait_spec = _fishing_bait_spec(bait_name, spot_name)
    chum_bait, _ = _active_fishing_chum(u)
    chum_spec = _fishing_chum_spec(chum_bait, spot_name) if chum_bait else {}
    rod = _current_fishing_rod(u)
    rod_label = str(rod.get('name') or '无竿') if rod else '无竿'
    bonus = max(0, fish_bonus) + _building_level(u, '鱼塘') + int(spot.get('bonus') or 0)
    if rod:
        bonus += int(rod.get('bonus') or 0)
    bonus += fishing_level_before // 3
    disaster_fish_active = _disaster_penalty_active(uid, u, 'fish_penalty')
    if disaster_fish_active:
        bonus = max(0, bonus + int(DISASTER_EFFECTS['fish_penalty']['fish_bonus_delta']))
    if bait_spec:
        bonus += int(bait_spec.get('bonus') or 0)
    if u.setdefault('buffs', {}).get('lucky_bucket') == _today():
        bonus += 1
    fishing_exp, fishing_level = _gain_skill(u, 'fishing')
    if random.SystemRandom().random() < _fish_line_break_chance(bonus, bool(bait_spec), fishing_level):
        consumed_bait, bait_uses_left = _consume_active_fishing_bait_use(u) if bait_spec else ('', 0)
        consumed_chum, chum_uses_left = _consume_active_fishing_chum_use(u) if chum_bait else ('', 0)
        _consume_energy(u, energy_cost)
        event = random.SystemRandom().choice(FISH_LINE_BREAK_EVENTS)
        _stat(u, 'fish_actions')
        _stat(u, 'fish_line_breaks')
        u['updated_at'] = beijing_iso()
        spot_hint = _other_fishing_spots_hint(u, spot_name, fishing_level)
        bait_effect = _bait_effect_text(consumed_bait, bait_uses_left)
        bait_line = f'\n{bait_effect}' if bait_effect else ''
        chum_effect = _chum_effect_text(consumed_chum, chum_uses_left)
        chum_line = f'\n{chum_effect}' if chum_effect else ''
        lines = [
            f'事件：{event}',
            '奖励：无',
        ]
        catch_panel = _fishing_catch_panel('鱼线断开', '本轮没有收获', ['断线率随熟练度降低'])
        equipment = _fishing_equipment_lines(rod_label, bait_name or '', chum_bait or '', fishing_level, fishing_exp)
        if bait_effect:
            equipment.append(bait_effect)
        if chum_effect:
            equipment.append(chum_effect)
        return _fishing_scene_hud_reply(uid, u, spot_name, lines, equipment_lines=equipment, catch_panel=catch_panel)
    empty_rate = _fish_empty_rate(bait_name=bait_name if bait_spec else '', chum_spec=chum_spec)
    if disaster_fish_active:
        empty_rate = min(0.90, empty_rate + float(DISASTER_EFFECTS['fish_penalty']['fish_empty_rate_add']))
    if random.SystemRandom().random() < empty_rate:
        consumed_bait, bait_uses_left = _consume_active_fishing_bait_use(u) if bait_spec else ('', 0)
        consumed_chum, chum_uses_left = _consume_active_fishing_chum_use(u) if chum_bait else ('', 0)
        _consume_energy(u, energy_cost)
        _stat(u, 'fish_actions')
        _stat(u, 'fish_empty_catches')
        u['updated_at'] = beijing_iso()
        spot_hint = _other_fishing_spots_hint(u, spot_name, fishing_level)
        bait_effect = _bait_effect_text(consumed_bait, bait_uses_left)
        bait_line = f'\n{bait_effect}' if bait_effect else ''
        chum_effect = _chum_effect_text(consumed_chum, chum_uses_left)
        chum_line = f'\n{chum_effect}' if chum_effect else ''
        lines = [
            '奖励：无',
        ]
        catch_panel = _fishing_catch_panel('一无所获', f'空军收竿｜空军率：{empty_rate * 100:.1f}%')
        equipment = _fishing_equipment_lines(rod_label, bait_name or '', chum_bait or '', fishing_level, fishing_exp)
        if bait_effect:
            equipment.append(bait_effect)
        if chum_effect:
            equipment.append(chum_effect)
        return _fishing_scene_hud_reply(uid, u, spot_name, lines, equipment_lines=equipment, catch_panel=catch_panel)
    tide = _maybe_start_fishing_tide(data, spot_name)
    tide_target = str(tide.get('fish') or '') if tide and str(tide.get('spot') or '') == spot_name else ''
    king_chance = FISH_KING_CHANCE * float(bait_spec.get('king_mult') or 1.0) * float(chum_spec.get('king_mult') or 1.0) * (1.0 + max(0, bonus) * 0.08)
    if weather == '寒潮':
        king_chance *= 1.5
    fish_king = random.SystemRandom().random() < min(float(chum_spec.get('king_cap') or 0.08), king_chance)
    if fish_king:
        pool = FISH
        item = _seasonal_fish_king(_today())
        quality = '鱼王'
        item_name = str(item['name'])
    else:
        junk_rate = max(0.03, min(0.35, 0.22 - bonus * 0.025 + float(spot.get('junk_delta') or 0.0) + float(bait_spec.get('junk_delta') or 0.0)))
        if not bait_spec:
            junk_rate = min(0.55, junk_rate + NO_BAIT_JUNK_RATE_PENALTY)
        if chum_spec:
            junk_rate = max(0.03, junk_rate + float(chum_spec.get('junk_delta') or 0.0))
        pool = FISH if random.SystemRandom().random() > junk_rate else JUNK
        if pool is FISH:
            spot_pool = _common_fish_pool() if bool(bait_spec.get('common_fish_pool')) else _spot_fish_pool(spot)
            item = _choose_weighted_fish(
                spot_pool,
                bonus=bonus + fishing_level // 5 + int(bait_spec.get('rare_bonus') or 0) + int(chum_spec.get('rare_bonus') or 0),
                preferred=tide_target,
                rare_weight_mult=float(bait_spec.get('rare_weight_mult') or 1.0),
            )
            rod_quality_bonus = int((rod or {}).get('bonus') or 0) // 2
            quality_roll_bonus = max(0, bonus // 4) + rod_quality_bonus + int(bait_spec.get('quality_bonus') or 0) + int(chum_spec.get('quality_bonus') or 0)
            quality = _choose_quality(
                fishing_level,
                bonus=quality_roll_bonus,
            )
            item_name = _quality_item_name(item['name'], quality)
        else:
            item = _choose_weighted(JUNK, bonus=0)
            quality = '杂物'
            item_name = str(item['name'])
    qty = 1
    try:
        warehouse_apply_changes(uid, adds={_farm_item_id(item_name): qty}, reason='farm_fishing', source='farm_fishing')
    except WarehouseError:
        return _fishing_scene_hud_reply(uid, u, spot_name, ['【钓鱼】资产结算失败', '钓鱼暂未执行喵。'])
    consumed_bait, bait_uses_left = _consume_active_fishing_bait_use(u) if bait_spec else ('', 0)
    consumed_chum, chum_uses_left = _consume_active_fishing_chum_use(u) if chum_bait else ('', 0)
    _consume_energy(u, energy_cost)
    kind = '鱼类' if pool is FISH else '杂物'
    first = _dex(u, kind, item_name)
    base_name = str(item['name'])
    record_text = ''
    if pool is FISH or item_name in FISH_KING_NAMES:
        size_mult = float(spot.get('size_mult') or 1.0) * float(bait_spec.get('size_mult') or 1.0) * float(chum_spec.get('size_mult') or 1.0)
        if weather == '暴雨':
            size_mult *= 1.12
        size_cm = _fish_size_cm(base_name, quality, size_mult=size_mult, fishing_level=fishing_level)
        is_record, old_size = _record_fish_size(u, base_name, item_name, size_cm)
        _stat(u, 'total_fish_size_cm', size_cm)
        record_text = f'｜尺寸：{size_cm}cm' + (f'｜新鱼王纪录！旧纪录{old_size}cm' if is_record and old_size else ('｜新鱼王纪录！' if is_record else ''))
        _record_daily_fishing(u, item_name, size_cm, fish_king=item_name in FISH_KING_NAMES)
    else:
        _record_daily_fishing(u, item_name, 0, junk=True)
    if item['name'] in {'铁血锦鲤', '装甲鲟鱼'} or item_name in FISH_KING_NAMES:
        _stat(u, 'legendary_fish')
    if item_name in FISH_KING_NAMES:
        _stat(u, 'fish_kings')
    event = random.SystemRandom().choice(_fishing_event_pool(spot_name))
    reward_text = _event_reward(uid, u, event, 'fish')
    adventure_text = _fishing_adventure(uid, u, spot_name)
    _stat(u, 'fish_actions')
    if tide_target:
        _stat(u, 'fishing_tide_catches')
    _title(u); u['updated_at'] = beijing_iso()
    tide_text = f'\n鱼汛：{tide_target} 正在 {spot_name} 出没（30分钟内概率提升）。' if tide_target else (f'\n鱼汛：{tide.get("fish")} 在 {tide.get("spot")} 出没。' if tide else '')
    adventure_line = f'\n{adventure_text}' if adventure_text else ''
    spot_hint = _other_fishing_spots_hint(u, spot_name, fishing_level)
    bait_effect = _bait_effect_text(consumed_bait, bait_uses_left)
    bait_line = f'\n{bait_effect}' if bait_effect else ''
    chum_effect = _chum_effect_text(consumed_chum, chum_uses_left)
    chum_line = f'\n{chum_effect}' if chum_effect else ''
    qty_text = f'×{qty}' if qty > 1 else ''
    catch_note = f'钓到 {item_name}{qty_text}' + ('｜鱼王上钩！' if item_name in FISH_KING_NAMES else '') + ('｜首次解锁图鉴！' if first else '')
    quality_size_text = f'品质：{quality if pool is FISH else "杂物"}' + (f'｜{record_text.strip("｜")}' if record_text else '')
    catch_panel = _fishing_catch_panel(
        catch_note,
        quality_size_text,
        [],
        icon_name=item_name,
    )
    equipment = _fishing_equipment_lines(rod_label, bait_name or '', chum_bait or '', fishing_level, fishing_exp)
    lines = [
        f'事件：{event}',
    ]
    if tide_target:
        lines.append(f'鱼汛：{tide_target} 正在 {spot_name} 出没')
    elif tide:
        lines.append(f'鱼汛：{tide.get("fish")} 在 {tide.get("spot")} 出没')
    if reward_text:
        lines.append(str(reward_text))
    if adventure_text:
        lines.append(str(adventure_text))
    if bait_effect:
        equipment.append(bait_effect)
    if chum_effect:
        equipment.append(chum_effect)
    return _fishing_scene_hud_reply(uid, u, spot_name, lines, equipment_lines=equipment, catch_panel=catch_panel)


def _scarecrow_price(owned_count: int) -> int:
    return int(SHOP['稻草人']['price']) + max(0, int(owned_count or 0)) * SCARECROW_PRICE_INCREMENT


FISHING_SHOP_ITEM_NAMES = set(FISHING_BAITS) | {str(item['name']) for item in FISHING_RODS}


def _shop_icon_manifest() -> dict[str, Any]:
    global _SHOP_ICON_MANIFEST_CACHE
    if _SHOP_ICON_MANIFEST_CACHE is not None:
        return _SHOP_ICON_MANIFEST_CACHE
    try:
        raw = json.loads(SHOP_ICON_MANIFEST_PATH.read_text(encoding='utf-8'))
    except Exception:
        raw = {}
    _SHOP_ICON_MANIFEST_CACHE = raw if isinstance(raw, dict) else {}
    return _SHOP_ICON_MANIFEST_CACHE


def _shop_icon_path(name: str) -> str:
    row = _shop_icon_manifest().get(str(name or ''))
    if not isinstance(row, dict):
        return ''
    file_name = str(row.get('file') or '').strip()
    if not file_name:
        return ''
    path = SHOP_ICON_DIR / file_name
    return str(path) if path.exists() else ''


def _with_purchase_icon(reply: str, name: str) -> str:
    icon_path = _shop_icon_path(name)
    if not icon_path:
        return reply
    return f'{reply}\nMEDIA:{icon_path}'


def _asset_icon_manifest() -> dict[str, Any]:
    global _ASSET_ICON_MANIFEST_CACHE
    if _ASSET_ICON_MANIFEST_CACHE is not None:
        return _ASSET_ICON_MANIFEST_CACHE
    try:
        raw = json.loads(ASSET_ICON_MANIFEST_PATH.read_text(encoding='utf-8'))
    except Exception:
        raw = {}
    _ASSET_ICON_MANIFEST_CACHE = raw if isinstance(raw, dict) else {}
    return _ASSET_ICON_MANIFEST_CACHE


def _asset_base_icon_name(item_name: str) -> str:
    text = str(item_name or '').strip()
    for prefix in ('优质', '精品', '极品'):
        if text.startswith(prefix) and len(text) > len(prefix):
            return text[len(prefix):]
    return text


def _asset_icon_path(item_name: str) -> str:
    name = str(item_name or '').strip()
    for key in (name, _asset_base_icon_name(name)):
        row = _asset_icon_manifest().get(key)
        if isinstance(row, dict):
            file_name = str(row.get('file') or '').strip()
            path = ASSET_ICON_DIR / file_name if file_name else None
            if path and path.exists():
                return str(path)
    return _shop_icon_path(name)


def _shop_item_template_row(name: str, item: dict[str, Any], u: dict[str, Any] | None = None, *, section: str = '') -> dict[str, Any]:
    price_text = f'{int(item.get("price", 0) or 0)} 农场币'
    meta = str(item.get('kind') or '道具')
    desc = str(item.get('desc') or '')
    tag = ''
    owned = ''
    if item.get('kind') == 'seed':
        crop_name = _seed_crop_name(str(item.get('seed') or name))
        unlock_text = _crop_unlock_text(crop_name)
        locked = bool(u is not None and _crop_unlock_block_reason(u, crop_name))
        meta = f'成熟{int(CROP_GROW_MINUTES.get(crop_name, 30))}分钟｜{unlock_text}'
        tag = '未解锁' if locked else '种子'
    elif item.get('kind') == 'defense':
        price_text = f'{int(item.get("price", 0) or 0)} 起'
        meta = f'上限{SCARECROW_MAX_STACKS}个｜每个+{SCARECROW_PRICE_INCREMENT}'
        tag = '防护'
    elif item.get('kind') == 'rod_upgrade':
        spec = FISHING_ROD_BY_NAME.get(name, {})
        meta = f'钓竿Lv{int(spec.get("level") or 0)}/{MAX_FISHING_ROD_LEVEL}'
        tag = '升级'
    elif item.get('kind') == 'buff':
        tag = '增益'
    elif item.get('kind') == 'furniture':
        furniture = FURNITURE.get(name, {})
        meta = f'{furniture.get("slot", "家具")}｜T{int(furniture.get("tier") or 0)}'
        tag = '家具'
    else:
        tag = '道具'
    return {
        'section': section,
        'name': name,
        'meta': meta,
        'price': price_text,
        'desc': desc,
        'tag': tag,
        'owned': owned,
        'icon': _shop_icon_path(name),
    }


def _render_shop_inventory(title: str, rows: list[dict[str, Any]], *, subtitle: str, footer: str, columns: int = 2) -> str:
    media_path = ''
    try:
        media_path = render_farm_inventory_template(title, rows, subtitle=subtitle, footer=footer, columns=columns)
    except Exception:
        media_path = ''
    return f'MEDIA:{media_path}' if media_path else ''


def _shop_item_line(name: str, item: dict[str, Any], u: dict[str, Any] | None = None) -> str:
    extra = ''
    price_text = f'{item["price"]} 农场币'
    if item.get('kind') == 'seed':
        crop_name = _seed_crop_name(str(item.get('seed') or name))
        unlock_text = _crop_unlock_text(crop_name)
        lock_text = ''
        if u is not None and _crop_unlock_block_reason(u, crop_name):
            lock_text = '｜未解锁'
        extra = f'｜成熟 {int(CROP_GROW_MINUTES.get(crop_name, 30))} 分钟｜解锁 {unlock_text}{lock_text}'
    elif item.get('kind') == 'defense':
        price_text = f'{item["price"]} 农场币起，每个 +{SCARECROW_PRICE_INCREMENT}'
        extra = f'｜上限 {SCARECROW_MAX_STACKS} 个'
    elif item.get('kind') == 'rod_upgrade':
        spec = FISHING_ROD_BY_NAME.get(name, {})
        extra = f'｜钓竿Lv{int(spec.get("level") or 0)}/{MAX_FISHING_ROD_LEVEL}'
    return f'• {name}｜{price_text}｜{item["desc"]}{extra}'


def _shop(u: dict[str, Any]) -> str:
    rows: list[dict[str, Any]] = []
    for name, item in SHOP.items():
        if name in FISHING_SHOP_ITEM_NAMES:
            continue
        if item.get('kind') in {'seed', 'furniture', 'rod_upgrade'}:
            continue
        rows.append(_shop_item_template_row(name, item, u, section='农业道具'))
    media = _render_shop_inventory(
        '农场商店｜农业/农场币',
        rows,
        subtitle=f'农田扩建：第2块 {FIELD_BASE_COST} 农场币，之后每块 +{FIELD_COST_INCREMENT}',
        footer='作物种子：农场作物｜渔业道具：农场渔具｜家具：农场家具｜购买 道具名 [数量]｜使用/使用道具 道具名',
        columns=2,
    )
    if media:
        return media
    lines = ['【农场商店｜农业/农场币】', '【农业道具】']
    for name, item in SHOP.items():
        if name in FISHING_SHOP_ITEM_NAMES:
            continue
        if item.get('kind') in {'seed', 'furniture', 'rod_upgrade'}:
            continue
        lines.append(_shop_item_line(name, item, u))
    lines.append(f'农田扩建：发送“购买农田”，消耗农场币；第2块 {FIELD_BASE_COST} 农场币，之后每块 +{FIELD_COST_INCREMENT}。')
    lines.append('作物种子：发送“农场作物”；渔业道具：发送“农场渔具”；家具：发送“农场家具”。')
    lines.append('指令：购买 道具名 [数量]｜使用：使用 道具名 / 使用道具 道具名')
    return '\n'.join(lines)[:1200]


def _crop_shop(u: dict[str, Any]) -> str:
    rows = [_shop_item_template_row(name, item, u, section='作物种子') for name, item in SHOP.items() if item.get('kind') == 'seed']
    media = _render_shop_inventory(
        '农场作物｜种子/农场币',
        rows,
        subtitle='购买作物名/种子名 [数量]，例如：购买 玉米 3',
        footer='农业道具：农场商店｜渔业道具：农场渔具｜家具：农场家具',
        columns=2,
    )
    if media:
        return media
    lines = ['【农场作物｜种子/农场币】', '【作物种子】']
    for name, item in SHOP.items():
        if item.get('kind') == 'seed':
            lines.append(_shop_item_line(name, item, u))
    lines.append('农业道具：发送“农场商店”；渔业道具：发送“农场渔具”；家具：发送“农场家具”。')
    lines.append('指令：购买 作物名/种子名 [数量]，例如 购买 玉米 3。')
    return '\n'.join(lines)[:1200]


def _fishing_shop(u: dict[str, Any]) -> str:
    next_rod = _next_fishing_rod(u)
    current_rod = _current_fishing_rod(u)
    if current_rod:
        rod_text = f'当前钓竿：Lv{current_rod["level"]}/{MAX_FISHING_ROD_LEVEL}｜{current_rod["name"]}'
    elif next_rod:
        rod_text = f'当前钓竿：无，下一阶为 {next_rod["name"]}'
    else:
        rod_text = f'当前钓竿：已满级｜{FISHING_ROD_BY_LEVEL[MAX_FISHING_ROD_LEVEL]["name"]}'
    rows: list[dict[str, Any]] = []
    for name in FISHING_BAITS:
        item = SHOP.get(name)
        if item:
            rows.append(_shop_item_template_row(name, item, u, section='鱼饵'))
    for name, item in SHOP.items():
        if item.get('kind') == 'rod_upgrade' and next_rod and name == next_rod['name']:
            rows.append(_shop_item_template_row(name, item, u, section='钓竿升级'))
    media = _render_shop_inventory(
        '农场渔具｜渔业/农场币',
        rows,
        subtitle=rod_text,
        footer='钓点：发送“钓点”｜钓竿按渔具商店逐级升级｜购买 鱼饵名 [数量] / 购买 鱼竿',
        columns=2,
    )
    if media:
        return media
    lines = ['【农场渔具｜渔业/农场币】', '【鱼饵】']
    for name in FISHING_BAITS:
        item = SHOP.get(name)
        if item:
            lines.append(_shop_item_line(name, item))
    lines.append('【钓竿升级】')
    for name, item in SHOP.items():
        if item.get('kind') != 'rod_upgrade':
            continue
        if next_rod and name == next_rod['name']:
            lines.append(_shop_item_line(name, item))
    lines.append(rod_text)
    lines.append('钓点：发送“钓点”；钓竿按渔具商店逐级升级。')
    lines.append('指令：购买 鱼饵名 [数量] / 购买 鱼竿')
    return '\n'.join(lines)[:1200]


def _furniture_shop() -> str:
    rows: list[dict[str, Any]] = []
    by_slot: dict[str, list[str]] = {}
    for name, spec in FURNITURE.items():
        by_slot.setdefault(str(spec.get('slot') or '家具'), []).append(name)
    for slot, names in by_slot.items():
        for name in sorted(names, key=lambda item_name: int(FURNITURE[item_name].get('tier') or 0)):
            rows.append(_shop_item_template_row(name, SHOP.get(name, {}), section=slot))
    media = _render_shop_inventory(
        '农场家具｜农场币',
        rows,
        subtitle='同种类家具只保留最高级；购买更高级会替换旧家具，同级/低级会被拒绝',
        footer='指令：购买 家具名｜查看已布置家具：农场小屋',
        columns=2,
    )
    if media:
        return media
    lines = ['【农场家具｜农场币】']
    for slot, names in by_slot.items():
        lines.append(f'【{slot}】')
        for name in sorted(names, key=lambda item_name: int(FURNITURE[item_name].get('tier') or 0)):
            spec = FURNITURE[name]
            lines.append(f'• {name}｜{int(spec["price"])} 农场币｜T{int(spec["tier"])}｜{spec["desc"]}')
    lines.append('指令：购买 家具名｜同种类家具只保留最高级；购买更高级会替换旧家具，同级/低级会被拒绝。')
    lines.append('查看已布置家具：农场小屋')
    return '\n'.join(lines)[:1200]


def _looks_like_farm_shop_purchase(text: str) -> bool:
    raw = str(text or '').strip()
    if not raw:
        return False
    for prefix in ('购买', '买'):
        if raw.startswith(prefix):
            name, _count = _split_trailing_count(raw[len(prefix):].strip())
            return _normalize_shop_item_name({}, name) in SHOP
    return False


def _buy(uid: str, u: dict[str, Any], text: str) -> str:
    raw_arg = re.sub(r'^(购买|买)\s*', '', text).strip()
    raw_name, count = _split_trailing_count(raw_arg, max_count=99)
    name = _normalize_shop_item_name(u, raw_name)
    if name not in SHOP:
        return '没找到这个农场道具喵。农业道具看“农场商店”，渔业道具看“农场渔具”。'
    item = SHOP[name]
    permanent = u.setdefault('permanent', {})
    if item['kind'] in {'permanent', 'rod_upgrade', 'furniture'} and count > 1:
        return f'{name} 属于单次购买/升级项目喵，一次只能买 1 个。'
    if item['kind'] == 'seed':
        crop_name = _seed_crop_name(str(item.get('seed') or name))
        unlock_reason = _crop_unlock_block_reason(u, crop_name)
        if unlock_reason:
            return unlock_reason
    if item['kind'] == 'permanent' and permanent.get(name):
        return f'你已经拥有{name}了喵。'
    if item['kind'] == 'defense' and int(permanent.get(name, 0) or 0) >= SCARECROW_MAX_STACKS:
        return f'{name} 已达到上限 {SCARECROW_MAX_STACKS} 个喵，当前防偷概率 {SCARECROW_MAX_STACKS * int(SCARECROW_STEAL_BLOCK_RATE * 100)}%。'
    if item['kind'] == 'defense':
        owned_count = int(permanent.get(name, 0) or 0)
        buy_count = min(count, max(0, SCARECROW_MAX_STACKS - owned_count))
        if buy_count <= 0:
            return f'{name} 已达到上限 {SCARECROW_MAX_STACKS} 个喵，当前防偷概率 {SCARECROW_MAX_STACKS * int(SCARECROW_STEAL_BLOCK_RATE * 100)}%。'
        total_price = sum(_scarecrow_price(owned_count + idx) for idx in range(buy_count))
        if not _spend_farm_coins(u, total_price):
            return f'农场币不足喵。{name}×{buy_count} 需要 {total_price} 农场币，你现在有 {_farm_coin_balance(u)}。发送“农场币充值 <功勋数>”兑换。'
        permanent[name] = min(SCARECROW_MAX_STACKS, owned_count + buy_count)
        u['updated_at'] = beijing_iso()
        chance = int(permanent.get(name, 0) or 0) * int(SCARECROW_STEAL_BLOCK_RATE * 100)
        next_count = int(permanent.get(name, 0) or 0)
        next_price_text = '已满级' if next_count >= SCARECROW_MAX_STACKS else f'下一个 { _scarecrow_price(next_count) } 农场币'
        return _with_purchase_icon(f'购买成功：{name}×{buy_count}（-{total_price} 农场币，防偷概率 {chance}%，{next_price_text}，剩余 {_farm_coin_balance(u)} 农场币）。', name)
    if item['kind'] == 'rod_upgrade':
        current_level = _fishing_rod_level(u)
        spec = FISHING_ROD_BY_NAME.get(name, {})
        target_level = int(spec.get('level') or 0)
        expected = current_level + 1
        if current_level >= MAX_FISHING_ROD_LEVEL:
            return f'钓竿已经满级：{FISHING_ROD_BY_LEVEL[MAX_FISHING_ROD_LEVEL]["name"]} Lv{MAX_FISHING_ROD_LEVEL}/{MAX_FISHING_ROD_LEVEL}。'
        if target_level != expected:
            next_rod = FISHING_ROD_BY_LEVEL[expected]
            return f'钓竿需要逐级升级喵。当前 Lv{current_level}/{MAX_FISHING_ROD_LEVEL}，下一阶只能购买：{next_rod["name"]}（{next_rod["price"]} 农场币）。'
        price = int(spec['price'])
        if not _spend_farm_coins(u, price):
            return f'农场币不足喵。{name} 需要 {price} 农场币，你现在有 {_farm_coin_balance(u)}。'
        permanent['fishing_rod_level'] = target_level
        u['updated_at'] = beijing_iso()
        _stat(u, 'fishing_rod_upgrades')
        return _with_purchase_icon(f'钓竿升级成功：{name} Lv{target_level}/{MAX_FISHING_ROD_LEVEL}（-{price} 农场币，剩余 {_farm_coin_balance(u)}）。农场渔具会显示下一阶钓竿。', name)
    if item['kind'] == 'furniture':
        spec = FURNITURE.get(str(item.get('furniture') or name), {})
        slot = str(spec.get('slot') or '')
        tier = int(spec.get('tier') or 0)
        furniture = _house_furniture(u)
        old_name = str(furniture.get(slot) or '')
        old_tier = int((FURNITURE.get(old_name) or {}).get('tier') or 0)
        if old_tier >= tier:
            return f'{slot} 已有 {old_name}（T{old_tier}），不需要购买同级或更低级家具喵。'
        price = int(item['price'])
        if not _spend_farm_coins(u, price):
            return f'农场币不足喵。{name} 需要 {price} 农场币，你现在有 {_farm_coin_balance(u)}。'
        furniture[slot] = name
        u['updated_at'] = beijing_iso()
        _stat(u, 'furniture_purchases')
        _gain_skill(u, 'crafting')
        replace_text = f'，替换 {old_name}' if old_name else ''
        return _with_purchase_icon(f'家具购买成功：{slot} 放置 {name}（T{tier}{replace_text}，-{price} 农场币，剩余 {_farm_coin_balance(u)}）。发送“农场小屋”查看。', name)
    item_adds: dict[str, int] = {}
    if item['kind'] == 'permanent':
        if _warehouse_count(uid, name) <= 0:
            item_adds[_farm_item_id(name)] = 1
    elif item['kind'] == 'seed':
        item_adds[_farm_item_id(item['seed'])] = int(item.get('count') or 1) * count
    elif item['kind'] == 'buff':
        item_adds[_farm_item_id(name)] = count
    else:
        item_adds[_farm_item_id(item['item'])] = count
    price = int(item['price']) * count
    if not _spend_farm_coins(u, price):
        return f'农场币不足喵。{name}×{count} 需要 {price} 农场币，你现在有 {_farm_coin_balance(u)}。发送“农场币充值 <功勋数>”兑换。'
    try:
        if item_adds:
            warehouse_apply_changes(uid, adds=item_adds, source='farm_shop')
    except WarehouseError:
        u['farm_coins'] = _farm_coin_balance(u) + price
        return '资产发放失败，农场币已退回喵。'
    if item['kind'] == 'permanent':
        permanent[name] = True
    u['updated_at'] = beijing_iso()
    gained_text = ''
    if item['kind'] == 'seed':
        gained_text = f'，获得 {item["seed"]}×{int(item.get("count") or 1) * count}'
    elif count > 1:
        label = str(item.get('item') or name)
        gained_text = f'，获得 {label}×{count}'
    count_text = f'×{count}' if count > 1 else ''
    return _with_purchase_icon(f'购买成功：{name}{count_text}（-{price} 农场币{gained_text}，剩余 {_farm_coin_balance(u)}）。', name)


def _sell_request(text: str) -> tuple[str, int | None, str]:
    raw = str(text or '').strip()
    if raw.startswith('出售'):
        category_arg = raw[len('出售'):].strip()
        if category_arg in SELL_CATEGORY_ALIASES:
            return '', None, SELL_CATEGORY_ALIASES[category_arg]
    arg = raw
    for prefix in SELL_PREFIXES:
        if arg.startswith(prefix):
            arg = arg[len(prefix):].strip()
            break
    if arg in SELL_CATEGORY_ALIASES:
        return '', None, SELL_CATEGORY_ALIASES[arg]
    if not arg:
        return '', None, ''
    if arg in QUALITY_PREFIXES:
        return arg, None, 'quality'
    m = re.match(r'^(?P<name>.+?)(?:\s*[×xX*]\s*|\s+)(?P<count>\d+)$', arg)
    if not m:
        return arg, None, ''
    name = m.group('name').strip()
    if name in QUALITY_PREFIXES:
        return name, max(1, int(m.group('count'))), 'quality'
    return name, max(1, int(m.group('count'))), ''


def _sellable_value(name: str) -> int:
    base_values = {x['name']: int(x['value']) for x in CROPS + FISH + JUNK}
    base_values.update(FISH_KING_VALUES)
    base_values.update(MUTATION_VALUES)
    base_values.update(PROCESSED_PRODUCTS)
    base_name = _split_quality_name(name)[1]
    if base_name in PROCESSED_PRODUCTS and _split_quality_name(name)[0] == '普通':
        return int(PROCESSED_PRODUCTS[base_name])
    if base_name not in base_values:
        return 0
    return _quality_value(name, base_values[base_name])


def _planting_sell_bonus_rate(u: dict[str, Any]) -> float:
    level = max(0, int(_skill_level(u, 'planting') or 0))
    # 等级收益加成：1%~5%
    percent = min(5, max(1, 1 + level // 2))
    return percent / 100.0


def _sell(uid: str, u: dict[str, Any], text: str = '') -> str:
    base_values = {x['name']: int(x['value']) for x in CROPS + FISH + JUNK}
    base_values.update(FISH_KING_VALUES)
    base_values.update(MUTATION_VALUES)
    base_values.update(PROCESSED_PRODUCTS)
    requested_name, requested_count, requested_category = _sell_request(text)
    wh = _farm_warehouse_items(uid, include_special=bool(requested_name))
    total = 0; crop_total = 0; sold = []; removes: dict[str, int] = {}
    requested_quality = requested_name if requested_category == 'quality' else ''
    requested_base = _split_quality_name(requested_name)[1] if requested_name and requested_category != 'quality' else ''
    requested_exact_quality = bool(requested_quality)
    remaining = requested_count
    for name, count in sorted(wh.items(), key=lambda kv: base_values.get(_split_quality_name(kv[0])[1], 0)):
        quality, base_name = _split_quality_name(name)
        if base_name not in base_values:
            continue
        if requested_category == 'crop' and base_name not in CROP_BY_NAME:
            continue
        if requested_category == 'fish' and base_name not in _fish_product_names():
            continue
        if requested_category == 'junk' and base_name not in {str(x['name']) for x in JUNK}:
            continue
        if requested_category == 'quality' and quality != requested_quality:
            continue
        if requested_name and requested_category not in {'quality'}:
            if requested_exact_quality and name != requested_name:
                continue
            if not requested_exact_quality and name != requested_name and base_name != requested_base:
                continue
        count = int(count or 0)
        if count <= 0:
            continue
        sell_count = min(count, remaining) if requested_name and remaining is not None else count
        if sell_count <= 0:
            break
        line_value = sell_count * _sellable_value(name)
        total += line_value
        if base_name in CROP_BY_NAME or base_name in MUTATION_VALUES:
            crop_total += line_value
        sold.append(f'{name}×{sell_count}')
        removes[_farm_item_id(name)] = sell_count
        if requested_name and remaining is not None:
            remaining -= sell_count
            if remaining <= 0:
                break
    if total <= 0:
        if requested_category == 'crop':
            return '没有可出售的作物喵。'
        if requested_category == 'fish':
            return '没有可出售的渔获喵。'
        if requested_category == 'junk':
            return '没有可出售的垃圾喵。'
        if requested_category == 'quality':
            return f'没有可出售的 {requested_name} 喵。'
        if requested_name:
            return f'没有可出售的 {requested_name} 喵。可出售：作物、鱼获、杂物。'
        return '没有可出售的收成喵。'
    try:
        warehouse_apply_changes(uid, removes=removes, reason='farm_sell')
    except WarehouseError:
        return '资产物品不足，出售失败喵。'
    planting_bonus = int(round(crop_total * _planting_sell_bonus_rate(u))) if crop_total > 0 else 0
    total += max(0, planting_bonus)
    _add_farm_coins(u, total)
    _title(u); u['updated_at'] = beijing_iso()
    bonus_text = f'（种植熟练加成+{planting_bonus}）' if planting_bonus > 0 else ''
    return f'出售成功：{"、".join(sold[:12])}，获得农场币 {total}{bonus_text}。'[:900]


def _order_for(uid: str, today: str) -> dict[str, Any]:
    rng = _rng_for('order', uid, today)
    event = dict(rng.choice(ORDER_EVENTS))
    req = {}
    min_count, max_count = ORDER_REQUEST_COUNT_RANGE
    for item in rng.sample(['小麦', '土豆', '番茄', '玉米', '水稻', '胡萝卜', '甜菜', '鲤鱼', '鲫鱼', '鲈鱼', '螺丝'], 2):
        req[item] = rng.randint(min_count, max_count)
    return {'date': today, 'event': event.get('title', '今日订单'), 'line': event.get('line', ''), 'req': req, 'farm_coins': max(rng.randint(24, 36), _commission_economy_reward(req, kind='daily')), 'done': False}


def _farm_task_header(kind: str, title: str = '') -> str:
    clean_kind = str(kind or '').strip()
    clean_title = str(title or '').strip()
    if not clean_title or clean_title == clean_kind:
        return f'【{clean_kind}】'
    return f'【{clean_kind}｜{clean_title}】'


def _order(uid: str, u: dict[str, Any]) -> str:
    today = _today()
    order = u.get('order') if isinstance(u.get('order'), dict) and u.get('order', {}).get('date') == today else _order_for(uid, today)
    u['order'] = order
    req = order.get('req', {})
    req_text = ' + '.join(f'{k}×{v}' for k, v in req.items())
    event_title = str(order.get('event') or '今日订单')
    event_line = str(order.get('line') or '').strip()
    header = _farm_task_header('今日订单', event_title)
    if order.get('done'):
        return f'{header}已完成。\n需求：{req_text}'
    missing = [f'{k}×{int(v)-_warehouse_count_base(uid, k)}' for k, v in req.items() if _warehouse_count_base(uid, k) < int(v)]
    base_reward = max(int(order.get('farm_coins') or order.get('coins') or 30), _commission_economy_reward(order.get('req') if isinstance(order.get('req'), dict) else {}, kind='daily'))
    warehouse_level = _building_level(u, '谷仓')
    logistics_level = _skill_level(u, 'logistics')
    reward = int(round(base_reward * (1 + warehouse_level * 0.05)))
    reward = int(round(reward * (1 + _logistics_reward_rate(u))))
    reward_note = _farm_coin_reward_note(base_reward, warehouse_level=warehouse_level, logistics_level=logistics_level)
    if missing:
        line_text = f'\n{event_line}' if event_line else ''
        return f'{header}{line_text}\n需求：{req_text}\n奖励：农场币 {reward}{reward_note}\n还缺：{"、".join(missing)}'
    try:
        _warehouse_remove_bases(uid, {str(k): int(v) for k, v in req.items()}, reason='farm_order')
    except WarehouseError:
        return '资产物品不足，订单交付失败喵。'
    _add_farm_coins(u, reward)
    order['done'] = True
    stats = u.setdefault('stats', {})
    last_order_date = str(stats.get('last_order_date') or '')
    yesterday = (beijing_now() - timedelta(days=1)).strftime('%Y-%m-%d')
    streak = int(stats.get('order_streak', 0) or 0) + 1 if last_order_date in {today, yesterday} else 1
    stats['last_order_date'] = today
    stats['order_streak'] = streak
    _stat(u, 'orders_done'); _gain_skill(u, 'logistics'); _title(u); u['updated_at'] = beijing_iso()
    streak_note = f'｜连续委托 {streak} 天'
    title_note = '，解锁称号：连续履约人' if streak == 3 else ('，解锁称号：委托连胜王' if streak == 7 else '')
    return f'{header}完成！\n交付：{req_text}\n获得：农场币 {reward}{reward_note}{streak_note}{title_note}。'


def _logistics_scope(ctx: dict[str, Any]) -> str:
    return 'global'


def _normalize_subgroup(value: str) -> str:
    raw = str(value or '').strip()
    text = raw.upper().replace(' ', '')
    if not text:
        return ''
    if text in {'HHC', '总部', 'HHC总部'} or '总部' in raw:
        return 'HHC-M'
    m = re.search(r'HHC[-_]?([A-Z0-9]+)', text)
    if m:
        return f'HHC-{m.group(1)}'
    m = re.search(r'(^|[^A-Z0-9])([A-Z0-9])(?:团|團|队|隊|部)', raw.upper())
    if m:
        return f'HHC-{m.group(2)}'
    m = re.search(r'([A-Z0-9])(?:团|團|队|隊|部)', raw.upper())
    if m:
        return f'HHC-{m.group(1)}'
    return ''


def _subgroup_from_binding_row(row: dict[str, Any]) -> str:
    candidates: list[str] = []
    for key in ('clan_tag', 'display_clan_tag', 'detected_clan_tag'):
        candidates.append(str(row.get(key) or ''))
    for key in ('clan', 'clan_info'):
        nested = row.get(key)
        if isinstance(nested, dict):
            candidates.extend(str(nested.get(k) or '') for k in ('tag', 'clan_tag', 'name', 'clan_name'))
    candidates.extend(str(row.get(k) or '') for k in ('qq_display_name', 'display_name', 'sender_card', 'card', 'nickname'))
    for candidate in candidates:
        subgroup = _normalize_subgroup(candidate)
        if subgroup:
            return subgroup
    return ''


def _subgroup_from_binding_realtime(row: dict[str, Any]) -> str:
    server = str(row.get('region') or row.get('server') or 'asia').strip().lower() or 'asia'
    account = str(row.get('account_id') or row.get('player_id') or '').strip()
    nickname = str(row.get('nickname') or '').strip()
    target = account if account and account not in {'0', 'None', 'null'} else nickname
    if not target:
        return ''
    try:
        if _WOTB_SERVICE is None:
            return ''
        info = _WOTB_SERVICE.clan_member_role(server, None, target)
    except Exception:
        return ''
    if not isinstance(info, dict):
        return ''
    for candidate in (
        str(info.get('clan_tag') or ''),
        str(info.get('tag') or ''),
        str(info.get('clan_name') or ''),
        str(info.get('name') or ''),
    ):
        subgroup = _normalize_subgroup(candidate)
        if subgroup:
            return subgroup
    return ''


def _subgroup_from_context(ctx: dict[str, Any] | None) -> str:
    if not isinstance(ctx, dict):
        return ''
    for key in ('sender_card', 'card', 'display_name', 'sender_name', 'nickname'):
        subgroup = _normalize_subgroup(str(ctx.get(key) or ''))
        if subgroup:
            return subgroup
    return ''


def _bound_subgroup(user_id: str, ctx: dict[str, Any] | None = None, *, allow_context_fallback: bool = True) -> str:
    uid = str(user_id or '').strip()
    if not uid:
        return _subgroup_from_context(ctx) if allow_context_fallback else ''
    try:
        if _WOTB_SERVICE is None:
            return _subgroup_from_context(ctx) if allow_context_fallback else ''
        rows = _WOTB_SERVICE.bindings_for_user(uid)
    except Exception:
        return _subgroup_from_context(ctx) if allow_context_fallback else ''
    if not isinstance(rows, list):
        return _subgroup_from_context(ctx) if allow_context_fallback else ''
    for row in rows:
        if isinstance(row, dict):
            subgroup = _subgroup_from_binding_row(row)
            if subgroup:
                return subgroup
            subgroup = _subgroup_from_binding_realtime(row)
            if subgroup:
                return subgroup
    return _subgroup_from_context(ctx) if allow_context_fallback else ''


def _logistics_week_key(scope: str, today: str | None = None) -> str:
    d = datetime.fromisoformat(str(today or _today()))
    year, week, _ = d.isocalendar()
    return f'{scope}:{year}-W{week:02d}'


def _logistics_new_order(scope: str, key: str) -> dict[str, Any]:
    rng = _rng_for('logistics', scope, key)
    selected = rng.sample(LOGISTICS_TARGET_POOL, 5)
    req = {name: target for name, target in selected}
    return {
        'key': key,
        'scope': scope,
        'date': _today(),
        'req': req,
        'submitted': {},
        'contributors': {},
        'rewarded': False,
        'created_at': beijing_iso(),
        'completed_at': '',
    }


def _logistics_order(data: dict[str, Any], scope: str) -> dict[str, Any]:
    bucket = data.setdefault('global', {}).setdefault('logistics_orders', {})
    if not isinstance(bucket, dict):
        data.setdefault('global', {})['logistics_orders'] = {}
        bucket = data['global']['logistics_orders']
    key = _logistics_week_key(scope)
    order = bucket.get(key)
    if not isinstance(order, dict):
        order = _logistics_new_order(scope, key)
        bucket[key] = order
    order.setdefault('req', {})
    order.setdefault('submitted', {})
    order.setdefault('contributors', {})
    order.setdefault('subgroups', {})
    order.setdefault('rewarded', False)
    order.setdefault('scope', scope)
    order.setdefault('key', key)
    order.pop('active_players', None)
    return order


def _logistics_subgroup(order: dict[str, Any], subgroup: str) -> dict[str, Any]:
    key = _normalize_subgroup(subgroup) or 'UNKNOWN'
    bucket = order.setdefault('subgroups', {})
    row = bucket.get(key)
    if not isinstance(row, dict):
        row = {'submitted': {}, 'contributors': {}, 'rewarded': False, 'completed_at': ''}
        bucket[key] = row
    row.setdefault('submitted', {})
    row.setdefault('contributors', {})
    row.setdefault('rewarded', False)
    row.setdefault('completed_at', '')
    return row


def _logistics_progress(order: dict[str, Any], subgroup: str = '') -> tuple[bool, list[str], int, int]:
    req = order.get('req') if isinstance(order.get('req'), dict) else {}
    if subgroup:
        row = _logistics_subgroup(order, subgroup)
        submitted = row.get('submitted') if isinstance(row.get('submitted'), dict) else {}
    else:
        submitted = {}
        subgroups = order.get('subgroups') if isinstance(order.get('subgroups'), dict) else {}
        for row in subgroups.values():
            if not isinstance(row, dict) or not isinstance(row.get('submitted'), dict):
                continue
            for name, amount in row.get('submitted', {}).items():
                submitted[name] = int(submitted.get(name, 0) or 0) + int(amount or 0)
    lines = []
    done = True
    total = 0
    current = 0
    order_index = {name: idx for idx, (name, _) in enumerate(LOGISTICS_TARGET_POOL)}
    for name, target_raw in sorted(req.items(), key=lambda kv: order_index.get(str(kv[0]), 999)):
        target = max(0, int(target_raw or 0))
        got = max(0, int(submitted.get(name, 0) or 0))
        total += target
        current += min(got, target)
        if got < target:
            done = False
        lines.append(f'{name} {min(got, target)}/{target}')
    return done and bool(req), lines, current, total


def _logistics_contribution_points(adds: dict[str, int]) -> int:
    points = 0
    for name, amount in adds.items():
        points += max(0, int(amount or 0)) * max(1, int(LOGISTICS_VALUE.get(name, 5) or 5))
    return points


def _logistics_req_value(order: dict[str, Any]) -> int:
    req = order.get('req') if isinstance(order.get('req'), dict) else {}
    return sum(_base_item_value(str(k)) * max(0, int(v or 0)) for k, v in req.items())


def _logistics_reward_pool(order: dict[str, Any]) -> int:
    material_value = _logistics_req_value(order)
    return max(LOGISTICS_REWARD_POOL, int(round(material_value * LOGISTICS_REWARD_VALUE_RATE)))


def _logistics_reward(data: dict[str, Any], order: dict[str, Any], subgroup: str) -> list[str]:
    group_key = _normalize_subgroup(subgroup)
    group_row = _logistics_subgroup(order, group_key)
    if group_row.get('rewarded'):
        return []
    contributors = group_row.get('contributors') if isinstance(group_row.get('contributors'), dict) else {}
    total_points = sum(max(0, int((row or {}).get('points', 0) or 0)) for row in contributors.values() if isinstance(row, dict))
    if total_points <= 0:
        return []
    rows = sorted(
        ((uid, row) for uid, row in contributors.items() if isinstance(row, dict)),
        key=lambda kv: int((kv[1] or {}).get('points', 0) or 0),
        reverse=True,
    )
    reward_lines: list[str] = []
    for idx, (uid, row) in enumerate(rows):
        points = max(0, int(row.get('points', 0) or 0))
        share = int(_logistics_reward_pool(order) * points / total_points)
        bonus = LOGISTICS_TOP_REWARDS[idx] if idx < len(LOGISTICS_TOP_REWARDS) else 0
        reward = max(LOGISTICS_PARTICIPATION_REWARD, share + bonus)
        user = _user(data, str(uid), str(row.get('name') or uid))
        _add_farm_coins(user, reward)
        _stat(user, 'logistics_orders_completed')
        _stat(user, 'logistics_reward_coins', reward)
        user['updated_at'] = beijing_iso()
        reward_lines.append(f'{idx+1}.{row.get("name") or uid}+{reward}')
    group_row['rewarded'] = True
    group_row['completed_at'] = beijing_iso()
    return reward_lines


def _logistics_status(order: dict[str, Any], subgroup: str = '') -> str:
    global_done, _, global_current, global_total = _logistics_progress(order)
    group_key = _normalize_subgroup(subgroup)
    done, lines, current, total = _logistics_progress(order, group_key) if group_key else (False, [], 0, 0)
    subgroups = order.get('subgroups') if isinstance(order.get('subgroups'), dict) else {}
    group_rows = []
    for name, row in subgroups.items():
        if not isinstance(row, dict):
            continue
        _, _, group_current, group_total = _logistics_progress(order, str(name))
        points = sum(int((item or {}).get('points', 0) or 0) for item in (row.get('contributors') or {}).values() if isinstance(item, dict))
        group_rows.append({'name': str(name), 'current': group_current, 'total': group_total, 'points': points, 'done': bool(row.get('rewarded'))})
    group_rows.sort(key=lambda row: (int(row['current']), int(row['points'])), reverse=True)
    group_rank = '、'.join(f'{idx+1}.{row["name"]}({row["current"]}/{row["total"]})' for idx, row in enumerate(group_rows[:6])) or '暂无'
    if group_key:
        contributors = _logistics_subgroup(order, group_key).get('contributors')
        top_rows = sorted(
            (row for row in (contributors or {}).values() if isinstance(row, dict)),
            key=lambda row: int(row.get('points', 0) or 0),
            reverse=True,
        )[:5]
        top = '、'.join(f'{idx+1}.{row.get("name") or "农夫"}({int(row.get("points", 0) or 0)})' for idx, row in enumerate(top_rows)) or '暂无'
    else:
        top = '绑定 WOTB 后可查看本分团贡献榜'
    percent = int(current * 100 / total) if total else 0
    global_percent = int(global_current * 100 / global_total) if global_total else 0
    state = '已完成' if done else '进行中'
    detail = ('\n'.join(f'• {line}' for line in lines) if group_key else '绑定 WOTB 后，提交会计入你的分团订单。')
    title_group = f'｜{group_key}' if group_key else ''
    return (
        f'【分团后勤订单{title_group}｜{state}】\n'
        f'全局累计：{global_current}/{global_total}（{global_percent}%）\n'
        f'本分团进度：{current}/{total}（{percent}%）\n'
        f'{detail}\n'
        f'分团竞争榜：{group_rank}\n'
        f'本分团贡献榜：{top}\n'
        '提交：后勤提交 <物品名> <数量>｜后勤提交 全部\n'
        f'分团完成奖励：玩家按贡献瓜分 {_logistics_reward_pool(order)} 农场币，前3额外 {"/".join(str(x) for x in LOGISTICS_TOP_REWARDS)}。'
    )[:1400]


def _logistics_submit(uid: str, u: dict[str, Any], data: dict[str, Any], ctx: dict[str, Any], text: str) -> str:
    scope = _logistics_scope(ctx)
    subgroup = _bound_subgroup(uid, ctx, allow_context_fallback=False)
    if not subgroup:
        return '请先绑定 WOTB 账号并确保账号属于 HHC 分团后再提交后勤订单喵。'
    order = _logistics_order(data, scope)
    group_row = _logistics_subgroup(order, subgroup)
    done, _, _, _ = _logistics_progress(order, subgroup)
    if done:
        rewards = _logistics_reward(data, order, subgroup)
        suffix = '\n完成奖励已发放：' + '、'.join(rewards[:8]) if rewards else ''
        return _logistics_status(order, subgroup) + suffix
    raw = str(text or '').strip()
    for prefix in LOGISTICS_SUBMIT_PREFIXES:
        if raw.startswith(prefix):
            raw = raw.replace(prefix, '', 1).strip()
            break
    req = order.get('req') if isinstance(order.get('req'), dict) else {}
    submitted = group_row.setdefault('submitted', {})
    removes: dict[str, int] = {}
    display_adds: dict[str, int] = {}
    if raw in {'全部', 'all', ''}:
        for name, target_raw in req.items():
            remain = max(0, int(target_raw or 0) - int(submitted.get(name, 0) or 0))
            have = _warehouse_count_base(uid, name)
            amount = min(remain, have)
            if amount > 0:
                display_adds[name] = amount
    else:
        m = re.match(r'^(.+?)\s*(\d+)?$', raw)
        item_name = str((m.group(1) if m else raw) or '').strip()
        amount = int(m.group(2) or 1) if m else 1
        if item_name.endswith('种子'):
            return '军团后勤订单只收作物、鱼获和杂物，不收种子喵。'
        item_name = _split_quality_name(item_name)[1]
        if item_name not in req:
            return '本周后勤订单不需要这个物品喵。发送“军团后勤订单”查看需求。'
        remain = max(0, int(req.get(item_name, 0) or 0) - int(submitted.get(item_name, 0) or 0))
        if remain <= 0:
            return f'{item_name} 已经交够了喵。'
        amount = min(max(1, amount), remain)
        have = _warehouse_count_base(uid, item_name)
        if have < amount:
            return f'资产里 {item_name} 不足喵。需要提交 {amount}，你现在有 {have}。'
        display_adds[item_name] = amount
    if not display_adds:
        return '没有可提交的后勤物资喵。发送“军团后勤订单”查看还缺什么。'
    try:
        removes.update(_warehouse_remove_bases(uid, display_adds, reason='farm_logistics_order'))
    except WarehouseError:
        return '资产物品不足，后勤提交失败喵。'
    for name, amount in display_adds.items():
        submitted[name] = int(submitted.get(name, 0) or 0) + int(amount)
    points = _logistics_contribution_points(display_adds)
    contributors = group_row.setdefault('contributors', {})
    row = contributors.setdefault(uid, {'name': u.get('name') or uid, 'points': 0, 'items': {}})
    row['name'] = u.get('name') or row.get('name') or uid
    row['points'] = int(row.get('points', 0) or 0) + points
    items = row.setdefault('items', {})
    for name, amount in display_adds.items():
        items[name] = int(items.get(name, 0) or 0) + int(amount)
    _stat(u, 'logistics_contribution_points', points)
    _gain_skill(u, 'logistics')
    u['updated_at'] = beijing_iso()
    done, _, _, _ = _logistics_progress(order, subgroup)
    submitted_text = '、'.join(f'{name}×{amount}' for name, amount in display_adds.items())
    if done:
        rewards = _logistics_reward(data, order, subgroup)
        reward_text = '、'.join(rewards[:8]) + ('……' if len(rewards) > 8 else '')
        return f'后勤提交成功：{submitted_text}，贡献 {points}。\n{subgroup} 分团后勤订单已完成！玩家奖励已发放：{reward_text}'[:1200]
    return f'后勤提交成功：{submitted_text}，贡献 {points}。\n' + _logistics_status(order, subgroup)


DEX_PAGE_SIZE = 30
DEX_IMAGE_CANVAS_HEIGHT = 1400


def _dex_page_from_text(text: str) -> int:
    raw = str(text or '').strip()
    m = re.search(r'(?:第\s*)?(\d{1,3})\s*页?', raw)
    if not m:
        return 1
    return max(1, int(m.group(1)))


def _dex_template_rows(u: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for kind, names in _dex_names_by_kind(u).items():
        if not names:
            continue
        for name in names:
            rows.append({
                'section': kind,
                'name': name,
                'meta': '已解锁',
                'price': '',
                'desc': f'{kind}图鉴收藏',
                'tag': kind,
                'owned': '',
                'icon': _asset_icon_path(name),
            })
    return rows


def _dex_text_fallback(u: dict[str, Any]) -> str:
    lines = ['【农场图鉴】']
    total = 0
    for kind, names in _dex_names_by_kind(u).items():
        total += len(names)
        if not names and kind not in DEX_DISPLAY_KINDS:
            continue
        suffix = '、'.join(names[:20]) if names else '未解锁'
        if len(names) > 20:
            suffix += f'……另{len(names) - 20}项'
        lines.append(f'{kind}｜{len(names)}：' + suffix)
    lines.append(f'合计：{total}')
    return '\n'.join(lines)[:1200]


def _dex_reply(u: dict[str, Any], text: str = '') -> str:
    all_rows = _dex_template_rows(u)
    total = len(all_rows)
    if not all_rows:
        return _dex_text_fallback(u)
    page_count = max(1, (total + DEX_PAGE_SIZE - 1) // DEX_PAGE_SIZE)
    requested_page = _dex_page_from_text(text)
    if requested_page > 1:
        page_numbers = [min(requested_page, page_count)]
    else:
        page_numbers = list(range(1, page_count + 1))
    media_lines: list[str] = []
    try:
        for page in page_numbers:
            start = (page - 1) * DEX_PAGE_SIZE
            rows = all_rows[start:start + DEX_PAGE_SIZE]
            footer = '一次性已发送全部图鉴页' if page_count > 1 and requested_page <= 1 else (f'换页：农场图鉴 {page + 1}页' if page < page_count else '已到最后一页｜换页：农场图鉴 1页')
            media_path = render_farm_inventory_template(
                '农场图鉴',
                rows,
                subtitle=f'已解锁 {total} 项｜第 {page}/{page_count} 页｜每页 3×10',
                footer=footer,
                columns=3,
                min_canvas_height=DEX_IMAGE_CANVAS_HEIGHT,
            )
            if media_path:
                media_lines.append(f'MEDIA:{media_path}')
    except Exception:
        media_lines = []
    if media_lines and len(media_lines) == len(page_numbers):
        return '\n'.join(media_lines)
    return _dex_text_fallback(u)


def _amount_from_text(text: str, prefixes: tuple[str, ...], default: int = 1) -> int:
    raw = str(text or '').strip()
    for prefix in prefixes:
        if raw.startswith(prefix):
            raw = raw.replace(prefix, '', 1).strip()
            break
    m = re.search(r'\d+', raw)
    return int(m.group(0)) if m else int(default)


def _recharge(uid: str, u: dict[str, Any], text: str) -> str:
    merit = _amount_from_text(text, RECHARGE_PREFIXES, 1)
    if merit <= 0:
        return f'格式：农场币充值 <功勋数>，1 功勋 = {RECHARGE_FARM_COIN_PER_MERIT} 农场币。'
    try:
        wallet, _ = fund_receive_user(uid, merit, f'铁血农场币充值 {merit}', operator_user_id=uid, tx_type='farm_coin_recharge')
    except EconomyError as exc:
        if 'insufficient' in str(exc).lower() or '不足' in str(exc):
            return append_merit_balance_hint(f'功勋不足喵。充值 {merit} 功勋可获得 {merit * RECHARGE_FARM_COIN_PER_MERIT} 农场币。')
        return '军团基金入账失败，充值暂未执行喵。'
    coins = merit * RECHARGE_FARM_COIN_PER_MERIT
    _add_farm_coins(u, coins, count_as_earned=False)
    u['updated_at'] = beijing_iso()
    return f'充值成功：消耗 {merit} 功勋，获得 {coins} 农场币。当前农场币 {_farm_coin_balance(u)}，剩余功勋 {int(wallet.get("available", 0) or 0)}。'


def _withdraw(uid: str, u: dict[str, Any], text: str) -> str:
    merit = _amount_from_text(text, WITHDRAW_PREFIXES, 1)
    if merit <= 0:
        return f'格式：农场币提现 <功勋数>；每日最多提现 {DAILY_WITHDRAW_MERIT_CAP} 功勋。'
    left = _daily_withdraw_left(u)
    if left <= 0:
        return f'今日提现额度已用完喵，每日最多 {DAILY_WITHDRAW_MERIT_CAP} 功勋。'
    merit = min(merit, left)
    cost = merit * WITHDRAW_FARM_COIN_PER_MERIT
    if _farm_coin_balance(u) < cost:
        return f'农场币不足喵。提现 {merit} 功勋需要 {cost} 农场币，你现在有 {_farm_coin_balance(u)}。'
    try:
        wallet, _ = fund_grant_user(uid, merit, f'铁血农场币提现 {merit}', operator_user_id='ironblood_farm', tx_type='farm_coin_withdraw')
    except EconomyError as exc:
        if '军团基金余额不足' in str(exc):
            return '军团基金余额不足，提现暂未执行喵。'
        return '功勋发放失败，提现暂未执行喵。'
    _spend_farm_coins(u, cost)
    daily = u.setdefault('withdraw_daily', {})
    if daily.get('date') != _today():
        daily.clear(); daily['date'] = _today(); daily['withdrawn_merit'] = 0
    daily['withdrawn_merit'] = int(daily.get('withdrawn_merit', 0) or 0) + merit
    _stat(u, 'merit_withdrawn', merit)
    u['updated_at'] = beijing_iso()
    return f'提现成功：消耗 {cost} 农场币，获得 {merit} 功勋。今日剩余可提现 {_daily_withdraw_left(u)} 功勋，当前农场币 {_farm_coin_balance(u)}，功勋余额 {int(wallet.get("available", 0) or 0)}。'


ENERGY_DRINK_DAILY_USE_LIMIT = 10


FARM_USABLE_ITEMS = {
    '补给箱': ('supply_crate', '开启后获得基础种子或普通鱼饵，小概率获得高级种子、加工品或高级鱼饵'),
    '普通鱼饵': ('bait_ready', '接下来 10 次钓鱼小幅提高稳定性'),
    '高级鱼饵': ('bait_ready', '接下来 10 次钓鱼稀有率提升'),
    '夜光鱼饵': ('bait_ready', '接下来 10 次钓鱼深水区鱼王感提升'),
    '军需鱼饵': ('bait_ready', '接下来 10 次钓鱼废弃码头大鱼/补给感提升'),
    '丰收肥料': ('fertilizer_ready', '下次收获只提升稀有率'),
    '温室券': ('greenhouse_ready', '下次播种立即成熟'),
    '自动照料卡': ('auto_care_ready', '今日前 3 次种田不消耗行动力'),
    '活力饮料': ('energy_drink', '恢复 1 点行动力'),
    '幸运水桶': ('lucky_bucket', '今日钓鱼垃圾率下降'),
}


def usable_item_names() -> set[str]:
    return set(FARM_USABLE_ITEMS)


def use_global_item(user_id: str, name: str, display_name: str = '') -> str | None:
    uid = str(user_id or '').strip()
    item_name = SHOP_ALIASES.get(str(name or '').strip(), str(name or '').strip())
    if not uid or item_name not in FARM_USABLE_ITEMS:
        return None
    buff_key, desc = FARM_USABLE_ITEMS[item_name]
    with _StateLock():
        try:
            data = _load()
        except FarmStateError as exc:
            return str(exc)
        users = data.get('users', {}) if isinstance(data.get('users'), dict) else {}
        if not isinstance(users.get(uid), dict):
            return '你还没有农场喵。先发送“我的农场”开垦后再使用农场道具。'
        u = _user(data, uid, display_name or uid)
        buffs = u.setdefault('buffs', {})
        if item_name == '补给箱':
            reward_name, reward_count, reward_label = _supply_crate_reward()
            try:
                warehouse_apply_changes(
                    uid,
                    removes={_farm_item_id('补给箱'): 1},
                    adds={_farm_item_id(reward_name): reward_count},
                    reason='use_supply_crate',
                    source='use_supply_crate',
                )
            except WarehouseError:
                return '资产里没有 补给箱 喵。钓鱼时偶尔能捞到补给箱。'
            if reward_name in PROCESSED_PRODUCTS:
                _dex(u, '加工品', reward_name)
            _stat(u, 'supply_crates_opened')
            u['updated_at'] = beijing_iso()
            _save(data)
            return f'已开启补给箱：获得{reward_label} {reward_name}×{reward_count}。'
        if item_name == '活力饮料':
            _refresh_daily_and_recover_energy(u)
            today = _today()
            if buffs.get('energy_drink_date') != today:
                buffs['energy_drink_date'] = today
                buffs['energy_drink_uses'] = 0
            used_today = int(buffs.get('energy_drink_uses', 0) or 0)
            if used_today >= ENERGY_DRINK_DAILY_USE_LIMIT:
                return f'活力饮料今天已经使用 {ENERGY_DRINK_DAILY_USE_LIMIT} 次了喵，明天再喝。'
            if int(u.get('energy', 0) or 0) >= DAILY_ENERGY:
                return '行动力已经满了喵，先不用喝活力饮料。'
            try:
                warehouse_apply_changes(uid, removes={_farm_item_id(item_name): 1}, reason='use_global_farm_item')
            except WarehouseError:
                return f'资产里没有 {item_name} 喵。农业道具看“农场商店”，渔业道具看“农场渔具”。'
            buffs['energy_drink_uses'] = used_today + 1
            u['energy'] = min(DAILY_ENERGY, int(u.get('energy', 0) or 0) + 1)
            if int(u.get('energy', 0) or 0) >= DAILY_ENERGY:
                u['energy_updated_at'] = beijing_now().isoformat(timespec='seconds')
            u['updated_at'] = beijing_iso()
            _save(data)
            return f'已使用活力饮料：行动力 +1，当前 {int(u.get("energy", 0))}/{DAILY_ENERGY}。'
        if item_name == '幸运水桶' and buffs.get(buff_key) == _today():
            return '幸运水桶今天已经生效了喵。'
        if item_name == '自动照料卡':
            if buffs.get('auto_care_date') == _today() and int(buffs.get('auto_care_uses_left', 0) or 0) > 0:
                return f'自动照料卡今天已经生效了喵，剩余 {int(buffs.get("auto_care_uses_left", 0) or 0)} 次免费种田。'
            if buffs.get('auto_care_used') == _today():
                return '自动照料卡今天已经触发过了喵，明天再用。'
        if item_name in FISHING_BAITS and buffs.get(buff_key):
            active_bait, uses_left = _active_fishing_bait(u)
            return f'{active_bait or buffs.get(buff_key)} 正在生效中，剩余 {uses_left}/{FISHING_BAIT_EFFECT_USES} 次，用完后再继续使用。'
        if item_name not in FISHING_BAITS and item_name != '幸运水桶' and item_name != '自动照料卡' and buffs.get(buff_key):
            return f'{item_name} 已经准备好了喵，先触发这次效果再继续使用。'
        try:
            warehouse_apply_changes(uid, removes={_farm_item_id(item_name): 1}, reason='use_global_farm_item')
        except WarehouseError:
            return f'资产里没有 {item_name} 喵。农业道具看“农场商店”，渔业道具看“农场渔具”。'
        if item_name == '自动照料卡':
            buffs['auto_care_ready'] = True
            buffs['auto_care_date'] = _today()
            buffs['auto_care_uses_left'] = 3
            buffs.pop('auto_care_used', None)
        elif item_name in FISHING_BAITS:
            _activate_fishing_bait(u, item_name)
        else:
            u.setdefault('buffs', {})[buff_key] = _today() if item_name == '幸运水桶' else True
        u['updated_at'] = beijing_iso()
        _save(data)
    return f'已使用 {item_name}：{desc}。'


def asset_snapshot(user_id: str) -> dict[str, int] | None:
    """Return farm currency info for the unified asset page.

    This is read-only and intentionally does not create a farm account.
    """
    uid = str(user_id or '').strip()
    if not uid:
        return None
    try:
        with _StateLock():
            data = _load()
            users = data.get('users', {}) if isinstance(data.get('users'), dict) else {}
            row = users.get(uid)
            if not isinstance(row, dict):
                return None
            coins = _farm_coin_balance(row)
            return {'farm_coins': coins, 'withdraw_left': _daily_withdraw_left(row)}
    except Exception:
        return None


def _fishing_contest(data: dict[str, Any]) -> str:
    users = data.get('users', {}) if isinstance(data.get('users'), dict) else {}
    today = _today()
    rows = []
    for uid, u in users.items():
        if not isinstance(u, dict):
            continue
        daily = u.get('fishing_daily') if isinstance(u.get('fishing_daily'), dict) else {}
        if daily.get('date') != today:
            continue
        rows.append({
            'name': u.get('name') or uid,
            'max': int(daily.get('max_size_cm', 0) or 0),
            'max_name': str(daily.get('max_name') or ''),
            'total': int(daily.get('total_size_cm', 0) or 0),
            'kings': int(daily.get('fish_kings', 0) or 0),
            'junk': int(daily.get('junk_count', 0) or 0),
        })
    def lines_for(key: str, suffix: str = '') -> list[str]:
        out = sorted(rows, key=lambda r: r[key], reverse=True)[:5]
        if not out:
            return ['暂无，今天还没人上称。']
        result = []
        for i, r in enumerate(out, start=1):
            detail = f'｜{r["max_name"]}' if key == 'max' and r.get('max_name') else ''
            result.append(f'{i}. {r["name"]}（{r[key]}{suffix}{detail}）')
        return result
    lines = ['【铁血农场｜今日钓鱼大赛】', '最大单鱼：']
    lines.extend(lines_for('max', 'cm'))
    lines.append('总渔获尺寸：')
    lines.extend(lines_for('total', 'cm'))
    lines.append('鱼王数量：')
    lines.extend(lines_for('kings'))
    lines.append('垃圾王：')
    lines.extend(lines_for('junk'))
    return '\n'.join(lines)[:1200]


FARM_RANK_COLUMNS = (
    ('农场币收益榜', 'coins', '农场币'),
    ('后勤贡献榜', 'logistics', '贡献'),
    ('图鉴榜', 'dex', '项'),
    ('传说鱼榜', 'legend', '条'),
    ('最大单鱼榜(cm)', 'maxfish', 'cm'),
    ('鱼王数量榜', 'fishkings', '条'),
)


def _rank_rows(data: dict[str, Any]) -> list[dict[str, Any]]:
    users = data.get('users', {}) if isinstance(data.get('users'), dict) else {}
    rows = []
    for uid, u in users.items():
        if not isinstance(u, dict):
            continue
        dex_count = _dex_total(u)
        stats = u.get('stats', {}) if isinstance(u.get('stats'), dict) else {}
        rows.append({'name': u.get('name') or uid, 'coins': int(stats.get('farm_coins_earned', 0) or 0), 'dex': dex_count, 'legend': int(stats.get('legendary_fish', 0) or 0), 'logistics': int(stats.get('logistics_contribution_points', 0) or 0), 'maxfish': int(stats.get('max_fish_size_cm', 0) or 0), 'fishkings': int(stats.get('fish_kings', 0) or 0)})
    return rows


def _rank_text_fallback(data: dict[str, Any]) -> str:
    rows = _rank_rows(data)
    def top_lines(key: str) -> list[str]:
        out = sorted(rows, key=lambda r: r[key], reverse=True)[:5]
        return [f'{i+1}. {r["name"]}（{r[key]}）' for i, r in enumerate(out)] or ['暂无']
    lines = ['【农场排行】']
    for title, key, _unit in FARM_RANK_COLUMNS:
        lines.append(f'{title}：')
        lines.extend(top_lines(key))
    return '\n'.join(lines)[:1200]


def _rank_template_rows(data: dict[str, Any]) -> list[dict[str, Any]]:
    source = _rank_rows(data)
    rows: list[dict[str, Any]] = []
    for title, key, unit in FARM_RANK_COLUMNS:
        top = sorted(source, key=lambda r: r[key], reverse=True)[:5]
        if not top:
            rows.append({'section': title, 'name': '暂无', 'meta': '暂无玩家数据', 'price': '', 'desc': '继续种田、钓鱼和提交委托即可上榜', 'tag': '排行', 'owned': '', 'icon': ''})
            continue
        for idx, row in enumerate(top, start=1):
            value = int(row.get(key, 0) or 0)
            rows.append({
                'section': title,
                'name': f'{idx}. {row["name"]}',
                'meta': f'{value} {unit}',
                'price': '',
                'desc': title,
                'tag': '排行',
                'owned': '',
                'icon': '',
            })
    return rows


def _rank(data: dict[str, Any]) -> str:
    rows = _rank_template_rows(data)
    try:
        media_path = render_farm_inventory_template(
            '农场排行',
            rows,
            subtitle='每个栏目显示前五玩家',
            footer='排行口径不变：收益 / 后勤 / 图鉴 / 传说鱼 / 最大单鱼 / 鱼王数量',
            columns=2,
        )
    except Exception:
        media_path = ''
    return f'MEDIA:{media_path}' if media_path else _rank_text_fallback(data)


def try_handle(content: str, context: dict[str, Any] | None = None) -> dict[str, Any] | None:
    ctx = context or {}
    text = _strip_bot_at(str(content or '').strip(), ctx)
    uid = str(ctx.get('user_id') or '').strip()
    if not uid:
        return None
    if text in HELP_COMMANDS:
        return {'handled': True, 'reply': _help(), 'action': 'farm_help'}
    commandish = (
        text in STATUS_COMMANDS | OTHER_STATUS_COMMANDS | FARM_COMMANDS | HARVEST_COMMANDS | CROP_REMINDER_COMMANDS | CARE_COMMANDS | CARE_BOTH_COMMANDS | BUY_FIELD_COMMANDS | FISH_COMMANDS | FISHING_SPOT_COMMANDS | FISHING_CONTEST_COMMANDS | SHOP_COMMANDS | CROP_SHOP_COMMANDS | FISHING_SHOP_COMMANDS | FURNITURE_COMMANDS | BUILDING_COMMANDS | SPECIALIZATION_COMMANDS | NPC_COMMANDS | NPC_STATUS_COMMANDS | NPC_VISIT_COMMANDS | NPC_WEEKLY_COMMANDS | NPC_SUBMIT_COMMANDS | NPC_DROP_COMMANDS | PROCESS_COMMANDS | DISASTER_COMMANDS | HOUSE_COMMANDS | SELL_COMMANDS | STEAL_COMMANDS | ORDER_COMMANDS | LOGISTICS_COMMANDS | DEX_COMMANDS | RANK_COMMANDS | TV_COMMANDS | TERRAIN_COMMANDS | TERRAIN_SELECTION_COMMANDS
        or text.startswith(FISH_CHUM_PREFIXES)
        or text.startswith(NPC_ACCEPT_PREFIXES)
        or text.startswith(SELL_PREFIXES)
        or text.startswith(BUILDING_UPGRADE_PREFIXES)
        or text.startswith(SPECIALIZATION_PREFIXES)
        or text.startswith(HOUSE_EXPAND_PREFIXES)
        or text.startswith(PROCESS_PREFIXES)
        or text.startswith(LOGISTICS_SUBMIT_PREFIXES)
        or text.startswith(RECHARGE_PREFIXES)
        or text.startswith(WITHDRAW_PREFIXES)
        or text.startswith('农场图鉴')
        or text.startswith(TERRAIN_PREFIXES)
        or text.startswith(TERRAIN_BUILDING_PREFIXES)
        or text.startswith(tuple(TERRAIN_SELECTION_COMMANDS))
        or re.match(r'^(他的农场|她的农场|ta的农场|TA的农场|对方农场)\s*\S+', text)
        or TV_COMMAND_PATTERN.match(text)
        or re.match(r'^(农场种田|农场种植|种田|种植)\s*\S+', text)
        or re.match(r'^(农场钓鱼|钓鱼)\s+\S+', text)
        or _is_care_command(text)
        or re.match(r'^(偷菜|农场偷菜)\s*\S+', text)
        or _looks_like_farm_shop_purchase(text)
        or text.startswith(NPC_ENCOUNTER_PREFIX)
    )
    if not commandish:
        return None
    if str(ctx.get('scene') or '') == 'group' and not is_feature_enabled(str(ctx.get('group_id') or ''), 'ironblood_farm'):
        return {'handled': True, 'reply': '铁血农场暂未在本群开启喵。', 'action': 'ironblood_farm_disabled'}
    if text.startswith(RECHARGE_PREFIXES + WITHDRAW_PREFIXES):
        enabled = ctx.get('_farm_economy_enabled')
        if enabled is not True:
            reply = '经济服务暂不可用，请稍后再试喵。' if enabled is None and '_farm_economy_enabled' in ctx else '此处未开启经济插件，无法进行功勋兑换喵。'
            return {'handled': True, 'reply': reply}
    name = _display_name(ctx, uid)
    with _StateLock():
        try:
            data = _load()
        except FarmStateError as exc:
            return {'handled': True, 'reply': str(exc), 'action': 'ironblood_farm_state_error'}
        if text in OTHER_STATUS_COMMANDS or re.match(r'^(他的农场|她的农场|ta的农场|TA的农场|对方农场)\s*\S+', text):
            reply = _other_status(data, ctx, text)
        else:
            users = data.setdefault('users', {})
            existing = users.get(uid) if isinstance(users.get(uid), dict) else None
            initialized = bool(existing and (existing.get('farm_initialized') or 'farm_initialized' not in existing))
            if not initialized:
                selection_arg = ''
                for prefix in TERRAIN_SELECTION_COMMANDS:
                    if text.startswith(prefix):
                        selection_arg = text[len(prefix):].strip()
                        break
                selected_key = TERRAIN_ALIASES.get(selection_arg)
                if selected_key:
                    u = _user(data, uid, name, initialize=True)
                    u['terrain'] = selected_key
                    u['terrain_free_changes'] = NEW_USER_FREE_TERRAIN_CHANGES
                    u['updated_at'] = beijing_iso()
                    reply = _farm_scene_hud_reply(
                        uid,
                        u,
                        [f'已选择：{TERRAIN_LABELS[selected_key]}'],
                        center_dialogue_panel=_newbie_farm_tutorial_panel(),
                    )
                else:
                    if existing:
                        existing['name'] = name or existing.get('name') or uid
                        users[uid] = existing
                    reply = _farm_selection_reply()
            else:
                u = _user(data, uid, name)
                if text in STATUS_COMMANDS:
                    reply = _status(uid, u)
                elif text in TERRAIN_COMMANDS or text.startswith(TERRAIN_PREFIXES) or text.startswith(TERRAIN_BUILDING_PREFIXES):
                    reply = _terrain_reply(u, text)
                elif text in TV_COMMANDS or TV_COMMAND_PATTERN.match(text):
                    reply = _farm_tv()
                elif text in FARM_COMMANDS or re.match(r'^(农场种田|农场种植|种田|种植)\s*\S+', text):
                    reply = _farm(uid, u, text)
                    reply += _maybe_trigger_npc_encounter(u, 'farm')
                elif text in HARVEST_COMMANDS:
                    reply = _harvest(uid, u)
                elif text in CROP_REMINDER_COMMANDS:
                    reply = _set_crop_reminder(uid, u, ctx)
                elif _is_care_command(text):
                    reply = _care_crop(uid, u, data, ctx, text)
                elif text in STEAL_COMMANDS or re.match(r'^(偷菜|农场偷菜)\s*\S+', text):
                    reply = _steal_crop(uid, u, data, ctx, text)
                elif text in BUY_FIELD_COMMANDS:
                    reply = _buy_field(uid, u)
                elif text.startswith(FISH_CHUM_PREFIXES):
                    reply = _chum_fishing(uid, u, text)
                elif text in FISH_COMMANDS or re.match(r'^(农场钓鱼|钓鱼)\s+\S+', text):
                    reply = _fish(uid, u, text, data)
                    reply += _maybe_trigger_npc_encounter(u, 'fish')
                elif text in FISHING_SPOT_COMMANDS:
                    reply = _fishing_spots_reply(u)
                elif text in FISHING_CONTEST_COMMANDS:
                    reply = _fishing_contest(data)
                elif text in SHOP_COMMANDS:
                    reply = _shop(u)
                elif text in CROP_SHOP_COMMANDS:
                    reply = _crop_shop(u)
                elif text in FISHING_SHOP_COMMANDS:
                    reply = _fishing_shop(u)
                elif text in FURNITURE_COMMANDS:
                    reply = _furniture_shop()
                elif text in BUILDING_COMMANDS:
                    reply = _buildings_reply(u)
                elif text.startswith(BUILDING_UPGRADE_PREFIXES):
                    reply = _upgrade_building(u, text)
                elif text in SPECIALIZATION_COMMANDS:
                    reply = _specialization_reply(u)
                elif text.startswith(SPECIALIZATION_PREFIXES):
                    reply = _choose_specialization(u, text)
                elif text in PROCESS_COMMANDS or text.startswith(PROCESS_PREFIXES):
                    reply = _process_reply(uid, u, text)
                elif text in NPC_STATUS_COMMANDS:
                    reply = _npc_status(u)
                elif text in NPC_VISIT_COMMANDS:
                    reply = _npc_visit_reply(uid, u, text)
                elif text in NPC_WEEKLY_COMMANDS:
                    reply = _npc_weekly_story_reply(u)
                elif text.startswith(NPC_ENCOUNTER_PREFIX):
                    reply = _resolve_npc_encounter(uid, u, text)
                elif text in NPC_COMMANDS or text in NPC_SUBMIT_COMMANDS or text in NPC_DROP_COMMANDS or text.startswith(NPC_ACCEPT_PREFIXES):
                    reply = _npc_commission(uid, u, source_command=text)
                elif text in DISASTER_COMMANDS:
                    reply = _disaster_reply(uid, u, text)
                elif text in HOUSE_COMMANDS:
                    reply = _house_reply(u)
                elif text.startswith(HOUSE_EXPAND_PREFIXES):
                    reply = _upgrade_building(u, '升级建筑 农场小屋')
                elif _looks_like_farm_shop_purchase(text):
                    reply = _buy(uid, u, text)
                elif text in SELL_COMMANDS or text.startswith(SELL_PREFIXES):
                    reply = _sell(uid, u, text)
                elif text in ORDER_COMMANDS or text.startswith('接订单 ') or text.startswith('接委托 ') or text.startswith('放弃订单') or text.startswith('放弃委托'):
                    reply = _npc_commission(uid, u, source_command=text)
                elif text in LOGISTICS_COMMANDS:
                    reply = _logistics_status(_logistics_order(data, _logistics_scope(ctx)), _bound_subgroup(uid, ctx))
                elif text.startswith(LOGISTICS_SUBMIT_PREFIXES):
                    reply = _logistics_submit(uid, u, data, ctx, text)
                elif text.startswith(RECHARGE_PREFIXES):
                    reply = _recharge(uid, u, text)
                elif text.startswith(WITHDRAW_PREFIXES):
                    reply = _withdraw(uid, u, text)
                elif text in DEX_COMMANDS or text.startswith('农场图鉴'):
                    reply = _dex_reply(u, text)
                elif text in RANK_COMMANDS:
                    reply = _rank(data)
                else:
                    return None
        _save(data)
    return {'handled': True, 'reply': reply, 'action': 'ironblood_farm'}
