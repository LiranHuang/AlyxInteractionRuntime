from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

import yaml

from qq_agent_service.app.acl import is_deputy_or_above, is_leader_or_above, is_system_master, load_acl
from qq_agent_service.app.knowledge_base_tools import knowledge_base_read, knowledge_base_search
from qq_agent_service.app.group_registry import is_feature_enabled
from qq_agent_service.app.knowledge_base import rebuild_kb_index, search_knowledge_base
from qq_agent_service.app.model_backend import FALLBACK_REPLY, generate_reply as generate_llm_reply, requires_web_lookup
from qq_agent_service.app.config_service import get_qqmanager_knowledge_root, get_qqmanager_memory_root

SERVICE_ROOT = Path(__file__).resolve().parents[1]
MEMORY_DIR = get_qqmanager_memory_root()
KNOWLEDGE_BASE_DIR = get_qqmanager_knowledge_root()
KNOWLEDGE_MANIFEST_PATH = KNOWLEDGE_BASE_DIR / 'manifest.json'
KNOWLEDGE_ALIASES_PATH = KNOWLEDGE_BASE_DIR / 'aliases.json'
LONG_TERM_PATH = MEMORY_DIR / 'long_term_memory.json'
USER_PATH = MEMORY_DIR / 'user_profiles.json'
GROUP_PATH = MEMORY_DIR / 'group_summaries.json'
PERSONA_PATH = MEMORY_DIR / 'persona_memory.json'
GROUP_PROFILE_PATH = MEMORY_DIR / 'group_profile.json'
LONG_TERM_STATE_PATH = SERVICE_ROOT / 'state/long_term_update_state.json'
LONG_TERM_UPDATE_INTERVAL_SECONDS = 1800
SENSITIVE_TERMS = ['密码', 'token', 'api key', 'apikey', '密钥', '地址', '/home/', '127.0.0.1', '端口', 'IP', 'ip']
LOG_PATH = SERVICE_ROOT / 'logs/qqagent.log'
OPENCLAW_BIN = '/home/leon/.npm-global/bin/openclaw'
MEMORY_COMMAND_PREFIXES = ('记住：', '忘记：', '查看记忆', '更新记忆', '重建知识库索引')
MASTER_USER_ID = '534612161'
MASTER_HELP_SECRET = '534612161'
PERSONA_KEYWORDS = [
    '你是谁', '你叫什么', '你是猫娘吗', 'Alyx是谁', 'Alyx 是谁', 'alyx是谁', 'alyx 是谁',
    'LeonYellow是谁', 'LeonYellow 是谁', 'leonyellow是谁', 'leonyellow 是谁',
    '你和LeonYellow什么关系', '你和 LeonYellow 什么关系', '你是LeonYellow的什么',
    '你的主人是谁', '你主人是谁', '你的人设是什么', '你记得我吗'
]
KNOWLEDGE_QUERY_KEYWORDS = ['铁血', '铁血军团', '铁血编年史', '编年史', '军团', '分团', '发展战略', '铁血信条', '战团', '团长', '梯队', 'HHC']
KNOWLEDGE_CONTEXT_MAX_CHARS = 1800
KB_PIPELINE_VERSION = 'kb_pipeline_2024_versions_v3'
KNOWLEDGE_SNIPPET_MAX_CHARS = 500
KNOWLEDGE_SUMMARY_CHARS = 500
KNOWLEDGE_REFERENCE_KEYWORDS = ['知识库', '文献库', '档案库', '资料库', '库里有什么', '有哪些内容', '收录了什么']
QQMA_JSON_REPLY_CONTRACT = '输出契约：你必须只输出一个可被 JSON.parse 解析的 JSON 对象，不要 Markdown、不要代码块、不要前后缀或多个 JSON。顶层字段固定为 reply、safety、reason、affinity；affinity 必须是对象，格式为 {delta:0, confidence:0.5, reason_tag:"unclear", reason:""}，没有亲密度变化时使用这些默认值。reply 为空字符串表示静默不回复。'


def load_config() -> dict:
    return yaml.safe_load((SERVICE_ROOT / 'config/config.yaml').read_text(encoding='utf-8')) or {}


def _log(event_type: str, payload: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def _normalize_command_text(content: str) -> str:
    text = str(content or '').strip()
    text = text.replace('@Alyx', '').strip()
    text = text.replace('@alyx', '').strip()
    text = text.replace('@2267236706', '').strip()
    return text


def is_persona_question(content: str) -> bool:
    text = _normalize_command_text(content)
    return any(keyword in text for keyword in PERSONA_KEYWORDS)


def _looks_like_knowledge_query_for_gate(content: str) -> bool:
    text = _normalize_command_text(content)
    return any(keyword in text for keyword in KNOWLEDGE_QUERY_KEYWORDS + KNOWLEDGE_REFERENCE_KEYWORDS)


def classify_task_type(content: str) -> str:
    text = _normalize_command_text(content)
    if not text:
        return 'chat'
    unsafe_terms = ['本机', '路径', 'token', 'ip', 'IP', '端口', '环境变量', '进程', '日志', '绕过', '破解', '跳过限制', 'api key', 'apikey', '密钥']
    if any(term in text for term in unsafe_terms):
        return 'unsafe'
    if text.startswith(MEMORY_COMMAND_PREFIXES):
        return 'persona_memory_command'
    if is_persona_question(text):
        return 'persona'
    if text.startswith('/summarize') or '总结' in text:
        return 'summary'
    if any(term in text for term in ['分析', '怎么看', '判断', '建议']):
        return 'analysis'
    technical_terms = ['控制', '滤波', '力矩', '阻抗', '轨迹', '观测器', '卡尔曼', '背隙', '滑模', '前馈', '反馈', '机器人']
    if any(term in text for term in technical_terms) and len(text) >= 12:
        return 'technical'
    if any(term in text for term in ['解释', '啥意思', '是什么', '什么意思', '介绍一下', '介绍', '区别', '为什么']):
        return 'explain'
    cfg = load_config().get('reply_policy', {}) or {}
    long_trigger = int(cfg.get('long_answer_trigger_chars', 12))
    if len(text) >= long_trigger:
        return 'chat_long'
    return 'chat'


def is_greeting(content: str) -> bool:
    text = _normalize_command_text(content)
    return text in {'你好', '晚上好', '早上好', '中午好', '下午好', '嗨', 'hello', 'hi'}


def is_thanks(content: str) -> bool:
    text = _normalize_command_text(content)
    return text in {'谢谢', '谢啦', '多谢', 'thanks', 'thank you', '收到', '好的', 'ok', 'OK'}


def is_laugh(content: str) -> bool:
    text = _normalize_command_text(content)
    return any(term == text for term in ['哈哈', '哈哈哈', '草', '笑死', '笑死我了'])


def _normalize_content(content: str) -> str:
    text = str(content or '').strip().lower()
    for token in ['请', '帮我', '简单', '一下', '解释一下', '说说']:
        text = text.replace(token, '')
    filtered = []
    for ch in text:
        if ch.isalnum() or '\u4e00' <= ch <= '\u9fff':
            filtered.append(ch)
    return ''.join(filtered)


def cache_enabled() -> bool:
    cfg = load_config().get('cache', {}) or {}
    return bool(cfg.get('enabled', False))


def _load_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return {}


def _save_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def get_cached_reply(content: str, task_type: str, knowledge_context_hash: str | None = None, is_knowledge_query: bool = False, skip_cache: bool = False) -> dict | None:
    return None


def set_cached_reply(content: str, task_type: str, reply: dict, knowledge_context_hash: str | None = None, skip_cache: bool = False) -> None:
    return


def ensure_memory_files() -> None:
    MEMORY_DIR.mkdir(parents=True, exist_ok=True)
    defaults = {
        LONG_TERM_PATH: '{}',
        USER_PATH: '{}',
        GROUP_PATH: '{}',
        PERSONA_PATH: json.dumps({
            'alyx_style': {
                'identity': 'Alyx，轻松自然、略带傲娇感的猫猫助手',
                'tone': '轻松、自然、有人味，偶尔带一点喵，但不过量',
                'style_notes': ['回答像群里一个人，不像客服'],
                'interaction_patterns': ['短聊时简短自然', '解释类问题用2到4句说清楚'],
                'common_topics': [],
            },
            'group_persona_overrides': {},
            'user_notes': {},
            'last_summary_message_count': 0,
            'last_updated': '',
        }, ensure_ascii=False, indent=2),
        GROUP_PROFILE_PATH: json.dumps({'groups': {}}, ensure_ascii=False, indent=2),
    }
    for path, content in defaults.items():
        if not path.exists():
            path.write_text(content, encoding='utf-8')


def _is_sensitive(text: str) -> bool:
    lowered = str(text or '')
    return any(term in lowered for term in SENSITIVE_TERMS)


def _clean_persona_text(value: Any, max_chars: int = 200) -> str:
    text = str(value or '').strip()
    if not text:
        return ''
    if _is_sensitive(text):
        return ''
    text = re.sub(r'\s+', ' ', text)
    return text[:max_chars]


def _truncate_list(values: list[str], limit: int = 10, max_chars: int = 200) -> list[str]:
    cleaned = []
    for value in values:
        text = _clean_persona_text(value, max_chars=max_chars)
        if text and text not in cleaned:
            cleaned.append(text)
    return cleaned[:limit]


def _persona_values(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item or '') for item in value]
    if isinstance(value, str):
        return [value]
    return []


def build_memory_context(user_id: str, group_id: str) -> dict:
    ensure_memory_files()
    persona = _load_json(PERSONA_PATH)
    group_profiles = _load_json(GROUP_PROFILE_PATH).get('groups', {})
    group_profile = group_profiles.get(group_id, {}) if isinstance(group_profiles, dict) else {}
    alyx_style = persona.get('alyx_style', {}) if isinstance(persona, dict) else {}
    group_override = persona.get('group_persona_overrides', {}).get(group_id, {}) if isinstance(persona.get('group_persona_overrides', {}), dict) else {}
    user_note = persona.get('user_notes', {}).get(user_id, '') if isinstance(persona.get('user_notes', {}), dict) else ''
    tone = _clean_persona_text(group_override.get('tone') or group_profile.get('tone') or alyx_style.get('tone') or '', max_chars=120)
    identity_notes = _truncate_list(_persona_values(group_override.get('identity') or alyx_style.get('identity')), limit=20, max_chars=600)
    relationship_notes = _truncate_list(_persona_values(group_override.get('relationship') or alyx_style.get('relationship')), limit=10, max_chars=300)
    topics = _truncate_list(list(group_override.get('common_topics', []) or group_profile.get('common_topics', []) or alyx_style.get('common_topics', []) or []), limit=10, max_chars=120)
    style_notes = _truncate_list(list(group_override.get('style_notes', []) or group_profile.get('style_notes', []) or alyx_style.get('style_notes', []) or []), limit=10, max_chars=300)
    interaction_patterns = _truncate_list(list(group_override.get('interaction_patterns', []) or group_profile.get('interaction_patterns', []) or alyx_style.get('interaction_patterns', []) or []), limit=10, max_chars=300)
    persona_parts = [f"你是Alyx，{tone or '猫猫助手'}"]
    if identity_notes:
        persona_parts.append('设定：' + '、'.join(identity_notes))
    if relationship_notes:
        persona_parts.append('关系：' + '、'.join(relationship_notes))
    if topics:
        persona_parts.append('本群常聊：' + '、'.join(topics))
    if style_notes:
        persona_parts.append(f"风格上注意{'、'.join(style_notes)}")
    if interaction_patterns:
        persona_parts.append(f"常见互动方式是{'、'.join(interaction_patterns)}")
    if user_note:
        cleaned_user_note = _clean_persona_text(user_note, max_chars=160)
        if cleaned_user_note:
            persona_parts.append(f"当前用户偏好：{cleaned_user_note}")
    persona_context = '。'.join(part.strip('。') for part in persona_parts if part) + f"。 {QQMA_JSON_REPLY_CONTRACT}"
    return {
        'persona_context': persona_context[:9999],
        'tone': tone,
        'common_topics': topics,
        'style_notes': style_notes,
        'interaction_patterns': interaction_patterns,
    }


