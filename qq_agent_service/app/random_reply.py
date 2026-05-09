from __future__ import annotations

import json
import random
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from qq_agent_service.app.acl import is_leader_or_above
from qq_agent_service.app.config_service import get_feature_config
from qq_agent_service.app.group_registry import is_feature_enabled
from qq_agent_service.app.model_backend import generate_reply as generate_model_reply

SERVICE_ROOT = Path(__file__).resolve().parents[1]
STATE_DIR = SERVICE_ROOT / 'state' / 'random_reply'
COOLDOWNS_PATH = STATE_DIR / 'cooldowns.json'
HOURLY_COUNTS_PATH = STATE_DIR / 'hourly_counts.json'
EVENTS_PATH = STATE_DIR / 'events.jsonl'
LOG_PATH = SERVICE_ROOT / 'logs/qqagent.log'
CONFIG_PATH = SERVICE_ROOT / 'config' / 'config.yaml'

SKIP_COMMAND_PREFIXES = (
    '绑定', '查战绩', '查询战绩', '对比', '生成周报', '生成本周汇报', '检查群名片', '预览群名片', '执行群名片',
    '取消组队', '取消匹配', '查看组队匹配状态', '清空组队匹配状态', '查我的群等级', '我的群等级', '群等级额度', '每日对话次数规则', '查群等级',
)
RISK_WORDS = ('傻逼', '滚', '死', '打架', '开盒', '人肉', '爆照', '自杀', '炸')
DANGEROUS_TOKENS = ('../', '.env', 'token', 'auth-profile', '/home/', 'C:\\')


def _log(event_type: str, payload: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def _ensure_state() -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return default


def _save_json(path: Path, data: Any) -> None:
    _ensure_state()
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def _append_event(entry: dict[str, Any]) -> None:
    _ensure_state()
    with EVENTS_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps(entry, ensure_ascii=False) + '\n')


def _cfg() -> dict[str, Any]:
    rr = get_feature_config('random_reply')
    return rr if isinstance(rr, dict) else {}


def _now() -> float:
    return time.time()


