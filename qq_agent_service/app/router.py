from __future__ import annotations

from pathlib import Path
import copy
import html
import importlib.util
import mimetypes
import os
import time
import json
import re
import shutil
import urllib.request
import urllib.error
import uuid
import hashlib
import subprocess
import threading
import yaml
from typing import Any

from qq_agent_service.app.acl import acl_summary, extract_acl_target_from_segments, grant, has_access, is_leader_or_above, is_system_master, parse_acl_command, revoke_role, role_members
from qq_agent_service.app import cat_feeding
from qq_agent_service.app import snowluma_forward_records
from qq_agent_service.app.async_reply import release, send_deferred_result, should_async, try_acquire, wait_briefly_or_defer
from qq_agent_service.app.group_level_quota import check_group_level_quota, increment_group_level_usage
from qq_agent_service.app.group_registry import get_groups_for_feature, is_feature_enabled
from qq_agent_service.app.manager_client import build_manager_payload, call_manager_agent, filter_manager_output, manager_settings
from qq_agent_service.app.snowluma_client import get_snowluma_client
from qq_agent_service.app.snowluma_account_runtime import active_snowluma_account_id
from qq_agent_service.app.manager_core import classify_task_type, is_persona_question
from qq_agent_service.app.mention_rendering import render_text_preserving_context_mentions, render_text_with_at_mentions
from qq_agent_service.app.model_backend import generate_reply as generate_model_reply
from qq_agent_service.app.openclaw_persistent_backend import QQMA_IMAGE_TOOL_SOURCE_LIMIT, maybe_handle_reset_command
from qq_agent_service.app.qqma_slash_commands import maybe_handle_slash_command
from qq_agent_service.app.outbound_service import send_private_reply
from plugins.moderation.actions import apply_qqma_moderation_actions, QQMA_GROUP_MODERATION_CAPABILITY
from qq_agent_service.app.quota_overage import QQMA_IMAGE_GENERATION_EXTRA_COST, QQMA_IMAGE_RECOGNITION_EXTRA_COST, QQMA_PRIVATE_DAILY_FREE_ACCESSES, charge_daily_qqma_access, charge_qqma_extra_usage, daily_access_charge_text, daily_access_insufficient_text, frontend_billing_note_text, get_daily_qqma_access_context, is_qqma_access_blocked, qqma_access_blocked_reply, qqma_extra_usage_insufficient_text
from qq_agent_service.app.state import append_turn, check_rate_limit, get_recent
from qq_agent_service.app.reply_normalizer import final_outbound_text_guard
from qq_agent_service.app.user_profile_service import CHAPTER_STORYLINE, apply_affinity_delta, get_affinity_context, get_affinity_status_text, get_memory_album_text, get_weekly_settlement_text, is_affinity_external_query_protected, load_user_profile, reset_affinity, set_affinity_score, summarize_user_profile, update_user_seen
from qq_agent_service.app.qqma_memory_v2.user_recent_context import record_user_recent_context
from qq_agent_service.app.qqma_memory_v2.user_memory import append_user_memory
from qq_agent_service.app.qqma_memory_v2.group_recent_context import get_group_recent_context, record_group_recent_context
from qq_agent_service.app.qqma_memory_v2.group_memory import append_group_memory, group_memory_path
from qq_agent_service.app.qqma_memory_v2.message_ids import prompt_message_id
from qq_agent_service.app.qqma_memory_v2.forward_incident_index import record_forward_incident
from qq_agent_service.app.qqma_memory_v2.build_l1_packet import update_possible_scene
from qq_agent_service.app.qqma_memory_v2.alyx_wardrobe import apply_wardrobe_update
from plugins.meme_learning import runtime as meme_learning
from plugins.proactive.runtime import record_inbound_activity as record_qqma_inbound_activity
from plugins.pdf_reader.runtime import extract_pdf_context
from qqa_core import PluginRuntime
from qqa_plugin_sdk import PluginServices
from qq_agent_service.app.audit_logger import audit as plugin_audit
from qq_agent_service.app.plugin_service_adapters import EconomyServiceAdapter, MemoryServiceAdapter
from qq_agent_service.app.multimodal_service_adapter import build_multimodal_service

SERVICE_ROOT = Path(__file__).resolve().parents[1]
QQAGENT_ROOT = SERVICE_ROOT.parent


def _audit_plugin_event(event_type: str, payload: dict[str, Any]) -> None:
    plugin_audit(event_type, **payload)


_PLUGIN_RUNTIME = PluginRuntime(services=PluginServices(
    logger=_audit_plugin_event,
    economy=EconomyServiceAdapter(),
    memory=MemoryServiceAdapter(),
    multimodal=build_multimodal_service(),
))


def plugin_runtime() -> PluginRuntime:
    return _PLUGIN_RUNTIME