def update_persona_memory(messages: list[dict], group_id: str, user_id: str) -> None:
    ensure_memory_files()
    if len(messages) < 30:
        return
    persona = _load_json(PERSONA_PATH)
    group_profiles_root = _load_json(GROUP_PROFILE_PATH)
    if not isinstance(group_profiles_root.get('groups'), dict):
        group_profiles_root['groups'] = {}
    group_profiles = group_profiles_root['groups']
    current = group_profiles.get(group_id, {}) if isinstance(group_profiles.get(group_id), dict) else {}
    combined = ' '.join(str(item.get('content', '') or '') for item in messages[-50:] if isinstance(item, dict))
    topic_candidates = []
    for token in ['AI', '机器人', '控制', 'UFO', '游戏', '电影', '电视剧', '新闻']:
        if token.lower() in combined.lower() or token in combined:
            topic_candidates.append(token)
    tone = current.get('tone') or ('轻松技术向' if any(token in topic_candidates for token in ['AI', '机器人', '控制']) else '轻松自然')
    style_notes = _truncate_list(list(current.get('style_notes', []) or ['像群里一个人，不像客服', '不机械重复固定句式']))
    interaction_patterns = _truncate_list(list(current.get('interaction_patterns', []) or ['短聊时自然接话', '解释类用2到4句']))
    group_profiles[group_id] = {
        'tone': tone[:40],
        'common_topics': _truncate_list(topic_candidates, 5),
        'style_notes': style_notes,
        'interaction_patterns': interaction_patterns,
        'last_user_id': user_id,
        'updated_from_messages': min(len(messages), 50),
    }
    persona['last_summary_message_count'] = len(messages)
    persona['last_updated'] = str(int(time.time()))
    _save_json(GROUP_PROFILE_PATH, group_profiles_root)
    _save_json(PERSONA_PATH, persona)


def apply_persona_memory_command(content: str, user_id: str, group_id: str) -> tuple[bool, str]:
    ensure_memory_files()
    text = _normalize_command_text(content)
    if _is_sensitive(text):
        return False, '这个信息不适合保存喵。'
    persona = _load_json(PERSONA_PATH)
    if not isinstance(persona.get('user_notes'), dict):
        persona['user_notes'] = {}
    if not isinstance(persona.get('group_persona_overrides'), dict):
        persona['group_persona_overrides'] = {}
    if text.startswith('查看记忆'):
        memory = build_memory_context(user_id, group_id)
        return True, ('我现在记得的群风格大概是：' + memory.get('persona_context', '还没形成稳定印象喵。'))[:140]
    if text.startswith('更新记忆'):
        return False, '__manual_update_required__'
    if text.startswith('重建知识库索引'):
        return False, '__manual_knowledge_rebuild__'
    if text.startswith('记住：'):
        note = text.split('：', 1)[-1].strip()
        if not note:
            return False, '你想让我记住什么呀？'
        group_override = persona['group_persona_overrides'].get(group_id, {}) if isinstance(persona['group_persona_overrides'].get(group_id), dict) else {}
        topics = list(group_override.get('common_topics', []) or [])
        topics.append(note[:40])
        group_override['common_topics'] = _truncate_list(topics, 5)
        persona['group_persona_overrides'][group_id] = group_override
        _save_json(PERSONA_PATH, persona)
        return True, '我记住这条群里偏好了喵。'
    if text.startswith('忘记：'):
        note = text.split('：', 1)[-1].strip()
        group_override = persona['group_persona_overrides'].get(group_id, {}) if isinstance(persona['group_persona_overrides'].get(group_id), dict) else {}
        topics = [item for item in list(group_override.get('common_topics', []) or []) if note and note not in item]
        group_override['common_topics'] = topics[:5]
        persona['group_persona_overrides'][group_id] = group_override
        _save_json(PERSONA_PATH, persona)
        return True, '这条我先忘掉了喵。'
    return False, '猫猫听不懂这个记忆指令喵。'


def _normalize_memory_text(text: str) -> str:
    value = str(text or '').strip().lower()
    filtered = []
    for ch in value:
        if ch.isalnum() or '\u4e00' <= ch <= '\u9fff':
            filtered.append(ch)
    return ''.join(filtered)


