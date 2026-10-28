from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any


from qq_agent_service.app.acl import is_deputy_or_above, is_leader_or_above, is_system_master, load_acl
from qq_agent_service.app.group_registry import is_feature_enabled
from qq_agent_service.app.model_backend import FALLBACK_REPLY, generate_reply as generate_llm_reply, requires_web_lookup
from qq_agent_service.app.config_service import get_openclaw_cli_path, load_runtime_config
from qq_agent_service.app.plugin_dispatch import request_plugin_decision

SERVICE_ROOT = Path(__file__).resolve().parents[1]
LOG_PATH = SERVICE_ROOT / 'logs/qqagent.log'
OPENCLAW_BIN = str(get_openclaw_cli_path())
KNOWLEDGE_REBUILD_COMMANDS = {'重建知识库索引'}
MASTER_USER_ID = '534612161'
PERSONA_KEYWORDS = [
    '你是谁', '你叫什么', '你是猫娘吗', 'Alyx是谁', 'Alyx 是谁', 'alyx是谁', 'alyx 是谁',
    'LeonYellow是谁', 'LeonYellow 是谁', 'leonyellow是谁', 'leonyellow 是谁',
    '你和LeonYellow什么关系', '你和 LeonYellow 什么关系', '你是LeonYellow的什么',
    '你的主人是谁', '你主人是谁', '你的人设是什么', '你记得我吗'
]
KB_PIPELINE_VERSION = 'kb_pipeline_2024_versions_v3'
QQMA_JSON_REPLY_CONTRACT = '输出契约由 QQManagerAgent/AGENTS.md 和 persistent backend system prompt 统一负责；Alyx人格只保留角色风格，不承载 JSON/affinity 机器契约。'


def load_config() -> dict:
    return load_runtime_config()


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
    result = _request_static_knowledge('memory.legacy_gate.v1', {'text': _normalize_command_text(content)})
    return bool(result.get('matches'))


def classify_task_type(content: str) -> str:
    text = _normalize_command_text(content)
    if not text:
        return 'chat'
    unsafe_terms = ['本机', '路径', 'token', 'ip', 'IP', '端口', '环境变量', '进程', '日志', '绕过', '破解', '跳过限制', 'api key', 'apikey', '密钥']
    if any(term in text for term in unsafe_terms):
        return 'unsafe'
    if text in KNOWLEDGE_REBUILD_COMMANDS:
        return 'knowledge_rebuild_command'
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
    # Length-based long-answer trigger removed; observed routing is controlled by short-text gates.
    return 'chat'



def cache_enabled() -> bool:
    cfg = load_config().get('cache', {}) or {}
    return bool(cfg.get('enabled', False))


def get_cached_reply(content: str, task_type: str, knowledge_context_hash: str | None = None, is_knowledge_query: bool = False, skip_cache: bool = False) -> dict | None:
    return None


def set_cached_reply(content: str, task_type: str, reply: dict, knowledge_context_hash: str | None = None, skip_cache: bool = False) -> None:
    return


def rebuild_knowledge_manifest() -> dict:
    manifest = _request_static_knowledge('memory.manifest_rebuild.v1', {})
    if manifest.get('ok') is False:
        return manifest
    _log('knowledge_manifest_rebuilt', {'documents_indexed': len(manifest.get('documents', [])), 'manifest_version': manifest.get('version', '')})
    return manifest


def is_knowledge_base_reference_query(content: str) -> bool:
    result = _request_static_knowledge('memory.legacy_query_kind.v1', {'text': _normalize_command_text(content)})
    return bool(result.get('reference'))


def _is_specific_kb_query(content: str) -> bool:
    result = _request_static_knowledge('memory.legacy_query_kind.v1', {'text': _normalize_command_text(content)})
    return bool(result.get('specific'))


def build_knowledge_base_listing_reply(content: str) -> tuple[str | None, list[dict]]:
    result = _request_static_knowledge('memory.legacy_listing.v1', {
        'text': _normalize_command_text(content),
        'enabled': bool(_knowledge_mode_cfg().get('listing_direct_reply_enabled', True)),
    })
    reply = result.get('reply') if isinstance(result.get('reply'), str) else None
    events = result.get('events') if isinstance(result.get('events'), list) else []
    return reply, events

def _knowledge_trigger_details(content: str) -> dict[str, Any]:
    text = _normalize_command_text(content)
    return _request_static_knowledge('memory.legacy_trigger.v1', {'text': text})


def knowledge_retrieval_required(content: str) -> bool:
    details = _knowledge_trigger_details(content)
    if details.get('triggered'):
        _log('knowledge_trigger_reason', {'mode': details.get('mode', ''), 'matched_terms': details.get('matched_terms', [])[:8], 'title': details.get('title', '')})
        return True
    return False


def _friendly_doc_title(source: str) -> str:
    result = _request_static_knowledge('memory.legacy_title.v1', {'source': source})
    return str(result.get('title') or '')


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