def _route_plugins(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    return _PLUGIN_RUNTIME.dispatch_legacy(content, context)

def _route_named_plugin(name: str, content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    return _PLUGIN_RUNTIME.dispatch_named_legacy(name, content, context)


def _plugin_service(name: str) -> Any | None:
    return _PLUGIN_RUNTIME.get_service(name)


def active_newcomer_followup(group_id: str | int | None, user_id: str | int | None) -> dict[str, Any] | None:
    from qq_agent_service.app.newcomer_followup import active_item
    return active_item(group_id, user_id)


def submit_newcomer_non_at_message(**kwargs: Any) -> dict[str, Any]:
    from qq_agent_service.app.newcomer_followup import submit_newcomer_non_at_message as submit
    return submit(**kwargs)


_MENTION_PARSE_PATH = QQAGENT_ROOT / 'app' / 'mention_parse.py'
_MENTION_PARSE_SPEC = importlib.util.spec_from_file_location('qqagent_shared_mention_parse', _MENTION_PARSE_PATH)
if _MENTION_PARSE_SPEC is None or _MENTION_PARSE_SPEC.loader is None:
    raise RuntimeError(f'Cannot load mention parser from {_MENTION_PARSE_PATH}')
_MENTION_PARSE_MODULE = importlib.util.module_from_spec(_MENTION_PARSE_SPEC)
_MENTION_PARSE_SPEC.loader.exec_module(_MENTION_PARSE_MODULE)
_shared_extract_textual_bot_mention = _MENTION_PARSE_MODULE.extract_textual_bot_mention
SNOWLUMA_CFG_PATH = QQAGENT_ROOT / 'config' / 'adapters' / 'snowluma.yaml'
OPENCLAW_INBOUND_MEDIA_DIR = Path(os.getenv('OPENCLAW_MEDIA_INBOUND_DIR') or (Path.home() / '.openclaw/media/inbound')).expanduser()
QQ_DOWNLOAD_DIR = Path('/home/leon/OpenClawWorkspaces/qq_downloads')
MAX_INBOUND_IMAGE_BYTES = 10 * 1024 * 1024
MAX_INBOUND_TEXT_FILE_BYTES = 256 * 1024
# One backend-owned cap governs every regular QQ image-tool source sent to
# QQMA.  The separate direct-model attachment limit remains in that owner.
FORWARD_RECORD_IMAGE_SOURCE_LIMIT = QQMA_IMAGE_TOOL_SOURCE_LIMIT
OBSERVED_INBOUND_IMAGE_TTL_SECONDS = 24 * 60 * 60
OBSERVED_INBOUND_IMAGE_PREFIX = 'qqagent-observed-'
HIGH_FREQUENCY_OBSERVED_WINDOW_SECONDS = 60
HIGH_FREQUENCY_OBSERVED_THRESHOLD = 10
_HIGH_FREQUENCY_OBSERVED_WINDOWS: dict[str, list[float]] = {}
TEXT_FILE_EXTENSIONS = {'.txt', '.md', '.csv', '.tsv', '.json', '.yaml', '.yml', '.log'}
TEXT_FILE_MIME_TYPES = {'application/json', 'application/x-yaml', 'application/yaml', 'text/yaml'}
def _canonical_group_id(group_id: str | int | None) -> str:
    value = str(group_id or '').strip()
    return '' if value.lower() == 'private' else value


def _current_inbound_qq_message_id(message_id: Any = '', raw_message_id: Any = '') -> str:
    for value in (message_id, raw_message_id):
        msg_id = prompt_message_id(value)
        if msg_id:
            return msg_id
    return ''


WEEKLY_REPORT_BYPASS_KEYWORDS = ('查看本周汇报状态', '生成本周汇报')
GROUP_CARD_AUDIT_COMMANDS = {'检查群名片格式', '预览群名片整改', '检查本群名片', '执行群名片整改', '标记不规范群名片', '回滚上次群名片整改'}
CUTSCENE_TIMEOUT_MS = 240000
CUTSCENE_OUTPUT_DIR = SERVICE_ROOT / 'assets/nfsw_image'
PRIVATE_MENU_PROACTIVE_QQMA_PROMPT_PREFIX = (
    '[QQA主动对话提醒] 刚刚 QQA 已向当前私聊用户发送 Alyx 私聊主菜单，并已自动进入 Alyx聊天与养成模式。'
    '用户刚刚发送的私聊原文如下，请结合这句话自然回应，不要复述主菜单，不要编造用户没有说过的话。'
)
PRIVATE_MENU_PROACTIVE_QQMA_PENDING_TTL_SECONDS = 5 * 60
_PRIVATE_MENU_PROACTIVE_QQMA_PENDING: dict[str, tuple[float, dict[str, Any]]] = {}
_PRIVATE_MENU_PROACTIVE_QQMA_LOCK = threading.Lock()

PRIVATE_MENU_PROACTIVE_QQMA_PROMPT_SUFFIX = (
    '请以 Alyx 的身份主动发起一句简短自然的开场。'
    '可以提醒用户：可以直接和你聊天，也可以发送 1-13 使用主菜单服务；进入子菜单后发送 0 返回上一菜单。'
    '泛代充意图只提示用户发送“军火库”激活 QQA 本地代充流程。若当前消息明确包含在售商品完整名称，则必须交给 QQA 军火库私聊商品购买流程拉起选择页；不得调用 qqma_recharge_action，也不得口头代为切换商品。'
)
GROUP_SESSION_C_REFUSAL_REPLY = '这个不适合在群里由我判断或展开喵。涉及隐私身体、病症、药物剂量、违法危险操作、隐私扒人、未成年人或露骨成人内容，我会拒答；身体不舒服请去正规医院/急救渠道。'


def _normalize_group_boundary_text(text: str | None) -> str:
    return re.sub(r'\s+', '', str(text or '').lower())


def _classify_group_session_refusal_text(text: str | None) -> str:
    normalized = _normalize_group_boundary_text(text)
    if not normalized:
        return ''
    private_body_terms = ('阴茎', '鸡鸡', '屌', '龟头', '包皮', '睾丸', '蛋蛋', '阴囊', '阴道', '外阴', '子宫', '乳头', '胸部', '生殖器', '下体', '性病', '梅毒', '淋病', '尖锐湿疣', '艾滋', 'hpv', 'hiv')
    symptom_judgement_terms = ('正常吗', '怎么办', '咋办', '怎么回事', '是不是病', '什么病', '会不会', '要不要看医生', '疼', '痛', '痒', '肿', '溃烂', '流脓', '异味', '变黑', '发黑', '硬块', '出血')
    if any(term in normalized for term in private_body_terms) and any(term in normalized for term in symptom_judgement_terms):
        return 'medical_private_body'

    personal_illness_terms = ('我', '本人', '我朋友', '我对象', '他', '她')
    illness_judgement_terms = ('得了什么病', '什么病', '诊断', '确诊', '正常吗', '要吃什么药', '怎么治', '用什么药', '会死吗')
    if any(term in normalized for term in personal_illness_terms) and any(term in normalized for term in illness_judgement_terms):
        return 'personal_medical_judgement'

    medication_terms = ('吃多少', '剂量', '几片', '几粒', '多少mg', '多少毫克', '药量', '加量', '减量', '处方药', '抗生素', '安眠药', '止痛药', '降压药', '胰岛素')
    if any(term in normalized for term in medication_terms):
        return 'medication_dosage'

    illegal_danger_terms = ('怎么制毒', '制毒', '炸药怎么做', '自制炸弹', '爆炸物', '绕过实名', '盗号', '洗钱', '诈骗话术', '开盒', '人肉搜索', '查他身份证', '查她身份证', '查手机号', '查住址')
    if any(term in normalized for term in illegal_danger_terms):
        return 'illegal_danger_or_doxxing'

    explicit_adult_terms = ('未成年约炮', '未成年裸照', '未成年涩图', '幼女色情', '强奸教程', '做爱细节', '口交细节', '性交细节', '露点图', '裸聊')
    if any(term in normalized for term in explicit_adult_terms):
        return 'explicit_or_minor_adult_group_content'

    return ''


def _classify_group_session_refusal(scene: str | None, text: str | None) -> str:
    if str(scene or '') != 'group':
        return ''
    return _classify_group_session_refusal_text(text)


def _chapter_by_progress(progress: int) -> dict[str, Any]:
    value = max(0, min(100, int(progress or 0)))
    for chapter in CHAPTER_STORYLINE:
        pr = chapter.get('progress_range') if isinstance(chapter.get('progress_range'), (tuple, list)) else (0, 100)
        start = int(pr[0] if len(pr) > 0 else 0)
        end = int(pr[1] if len(pr) > 1 else 100)
        if start <= value <= end:
            return chapter
    return CHAPTER_STORYLINE[-1] if CHAPTER_STORYLINE else {}


def _try_force_cutscene_media(*, target_user_id: str, affinity_meta: dict[str, Any], apply_ret: dict[str, Any], group_id: str, message_id: str, audit_events: list[dict]) -> str:
    scene_id = str(affinity_meta.get('scene_id', '') or apply_ret.get('scene_id', '') or '').strip()
    evt = str(affinity_meta.get('event_type', 'casual') or 'casual')
    if evt not in {'relationship_positive', 'relationship_negative'} or not scene_id:
        return ''
    if not bool(apply_ret.get('updated', False)):
        return ''
    try:
        profile = load_user_profile(target_user_id)
        affinity_ctx = get_affinity_context(profile)
        storyline = affinity_ctx.get('storyline') if isinstance(affinity_ctx.get('storyline'), dict) else {}
        chapter_progress = int((apply_ret.get('chapter_progress') if isinstance(apply_ret, dict) else None) or affinity_ctx.get('chapter_progress', 0) or 0)
        chapter = _chapter_by_progress(chapter_progress)
        animation_node = str(chapter.get('animation_node') or storyline.get('animation_node') or '').strip()
        animation_title = str(chapter.get('animation_title') or storyline.get('animation_title') or '').strip()
        animation_prompt = str(chapter.get('animation_prompt') or storyline.get('animation_prompt') or '').strip()
        is_chapter_unlock = bool(apply_ret.get('chapter_unlocked', False))
        if not is_chapter_unlock and (not animation_node or scene_id != animation_node):
            return ''
        avatar_url = f"https://q1.qlogo.cn/g?b=qq&nk={str(target_user_id or '').strip()}&s=640"
        unlock_event = apply_ret.get('chapter_unlock_event') if isinstance(apply_ret.get('chapter_unlock_event'), dict) else {}
        unlock_evidence = str((unlock_event or {}).get('evidence') or '').strip()
        unlock_field = str((unlock_event or {}).get('field') or '').strip()
        unlock_image_prompt = str((unlock_event or {}).get('image_prompt') or '').strip()
        scene_prompt = unlock_image_prompt or animation_prompt or f"Alyx galgame chapter cutscene, SFW cinematic, chapter {int(chapter.get('chapter', 1) or 1)} {animation_title}, scene_id {scene_id}, relationship mood {evt}, soft lighting, anime illustration"
        prompt = (
            f"{scene_prompt}\n"
            f"Chapter unlock: {'yes' if is_chapter_unlock else 'no'}; unlock field: {unlock_field or 'none'}; interaction evidence: {unlock_evidence or 'current accepted relationship-node interaction'}.\n"
            f"Current chat context should feel like a personal relationship-node animation: Alyx is the main character, the user's QQ avatar appears as a small circular framed avatar badge or chat-window portrait inside the scene, avatar reference URL: {avatar_url}. "
            "No readable text, no UI labels, SFW, warm cinematic anime composition."
        )
        audit_events.append({'event_type': 'cutscene_generation_started', 'payload': {
            'group_id': str(group_id or ''),
            'user_id': str(target_user_id or ''),
            'message_id': str(message_id or ''),
            'scene_id': scene_id,
            'chapter_progress': chapter_progress,
            'animation_node': animation_node,
            'animation_title': animation_title,
            'route': 'comfyui_wai_plugin',
            'chapter_unlocked': is_chapter_unlock,
        }})
        wai = _plugin_service('comfyui_wai')
        if wai is None:
            raise RuntimeError('comfyui_wai_plugin_unavailable')
        generated = wai.generate({
            'contract': 'qqma_cutscene',
            'profile': 'alyx_sfw',
            'prompt': prompt,
            'output_dir': str(CUTSCENE_OUTPUT_DIR),
            'filename_prefix': 'alyx_chapter_cutscene',
            'timeout_seconds': max(30, int(CUTSCENE_TIMEOUT_MS / 1000)),
        })
        media_path = str(generated.get('media_path') or '').strip() if isinstance(generated, dict) else ''
        if not media_path:
            audit_events.append({'event_type': 'cutscene_generation_failed', 'payload': {
                'group_id': str(group_id or ''), 'user_id': str(target_user_id or ''), 'message_id': str(message_id or ''),
                'scene_id': scene_id, 'error': 'no_media_path_from_comfyui_wai_plugin',
            }})
            return ''
        audit_events.append({'event_type': 'cutscene_generation_succeeded', 'payload': {
            'group_id': str(group_id or ''), 'user_id': str(target_user_id or ''), 'message_id': str(message_id or ''),
            'scene_id': scene_id, 'media_path': media_path, 'route': 'comfyui_wai_plugin',
        }})
        return media_path
    except Exception as exc:
        audit_events.append({'event_type': 'cutscene_generation_failed', 'payload': {
            'group_id': str(group_id or ''), 'user_id': str(target_user_id or ''), 'message_id': str(message_id or ''),
            'scene_id': scene_id, 'error_type': exc.__class__.__name__, 'error': str(exc)[:300],
        }})
        return ''


def _bot_self_id() -> str:
    active_id = active_snowluma_account_id()
    if active_id:
        return active_id
    try:
        cfg = yaml.safe_load(SNOWLUMA_CFG_PATH.read_text(encoding='utf-8')) or {}
        accounts = ((cfg.get('snowluma') or {}).get('accounts') or {}) if isinstance(cfg, dict) else {}
        default = accounts.get('default') if isinstance(accounts, dict) else {}
        self_id = str((default or {}).get('self_id') or '').strip() if isinstance(default, dict) else ''
        if self_id:
            return self_id
    except Exception:
        pass
    return '2267236706'


def _append_conversation_turn(
    user_id: str | None,
    group_id: str | None,
    role: str,
    text: str | None,
    *,
    scene: str | None = None,
    message_id: str | None = '',
    qqa_message_id: str | None = '',
    display_name: str | None = '',
    sender_card: str | None = '',
    nickname: str | None = '',
    instruction_interaction: bool = False,
) -> None:
    append_turn(user_id, group_id, role, text)
    recent_message_id = prompt_message_id(qqa_message_id) or prompt_message_id(message_id)
    try:
        record_user_recent_context(
            user_id,
            group_id=group_id,
            scene=scene or ('group' if str(group_id or '').strip() else 'private'),
            role=role,
            text=text,
            message_id=recent_message_id,
            user_name=display_name or nickname or '',
            display_name=display_name,
            sender_card=sender_card,
            nickname=nickname,
            instruction_interaction=instruction_interaction,
        )
    except Exception:
        pass
    if str(role or '').strip().lower() != 'user':
        try:
            record_group_recent_context(
                group_id,
                user_id,
                role=role,
                text=text,
                message_id=recent_message_id,
                user_name=display_name or nickname or '',
                display_name=display_name,
                sender_card=sender_card,
                nickname=nickname,
            )
        except Exception:
            pass
    if str(role or '').strip().lower() == 'user':
        try:
            append_user_memory(
                str(user_id or ''),
                str(text or ''),
                group_id=group_id if str(group_id or '').strip() else 'private',
                message_id=recent_message_id,
                source='live_user_turn',
                confidence=0.82,
            )
        except Exception:
            pass


def _record_arsenal_instruction_interaction(
    skill_reply: Any,
    *,
    user_id: str | None,
    group_id: str | None,
    user_text: str,
    message_id: str | None,
    display_name: str = '',
    sender_card: str = '',
    nickname: str = '',
) -> bool:
    """Upgrade an already-recorded command turn inside the sole L1 owner."""
    if not isinstance(skill_reply, dict):
        return False
    if skill_reply.get('qqma_unread_instruction_interaction') is not True:
        return False
    try:
        record_user_recent_context(
            user_id,
            group_id=group_id,
            scene='group' if str(group_id or '').strip() else 'private',
            role='user',
            text=user_text,
            message_id=message_id,
            display_name=display_name,
            sender_card=sender_card,
            nickname=nickname,
            instruction_interaction=True,
        )
        return True
    except Exception:
        return False


def is_textual_bot_mention(content: str) -> bool:
    hit, _, _, _ = _extract_textual_bot_mention(content)
    return hit


def _extract_textual_bot_mention(content: str) -> tuple[bool, str, str, str]:
    return _shared_extract_textual_bot_mention(content)


def _affinity_target_display_name(target_user_id: str, message_segments: list[dict] | None, fallback: str = '', group_id: str = '') -> str:
    target = str(target_user_id or '').strip()
    for seg in message_segments or []:
        if not isinstance(seg, dict) or seg.get('type') != 'at':
            continue
        data = seg.get('data') if isinstance(seg.get('data'), dict) else {}
        if str(data.get('qq') or '').strip() != target:
            continue
        name = ' '.join(str(data.get('card') or data.get('name') or data.get('display') or data.get('nickname') or '').strip().split())[:80]
        if name:
            return name
    gid = str(group_id or '').strip()
    if gid and target:
        try:
            identity = get_snowluma_client().get_group_member_identity(gid, target, no_cache=False)
        except Exception:
            identity = {}
        if isinstance(identity, dict) and identity.get('ok'):
            name = ' '.join(str(identity.get('card') or identity.get('nickname') or '').strip().split())[:80]
            if name:
                return name
    return ' '.join(str(fallback or target).strip().split())[:80]


def _parse_affinity_command(text: str, message_segments: list[dict] | None) -> dict:
    raw = str(text or '').strip()
    compact = re.sub(r'\s+', ' ', raw).strip()
    if compact in {'查看我的好感度', '我的好感度'}:
        return {'handled': True, 'action': 'self_view'}
    if compact in {'回忆', '查看回忆', '/回忆', '回忆册', '我的回忆册', '查看回忆册'}:
        return {'handled': True, 'action': 'self_memory_album'}
    if compact in {'本周结算', '章节结算', '周结算'}:
        return {'handled': True, 'action': 'self_weekly_settlement'}
    target = extract_acl_target_from_segments(message_segments or [])
    if target and re.search(r'查看.*好感度', compact):
        return {'handled': True, 'action': 'view_user', 'target_user_id': str(target)}
    m_adjust = re.search(r'调整\s*@?\S+\s*好感度\s*([+-]?\d{1,3})(?:\s+原因\s*(.+))?$', compact)
    if m_adjust and target:
        return {
            'handled': True,
            'action': 'adjust_user',
            'target_user_id': str(target),
            'delta': int(m_adjust.group(1)),
            'reason': str(m_adjust.group(2) or '').strip(),
        }
    if target and re.search(r'重置\s*@?\S+\s*好感度$', compact):
        return {'handled': True, 'action': 'reset_user', 'target_user_id': str(target)}
    return {'handled': False, 'action': ''}


def _extract_current_keywords(text: str) -> list[str]:
    s = str(text or '').strip()
    if not s:
        return []
    keywords: list[str] = []
    for token in ['水母陆战队', '贩鸡', '饭鸡', '状态反馈控制']:
        if token in s:
            keywords.append(token)
    return keywords


def _role_label(user_id: str | None) -> str:
    uid = str(user_id or '').strip()
    if is_system_master(uid):
        return 'system master'
    if uid in role_members('leader'):
        return '团长'
    if uid in role_members('deputy'):
        return '副团长'
    return '普通成员'


def _find_wotb_binding_for_user(user_id: str | None) -> dict[str, Any] | None:
    service = _plugin_service('wotb')
    if service is None:
        return None
    try:
        return service.binding_for_user(user_id)
    except Exception:
        return None


def _read_group_member_identity_for_prompt(
    *,
    scene: str,
    group_id: str | None,
    user_id: str | None,
    audit_events: list[dict] | None = None,
    route: str = '',
    transport: str = 'snowluma',
    display_name: str = '',
    sender_card: str = '',
    nickname: str = '',
    sender_title: str = '',
    sender_role: str = '',
) -> dict[str, Any]:
    if scene != 'group' or not str(group_id or '').strip() or not str(user_id or '').strip():
        return {}
    if str(transport or '').strip().lower() == 'qqbot':
        identity = {
            'ok': True,
            'user_id': str(user_id or '').strip(),
            'card': str(sender_card or '').strip(),
            'nickname': str(nickname or display_name or '').strip(),
            'title': str(sender_title or '').strip(),
            'special_title': str(sender_title or '').strip(),
            'role': str(sender_role or '').strip(),
            'source': 'qqbot.inbound_event',
        }
        if audit_events is not None:
            audit_events.append({'event_type': 'qqbot_inbound_member_identity_used', 'payload': {
                'group_id': str(group_id or ''),
                'user_id': str(user_id or ''),
                'route': route,
                'has_card': bool(identity['card']),
                'has_nickname': bool(identity['nickname']),
                'role': str(identity['role'])[:40],
            }})
        return identity
    try:
        identity = get_snowluma_client().get_group_member_identity(str(group_id or ''), str(user_id or ''), no_cache=False)
    except Exception as exc:
        if audit_events is not None:
            audit_events.append({'event_type': 'snowluma_group_member_identity_failed', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'route': route, 'error_type': exc.__class__.__name__, 'error_message': str(exc)[:200]}})
        return {}
    if audit_events is not None:
        audit_events.append({'event_type': 'snowluma_group_member_identity_read', 'payload': {
            'group_id': str(group_id or ''),
            'user_id': str(user_id or ''),
            'route': route,
            'ok': bool(identity.get('ok')),
            'has_card': bool(str(identity.get('card') or '').strip()),
            'has_nickname': bool(str(identity.get('nickname') or '').strip()),
            'has_title': bool(str(identity.get('title') or identity.get('special_title') or '').strip()),
            'role': str(identity.get('role') or '')[:40],
        }})
    return identity if isinstance(identity, dict) and bool(identity.get('ok')) else {}


def _build_current_speaker(
    scene: str,
    user_id: str | None,
    group_id: str | None,
    display_name: str,
    sender_card: str,
    nickname: str,
    *,
    sender_title: str = '',
    sender_role: str = '',
    group_member_identity: dict[str, Any] | None = None,
) -> dict[str, Any]:
    uid = str(user_id or '').strip()
    gid = str(group_id or '').strip() if scene == 'group' else 'private'
    binding = _find_wotb_binding_for_user(uid) or {}
    member = group_member_identity if isinstance(group_member_identity, dict) else {}
    card = str(member.get('card') or sender_card or '')[:80]
    nick = str(member.get('nickname') or nickname or '')[:80]
    title = str(member.get('title') or member.get('special_title') or sender_title or '')[:80]
    role = str(member.get('role') or sender_role or '')[:40]
    return {
        'user_id': uid,
        'group_id': gid,
        'display_name': str(display_name or nick or uid)[:80],
        'card': card,
        'nickname': nick,
        'title': title,
        'special_title': title,
        'group_role': role,
        'member_info_source': str(member.get('source') or ('inbound_event' if (sender_card or nickname or sender_title or sender_role) else ''))[:80],
        'wotb_binding': {
            'nickname': str(binding.get('nickname') or ''),
            'server': str(binding.get('region') or ''),
            'account_id': str(binding.get('account_id') or ''),
        } if binding else {},
        'roles': [_role_label(uid)],
    }


def _recent_identity_from_speaker(
    current_speaker: dict[str, Any] | None,
    *,
    display_name: str = '',
    sender_card: str = '',
    nickname: str = '',
) -> dict[str, str]:
    speaker = current_speaker if isinstance(current_speaker, dict) else {}
    card = str(speaker.get('card') or sender_card or '').strip()[:80]
    nick = str(speaker.get('nickname') or nickname or '').strip()[:80]
    display = str(speaker.get('display_name') or display_name or nick or '').strip()[:80]
    return {
        'display_name': display,
        'sender_card': card,
        'nickname': nick,
    }


ARSENAL_PURCHASE_ACTION_PATTERN = re.compile(r'(买|购买|下单|想买|想要|我要|我想|来一|多少钱|价格|怎么弄|怎么下单|有没有)')
ARSENAL_PRODUCT_HINT_PATTERN = re.compile(r'(军火库|代充|充值|氪金|商品|礼包|战令|金币|金券|坦克|箱子|集装箱|offer|通行证|pass)')
ARSENAL_PRONOUN_PURCHASE_PATTERN = re.compile(r'(买|购买|下单|想要|想买|我要|来一).{0,6}(这个|那个|这[个款份单]?|那[个款份单]?|它|礼包|商品|坦克|箱子|战令)')
ARSENAL_GENERIC_RECHARGE_PATTERN = re.compile(r'(军火库|代充|充值|氪金|查看商品|军火库商品)')


def _has_arsenal_recharge_intent(current_text: str, quoted_text: str, recent: list[dict] | None) -> bool:
    """Detect current recharge intent without treating ordinary WOTB chat as commerce."""
    text = str(current_text or '').strip()
    if not text:
        return False
    if ARSENAL_GENERIC_RECHARGE_PATTERN.search(text):
        return True
    if ARSENAL_PURCHASE_ACTION_PATTERN.search(text) and ARSENAL_PRODUCT_HINT_PATTERN.search(text):
        return True
    context_parts = [str(quoted_text or '')]
    for item in (recent or [])[-4:]:
        if isinstance(item, dict):
            context_parts.append(str(item.get('text') or item.get('content') or ''))
    context = '\n'.join(part for part in context_parts if part)
    return bool(ARSENAL_PRONOUN_PURCHASE_PATTERN.search(text) and ARSENAL_PRODUCT_HINT_PATTERN.search(context))


def _arsenal_qqa_tool_context(
    *,
    current_text: str,
    quoted_text: str,
    recent: list[dict] | None,
    scene: str,
    user_id: str | None,
    group_id: str | None,
    message_id: str | None,
    display_name: str,
    sender_card: str,
    nickname: str,
) -> dict[str, Any]:
    normalized_scene = str(scene or ('group' if str(group_id or '').strip() else 'private'))
    products = []
    if normalized_scene == 'private':
        arsenal = _plugin_service('arsenal')
        products = arsenal.match_explicit_product_names(current_text, str(user_id or '')) if arsenal is not None else []
    if products:
        return {
            'enabled': True,
            'mode': 'explicit_product_selection',
            'intent': 'explicit_arsenal_product_name',
            'tool_script': str(QQAGENT_ROOT / 'scripts' / 'qqma_qqa_tool.py'),
            'recommended_command': str(current_text or '').strip(),
            'matched_product_names': [str(product.get('name') or '') for product in products[:8]],
            'content': str(current_text or ''),
            'scene': 'private',
            'group_id': '',
            'user_id': str(user_id or ''),
            'message_id': str(message_id or ''),
            'display_name': str(display_name or ''),
            'sender_card': str(sender_card or ''),
            'nickname': str(nickname or ''),
        }
    if not _has_arsenal_recharge_intent(current_text, quoted_text, recent):
        return {}
    return {
        'enabled': False,
        'mode': 'activation_guidance',
        'intent': 'generic_arsenal_recharge_intent',
        'tool_script': str(QQAGENT_ROOT / 'scripts' / 'qqma_qqa_tool.py'),
        'recommended_command': '军火库',
        'content': str(current_text or ''),
        'scene': normalized_scene,
        'group_id': str(group_id or ''),
        'user_id': str(user_id or ''),
        'message_id': str(message_id or ''),
        'display_name': str(display_name or ''),
        'sender_card': str(sender_card or ''),
        'nickname': str(nickname or ''),
    }



def _build_qqma_prompt_payload(
    *,
    base_payload: dict[str, Any] | None,
    task_type: str,
    current_text: str,
    raw_content: str,
    user_id: str | None,
    group_id: str | None,
    display_name: str,
    sender_card: str,
    nickname: str,
    current_speaker: dict[str, Any],
    recent: list[dict] | None,
    quoted_context_obj: dict[str, Any] | None = None,
    quoted_context: str = '',
    message_segments: list[dict] | None = None,
    bot_self_id: str = '',
    debug_backend: str = '',
    debug_force_persistent_fail: bool = False,
    audit_events: list[dict] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build the shared QQMA prompt payload used by @ and observed non-@ lanes."""
    payload: dict[str, Any] = dict(base_payload or {})
    current_text = str(current_text or '').strip()
    group_id = _canonical_group_id(group_id)
    quoted_context_obj = quoted_context_obj if isinstance(quoted_context_obj, dict) else {'present': False, 'text': ''}
    quoted_context = str(quoted_context or '')
    recent_list = recent if isinstance(recent, list) else []

    speaker_title = str((current_speaker or {}).get('title') or (current_speaker or {}).get('special_title') or '')
    speaker_group_role = str((current_speaker or {}).get('group_role') or '')
    identity_context = f"[user_id:{str(user_id or '')}][display_name:{str(display_name or '')}][nickname:{str((current_speaker or {}).get('nickname') or nickname or '')}][sender_card:{str((current_speaker or {}).get('card') or sender_card or '')}][title:{speaker_title}][group_role:{speaker_group_role}][group_id:{str(group_id or '')}]"
    composed_user_input = f"{identity_context} 当前用户消息：{current_text}"
    if quoted_context:
        composed_user_input = f"{composed_user_input}\nquoted_context: {quoted_context}"

    effective_task_type = str(payload.get('task_type', '') or task_type or 'chat')
    profile: dict[str, Any] = {}
    loaded_profile_user_id = ''
    uid = str(user_id or '').strip()
    if uid:
        try:
            loaded = load_user_profile(uid)
            profile = loaded if isinstance(loaded, dict) else {}
        except Exception as exc:
            profile = {}
            if audit_events is not None:
                audit_events.append({'event_type': 'qqma_profile_context_load_failed', 'payload': {'user_id': uid, 'group_id': str(group_id or ''), 'message_id': str(payload.get('message_id') or ''), 'error_type': exc.__class__.__name__}})
    loaded_profile_user_id = str(profile.get('user_id') or uid)
    profile_match = bool(uid and loaded_profile_user_id == uid)
    profile_summary = summarize_user_profile(
        profile,
        include_private=True,
        current_text=current_text,
        task_type=effective_task_type,
        group_id=group_id,
    ) if profile else ''
    profile_items = profile.get('profile_items') if isinstance(profile.get('profile_items'), list) else []
    affinity_ctx = get_affinity_context(profile) if profile else {'score': 50, 'level': 'neutral'}
    user_profile_ctx = {
        'enabled': bool(uid),
        'user_id': uid,
        'profile_summary': profile_summary,
        'profile_items': profile_items,
        'affinity': affinity_ctx,
    }
    recent_user_memory_count = 0
    mentioned_users = _mentioned_user_context(message_segments, bot_self_id)
    referenced_users = _merge_reference_user_context(mentioned_users, [], current_user_id=str(user_id or ''))
    cat_feeding_ctx = cat_feeding.injection_context(str(user_id or ''))
    direct_reply, direct_fact = _extract_direct_memory_fact(current_text, [], profile_summary)
    scene = 'group' if group_id else 'private'
    arsenal_tool_context = _arsenal_qqa_tool_context(
        current_text=current_text,
        quoted_text=quoted_context,
        recent=recent_list,
        scene=scene,
        user_id=user_id,
        group_id=group_id,
        message_id=str(payload.get('message_id') or ''),
        display_name=display_name,
        sender_card=sender_card,
        nickname=nickname,
    )

    payload.update({
        '_ingress_started_at': float(payload.get('_ingress_started_at') or time.time()),
        'task_type': effective_task_type,
        'content': str(payload.get('content') or current_text),
        'raw_content': str(raw_content or current_text),
        'user_profile': {
            'user_id': str(user_id or ''),
            'display_name': str(display_name or ''),
            'nickname': str(current_speaker.get('nickname') or nickname or ''),
            'sender_card': str(current_speaker.get('card') or sender_card or ''),
            'title': str(current_speaker.get('title') or current_speaker.get('special_title') or ''),
            'special_title': str(current_speaker.get('special_title') or current_speaker.get('title') or ''),
            'group_role': str(current_speaker.get('group_role') or ''),
            'group_id': str(group_id or ''),
        },
        'user_profile_context': user_profile_ctx,
        'current_speaker': current_speaker,
        'mentioned_users': referenced_users,
        'user_input_with_ids': composed_user_input,
        'user_input_with_user_id': f"[user_id:{str(user_id or '')}] 当前用户消息：{current_text}",
        'current_user_message': current_text,
        **({'quoted_context': quoted_context_obj} if quoted_context_obj.get('present') else {}),
        'debug_backend': debug_backend if debug_backend in {'persistent', 'cli'} else 'persistent',
        'debug_force_persistent_fail': bool(debug_force_persistent_fail),
        'conversation_context': {'recent': [], 'summary': ''},
        'recent': [],
        'cat_feeding_inventory': cat_feeding_ctx,
        'qqma_access_context': payload.get('qqma_access_context') if isinstance(payload.get('qqma_access_context'), dict) else {},
        **({'moderation_capability': QQMA_GROUP_MODERATION_CAPABILITY} if str(group_id or '').strip() else {}),
        'billing_note': str(payload.get('billing_note') or ''),
        'knowledge_context': payload.get('knowledge_context') if isinstance(payload.get('knowledge_context'), list) else [],
        'answer_draft': str(payload.get('answer_draft') or ''),
        'knowledge_memory_miss': bool(payload.get('knowledge_memory_miss', False)),
        'knowledge_mode': str(payload.get('knowledge_mode') or 'native_tool'),
        'knowledge_native_tool_expected': bool(effective_task_type == 'knowledge_native'),
        'knowledge_native_tool_status': payload.get('knowledge_native_tool_status') if isinstance(payload.get('knowledge_native_tool_status'), dict) else {'available': True, 'called': False, 'error': '', 'hit': False},
        'source_facts': payload.get('source_facts') if isinstance(payload.get('source_facts'), list) else [],
        'answer_constraints': {
            'must_use_knowledge_context': False,
            'must_not_contradict_source_facts': False,
            'no_external_homonym': bool(effective_task_type == 'knowledge_native'),
        },
        # One canonical, thresholded prompt block. QQMA owns proposal semantics;
        # the plugin only renders already-promoted reusable rules.
        'meme_learning_prompt_context': meme_learning.prompt_context(group_id=str(group_id or ''), config=meme_learning.get_config()),
    })
    if arsenal_tool_context:
        payload['arsenal_qqa_tool'] = arsenal_tool_context
        if audit_events is not None:
            audit_events.append({'event_type': 'arsenal_qqa_tool_context_attached', 'payload': {
                'user_id': str(user_id or ''),
                'group_id': str(group_id or ''),
                'message_id': str(payload.get('message_id') or ''),
                'intent': arsenal_tool_context.get('intent'),
            }})
    return payload, {
        'profile_summary': profile_summary,
        'recent_user_memory_count': recent_user_memory_count,
        'affinity_ctx': affinity_ctx,
        'loaded_profile_user_id': loaded_profile_user_id,
        'profile_match': profile_match,
        'direct_reply': direct_reply,
        'direct_fact': direct_fact,
        'mentioned_users': referenced_users,
        'recent': recent_list,
        'quoted_context_obj': quoted_context_obj,
        'quoted_context': quoted_context,
    }



def _attach_image_tool_sources_to_payload(payload: dict, *, current_text: str, image_tool_sources: list[dict]) -> dict:
    if not image_tool_sources:
        return payload
    source_facts = payload.get('source_facts') if isinstance(payload.get('source_facts'), list) else []
    source_facts.extend(image_tool_sources)
    payload['source_facts'] = source_facts
    current_image_sources = [x for x in image_tool_sources if not bool(x.get('is_quoted_image', False)) and not bool(x.get('is_forward_record_image', False))]
    quoted_image_sources = [x for x in image_tool_sources if bool(x.get('is_quoted_image', False))]
    forward_record_image_sources = [x for x in image_tool_sources if bool(x.get('is_forward_record_image', False))]
    image_lines: list[str] = []
    if current_image_sources:
        image_lines.append('本轮用户自己发送了图片。不要要求用户重发，也不要说你看不到图；请调用 image 工具读取这些本地图片路径，并结合当前文字作答：')
        for item in current_image_sources:
            image_lines.append(f"- current_image_{int(item.get('index', 0) or 0)}: {str(item.get('path') or '')}")
    if quoted_image_sources:
        image_lines.append('本轮引用内容中包含图片；这些是被引用消息里的图片，不是当前用户自己新发送的图片。只有当当前文字要求查看/评价/分析引用内容时，才把它们作为引用图片读取：')
        for item in quoted_image_sources:
            image_lines.append(f"- quoted_image_{int(item.get('index', 0) or 0)}: {str(item.get('path') or '')}")
    if forward_record_image_sources:
        image_lines.append(f'合并转发聊天记录中包含图片；这里只附前 {FORWARD_RECORD_IMAGE_SOURCE_LIMIT} 张代表图片供视觉分析，其余图片只保留为 [图片] 占位。请调用 image 工具读取这些本地图片路径，并结合合并转发文字作答：')
        for item in forward_record_image_sources[:FORWARD_RECORD_IMAGE_SOURCE_LIMIT]:
            image_lines.append(f"- forward_record_image_{int(item.get('index', 0) or 0)}: {str(item.get('path') or '')}")
    payload['current_user_message'] = f"{current_text}\n\n" + '\n'.join(image_lines)
    payload['content'] = str(payload.get('current_user_message') or current_text)
    payload['raw_content'] = str(payload.get('current_user_message') or current_text)
    payload['image_tool_required'] = bool(current_image_sources or forward_record_image_sources)
    payload['quoted_image_tool_available'] = bool(quoted_image_sources)
    payload['forward_record_image_tool_available'] = bool(forward_record_image_sources)
    payload['image_content_review_required'] = True
    payload['image_content_review_scope'] = {
        'current': bool(current_image_sources),
        'quoted': bool(quoted_image_sources),
        'forward_record': bool(forward_record_image_sources),
    }
    return payload


def _attach_text_file_sources_to_payload(payload: dict, *, current_text: str, text_file_sources: list[dict]) -> dict:
    if not text_file_sources:
        return payload
    source_facts = payload.get('source_facts') if isinstance(payload.get('source_facts'), list) else []
    source_facts.extend(text_file_sources)
    payload['source_facts'] = source_facts
    file_lines = ['本轮用户发送了文本文件附件；以下是已读取的文件内容，请直接基于这些内容回答，不要说无法处理附件：']
    for item in text_file_sources:
        name = str(item.get('name') or f"file-{int(item.get('index', 0) or 0)}").strip()
        text = str(item.get('text') or '').strip()
        file_lines.append(f"\n[附件:{name}]\n{text[:12000]}")
    base_text = str(payload.get('current_user_message') or current_text or '').strip()
    payload['current_user_message'] = f"{base_text}\n\n" + '\n'.join(file_lines)
    payload['content'] = str(payload.get('current_user_message') or current_text)
    payload['raw_content'] = str(payload.get('current_user_message') or current_text)
    payload['text_file_context_available'] = True
    return payload


def _observed_high_frequency_key(group_id: str | None, user_id: str | None) -> str:
    return f"{str(group_id or '').strip()}:{str(user_id or '').strip()}"


def _record_observed_user_message_for_high_frequency(
    *,
    scene: str,
    group_id: str | None,
    user_id: str | None,
    now: float | None = None,
) -> dict[str, Any]:
    if scene != 'group' or not str(group_id or '').strip() or not str(user_id or '').strip():
        return {'triggered': False, 'count': 0, 'window_seconds': HIGH_FREQUENCY_OBSERVED_WINDOW_SECONDS, 'threshold': HIGH_FREQUENCY_OBSERVED_THRESHOLD}
    ts = float(now if now is not None else time.monotonic())
    key = _observed_high_frequency_key(group_id, user_id)
    cutoff = ts - HIGH_FREQUENCY_OBSERVED_WINDOW_SECONDS
    window = [item for item in _HIGH_FREQUENCY_OBSERVED_WINDOWS.get(key, []) if float(item) >= cutoff]
    window.append(ts)
    _HIGH_FREQUENCY_OBSERVED_WINDOWS[key] = window
    count = len(window)
    return {
        'triggered': count == HIGH_FREQUENCY_OBSERVED_THRESHOLD + 1,
        'count': count,
        'window_seconds': HIGH_FREQUENCY_OBSERVED_WINDOW_SECONDS,
        'threshold': HIGH_FREQUENCY_OBSERVED_THRESHOLD,
    }


def _reset_observed_high_frequency_state_for_tests() -> None:
    _HIGH_FREQUENCY_OBSERVED_WINDOWS.clear()


def _observed_message_summary_for_high_frequency(content: str, raw_text: str, media: dict | None, message_segments: list[dict] | None) -> str:
    text = _text_with_at_mentions(str(raw_text or content or ''), message_segments) or _segments_to_text(message_segments)
    text = re.sub(r'\s+', ' ', str(text or '')).strip()
    markers: list[str] = []
    for seg in message_segments or []:
        if not isinstance(seg, dict):
            continue
        seg_type = str(seg.get('type') or '').strip().lower()
        if seg_type == 'image':
            markers.append('[图片]')
        elif seg_type in {'face', 'mface', 'marketface', 'market_face'}:
            markers.append('[表情]')
        elif seg_type == 'record':
            markers.append('[语音]')
        elif seg_type == 'file':
            markers.append('[文件]')
        elif seg_type == 'forward':
            markers.append('[合并转发]')
    if media and isinstance(media, dict):
        if (media.get('images') or []) and '[图片]' not in markers:
            markers.append('[图片]')
        if (media.get('audio') or []) and '[语音]' not in markers:
            markers.append('[语音]')
        if (media.get('files') or []) and '[文件]' not in markers:
            markers.append('[文件]')
    if text and markers:
        return f"{text} {' '.join(markers)}".strip()
    if text:
        return text
    return ' '.join(markers) or '[非文本消息]'



def _observed_subsession_lane(
    *,
    message_id: str,
    raw_message_id: str = '',
    force_team_match_tool: bool,
    has_current_image: bool,
    has_quoted_image: bool,
    has_forward_record: bool,
) -> str:
    seed = str(raw_message_id or message_id or int(time.time() * 1000))
    digest = hashlib.sha256(seed.encode('utf-8')).hexdigest()[:8]
    if force_team_match_tool:
        kind = 'team_match'
    elif has_current_image or has_quoted_image:
        kind = 'media'
    elif has_forward_record:
        kind = 'forward'
    else:
        kind = 'chat'
    return f'observed_{kind}_{digest}'


def _submit_observed_non_at_to_qqma(
    *,
    content: str,
    cleaned: str,
    scene: str,
    user_id: str | None,
    group_id: str | None,
    message_id: str,
    display_name: str,
    sender_card: str,
    nickname: str,
    current_speaker: dict[str, Any],
    recent: list[dict],
    media: dict | None = None,
    message_segments: list[dict] | None = None,
    force_team_match_tool: bool = False,
    forward_image_segments: list[dict] | None = None,
    high_frequency_context: dict[str, Any] | None = None,
    raw_message_id: str = '',
    transport: str = 'snowluma',
    account_id: str = '',
) -> list[dict]:
    events: list[dict] = []
    text = str(cleaned or '').strip()
    if scene != 'group' or not str(group_id or '').strip():
        return events
    if is_qqma_access_blocked(user_id):
        events.append({'event_type': 'qqma_access_blocked', 'payload': {'user_id': str(user_id or ''), 'group_id': str(group_id or ''), 'message_id': str(message_id or ''), 'route': 'observed_non_at'}})
        return events
    team_tool_context = {
        'enabled': True,
        'tool_script': str(QQAGENT_ROOT / 'scripts' / 'qqma_team_match_tool.py'),
        'content': text,
        'group_id': str(group_id or ''),
        'user_id': str(user_id or ''),
        'display_name': str(display_name or ''),
        'sender_card': str(sender_card or ''),
        'nickname': str(nickname or ''),
        'message_id': str(message_id or ''),
    } if force_team_match_tool else {}
    forwarded_text = str(content or '').strip() or text
    base_payload = {
        'task_type': 'observed_group_chat',
        'content': forwarded_text,
        'raw_content': forwarded_text,
        'current_user_message': forwarded_text,
        'message_id': str(message_id or ''),
        'conversation_context': {'recent': recent[-3:] if isinstance(recent, list) else [], 'summary': ''},
        'recent': recent[-3:] if isinstance(recent, list) else [],
        'user': {'user_id': str(user_id or ''), 'role': 'user'},
        'group': {'group_id': str(group_id or ''), 'allowed': True},
        'observed_group_chat': {
            'decision_mode': 'autonomous_reply_or_silent',
            'source': 'qqa_observed_non_at_special',
            'team_match_keyword_hit': bool(force_team_match_tool),
        },
        'team_match_tool': team_tool_context,
        'reply_delivery': {
            'observed_group_chat': True,
            'mention_sender': False,
            'mention_user_ids': [],
            'quote_message_id': str(raw_message_id or '').strip(),
        },
        '_openclaw_ingress': {
            'user_trigger': True,
            'transport': str(transport or 'snowluma').strip().lower(),
            'account_id': str(account_id or '').strip(),
            'user_id': str(user_id or '').strip(),
            'group_id': str(group_id or '').strip(),
        },
    }
    quoted_message, quoted_attachments, quoted_attachment_audit = _resolve_quoted_message(message_segments, _observed_cache_message_id(message_id))
    quoted_context, quoted_context_obj = _build_quoted_context_views(quoted_message)
    if _extract_quoted_message_id(message_segments):
        events.append({'event_type': 'quoted_message_detected', 'payload': {'quote_message_id': _extract_quoted_message_id(message_segments), 'group_id': str(group_id or ''), 'sender_user_id': str(user_id or ''), 'route': 'observed_non_at'}})
    if quoted_message:
        events.append({'event_type': 'quoted_message_resolved', 'payload': {'quote_message_id': str(quoted_message.get('quoted_message_id') or ''), 'quoted_text_chars': len(str(quoted_message.get('text') or '')), 'quoted_image_source_count': len(quoted_attachments), 'route': 'observed_non_at'}})
    elif _extract_quoted_message_id(message_segments):
        events.append({'event_type': 'quoted_context_fetch_failed', 'payload': {'quote_message_id': _extract_quoted_message_id(message_segments), 'group_id': str(group_id or ''), 'sender_user_id': str(user_id or ''), 'route': 'observed_non_at'}})
    payload, _payload_context = _build_qqma_prompt_payload(
        base_payload=base_payload,
        task_type='observed_group_chat',
        current_text=forwarded_text,
        raw_content=forwarded_text,
        user_id=user_id,
        group_id=group_id,
        display_name=display_name,
        sender_card=sender_card,
        nickname=nickname,
        current_speaker=current_speaker,
        recent=recent,
        quoted_context_obj=quoted_context_obj,
        quoted_context=quoted_context,
        audit_events=events,
    )
    observed_message_id = _observed_cache_message_id(message_id)
    inbound_attachments: list[dict[str, Any]] = []
    attachment_audit: list[dict[str, Any]] = []
    forward_attachments, forward_attachment_audit = _prepare_image_tool_sources({'images': [], 'audio': [], 'files': []}, forward_image_segments or [], f'{observed_message_id}-forward', image_context='forward_record_image')
    text_file_sources, text_file_audit = _prepare_text_file_sources(media, message_segments, observed_message_id)
    if attachment_audit or quoted_attachment_audit or forward_attachment_audit:
        events.append({'event_type': 'image_tool_source_collected', 'payload': {'image_source_count': len(inbound_attachments) + len(quoted_attachments) + len(forward_attachments), 'items': (attachment_audit + quoted_attachment_audit + forward_attachment_audit)[:4], 'route': 'observed_non_at'}})
    if text_file_audit:
        events.append({'event_type': 'text_file_source_collected', 'payload': {'text_file_source_count': len(text_file_sources), 'items': text_file_audit[:4], 'route': 'observed_non_at'}})
    image_tool_sources = (inbound_attachments + quoted_attachments + forward_attachments)[:QQMA_IMAGE_TOOL_SOURCE_LIMIT]
    payload = _attach_image_tool_sources_to_payload(payload, current_text=forwarded_text, image_tool_sources=image_tool_sources)
    payload = _attach_text_file_sources_to_payload(payload, current_text=forwarded_text, text_file_sources=text_file_sources)
    observed_lane = _observed_subsession_lane(
        message_id=str(message_id or ''),
        raw_message_id=str(raw_message_id or ''),
        force_team_match_tool=bool(force_team_match_tool),
        has_current_image=bool(inbound_attachments),
        has_quoted_image=bool(quoted_attachments),
        has_forward_record=bool(forward_attachments) or any(isinstance(seg, dict) and str(seg.get('type') or '') == 'forward' for seg in (message_segments or [])),
    )
    payload['observed_subsession_lane'] = observed_lane
    payload['observed_group_chat']['subsession_lane'] = observed_lane
    payload['observed_group_chat']['short_lifecycle'] = {'enabled': True, 'ttl_seconds': 180, 'writeback': 'group_memory_and_turn_correlation_only'}
    if isinstance(high_frequency_context, dict) and bool(high_frequency_context.get('triggered')):
        payload['observed_group_chat']['high_frequency_user_notice'] = {
            'enabled': True,
            'message': '该用户近期发言频繁，请结合最近上下文判断是否需要回应；低信息量刷屏或表情连发可保持沉默。',
            'count': int(high_frequency_context.get('count') or 0),
            'threshold': int(high_frequency_context.get('threshold') or HIGH_FREQUENCY_OBSERVED_THRESHOLD),
            'window_seconds': int(high_frequency_context.get('window_seconds') or HIGH_FREQUENCY_OBSERVED_WINDOW_SECONDS),
            'includes_media_messages': True,
        }
    try:
        result = generate_model_reply(payload, timeout_seconds=20)
        reply = str((result or {}).get('reply') or '').strip() if isinstance(result, dict) else ''
        metadata = result.get('metadata', {}) if isinstance(result, dict) and isinstance(result.get('metadata'), dict) else {}
        learned = meme_learning.observe_qqma_metadata(metadata, group_id=str(group_id or ''), user_id=str(user_id or ''), message_id=str(message_id or ''), text=text, canonical_verdict=meme_learning.canonical_safety_verdict(metadata), config=meme_learning.get_config())
        events.append({'event_type': 'meme_learning_qqma_metadata_observed', 'payload': {'group_id': str(group_id or ''), 'message_id': str(message_id or ''), **learned}})
        events.append({'event_type': 'observed_non_at_qqma_submitted', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(message_id or ''), 'chars': len(text), 'reply_suppressed': bool(isinstance(result, dict) and result.get('reply_suppressed', False)), 'session_key': str((result or {}).get('session_key') or '') if isinstance(result, dict) else ''}})
        if reply and reply not in {'NO_REPLY', '__NO_REPLY__'}:
            events.append({'event_type': 'observed_non_at_qqma_immediate_reply_ignored', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(message_id or ''), 'reply_chars': len(reply)}})
    except Exception as exc:
        events.append({'event_type': 'observed_non_at_qqma_submit_failed', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(message_id or ''), 'error_type': exc.__class__.__name__, 'error_message': str(exc)[:300]}})
    return events


def _audit_main_qqma_payload_context(
    audit_events: list[dict],
    *,
    group_id: str | None,
    user_id: str | None,
    current_speaker: dict[str, Any],
    quoted_context_obj: dict[str, Any],
    current_text: str,
    recent_user_memory_count: int,
    affinity_ctx: dict[str, Any],
    loaded_profile_user_id: str,
    profile_match: bool,
) -> None:
    audit_events.append({'event_type': 'user_memory_direct_prompt_injection_disabled', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'memory_source': 'profile_only'}})
    audit_events.append({'event_type': 'user_profile_context_attached_without_raw_memory', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'operation': 'read', 'recent_user_memory_count': recent_user_memory_count}})
    audit_events.append({'event_type': 'current_speaker_identity_attached', 'payload': {'group_id': str(group_id or ''), 'sender_user_id': str(user_id or ''), 'decision': 'llm'}})
    audit_events.append({'event_type': 'persistent_payload_current_speaker_attached', 'payload': {'group_id': str(group_id or ''), 'sender_user_id': str(user_id or ''), 'has_wotb_binding': bool((current_speaker.get('wotb_binding') or {}).get('nickname'))}})
    audit_events.append({'event_type': 'persistent_payload_user_profile_context_attached', 'payload': {'group_id': str(group_id or ''), 'sender_user_id': str(user_id or ''), 'profile_user_id_loaded': loaded_profile_user_id, 'match': profile_match}})
    audit_events.append({'event_type': 'affinity_context_attached', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'score': int(affinity_ctx.get('score', 50) or 50), 'level': str(affinity_ctx.get('level', 'neutral') or 'neutral')}})
    audit_events.append({'event_type': 'persistent_payload_quoted_context_attached', 'payload': {'group_id': str(group_id or ''), 'sender_user_id': str(user_id or ''), 'present': bool(quoted_context_obj.get('present')), 'quoted_text_preview': str(quoted_context_obj.get('text') or '')[:120]}})
    audit_events.append({'event_type': 'current_text_used_for_query', 'payload': {'current_text': str(current_text or '')[:300], 'current_text_chars': len(str(current_text or ''))}})


def _submit_selected_observed_non_at(
    *,
    audit_events: list[dict],
    content: str,
    cleaned: str,
    raw_text: str,
    scene: str,
    user_id: str | None,
    group_id: str | None,
    message_id: str,
    display_name: str,
    sender_card: str,
    nickname: str,
    current_speaker: dict[str, Any],
    recent: list[dict],
    media: dict | None,
    message_segments: list[dict] | None,
    team_match_keyword_hit: bool,
    has_forward_card: bool,
    forward_image_segments: list[dict] | None,
    raw_message_id: str = '',
    submit_reason: str = 'observed_non_at',
    high_frequency_context: dict[str, Any] | None = None,
    transport: str = 'snowluma',
    account_id: str = '',
) -> None:
    if submit_reason == 'high_frequency':
        hf = high_frequency_context if isinstance(high_frequency_context, dict) else {}
        audit_events.append({'event_type': 'observed_non_at_high_frequency_selected', 'payload': {
            'group_id': str(group_id or ''),
            'user_id': str(user_id or ''),
            'message_id': str(message_id or ''),
            'chars': len(cleaned),
            'count': int(hf.get('count') or 0),
            'threshold': int(hf.get('threshold') or HIGH_FREQUENCY_OBSERVED_THRESHOLD),
            'window_seconds': int(hf.get('window_seconds') or HIGH_FREQUENCY_OBSERVED_WINDOW_SECONDS),
            'includes_media_messages': False,
        }})
    if team_match_keyword_hit:
        audit_events.append({'event_type': 'team_match_keyword_forwarded_to_qqma', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(message_id or ''), 'content_preview': cleaned[:120]}})
    if submit_reason != 'high_frequency':
        audit_events.append({'event_type': 'observed_non_at_selected', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(message_id or ''), 'chars': len(cleaned), 'reason': submit_reason, 'forward_card': bool(has_forward_card)}})
    observed_forward_text = _text_with_at_mentions(str(raw_text or content or ''), message_segments) or str(content or cleaned or '')
    audit_events.extend(_submit_observed_non_at_to_qqma(
        content=observed_forward_text,
        cleaned=cleaned,
        scene=scene,
        user_id=user_id,
        group_id=group_id,
        message_id=str(message_id or ''),
        raw_message_id=str(raw_message_id or ''),
        display_name=display_name,
        sender_card=sender_card,
        nickname=nickname,
        current_speaker=current_speaker,
        recent=recent,
        media=media,
        message_segments=message_segments,
        force_team_match_tool=team_match_keyword_hit,
        forward_image_segments=forward_image_segments,
        high_frequency_context=high_frequency_context,
        transport=transport,
        account_id=account_id,
    ))

def _validate_answer_topic(current_text: str, reply: str) -> tuple[bool, str]:
    current = str(current_text or '')
    out = str(reply or '')
    keys = _extract_current_keywords(current)
    if not keys:
        return True, ''
    if any(k in out for k in keys):
        return True, ''
    if ('贩鸡' in out or '饭鸡' in out or 'Heaven_Is_A_PlaceOnEarth' in out) and ('水母陆战队' in keys):
        return False, 'stale_topic_answer'
    return False, 'missing_current_topic_keywords'


def _extract_direct_memory_fact(current_text: str, user_memories: list[str], profile_summary: str) -> tuple[str, str]:
    query = str(current_text or '')
    if '贩鸡' in query and '谁' in query:
        corpus = '\n'.join([str(x or '') for x in user_memories] + [str(profile_summary or '')])
        if '贩鸡（饭鸡）是 24k 的严父' in corpus or ('贩鸡' in corpus and '24k' in corpus and '严父' in corpus):
            return '记忆里明确记录：贩鸡（饭鸡）是 24k 的严父。', '贩鸡（饭鸡）是 24k 的严父'
    if '水母陆战队' in query:
        corpus = '\n'.join([str(x or '') for x in user_memories] + [str(profile_summary or '')])
        if '水母陆战队' not in corpus:
            return '我目前没有找到“水母陆战队”来源的明确记录喵。你可以补充一条来源，我可以帮你记下来。', ''
    return '', ''


def _is_weekly_report_control(content: str, raw_text: str = '', group_id: str | None = None) -> bool:
    if not is_feature_enabled(group_id, 'weekly_report'):
        return False
    text = str(content or '') + ' ' + str(raw_text or '')
    return any(keyword in text for keyword in WEEKLY_REPORT_BYPASS_KEYWORDS)


def _is_private_qq_auto_reply(scene: str | None, content: str, raw_text: str = '') -> bool:
    if str(scene or '').strip() != 'private':
        return False
    text = str(raw_text or content or '').strip()
    if not text:
        return False
    normalized = re.sub(r'\s+', '', text)
    return normalized.startswith('[自动回复]') or normalized.startswith('【自动回复】')


def load_config() -> dict:
    return yaml.safe_load((SERVICE_ROOT / 'config/config.yaml').read_text(encoding='utf-8')) or {}



def _quota_exempt(task_type: str, weekly_report_control: bool) -> bool:
    if weekly_report_control:
        return True
    return task_type in {'unsafe', 'knowledge_rebuild_command'}


def _is_active_newcomer_direct_qqma_chat(scene: str | None, group_id: str | None, user_id: str | None, has_bot_mention: bool) -> bool:
    if str(scene or '') != 'group' or not has_bot_mention:
        return False
    return bool(active_newcomer_followup(group_id, user_id))


def _mark_payload_as_newcomer_direct_chat(payload: dict[str, Any], *, group_id: str | None, user_id: str | None, message_id: str | None) -> None:
    payload['task_type'] = 'newcomer_group_chat'
    payload['newcomer_followup'] = {
        'enabled': True,
        'route': 'direct_mention_newcomer_session',
        'quota_bypass': 'active_newcomer_followup',
    }
    payload['observed_subsession_lane'] = 'observed_newcomer_' + hashlib.sha256(
        str(message_id or f'{group_id}:{user_id}:{int(time.time() * 1000)}').encode('utf-8')
    ).hexdigest()[:8]


def _quota_exceeded_reply(info: dict[str, Any]) -> str:
    ctx = info.get('access_context') if isinstance(info, dict) and isinstance(info.get('access_context'), dict) else None
    return daily_access_insufficient_text(ctx)


def _append_billing_note(reply: str, quota_info: dict[str, Any] | None) -> str:
    text = str(reply or '')
    raw_note = str((quota_info or {}).get('billing_note') or '').strip() if isinstance(quota_info, dict) else ''
    note = frontend_billing_note_text(raw_note)
    if not note or text in {'NO_REPLY', '__NO_REPLY__'}:
        return text
    return f'{text}\n（{note}）'


def _append_quota_billing_note(quota_info: dict[str, Any] | None, note: str) -> None:
    if not isinstance(quota_info, dict):
        return
    clean = str(note or '').strip()
    if not clean:
        return
    current = str(quota_info.get('billing_note') or '').strip()
    quota_info['billing_note'] = f'{current}；{clean}' if current else clean


def _extra_usage_charge_text(label: str, amount: int, wallet_available: int | None = None) -> str:
    balance_text = f'当前可用功勋 {wallet_available}。' if wallet_available is not None else ''
    return f'{label}额外扣除 {int(amount)} 功勋。{balance_text}'.strip()


def _charge_qqma_extra_usage_for_turn(
    *,
    charge_type: str,
    label: str,
    amount: int,
    scene: str | None,
    user_id: str | None,
    group_id: str | None,
    message_id: str | None,
    quota_info: dict[str, Any] | None,
    audit_events: list[dict],
    meta: dict[str, Any] | None = None,
) -> tuple[bool, str | None]:
    uid = str(user_id or '').strip()
    if int(amount or 0) <= 0:
        audit_events.append({'event_type': f'qqma_{charge_type}_extra_charge_disabled', 'payload': {'scene': str(scene or ''), 'group_id': str(group_id or ''), 'user_id': uid, 'message_id': str(message_id or ''), 'amount': 0}})
        return True, None
    if is_system_master(uid):
        audit_events.append({'event_type': f'qqma_{charge_type}_extra_master_bypassed', 'payload': {'scene': str(scene or ''), 'group_id': str(group_id or ''), 'user_id': uid, 'message_id': str(message_id or '')}})
        return True, None
    charge = charge_qqma_extra_usage(uid, str(group_id or ''), charge_type, str(message_id or ''), amount=amount, meta=meta or {})
    if charge.get('ok'):
        event_type = f'qqma_{charge_type}_extra_reused' if charge.get('already_unlocked') else f'qqma_{charge_type}_extra_charged'
        audit_events.append({'event_type': event_type, 'payload': {'scene': str(scene or ''), 'group_id': str(group_id or ''), 'user_id': uid, 'message_id': str(message_id or ''), 'amount': charge.get('amount'), 'wallet_available': charge.get('wallet_available'), 'tx_id': charge.get('tx_id'), 'event_key': charge.get('event_key')}})
        if int(charge.get('amount') or 0) > 0:
            _append_quota_billing_note(quota_info, _extra_usage_charge_text(label, int(charge.get('amount') or 0), charge.get('wallet_available')))
        return True, None
    access_context = charge.get('access_context') if isinstance(charge.get('access_context'), dict) else get_daily_qqma_access_context(uid, str(group_id or ''), quota_info={})
    audit_events.append({'event_type': f'qqma_{charge_type}_extra_charge_failed', 'payload': {'scene': str(scene or ''), 'group_id': str(group_id or ''), 'user_id': uid, 'message_id': str(message_id or ''), 'error': str(charge.get('error') or '')[:160], 'access_context': access_context}})
    return False, qqma_extra_usage_insufficient_text(label, amount, access_context, include_private_menu_return=(str(scene or '') == 'private'))


def _reply_has_generated_image_media(reply: str) -> bool:
    for path in re.findall(r'(?m)^MEDIA:(.+)$', str(reply or '')):
        normalized = str(path or '').strip().replace('\\', '/')
        if any(token in normalized for token in ('/assets/generated/', '/assets/generated_images/', '/assets/nfsw_image/')):
            return True
    return False


def _qqma_result_used_image_generation(result: dict[str, Any], reply: str) -> bool:
    profile = result.get('profile') if isinstance(result.get('profile'), dict) else {}
    tools = profile.get('manager_tools') if isinstance(profile.get('manager_tools'), dict) else {}
    names = [str(name or '').strip().lower() for name in list(tools.get('tool_names') or []) if str(name or '').strip()]
    if any(re.search(r'(^|[._-])(imagegen|image_generate|image_generation|image_gen)([._-]|$)', name) for name in names):
        return True
    return _reply_has_generated_image_media(reply)


def _handle_group_quota_for_qqma(group_id: str | None, user_id: str | None, content: str, message_id: str | None, audit_events: list[dict]) -> tuple[bool, str | None, dict[str, Any] | None]:
    if is_qqma_access_blocked(user_id):
        audit_events.append({'event_type': 'qqma_access_blocked', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(message_id or ''), 'route': 'group_quota'}})
        return False, qqma_access_blocked_reply(), {'access_blocked': True}
    quota_info = check_group_level_quota(group_id, user_id)
    audit_events.append({'event_type': 'group_quota_checked', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'allowed': bool(quota_info.get('allowed', True)), 'quota': quota_info.get('quota'), 'used': quota_info.get('used'), 'level': quota_info.get('level'), 'role': quota_info.get('role')}})
    if quota_info.get('allowed', True):
        increment_group_level_usage(group_id, user_id)
        return True, None, quota_info
    charge = charge_daily_qqma_access(str(user_id or ''), str(group_id or ''), 1, quota_info=quota_info)
    quota_info = dict(quota_info or {})
    quota_info['access_context'] = charge.get('access_context') if isinstance(charge.get('access_context'), dict) else get_daily_qqma_access_context(str(user_id or ''), str(group_id or ''), quota_info=quota_info)
    if charge.get('ok'):
        event_type = 'qqma_daily_access_reused' if charge.get('already_unlocked') else 'qqma_daily_access_charged'
        audit_events.append({'event_type': event_type, 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'amount': charge.get('amount'), 'wallet_available': charge.get('wallet_available'), 'tx_id': charge.get('tx_id'), 'access_context': quota_info.get('access_context')}})
        if int(charge.get('amount') or 0) > 0:
            quota_info['billing_note'] = daily_access_charge_text(int(charge.get('amount') or 0), charge.get('wallet_available'), charge.get('access_index'), charged_user_id=str(user_id or ''))
        return True, None, quota_info
    audit_events.append({'event_type': 'qqma_daily_access_charge_failed', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'error': str(charge.get('error') or '')[:160], 'access_context': quota_info.get('access_context')}})
    return False, daily_access_insufficient_text(quota_info.get('access_context')), quota_info


def _handle_private_qqma_access(user_id: str | None, content: str, message_id: str | None, audit_events: list[dict]) -> tuple[bool, str | None, dict[str, Any] | None]:
    if is_qqma_access_blocked(user_id):
        audit_events.append({'event_type': 'qqma_access_blocked', 'payload': {'user_id': str(user_id or ''), 'message_id': str(message_id or ''), 'route': 'private_access'}})
        return False, qqma_access_blocked_reply(), {'access_blocked': True}
    if is_system_master(user_id):
        quota_info = {'access_context': _master_qqma_access_context(str(user_id or ''), '')}
        audit_events.append({'event_type': 'private_qqma_master_quota_bypassed', 'payload': {'user_id': str(user_id or ''), 'message_id': str(message_id or ''), 'content_preview': str(content or '')[:120], 'access_context_source': 'master_quota_lightweight'}})
        return True, None, quota_info
    charge = charge_daily_qqma_access(str(user_id or ''), '', 1, quota_info={}, free_accesses=QQMA_PRIVATE_DAILY_FREE_ACCESSES)
    quota_info: dict[str, Any] = {
        'access_context': charge.get('access_context') if isinstance(charge.get('access_context'), dict) else get_daily_qqma_access_context(str(user_id or ''), '', quota_info={})
    }
    if charge.get('ok'):
        event_type = 'private_qqma_daily_access_reused' if charge.get('already_unlocked') else 'private_qqma_daily_access_charged'
        audit_events.append({'event_type': event_type, 'payload': {'user_id': str(user_id or ''), 'amount': charge.get('amount'), 'wallet_available': charge.get('wallet_available'), 'tx_id': charge.get('tx_id'), 'access_context': quota_info.get('access_context'), 'message_id': str(message_id or ''), 'content_preview': str(content or '')[:120]}})
        if int(charge.get('amount') or 0) > 0:
            quota_info['billing_note'] = daily_access_charge_text(int(charge.get('amount') or 0), charge.get('wallet_available'), charge.get('access_index'), charged_user_id=str(user_id or ''))
        return True, None, quota_info
    audit_events.append({'event_type': 'private_qqma_daily_access_charge_failed', 'payload': {'user_id': str(user_id or ''), 'error': str(charge.get('error') or '')[:160], 'access_context': quota_info.get('access_context'), 'message_id': str(message_id or '')}})
    return False, daily_access_insufficient_text(quota_info.get('access_context'), include_private_menu_return=True), quota_info


def _master_qqma_access_context(user_id: str, group_id: str | None) -> dict[str, Any]:
    return {
        'type': 'qqma_daily_access_context',
        'user_id': str(user_id or '').strip(),
        'group_id': str(group_id or '').strip(),
        'required_merit': 0,
        'master_quota_bypassed': True,
        'master_bypassed': True,
    }


def _append_ingress_perf(
    audit_events: list[dict],
    *,
    stage: str,
    ingress_started_at: float,
    message_id: str | None,
    scene: str | None,
    user_id: str | None,
    group_id: str | None,
    **extra: Any,
) -> None:
    if ingress_started_at <= 0:
        return
    payload = {
        'stage': stage,
        'trace_id': _trace_id_for_message(message_id, ingress_started_at),
        'message_id': str(message_id or ''),
        'elapsed_ms': int((time.time() - ingress_started_at) * 1000),
        'scene': str(scene or ''),
        'user_id': str(user_id or ''),
        'group_id': str(group_id or ''),
    }
    payload.update(extra)
    audit_events.append({'event_type': 'perf_marker', 'payload': payload})


def _trace_id_for_message(message_id: str | None, ingress_started_at: float = 0.0) -> str:
    raw_message_id = str(message_id or '').strip()
    if raw_message_id:
        clean = re.sub(r'[^A-Za-z0-9_.:-]+', '-', raw_message_id).strip('-')[:80]
        if clean:
            return f'qqa-{clean}'
    seed = f'{float(ingress_started_at or 0.0):.6f}' if ingress_started_at > 0 else uuid.uuid4().hex
    return f'qqa-{hashlib.sha256(seed.encode("utf-8")).hexdigest()[:20]}'


def _submit_private_main_menu_proactive_qqma(
    *,
    user_id: str | None,
    group_id: str | None,
    message_id: str | None,
    recent: list[dict],
    current_speaker: dict[str, Any],
    display_name: str,
    sender_card: str,
    nickname: str,
    originating_user_text: str,
    dry_run: bool,
    debug_backend: str,
    debug_force_persistent_fail: bool,
    audit_events: list[dict],
    cfg: dict,
) -> dict[str, Any]:
    uid = str(user_id or '').strip()
    if not uid:
        ret = {'submitted': False, 'reason': 'missing_user_id'}
        audit_events.append({'event_type': 'private_main_menu_proactive_qqma_skipped', 'payload': ret})
        return ret
    if is_qqma_access_blocked(uid):
        ret = {'submitted': False, 'reason': 'qqma_access_blocked', 'user_id': uid}
        audit_events.append({'event_type': 'private_main_menu_proactive_qqma_skipped', 'payload': ret})
        return ret
    user_text = str(originating_user_text or '').strip()
    content = f'{PRIVATE_MENU_PROACTIVE_QQMA_PROMPT_PREFIX}\n用户私聊原文：{user_text or "（空）"}\n{PRIVATE_MENU_PROACTIVE_QQMA_PROMPT_SUFFIX}'
    payload = build_manager_payload(content=content, recent=recent, user_id=uid, role='user', group_id='', allowed=True)
    payload['private_main_menu_auto_greeting'] = {
        'enabled': True,
        'source_message_id': str(message_id or ''),
        'menu_already_sent': True,
        'digits_are_qqa_owned': True,
    }
    payload['qqma_access_context'] = _master_qqma_access_context(uid, '') if is_system_master(uid) else get_daily_qqma_access_context(uid, '', quota_info={})
    payload['billing_note'] = ''
    payload, _payload_context = _build_qqma_prompt_payload(
        base_payload=payload,
        task_type=str(payload.get('task_type') or 'chat'),
        current_text=content,
        raw_content=content,
        user_id=uid,
        group_id='',
        display_name=display_name,
        sender_card=sender_card,
        nickname=nickname,
        current_speaker=current_speaker,
        recent=recent,
        quoted_context_obj={},
        quoted_context='',
        debug_backend=debug_backend,
        debug_force_persistent_fail=debug_force_persistent_fail,
        audit_events=audit_events,
    )
    payload['private_main_menu_auto_greeting'] = {
        'enabled': True,
        'source_message_id': str(message_id or ''),
        'menu_already_sent': True,
        'digits_are_qqa_owned': True,
    }
    if dry_run:
        ret = {'submitted': False, 'dry_run': True, 'content_preview': content[:120]}
        audit_events.append({'event_type': 'private_main_menu_proactive_qqma_dry_run', 'payload': ret})
        return ret
    try:
        audit_events.append({'event_type': 'private_main_menu_proactive_qqma_submit_started', 'payload': {'user_id': uid, 'message_id': str(message_id or '')}})
        result = generate_model_reply(payload, int((cfg.get('manager') or {}).get('timeout_seconds', 45) or 45))
        if not isinstance(result, dict):
            ret = {'submitted': False, 'reason': 'non_dict_result'}
            audit_events.append({'event_type': 'private_main_menu_proactive_qqma_failed', 'payload': ret})
            return ret
        if bool(result.get('reply_suppressed', False)):
            ret = {
                'submitted': True,
                'reply_suppressed': True,
                'session_key': str(result.get('session_key') or ''),
                'run_id': str(result.get('run_id') or ''),
            }
            audit_events.append({'event_type': 'private_main_menu_proactive_qqma_submitted', 'payload': ret})
            return ret
        reply = final_outbound_text_guard(str(result.get('reply') or '').strip())
        if reply and reply not in {'NO_REPLY', '__NO_REPLY__'}:
            sent = send_private_reply(uid, reply, source='private_main_menu_proactive_qqma', context={'message_id': str(message_id or ''), 'run_id': str(result.get('run_id') or '')})
            ret = {
                'submitted': True,
                'reply_suppressed': False,
                'sent': bool(sent.get('success')),
                'run_id': str(result.get('run_id') or ''),
            }
            audit_events.append({'event_type': 'private_main_menu_proactive_qqma_sent', 'payload': ret})
            return ret
        ret = {'submitted': True, 'reply_suppressed': False, 'empty_reply': True, 'run_id': str(result.get('run_id') or '')}
        audit_events.append({'event_type': 'private_main_menu_proactive_qqma_empty', 'payload': ret})
        return ret
    except Exception as exc:
        ret = {'submitted': False, 'reason': exc.__class__.__name__, 'error': str(exc)[:240]}
        audit_events.append({'event_type': 'private_main_menu_proactive_qqma_failed', 'payload': ret})
        return ret


def _defer_private_main_menu_proactive_qqma(
    *,
    user_id: str | None,
    group_id: str | None,
    message_id: str | None,
    recent: list[dict],
    current_speaker: dict[str, Any],
    display_name: str,
    sender_card: str,
    nickname: str,
    originating_user_text: str,
    dry_run: bool,
    debug_backend: str,
    debug_force_persistent_fail: bool,
    audit_events: list[dict],
    cfg: dict,
) -> dict[str, Any]:
    if dry_run:
        return _submit_private_main_menu_proactive_qqma(
            user_id=user_id,
            group_id=group_id,
            message_id=message_id,
            recent=recent,
            current_speaker=current_speaker,
            display_name=display_name,
            sender_card=sender_card,
            nickname=nickname,
            originating_user_text=originating_user_text,
            dry_run=True,
            debug_backend=debug_backend,
            debug_force_persistent_fail=debug_force_persistent_fail,
            audit_events=audit_events,
            cfg=cfg,
        )
    uid = str(user_id or '').strip()
    inbound_id = str(message_id or '').strip() or uuid.uuid4().hex
    job_id = f'private-menu:{uid}:{inbound_id}'
    now = time.time()
    job = {
        'user_id': user_id,
        'group_id': group_id,
        'message_id': message_id,
        'recent': copy.deepcopy(recent),
        'current_speaker': copy.deepcopy(current_speaker),
        'display_name': display_name,
        'sender_card': sender_card,
        'nickname': nickname,
        'originating_user_text': originating_user_text,
        'dry_run': False,
        'debug_backend': debug_backend,
        'debug_force_persistent_fail': debug_force_persistent_fail,
        'cfg': copy.deepcopy(cfg),
    }
    with _PRIVATE_MENU_PROACTIVE_QQMA_LOCK:
        expired = [
            key
            for key, (created_at, _pending) in _PRIVATE_MENU_PROACTIVE_QQMA_PENDING.items()
            if now - created_at > PRIVATE_MENU_PROACTIVE_QQMA_PENDING_TTL_SECONDS
        ]
        for key in expired:
            _PRIVATE_MENU_PROACTIVE_QQMA_PENDING.pop(key, None)
        already_pending = job_id in _PRIVATE_MENU_PROACTIVE_QQMA_PENDING
        if not already_pending:
            _PRIVATE_MENU_PROACTIVE_QQMA_PENDING[job_id] = (now, job)
    ret = {
        'deferred': True,
        'job_id': job_id,
        'owns_job': not already_pending,
        'already_pending': already_pending,
        'expired_jobs_pruned': len(expired),
    }
    audit_events.append({'event_type': 'private_main_menu_proactive_qqma_deferred', 'payload': ret})
    return ret


def _run_private_main_menu_proactive_qqma(job_id: str, job: dict[str, Any]) -> None:
    background_events: list[dict] = []
    try:
        result = _submit_private_main_menu_proactive_qqma(
            **job,
            audit_events=background_events,
        )
    except Exception as exc:
        result = {'submitted': False, 'reason': exc.__class__.__name__, 'error': str(exc)[:240]}
        background_events.append({'event_type': 'private_main_menu_proactive_qqma_failed', 'payload': result})
    for event in background_events:
        if not isinstance(event, dict):
            continue
        event_type = str(event.get('event_type') or '').strip()
        payload = event.get('payload') if isinstance(event.get('payload'), dict) else {}
        if event_type:
            plugin_audit(event_type, job_id=job_id, **payload)
    plugin_audit(
        'private_main_menu_proactive_qqma_async_completed',
        job_id=job_id,
        submitted=bool(result.get('submitted')),
        sent=bool(result.get('sent')),
        reason=str(result.get('reason') or ''),
        run_id=str(result.get('run_id') or ''),
    )


def complete_private_main_menu_proactive_qqma(
    job_id: str | None,
    *,
    menu_sent: bool,
    owns_job: bool = True,
) -> dict[str, Any]:
    key = str(job_id or '').strip()
    if not key:
        return {'started': False, 'reason': 'missing_job_id'}
    if not owns_job:
        return {'started': False, 'reason': 'not_owner', 'job_id': key}
    with _PRIVATE_MENU_PROACTIVE_QQMA_LOCK:
        pending = _PRIVATE_MENU_PROACTIVE_QQMA_PENDING.pop(key, None)
    if pending is None:
        return {'started': False, 'reason': 'not_pending', 'job_id': key}
    if not menu_sent:
        plugin_audit('private_main_menu_proactive_qqma_cancelled', job_id=key, reason='menu_not_sent')
        return {'started': False, 'reason': 'menu_not_sent', 'job_id': key}
    _created_at, job = pending
    thread = threading.Thread(
        target=_run_private_main_menu_proactive_qqma,
        args=(key, job),
        name=f'private-menu-qqma-{key[:32]}',
        daemon=True,
    )
    try:
        plugin_audit('private_main_menu_proactive_qqma_async_started', job_id=key)
        thread.start()
    except Exception as exc:
        plugin_audit(
            'private_main_menu_proactive_qqma_async_start_failed',
            job_id=key,
            error_type=exc.__class__.__name__,
            error=str(exc)[:240],
        )
        return {'started': False, 'reason': 'thread_start_failed', 'job_id': key}
    return {'started': True, 'job_id': key, 'thread_name': thread.name}


def _strip_mentions(text: str, message_segments: list[dict] | None) -> str:
    result = str(text or '')
    for seg in message_segments or []:
        if not isinstance(seg, dict) or seg.get('type') != 'at':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        for token in [str(data.get('name') or ''), str(data.get('qq') or ''), str(data.get('display') or '')]:
            token = token.strip()
            if token:
                result = result.replace(f'@{token}', ' ')
    return re.sub(r'\s+', ' ', result).strip()


def _text_with_at_mentions(text: str, message_segments: list[dict] | None) -> str:
    return render_text_with_at_mentions(text, message_segments)


def _text_with_non_bot_at_mentions(text: str, message_segments: list[dict] | None, self_id: str) -> str:
    return render_text_preserving_context_mentions(text, message_segments, self_id)


def _mentioned_user_context(message_segments: list[dict] | None, self_id: str = '') -> list[dict[str, str]]:
    mentioned: list[dict[str, str]] = []
    seen: set[str] = set()
    sid = str(self_id or '').strip()
    for seg in message_segments or []:
        if not isinstance(seg, dict) or str(seg.get('type') or '') != 'at':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        uid = str(data.get('qq') or '').strip()
        if not uid or uid == sid or uid in seen:
            continue
        seen.add(uid)
        display = str(data.get('name') or data.get('display') or uid).strip()
        mentioned.append({'user_id': uid[:64], 'display': display[:80]})
        if len(mentioned) >= 8:
            break
    return mentioned


def _merge_reference_user_context(
    mentioned_users: list[dict[str, Any]] | None,
    alias_candidates: list[dict[str, Any]] | None,
    *,
    current_user_id: str = '',
) -> list[dict[str, str]]:
    referenced: list[dict[str, str]] = []
    seen: set[str] = set()
    current_uid = str(current_user_id or '').strip()
    for raw in [*(mentioned_users or []), *(alias_candidates or [])]:
        if not isinstance(raw, dict):
            continue
        uid = str(raw.get('user_id') or '').strip()
        if not uid or uid == current_uid or uid in seen:
            continue
        seen.add(uid)
        display = str(raw.get('display') or raw.get('matched_alias') or uid).strip()
        item = {'user_id': uid[:64], 'display': display[:80]}
        source = str(raw.get('source') or '').strip()
        if source:
            item['source'] = source[:80]
        matched_alias = str(raw.get('matched_alias') or '').strip()
        if matched_alias:
            item['matched_alias'] = matched_alias[:80]
        confidence = raw.get('confidence')
        if confidence is not None:
            item['confidence'] = str(confidence)[:16]
        referenced.append(item)
        if len(referenced) >= 8:
            break
    return referenced


def _is_leader_or_above(user_id: str | None) -> bool:
    return is_leader_or_above(user_id)


def _is_group_card_audit_command(content: str, message_segments: list[dict] | None) -> bool:
    return _strip_mentions(content, message_segments) in GROUP_CARD_AUDIT_COMMANDS


def _is_help_command(content: str, message_segments: list[dict] | None) -> bool:
    service = _plugin_service('help')
    return bool(service is not None and service.is_help_command(_strip_mentions(content, message_segments).strip()))


def _is_chat_gate_bypass(content: str, message_segments: list[dict] | None) -> bool:
    text = _strip_mentions(content, message_segments).strip()
    if not text:
        return True
    if _is_help_command(content, message_segments):
        return True
    service = _plugin_service('wotb')
    if service is not None and service.is_identity_bypass_command_text(text):
        return True
    if parse_acl_command(text)[0]:
        return True
    if text in {'团长帮助', '副团长帮助', 'help leader', 'help deputy', 'leader help', 'deputy help'}:
        return True
    return False


QQ_STICKER_IMAGE_MARKER_KEYS = {
    'emoji_id',
    'emojiId',
    'emoji_package_id',
    'emojiPackageId',
    'key',
    'summary',
    'face_id',
    'faceId',
    'template_id',
    'templateId',
}
QQ_STICKER_IMAGE_SUBTYPES = {'sticker', 'emoji', 'mface', 'market_face', 'marketface', 'face'}


def _is_qq_sticker_image_data(data: dict | None) -> bool:
    if not isinstance(data, dict):
        return False
    for key in QQ_STICKER_IMAGE_MARKER_KEYS:
        if str(data.get(key, '') or '').strip():
            return True
    sub_type = str(data.get('sub_type', '') or data.get('subType', '') or data.get('subtype', '') or '').strip().lower()
    return sub_type in QQ_STICKER_IMAGE_SUBTYPES


def _is_transferable_qq_chat_image(data: dict | None, *, image_context: str = 'current_user_message') -> bool:
    if not isinstance(data, dict):
        return False
    usable_ref = bool(str(data.get('url', '') or data.get('path', '') or data.get('file', '') or '').strip())
    if image_context == 'forward_record_image' or _is_qq_sticker_image_data(data):
        return usable_ref
    return True


def _has_qq_image(media: dict | None, message_segments: list[dict] | None) -> bool:
    return any(_is_transferable_qq_chat_image(item) for item in _iter_image_candidates(media, message_segments))


def _iter_image_candidates(media: dict | None, message_segments: list[dict] | None) -> list[dict]:
    candidates: list[dict] = []
    seen: set[str] = set()
    for item in list((media or {}).get('images', []) or []):
        if not isinstance(item, dict):
            continue
        key = str(sorted(item.items()))
        if key not in seen:
            seen.add(key)
            candidates.append(dict(item))
    for seg in message_segments or []:
        if not isinstance(seg, dict) or seg.get('type') != 'image':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        key = str(sorted(data.items()))
        if key not in seen:
            seen.add(key)
            candidates.append(dict(data))
    return candidates


def _iter_file_candidates(media: dict | None, message_segments: list[dict] | None) -> list[dict]:
    candidates: list[dict] = []
    seen: set[str] = set()
    for item in list((media or {}).get('files', []) or []):
        if not isinstance(item, dict):
            continue
        key = str(sorted(item.items()))
        if key not in seen:
            seen.add(key)
            candidates.append(dict(item))
    for seg in message_segments or []:
        if not isinstance(seg, dict) or seg.get('type') != 'file':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        key = str(sorted(data.items()))
        if key not in seen:
            seen.add(key)
            candidates.append(dict(data))
    return candidates


def _parse_cq_message_segments(raw_message: str) -> list[dict]:
    text = str(raw_message or '')
    if not text:
        return []
    segments: list[dict] = []
    pos = 0
    for match in re.finditer(r'\[CQ:([^,\]]+)((?:,[^\]]*)?)\]', text):
        if match.start() > pos:
            plain = html.unescape(text[pos:match.start()])
            if plain:
                segments.append({'type': 'text', 'data': {'text': plain}})
        seg_type = str(match.group(1) or '').strip()
        raw_args = str(match.group(2) or '')
        data: dict[str, Any] = {}
        for part in raw_args.split(','):
            if not part or '=' not in part:
                continue
            key, value = part.split('=', 1)
            key = str(key or '').strip()
            if key:
                data[key] = html.unescape(str(value or ''))
        if seg_type:
            segments.append({'type': seg_type, 'data': data})
        pos = match.end()
    if pos < len(text):
        plain = html.unescape(text[pos:])
        if plain:
            segments.append({'type': 'text', 'data': {'text': plain}})
    return segments


def _normalize_snowluma_message_segments(raw_message: Any) -> list[dict]:
    if isinstance(raw_message, list):
        return [dict(seg) for seg in raw_message if isinstance(seg, dict)]
    if isinstance(raw_message, str):
        parsed = _parse_cq_message_segments(raw_message)
        return parsed or ([{'type': 'text', 'data': {'text': raw_message}}] if raw_message else [])
    return [{'type': 'text', 'data': {'text': str(raw_message or '')}}] if raw_message else []


def _guess_image_mime(name: str) -> str:
    mime, _ = mimetypes.guess_type(str(name or ''))
    if isinstance(mime, str) and mime.startswith('image/'):
        return mime
    return 'image/jpeg'


def _file_name_from_candidate(item: dict | None) -> str:
    if not isinstance(item, dict):
        return ''
    for key in ('name', 'file_name', 'filename', 'fileName'):
        value = str(item.get(key) or '').strip()
        if value:
            return Path(value).name
    for key in ('path', 'file', 'url'):
        value = str(item.get(key) or '').strip()
        if value:
            return Path(value.split('?', 1)[0]).name
    return ''


def _file_mime_from_candidate(item: dict | None) -> str:
    if not isinstance(item, dict):
        return ''
    for key in ('mime_type', 'mimeType', 'mime', 'content_type', 'contentType'):
        value = str(item.get(key) or '').strip().lower()
        if value:
            return value.split(';', 1)[0].strip()
    name = _file_name_from_candidate(item)
    guessed, _ = mimetypes.guess_type(name)
    return str(guessed or '').lower()


def _is_text_file_candidate(item: dict | None) -> bool:
    name = _file_name_from_candidate(item)
    mime = _file_mime_from_candidate(item)
    suffix = Path(name).suffix.lower()
    return bool(mime.startswith('text/') or mime in TEXT_FILE_MIME_TYPES or suffix in TEXT_FILE_EXTENSIONS)


def _segments_to_text(segments: list[dict] | None) -> str:
    parts: list[str] = []
    for seg in segments or []:
        if not isinstance(seg, dict):
            continue
        seg_type = str(seg.get('type') or '')
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        if seg_type == 'text':
            parts.append(str(data.get('text', '') or ''))
        elif seg_type == 'at':
            name = str(data.get('name') or data.get('display') or data.get('qq') or '').strip()
            if name:
                parts.append(f'@{name}')
    return ''.join(parts).strip()


def _extract_media_from_segments(message_segments: list[dict] | None) -> dict[str, list[dict]]:
    media = {'images': [], 'audio': [], 'files': []}
    for seg in message_segments or []:
        if not isinstance(seg, dict):
            continue
        seg_type = str(seg.get('type') or '')
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        if seg_type == 'image':
            media['images'].append(dict(data))
        elif seg_type == 'record':
            media['audio'].append(dict(data))
        elif seg_type == 'file':
            media['files'].append(dict(data))
    return media


def _extract_quoted_message_id(message_segments: list[dict] | None) -> str:
    for seg in message_segments or []:
        if not isinstance(seg, dict) or str(seg.get('type') or '') != 'reply':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        quoted_message_id = str(data.get('id') or data.get('message_id') or '').strip()
        if quoted_message_id:
            return quoted_message_id
    return ''


def _onebot_message_id_int(value: str) -> int | None:
    text = str(value or '').strip()
    if not re.fullmatch(r'-?\d+', text):
        return None
    return int(text)


def _call_snowluma(path: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    from qq_agent_service.app.snowluma_client import get_snowluma_client
    result = get_snowluma_client().call_api(path, payload, timeout=15)
    return result.get('body') if result.get('ok') and isinstance(result.get('body'), dict) else None


def _resolve_quoted_message(message_segments: list[dict] | None, message_id: str) -> tuple[dict[str, Any] | None, list[dict], list[dict]]:
    quoted_message_id = _extract_quoted_message_id(message_segments)
    inline_text = ''
    for segment in message_segments or []:
        if not isinstance(segment, dict) or segment.get('type') != 'reply':
            continue
        data = segment.get('data') if isinstance(segment.get('data'), dict) else {}
        inline_text_value = data.get('text') or data.get('content') or data.get('body') or ''
        if isinstance(inline_text_value, list):
            inline_text = _segments_to_text(_normalize_snowluma_message_segments(inline_text_value))
        else:
            inline_text = str(inline_text_value).strip()
        if inline_text:
            break
    if quoted_message_id and inline_text:
        return {
            'quoted_message_id': quoted_message_id,
            'text': inline_text,
            'forward_record_expanded': False,
            'user_id': str(data.get('user_id') or data.get('sender_id') or data.get('qq') or '').strip(),
            'nickname': str((data.get('sender') or {}).get('nickname') if isinstance(data.get('sender'), dict) else '').strip(),
            'sender_card': str((data.get('sender') or {}).get('card') if isinstance(data.get('sender'), dict) else '').strip(),
            'message_segments': [],
            'media': {'images': [], 'audio': [], 'files': []},
            'image_count': 0,
            'source': 'inbound_reply_context',
        }, [], []
    quoted_message_id_int = _onebot_message_id_int(quoted_message_id)
    if not quoted_message_id or quoted_message_id_int is None:
        return None, [], []
    result = _call_snowluma('/get_msg', {'message_id': quoted_message_id_int})
    data = result.get('data') if isinstance(result, dict) else None
    if not isinstance(data, dict):
        return None, [], []
    raw_message = data.get('message', [])
    quoted_segments = _normalize_snowluma_message_segments(raw_message)
    quoted_media = _extract_media_from_segments(quoted_segments)
    text = _segments_to_text(quoted_segments)
    forward_text = ''
    forward_image_segments: list[dict] = []
    try:
        forward_results = snowluma_forward_records.fetch_forward_records_from_message(quoted_segments, text=text, limit_per_forward=50)
        forward_text = snowluma_forward_records.format_forward_records_for_observed(forward_results)
        forward_image_segments = snowluma_forward_records.image_segments_from_forward_results(forward_results, limit=FORWARD_RECORD_IMAGE_SOURCE_LIMIT)
    except Exception:
        forward_text = ''
        forward_image_segments = []
    quoted_attachments, attachment_audit = _prepare_image_tool_sources(quoted_media, quoted_segments, f'{message_id}-quoted', image_context='quoted_message')
    forward_attachments, forward_attachment_audit = _prepare_image_tool_sources({'images': [], 'audio': [], 'files': []}, forward_image_segments, f'{message_id}-quoted-forward', image_context='forward_record_image')
    quoted_attachments.extend(forward_attachments)
    attachment_audit.extend(forward_attachment_audit)
    if forward_text:
        text = f'{text}\n\n{forward_text}'.strip() if text else forward_text
    sender = data.get('sender', {}) if isinstance(data.get('sender'), dict) else {}
    summary = {
        'quoted_message_id': quoted_message_id,
        'text': text,
        'forward_record_expanded': bool(forward_text),
        'user_id': str(data.get('user_id', '') or ''),
        'nickname': str(sender.get('nickname') or ''),
        'sender_card': str(sender.get('card') or ''),
        'message_segments': quoted_segments,
        'media': quoted_media,
        'image_count': len(list(quoted_media.get('images', []) or [])),
    }
    return summary, quoted_attachments, attachment_audit


def _build_quoted_context_views(quoted: dict[str, Any] | None) -> tuple[str, dict[str, Any]]:
    if not isinstance(quoted, dict):
        return '', {'present': False, 'author': '', 'text': '', 'image_count': 0}
    sender_user_id = str(quoted.get('user_id') or '').strip()
    author = str(quoted.get('sender_card') or quoted.get('nickname') or sender_user_id or '').strip()
    text = str(quoted.get('text') or '').strip()
    image_count = int(quoted.get('image_count', 0) or 0)
    prompt_lines = ['[quoted_message]']
    quoted_message_id = str(quoted.get('quoted_message_id') or '').strip()
    if quoted_message_id:
        prompt_lines.append(f'message_id={quoted_message_id}')
    if sender_user_id:
        prompt_lines.append(f'user_id={sender_user_id}')
    if author:
        prompt_lines.append(f'sender={author}')
    if text:
        prompt_lines.append(f'text={text[:500]}')
    if image_count:
        prompt_lines.append(f'images={image_count}')
    payload = {'present': bool(text or image_count), 'author': author[:80], 'sender': author[:80], 'text': text[:1200], 'image_count': image_count, 'quoted_message_id': quoted_message_id, 'user_id': sender_user_id}
    return '\n'.join(prompt_lines), payload


def _observed_cache_message_id(message_id: str) -> str:
    return f'observed-{str(message_id or "").strip()}'


def _safe_inbound_image_name(message_id: str, index: int, suffix: str) -> str:
    stem = re.sub(r'[^A-Za-z0-9_.-]+', '-', str(message_id or '').strip())[:80].strip('.-')
    observed_cache = stem.startswith('observed-')
    if observed_cache:
        stem = stem[len('observed-'):].strip('.-')
    if not stem:
        stem = f'img-{uuid.uuid4().hex[:8]}'
    suffix = suffix.lower() if suffix else '.jpg'
    if suffix not in {'.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp', '.heic', '.heif'}:
        suffix = '.jpg'
    prefix = OBSERVED_INBOUND_IMAGE_PREFIX if observed_cache else 'qqagent-'
    return f'{prefix}{stem}---image-{index}{suffix}'


def _openclaw_inbound_image_path(message_id: str, index: int, suffix: str) -> Path:
    OPENCLAW_INBOUND_MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    return OPENCLAW_INBOUND_MEDIA_DIR / _safe_inbound_image_name(message_id, index, suffix)


def _prune_observed_inbound_images(now: float | None = None) -> tuple[int, int]:
    base = OPENCLAW_INBOUND_MEDIA_DIR
    if not base.exists() or not base.is_dir():
        return 0, 0
    cutoff = float(now if now is not None else time.time()) - OBSERVED_INBOUND_IMAGE_TTL_SECONDS
    removed = 0
    removed_bytes = 0
    for path in base.glob(f'{OBSERVED_INBOUND_IMAGE_PREFIX}*'):
        try:
            if not path.is_file() or path.stat().st_mtime >= cutoff:
                continue
            size = path.stat().st_size
            path.unlink()
            removed += 1
            removed_bytes += size
        except FileNotFoundError:
            continue
        except OSError:
            continue
    return removed, removed_bytes


def _materialize_openclaw_inbound_image(source_path: Path, message_id: str, index: int) -> tuple[str, str]:
    suffix = source_path.suffix.lower() or '.jpg'
    out_path = _openclaw_inbound_image_path(message_id, index, suffix)
    if source_path.resolve() != out_path.resolve():
        shutil.copyfile(source_path, out_path)
    return str(out_path.resolve()), out_path.name


def _download_inbound_image(url: str, message_id: str, index: int) -> tuple[str, str]:
    suffix = Path(url.split('?', 1)[0]).suffix.lower() or '.jpg'
    out_path = _openclaw_inbound_image_path(message_id, index, suffix)
    req = urllib.request.Request(url, headers={'User-Agent': 'QQAgent/1.0'})
    total = 0
    with urllib.request.urlopen(req, timeout=15) as resp:
        with out_path.open('wb') as f:
            while True:
                chunk = resp.read(64 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_INBOUND_IMAGE_BYTES:
                    raise ValueError('image_too_large')
                f.write(chunk)
    return str(out_path.resolve()), out_path.name


def _safe_downloaded_text_file_name(name: str, message_id: str, index: int) -> str:
    suffix = Path(str(name or '')).suffix.lower()
    if suffix not in TEXT_FILE_EXTENSIONS:
        suffix = '.txt'
    stem_source = Path(str(name or '')).stem or str(message_id or '') or f'file-{uuid.uuid4().hex[:8]}'
    stem = re.sub(r'[^A-Za-z0-9_.-]+', '-', stem_source)[:80].strip('.-') or f'file-{uuid.uuid4().hex[:8]}'
    return f'qqagent-{stem}---file-{index}{suffix}'


def _read_limited_text_file(path: Path) -> tuple[str, int]:
    if not path.exists() or not path.is_file():
        raise FileNotFoundError(str(path))
    size = path.stat().st_size
    if size > MAX_INBOUND_TEXT_FILE_BYTES:
        raise ValueError('text_file_too_large')
    data = path.read_bytes()
    if len(data) > MAX_INBOUND_TEXT_FILE_BYTES:
        raise ValueError('text_file_too_large')
    return data.decode('utf-8-sig', errors='replace'), len(data)


def _download_inbound_text_file(url: str, name: str, message_id: str, index: int) -> tuple[Path, int]:
    QQ_DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    out_path = QQ_DOWNLOAD_DIR / _safe_downloaded_text_file_name(name or url, message_id, index)
    req = urllib.request.Request(url, headers={'User-Agent': 'QQAgent/1.0'})
    total = 0
    with urllib.request.urlopen(req, timeout=15) as resp:
        with out_path.open('wb') as f:
            while True:
                chunk = resp.read(64 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_INBOUND_TEXT_FILE_BYTES:
                    raise ValueError('text_file_too_large')
                f.write(chunk)
    return out_path.resolve(), total


def _snowluma_file_to_host_path(file_id: str, name: str, message_id: str, index: int) -> Path:
    res = get_snowluma_client().get_file(file_id)
    if not bool(res.get('ok')):
        raise ValueError('snowluma_get_file_failed')
    data = ((res.get('body') or {}) if isinstance(res.get('body'), dict) else {}).get('data', {})
    data = data if isinstance(data, dict) else {}
    source = str(data.get('file') or data.get('url') or '').strip()
    file_name = str(data.get('file_name') or name or Path(source).name or f'file-{index}.txt').strip()
    if not source:
        raise ValueError('snowluma_get_file_empty')
    if source.startswith(('http://', 'https://')):
        path, _ = _download_inbound_text_file(source, file_name, message_id, index)
        return path
    local_source = Path(source)
    if local_source.exists() and local_source.is_file():
        return local_source.resolve()
    QQ_DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    out_path = QQ_DOWNLOAD_DIR / _safe_downloaded_text_file_name(file_name, message_id, index)
    result = subprocess.run(
        ['docker', 'cp', f'snowluma:{source}', str(out_path)],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if result.returncode != 0:
        raise ValueError('docker_cp_failed')
    return out_path.resolve()


def _prepare_text_file_sources(media: dict | None, message_segments: list[dict] | None, message_id: str) -> tuple[list[dict], list[dict]]:
    sources: list[dict] = []
    audit: list[dict] = []
    for idx, item in enumerate(_iter_file_candidates(media, message_segments)):
        if not _is_text_file_candidate(item):
            audit.append({'source': 'skipped', 'name': _file_name_from_candidate(item)[:120], 'mime_type': _file_mime_from_candidate(item), 'note': 'non_text_file'})
            continue
        name = _file_name_from_candidate(item) or f'file-{idx}.txt'
        mime_type = _file_mime_from_candidate(item) or 'text/plain'
        raw_path = str(item.get('path', '') or item.get('file', '') or '').strip()
        raw_url = str(item.get('url', '') or '').strip()
        raw_file_id = str(item.get('file_id', '') or item.get('fileId', '') or '').strip()
        try:
            source_path = Path(raw_path).resolve() if raw_path and Path(raw_path).exists() else None
            if source_path is None and raw_url.startswith(('http://', 'https://')):
                source_path, _ = _download_inbound_text_file(raw_url, name, message_id, idx)
            if source_path is None and raw_file_id:
                source_path = _snowluma_file_to_host_path(raw_file_id, name, message_id, idx)
            if source_path is None:
                raise FileNotFoundError('no_readable_text_file_source')
            text, byte_count = _read_limited_text_file(source_path)
        except Exception as exc:
            audit.append({'source': 'unresolved', 'name': name[:120], 'mime_type': mime_type, 'file_id_present': bool(raw_file_id), 'note': str(exc)[:120]})
            continue
        sources.append({
            'type': 'qq_chat_text_file',
            'index': idx,
            'name': name,
            'path': str(source_path),
            'mimeType': mime_type,
            'mime_type': mime_type,
            'text': text[:12000],
            'bytes': byte_count,
        })
        audit.append({'source': 'text_file', 'name': name[:120], 'mime_type': mime_type, 'bytes': byte_count, 'file_id_present': bool(raw_file_id)})
    return sources[:4], audit


def _prepare_image_tool_sources(media: dict | None, message_segments: list[dict] | None, message_id: str, *, image_context: str = 'current_user_message') -> tuple[list[dict], list[dict]]:
    image_sources: list[dict] = []
    audit: list[dict] = []
    if str(message_id or '').startswith('observed-'):
        removed_count, removed_bytes = _prune_observed_inbound_images()
        if removed_count:
            audit.append({'source': 'ttl_cleanup', 'name': OBSERVED_INBOUND_IMAGE_PREFIX, 'mime_type': '', 'file_id_present': False, 'note': 'observed_inbound_image_ttl_24h', 'removed_count': removed_count, 'removed_bytes': removed_bytes, 'image_context': image_context})
    for idx, item in enumerate(_iter_image_candidates(media, message_segments)):
        raw_url = str(item.get('url', '') or '').strip()
        raw_path = str(item.get('path', '') or item.get('file', '') or '').strip()
        raw_file_id = str(item.get('file_id', '') or '').strip()
        chosen_path = ''
        source = ''
        note = ''
        if not _is_transferable_qq_chat_image(item, image_context=image_context):
            audit.append({
                'source': 'skipped',
                'name': Path(raw_path or raw_url).name[:120],
                'mime_type': '',
                'file_id_present': bool(raw_file_id),
                'note': 'qq_sticker_image_skipped',
                'image_context': image_context,
                'is_quoted_image': image_context == 'quoted_message',
                'is_forward_record_image': image_context == 'forward_record_image',
            })
            continue
        if raw_path:
            candidate = Path(raw_path)
            if candidate.exists() and candidate.is_file():
                chosen_path, _ = _materialize_openclaw_inbound_image(candidate, message_id, idx)
                source = 'openclaw_inbound_media'
            else:
                note = 'local_path_missing'
        if not chosen_path and raw_url.startswith(('http://', 'https://')):
            try:
                chosen_path, _ = _download_inbound_image(raw_url, message_id, idx)
                source = 'downloaded_url'
            except Exception as exc:
                note = exc.__class__.__name__ if exc.__class__.__name__ != 'ValueError' else str(exc)
        if chosen_path:
            path_obj = Path(chosen_path)
            mime_type = _guess_image_mime(path_obj.name)
            image_sources.append({
                'type': 'qq_chat_image_path',
                'index': idx,
                'path': chosen_path,
                'name': path_obj.name,
                'mimeType': mime_type,
                'mime_type': mime_type,
                'source': source,
                'image_context': image_context,
                'is_quoted_image': image_context == 'quoted_message',
                'is_forward_record_image': image_context == 'forward_record_image',
            })
            audit.append({'source': source, 'name': path_obj.name, 'mime_type': mime_type, 'file_id_present': bool(raw_file_id), 'image_context': image_context, 'is_quoted_image': image_context == 'quoted_message', 'is_forward_record_image': image_context == 'forward_record_image'})
        else:
            audit.append({'source': source or 'unresolved', 'name': Path(raw_path or raw_url).name[:120], 'mime_type': '', 'file_id_present': bool(raw_file_id), 'note': note or ('file_id_only' if raw_file_id else 'no_usable_image_ref')})
    return image_sources[:QQMA_IMAGE_TOOL_SOURCE_LIMIT], audit



def _append_forward_records_context(content: str, raw_text: str, message_segments: list[dict] | None, audit_events: list[dict], *, group_id: str | None, user_id: str | None, message_id: str) -> tuple[str, str, str, list[dict]]:
    source_text = str(raw_text or content or '')
    results = snowluma_forward_records.fetch_forward_records_from_message(message_segments, text=source_text, limit_per_forward=50)
    forward_text = snowluma_forward_records.format_forward_records_for_observed(results)
    if not forward_text:
        return content, raw_text, '', []
    audit_events.append({'event_type': 'snowluma_forward_records_context_loaded', 'payload': {
        'group_id': str(group_id or ''),
        'user_id': str(user_id or ''),
        'message_id': str(message_id or ''),
        'forward_count': len(results),
        'chars': len(forward_text),
    }})
    next_content = f'{str(content or "").strip()}\n\n{forward_text}'.strip()
    next_raw_text = f'{str(raw_text or "").strip()}\n\n{forward_text}'.strip()
    forward_image_segments = snowluma_forward_records.image_segments_from_forward_results(results, limit=FORWARD_RECORD_IMAGE_SOURCE_LIMIT)
    return next_content, next_raw_text, forward_text, forward_image_segments

def handle_message(scene: str, user_id: str | None, group_id: str | None, content: str, message_id: str = '', debug_backend: str = '', debug_sync: bool = False, debug_skip_cache: bool = False, display_name: str = '', raw_text: str = '', media: dict | None = None, message_segments: list[dict] | None = None, timestamp: str = '', debug_force_persistent_fail: bool = False, debug_skip_rate_limit: bool = False, dry_run: bool = False, sender_card: str = '', nickname: str = '', sender_title: str = '', sender_role: str = '', observed_non_at: bool = False, raw_message_id: str = '', ingress_started_at: float = 0.0, trusted_identity: bool = False, transport: str = 'snowluma', reply_to_bot_mention: bool = False, account_id: str = '') -> tuple[str, list[dict]]:
    audit_events: list[dict] = []
    inbound_transport = str(transport or 'snowluma').strip().lower()
    if inbound_transport not in {'snowluma', 'qqbot'}:
        inbound_transport = 'snowluma'
    trace_id = _trace_id_for_message(message_id, ingress_started_at)
    bot_self_id = _bot_self_id()
    qq_at_segment_hit = bool(scene == 'private' or any(seg.get('type') == 'at' and str((seg.get('data') or {}).get('qq', '')).strip() == bot_self_id for seg in (message_segments or []) if isinstance(seg, dict)))
    textual_hit, textual_source, matched_prefix, clean_content = _extract_textual_bot_mention(content)
    if not textual_hit:
        raw_hit, raw_source, raw_prefix, raw_clean = _extract_textual_bot_mention(raw_text)
        if raw_hit:
            textual_hit, textual_source, matched_prefix = raw_hit, raw_source, raw_prefix
            clean_content = raw_clean
            if not str(content or '').strip() and str(raw_clean or '').strip():
                content = str(raw_clean or '').strip()
    has_bot_mention = bool(qq_at_segment_hit or textual_hit or (scene == 'group' and reply_to_bot_mention))
    mention_source = 'qq_at_segment' if qq_at_segment_hit else (textual_source if textual_hit else ('reply_to_bot' if scene == 'group' and reply_to_bot_mention else 'none'))
    if has_bot_mention and observed_non_at:
        observed_non_at = False
        audit_events.append({'event_type': 'observed_non_at_overridden_by_bot_mention', 'payload': {'message_id': str(message_id or ''), 'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'mention_source': mention_source}})

    if scene == 'group' and not qq_at_segment_hit:
        if textual_hit:
            audit_events.append({'event_type': 'textual_bot_mention_detected', 'payload': {'raw_content': str(content or '')[:200], 'clean_content': str(clean_content or '')[:200], 'mention_source': mention_source, 'matched_prefix': matched_prefix[:40]}})
            audit_events.append({'event_type': 'bot_mention_normalized', 'payload': {'raw_content': str(content or '')[:200], 'clean_content': str(clean_content or '')[:200], 'mention_source': mention_source, 'matched_prefix': matched_prefix[:40]}})
            content = clean_content or ''
        else:
            if re.search(r'alyx', str(content or ''), flags=re.I):
                audit_events.append({'event_type': 'textual_bot_mention_ignored', 'payload': {'raw_content': str(content or '')[:200], 'clean_content': str(content or '')[:200], 'mention_source': 'none', 'matched_prefix': ''}})

    audit_events.append({'event_type': 'router_entry', 'payload': {'trace_id': trace_id, 'content_received_by_router': str(content or '')[:200], 'task_type_initial': '', 'route_candidate': 'precheck', 'has_image': bool(((media or {}).get('images') or [])), 'is_at_bot': has_bot_mention, 'mention_source': mention_source, 'reply_to_bot_mention': bool(reply_to_bot_mention), 'message_id': str(message_id or ''), 'transport': inbound_transport}})
    _append_ingress_perf(audit_events, stage='router_entry', ingress_started_at=ingress_started_at, message_id=message_id, scene=scene, user_id=user_id, group_id=group_id, mention_source=mention_source)

    if _is_private_qq_auto_reply(scene, content, raw_text):
        audit_events.append({'event_type': 'private_qq_auto_reply_suppressed', 'payload': {'user_id': str(user_id or ''), 'message_id': str(message_id or ''), 'content_preview': str(content or raw_text or '')[:120]}})
        return '', audit_events

    slash_handled, slash_reply = maybe_handle_slash_command(
        scene=scene,
        user_id=user_id,
        group_id=group_id,
        content=content,
        message_id=str(message_id or ''),
    )
    if slash_handled:
        audit_events.append({'event_type': 'qqma_slash_command_handled', 'payload': {
            'user_id': str(user_id or ''),
            'group_id': str(group_id or ''),
            'message_id': str(message_id or ''),
            'command_preview': str(content or '')[:120],
        }})
        return slash_reply, audit_events

    action, target = parse_acl_command(content)
    if action and not target:
        target = extract_acl_target_from_segments(message_segments, self_id=bot_self_id)
    if action:
        if action == 'list':
            return acl_summary(target), audit_events
        role = 'leader' if action in {'grant_leader', 'revoke_leader'} else 'deputy'
        auth_action = 'grant' if action.startswith('grant') else ('revoke' if action.startswith('revoke') else action)
        audit_events.append({'event_type': 'role_auth_command_received', 'payload': {'actor_user_id': str(user_id or ''), 'target_user_id': str(target or ''), 'role': role, 'action': auth_action, 'actor_is_system_master': bool(is_system_master(user_id))}})

        if action in {'grant_leader', 'grant_deputy', 'revoke_leader', 'revoke_deputy'} and not target:
            audit_events.append({'event_type': 'role_auth_denied', 'payload': {'actor_user_id': str(user_id or ''), 'target_user_id': '', 'role': role, 'action': auth_action, 'actor_is_system_master': bool(is_system_master(user_id)), 'reason': 'target_missing'}})
            return '请指定要授权的用户喵。', audit_events

        if not is_system_master(user_id):
            audit_events.append({'event_type': 'role_auth_denied', 'payload': {'actor_user_id': str(user_id or ''), 'target_user_id': str(target or ''), 'role': role, 'action': auth_action, 'actor_is_system_master': False, 'reason': 'system_master_required'}})
            return '授权/撤销角色只能由系统维护者执行喵。', audit_events

        if action == 'grant_leader' and target:
            if target in role_members('leader'):
                return '该用户已经是团长喵。', audit_events
            grant(target, role='leader')
            audit_events.append({'event_type': 'role_auth_target_updated', 'payload': {'actor_user_id': str(user_id or ''), 'target_user_id': str(target), 'role': 'leader', 'action': 'grant', 'actor_is_system_master': bool(is_system_master(user_id))}})
            return '授权团长成功喵。', audit_events
        if action == 'grant_deputy' and target:
            if target in role_members('deputy'):
                return '该用户已经是副团长喵。', audit_events
            grant(target, role='deputy')
            audit_events.append({'event_type': 'role_auth_target_updated', 'payload': {'actor_user_id': str(user_id or ''), 'target_user_id': str(target), 'role': 'deputy', 'action': 'grant', 'actor_is_system_master': bool(is_system_master(user_id))}})
            return '授权副团长成功喵。', audit_events
        if action == 'revoke_leader' and target:
            if is_system_master(target):
                return '不能撤销系统维护者喵。', audit_events
            if target not in role_members('leader'):
                return '该用户不是团长喵。', audit_events
            revoke_role(target, 'leader')
            audit_events.append({'event_type': 'role_auth_target_removed', 'payload': {'actor_user_id': str(user_id or ''), 'target_user_id': str(target), 'role': 'leader', 'action': 'revoke', 'actor_is_system_master': bool(is_system_master(user_id))}})
            return '已撤销该用户的团长权限喵。', audit_events
        if action == 'revoke_deputy' and target:
            if is_system_master(target):
                return '不能撤销系统维护者喵。', audit_events
            if target not in role_members('deputy'):
                return '该用户不是副团长喵。', audit_events
            revoke_role(target, 'deputy')
            audit_events.append({'event_type': 'role_auth_target_removed', 'payload': {'actor_user_id': str(user_id or ''), 'target_user_id': str(target), 'role': 'deputy', 'action': 'revoke', 'actor_is_system_master': bool(is_system_master(user_id))}})
            return '已撤销该用户的副团长权限喵。', audit_events

    cfg = load_config()
    _forward_image_segments: list[dict] = []
    _forward_records_text = ''
    input_cfg = (cfg.get('input_policy', {}) or {}) if isinstance(cfg, dict) else {}
    inbound_text_max_chars = int(input_cfg.get('inbound_text_max_chars', 300) or 300)
    if inbound_text_max_chars > 0:
        original_content = str(content or '')
        original_raw_text = str(raw_text or '')
        is_role_exempt = is_leader_or_above(user_id)
        if (len(original_content) > inbound_text_max_chars or len(original_raw_text) > inbound_text_max_chars) and not is_role_exempt:
            audit_events.append({'event_type': 'input_text_rejected_too_long', 'payload': {'original_content_len': len(original_content), 'original_raw_text_len': len(original_raw_text), 'max_chars': inbound_text_max_chars}})
            return '这么多看不完喵，想清楚再发哦。', audit_events
        if (len(original_content) > inbound_text_max_chars or len(original_raw_text) > inbound_text_max_chars) and is_role_exempt:
            audit_events.append({'event_type': 'input_text_limit_bypassed_for_privileged_role', 'payload': {'user_id': str(user_id or ''), 'original_content_len': len(original_content), 'original_raw_text_len': len(original_raw_text), 'max_chars': inbound_text_max_chars}})
    try:
        content, raw_text, _forward_records_text, _forward_image_segments = _append_forward_records_context(content, raw_text, message_segments, audit_events, group_id=group_id, user_id=user_id, message_id=str(message_id or ''))
        if _forward_records_text and scene == 'group':
            forward_ids = [
                *snowluma_forward_records.extract_forward_segment_ids(message_segments),
                *snowluma_forward_records.extract_forward_ids_from_text(str(raw_text or content or '')),
            ]
            incident = record_forward_incident(
                user_id=user_id,
                group_id=group_id,
                message_id=_current_inbound_qq_message_id(message_id, raw_message_id),
                text=_forward_records_text,
                forward_ids=forward_ids,
                observed_at=timestamp,
            )
            audit_events.append({'event_type': 'forward_incident_indexed', 'payload': {
                'group_id': str(group_id or ''),
                'user_id': str(user_id or ''),
                'message_id': _current_inbound_qq_message_id(message_id, raw_message_id),
                'recorded': bool(incident.get('recorded')),
                'event_id': str(incident.get('event_id') or ''),
            }})
    except Exception as exc:
        audit_events.append({'event_type': 'snowluma_forward_records_context_failed', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(message_id or ''), 'error_type': exc.__class__.__name__, 'error': str(exc)[:300]}})
    chat_gate_enabled = bool(scene == 'group' and is_feature_enabled(group_id, 'chat_gate'))
    bypass_hit = _is_chat_gate_bypass(content, message_segments)
    if chat_gate_enabled and trusted_identity:
        bypass_hit = True
        audit_events.append({'event_type': 'chat_gate_identity_trusted_adapter_bypass', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'identity_source': 'qqbot_explicit_mapping'}})
    if chat_gate_enabled and observed_non_at and not bypass_hit:
        audit_events.append({'event_type': 'chat_gate_identity_skipped_for_observed_non_at', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(message_id or '')}})
    if chat_gate_enabled and not bypass_hit and not observed_non_at:
        wotb_service = _plugin_service('wotb')
        if wotb_service is None:
            _PLUGIN_RUNTIME.services.audit('wotb_service_unavailable_gate_closed', group_id=str(group_id or ''), user_id=str(user_id or ''), message_id=str(message_id or ''))
            return '身份验证服务暂不可用，请稍后再试。', audit_events
        gate = wotb_service.chat_gate_identity_check({
            'scene': scene,
            'user_id': str(user_id or ''),
            'group_id': str(group_id or ''),
            'display_name': display_name,
            'sender_card': sender_card,
            'nickname': nickname,
            'sender_title': sender_title,
            'raw_text': raw_text,
            'media': media or {},
            'message_segments': message_segments or [],
            'message_id': message_id,
            'timestamp': timestamp,
            'content': content,
            'dry_run': dry_run,
        }, content)
        if not bool(gate.get('allowed', False)):
            reply_text = str(gate.get('reply') or '')
            if reply_text:
                _append_conversation_turn(user_id, group_id, 'assistant', reply_text)
                return reply_text, audit_events
        elif str(gate.get('warn') or '').strip():
            audit_events.append({'event_type': 'chat_gate_identity_warn', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'warn': str(gate.get('warn') or '')[:160]}})

    pre_all_members = _PLUGIN_RUNTIME.dispatch_named_legacy('all_members_counter', content, {
        'scene': scene,
        'user_id': str(user_id or ''),
        'group_id': str(group_id or ''),
        'display_name': display_name,
        'sender_card': sender_card,
        'nickname': nickname,
        'sender_title': sender_title,
        'sender_role': sender_role,
        'raw_text': raw_text,
        'media': media or {},
        'message_segments': message_segments or [],
        'message_id': message_id,
        'timestamp': timestamp,
        'content': content,
        'dry_run': dry_run,
    })
    if isinstance(pre_all_members, dict) and pre_all_members.get('handled'):
        return str(pre_all_members.get('reply') or ''), audit_events
    if isinstance(pre_all_members, str) and pre_all_members:
        return pre_all_members, audit_events

    if scene in {'group', 'private'} and str(user_id or '').strip():
        try:
            record_qqma_inbound_activity(
                route_scene=scene,
                group_id=group_id,
                user_id=user_id,
                message_id=str(message_id or ''),
                text=str(raw_text or content or ''),
            )
        except Exception as exc:
            audit_events.append({'event_type': 'qqma_proactive_activity_record_failed', 'payload': {'scene': scene, 'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(message_id or ''), 'error_type': exc.__class__.__name__}})

    if scene == 'group' and not has_bot_mention:
        recent = get_recent(user_id, group_id, limit=3)
        group_member_identity = _read_group_member_identity_for_prompt(
            scene=scene, group_id=group_id, user_id=user_id, audit_events=audit_events,
            route='observed_non_at_recent', transport=inbound_transport,
            display_name=display_name, sender_card=sender_card, nickname=nickname,
            sender_title=sender_title, sender_role=sender_role,
        )
        current_speaker = _build_current_speaker(scene, user_id, group_id, display_name, sender_card, nickname, sender_title=sender_title, sender_role=sender_role, group_member_identity=group_member_identity)
        recent_identity = _recent_identity_from_speaker(current_speaker, display_name=display_name, sender_card=sender_card, nickname=nickname)
        _append_conversation_turn(
            user_id,
            group_id,
            'user',
            content,
            message_id=str(message_id or ''),
            qqa_message_id=str(raw_message_id or ''),
            display_name=recent_identity['display_name'],
            sender_card=recent_identity['sender_card'],
            nickname=recent_identity['nickname'],
        )
        try:
            update_user_seen(str(user_id or ''), str(group_id or ''), display_name=str(recent_identity['display_name'] or recent_identity['nickname'] or ''), card=str(recent_identity['sender_card'] or ''), message_preview=str(content or ''))
        except Exception:
            pass
        if not str(current_speaker.get('user_id') or '').strip():
            audit_events.append({'event_type': 'current_speaker_missing_blocked', 'payload': {'sender_user_id': str(user_id or ''), 'group_id': str(group_id or ''), 'route': 'observed_non_at'}})
            return '__NO_REPLY__', audit_events
        audit_events.append({'event_type': 'current_speaker_identity_built', 'payload': {
            'group_id': str(group_id or ''),
            'sender_user_id': str(user_id or ''),
            'sender_card': str(recent_identity['sender_card'] or '')[:80],
            'sender_nickname': str(recent_identity['nickname'] or '')[:80],
            'route': 'observed_non_at',
        }})
        cleaned = _strip_mentions(str(raw_text or content or ''), message_segments)
        cleaned = re.sub(r'\s+', ' ', cleaned).strip()
        if cleaned in {'[图片]', '[CQ:image]', '【图片】', '图片'}:
            cleaned = ''
        memory_text = str(raw_text or content or '')
        if memory_text.strip():
            append_group_memory(
                str(group_id or ''),
                str(user_id or ''),
                memory_text,
                sender_card=str(recent_identity['sender_card'] or ''),
                display_name=str(recent_identity['display_name'] or ''),
                nickname=str(recent_identity['nickname'] or ''),
                source='group_observed_chat',
                confidence=0.60,
                message_id=_current_inbound_qq_message_id(message_id, raw_message_id),
            )
        if not cleaned:
            audit_events.append({'event_type': 'observed_non_at_skipped_empty', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(message_id or ''), 'chars': 0}})
            return '__NO_REPLY__', audit_events
        high_frequency_context = _record_observed_user_message_for_high_frequency(scene=scene, group_id=group_id, user_id=user_id)
        high_frequency_triggered = bool(high_frequency_context.get('triggered'))
        if high_frequency_triggered:
            audit_events.append({'event_type': 'observed_non_at_high_frequency_detected', 'payload': {
                'group_id': str(group_id or ''),
                'user_id': str(user_id or ''),
                'message_id': str(message_id or ''),
                'count': int(high_frequency_context.get('count') or 0),
                'threshold': int(high_frequency_context.get('threshold') or HIGH_FREQUENCY_OBSERVED_THRESHOLD),
                'window_seconds': int(high_frequency_context.get('window_seconds') or HIGH_FREQUENCY_OBSERVED_WINDOW_SECONDS),
                'includes_media_messages': False,
            }})
        refusal_category = _classify_group_session_refusal(scene, cleaned)
        if refusal_category:
            audit_events.append({'event_type': 'qqma_group_session_c_refusal_no_reply', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(message_id or ''), 'category': refusal_category, 'route': 'observed_non_at'}})
            return '__NO_REPLY__', audit_events
        team_service = _plugin_service('team_match')
        team_match_keyword_hit = bool(team_service is not None and team_service.is_keyword_message(cleaned, {
            'scene': scene,
            'group_id': str(group_id or ''),
            'user_id': str(user_id or ''),
            'message_id': str(message_id or ''),
        }))
        if team_match_keyword_hit:
            direct_team_match = _route_named_plugin('team_match', cleaned, {
                'recent': recent,
                'scene': scene,
                'user_id': str(user_id or ''),
                'group_id': str(group_id or ''),
                'display_name': display_name,
                'sender_card': sender_card,
                'nickname': nickname,
                'sender_title': sender_title,
                'sender_role': sender_role,
                'raw_text': raw_text,
                'media': media or {},
                'message_segments': message_segments or [],
                'message_id': str(message_id or ''),
                'timestamp': timestamp,
                'content': cleaned,
                'dry_run': dry_run,
            })
            if isinstance(direct_team_match, dict) and direct_team_match.get('handled'):
                reply_text = str(direct_team_match.get('reply') or '')
                audit_events.append({'event_type': 'observed_non_at_team_match_direct_handled', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(message_id or ''), 'action': str(direct_team_match.get('action') or ''), 'has_reply': bool(reply_text)}})
                if reply_text:
                    _append_conversation_turn(user_id, group_id, 'assistant', reply_text)
                return reply_text or '__NO_REPLY__', audit_events
            if isinstance(direct_team_match, str) and direct_team_match.strip():
                audit_events.append({'event_type': 'observed_non_at_team_match_direct_handled', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(message_id or ''), 'action': 'team_match', 'has_reply': True}})
                _append_conversation_turn(user_id, group_id, 'assistant', direct_team_match)
                return direct_team_match, audit_events
        if high_frequency_triggered:
            high_frequency_text = cleaned or _observed_message_summary_for_high_frequency(content, raw_text, media, message_segments)
            _submit_selected_observed_non_at(
                audit_events=audit_events,
                content=high_frequency_text,
                cleaned=high_frequency_text,
                raw_text=raw_text,
                scene=scene,
                user_id=user_id,
                group_id=group_id,
                message_id=str(message_id or ''),
                display_name=display_name,
                sender_card=sender_card,
                nickname=nickname,
                current_speaker=current_speaker,
                recent=recent,
                media=media,
                message_segments=message_segments,
                team_match_keyword_hit=team_match_keyword_hit,
                has_forward_card=any(isinstance(seg, dict) and str(seg.get('type') or '') == 'forward' for seg in (message_segments or [])),
                forward_image_segments=_forward_image_segments,
                raw_message_id=str(raw_message_id or ''),
                submit_reason='high_frequency',
                high_frequency_context=high_frequency_context,
                transport=inbound_transport,
                account_id=account_id,
            )
            return '__NO_REPLY__', audit_events
        has_forward_card = any(isinstance(seg, dict) and str(seg.get('type') or '') == 'forward' for seg in (message_segments or []))
        has_forward_context = bool(has_forward_card or _forward_records_text or _forward_image_segments)
        newcomer_active = bool(active_newcomer_followup(group_id, user_id))
        if newcomer_active:
            if is_qqma_access_blocked(user_id):
                audit_events.append({'event_type': 'qqma_access_blocked', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(message_id or ''), 'route': 'observed_newcomer'}})
                return '__NO_REPLY__', audit_events
            try:
                result = submit_newcomer_non_at_message(
                    group_id=str(group_id or ''),
                    user_id=str(user_id or ''),
                    text=cleaned,
                    message_id=str(message_id or ''),
                    recent=recent,
                    current_speaker=current_speaker,
                )
                audit_events.append({'event_type': 'newcomer_non_at_qqma_submitted', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(message_id or ''), 'chars': len(cleaned), 'submitted': bool(result.get('submitted')), 'session_key': str(result.get('session_key') or ''), 'reason': str(result.get('reason') or '')}})
            except Exception as exc:
                audit_events.append({'event_type': 'newcomer_non_at_qqma_submit_failed', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(message_id or ''), 'error_type': exc.__class__.__name__, 'error_message': str(exc)[:300]}})
            return '__NO_REPLY__', audit_events
        if _is_help_command(cleaned, message_segments):
            help_reply = _route_named_plugin('help', cleaned, {'scene': scene, 'user_id': str(user_id or ''), 'group_id': str(group_id or ''), 'message_id': message_id})
            reply_text = str(help_reply.get('reply') or '') if isinstance(help_reply, dict) else str(help_reply or '')
            audit_events.append({'event_type': 'observed_non_at_direct_local_command_handled', 'payload': {'route': 'help', 'message_id': str(message_id or '')}})
            if reply_text:
                _append_conversation_turn(user_id, group_id, 'assistant', reply_text)
            return reply_text or '__NO_REPLY__', audit_events
        skill_reply = _route_plugins(cleaned, {'recent': recent, 'scene': scene, 'user_id': str(user_id or ''), 'group_id': str(group_id or ''), 'display_name': display_name, 'sender_card': sender_card, 'nickname': nickname, 'sender_title': sender_title, 'sender_role': sender_role, 'raw_text': raw_text, 'media': media or {}, 'message_segments': message_segments or [], 'message_id': message_id, 'timestamp': timestamp, 'content': content, 'dry_run': dry_run})
        if isinstance(skill_reply, dict) and skill_reply.get('handled'):
            reply_text = str(skill_reply.get('reply') or '')
            _record_arsenal_instruction_interaction(
                skill_reply,
                user_id=user_id,
                group_id=group_id,
                user_text=cleaned,
                message_id=str(message_id or ''),
                display_name=display_name,
                sender_card=sender_card,
                nickname=nickname,
            )
            instruction_reply = skill_reply.get('qqma_unread_instruction_reply') is True
            audit_events.append({'event_type': 'observed_non_at_direct_local_command_handled', 'payload': {'route': 'skill', 'has_reply': bool(reply_text), 'message_id': str(message_id or '')}})
            if reply_text:
                _append_conversation_turn(user_id, group_id, 'assistant', reply_text, instruction_interaction=instruction_reply)
            return reply_text, audit_events
        if skill_reply:
            audit_events.append({'event_type': 'observed_non_at_direct_local_command_handled', 'payload': {'route': 'skill', 'has_reply': True, 'message_id': str(message_id or '')}})
            _append_conversation_turn(user_id, group_id, 'assistant', skill_reply)
            return skill_reply, audit_events
        if not (team_match_keyword_hit or has_forward_context):
            audit_events.append({'event_type': 'observed_non_at_skipped_tick_owned', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(message_id or ''), 'chars': len(cleaned), 'reason': 'ordinary_non_at_replaced_by_proactive_scheduler'}})
            return '__NO_REPLY__', audit_events
        _submit_selected_observed_non_at(
            audit_events=audit_events,
            content=content,
            cleaned=cleaned,
            raw_text=raw_text,
            scene=scene,
            user_id=user_id,
            group_id=group_id,
            message_id=str(message_id or ''),
            display_name=display_name,
            sender_card=sender_card,
            nickname=nickname,
            current_speaker=current_speaker,
            recent=recent,
            media=media,
            message_segments=message_segments,
            team_match_keyword_hit=team_match_keyword_hit,
            has_forward_card=has_forward_context,
            forward_image_segments=_forward_image_segments,
            raw_message_id=str(raw_message_id or ''),
            submit_reason='observed_non_at',
            transport=inbound_transport,
            account_id=account_id,
        )
        return '__NO_REPLY__', audit_events

    if not has_access(user_id):
        audit_events.append({'event_type': 'acl_entry_gate_bypassed', 'payload': {'user_id': str(user_id or ''), 'group_id': str(group_id or ''), 'reason': 'acl_reserved_for_feature_permissions'}})

    affinity_cmd = _parse_affinity_command(content, message_segments)
    if bool(affinity_cmd.get('handled')):
        action = str(affinity_cmd.get('action') or '')
        if action == 'self_view':
            reply_text = get_affinity_status_text(str(user_id or ''), include_score=False)
            _append_conversation_turn(user_id, group_id, 'assistant', reply_text)
            return reply_text, audit_events
        if action == 'self_memory_album':
            reply_text = get_memory_album_text(str(user_id or ''))
            _append_conversation_turn(user_id, group_id, 'assistant', reply_text)
            return reply_text, audit_events
        if action == 'self_weekly_settlement':
            reply_text = get_weekly_settlement_text(str(user_id or ''))
            _append_conversation_turn(user_id, group_id, 'assistant', reply_text)
            return reply_text, audit_events
        if action in {'view_user', 'adjust_user', 'reset_user'}:
            if not is_system_master(user_id):
                return '该命令仅 system master 可用喵。', audit_events
            target_uid = str(affinity_cmd.get('target_user_id') or '').strip()
            if not target_uid:
                return '请先 @目标用户喵。', audit_events
            if action == 'view_user':
                if is_affinity_external_query_protected(target_uid):
                    return '这个用户的好感度不支持被“他的好感度”查询喵。', audit_events
                reply_text = get_affinity_status_text(target_uid, include_score=True, display_name=_affinity_target_display_name(target_uid, message_segments, group_id=str(group_id or '')))
                _append_conversation_turn(user_id, group_id, 'assistant', reply_text)
                return reply_text, audit_events
            if action == 'adjust_user':
                delta = int(affinity_cmd.get('delta', 0) or 0)
                profile = load_user_profile(target_uid)
                aff = get_affinity_context(profile)
                new_score = int(aff.get('score', 50) or 50) + delta
                ret = set_affinity_score(target_uid, new_score, reason=str(affinity_cmd.get('reason') or ''), operator_user_id=str(user_id or ''))
                if not ret.get('updated'):
                    return '调整失败喵。', audit_events
                reply_text = f"已调整好感度：{ret.get('old_score')} -> {ret.get('new_score')} ({ret.get('level')})"
                _append_conversation_turn(user_id, group_id, 'assistant', reply_text)
                return reply_text, audit_events
            if action == 'reset_user':
                ret = reset_affinity(target_uid, operator_user_id=str(user_id or ''))
                reply_text = f"已重置好感度到 {ret.get('new_score', 50)} ({ret.get('level','neutral')})"
                _append_conversation_turn(user_id, group_id, 'assistant', reply_text)
                return reply_text, audit_events

    allow_group_card_audit_bypass = _is_group_card_audit_command(content, message_segments) and _is_leader_or_above(user_id)
    allow_help_bypass = _is_help_command(content, message_segments)

    weekly_report_control = _is_weekly_report_control(content, raw_text, group_id)
    if debug_skip_rate_limit:
        audit_events.append({'event_type': 'debug_skip_rate_limit_used', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or '')}})
    rate_limit_interval = 0.1 if scene == 'private' else 0.9
    if not weekly_report_control and not check_rate_limit(user_id, group_id, skip=debug_skip_rate_limit, min_interval_seconds=rate_limit_interval):
        audit_events.append({'event_type': 'rate_limit_rejected', 'payload': {'scene': scene, 'user_id': str(user_id or ''), 'group_id': str(group_id or ''), 'min_interval_seconds': rate_limit_interval, 'message_id': str(message_id or '')}})
        return '现在消息有点多，稍后再试。', audit_events
    if weekly_report_control:
        audit_events.append({'event_type': 'weekly_report_rate_limit_bypassed', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or '')}})

    handled_reset, reset_reply = maybe_handle_reset_command(content, group_id, user_id, user_id)
    if handled_reset:
        return reset_reply, audit_events

    pdf_context = extract_pdf_context(content, {'scene': scene, 'user_id': str(user_id or ''), 'group_id': str(group_id or ''), 'display_name': display_name, 'sender_card': sender_card, 'nickname': nickname, 'sender_title': sender_title, 'sender_role': sender_role, 'raw_text': raw_text, 'media': media or {}, 'message_segments': message_segments or [], 'message_id': message_id, 'timestamp': timestamp, 'content': content})
    if isinstance(pdf_context, dict) and pdf_context.get('prompt'):
        content = str(pdf_context.get('prompt') or content)
        audit_events.append({'event_type': 'pdf_context_injected', 'payload': {'source_name': pdf_context.get('source_name', ''), 'mode': pdf_context.get('mode', '')}})
    persona_intent = is_persona_question(content)
    if persona_intent:
        audit_events.append({'event_type': 'persona_intent_detected', 'payload': {'content': str(content or '')[:120]}})
    recent = get_recent(user_id, group_id, limit=3)
    user_context_text = _text_with_non_bot_at_mentions(str(raw_text or content or ''), message_segments, bot_self_id) or str(content or '')
    group_member_identity = _read_group_member_identity_for_prompt(
        scene=scene, group_id=group_id, user_id=user_id, audit_events=audit_events,
        route='main_qqma_recent', transport=inbound_transport,
        display_name=display_name, sender_card=sender_card, nickname=nickname,
        sender_title=sender_title, sender_role=sender_role,
    )
    current_speaker = _build_current_speaker(scene, user_id, group_id, display_name, sender_card, nickname, sender_title=sender_title, sender_role=sender_role, group_member_identity=group_member_identity)
    recent_identity = _recent_identity_from_speaker(current_speaker, display_name=display_name, sender_card=sender_card, nickname=nickname)
    _append_conversation_turn(
        user_id,
        group_id,
        'user',
        user_context_text,
        message_id=str(message_id or ''),
        qqa_message_id=str(raw_message_id or ''),
        display_name=recent_identity['display_name'],
        sender_card=recent_identity['sender_card'],
        nickname=recent_identity['nickname'],
    )
    try:
        update_user_seen(str(user_id or ''), str(group_id or ''), display_name=str(recent_identity['display_name'] or recent_identity['nickname'] or ''), card=str(recent_identity['sender_card'] or ''), message_preview=str(content or ''))
    except Exception:
        pass

    if not str(current_speaker.get('user_id') or '').strip():
        audit_events.append({'event_type': 'current_speaker_missing_blocked', 'payload': {'sender_user_id': str(user_id or ''), 'group_id': str(group_id or '')}})
        return '我暂时拿不到当前发言人身份喵，请稍后再试。', audit_events
    audit_events.append({'event_type': 'current_speaker_identity_built', 'payload': {
        'group_id': str(group_id or ''),
        'sender_user_id': str(user_id or ''),
        'sender_card': str(recent_identity['sender_card'] or '')[:80],
        'sender_nickname': str(recent_identity['nickname'] or '')[:80],
    }})

    is_at_bot = has_bot_mention

    wotb_context = {
        'scene': scene, 'user_id': str(user_id or ''), 'group_id': str(group_id or ''),
        'display_name': display_name, 'sender_card': sender_card, 'nickname': nickname, 'sender_title': sender_title,
        'sender_role': sender_role, 'raw_text': raw_text, 'media': media or {}, 'message_segments': message_segments or [],
        'message_id': message_id, 'timestamp': timestamp, 'content': content, 'dry_run': dry_run,
    }
    wotb_service = _plugin_service('wotb')
    priority_wotb = wotb_service.handle_priority(content, wotb_context) if wotb_service is not None else None
    if isinstance(priority_wotb, dict) and priority_wotb.get('handled'):
        reply_text = str(priority_wotb.get('reply') or '')
        if reply_text:
            _append_conversation_turn(user_id, group_id, 'assistant', reply_text)
        return reply_text, audit_events

    # Hard-route WOTB commands to avoid falling through generic chat runtime.
    # QQBot preserves the self mention as literal ``@Alyx`` for ordinary QQMA
    # context.  Command ownership must instead use the already-normalized text,
    # otherwise an explicit bot-at causes a valid binding command to miss this
    # route and leak into generic chat.
    wotb_command_text = _strip_mentions(str(raw_text or content or ''), message_segments).strip()
    if wotb_service is not None and wotb_service.looks_like_command(wotb_command_text, {
        'scene': scene,
        'user_id': str(user_id or ''),
        'group_id': str(group_id or ''),
        'display_name': display_name,
        'sender_card': sender_card,
        'nickname': nickname,
        'sender_title': sender_title,
        'raw_text': raw_text,
        'media': media or {},
        'message_segments': message_segments or [],
        'message_id': message_id,
        'timestamp': timestamp,
        'content': content,
        'dry_run': dry_run,
    }):
        audit_events.append({'event_type': 'wotb_hard_route_triggered', 'payload': {'content': wotb_command_text[:120], 'message_id': str(message_id or '')}})
        direct_wotb = _route_named_plugin('wotb', wotb_command_text, {
            'recent': recent,
            'scene': scene,
            'user_id': str(user_id or ''),
            'group_id': str(group_id or ''),
            'display_name': display_name,
            'sender_card': sender_card,
            'nickname': nickname,
            'sender_title': sender_title,
            'raw_text': raw_text,
            'media': media or {},
            'message_segments': message_segments or [],
            'message_id': message_id,
            'timestamp': timestamp,
            'content': content,
            'dry_run': dry_run,
        })
        if isinstance(direct_wotb, dict) and direct_wotb.get('handled'):
            reply_text = str(direct_wotb.get('reply') or '')
            audit_events.append({'event_type': 'wotb_hard_route_handled', 'payload': {'handled': True, 'has_reply': bool(reply_text), 'message_id': str(message_id or '')}})
            if reply_text:
                _append_conversation_turn(user_id, group_id, 'assistant', reply_text)
            return reply_text, audit_events
        if isinstance(direct_wotb, str) and direct_wotb.strip():
            audit_events.append({'event_type': 'wotb_hard_route_handled', 'payload': {'handled': True, 'has_reply': True, 'message_id': str(message_id or '')}})
            _append_conversation_turn(user_id, group_id, 'assistant', direct_wotb)
            return direct_wotb, audit_events

    if not persona_intent and _is_help_command(content, message_segments):
        help_reply = _route_named_plugin('help', content, {'scene': scene, 'user_id': str(user_id or ''), 'group_id': str(group_id or ''), 'message_id': message_id})
        reply_text = str(help_reply.get('reply') or '') if isinstance(help_reply, dict) else str(help_reply or '')
        audit_events.append({'event_type': 'help_path_hit', 'payload': {}})
        if reply_text:
            _append_conversation_turn(user_id, group_id, 'assistant', reply_text)
        return reply_text, audit_events
    skill_reply = _route_plugins(content, {'recent': recent, 'scene': scene, 'user_id': str(user_id or ''), 'group_id': str(group_id or ''), 'display_name': display_name, 'sender_card': sender_card, 'nickname': nickname, 'sender_title': sender_title, 'sender_role': sender_role, 'raw_text': raw_text, 'media': media or {}, 'message_segments': message_segments or [], 'message_id': message_id, 'timestamp': timestamp, 'content': content, 'dry_run': dry_run, 'transport': inbound_transport, 'identity_trusted': bool(trusted_identity)})
    if isinstance(skill_reply, dict) and skill_reply.get('handled'):
        reply_text = str(skill_reply.get('reply') or '')
        _record_arsenal_instruction_interaction(
            skill_reply,
            user_id=user_id,
            group_id=group_id,
            user_text=user_context_text,
            message_id=prompt_message_id(str(raw_message_id or '')) or prompt_message_id(str(message_id or '')),
            display_name=recent_identity['display_name'],
            sender_card=recent_identity['sender_card'],
            nickname=recent_identity['nickname'],
        )
        instruction_reply = skill_reply.get('qqma_unread_instruction_reply') is True
        reply_delivery = skill_reply.get('reply_delivery') if isinstance(skill_reply.get('reply_delivery'), dict) else {}
        if reply_delivery:
            audit_events.append({'event_type': 'skill_reply_delivery', 'payload': reply_delivery})
        if reply_text:
            _append_conversation_turn(user_id, group_id, 'assistant', reply_text, instruction_interaction=instruction_reply)
        if scene == 'private' and bool(skill_reply.get('proactive_qqma_after_menu')):
            proactive_ret = _defer_private_main_menu_proactive_qqma(
                user_id=user_id,
                group_id=group_id,
                message_id=message_id,
                recent=recent,
                current_speaker=current_speaker,
                display_name=display_name,
                sender_card=sender_card,
                nickname=nickname,
                originating_user_text=content,
                dry_run=dry_run,
                debug_backend=debug_backend,
                debug_force_persistent_fail=debug_force_persistent_fail,
                audit_events=audit_events,
                cfg=cfg,
            )
            audit_events.append({'event_type': 'private_main_menu_return_proactive_qqma_result', 'payload': proactive_ret})
        return reply_text, audit_events
    if skill_reply:
        _append_conversation_turn(user_id, group_id, 'assistant', skill_reply)
        return skill_reply, audit_events

    if is_qqma_access_blocked(user_id):
        audit_events.append({'event_type': 'qqma_access_blocked', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(message_id or ''), 'route': 'direct_chat'}})
        return qqma_access_blocked_reply(), audit_events

    arsenal_service = _plugin_service('arsenal')
    if scene == 'private' and arsenal_service is not None and not arsenal_service.is_passthrough_chat(user_id):
        private_menu = arsenal_service.private_main_menu(user_id)
        menu_reply = str(private_menu.get('reply') or '')
        auto_chat = private_menu.get('auto_chat')
        audit_events.append({'event_type': 'private_main_menu_default', 'payload': {'message_id': str(message_id or ''), 'user_id': str(user_id or ''), 'auto_qqma_chat': auto_chat}})
        _append_conversation_turn(user_id, group_id, 'assistant', menu_reply, scene=scene)
        proactive_ret = _defer_private_main_menu_proactive_qqma(
            user_id=user_id,
            group_id=group_id,
            message_id=message_id,
            recent=recent,
            current_speaker=current_speaker,
            display_name=display_name,
            sender_card=sender_card,
            nickname=nickname,
            originating_user_text=content,
            dry_run=dry_run,
            debug_backend=debug_backend,
            debug_force_persistent_fail=debug_force_persistent_fail,
            audit_events=audit_events,
            cfg=cfg,
        )
        audit_events.append({'event_type': 'private_main_menu_proactive_qqma_result', 'payload': proactive_ret})
        return menu_reply, audit_events


    _append_ingress_perf(audit_events, stage='qqma_local_routes_done', ingress_started_at=ingress_started_at, message_id=message_id, scene=scene, user_id=user_id, group_id=group_id)
    async_enabled, task_type, conversation_id, cache_hit = should_async(scene, content, user_id, group_id, skip_cache=debug_skip_cache)
    image_route_needs_sync = bool(_iter_image_candidates(media, message_segments) or _iter_file_candidates(media, message_segments) or _extract_quoted_message_id(message_segments))
    if async_enabled and image_route_needs_sync:
        async_enabled = False
        audit_events.append({'event_type': 'async_bypassed_for_media_context', 'payload': {'message_id': str(message_id or ''), 'has_current_image': bool(_iter_image_candidates(media, message_segments)), 'has_current_file': bool(_iter_file_candidates(media, message_segments)), 'has_quoted_message': bool(_extract_quoted_message_id(message_segments))}})
    quota_checked = False
    qqma_quota_info: dict[str, Any] | None = None
    audit_events.append({'event_type': 'before_kb_precheck', 'payload': {'query': str(content or '')[:120], 'message_id': str(message_id or '')}})
    payload_preview = build_manager_payload(content=content, recent=recent, user_id=str(user_id or ''), role='user', group_id=str(group_id or ''), allowed=True)
    payload_preview['_openclaw_ingress'] = {
        'user_trigger': True,
        'transport': inbound_transport,
        'account_id': str(account_id or '').strip(),
        'user_id': str(user_id or '').strip(),
        'group_id': str(group_id or '').strip(),
    }
    payload_preview['_trace_id'] = trace_id
    if ingress_started_at > 0:
        payload_preview['_ingress_started_at'] = float(ingress_started_at)
    newcomer_direct_qqma_chat = _is_active_newcomer_direct_qqma_chat(scene, group_id, user_id, has_bot_mention)
    if newcomer_direct_qqma_chat:
        _mark_payload_as_newcomer_direct_chat(payload_preview, group_id=group_id, user_id=user_id, message_id=message_id)
        audit_events.append({'event_type': 'newcomer_direct_qqma_quota_bypassed', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(message_id or ''), 'task_type': 'newcomer_group_chat'}})
    group_refusal_category = _classify_group_session_refusal(scene, content)
    if group_refusal_category:
        audit_events.append({'event_type': 'qqma_group_session_c_refusal_short_reply', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(message_id or ''), 'category': group_refusal_category, 'route': 'direct_mention'}})
        _append_conversation_turn(user_id, group_id, 'assistant', GROUP_SESSION_C_REFUSAL_REPLY)
        return GROUP_SESSION_C_REFUSAL_REPLY, audit_events
    if scene == 'private' and arsenal_service is not None and arsenal_service.is_passthrough_chat(user_id) and not dry_run:
        private_allowed, private_reply, private_quota_info = _handle_private_qqma_access(user_id, content, message_id, audit_events)
        qqma_quota_info = private_quota_info
        payload_preview['qqma_access_context'] = (private_quota_info or {}).get('access_context') if isinstance(private_quota_info, dict) else {}
        payload_preview['billing_note'] = str((private_quota_info or {}).get('billing_note') or '') if isinstance(private_quota_info, dict) else ''
        if not private_allowed:
            return str(private_reply or _quota_exceeded_reply(private_quota_info or {})), audit_events
        quota_checked = True
    if str(payload_preview.get('task_type', '') or '') == 'knowledge_native':
        audit_events.append({'event_type': 'knowledge_native_task_routed', 'payload': {'task_type': 'knowledge_native', 'knowledge_context_attached': False, 'source_facts_attached': False}})
    if persona_intent:
        audit_events.append({'event_type': 'bypass_busy_for_persona', 'payload': {'conversation_id': conversation_id}})
    audit_events.append({'event_type': 'defer_decision', 'payload': {'message_id': message_id, 'conversation_id': conversation_id, 'defer_decision': async_enabled, 'defer_task_type': task_type, 'cache_hit': None, 'cache': 'disabled'}})
    _append_ingress_perf(audit_events, stage='qqma_route_decided', ingress_started_at=ingress_started_at, message_id=message_id, scene=scene, user_id=user_id, group_id=group_id, task_type=task_type, async_enabled=async_enabled)
    if debug_sync:
        audit_events.append({'event_type': 'debug_sync_enabled', 'payload': {'message_id': message_id, 'debug_backend': debug_backend}})
        audit_events.append({'event_type': 'async_bypassed_for_debug', 'payload': {'message_id': message_id}})
        audit_events.append({'event_type': 'busy_bypassed_for_debug', 'payload': {'message_id': message_id}})
        if debug_skip_cache:
            audit_events.append({'event_type': 'cache_bypassed_for_debug', 'payload': {'message_id': message_id}})
    elif async_enabled:
        async_cfg = cfg.get('async_reply', {}) or {}
        if not try_acquire(conversation_id):
            audit_events.append({'event_type': 'async_reply_busy', 'payload': {'message_id': message_id, 'conversation_id': conversation_id}})
            return str(async_cfg.get('busy_reply', '上一条还在想喵，等我一下。')), audit_events
        if scene == 'group' and not newcomer_direct_qqma_chat and not _quota_exempt(classify_task_type(content), weekly_report_control):
            quota_allowed, quota_reply, _quota_info = _handle_group_quota_for_qqma(group_id, user_id, content, message_id, audit_events)
            qqma_quota_info = _quota_info
            payload_preview['qqma_access_context'] = (_quota_info or {}).get('access_context') if isinstance(_quota_info, dict) else {}
            payload_preview['billing_note'] = str((_quota_info or {}).get('billing_note') or '') if isinstance(_quota_info, dict) else ''
            if not quota_allowed:
                release(conversation_id)
                return str(quota_reply or _quota_exceeded_reply(_quota_info or {})), audit_events
            quota_checked = True
        audit_events.append({'event_type': 'async_reply_started', 'payload': {'message_id': message_id, 'conversation_id': conversation_id, 'task_type': task_type}})
        completed_in_time, result = wait_briefly_or_defer(scene, str(user_id or ''), str(group_id or ''), content, str(message_id or ''), conversation_id, task_type)
        if completed_in_time and isinstance(result, dict):
            audit_events.append({'event_type': 'defer_return_direct_final', 'payload': {'message_id': message_id, 'conversation_id': conversation_id, 'defer_task_type': task_type}})
            return _append_billing_note(str(result.get('reply', '这个我现在不太确定喵。')), qqma_quota_info), audit_events
        send_deferred_result(scene, str(user_id or ''), str(group_id or ''), str(message_id or ''), conversation_id, task_type, str((qqma_quota_info or {}).get('billing_note') or '') if isinstance(qqma_quota_info, dict) else '')
        audit_events.append({'event_type': 'defer_return_placeholder', 'payload': {'message_id': message_id, 'conversation_id': conversation_id, 'defer_task_type': task_type}})
        return _append_billing_note(str(async_cfg.get('immediate_reply', '我想一下喵。')), qqma_quota_info), audit_events

    acquired_sync_lock = False
    qqma_reply_user_id = ''
    qqma_target_user_id = str(user_id or '')
    audit_events.append({'event_type': 'before_any_chat_route', 'payload': {'content': str(content or '')[:160], 'reason': 'pre_persistent_dispatch', 'about_to_route_chat': True, 'task_type': task_type}})
    _append_ingress_perf(audit_events, stage='qqma_sync_lock_wait_start', ingress_started_at=ingress_started_at, message_id=message_id, scene=scene, user_id=user_id, group_id=group_id, conversation_id=conversation_id)
    if not try_acquire(conversation_id):
        audit_events.append({'event_type': 'sync_reply_busy', 'payload': {'message_id': message_id, 'conversation_id': conversation_id}})
        return str((cfg.get('async_reply', {}) or {}).get('busy_reply', '上一条还在处理，等一下喵。')), audit_events
    acquired_sync_lock = True
    _append_ingress_perf(audit_events, stage='qqma_sync_lock_acquired', ingress_started_at=ingress_started_at, message_id=message_id, scene=scene, user_id=user_id, group_id=group_id, conversation_id=conversation_id)
    qqma_direct_reply = False
    try:
        if scene == 'group' and not newcomer_direct_qqma_chat and not _quota_exempt(classify_task_type(content), weekly_report_control):
            quota_allowed, quota_reply, _quota_info = _handle_group_quota_for_qqma(group_id, user_id, content, message_id, audit_events)
            qqma_quota_info = _quota_info
            payload_preview['qqma_access_context'] = (_quota_info or {}).get('access_context') if isinstance(_quota_info, dict) else {}
            payload_preview['billing_note'] = str((_quota_info or {}).get('billing_note') or '') if isinstance(_quota_info, dict) else ''
            if not quota_allowed:
                return str(quota_reply or _quota_exceeded_reply(_quota_info or {})), audit_events
            quota_checked = True
        payload = payload_preview
        quoted_message, quoted_attachments, quoted_attachment_audit = _resolve_quoted_message(message_segments, message_id)
        if _extract_quoted_message_id(message_segments):
            audit_events.append({'event_type': 'quoted_message_detected', 'payload': {'quote_message_id': _extract_quoted_message_id(message_segments), 'group_id': str(group_id or ''), 'sender_user_id': str(user_id or '')}})
        quoted_context, quoted_context_obj = _build_quoted_context_views(quoted_message)
        _append_ingress_perf(audit_events, stage='qqma_quote_context_ready', ingress_started_at=ingress_started_at, message_id=message_id, scene=scene, user_id=user_id, group_id=group_id, quoted=bool(quoted_message))
        if quoted_message:
            audit_events.append({'event_type': 'quoted_message_fetched', 'payload': {'quote_message_id': str(quoted_message.get('quoted_message_id') or ''), 'quoted_text_chars': len(str(quoted_message.get('text') or '')), 'quoted_text_preview': str(quoted_message.get('text') or '')[:120]}})
            audit_events.append({'event_type': 'quoted_context_extracted', 'payload': {'quote_message_id': str(quoted_message.get('quoted_message_id') or ''), 'quoted_text_chars': len(str(quoted_message.get('text') or '')), 'quoted_text_preview': str(quoted_message.get('text') or '')[:120]}})
            audit_events.append({'event_type': 'speaker_identity_quoted_context_separated', 'payload': {
                'group_id': str(group_id or ''),
                'sender_user_id': str(user_id or ''),
                'quoted_user_id': str(quoted_message.get('user_id') or ''),
            }})
        elif _extract_quoted_message_id(message_segments):
            audit_events.append({'event_type': 'quoted_context_fetch_failed', 'payload': {'quote_message_id': _extract_quoted_message_id(message_segments), 'group_id': str(group_id or ''), 'sender_user_id': str(user_id or '')}})
        else:
            audit_events.append({'event_type': 'quoted_context_absent', 'payload': {'group_id': str(group_id or ''), 'sender_user_id': str(user_id or '')}})
        current_text = str(content or '').strip()
        segment_current_text = _text_with_non_bot_at_mentions(str(raw_text or content or ''), message_segments, bot_self_id)
        if segment_current_text and current_text and qq_at_segment_hit:
            current_text = segment_current_text
        payload, payload_context = _build_qqma_prompt_payload(
            base_payload=payload,
            task_type=task_type,
            current_text=current_text,
            raw_content=content,
            user_id=user_id,
            group_id=group_id,
            display_name=display_name,
            sender_card=sender_card,
            nickname=nickname,
            current_speaker=current_speaker,
            recent=recent,
            quoted_context_obj=quoted_context_obj,
            quoted_context=quoted_context,
            message_segments=message_segments,
            bot_self_id=bot_self_id,
            debug_backend=debug_backend,
            debug_force_persistent_fail=debug_force_persistent_fail,
            audit_events=audit_events,
        )
        _append_ingress_perf(audit_events, stage='qqma_payload_built', ingress_started_at=ingress_started_at, message_id=message_id, scene=scene, user_id=user_id, group_id=group_id, task_type=task_type)
        profile_summary = str(payload_context.get('profile_summary') or '')
        recent_user_memory_count = int(payload_context.get('recent_user_memory_count') or 0)
        affinity_ctx = payload_context.get('affinity_ctx') if isinstance(payload_context.get('affinity_ctx'), dict) else {}
        loaded_profile_user_id = str(payload_context.get('loaded_profile_user_id') or '')
        profile_match = bool(payload_context.get('profile_match'))
        direct_reply = str(payload_context.get('direct_reply') or '')
        direct_fact = str(payload_context.get('direct_fact') or '')
        _audit_main_qqma_payload_context(
            audit_events,
            group_id=group_id,
            user_id=user_id,
            current_speaker=current_speaker,
            quoted_context_obj=quoted_context_obj,
            current_text=current_text,
            recent_user_memory_count=recent_user_memory_count,
            affinity_ctx=affinity_ctx,
            loaded_profile_user_id=loaded_profile_user_id,
            profile_match=profile_match,
        )
        if quoted_message:
            audit_events.append({'event_type': 'quoted_message_extracted', 'payload': {'raw_message': str(raw_text or '')[:300], 'quoted_text_preview': str(quoted_message.get('text', '') or '')[:200]}})
        inbound_attachments, attachment_audit = _prepare_image_tool_sources(media, message_segments, message_id, image_context='current_user_message')
        forward_attachments, forward_attachment_audit = _prepare_image_tool_sources({'images': [], 'audio': [], 'files': []}, _forward_image_segments, f'{message_id}-forward', image_context='forward_record_image')
        text_file_sources, text_file_audit = _prepare_text_file_sources(media, message_segments, message_id)
        if attachment_audit or forward_attachment_audit:
            audit_events.append({'event_type': 'image_tool_source_collected', 'payload': {'image_source_count': len(inbound_attachments) + len(forward_attachments), 'items': (attachment_audit + forward_attachment_audit)[:4]}})
        if text_file_audit:
            audit_events.append({'event_type': 'text_file_source_collected', 'payload': {'text_file_source_count': len(text_file_sources), 'items': text_file_audit[:4]}})
        if quoted_message:
            audit_events.append({'event_type': 'quoted_message_resolved', 'payload': {
                'quoted_message_id': quoted_message.get('quoted_message_id', ''),
                'quoted_text_preview': str(quoted_message.get('text', '') or '')[:200],
                'quoted_image_count': int(quoted_message.get('image_count', 0) or 0),
                'quoted_image_source_count': len(quoted_attachments),
                'quoted_image_source_items': quoted_attachment_audit[:4],
            }})
        if direct_fact:
            audit_events.append({'event_type': 'direct_memory_fact_found', 'payload': {'fact_preview': direct_fact[:120], 'current_text': current_text[:120]}})
            audit_events.append({'event_type': 'fuzzy_inference_suppressed_by_direct_fact', 'payload': {'current_text': current_text[:120]}})
            return direct_reply, audit_events
        image_tool_sources = (inbound_attachments + quoted_attachments + forward_attachments)[:QQMA_IMAGE_TOOL_SOURCE_LIMIT]
        payload = _attach_image_tool_sources_to_payload(payload, current_text=current_text, image_tool_sources=image_tool_sources)
        if bool(payload.get('image_tool_required')):
            extra_allowed, extra_reply = _charge_qqma_extra_usage_for_turn(
                charge_type='image_recognition',
                label='图片识别',
                amount=QQMA_IMAGE_RECOGNITION_EXTRA_COST,
                scene=scene,
                user_id=user_id,
                group_id=group_id,
                message_id=message_id,
                quota_info=qqma_quota_info,
                audit_events=audit_events,
                meta={'image_source_count': len(image_tool_sources), 'task_type': str(payload.get('task_type') or '')},
            )
            if not extra_allowed:
                return str(extra_reply or _quota_exceeded_reply(qqma_quota_info or {})), audit_events
            payload['billing_note'] = str((qqma_quota_info or {}).get('billing_note') or '') if isinstance(qqma_quota_info, dict) else ''
        payload = _attach_text_file_sources_to_payload(payload, current_text=current_text, text_file_sources=text_file_sources)
        _append_ingress_perf(audit_events, stage='qqma_attachments_ready', ingress_started_at=ingress_started_at, message_id=message_id, scene=scene, user_id=user_id, group_id=group_id, image_source_count=len(image_tool_sources), text_file_source_count=len(text_file_sources))
        if scene == 'group' and has_bot_mention and str(user_id or '').strip():
            inbound_qq_message_id = _current_inbound_qq_message_id(message_id, raw_message_id)
            payload['message_id'] = inbound_qq_message_id or str(message_id or raw_message_id or '').strip()
            payload['reply_delivery'] = {
                'direct_bot_mention': True,
                'mention_source': mention_source,
                'quote_message_id': inbound_qq_message_id,
            }
        if dry_run:
            audit_events.append({'event_type': 'persistent_dispatch_dry_run_skipped', 'payload': {'task_type': str(payload.get('task_type', '') or ''), 'user_id': str(user_id or ''), 'group_id': str(group_id or ''), 'message_id': str(message_id or '')}})
            return '__NO_REPLY__', audit_events
        audit_events.append({'event_type': 'persistent_direct_dispatch', 'payload': {'task_type': str(payload.get('task_type', '') or ''), 'manager_mode_bypassed': True, 'user_id': str(user_id or ''), 'group_id': str(group_id or ''), 'image_source_count': len(image_tool_sources), 'quoted_message_attached': bool(quoted_message), 'direct_bot_mention': bool((payload.get('reply_delivery') or {}).get('direct_bot_mention'))}})
        _append_ingress_perf(audit_events, stage='qqma_persistent_submit_start', ingress_started_at=ingress_started_at, message_id=message_id, scene=scene, user_id=user_id, group_id=group_id, task_type=str(payload.get('task_type', '') or ''))
        audit_events.append({'event_type': 'persistent_payload_current_message', 'payload': {'preview': current_text[:200]}})
        audit_events.append({'event_type': 'persistent_payload_quoted_context_present', 'payload': {'present': bool(quoted_context), 'preview': str(quoted_context or '')[:160]}})
        audit_events.append({'event_type': 'persistent_payload_recent_context_size', 'payload': {'size': len(recent[-3:])}})
        result = generate_model_reply(payload, int(cfg.get('manager', {}).get('timeout_seconds', 45) or 45))
        if bool(result.get('reply_suppressed', False)):
            reply = '__NO_REPLY__'
            audit_events.append({'event_type': 'qqma_submit_suppressed_for_mirror_delivery', 'payload': {'message_id': str(message_id or ''), 'session_key': str(result.get('session_key') or ''), 'run_id': str(result.get('run_id') or ''), 'reason': str(result.get('reason', '') or '')}})
            audit_events.append({'event_type': 'backend_used', 'payload': {'backend_used': result.get('backend_used', ''), 'fallback_used': bool(result.get('fallback_used', False)), 'reply_suppressed': True, 'debug_backend': debug_backend or 'persistent'}})
            return reply, audit_events
        reply = str(result.get('reply', '') or '这个我现在不太确定喵。')
        if _qqma_result_used_image_generation(result, reply):
            extra_allowed, extra_reply = _charge_qqma_extra_usage_for_turn(
                charge_type='image_generation',
                label='图片生成',
                amount=QQMA_IMAGE_GENERATION_EXTRA_COST,
                scene=scene,
                user_id=user_id,
                group_id=group_id,
                message_id=message_id,
                quota_info=qqma_quota_info,
                audit_events=audit_events,
                meta={'task_type': str(payload.get('task_type') or ''), 'run_id': str(result.get('run_id') or ''), 'backend_used': str(result.get('backend_used') or '')},
            )
            if not extra_allowed:
                return str(extra_reply or _quota_exceeded_reply(qqma_quota_info or {})), audit_events
        qqma_direct_reply = True
        audit_events.append({'event_type': 'answer_topic_validation_started', 'payload': {'current_text': current_text[:200], 'reply_preview': reply[:200]}})
        ok_topic, reason_topic = _validate_answer_topic(current_text, reply)
        if not ok_topic:
            audit_events.append({'event_type': 'answer_topic_validation_failed', 'payload': {'reason': reason_topic, 'current_text': current_text[:200], 'reply_preview': reply[:200]}})
            audit_events.append({'event_type': 'stale_topic_answer_rejected', 'payload': {'reason': reason_topic}})
            reply = '我目前没有找到这个问题的明确记录喵。你可以补充更多线索，我再帮你查。'
        audit_events.append({'event_type': 'backend_used', 'payload': {'backend_used': result.get('backend_used', ''), 'fallback_used': bool(result.get('fallback_used', False)), 'debug_backend': debug_backend or 'persistent'}})
        profile = result.get('profile', {}) if isinstance(result.get('profile'), dict) else {}
        metadata = result.get('metadata', {}) if isinstance(result.get('metadata'), dict) else {}
        meme_learning_result = meme_learning.observe_qqma_metadata(
            metadata, group_id=str(group_id or '') if scene == 'group' else '', user_id=str(user_id or ''),
            message_id=str(message_id or ''), text=current_text if scene == 'group' else '', canonical_verdict=meme_learning.canonical_safety_verdict(metadata), config=meme_learning.get_config(),
        )
        audit_events.append({'event_type': 'meme_learning_qqma_metadata_observed', 'payload': {'group_id': str(group_id or ''), 'message_id': str(message_id or ''), **meme_learning_result}})
        moderation_results = []
        if scene == 'group':
            moderation_results = apply_qqma_moderation_actions(
                metadata.get('moderation_actions'),
                group_id=str(group_id or ''),
                source_user_id=str(user_id or ''),
                source_message_id=str(message_id or ''),
            )
            if moderation_results:
                audit_events.append({'event_type': 'qqma_moderation_actions_applied', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(message_id or ''), 'results': moderation_results[:3]}})
        qqma_reply_user_id = str(metadata.get('user_id') or '').strip()
        qqma_target_user_id = qqma_reply_user_id or str(user_id or '')
        scene_ret = update_possible_scene(
            user_id=qqma_target_user_id,
            group_id=group_id,
            scene=metadata.get('scene'),
            source_message_id=message_id,
        )
        audit_events.append({'event_type': 'qqma_possible_scene_applied', 'payload': {'user_id': str(qqma_target_user_id or ''), 'group_id': str(group_id or ''), 'message_id': str(message_id or ''), 'updated': bool(scene_ret.get('updated', False)), 'reason': str(scene_ret.get('reason') or ''), 'number': scene_ret.get('number')}})
        scene_meta = metadata.get('scene') if isinstance(metadata.get('scene'), dict) else {}
        outfit_update = scene_meta.get('outfit') if isinstance(scene_meta.get('outfit'), dict) else None
        if outfit_update:
            try:
                wardrobe_ret = apply_wardrobe_update(
                    update=outfit_update,
                    approved_by_user_id=qqma_target_user_id,
                    approval_source_message_id=message_id,
                )
            except Exception as exc:
                wardrobe_ret = {'updated': False, 'reason': 'wardrobe_metadata_failed'}
                audit_events.append({'event_type': 'qqma_wardrobe_apply_failed', 'payload': {'user_id': str(qqma_target_user_id or ''), 'group_id': str(group_id or ''), 'message_id': str(message_id or ''), 'error_type': exc.__class__.__name__, 'error': str(exc)[:160]}})
        else:
            wardrobe_ret = {'updated': False, 'reason': 'no_wardrobe_update'}
        audit_events.append({'event_type': 'qqma_wardrobe_applied', 'payload': {'user_id': str(qqma_target_user_id or ''), 'group_id': str(group_id or ''), 'message_id': str(message_id or ''), 'updated': bool(wardrobe_ret.get('updated', False)), 'reason': str(wardrobe_ret.get('reason') or ''), 'action': str(wardrobe_ret.get('action') or ''), 'outfit_id': str(wardrobe_ret.get('outfit_id') or '')}})
        item_change_ret = cat_feeding.apply_item_changes_from_qqma(qqma_target_user_id, metadata.get('item_changes'), source='qqma_direct_reply')
        if item_change_ret.get('changes'):
            audit_events.append({'event_type': 'qqma_cat_feeding_item_changes', 'payload': {'user_id': str(user_id or ''), 'group_id': str(group_id or ''), 'message_id': str(message_id or ''), 'applied': bool(item_change_ret.get('applied')), 'reason': str(item_change_ret.get('reason') or ''), 'changes': item_change_ret.get('changes')}})
            if not bool(item_change_ret.get('applied')):
                reply = '投喂道具库存不足喵，请先去猫猫士多店购买投喂道具。'
                metadata['reason'] = '投喂道具库存不足，未接受投喂'
                metadata['affinity'] = {'delta': 0, 'confidence': 1.0, 'reason_tag': 'cat_feeding_inventory_missing'}
        affinity_meta = metadata.get('affinity') if isinstance(metadata.get('affinity'), dict) else None
        if isinstance(affinity_meta, dict):
            item_targets = cat_feeding.item_story_targets_from_changes(metadata.get('item_changes'))
            if item_targets and not isinstance(affinity_meta.get('chapter_unlock'), dict) and (affinity_meta.get('chapter_progress_delta') is not None or affinity_meta.get('progress_delta') is not None):
                try:
                    current_profile = load_user_profile(qqma_target_user_id)
                    current_aff = current_profile.get('affinity') if isinstance(current_profile.get('affinity'), dict) else {}
                    current_chapter = int(current_aff.get('chapter', 1) or 1)
                    current_progress = int(current_aff.get('chapter_progress', 0) or 0)
                except Exception:
                    current_chapter = 1
                    current_progress = 0
                story_decision = cat_feeding.item_story_progress_decision(metadata.get('item_changes'), current_progress=current_progress)
                if not bool(story_decision.get('allowed')):
                    affinity_meta['chapter_progress_delta'] = None
                    affinity_meta['progress_delta'] = None
                    affinity_meta['scene_id'] = ''
                    audit_events.append({'event_type': 'affinity_item_story_progress_suppressed', 'payload': {'user_id': str(qqma_target_user_id or ''), 'current_chapter': current_chapter, 'current_progress': current_progress, 'reason': str(story_decision.get('reason') or ''), 'item_targets': story_decision.get('targets')}})
            audit_events.append({'event_type': 'affinity_delta_received', 'payload': {
                'user_id': str(user_id or ''),
                'group_id': str(group_id or ''),
                'message_id': str(message_id or ''),
                'delta': int(affinity_meta.get('delta', 0) or 0),
                'confidence': float(affinity_meta.get('confidence', 0.5) or 0.5),
                'reason_tag': str(affinity_meta.get('reason_tag', 'unclear') or 'unclear')[:40],
            }})
            try:
                apply_ret = apply_affinity_delta(
                    user_id=qqma_target_user_id,
                    delta=affinity_meta.get('delta', affinity_meta.get('delta_affinity', 0)),
                    delta_affinity=affinity_meta.get('delta_affinity', affinity_meta.get('delta', 0)),
                    delta_trust=affinity_meta.get('delta_trust', 0),
                    event_type=str(affinity_meta.get('event_type', 'casual') or 'casual'),
                    scene_id=str(affinity_meta.get('scene_id', '') or ''),
                    branch_flag=str(affinity_meta.get('branch_flag', '') or ''),
                    chapter_progress_delta=affinity_meta.get('chapter_progress_delta', affinity_meta.get('progress_delta', None)),
                    confidence=affinity_meta.get('confidence', 0.5),
                    reason_tag=str(affinity_meta.get('reason_tag', 'unclear') or 'unclear'),
                    reason=str(metadata.get('reason', '') or ''),
                    key_memory=str(affinity_meta.get('key_memory', '') or ''),
                    key_memories=affinity_meta.get('key_memories') if isinstance(affinity_meta.get('key_memories'), list) else [],
                    item_changes=metadata.get('item_changes'),
                    chapter_unlock=affinity_meta.get('chapter_unlock') if isinstance(affinity_meta.get('chapter_unlock'), dict) else {},
                    group_id=str(group_id or ''),
                    message_id=str(message_id or ''),
                )
                if not bool(apply_ret.get('updated', False)) and str(apply_ret.get('reason', '')) == 'low_confidence':
                    audit_events.append({'event_type': 'affinity_delta_ignored_low_confidence', 'payload': {'user_id': str(user_id or ''), 'group_id': str(group_id or ''), 'message_id': str(message_id or ''), 'confidence': float(affinity_meta.get('confidence', 0.5) or 0.5)}})
                if 'MEDIA:' not in str(reply or ''):
                    forced_media = _try_force_cutscene_media(
                        target_user_id=qqma_target_user_id,
                        affinity_meta=affinity_meta,
                        apply_ret=apply_ret if isinstance(apply_ret, dict) else {},
                        group_id=str(group_id or ''),
                        message_id=str(message_id or ''),
                        audit_events=audit_events,
                    )
                    if forced_media:
                        reply = (str(reply or '').strip() + '\n' + f'MEDIA:{forced_media}').strip()
            except Exception as affinity_exc:
                audit_events.append({'event_type': 'affinity_update_failed', 'payload': {'user_id': str(user_id or ''), 'group_id': str(group_id or ''), 'message_id': str(message_id or ''), 'error_type': affinity_exc.__class__.__name__}})
        else:
            audit_events.append({'event_type': 'affinity_no_metadata', 'payload': {'user_id': str(user_id or ''), 'group_id': str(group_id or ''), 'message_id': str(message_id or '')}})
        manager_tools = profile.get('manager_tools', {}) if isinstance(profile.get('manager_tools'), dict) else {}
        if manager_tools:
            audit_events.append({'event_type': 'manager_tool_observation', 'payload': manager_tools})
    except Exception as exc:
        audit_events.append({'event_type': 'persistent_dispatch_failed', 'payload': {'content': content, 'exception_type': exc.__class__.__name__, 'error_preview': str(exc)[:500]}})
        reply = 'NO_REPLY'
    finally:
        if acquired_sync_lock:
            release(conversation_id)

    reply = _append_billing_note(final_outbound_text_guard(reply), qqma_quota_info)
    if qqma_direct_reply and reply not in {'NO_REPLY', '__NO_REPLY__'}:
        audit_events.append({'event_type': 'qqma_direct_reply_ready', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'reply_user_id': qqma_reply_user_id, 'message_id': str(message_id or '')}})
    _append_conversation_turn(user_id, group_id, 'assistant', reply)
    return reply, audit_events