def _hour_bucket(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime('%Y%m%d%H')


def _normalize_text(text: str) -> str:
    return re.sub(r'\s+', ' ', str(text or '').strip().lower())


def _is_emoji_only(text: str) -> bool:
    value = str(text or '').strip()
    if not value:
        return True
    return not bool(re.search(r'[\u4e00-\u9fffA-Za-z0-9]', value))


def _is_command_like(text: str) -> bool:
    value = str(text or '').strip()
    return any(value.startswith(p) for p in SKIP_COMMAND_PREFIXES)


def _is_sensitive(text: str) -> bool:
    value = _normalize_text(text)
    return any(x in value for x in RISK_WORDS) or any(x.lower() in value for x in DANGEROUS_TOKENS)


def _effective_probability(group_id: str) -> float:
    cfg = _cfg()
    gp = cfg.get('group_probabilities', {}) if isinstance(cfg.get('group_probabilities'), dict) else {}
    p = gp.get(str(group_id), cfg.get('default_probability', 0.02))
    try:
        p = float(p)
    except Exception:
        p = 0.02
    p = max(0.0, min(float(cfg.get('max_probability', 0.10) or 0.10), p))
    return p


def _group_allowed(group_id: str) -> bool:
    cfg = _cfg()
    if not bool(cfg.get('enabled', False)):
        return False
    return is_feature_enabled(group_id, 'random_reply')


def _is_rate_limited(group_id: str, user_id: str) -> tuple[bool, str]:
    cfg = _cfg()
    now = _now()
    cooldowns = _load_json(COOLDOWNS_PATH, {})
    if not isinstance(cooldowns, dict):
        cooldowns = {}
    group_last = float((cooldowns.get('group_last_reply_ts') or {}).get(group_id, 0) or 0)
    user_last = float((cooldowns.get('user_last_reply_ts') or {}).get(user_id, 0) or 0)
    if now - group_last < float(cfg.get('group_cooldown_seconds', 180) or 180):
        return True, 'group_cooldown'
    if now - user_last < float(cfg.get('user_cooldown_seconds', 300) or 300):
        return True, 'user_cooldown'
    counts = _load_json(HOURLY_COUNTS_PATH, {})
    if not isinstance(counts, dict):
        counts = {}
    hour = _hour_bucket(now)
    item = (counts.get(group_id) or {}) if isinstance(counts.get(group_id), dict) else {}
    if str(item.get('hour') or '') != hour:
        return False, ''
    if int(item.get('count', 0) or 0) >= int(cfg.get('max_replies_per_hour_per_group', 10) or 10):
        return True, 'hourly_limit'
    return False, ''


def _recent_duplicate(group_id: str, content: str) -> bool:
    norm = _normalize_text(content)
    if not EVENTS_PATH.exists():
        return False
    now = _now()
    try:
        lines = EVENTS_PATH.read_text(encoding='utf-8', errors='ignore').splitlines()[-200:]
    except Exception:
        return False
    for ln in reversed(lines):
        try:
            o = json.loads(ln)
        except Exception:
            continue
        if str(o.get('group_id') or '') != group_id:
            continue
        if not o.get('triggered', False):
            continue
        ts = float(o.get('ts', 0) or 0)
        if now - ts > 900:
            break
        prev = _normalize_text(str(o.get('content_preview') or ''))
        if prev and prev == norm:
            return True
    return False


def _mark_sent(group_id: str, user_id: str) -> None:
    now = _now()
    cooldowns = _load_json(COOLDOWNS_PATH, {})
    if not isinstance(cooldowns, dict):
        cooldowns = {}
    gl = cooldowns.get('group_last_reply_ts') if isinstance(cooldowns.get('group_last_reply_ts'), dict) else {}
    ul = cooldowns.get('user_last_reply_ts') if isinstance(cooldowns.get('user_last_reply_ts'), dict) else {}
    gl[group_id] = now
    ul[user_id] = now
    cooldowns['group_last_reply_ts'] = gl
    cooldowns['user_last_reply_ts'] = ul
    _save_json(COOLDOWNS_PATH, cooldowns)

    counts = _load_json(HOURLY_COUNTS_PATH, {})
    if not isinstance(counts, dict):
        counts = {}
    hour = _hour_bucket(now)
    item = counts.get(group_id) if isinstance(counts.get(group_id), dict) else {'hour': hour, 'count': 0}
    if str(item.get('hour') or '') != hour:
        item = {'hour': hour, 'count': 0}
    item['count'] = int(item.get('count', 0) or 0) + 1
    counts[group_id] = item
    _save_json(HOURLY_COUNTS_PATH, counts)


def should_random_reply(group_id: str, user_id: str, content: str, context: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    cfg = _cfg()
    text = str(content or '').strip()
    info: dict[str, Any] = {'group_id': group_id, 'user_id': user_id, 'content_preview': text[:80], 'triggered': False, 'reason': ''}

    if not _group_allowed(group_id):
        info['reason'] = 'group_not_allowed'
        return False, info
    if cfg.get('only_non_at_messages', True) and bool(context.get('is_at_bot', False)):
        info['reason'] = 'is_at_message'
        return False, info
    if cfg.get('ignore_bot_messages', True) and str(user_id or '') == '2267236706':
        info['reason'] = 'self_message'
        return False, info
    if (context.get('media') or {}).get('images') or (context.get('media') or {}).get('audio') or (context.get('media') or {}).get('files'):
        info['reason'] = 'non_text_message'
        return False, info
    if len(text) < int(cfg.get('min_message_length', 2) or 2) or len(text) > int(cfg.get('max_message_length', 120) or 120):
        info['reason'] = 'length_filtered'
        return False, info
    if _is_emoji_only(text):
        info['reason'] = 'emoji_only'
        return False, info
    if _is_command_like(text):
        info['reason'] = 'command_like'
        return False, info
    if _is_sensitive(text):
        info['reason'] = 'sensitive_or_risky'
        return False, info
    limited, limit_reason = _is_rate_limited(group_id, user_id)
    if limited:
        info['reason'] = limit_reason
        return False, info
    if _recent_duplicate(group_id, text):
        info['reason'] = 'duplicate_content'
        return False, info

    p = _effective_probability(group_id)
    rv = random.random()
    info['probability'] = p
    info['random_value'] = rv
    if rv >= p:
        info['reason'] = 'probability_miss'
        return False, info

    info['triggered'] = True
    info['reason'] = 'triggered'
    return True, info


def maybe_random_reply(content: str, context: dict[str, Any]) -> tuple[str, list[dict]]:
    gid = str(context.get('group_id') or '').strip()
    uid = str(context.get('user_id') or '').strip()
    ok, info = should_random_reply(gid, uid, content, context)
    info['ts'] = _now()
    _append_event(info)
    if not ok:
        evt = 'random_reply_rate_limited' if str(info.get('reason')) in {'group_cooldown', 'user_cooldown', 'hourly_limit'} else 'random_reply_skipped'
        _log(evt, info)
        return '', [{'event_type': 'random_reply_checked', 'payload': info}, {'event_type': evt, 'payload': info}]

    _log('random_reply_triggered', info)
    payload = {
        'task_type': 'random_group_reply',
        'content': str(content or ''),
        'group_id': gid,
        'style_hint': '轻松、自然、短句',
        'random_reply_mode': True,
        'requires_web': False,
        'debug_backend': 'persistent',
        'raw_content': str(content or ''),
        'conversation_context': {'recent': [], 'summary': ''},
    }
    result = generate_model_reply(payload, timeout_seconds=20)
    reply = str((result or {}).get('reply') or '').strip()
    reply = reply.replace('\n', ' ').strip()
    if len(reply) > 40:
        reply = reply[:40]
    if (not reply) or reply in {'我想了一下但还没想好喵。', '我这边生成回复失败了喵，请稍后再试。', '我这条一时还没想好喵，稍后再试。'}:
        payload2 = dict(info)
        payload2['reply_chars'] = len(reply)
        _log('random_reply_empty', payload2)
        return '', [{'event_type': 'random_reply_checked', 'payload': info}, {'event_type': 'random_reply_empty', 'payload': payload2}]

    _mark_sent(gid, uid)
    payload2 = dict(info)
    payload2['reply_chars'] = len(reply)
    _log('random_reply_generated', payload2)
    _log('random_reply_sent', payload2)
    return reply, [
        {'event_type': 'random_reply_checked', 'payload': info},
        {'event_type': 'random_reply_triggered', 'payload': info},
        {'event_type': 'random_reply_generated', 'payload': payload2},
        {'event_type': 'random_reply_sent', 'payload': payload2},
    ]


def _parse_probability(text: str) -> float | None:
    m = re.search(r'设置随机回复概率\s*([0-9]+(?:\.[0-9]+)?)(%?)', str(text or ''))
    if not m:
        return None
    v = float(m.group(1))
    if m.group(2) == '%':
        v = v / 100.0
    return max(0.0, v)


def _group_probability(group_id: str) -> float:
    gp = _cfg().get('group_probabilities', {})
    if isinstance(gp, dict) and group_id in gp:
        try:
            return float(gp[group_id])
        except Exception:
            pass
    return _effective_probability(group_id)


def handle_admin_command(content: str, context: dict[str, Any]) -> dict[str, Any] | None:
    text = str(content or '').strip()
    gid = str(context.get('group_id') or '').strip()
    uid = str(context.get('user_id') or '').strip()
    if str(context.get('scene') or '') != 'group' or not gid:
        return None

    if text not in {'查看随机回复设置', '开启随机回复', '关闭随机回复', '清空随机回复冷却'} and ('设置随机回复概率' not in text):
        return None
    if not is_leader_or_above(uid):
        return {'handled': True, 'reply': '该设置仅限团长及以上使用喵。'}

    cfg = _cfg()
    max_p = float(cfg.get('max_probability', 0.10) or 0.10)
    conf = yaml.safe_load(CONFIG_PATH.read_text(encoding='utf-8')) or {}
    rr = conf.get('random_reply', {}) if isinstance(conf.get('random_reply'), dict) else {}
    gp = rr.get('group_probabilities', {}) if isinstance(rr.get('group_probabilities'), dict) else {}

    if text == '查看随机回复设置':
        enabled = _group_allowed(gid)
        p = _group_probability(gid)
        return {'handled': True, 'reply': f"随机回复设置：\n当前群开启：{'是' if enabled else '否'}\n当前概率：{p:.2%}\n群冷却：{int(cfg.get('group_cooldown_seconds',180) or 180)}秒\n每小时上限：{int(cfg.get('max_replies_per_hour_per_group',10) or 10)}条"}

    if text == '清空随机回复冷却':
        _save_json(COOLDOWNS_PATH, {'group_last_reply_ts': {}, 'user_last_reply_ts': {}})
        return {'handled': True, 'reply': '已清空随机回复冷却喵。'}

    if text in {'开启随机回复', '关闭随机回复'}:
        reg = (((conf.get('groups') or {}).get('registry') or {}).get(gid) or {})
        if isinstance(reg, dict):
            feats = reg.get('features') if isinstance(reg.get('features'), dict) else {}
            feats['random_reply'] = (text == '开启随机回复')
            reg['features'] = feats
            conf['groups']['registry'][gid] = reg
            CONFIG_PATH.write_text(yaml.safe_dump(conf, allow_unicode=True, sort_keys=False), encoding='utf-8')
            _log('random_reply_enabled_changed', {'group_id': gid, 'user_id': uid, 'enabled': feats['random_reply']})
            return {'handled': True, 'reply': f"已{'开启' if feats['random_reply'] else '关闭'}本群随机回复喵。"}
        return {'handled': True, 'reply': '未找到当前群配置，无法切换喵。'}

    p = _parse_probability(text)
    if p is None:
        return {'handled': True, 'reply': '概率格式不对喵，可用“设置随机回复概率 3%”或“设置随机回复概率 0.03”。'}
    if p > max_p:
        return {'handled': True, 'reply': f'超过上限了喵，当前最大允许 {max_p:.0%}。'}
    gp[gid] = p
    rr['group_probabilities'] = gp
    conf['random_reply'] = rr
    CONFIG_PATH.write_text(yaml.safe_dump(conf, allow_unicode=True, sort_keys=False), encoding='utf-8')
    _log('random_reply_probability_updated', {'group_id': gid, 'user_id': uid, 'probability': p})
    return {'handled': True, 'reply': f'已将本群随机回复概率设置为 {p:.2%} 喵。'}