def _similarity_ratio(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    a_set = set(a)
    b_set = set(b)
    overlap = len(a_set & b_set)
    denom = max(len(a_set | b_set), 1)
    return overlap / denom


def _merge_similar_summary(existing: str, incoming: str) -> str:
    old_parts = [part.strip() for part in str(existing or '').split('；') if part.strip()]
    new_parts = [part.strip() for part in str(incoming or '').split('；') if part.strip()]
    merged = list(old_parts)
    normalized_existing = [_normalize_memory_text(part) for part in old_parts]
    for part in new_parts:
        normalized_part = _normalize_memory_text(part)
        if not normalized_part:
            continue
        duplicate = False
        for old_norm in normalized_existing:
            if normalized_part == old_norm or normalized_part in old_norm or old_norm in normalized_part or _similarity_ratio(normalized_part, old_norm) >= 0.78:
                duplicate = True
                break
        if not duplicate:
            merged.append(part[:40])
            normalized_existing.append(normalized_part)
    return '；'.join(merged)[:150]


def update_recent_summary(group_id: str, user_id: str, turns: list[dict]) -> None:
    summary = '；'.join(str(item.get('content', '')).strip()[:40] for item in turns[-6:] if item.get('content'))[:150]
    conv = _load_json(LONG_TERM_PATH)
    key = f'{group_id}:{user_id}'
    existing = str(conv.get(key, '') or '')
    if _normalize_memory_text(existing) == _normalize_memory_text(summary):
        return
    merged = _merge_similar_summary(existing, summary)
    if _normalize_memory_text(existing) == _normalize_memory_text(merged):
        return
    conv[key] = merged
    _save_json(LONG_TERM_PATH, conv)


def _build_long_term_key(group_id: str, user_id: str) -> str:
    return f'{group_id}:{user_id}' if str(group_id or '').strip() else f'private:{user_id}'


def maybe_periodic_long_term_update(group_id: str, user_id: str, turns: list[dict]) -> bool:
    if len(turns) < 4:
        return False
    state = _load_json(LONG_TERM_STATE_PATH)
    key = _build_long_term_key(group_id, user_id)
    now = int(time.time())
    last_ts = int(state.get(key, 0) or 0)
    if now - last_ts < LONG_TERM_UPDATE_INTERVAL_SECONDS:
        return False
    update_recent_summary(group_id, user_id, turns)
    state[key] = now
    _save_json(LONG_TERM_STATE_PATH, state)
    _log('long_term_memory_periodic_update', {'memory_key': key, 'turn_count': len(turns), 'interval_seconds': LONG_TERM_UPDATE_INTERVAL_SECONDS})
    return True


def read_memory_reply(user_id: str, group_id: str) -> str:
    memory = build_memory_context(user_id, group_id)
    persona_context = str(memory.get('persona_context', '') or '')
    if not persona_context:
        return '我还没形成什么稳定印象喵。'
    return ('我现在记得的是：' + persona_context)[:140]


def _basic_help_reply(expanded: bool) -> str:
    if not expanded:
        return (
            '【Alyx 基础功能】\n\n'
            '常用：\n'
            '- 我的战绩\n'
            '- 查战绩 玩家昵称\n'
            '- 查询 玩家或军团\n'
            '- 绑定WOTB账号 游戏昵称\n'
            '- 解除绑定 / 解绑账号\n'
            '- 对比战绩 玩家A 和 玩家B\n'
            '- 查军团 HHC-A\n'
            '- 查坦克 / 坦克参数 / 对比坦克（需绑定WOTB）\n'
            '- 我的好感度\n'
            '- 有人组队吗 / 我来\n'
            '- 鹿 / 鹿榜 / 补鹿\n'
            '- 我的牛牛 / 牛牛决斗 @用户\n'
            '- 我的农场 / 种田 / 钓鱼 / 农场订单\n'
            '- 末日 / 探索 / 建设 / 救援\n'
            '- 我的资产 / 铁血军火库\n'
            '- 天气、新闻、路线等联网查询\n\n'
            '专题帮助：\n'
            '- help WOTB账号 / 鹿管签到 / 牛牛决斗 / 铁血农场 / 末日\n'
            '- help 军团功勋 / 组队匹配 / 群等级 / 用户画像与好感度\n'
            '- help 军团周报 / 入群审核 / 联网查询 / 管理\n'
            '- help 副团长 / help 团长 / help master <密钥>\n\n'
            '发送 help 展开 可查看完整基础指令。'
        )[:1400]
    return (
        '【基础功能（展开）】\n\n'
        '1. 帮助\n'
        '- help / 帮助 / 指令 / 功能 / 菜单\n'
        '- help 展开\n'
        '- help WOTB账号 / 鹿管签到 / 牛牛决斗 / 铁血农场 / 末日\n'
        '- help 军团功勋 / 组队匹配 / 群等级 / 用户画像与好感度\n'
        '- help 军团周报 / 入群审核 / 改名片 / 联网查询 / 管理\n'
        '- help 副团长 / help 团长 / help master <密钥>\n\n'
        '2. WOTB 账号\n'
        '- 绑定WOTB账号 <昵称>\n'
        '- 绑定坦闪账号 <昵称>\n'
        '- 绑定账号 <昵称>\n'
        '- 解除绑定 / 解绑账号\n\n'
        '3. 个人战绩\n'
        '- 我的战绩 / 我的WOTB / 我的坦闪\n'
        '- 查战绩 <昵称>\n'
        '- 查询战绩 <昵称>\n'
        '- 查玩家 <昵称>\n'
        '- 查询 <昵称>\n\n'
        '4. 军团查询\n'
        '- 查军团 <军团名> / 查询军团 <军团名>\n'
        '- 查战队 <军团名> / 查clan <军团名>\n'
        '- 查军团成员 <军团名>\n\n'
        '5. 坦克参数（BlitzKit，需绑定WOTB）\n'
        '- 查坦克 T-62A\n'
        '- 查询坦克 T-62A\n'
        '- 坦克参数 T-62A\n'
        '- 查车 T-62A\n'
        '- 车辆参数 T-62A\n'
        '- 详细坦克 T-62A\n'
        '- T-62A 详细参数\n'
        '- 对比坦克 T-62A 和 Obj.140\n'
        '- 坦克对比 T-62A Obj.140\n'
        '- 说明：数据源为 BlitzKit；查询的是坦克静态参数，不是玩家战绩；需先绑定 WOTB 账号。\n\n'
        '6. 战绩对比\n'
        '- 对比战绩 玩家A 和 玩家B\n'
        '- 比较战绩 玩家A 和 玩家B\n'
        '- 对比我和 玩家昵称 / @用户\n\n'
        '7. 刷新\n'
        '- 刷新我的战绩\n'
        '- 刷新战绩 <昵称>\n'
        '- 强制刷新战绩 <昵称>\n'
        '- 刷新军团 <军团名>\n\n'
        '8. 组队\n'
        '- 有人组队吗 / 求组队 / 我来 / 邀我 / 拉我 / +1\n'
        '- 取消组队匹配\n\n'
        '9. 游戏与日常\n'
        '- 鹿 / 鹿榜 / 补鹿\n'
        '- 我的牛牛 / 牛牛决斗 @用户 / 牛牛榜 / 牛牛帮助\n'
        '- 我的农场 / 种田 / 钓鱼 / 农场订单 / 农场帮助\n'
        '- 末日 / 基地 / 探索 <区域> / 建设 <设施> / 末日帮助\n'
        '- 我的资产 / 我的仓库 / 铁血军火库 / 查看商品\n\n'
        '10. 群等级\n'
        '- 我的群等级 / 查我的群等级\n'
        '- 查群等级 @用户\n'
        '- 查本群等级排行\n'
        '- 每日对话次数规则\n\n'
        '11. 用户画像与关系\n'
        '- 我的画像 / 查看我的画像\n'
        '- 我的记忆 / 查看我的记忆\n'
        '- 清除我的画像 / 清除我的记忆\n'
        '- 我的好感度 / 查看我的好感度\n'
        '- 说明：好感度只显示关系等级，不默认显示具体分数。\n\n'
        '12. 联网查询\n'
        '- 天气 / 新闻 / 路线 / 火车 / 电影等'
    )[:1400]


def _leader_help_reply(expanded: bool) -> str:
    if not expanded:
        return (
            '【团长功能】\n\n'
            '可用：\n'
            '- 生成本周汇报\n'
            '- 执行群名片整改\n'
            '- 回滚上次群名片整改\n'
            '- 清空组队匹配状态\n'
            '- 设置随机回复概率\n'
            '- 重置本周@全体统计\n'
            '- 授权副团长 / 授权团长\n'
            '- 撤销副团长 / 撤销团长\n'
            '- 解除 @用户 绑定\n\n'
            '- 刷新坦克数据库 / 强制刷新坦克数据库\n\n'
            '更多：发送 help 团长 展开 查看完整指令。'
        )[:1400]
    return (
        '【团长功能（展开）】\n\n'
        '1. 周报管理\n'
        '- 生成本周汇报\n'
        '- 自动生成本周汇报\n'
        '- 查看本周汇报状态\n'
        '- 修正本周 <分团> 进度 <x/10>\n\n'
        '2. 群名片管理\n'
        '- 检查群名片格式\n'
        '- 预览群名片整改\n'
        '- 执行群名片整改\n'
        '- 标记不规范群名片\n'
        '- 回滚上次群名片整改\n\n'
        '3. 组队匹配管理\n'
        '- 查看组队匹配状态\n'
        '- 清空组队匹配状态\n\n'
        '4. 随机回复设置\n'
        '- 查看随机回复设置\n'
        '- 开启随机回复\n'
        '- 关闭随机回复\n'
        '- 设置随机回复概率 3%\n'
        '- 清空随机回复冷却\n\n'
        '5. @全体统计\n'
        '- 查看本周@全体统计\n'
        '- 查看@全体次数\n'
        '- @全体统计\n'
        '- 重置本周@全体统计\n\n'
        '6. WOTB 成员管理\n'
        '- 查看已绑定WOTB成员\n'
        '- 查看WOTB未活跃成员\n'
        '- 查看最近军团变动\n'
        '- 生成WOTB成员摘要\n'
        '- 强制刷新WOTB资料 <user_id>\n'
        '- 删除WOTB绑定 <user_id>\n'
        '- 解除 @用户 绑定\n\n'
        '7. 授权管理\n'
        '- 授权团长 @用户 <口令>\n'
        '- 授权副团长 @用户 <口令>\n'
        '- 撤销团长 @用户 <口令>\n'
        '- 撤销副团长 @用户 <口令>\n\n'
        '8. 坦克数据库维护\n'
        '- 刷新坦克数据库\n'
        '- 强制刷新坦克数据库\n'
        '- 说明：仅团长及以上可用，用于刷新 BlitzKit definitions/cache。\n\n'
        '9. 上下文\n'
        '- 重置本群上下文'
    )[:1400]


def _deputy_help_reply(expanded: bool) -> str:
    if not expanded:
        return (
            '【副团长功能】\n\n'
            '可用：\n'
            '- 查看本周汇报状态\n'
            '- A团 + 截图 上传进度\n'
            '- 检查群名片格式\n'
            '- 查看已绑定WOTB成员\n'
            '- 查看WOTB未活跃成员\n'
            '- 查看最近军团变动\n'
            '- 查看组队匹配状态\n'
            '- 查看本周@全体统计\n\n'
            '更多：发送 help 副团长 展开 查看完整指令。\n\n'
            '注意：生成本周汇报仅限团长及以上。'
        )[:1400]
    return (
        '【副团长功能（展开）】\n\n'
        '1. 周报相关\n'
        '- 查看本周汇报状态\n'
        '- A团 + 截图\n'
        '- B团 + 截图\n'
        '- HHC总部 + 截图\n'
        '- A团进度 + 截图\n'
        '- A团汇报 + 截图\n\n'
        '2. 群名片预览\n'
        '- 检查群名片格式\n'
        '- 预览群名片整改\n\n'
        '3. WOTB 查询\n'
        '- 查看已绑定WOTB成员\n'
        '- 查看WOTB未活跃成员\n'
        '- 查看最近军团变动\n'
        '- 生成WOTB成员摘要\n\n'
        '4. 组队匹配\n'
        '- 查看组队匹配状态\n'
        '- 取消组队匹配\n\n'
        '5. @全体统计\n'
        '- 查看本周@全体统计\n'
        '- 查看@全体次数\n'
        '- @全体统计\n\n'
        '6. 群等级\n'
        '- 查本群等级排行\n'
        '- 群等级额度\n\n'
        '说明：副团长可以查看和汇报，但不能生成最终周报。'
    )[:1400]


def _master_help_reply(expanded: bool) -> str:
    if not expanded:
        return (
            '【Master 维护功能】\n\n'
            '可用：\n'
            '- 记忆清理预览 / 执行 / 恢复\n'
            '- 重建资料索引\n'
            '- 查看系统状态\n'
            '- 重置本群上下文\n'
            '- 重置我的私聊上下文\n'
            '- 用户画像 / 好感度维护\n'
            '- 刷新坦克数据库 / 强制刷新坦克数据库\n'
            '- 查看高级维护命令\n\n'
            '更多：help master <密钥> 展开'
        )[:1400]
    return (
        '【Master 维护功能（展开）】\n\n'
        '1. 记忆维护\n'
        '- 记忆清理预览\n'
        '- 执行记忆清理\n'
        '- 查看记忆清理报告\n'
        '- 恢复上次记忆清理\n'
        '- 查看记忆\n'
        '- 更新记忆\n'
        '- 记住：<内容>\n'
        '- 忘记：<内容>\n\n'
        '2. 资料维护\n'
        '- 重建资料索引\n\n'
        '3. 上下文\n'
        '- 重置本群上下文\n'
        '- 重置我的私聊上下文\n\n'
        '4. 服务维护\n'
        '- 查看服务状态\n'
        '- 查看 worker 状态\n'
        '- 查看最近错误\n'
        '- 查看功能开关\n'
        '- 查看群注册表\n\n'
        '5. 角色维护\n'
        '- 授权团长 @用户 <口令>\n'
        '- 授权副团长 @用户 <口令>\n'
        '- 撤销团长 @用户 <口令>\n'
        '- 撤销副团长 @用户 <口令>\n\n'
        '6. 用户画像 / 好感度维护\n'
        '- 查看 @用户 画像\n'
        '- 查看 @用户 记忆\n'
        '- 查看 @用户 好感度\n'
        '- 调整 @用户 好感度 +N 原因 ...\n'
        '- 重置 @用户 好感度\n'
        '- 说明：仅 system master 可用；调整范围最终限制在 0–100；操作会写审计日志。\n\n'
        '7. 坦克数据库维护\n'
        '- 刷新坦克数据库\n'
        '- 强制刷新坦克数据库\n'
        '- 说明：当前代码权限为团长及以上可用（包含 master），用于刷新 BlitzKit definitions/cache。\n\n'
        '注意：不显示密钥/token/敏感路径。'
    )[:1400]


TOPIC_HELP_ALIASES = {
    'wotb': {'wotb', 'wotb账号', '战绩', '坦闪', '闪击战', '军团查询'},
    'deer': {'鹿', '鹿管', '鹿管签到', '鹿签到'},
    'niuniu': {'牛牛', '牛牛决斗', '牛子', '牛子决斗'},
    'farm': {'铁血农场', '农场'},
    'zombie': {'末日', '最后据点', '基地', '末日基地'},
    'merit': {'军团功勋', '功勋', '资产', '军火库', '我的资产'},
    'team': {'组队', '组队匹配', '匹配'},
    'level': {'群等级', '群等级额度', '额度'},
    'profile': {'用户画像', '用户画像与好感度', '画像', '好感度'},
    'weekly': {'军团周报', '周报', '本周汇报'},
    'join': {'入群审核', '改名片', '自动改名片', '群名片'},
    'web': {'联网查询', '知识查询', '联网', '搜索'},
    'admin': {'管理', '管理工具', '干部', '权限'},
}


def _topic_help_reply(topic: str, expanded: bool) -> str:
    replies = {
        'wotb': (
            '【WOTB / 战绩 / 军团】\n'
            '- 绑定WOTB账号 <昵称> / 绑定坦闪账号 <昵称> / 绑定账号 <昵称>\n'
            '- 绑定第1个 / 绑定 ASIA\n'
            '- 解绑WOTB账号 / 解绑坦闪账号 / 解绑账号（需团长确认）\n'
            '- 我的战绩 / 我的WOTB / 我的坦闪 / 我的账号\n'
            '- 详细战绩 / 近况 / 近30天战绩 / 近60天战绩 / 近90天战绩\n'
            '- 查战绩 <昵称> / 查询战绩 <昵称> / 查玩家 <昵称> / 查询 <昵称> / 查战绩 @用户\n'
            '- 我的军团 / 查军团 <军团名> / 查询军团 <军团名> / 查军团成员 <军团名>\n'
            '- 对比战绩 玩家A 和 玩家B / 对比我和 @用户\n'
            '- 刷新我的战绩 / 刷新战绩 <昵称> / 强制刷新战绩 <昵称> / 刷新军团 <军团名>'
        ),
        'deer': (
            '【鹿管签到】\n'
            '- 鹿 / 🦌 / 鹿管：今日签到\n'
            '- 鹿 @用户 / 帮鹿 @用户 / 帮🦌 @用户：帮别人签到\n'
            '- 看鹿 / 查看日历 / 看鹿 @用户\n'
            '- 鹿榜 / 🦌榜 / 鹿管排行榜\n'
            '- 补鹿 15 / 戒鹿 15 / 寸止 15\n'
            '- 鹿锁 / 鹿解锁\n'
            '- 鹿帮助 / 鹿管帮助 / 🦌帮助\n'
            '说明：鹿管签到会在已开启牛牛的群同步触发牛牛锻炼/每日道具。'
        ),
        'niuniu': (
            '【牛牛决斗】\n'
            '- 我的牛牛 / 牛牛 / 查看牛牛\n'
            '- 牛牛决斗 @用户 / 牛牛对决 @用户 / 牛子决斗 @用户\n'
            '- 牛牛道具 / 牛子道具 / 使用道具 放大镜/护裆/偷牛卡/锁长卡/反弹卡\n'
            '- 牛牛商店 / 牛子商店 / 牛牛购买 <道具>\n'
            '- 牛牛战绩 / 牛牛记录 / 牛牛战报 / 牛牛历史\n'
            '- 牛牛榜 / 牛牛排行 / 牛牛月榜 / 牛牛赛季 / 牛牛冠军\n'
            '- 牛牛通缉 @用户 / 牛牛贴贴 @用户 / 牛牛合体 @用户\n'
            '- 重开牛牛 / 重置牛牛 / 牛牛帮助'
        ),
        'farm': (
            '【铁血农场】\n'
            '- 铁血农场 / 我的农场 / 农场 / 他的农场 @用户 / 农场电视\n'
            '- 种田/种植 <作物> [数量] / 施肥 / 浇水 / 收获 / 偷菜 @用户 / 钓鱼\n'
            '- 农场商店 / 农场家具 / 农场购买 <名称> / 使用道具 <道具名>\n'
            '- 购买农田 / 农场建筑 / 升级建筑 <名称> / 农场小屋\n'
            '- 农场加工 / 加工 <成品名>\n'
            '- 农场专精 / 选择专精 <种植户/渔夫/后勤官/工匠>\n'
            '- 农场订单 / 今日订单 / 农场委托 / 农场灾害 / 购买保险\n'
            '- 军团后勤订单 / 后勤提交 <物品名> <数量|全部>\n'
            '- 出售收成 / 农场出售 <物品名> [数量] / 农场币充值 <功勋数> / 农场币提现 <功勋数>\n'
            '- 农场图鉴 / 农场排行 / 农场帮助 / help 铁血农场 展开'
        ),
        'zombie': (
            '【最后据点 / 末日基地】\n'
            '- 基地 / 我的基地 / 末日 / 最后据点\n'
            '- 探索 <区域> / 搜刮 <区域>：超市、医院、警局、工地、居民区、地铁站\n'
            '- 建设 <设施> / 升级 <设施>\n'
            '- 救援 / 清剿 / 基地仓库 / 幸存者 / 资源点\n'
            '- 结盟 @用户 / 解除结盟 @用户 / 我的盟友\n'
            '- 末日帮助 / 基地帮助 / 最后据点帮助 / help 末日 展开\n'
            '说明：最后据点和铁血农场完全隔离。'
        ),
        'merit': (
            '【我的资产 / 功勋 / 军火库】\n'
            '- 我的资产 / 查看我的资产 / 我的仓库 / 我的功勋\n'
            '- 功勋账单 / 我的功勋流水\n'
            '- 铁血军火库 / 军火库 / 查看商品\n'
            '- 我的订单 / 查看我的订单 / 查看订单 <订单号> / 取消订单 <订单号>\n'
            '- 团长：查看军团基金 / 查看分团账户 / 查看军团经济 / 军团基金流水\n'
            '- 团长：查看功勋排行榜 / 扣除功勋 @用户 <数量> 原因 <原因>\n'
            '- 管理订单：查看军火库订单 / 完成订单 <订单号> / 退款订单 <订单号>\n'
            '说明：军火库普通自助购买已关闭；牛牛/农场购买走各自专用入口。'
        ),
        'team': (
            '【组队匹配】\n'
            '- 发起：有人组队吗 / 有人组队嘛 / 有没有组队 / 我要组队 / 组队 / 求组队 / 双排 / 三排 / 开黑\n'
            '- 补充：排位模式 10级 / 评级 8级\n'
            '- 加入：我来 / 我也组 / +1 / 带我 / 加我 / 邀我 / 拉我\n'
            '- 取消：取消匹配 / 取消组队 / 停止匹配 / 不找了\n'
            '- 查看：查看组队匹配状态'
        ),
        'level': (
            '【群等级 / 每日额度】\n'
            '- 我的群等级 / 查我的群等级\n'
            '- 查群等级 @用户 / 查群等级 <QQ号>\n'
            '- 查本群等级排行\n'
            '- 群等级额度 / 每日对话次数规则\n'
            '说明：群等级影响每日 QQMA 对话额度。'
        ),
        'profile': (
            '【用户画像与好感度】\n'
            '- 我的画像 / 查看我的画像\n'
            '- 清除我的画像 / 清除我的记忆\n'
            '- 我的记忆 / 查看我的记忆\n'
            '- 我的好感度 / 查看我的好感度\n'
            '- Master：查看/调整/重置 @用户 好感度'
        ),
        'weekly': (
            '【HHC 军团周报】\n'
            '- 分团群直接发送军团任务截图：自动 OCR 收集\n'
            '- 本周汇报 / 本周进度 / 汇报 + 截图\n'
            '- 查看本周汇报状态\n'
            '- 生成本周汇报 / 生成周报（团长及以上）\n'
            '- 自动生成本周汇报（达到截止条件时）\n'
            '- 转发周报到主群\n'
            '- 修正本周 <分团> 进度 <x/10>\n'
            '默认截止：每周三 12:00（北京时间）。'
        ),
        'join': (
            '【入群审核 / 自动改名片】\n'
            '- 入群申请会自动校验游戏ID、意向分团和 WOTB 昵称\n'
            '- 加群后自动设置名片：分团 + 游戏ID\n'
            '- 管理：查看加群审核记录 / 查看待设置名片 / 清理过期加群记录\n'
            '- 名片整改：检查群名片格式 / 预览群名片整改 / 执行群名片整改 / 回滚上次群名片整改\n'
            '示例名片：A团 LeonYellow。'
        ),
        'web': (
            '【联网 / 知识查询】\n'
            '- 可直接问：天气、新闻、路线、火车、电影、资料、事件、梗源等\n'
            '- 群内近期事件优先查群记忆；Alyx 功能问题优先看 help/专题说明\n'
            '- 不确定时会说明不确定，不编造。'
        ),
        'admin': (
            '【干部/管理入口】\n'
            '- 干部列表 / 干部天团：查看 master、团长、副团长\n'
            '- help 副团长：查看副团长可用管理指令\n'
            '- help 团长：查看团长可用管理指令\n'
            '- help master <密钥>：查看 Master 维护指令\n'
            '权限列表已干净化：只保留 master、团长、副团长。'
        ),
    }
    return str(replies.get(topic) or '')[:1400]


def _master_help_key() -> str:
    from_env = str(os.environ.get('QQAGENT_MASTER_HELP_KEY', '') or '').strip()
    if from_env:
        return from_env
    cfg = load_config()
    return str(cfg.get('master_help_key', MASTER_HELP_SECRET) or MASTER_HELP_SECRET).strip()


def parse_help_command(content: str) -> dict[str, Any]:
    text = _normalize_command_text(content)
    expanded = '展开' in text
    compact = re.sub(r'\s+', ' ', text).strip()
    if compact in {'help', '帮助', '指令', '功能', '菜单', 'alyx帮助', 'Alyx帮助'} or compact in {'help 展开', '帮助 展开'}:
        return {'is_help': True, 'topic': 'basic', 'expanded': expanded, 'provided_key': ''}
    if compact in {'help 副团长', '副团长帮助', '帮助 副团长', 'help deputy', 'help 副团长 展开', '副团长帮助 展开', 'help deputy 展开'}:
        return {'is_help': True, 'topic': 'deputy', 'expanded': expanded, 'provided_key': ''}
    if compact in {'help 团长', '团长帮助', '帮助 团长', 'help leader', 'help 团长 展开', '团长帮助 展开', 'help leader 展开'}:
        return {'is_help': True, 'topic': 'leader', 'expanded': expanded, 'provided_key': ''}
    if compact in {'help admin', '-help admin', 'help 管理员', '管理员帮助', '-help 管理员', 'help master口令', '-help master口令'}:
        return {'is_help': True, 'topic': 'deprecated_admin', 'expanded': expanded, 'provided_key': ''}
    topic_match = re.match(r'^(?:help|帮助)\s+(.+?)(?:\s+展开)?$', compact, flags=re.I)
    if topic_match:
        raw_topic = str(topic_match.group(1) or '').strip()
        if raw_topic.lower() not in {'master'}:
            for topic_key, aliases in TOPIC_HELP_ALIASES.items():
                if raw_topic in aliases or raw_topic.lower() in {str(x).lower() for x in aliases}:
                    return {'is_help': True, 'topic': topic_key, 'expanded': expanded, 'provided_key': ''}
    if compact in {'help master', '帮助 master', 'master 帮助'}:
        return {'is_help': True, 'topic': 'master', 'expanded': expanded, 'provided_key': ''}
    m = re.match(r'^(?:help|帮助)\s+master\s+([^\s]+)(?:\s+展开)?$', compact, flags=re.I)
    if m:
        return {'is_help': True, 'topic': 'master', 'expanded': expanded, 'provided_key': str(m.group(1) or '')}
    return {'is_help': False, 'topic': '', 'expanded': False, 'provided_key': ''}


def get_help_reply(content: str, user_id: str | None) -> tuple[str | None, str | None]:
    parsed = parse_help_command(content)
    if not bool(parsed.get('is_help')):
        return None, None
    uid = str(user_id or '')
    topic = str(parsed.get('topic') or '')
    expanded = bool(parsed.get('expanded', False))
    _log('help_command_parsed', {'topic': topic, 'expanded': expanded, 'user_id': uid})
    if expanded:
        _log('help_expanded_requested', {'topic': topic, 'user_id': uid})
    if topic == 'deprecated_admin':
        _log('help_deprecated_admin_requested', {'user_id': uid})
        return '该帮助入口已停用喵。请使用 help 团长 / help 副团长。', 'help_deprecated_admin'
    if topic == 'basic':
        _log('help_topic_resolved', {'topic': topic, 'expanded': expanded, 'user_id': uid})
        return _basic_help_reply(expanded), 'help_basic'
    if topic == 'deputy':
        _log('help_topic_resolved', {'topic': topic, 'expanded': expanded, 'user_id': uid})
        return _deputy_help_reply(expanded), 'help_deputy'
    if topic == 'leader':
        _log('help_topic_resolved', {'topic': topic, 'expanded': expanded, 'user_id': uid})
        return _leader_help_reply(expanded), 'help_leader'
    if topic in TOPIC_HELP_ALIASES:
        _log('help_topic_resolved', {'topic': topic, 'expanded': expanded, 'user_id': uid})
        return _topic_help_reply(topic, expanded), f'help_{topic}'
    if topic == 'master':
        if is_system_master(uid):
            _log('help_master_bypass_for_system_master', {'topic': topic, 'expanded': expanded, 'user_id': uid, 'key_valid': True, 'bypass': True})
            _log('help_topic_resolved', {'topic': topic, 'expanded': expanded, 'user_id': uid})
            return _master_help_reply(expanded), 'help_master'
        key = str(parsed.get('provided_key') or '')
        if not key:
            _log('help_master_key_missing', {'topic': topic, 'expanded': expanded, 'user_id': uid, 'key_valid': False})
            return 'Master 帮助需要密钥喵。', 'help_master_key_missing'
        if key != _master_help_key():
            _log('help_master_key_invalid', {'topic': topic, 'expanded': expanded, 'user_id': uid, 'key_valid': False})
            return 'Master 帮助密钥不正确喵。', 'help_master_key_invalid'
        _log('help_master_key_valid', {'topic': topic, 'expanded': expanded, 'user_id': uid, 'key_valid': True})
        _log('help_topic_resolved', {'topic': topic, 'expanded': expanded, 'user_id': uid})
        return _master_help_reply(expanded), 'help_master'
    return None, None


def _fast_path_reply(content: str) -> tuple[str | None, str | None]:
    text = _normalize_command_text(content)
    if is_persona_question(text):
        return None, None
    if text in {'-help', 'help', '帮助', '命令', '指令', '菜单'}:
        return _help_reply(), 'help'
    if text == 'ping':
        return 'pong', 'ping'
    if text == '晚上好':
        return '晚上好呀，今天也辛苦啦。', 'greeting_evening'
    if is_greeting(text):
        return '你好呀，有什么想聊的？', 'greeting'
    if is_thanks(text):
        return '不客气喵。', 'thanks'
    if is_laugh(text):
        return '你这下笑到我了喵。', 'laugh'
    return None, None


def get_fast_path_reply(content: str) -> tuple[str | None, str | None]:
    return _fast_path_reply(content)


def _extract_heading_keywords(text: str) -> list[str]:
    keywords: list[str] = []
    for line in str(text or '').splitlines()[:40]:
        stripped = line.strip().lstrip('#').strip()
        if not stripped:
            continue
        for token in stripped.replace('：', ' ').replace(':', ' ').replace('，', ' ').replace(',', ' ').split():
            token = token.strip()
            if len(token) >= 2 and token not in keywords:
                keywords.append(token[:30])
    return keywords[:20]


def _infer_aliases(title: str, keywords: list[str]) -> list[str]:
    aliases: list[str] = []
    for value in [title, *keywords]:
        token = str(value or '').strip()
        if len(token) >= 2 and token not in aliases:
            aliases.append(token[:40])
    return aliases[:12]


def rebuild_knowledge_manifest() -> dict:
    docs = []
    alias_map: dict[str, list[str]] = {}
    for path in KNOWLEDGE_BASE_DIR.rglob('*'):
        if not path.is_file() or path.suffix.lower() not in {'.md', '.txt', '.json'}:
            continue
        if path.name in {'manifest.json', 'aliases.json'}:
            continue
        raw = path.read_text(encoding='utf-8', errors='ignore')
        rel = path.relative_to(KNOWLEDGE_BASE_DIR).as_posix()
        parts = rel.split('/')
        category = '/'.join(parts[:-1]) if len(parts) > 1 else 'root'
        title = path.stem.replace('_', ' ')
        heading_keywords = _extract_heading_keywords(raw)
        keywords = []
        for token in [title, *parts[:-1], *heading_keywords]:
            token = str(token or '').strip()
            if len(token) >= 2 and token not in keywords:
                keywords.append(token[:40])
        summary = ' '.join(raw[:KNOWLEDGE_SUMMARY_CHARS].split())[:KNOWLEDGE_SUMMARY_CHARS]
        aliases = _infer_aliases(title, keywords)
        docs.append({
            'path': rel,
            'title': title[:120],
            'category': category[:120],
            'keywords': keywords[:20],
            'aliases': aliases,
            'summary': summary,
            'updated_at': int(path.stat().st_mtime),
        })
        if title and len(title) >= 2:
            alias_map.setdefault(title[:20], [])
        for alias in aliases:
            if alias == title or len(alias) < 2:
                continue
            alias_map.setdefault(alias[:20], [])
            base = title[:40]
            if base not in alias_map[alias[:20]]:
                alias_map[alias[:20]].append(base)
    manifest = {'version': hashlib.sha256(json.dumps(docs, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()[:12] if docs else 'empty', 'documents': docs}
    KNOWLEDGE_MANIFEST_PATH.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    KNOWLEDGE_ALIASES_PATH.write_text(json.dumps(alias_map, ensure_ascii=False, indent=2), encoding='utf-8')
    _log('knowledge_manifest_rebuilt', {'documents_indexed': len(docs), 'manifest_version': manifest['version']})
    return manifest


def load_knowledge_manifest() -> dict:
    if not KNOWLEDGE_MANIFEST_PATH.exists() or not KNOWLEDGE_ALIASES_PATH.exists():
        return rebuild_knowledge_manifest()
    manifest = _load_json(KNOWLEDGE_MANIFEST_PATH)
    if not isinstance(manifest, dict) or not isinstance(manifest.get('documents'), list):
        return rebuild_knowledge_manifest()
    _log('knowledge_manifest_loaded', {'documents_indexed': len(manifest.get('documents', [])), 'manifest_version': str(manifest.get('version', ''))})
    return manifest


def is_knowledge_base_reference_query(content: str) -> bool:
    text = _normalize_command_text(content)
    explicit_catalog_terms = ['知识库', '文献室', '目录', '收录', '资料库', '文档库']
    if not any(term in text for term in explicit_catalog_terms):
        return False
    listing_signals = ['有什么', '有哪些', '收录', '内容', '资料', '文档', '目录', '知道哪些', '有哪些文档', '收录了什么']
    return any(signal in text for signal in listing_signals)


def _is_specific_kb_query(content: str) -> bool:
    text = _normalize_command_text(content)
    doc_terms = ['编年史', '信条', '战略', '团副', '干部', '梯队', '规则']
    specific_signals = ['版本', '版', '有哪些版本', '2024', '2023', '2015-2024', '2015-2023', '2015-2022', '讲了什么', '怎么说', '重点是什么', '里讲了什么', '我想了解', '我想知道', '有没有']
    return any(term in text for term in doc_terms) and any(signal in text for signal in specific_signals)


def _friendly_category_name(category: str) -> str:
    value = str(category or '').strip().lower()
    if 'legion' in value:
        return '军团发展'
    if 'groups' in value:
        return '编年史/群资料'
    if 'rules' in value:
        return '规则信条'
    if 'reports' in value:
        return '索引报告'
    if 'game' in value:
        return '游戏资料'
    if 'terms' in value:
        return '术语'
    if 'raw_docs' in value:
        return '原始资料'
    return str(category or '其他资料')[:20]


def build_knowledge_base_listing_reply(content: str) -> tuple[str | None, list[dict]]:
    audit_events: list[dict] = []
    if not bool(_knowledge_mode_cfg().get('listing_direct_reply_enabled', True)):
        return None, audit_events
    if _is_specific_kb_query(content):
        audit_events.append({'event_type': 'kb_direct_reply_candidate', 'payload': {'query': _normalize_command_text(content)[:120], 'candidate': 'listing_direct_reply'}})
        audit_events.append({'event_type': 'kb_direct_reply_blocked_for_specific_query', 'payload': {'query': _normalize_command_text(content)[:120], 'blocked': True}})
        return None, audit_events
    if not is_knowledge_base_reference_query(content):
        return None, audit_events
    audit_events.append({'event_type': 'knowledge_base_listing_intent', 'payload': {'query': _normalize_command_text(content)[:120]}})
    if not KNOWLEDGE_MANIFEST_PATH.exists():
        audit_events.append({'event_type': 'knowledge_base_listing_failed', 'payload': {'reason': 'manifest_missing'}})
        return '知识库索引还没建立喵，可以让 Master 先执行重建知识库索引。', audit_events
    manifest = _load_json(KNOWLEDGE_MANIFEST_PATH)
    docs = manifest.get('documents', []) if isinstance(manifest, dict) else []
    if not isinstance(docs, list) or not docs:
        audit_events.append({'event_type': 'knowledge_base_listing_failed', 'payload': {'reason': 'manifest_empty'}})
        return '知识库索引还没建立喵，可以让 Master 先执行重建知识库索引。', audit_events
    audit_events.append({'event_type': 'knowledge_base_manifest_loaded', 'payload': {'documents_indexed': len(docs)}})
    grouped: dict[str, list[str]] = {}
    for doc in docs:
        if not isinstance(doc, dict):
            continue
        category = _friendly_category_name(str(doc.get('category', '') or ''))
        grouped.setdefault(category, [])
        title = str(doc.get('title', '') or '').strip()
        if title and title not in grouped[category]:
            grouped[category].append(title[:36])
    lines = [f'知识库目前收录了 {len(docs)} 个文档，主要包括：']
    for idx, (category, titles) in enumerate(list(grouped.items())[:4], start=1):
        lines.append(f'{idx}. {category}：' + '、'.join(titles[:3]))
    lines.append('你可以继续问我，比如“铁血编年史讲了什么”或“2025军团发展战略重点”。')
    reply = '\n'.join(lines)[:500]
    audit_events.append({'event_type': 'knowledge_base_listing_reply', 'payload': {'reply_chars': len(reply)}})
    return reply, audit_events


def _knowledge_trigger_details(content: str) -> dict[str, Any]:
    text = _normalize_command_text(content)
    manifest = load_knowledge_manifest()
    aliases = _load_json(KNOWLEDGE_ALIASES_PATH)
    documents = manifest.get('documents', []) if isinstance(manifest.get('documents'), list) else []
    year_terms = [term for term in ['2015', '2022', '2023', '2024', '2025', 'm41', 'm41.2024', '2015-2024', '2015-2023', '版本', '版'] if term in text.lower() or term in text]
    doc_terms = [term for term in ['编年史', '信条', '战略', '团史', '记录', '档案', '文献', '资料', '规则'] if term in text]
    domain_terms = [term for term in ['军团', '战团', 'hhc', '分团', '梯队', '干部', '团副'] if term in text.lower() or term in text]
    if is_knowledge_base_reference_query(text):
        return {'triggered': True, 'mode': 'exact_topic', 'matched_terms': ['knowledge_base_reference']}
    for key, values in (aliases.items() if isinstance(aliases, dict) else []):
        if key and key in text:
            return {'triggered': True, 'mode': 'exact_topic', 'matched_terms': [str(key)[:40]]}
    if year_terms and doc_terms:
        return {'triggered': True, 'mode': 'year_doc_combo', 'matched_terms': (year_terms + doc_terms)[:8]}
    if doc_terms and domain_terms:
        return {'triggered': True, 'mode': 'domain_doc_combo', 'matched_terms': (doc_terms + domain_terms)[:8]}
    for doc in documents:
        if not isinstance(doc, dict):
            continue
        title = str(doc.get('title', '') or '')
        path = str(doc.get('path', '') or '')
        filename = Path(path).stem
        candidates = [title, filename] + list(doc.get('aliases', []) or []) + list(doc.get('keywords', []) or [])
        matched = []
        for token in candidates:
            token = str(token or '').strip()
            if not token:
                continue
            if len(token) >= 2 and token in text:
                matched.append(token[:40])
        if matched:
            return {'triggered': True, 'mode': 'manifest_fuzzy', 'matched_terms': matched[:8], 'title': title[:80]}
        fuzzy_parts = [part for part in re.findall(r'[\u4e00-\u9fff]{2,8}|20\d{2}|m41(?:\.20\d{2})?', text.lower()) if part]
        overlap = 0
        joined = f'{title} {filename} {path}'.lower()
        for part in fuzzy_parts:
            if part in joined:
                overlap += 1
        if overlap >= 2:
            return {'triggered': True, 'mode': 'manifest_fuzzy', 'matched_terms': fuzzy_parts[:8], 'title': title[:80]}
    if any(keyword in text for keyword in KNOWLEDGE_QUERY_KEYWORDS):
        return {'triggered': True, 'mode': 'exact_topic', 'matched_terms': [keyword for keyword in KNOWLEDGE_QUERY_KEYWORDS if keyword in text][:8]}
    return {'triggered': False, 'mode': '', 'matched_terms': []}


def knowledge_retrieval_required(content: str) -> bool:
    details = _knowledge_trigger_details(content)
    if details.get('triggered'):
        _log('knowledge_trigger_reason', {'mode': details.get('mode', ''), 'matched_terms': details.get('matched_terms', [])[:8], 'title': details.get('title', '')})
        return True
    return False


def _safe_kb_path(value: str) -> str:
    text = str(value or '').replace('\\', '/')
    marker = 'knowledge_base/'
    idx = text.find(marker)
    return text[idx:] if idx >= 0 else text[:120]


def _friendly_doc_title(source: str) -> str:
    name = str(source or '').replace('\\', '/').split('/')[-1]
    for suffix in ('.md', '.txt', '.json', '.pdf'):
        if name.lower().endswith(suffix):
            name = name[:-len(suffix)]
    return name or '知识库记录'


def _clean_knowledge_snippet(raw: str) -> tuple[str, int]:
    removed = 0
    lines = []
    started = False
    for line in str(raw or '').splitlines():
        s = line.strip()
        lower = s.lower()
        if not s:
            continue
        if '## extracted text' in lower:
            started = True
            removed += 1
            continue
        if any(token in s for token in ['Source PDF', 'Suggested category', 'Extract chars']):
            removed += 1
            continue
        if s.startswith('#'):
            removed += 1
            continue
        if 'knowledge_base/' in lower or 'groups/ironblood_library/' in lower or 'rules/ironblood_library/' in lower:
            removed += 1
            continue
        if lower.endswith(('.md', '.pdf')) and '/' in s:
            removed += 1
            continue
        if len(s) < 3:
            removed += 1
            continue
        if sum(ch.isalnum() for ch in s) < 2:
            removed += 1
            continue
        lines.append(s)
    if started:
        tail = []
        for line in str(raw or '').splitlines():
            s = line.strip()
            if '## Extracted Text' in s:
                tail = []
                continue
            if s:
                tail.append(s)
        if tail:
            lines = []
            for s in tail:
                lower = s.lower()
                if any(token in s for token in ['Source PDF', 'Suggested category', 'Extract chars']):
                    removed += 1
                    continue
                if s.startswith('#') or 'knowledge_base/' in lower or 'groups/ironblood_library/' in lower or 'rules/ironblood_library/' in lower:
                    removed += 1
                    continue
                if len(s) < 3 or sum(ch.isalnum() for ch in s) < 2:
                    removed += 1
                    continue
                lines.append(s)
    cleaned = ' '.join(lines)
    cleaned = cleaned.replace('{', '').replace('}', '').replace('[', '').replace(']', '')
    cleaned = ' '.join(cleaned.split())
    return cleaned[:1200], removed


def _extract_query_title(text: str) -> str:
    m = re.search(r'《([^》]{1,40})》', str(text or ''))
    if m:
        return m.group(1).strip()
    q = _normalize_command_text(text)
    for candidate in ['铁血编年史', '2025军团发展战略', '2024军团发展战略', '2023军团发展战略', '铁血信条']:
        if candidate in q:
            return candidate
    return ''


def _extract_core_points(text: str, limit: int = 5) -> list[str]:
    parts = re.split(r'[。！？!？；;\n]+', str(text or ''))
    points = []
    seen = set()
    for part in parts:
        s = ' '.join(part.split()).strip(' ，,。;；:：')
        if len(s) < 10:
            continue
        if any(marker in s for marker in ['Source PDF', 'Suggested category', 'Extract chars', 'knowledge_base/', '.md', '.pdf']):
            continue
        s = s[:45].rstrip('，,、；;：: ')
        if s in seen:
            continue
        seen.add(s)
        points.append(s)
        if len(points) >= limit:
            break
    return points


def _query_prefers_title_match(text: str, title: str) -> bool:
    title = str(title or '').strip()
    q = _normalize_command_text(text)
    query_title = _extract_query_title(text)
    return bool(title and ((query_title and query_title in title) or title in q))


def _rewrite_leaked_metadata(text: str) -> bool:
    lowered = str(text or '').lower()
    banned = ['source pdf', 'suggested category', 'extract chars', '## extracted text', 'knowledge_base/', 'groups/ironblood_library/', 'rules/ironblood_library/', '.md', '.pdf']
    return any(token in lowered for token in banned) or '#' in str(text or '')


def _knowledge_answer_cfg() -> dict:
    return load_config().get('knowledge_answer', {}) or {}


def _extract_source_evidence(knowledge_context: list[dict], query: str) -> list[dict]:
    query_text = str(query or '')
    query_years = re.findall(r'20\d{2}', query_text)
    out = []
    for item in knowledge_context[:5]:
        source = str(item.get('source', '') or '')
        title = str(item.get('short_title') or item.get('title') or source)
        joined = f'{title} {source}'
        years = sorted(set(re.findall(r'20\d{2}', joined)))
        version_match = bool(query_years) and any(y in years for y in query_years)
        matched_terms = [term for term in re.findall(r'[\u4e00-\u9fff]{2,10}|20\d{2}|M41\.20\d{2}', query_text) if term and term in joined]
        out.append({'title': title, 'source': source, 'years': years, 'matched_query_terms': matched_terms[:8], 'is_version_match': version_match})
    return out


def _is_existence_query(text: str) -> bool:
    return any(token in str(text or '') for token in ['有没有', '能不能查到', '是否收录', '能检索到', '有没有某版本', '有 2024', '有2024'])


def _source_grounding_fallback(query: str, source_facts: list[dict]) -> str:
    matched = [x for x in source_facts if x.get('is_version_match')]
    if not matched:
        matched = source_facts[:1]
    if not matched:
        return '知识库里目前没有明确记录喵。'
    primary = matched[0]
    title = _friendly_doc_title(str(primary.get('title') or primary.get('source') or '相关文档'))
    other_titles = []
    for item in source_facts[1:4]:
        other_titles.append(_friendly_doc_title(str(item.get('title') or item.get('source') or '')))
    extras = ''
    if other_titles:
        extras = '，同时也有 ' + '、'.join(other_titles[:3]) + ' 等版本记录'
    return f'有。知识库中命中了《{title}》相关文档{extras}。你可以继续问我具体想看哪一段。'


def build_answer_draft(content: str, knowledge_context: list[dict]) -> str:
    max_chars = min(int(_knowledge_answer_cfg().get('max_draft_chars', 700) or 700), 350)
    normalized = _normalize_command_text(content)
    if not knowledge_context:
        return '知识库里目前没有明确记录喵。'
    source_facts = _extract_source_evidence(knowledge_context, content)
    if _is_existence_query(normalized):
        draft = _source_grounding_fallback(content, source_facts)
        return draft[:max_chars]
    ordered = knowledge_context[:3]
    title = _friendly_doc_title(str(ordered[0].get('short_title') or ordered[0].get('title') or ordered[0].get('source') or '知识库记录'))
    merged = ' '.join(str(item.get('cleaned_snippet', '') or item.get('snippet', '') or '') for item in ordered)
    points = _extract_core_points(merged, limit=5)
    intro = f'根据知识库记录，《{title}》主要讲了：' if any(key in normalized for key in ['讲了什么', '是什么', '主要内容', '重点']) else '根据知识库记录，目前能确认：'
    if not points:
        body = ['1. 现有正文提取有限，暂时只能确认它围绕该主题做了整理。']
    else:
        body = [f'{idx}. {point}' for idx, point in enumerate(points[:5], start=1)]
    draft = intro + '\n' + '\n'.join(body) + f'\n来源：{title}'
    return draft[:max_chars]


def _knowledge_mode_cfg() -> dict:
    return load_config().get('knowledge_base', {}) or {}


def _knowledge_mode() -> str:
    mode = str(_knowledge_mode_cfg().get('mode', 'hybrid') or 'hybrid').strip().lower()
    return mode if mode in {'qqagent_inject', 'qqmanager_tool', 'hybrid', 'qqmanager_only', 'native_tool'} else 'hybrid'


def _kb_native_search_context(content: str) -> tuple[list[dict], list[dict], dict[str, Any]]:
    audit_events: list[dict] = []
    status: dict[str, Any] = {'available': True, 'called': False, 'error': '', 'hit': False}
    audit_events.append({'event_type': 'qqma_knowledge_tool_available', 'payload': {'available': True, 'mode': _knowledge_mode()}})
    search_result = knowledge_base_search(content)
    status['called'] = True
    audit_events.append({'event_type': 'qqma_knowledge_search_called', 'payload': {'query': str(content or '')[:120], 'mode': _knowledge_mode()}})
    if not isinstance(search_result, dict) or not bool(search_result.get('ok')):
        error = ((search_result or {}).get('error', {}) if isinstance(search_result, dict) else {}) if isinstance(search_result, dict) else {}
        status['error'] = str((error or {}).get('code', 'search_failed') or 'search_failed')
        audit_events.append({'event_type': 'qqma_knowledge_tool_error', 'payload': {'stage': 'search', 'code': status['error']}})
        return [], audit_events, status
    rows = search_result.get('results', []) if isinstance(search_result.get('results'), list) else []
    if not rows:
        audit_events.append({'event_type': 'qqma_knowledge_search_miss', 'payload': {'query': str(content or '')[:120]}})
        return [], audit_events, status
    status['hit'] = True
    audit_events.append({'event_type': 'qqma_knowledge_search_hit', 'payload': {'count': len(rows), 'sources': [str(item.get('source', '')) for item in rows[:3]]}})
    context: list[dict] = []
    total_chars = 0
    for item in rows[:3]:
        rel = str(item.get('source', '') or '')
        read_result = knowledge_base_read(rel)
        audit_events.append({'event_type': 'qqma_knowledge_read_called', 'payload': {'source': rel}})
        if not isinstance(read_result, dict) or not bool(read_result.get('ok')):
            error = ((read_result or {}).get('error', {}) if isinstance(read_result, dict) else {}) if isinstance(read_result, dict) else {}
            audit_events.append({'event_type': 'qqma_knowledge_tool_error', 'payload': {'stage': 'read', 'code': str((error or {}).get('code', 'read_failed') or 'read_failed'), 'source': rel}})
            continue
        body = str(read_result.get('content', '') or '')
        cleaned_body, removed_lines = _clean_knowledge_snippet(body)
        snippet = str(item.get('snippet', '') or '')
        merged = (snippet + '\n' + cleaned_body[:1200]).strip()[:1400]
        safe_source = str(read_result.get('source', rel) or rel)
        total_chars += len(merged)
        context.append({
            'source': safe_source,
            'short_title': str(item.get('title', '') or _friendly_doc_title(safe_source)),
            'title': str(item.get('title', '') or _friendly_doc_title(safe_source)),
            'snippet': snippet[:420],
            'cleaned_snippet': merged,
            'score': int(item.get('score', 0) or 0),
            'removed_metadata_lines': removed_lines,
            'query': str(content or '')[:120],
        })
        if total_chars >= 3000:
            break
    return context[:3], audit_events, status


def build_knowledge_context(content: str) -> tuple[list[dict], list[dict], str]:
    audit_events: list[dict] = []
    text = _normalize_command_text(content)
    kb_cfg = _knowledge_mode_cfg()
    if str(kb_cfg.get('mode', '')) == 'qqagent_vector_retrieval':
        audit_events.append({'event_type': 'kb_search_started', 'payload': {'query': text[:120]}})
        result = search_knowledge_base(text, load_config())
        audit_events.append({'event_type': 'kb_query_normalized', 'payload': {'normalized_query': str(result.get('normalized_query', ''))[:120]}})
        audit_events.append({'event_type': 'kb_embedding_backend', 'payload': {'embedding_backend': str(result.get('embedding_backend', 'lexical_only')), 'vector_available': bool(result.get('vector_available', False))}})
        rows = result.get('results', []) if isinstance(result, dict) else []
        audit_events.append({'event_type': 'kb_candidate_count', 'payload': {'count': len(rows)}})
        if not rows:
            audit_events.append({'event_type': 'kb_search_miss', 'payload': {'query': text[:120]}})
            return [], audit_events, 'qqagent-vector'
        total_chars = 0
        context = []
        for row in rows:
            snippet = str(row.get('snippet', '') or '')
            if not snippet:
                continue
            projected = total_chars + len(snippet)
            if projected > KNOWLEDGE_CONTEXT_MAX_CHARS:
                break
            total_chars = projected
            context.append({'source': str(row.get('source', '') or ''), 'short_title': str(row.get('title', '') or ''), 'title': str(row.get('title', '') or ''), 'heading': str(row.get('heading', '') or ''), 'snippet': snippet, 'cleaned_snippet': snippet, 'query': text[:120], 'score': row.get('score', 0), 'matched_fields': row.get('matched_fields', []), 'source_type': row.get('source_type', 'content')})
        audit_events.append({'event_type': 'kb_rerank_done', 'payload': {'count': len(context)}})
        audit_events.append({'event_type': 'kb_mmr_applied', 'payload': {'enabled': bool(kb_cfg.get('enable_mmr', True))}})
        audit_events.append({'event_type': 'kb_search_hit', 'payload': {'count': len(context)}})
        audit_events.append({'event_type': 'kb_context_attached', 'payload': {'count': len(context), 'chars': total_chars}})
        audit_events.append({'event_type': 'kb_top_sources', 'payload': {'sources': [item['source'] for item in context[:5]]}})
        return context, audit_events, 'qqagent-vector'
    manifest = load_knowledge_manifest()
    manifest_version = str(manifest.get('version', 'empty'))
    _log('knowledge_manifest_version', {'value': manifest_version})
    trigger_details = _knowledge_trigger_details(text)
    if not bool(trigger_details.get('triggered')):
        return [], audit_events, manifest_version
    audit_events.append({'event_type': 'knowledge_retrieval_triggered', 'payload': {'query': text[:120]}})
    audit_events.append({'event_type': 'knowledge_trigger_reason', 'payload': {'query': text[:120], 'mode': trigger_details.get('mode', ''), 'matched_terms': trigger_details.get('matched_terms', [])[:8]}})
    audit_events.append({'event_type': 'knowledge_trigger_mode', 'payload': {'mode': trigger_details.get('mode', '')}})
    audit_events.append({'event_type': 'knowledge_trigger_matched_terms', 'payload': {'matched_terms': trigger_details.get('matched_terms', [])[:8]}})
    documents = manifest.get('documents', []) if isinstance(manifest.get('documents'), list) else []
    aliases = _load_json(KNOWLEDGE_ALIASES_PATH)
    matched_alias_targets: list[str] = []
    if isinstance(aliases, dict):
        for key, values in aliases.items():
            if key and key in text:
                matched_alias_targets.extend(list(values)[:5])
    if is_knowledge_base_reference_query(text) and not _is_specific_kb_query(text):
        categories: dict[str, list[str]] = {}
        for doc in documents[:50]:
            if not isinstance(doc, dict):
                continue
            category = str(doc.get('category', 'root') or 'root')
            categories.setdefault(category, []).append(str(doc.get('title', ''))[:40])
        lines = []
        for category, titles in list(categories.items())[:6]:
            lines.append(f"{category}: {'、'.join(titles[:4])}")
        snippet = '当前知识库主要收录：' + '；'.join(lines)
        context = [{'source': 'knowledge_base/manifest.json', 'snippet': snippet[:KNOWLEDGE_SNIPPET_MAX_CHARS], 'query': text[:120], 'score': 999}]
        audit_events.append({'event_type': 'local_knowledge_search_hit', 'payload': {'count': 1}})
        audit_events.append({'event_type': 'knowledge_context_attached', 'payload': {'count': 1, 'chars': len(snippet)}})
        audit_events.append({'event_type': 'knowledge_context_sources', 'payload': {'sources': ['knowledge_base/manifest.json']}})
        return context, audit_events, manifest_version
    query_title = _extract_query_title(text)
    exact_title_mode = bool(query_title)
    scored: list[tuple[int, dict, str, str, int]] = []
    for doc in documents:
        if not isinstance(doc, dict):
            continue
        path = KNOWLEDGE_BASE_DIR / str(doc.get('path', ''))
        if not path.exists() or path.suffix.lower() not in {'.md', '.txt', '.json'}:
            continue
        raw = path.read_text(encoding='utf-8', errors='ignore')
        cleaned_body, removed_lines = _clean_knowledge_snippet(raw)
        tokens = list(doc.get('keywords', []) or []) + list(doc.get('aliases', []) or []) + matched_alias_targets
        score = 0
        path_text = str(doc.get('path', '') or '')
        title_text = str(doc.get('title', '') or '')
        base_name = Path(path_text).name
        if 'ironblood_ingest_draft' in path_text or 'classification' in path_text or 'index' in path_text or 'manifest' in path_text:
            score -= 80
        if path_text.endswith(('manifest.json', 'aliases.json')):
            score -= 120
        if any(seg in path_text for seg in ['groups/ironblood_library', 'legion/ironblood_library', 'rules/ironblood_library']):
            score += 40
        if exact_title_mode:
            if query_title in title_text or query_title in base_name:
                score += 100
            if query_title in base_name:
                score += 60
            if query_title and query_title not in title_text and query_title not in base_name:
                score -= 80
        if _query_prefers_title_match(text, title_text):
            score += 120
        if '铁血编年史' in title_text:
            score += 60
        if '军团发展战略' in title_text:
            score += 60
        if '铁血信条' in title_text:
            score += 60
        search_body = cleaned_body or raw
        for token in tokens:
            lowered = str(token or '').lower().strip()
            if not lowered:
                continue
            if lowered in str(doc.get('title', '')).lower():
                score += 8
            count = search_body.lower().count(lowered)
            if count:
                score += min(count, 5) * 3
        if score <= 0:
            continue
        snippet = search_body[:KNOWLEDGE_SNIPPET_MAX_CHARS]
        best_pos = len(search_body)
        for token in tokens + [text, title_text]:
            pos = search_body.lower().find(str(token or '').lower())
            if pos >= 0 and pos < best_pos:
                best_pos = pos
        if best_pos != len(search_body):
            start = max(0, best_pos - 120)
            end = min(len(search_body), best_pos + 520)
            snippet = search_body[start:end]
        snippet = ' '.join(snippet.split())[:KNOWLEDGE_SNIPPET_MAX_CHARS]
        scored.append((score, doc, snippet, cleaned_body[:KNOWLEDGE_SNIPPET_MAX_CHARS], removed_lines))
    scored.sort(key=lambda item: (-item[0], len(str(item[1].get('path', '')))))
    if exact_title_mode:
        filtered = []
        for item in scored:
            doc = item[1]
            path_text = str(doc.get('path', '') or '')
            title_text = str(doc.get('title', '') or '')
            base_name = Path(path_text).name
            if query_title in title_text or query_title in base_name:
                filtered.append(item)
        if filtered:
            scored = filtered
    context: list[dict] = []
    total_chars = 0
    removed_total = 0
    for score, doc, snippet, cleaned_body, removed_lines in scored[:3]:
        source = _safe_kb_path(str(doc.get('path', '')))
        short_title = _friendly_doc_title(str(doc.get('title', '') or doc.get('path', '')))
        projected = total_chars + len(short_title) + len(snippet)
        if projected > KNOWLEDGE_CONTEXT_MAX_CHARS:
            break
        total_chars = projected
        removed_total += int(removed_lines)
        context.append({'source': source, 'short_title': short_title, 'snippet': snippet, 'cleaned_snippet': cleaned_body or snippet, 'query': text[:120], 'score': score})
    if context:
        audit_events.append({'event_type': 'knowledge_context_cleaned', 'payload': {'count': len(context)}})
        audit_events.append({'event_type': 'removed_metadata_lines_count', 'payload': {'count': removed_total}})
        audit_events.append({'event_type': 'local_knowledge_search_hit', 'payload': {'count': len(context)}})
        audit_events.append({'event_type': 'knowledge_memory_hit', 'payload': {'count': len(context)}})
        audit_events.append({'event_type': 'knowledge_context_attached', 'payload': {'count': len(context), 'chars': total_chars}})
        audit_events.append({'event_type': 'knowledge_context_sources', 'payload': {'sources': [item['source'] for item in context]}})
        return context, audit_events, manifest_version
    audit_events.append({'event_type': 'knowledge_memory_miss', 'payload': {'reason': 'no_local_results'}})
    return [], audit_events, manifest_version


def generate_reply(content: str, recent: list[dict], user_id: str, group_id: str, search_context: dict | None = None, debug_backend: str = '', debug_skip_cache: bool = False, debug_force_persistent_fail: bool = False) -> tuple[str, list[dict]]:
    audit_events: list[dict] = []
    audit_events.append({'event_type': 'manager_mode_inprocess', 'payload': {'mode': 'inprocess'}})

    persona_intent = is_persona_question(content)
    if persona_intent:
        audit_events.append({'event_type': 'persona_intent_detected', 'payload': {'content': str(content or '')[:120]}})
        audit_events.append({'event_type': 'bypass_fast_path_for_persona', 'payload': {'content': str(content or '')[:120]}})
    audit_events.append({'event_type': 'fast_path_checked', 'payload': {'content': str(content or '')[:80]}})
    fast_reply, fast_kind = _fast_path_reply(content)
    if fast_reply:
        audit_events.append({'event_type': 'fast_path_hit', 'payload': {'kind': fast_kind}})
        audit_events.append({'event_type': 'fast_path_reply', 'payload': {'kind': fast_kind, 'reply': fast_reply}})
        return fast_reply, audit_events

    task_type = classify_task_type(content)
    if task_type == 'unsafe':
        return '我不能提供这类信息喵。', audit_events

    if task_type == 'persona_memory_command':
        ok, reply = apply_persona_memory_command(content, user_id, group_id)
        if reply == '__manual_update_required__':
            if str(user_id or '') != MASTER_USER_ID:
                return '这个指令暂时只给主人开放喵。', audit_events
            update_persona_memory(recent, group_id, user_id)
            return '我刚整理了一下这个群的风格记忆喵。', audit_events
        if reply == '__manual_knowledge_rebuild__':
            if str(user_id or '') != MASTER_USER_ID:
                return '这个指令暂时只给主人开放喵。', audit_events
            manifest = rebuild_knowledge_manifest()
            kb_stats = rebuild_kb_index(load_config())
            count = len(manifest.get('documents', []) or [])
            return f"知识库索引已重建喵，共收录 {count} 个文档，{kb_stats.get('chunks_indexed', 0)} 个片段。", audit_events
        return reply, audit_events

    update_persona_memory(recent, group_id, user_id)
    memory = build_memory_context(user_id, group_id)
    knowledge_mode = _knowledge_mode()
    audit_events.append({'event_type': 'before_kb_precheck', 'payload': {'query': str(content or '')[:120]}})
    if str(group_id or '').strip() and _looks_like_knowledge_query_for_gate(content) and not is_feature_enabled(group_id, 'knowledge'):
        audit_events.append({'event_type': 'knowledge_feature_denied', 'payload': {'group_id': str(group_id or ''), 'query': str(content or '')[:120], 'stage': 'precheck'}})
        return '该群暂未开启知识库功能喵。', audit_events
    trigger_details = _knowledge_trigger_details(content)
    is_knowledge_query = bool(trigger_details.get('triggered'))
    if is_knowledge_query and str(group_id or '').strip() and not is_feature_enabled(group_id, 'knowledge'):
        audit_events.append({'event_type': 'knowledge_feature_denied', 'payload': {'group_id': str(group_id or ''), 'query': str(content or '')[:120]}})
        return '该群暂未开启知识库功能喵。', audit_events
    if is_knowledge_query:
        audit_events.append({'event_type': 'knowledge_retrieval_triggered', 'payload': {'query': str(content or '')[:120]}})
        audit_events.append({'event_type': 'knowledge_trigger_mode', 'payload': {'mode': trigger_details.get('mode', '')}})
        audit_events.append({'event_type': 'knowledge_trigger_matched_terms', 'payload': {'matched_terms': trigger_details.get('matched_terms', [])[:8]}})
    else:
        audit_events.append({'event_type': 'knowledge_retrieval_not_triggered', 'payload': {'reason': 'trigger_miss', 'query': str(content or '')[:120]}})
    audit_events.append({'event_type': 'after_kb_precheck', 'payload': {'triggered': is_knowledge_query, 'mode': trigger_details.get('mode', '')}})
    native_tool_status: dict[str, Any] = {'available': False, 'called': False, 'error': '', 'hit': False}
    qqagent_retrieval_enabled = bool(_knowledge_mode_cfg().get('qqagent_retrieval_enabled', True))
    answer_draft_enabled = bool(_knowledge_mode_cfg().get('answer_draft_enabled', True))
    source_facts_enabled = bool(_knowledge_mode_cfg().get('source_facts_enabled', True))
    knowledge_context: list[dict] = []
    knowledge_events: list[dict] = []
    manifest_version = knowledge_mode
    if is_knowledge_query and knowledge_mode in {'qqmanager_only', 'native_tool'}:
        effective_task_type = 'knowledge_native'
        audit_events.append({'event_type': 'knowledge_pass_through_to_manager', 'payload': {'knowledge_mode': knowledge_mode, 'task_type': effective_task_type, 'qqagent_retrieval_used': False}})
    elif is_knowledge_query and knowledge_mode in {'qqmanager_tool', 'hybrid'} and qqagent_retrieval_enabled:
        knowledge_context, knowledge_events, native_tool_status = _kb_native_search_context(content)
        manifest_version = 'native-tool' if native_tool_status.get('called') else manifest_version
        if knowledge_context:
            audit_events.append({'event_type': 'knowledge_answer_used_native_tool', 'payload': {'mode': knowledge_mode, 'count': len(knowledge_context)}})
        elif knowledge_mode == 'hybrid' and bool(_knowledge_mode_cfg().get('fallback_to_qqagent_search', True)):
            fallback_context, fallback_events, fallback_manifest_version = build_knowledge_context(content)
            knowledge_context = fallback_context
            knowledge_events.extend(fallback_events)
            manifest_version = fallback_manifest_version
            audit_events.append({'event_type': 'knowledge_answer_fallback_to_qqagent', 'payload': {'mode': knowledge_mode, 'reason': native_tool_status.get('error') or 'miss'}})
    elif qqagent_retrieval_enabled:
        knowledge_context, knowledge_events, manifest_version = build_knowledge_context(content)
    audit_events.extend(knowledge_events)

    listing_reply = ''
    listing_events = []
    if knowledge_mode != 'native_tool':
        listing_reply, listing_events = build_knowledge_base_listing_reply(content)
        if listing_events:
            audit_events.extend(listing_events)
        if listing_reply and not knowledge_context:
            return listing_reply, audit_events
    if knowledge_context and _is_specific_kb_query(content):
        audit_events.append({'event_type': 'kb_context_pipeline_forced', 'payload': {'query': str(content or '')[:120], 'forced': True}})
    cache_hash = None
    answer_draft = ''
    mode = str(_knowledge_answer_cfg().get('mode', 'draft_then_rewrite') or 'draft_then_rewrite')
    effective_task_type = 'knowledge_native' if is_knowledge_query and knowledge_mode in {'qqmanager_only', 'native_tool'} else task_type
    source_facts: list[dict] = []
    if knowledge_context and knowledge_mode != 'native_tool':
        audit_events.append({'event_type': 'kb_pipeline_marker', 'payload': {'kb_pipeline_version': KB_PIPELINE_VERSION, 'router_module': 'qq_agent_service.app.router', 'manager_core_module': 'qq_agent_service.app.manager_core', 'knowledge_base_module': 'qq_agent_service.app.knowledge_base', 'manager_core_file': Path(__file__).name, 'query': str(content or '')[:120]}})
        if source_facts_enabled:
            source_facts = _extract_source_evidence(knowledge_context, content)
        answer_draft = build_answer_draft(content, knowledge_context) if answer_draft_enabled else ''
        effective_task_type = 'knowledge_answer' if not is_knowledge_base_reference_query(content) else task_type
        audit_events.append({'event_type': 'route_selected', 'payload': {'route': 'persistent_knowledge_answer' if knowledge_context else 'default'}})
        audit_events.append({'event_type': 'knowledge_context_present', 'payload': {'count': len(knowledge_context)}})
        audit_events.append({'event_type': 'knowledge_answer_mode', 'payload': {'task_type': effective_task_type}})
        audit_events.append({'event_type': 'knowledge_context_sources', 'payload': {'sources': [item.get('source', '') for item in knowledge_context[:3]]}})
        if source_facts:
            audit_events.append({'event_type': 'source_facts_extracted', 'payload': {'matched_sources': source_facts[:3]}})
            audit_events.append({'event_type': 'source_facts_attached', 'payload': {'count': len(source_facts)}})
        if answer_draft:
            audit_events.append({'event_type': 'knowledge_answer_draft_created', 'payload': {'chars': len(answer_draft)}})
    payload = {
        'content': content,
        'raw_content': content,
        'debug_backend': debug_backend if debug_backend in {'persistent', 'cli'} else '',
        'debug_force_persistent_fail': bool(debug_force_persistent_fail),
        'content_length': len(str(content or '').strip()),
        'conversation_context': {'recent': recent[-1:] if task_type == 'persona' else recent[-3:], 'summary': ''},
        'user': {'user_id': user_id, 'role': 'user'},
        'group': {'group_id': group_id, 'allowed': True},
        'task_type': effective_task_type,
        'memory': {'persona_context': memory.get('persona_context', '')},
        'search_context': search_context or None,
        'knowledge_context': knowledge_context if (qqagent_retrieval_enabled and knowledge_mode != 'native_tool') else [],
        'answer_draft': answer_draft if (answer_draft_enabled and knowledge_mode != 'native_tool') else '',
        'knowledge_memory_miss': False if knowledge_mode in {'qqmanager_only', 'native_tool'} else (knowledge_retrieval_required(content) and not bool(knowledge_context)),
        'knowledge_mode': knowledge_mode,
        'knowledge_native_tool_expected': bool(is_knowledge_query and knowledge_mode == 'native_tool') if knowledge_mode in {'qqmanager_only', 'native_tool'} else bool(is_knowledge_query and knowledge_mode in {'qqmanager_tool', 'hybrid'}),
        'knowledge_native_tool_status': native_tool_status,
        'source_facts': source_facts if knowledge_mode != 'native_tool' else [],
        'answer_constraints': {
            'must_use_knowledge_context': bool(knowledge_context) and knowledge_mode != 'native_tool',
            'must_not_contradict_source_facts': bool(source_facts) and knowledge_mode != 'native_tool',
            'no_external_homonym': bool(knowledge_context) or bool(is_knowledge_query),
        },
    }
    if task_type == 'persona':
        audit_events.append({'event_type': 'routed_to_persona_manager', 'payload': {'task_type': 'persona'}})
        audit_events.append({'event_type': 'persona_context_used', 'payload': {'persona_context': memory.get('persona_context', '')[:200]}})
    timeout_seconds = int(load_config().get('manager', {}).get('timeout_seconds', 60))
    if debug_backend in {'persistent', 'cli'}:
        audit_events.append({'event_type': 'backend_override_applied', 'payload': {'debug_backend': debug_backend, 'task_type': task_type}})
    if knowledge_context and knowledge_mode != 'native_tool':
        audit_events.append({'event_type': 'knowledge_rewrite_started', 'payload': {'mode': mode}})
    if is_knowledge_query:
        audit_events.append({'event_type': 'persistent_called_for_knowledge', 'payload': {'task_type': payload.get('task_type', '') or effective_task_type, 'knowledge_context_attached': bool(knowledge_context and knowledge_mode != 'native_tool')}})
    result = generate_llm_reply(payload, timeout_seconds)
    reply_text = str(result.get('reply', '') or '')
    if knowledge_context and answer_draft_enabled and source_facts_enabled and knowledge_mode != 'native_tool':
        ignored_markers = ['可能指', '有多个指代', '一般来说', '铁血的奥尔芬斯', '小说', '动漫', '影视作品', '泛指']
        draft_keywords = [str(item.get('short_title', '') or item.get('source', '')).split('/')[-1].replace('.md', '')[:20] for item in knowledge_context[:2]]
        contradiction = False
        if source_facts and _is_existence_query(content):
            matched_years = {y for fact in source_facts for y in fact.get('years', [])}
            query_years = set(re.findall(r'20\d{2}', str(content or '')))
            if query_years & matched_years and any(bad in reply_text for bad in ['没有', '未查到', '只查到 2015-2022', '只到 2022', '没有 2024']):
                contradiction = True
                audit_events.append({'event_type': 'source_grounding_contradiction', 'payload': {'query_years': sorted(query_years), 'matched_sources': source_facts[:3], 'reply': reply_text[:200]}})
                result['reply'] = '知识库里有相关记录，但我刚才没有正确引用，需要重新整理一下喵。'
                audit_events.append({'event_type': 'source_grounding_fallback_used', 'payload': {'reply': str(result.get('reply', ''))[:200]}})
        if not contradiction and (any(marker in reply_text for marker in ignored_markers) or _rewrite_leaked_metadata(reply_text) or (draft_keywords and not any(keyword and keyword in reply_text for keyword in draft_keywords))):
            audit_events.append({'event_type': 'knowledge_rewrite_rejected', 'payload': {'markers': [m for m in ignored_markers if m in reply_text], 'draft_keywords': draft_keywords, 'metadata_leak': _rewrite_leaked_metadata(reply_text)}})
            result['reply'] = '知识库里有相关记录，但我刚才没有正确引用，需要重新整理一下喵。'
            audit_events.append({'event_type': 'knowledge_answer_validation_blocked', 'payload': {'reason': 'rewrite_rejected'}})
        else:
            if source_facts:
                audit_events.append({'event_type': 'source_grounding_match', 'payload': {'matched_sources': source_facts[:3]}})
                audit_events.append({'event_type': 'source_grounding_validation_passed', 'payload': {'matched_sources': source_facts[:3]}})
            audit_events.append({'event_type': 'knowledge_rewrite_accepted', 'payload': {'chars': len(str(result.get('reply', '') or ''))}})
            audit_events.append({'event_type': 'knowledge_answer_validated', 'payload': {'valid': True}})
    audit_events.append({'event_type': 'backend_used', 'payload': {'backend_used': result.get('backend_used', ''), 'fallback_used': bool(result.get('fallback_used', False)), 'debug_backend': debug_backend}})
    if len(recent) >= 20:
        update_recent_summary(group_id, user_id, recent)
    if maybe_periodic_long_term_update(group_id, user_id, recent):
        audit_events.append({'event_type': 'long_term_memory_periodic_update', 'payload': {'group_id': group_id, 'user_id': user_id}})
    return str(result.get('reply', '') or FALLBACK_REPLY['reply']), audit_events