def _request_static_knowledge(operation: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Obtain one static-knowledge receipt through the generic plugin runtime."""
    try:
        decision = request_plugin_decision('memory', operation, payload)
    except Exception:
        return {'ok': False, 'error': {'code': 'plugin_unavailable'}}
    result = decision.get('result') if isinstance(decision, dict) else None
    return dict(result) if isinstance(result, dict) else {'ok': False, 'error': {'code': 'plugin_unavailable'}}


def _kb_native_search_context(content: str) -> tuple[list[dict], list[dict], dict[str, Any]]:
    result = _request_static_knowledge('memory.legacy_native_search.v1', {'content': content, 'mode': _knowledge_mode()})
    context = result.get('context') if isinstance(result.get('context'), list) else []
    events = result.get('events') if isinstance(result.get('events'), list) else []
    status = result.get('status') if isinstance(result.get('status'), dict) else {'available': False, 'called': False, 'error': 'plugin_unavailable', 'hit': False}
    return context, events, status

def build_knowledge_context(content: str) -> tuple[list[dict], list[dict], str]:
    result = _request_static_knowledge('memory.legacy_context.v1', {'content': _normalize_command_text(content), 'config': _knowledge_mode_cfg()})
    context = result.get('context') if isinstance(result.get('context'), list) else []
    events = result.get('events') if isinstance(result.get('events'), list) else []
    version = str(result.get('version') or 'unavailable')
    if version not in {'qqagent-vector', 'unavailable'}:
        _log('knowledge_manifest_version', {'value': version})
    return context, events, version

def generate_reply(content: str, recent: list[dict], user_id: str, group_id: str, search_context: dict | None = None, debug_backend: str = '', debug_skip_cache: bool = False, debug_force_persistent_fail: bool = False) -> tuple[str, list[dict]]:
    audit_events: list[dict] = []
    audit_events.append({'event_type': 'manager_mode_inprocess', 'payload': {'mode': 'inprocess'}})

    persona_intent = is_persona_question(content)
    if persona_intent:
        audit_events.append({'event_type': 'persona_intent_detected', 'payload': {'content': str(content or '')[:120]}})

    task_type = classify_task_type(content)
    if task_type == 'unsafe':
        return '我不能提供这类信息喵。', audit_events

    availability = _request_static_knowledge('memory.index_available.v1', {'group_id': str(group_id or '')})
    knowledge_enabled = bool(availability.get('available'))
    if task_type == 'knowledge_rebuild_command' and str(group_id or '').strip() and not knowledge_enabled:
        task_type = 'chat'
    if task_type == 'knowledge_rebuild_command':
        if str(user_id or '') != MASTER_USER_ID:
            return '这个指令暂时只给主人开放喵。', audit_events
        if not knowledge_enabled:
            return '知识库插件当前不可用，请稍后重试喵。', audit_events
        manifest = rebuild_knowledge_manifest()
        if manifest.get('ok') is False:
            return '知识库清单重建失败，请稍后重试喵。', audit_events
        kb_stats = _request_static_knowledge('memory.index_rebuild.v1', {'config': _knowledge_mode_cfg()})
        if kb_stats.get('ok') is False:
            return '知识库索引重建失败，请稍后重试喵。', audit_events
        count = len(manifest.get('documents', []) or [])
        return f"知识库索引已重建喵，共收录 {count} 个文档，{kb_stats.get('chunks_indexed', 0)} 个片段。", audit_events

    knowledge_mode = _knowledge_mode()
    audit_events.append({'event_type': 'before_kb_precheck', 'payload': {'query': str(content or '')[:120]}})
    if knowledge_enabled and str(group_id or '').strip() and _looks_like_knowledge_query_for_gate(content) and not is_feature_enabled(group_id, 'knowledge'):
        audit_events.append({'event_type': 'knowledge_feature_denied', 'payload': {'group_id': str(group_id or ''), 'query': str(content or '')[:120], 'stage': 'precheck'}})
        return '该群暂未开启知识库功能喵。', audit_events
    trigger_details = _knowledge_trigger_details(content) if knowledge_enabled else {'triggered': False, 'mode': '', 'matched_terms': []}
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
        audit_events.append({'event_type': 'kb_pipeline_marker', 'payload': {'kb_pipeline_version': KB_PIPELINE_VERSION, 'router_module': 'qq_agent_service.app.router', 'manager_core_module': 'qq_agent_service.app.manager_core', 'knowledge_base_module': 'plugins.memory.knowledge_index', 'manager_core_file': Path(__file__).name, 'query': str(content or '')[:120]}})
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
        'search_context': search_context or None,
        'knowledge_context': knowledge_context if (qqagent_retrieval_enabled and knowledge_mode != 'native_tool') else [],
        'answer_draft': answer_draft if (answer_draft_enabled and knowledge_mode != 'native_tool') else '',
        'knowledge_memory_miss': False if not knowledge_enabled or knowledge_mode in {'qqmanager_only', 'native_tool'} else (knowledge_retrieval_required(content) and not bool(knowledge_context)),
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
    return str(result.get('reply', '') or FALLBACK_REPLY['reply']), audit_events
