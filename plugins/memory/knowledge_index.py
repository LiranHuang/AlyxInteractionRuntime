from __future__ import annotations

import json
import hashlib
import math
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from alyx_interaction_runtime.app.config_service import get_qqmanager_memory_knowledge_root
from plugins.memory.static_knowledge import read_static_knowledge, search_static_knowledge

SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'alyx_interaction_runtime'
KB_ROOT = get_qqmanager_memory_knowledge_root().resolve()
INDEX_DIR = (SERVICE_ROOT / 'state/kb_index').resolve()
MANIFEST_PATH = KB_ROOT / 'manifest.json'
ALIASES_PATH = KB_ROOT / 'aliases.json'
DOC_INDEX_PATH = INDEX_DIR / 'documents.json'
CHUNK_INDEX_PATH = INDEX_DIR / 'chunks.json'
VECTOR_INDEX_PATH = INDEX_DIR / 'tfidf_index.json'
INDEX_META_PATH = INDEX_DIR / 'index.json'
ALLOWED_SUFFIXES = {'.md', '.txt', '.json'}
PATH_DENY_TOKENS = ('../', '/home/', '/etc/', '/root/', '/var/', '~/.openclaw', '.env', 'auth-profile', 'token', 'secret', 'private key', 'logs/', 'config/')
DEFAULT_CHUNK_SIZE = 800
DEFAULT_CHUNK_OVERLAP = 120
KNOWLEDGE_SUMMARY_CHARS = 500
KNOWLEDGE_CONTEXT_MAX_CHARS = 1800
KNOWLEDGE_SNIPPET_MAX_CHARS = 500
KNOWLEDGE_QUERY_KEYWORDS = ['铁血', '铁血军团', '铁血编年史', '编年史', '军团', '分团', '发展战略', '铁血信条', '战团', '团长', '梯队', 'HHC']
KNOWLEDGE_REFERENCE_KEYWORDS = ['知识库', '文献库', '档案库', '资料库', '库里有什么', '有哪些内容', '收录了什么']
INTENT_KEYWORDS = {
    'definition_query': ['是什么', '介绍', '讲讲', '定义', '简介', '背景'],
    'summary_query': ['讲了什么', '总结', '重点', '内容', '概述'],
    'requirement_query': ['怎么成为', '如何加入', '条件', '要求', '流程', '规则', '资格', '申请', '加入', '成为'],
    'lookup_query': ['查阅', '查看', '有没有', '记录', '文档', '资料', '章节'],
    'comparison_query': ['区别', '对比', '哪个更'],
}
INTENT_EXPANSIONS = {
    'definition_query': ['定义', '简介', '背景'],
    'summary_query': ['摘要', '重点', '内容'],
    'requirement_query': ['条件', '要求', '流程', '资格', '规则', '职责', '任命', '申请', '加入', '成为'],
    'lookup_query': ['记录', '条目', '文档', '资料', '章节'],
    'comparison_query': ['区别', '对比'],
}
NON_KB_HINTS = ['pid控制', 'pid', '控制理论', '微积分', '线性代数']


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return None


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
    for path in KB_ROOT.rglob('*'):
        if not path.is_file() or path.suffix.lower() not in {'.md', '.txt', '.json'}:
            continue
        if path.name in {'manifest.json', 'aliases.json'}:
            continue
        raw = path.read_text(encoding='utf-8', errors='ignore')
        rel = path.relative_to(KB_ROOT).as_posix()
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
        docs.append({'path': rel, 'title': title[:120], 'category': category[:120], 'keywords': keywords[:20],
                     'aliases': aliases, 'summary': summary, 'updated_at': int(path.stat().st_mtime)})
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
    MANIFEST_PATH.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    ALIASES_PATH.write_text(json.dumps(alias_map, ensure_ascii=False, indent=2), encoding='utf-8')
    return manifest


def load_knowledge_manifest() -> dict:
    if not MANIFEST_PATH.exists() or not ALIASES_PATH.exists():
        return rebuild_knowledge_manifest()
    manifest = _load_json(MANIFEST_PATH)
    if not isinstance(manifest, dict) or not isinstance(manifest.get('documents'), list):
        return rebuild_knowledge_manifest()
    return manifest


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


def build_answer_draft(content: str, knowledge_context: list[dict], answer_config: dict, normalized: str) -> str:
    max_chars = min(int(answer_config.get('max_draft_chars', 700) or 700), 350)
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


def legacy_validate_answer(content: str, knowledge_context: list[dict], source_facts: list[dict], reply_text: str) -> tuple[str, list[dict]]:
    audit_events: list[dict] = []
    validated_reply = reply_text
    ignored_markers = ['可能指', '有多个指代', '一般来说', '铁血的奥尔芬斯', '小说', '动漫', '影视作品', '泛指']
    draft_keywords = [str(item.get('short_title', '') or item.get('source', '')).split('/')[-1].replace('.md', '')[:20] for item in knowledge_context[:2]]
    contradiction = False
    if source_facts and _is_existence_query(content):
        matched_years = {y for fact in source_facts for y in fact.get('years', [])}
        query_years = set(re.findall(r'20\d{2}', str(content or '')))
        if query_years & matched_years and any(bad in reply_text for bad in ['没有', '未查到', '只查到 2015-2022', '只到 2022', '没有 2024']):
            contradiction = True
            audit_events.append({'event_type': 'source_grounding_contradiction', 'payload': {'query_years': sorted(query_years), 'matched_sources': source_facts[:3], 'reply': reply_text[:200]}})
            validated_reply = '知识库里有相关记录，但我刚才没有正确引用，需要重新整理一下喵。'
            audit_events.append({'event_type': 'source_grounding_fallback_used', 'payload': {'reply': str(validated_reply)[:200]}})
    if not contradiction and (any(marker in reply_text for marker in ignored_markers) or _rewrite_leaked_metadata(reply_text) or (draft_keywords and not any(keyword and keyword in reply_text for keyword in draft_keywords))):
        audit_events.append({'event_type': 'knowledge_rewrite_rejected', 'payload': {'markers': [m for m in ignored_markers if m in reply_text], 'draft_keywords': draft_keywords, 'metadata_leak': _rewrite_leaked_metadata(reply_text)}})
        validated_reply = '知识库里有相关记录，但我刚才没有正确引用，需要重新整理一下喵。'
        audit_events.append({'event_type': 'knowledge_answer_validation_blocked', 'payload': {'reason': 'rewrite_rejected'}})
    else:
        if source_facts:
            audit_events.append({'event_type': 'source_grounding_match', 'payload': {'matched_sources': source_facts[:3]}})
            audit_events.append({'event_type': 'source_grounding_validation_passed', 'payload': {'matched_sources': source_facts[:3]}})
        audit_events.append({'event_type': 'knowledge_rewrite_accepted', 'payload': {'chars': len(str(validated_reply))}})
        audit_events.append({'event_type': 'knowledge_answer_validated', 'payload': {'valid': True}})
    return validated_reply, audit_events


def legacy_native_search_context(content: str, mode: str) -> tuple[list[dict], list[dict], dict[str, Any]]:
    audit_events: list[dict] = []
    status: dict[str, Any] = {'available': True, 'called': False, 'error': '', 'hit': False}
    audit_events.append({'event_type': 'qqma_knowledge_tool_available', 'payload': {'available': True, 'mode': mode}})
    search_result = search_static_knowledge(content)
    status['called'] = True
    audit_events.append({'event_type': 'qqma_knowledge_search_called', 'payload': {'query': str(content or '')[:120], 'mode': mode}})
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
        read_result = read_static_knowledge(rel)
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


def _safe_kb_path(value: str) -> str:
    text = str(value or '').replace('\\', '/')
    marker = 'knowledge_base/'
    idx = text.find(marker)
    return text[idx:] if idx >= 0 else text[:120]


def _extract_query_title(text: str) -> str:
    m = re.search(r'《([^》]{1,40})》', str(text or ''))
    if m:
        return m.group(1).strip()
    q = str(text or '')
    for candidate in ['铁血编年史', '2025军团发展战略', '2024军团发展战略', '2023军团发展战略', '铁血信条']:
        if candidate in q:
            return candidate
    return ''


def _query_prefers_title_match(text: str, title: str) -> bool:
    title = str(title or '').strip()
    q = str(text or '')
    query_title = _extract_query_title(text)
    return bool(title and ((query_title and query_title in title) or title in q))


def legacy_build_knowledge_context(content: str, kb_cfg: dict[str, Any]) -> tuple[list[dict], list[dict], str]:
    audit_events: list[dict] = []
    text = str(content or '')

    if str(kb_cfg.get('mode', '')) == 'alyx_vector_retrieval':
        audit_events.append({'event_type': 'kb_search_started', 'payload': {'query': text[:120]}})
        result = search_knowledge_base(text, {'knowledge_base': kb_cfg})
        if result.get('ok') is False:
            audit_events.append({'event_type': 'kb_search_unavailable', 'payload': {'reason': 'plugin_unavailable'}})
            return [], audit_events, 'alyx-vector'
        audit_events.append({'event_type': 'kb_query_normalized', 'payload': {'normalized_query': str(result.get('normalized_query', ''))[:120]}})
        audit_events.append({'event_type': 'kb_embedding_backend', 'payload': {'embedding_backend': str(result.get('embedding_backend', 'lexical_only')), 'vector_available': bool(result.get('vector_available', False))}})
        rows = result.get('results', []) if isinstance(result, dict) else []
        audit_events.append({'event_type': 'kb_candidate_count', 'payload': {'count': len(rows)}})
        if not rows:
            audit_events.append({'event_type': 'kb_search_miss', 'payload': {'query': text[:120]}})
            return [], audit_events, 'alyx-vector'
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
        return context, audit_events, 'alyx-vector'
    manifest = load_knowledge_manifest()
    manifest_version = str(manifest.get('version', 'empty'))

    trigger_details = legacy_knowledge_trigger(text)
    if not bool(trigger_details.get('triggered')):
        return [], audit_events, manifest_version
    audit_events.append({'event_type': 'knowledge_retrieval_triggered', 'payload': {'query': text[:120]}})
    audit_events.append({'event_type': 'knowledge_trigger_reason', 'payload': {'query': text[:120], 'mode': trigger_details.get('mode', ''), 'matched_terms': trigger_details.get('matched_terms', [])[:8]}})
    audit_events.append({'event_type': 'knowledge_trigger_mode', 'payload': {'mode': trigger_details.get('mode', '')}})
    audit_events.append({'event_type': 'knowledge_trigger_matched_terms', 'payload': {'matched_terms': trigger_details.get('matched_terms', [])[:8]}})
    documents = manifest.get('documents', []) if isinstance(manifest.get('documents'), list) else []
    aliases = (_load_json(ALIASES_PATH) or {})
    matched_alias_targets: list[str] = []
    if isinstance(aliases, dict):
        for key, values in aliases.items():
            if key and key in text:
                matched_alias_targets.extend(list(values)[:5])
    if legacy_reference_query(text) and not legacy_specific_query(text):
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
        document = read_static_knowledge(str(doc.get('path', '')), max_chars=None)
        if not document.get('ok'):
            continue
        raw = str(document.get('content') or '')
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


def legacy_knowledge_gate(text: str) -> bool:
    return any(keyword in text for keyword in KNOWLEDGE_QUERY_KEYWORDS + KNOWLEDGE_REFERENCE_KEYWORDS)


def legacy_reference_query(text: str) -> bool:
    explicit = ['知识库', '文献室', '目录', '收录', '资料库', '文档库']
    signals = ['有什么', '有哪些', '收录', '内容', '资料', '文档', '目录', '知道哪些', '有哪些文档', '收录了什么']
    return any(term in text for term in explicit) and any(signal in text for signal in signals)


def legacy_specific_query(text: str) -> bool:
    doc_terms = ['编年史', '信条', '战略', '团副', '干部', '梯队', '规则']
    signals = ['版本', '版', '有哪些版本', '2024', '2023', '2015-2024', '2015-2023', '2015-2022', '讲了什么', '怎么说', '重点是什么', '里讲了什么', '我想了解', '我想知道', '有没有']
    return any(term in text for term in doc_terms) and any(signal in text for signal in signals)


def _legacy_friendly_category(category: str) -> str:
    value = str(category or '').strip().lower()
    for token, label in (('legion', '军团发展'), ('groups', '编年史/群资料'), ('rules', '规则信条'), ('reports', '索引报告'), ('game', '游戏资料'), ('terms', '术语'), ('raw_docs', '原始资料')):
        if token in value:
            return label
    return str(category or '其他资料')[:20]


def legacy_listing_reply(text: str, *, enabled: bool) -> dict[str, Any]:
    events: list[dict[str, Any]] = []
    if not enabled:
        return {'reply': None, 'events': events}
    if legacy_specific_query(text):
        events.append({'event_type': 'kb_direct_reply_candidate', 'payload': {'query': text[:120], 'candidate': 'listing_direct_reply'}})
        events.append({'event_type': 'kb_direct_reply_blocked_for_specific_query', 'payload': {'query': text[:120], 'blocked': True}})
        return {'reply': None, 'events': events}
    if not legacy_reference_query(text):
        return {'reply': None, 'events': events}
    events.append({'event_type': 'knowledge_base_listing_intent', 'payload': {'query': text[:120]}})
    if not MANIFEST_PATH.exists():
        events.append({'event_type': 'knowledge_base_listing_failed', 'payload': {'reason': 'manifest_missing'}})
        return {'reply': '知识库索引还没建立喵，可以让 Master 先执行重建知识库索引。', 'events': events}
    manifest = _load_json(MANIFEST_PATH)
    docs = manifest.get('documents', []) if isinstance(manifest, dict) else []
    if not isinstance(docs, list) or not docs:
        events.append({'event_type': 'knowledge_base_listing_failed', 'payload': {'reason': 'manifest_empty'}})
        return {'reply': '知识库索引还没建立喵，可以让 Master 先执行重建知识库索引。', 'events': events}
    events.append({'event_type': 'knowledge_base_manifest_loaded', 'payload': {'documents_indexed': len(docs)}})
    grouped: dict[str, list[str]] = {}
    for doc in docs:
        if not isinstance(doc, dict):
            continue
        category = _legacy_friendly_category(str(doc.get('category', '') or ''))
        grouped.setdefault(category, [])
        title = str(doc.get('title', '') or '').strip()
        if title and title not in grouped[category]:
            grouped[category].append(title[:36])
    lines = [f'知识库目前收录了 {len(docs)} 个文档，主要包括：']
    for idx, (category, titles) in enumerate(list(grouped.items())[:4], start=1):
        lines.append(f'{idx}. {category}：' + '、'.join(titles[:3]))
    lines.append('你可以继续问我，比如“铁血编年史讲了什么”或“2025军团发展战略重点”。')
    reply = '\n'.join(lines)[:500]
    events.append({'event_type': 'knowledge_base_listing_reply', 'payload': {'reply_chars': len(reply)}})
    return {'reply': reply, 'events': events}


def legacy_knowledge_trigger(text: str) -> dict[str, Any]:
    manifest = load_knowledge_manifest()
    aliases = _load_json(ALIASES_PATH)
    documents = manifest.get('documents', []) if isinstance(manifest.get('documents'), list) else []
    year_terms = [term for term in ['2015', '2022', '2023', '2024', '2025', 'm41', 'm41.2024', '2015-2024', '2015-2023', '版本', '版'] if term in text.lower() or term in text]
    doc_terms = [term for term in ['编年史', '信条', '战略', '团史', '记录', '档案', '文献', '资料', '规则'] if term in text]
    domain_terms = [term for term in ['军团', '战团', 'hhc', '分团', '梯队', '干部', '团副'] if term in text.lower() or term in text]
    if legacy_reference_query(text):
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
            if token and len(token) >= 2 and token in text:
                matched.append(token[:40])
        if matched:
            return {'triggered': True, 'mode': 'manifest_fuzzy', 'matched_terms': matched[:8], 'title': title[:80]}
        fuzzy_parts = [part for part in re.findall(r'[\u4e00-\u9fff]{2,8}|20\d{2}|m41(?:\.20\d{2})?', text.lower()) if part]
        joined = f'{title} {filename} {path}'.lower()
        if sum(1 for part in fuzzy_parts if part in joined) >= 2:
            return {'triggered': True, 'mode': 'manifest_fuzzy', 'matched_terms': fuzzy_parts[:8], 'title': title[:80]}
    if any(keyword in text for keyword in KNOWLEDGE_QUERY_KEYWORDS):
        return {'triggered': True, 'mode': 'exact_topic', 'matched_terms': [keyword for keyword in KNOWLEDGE_QUERY_KEYWORDS if keyword in text][:8]}
    return {'triggered': False, 'mode': '', 'matched_terms': []}


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def _safe_relative_path(relative_path: str) -> Path:
    raw = str(relative_path or '').strip().replace('\\', '/')
    if not raw or raw.startswith('/'):
        raise ValueError('unsafe_relative_path')
    lowered = raw.lower()
    if any(tok in lowered for tok in PATH_DENY_TOKENS):
        raise ValueError('unsafe_relative_path')
    candidate = (KB_ROOT / raw).resolve()
    candidate.relative_to(KB_ROOT)
    if candidate.is_symlink() or candidate.suffix.lower() not in ALLOWED_SUFFIXES:
        raise ValueError('unsafe_relative_path')
    return candidate


def _normalize_text(text: str) -> str:
    return re.sub(r'[《》“”"\'：:，,。！？?！、；;（）()\[\]{}_/\-]+', ' ', str(text or '').lower()).strip()


def _tokenize(text: str) -> list[str]:
    norm = _normalize_text(text)
    parts = [p for p in re.split(r'\s+', norm) if p]
    extra = re.findall(r'[a-z0-9_]{2,}|[\u4e00-\u9fff]{1,10}', norm)
    out = []
    for p in parts + extra:
        if p and p not in out:
            out.append(p)
    return out


def _extract_bold_terms(content: str) -> list[str]:
    out = []
    for m in re.findall(r'\*\*(.+?)\*\*', str(content or '')):
        out.extend(_tokenize(m))
    return unique_tokens(out)


def _top_phrases(content: str, limit: int = 20) -> list[str]:
    text = ''.join(re.findall(r'[\u4e00-\u9fff]{2,}', str(content or '')))
    counts = Counter()
    for n in (2, 3, 4):
        for i in range(0, max(0, len(text) - n + 1)):
            seg = text[i:i+n]
            if len(set(seg)) == 1:
                continue
            counts[seg] += 1
    return [k for k, _ in counts.most_common(limit)]


def unique_tokens(tokens: list[str]) -> list[str]:
    out = []
    for t in tokens:
        if t and t not in out:
            out.append(t)
    return out


def _title_from_content(rel: str, content: str) -> str:
    m = re.search(r'^#\s+(.+)$', content, re.M)
    return (m.group(1).strip() if m else Path(rel).stem.replace('_', ' '))[:120]


def _headings(content: str) -> list[str]:
    return [re.sub(r'^#{1,6}\s+', '', line).strip() for line in str(content).splitlines() if re.match(r'^#{1,6}\s+', line.strip())][:60]


def _summary(content: str) -> str:
    lines = [line.strip() for line in str(content).splitlines() if line.strip()]
    return ' '.join(lines[:10])[:500]


def _split_chunks(content: str, chunk_size: int, overlap: int) -> list[tuple[str, str]]:
    lines = str(content).splitlines()
    sections: list[tuple[str, list[str]]] = []
    current_heading = ''
    current_lines: list[str] = []
    for line in lines:
        s = line.strip()
        if re.match(r'^#{1,3}\s+', s):
            if current_lines:
                sections.append((current_heading, current_lines[:]))
            current_heading = re.sub(r'^#{1,3}\s+', '', s)
            current_lines = []
        else:
            current_lines.append(line)
    if current_lines:
        sections.append((current_heading, current_lines[:]))
    out: list[tuple[str, str]] = []
    for heading, sec_lines in sections:
        paras = [re.sub(r'\s+', ' ', p).strip() for p in re.split(r'\n\s*\n+', '\n'.join(sec_lines)) if p.strip()]
        buf = ''
        for para in paras:
            candidate = (buf + '\n\n' + para).strip() if buf else para
            if len(candidate) <= chunk_size:
                buf = candidate
            else:
                if buf:
                    out.append((heading, buf))
                    tail = buf[-overlap:] if overlap > 0 else ''
                    buf = (tail + ' ' + para).strip()
                else:
                    out.append((heading, para[:chunk_size]))
                    buf = para[max(0, chunk_size - overlap):]
        if buf:
            out.append((heading, buf))
    return out


def detect_embedding_backend() -> tuple[str, bool]:
    try:
        import sentence_transformers  # type: ignore
        return 'sentence_transformers', True
    except Exception:
        pass
    try:
        import sklearn  # type: ignore
        return 'tfidf', True
    except Exception:
        pass
    return 'lexical_only', False


def rebuild_kb_index(config: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = config or {}
    kb_cfg = cfg.get('knowledge_base', {}) if isinstance(cfg, dict) else {}
    chunk_size = int(kb_cfg.get('chunk_size', DEFAULT_CHUNK_SIZE) or DEFAULT_CHUNK_SIZE)
    overlap = int(kb_cfg.get('chunk_overlap', DEFAULT_CHUNK_OVERLAP) or DEFAULT_CHUNK_OVERLAP)
    manifest = _load_json(MANIFEST_PATH) or {}
    alias_json = _load_json(ALIASES_PATH) or {}
    manifest_docs = manifest.get('documents', []) if isinstance(manifest.get('documents'), list) else []
    path_aliases = defaultdict(list)
    if isinstance(alias_json, dict):
        for alias, targets in alias_json.items():
            for target in (targets or []):
                path_aliases[str(target)].append(str(alias))
    docs = []
    chunks = []
    df = Counter()
    for item in manifest_docs:
        if not isinstance(item, dict):
            continue
        rel = str(item.get('path', '') or '').replace('\\', '/')
        try:
            path = _safe_relative_path(rel)
        except Exception:
            continue
        if not path.exists() or not path.is_file():
            continue
        content = path.read_text(encoding='utf-8', errors='ignore')
        title = _title_from_content(rel, content)
        headings = _headings(content)
        summary = _summary(content)
        auto_keywords = unique_tokens(
            _tokenize(Path(rel).stem) +
            _tokenize('/'.join(Path(rel).parts[:-1])) +
            _tokenize(title) +
            [tok for h in headings[:8] for tok in _tokenize(h)] +
            _extract_bold_terms(content) +
            _tokenize(summary[:500]) +
            _top_phrases(summary[:500]) +
            [str(x) for x in (item.get('keywords', []) or [])] +
            [str(x) for x in (item.get('aliases', []) or [])] +
            path_aliases.get(rel, [])
        )
        source_type = 'content'
        if rel.endswith(('manifest.json', 'aliases.json')):
            source_type = 'manifest'
        elif '报告索引/' in rel or '_index.' in rel or 'classification' in rel:
            source_type = 'report'
        doc_id = rel
        docs.append({'doc_id': doc_id, 'relative_path': rel, 'title': title, 'category': '/'.join(Path(rel).parts[:-1]), 'headings': headings[:30], 'aliases': unique_tokens(path_aliases.get(rel, []) + [str(x) for x in (item.get('aliases', []) or [])])[:40], 'keywords': auto_keywords[:80], 'summary': summary, 'source_type': source_type})
        for idx, (heading, text) in enumerate(_split_chunks(content, chunk_size, overlap)):
            chunk_id = f'{doc_id}#{idx}'
            chunk_keywords = unique_tokens(_tokenize(heading) + _tokenize(text[:500]) + auto_keywords[:20])
            for t in set(chunk_keywords):
                df[t] += 1
            chunks.append({'chunk_id': chunk_id, 'doc_id': doc_id, 'relative_path': rel, 'title': title, 'heading': heading[:120], 'text': text[:2200], 'chunk_index': idx, 'keywords': chunk_keywords[:80], 'source_type': source_type, 'category': '/'.join(Path(rel).parts[:-1])})
    backend, available = detect_embedding_backend()
    tfidf = {'idf': {}, 'backend': backend, 'vector_available': available}
    if backend == 'tfidf' and chunks:
        n = len(chunks)
        tfidf['idf'] = {t: math.log((1 + n) / (1 + c)) + 1 for t, c in df.items()}
    index_meta = {'documents_indexed': len(docs), 'chunks_indexed': len(chunks), 'embedding_backend': backend, 'vector_available': available}
    _save_json(DOC_INDEX_PATH, {'documents': docs})
    _save_json(CHUNK_INDEX_PATH, {'chunks': chunks})
    _save_json(VECTOR_INDEX_PATH, tfidf)
    _save_json(INDEX_META_PATH, index_meta)
    return index_meta


def _ensure_index(config: dict[str, Any] | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    if not DOC_INDEX_PATH.exists() or not CHUNK_INDEX_PATH.exists() or not VECTOR_INDEX_PATH.exists() or not INDEX_META_PATH.exists():
        rebuild_kb_index(config)
    docs = (_load_json(DOC_INDEX_PATH) or {}).get('documents', [])
    chunks = (_load_json(CHUNK_INDEX_PATH) or {}).get('chunks', [])
    vector = _load_json(VECTOR_INDEX_PATH) or {}
    meta = _load_json(INDEX_META_PATH) or {}
    return docs, chunks, vector, meta


def detect_query_intent(query: str) -> str:
    raw = str(query or '')
    for intent, keys in INTENT_KEYWORDS.items():
        if any(k in raw for k in keys):
            return intent
    return 'lookup_query'


def normalize_query(query: str) -> dict[str, Any]:
    raw = str(query or '').strip()
    normalized = _normalize_text(raw)
    terms = _tokenize(raw)
    intent = detect_query_intent(raw)
    expanded = list(terms)
    for token in INTENT_EXPANSIONS.get(intent, []):
        expanded.extend(_tokenize(token))
    manifest = _load_json(MANIFEST_PATH) or {}
    alias_json = _load_json(ALIASES_PATH) or {}
    if isinstance(alias_json, dict):
        for alias in alias_json.keys():
            if alias and alias in raw:
                expanded.extend(_tokenize(alias))
    if isinstance(manifest, dict):
        for doc in manifest.get('documents', []) or []:
            if not isinstance(doc, dict):
                continue
            title = str(doc.get('title', '') or '')
            if title and any(t in raw for t in _tokenize(title)[:3]):
                expanded.extend(_tokenize(title))
            for alias in (doc.get('aliases', []) or []):
                alias = str(alias)
                if alias and alias in raw:
                    expanded.extend(_tokenize(alias))
    entity_terms = [t for t in terms if len(t) >= 2]
    expanded.extend(entity_terms)
    return {'raw': raw, 'normalized': normalized, 'intent': intent, 'terms': unique_tokens(terms), 'expandedTerms': unique_tokens(expanded), 'entities': unique_tokens(entity_terms)}


def should_trigger_kb_search(query: str) -> bool:
    raw = _normalize_text(query)
    if not raw:
        return False
    if any(hint in raw for hint in NON_KB_HINTS):
        return False
    intent = detect_query_intent(query)
    if intent in {'summary_query', 'requirement_query', 'lookup_query', 'comparison_query'}:
        return True
    kb_hints = ['知识库', '文献库', '档案库']
    return any(h in raw for h in kb_hints)


def _bm25_like_score(query_terms: list[str], tokens: list[str], idf: dict[str, float]) -> float:
    counts = Counter(tokens)
    score = 0.0
    for t in query_terms:
        if t in counts:
            score += counts[t] * float(idf.get(t, 1.0))
    return score


def _vector_score(q: dict[str, Any], chunk: dict[str, Any], vector: dict[str, Any]) -> float:
    if vector.get('backend') != 'tfidf':
        return 0.0
    idf = vector.get('idf', {}) or {}
    q_counts = Counter(q['expandedTerms'])
    d_counts = Counter(chunk.get('keywords', []) or [])
    num = qn = dn = 0.0
    for t in set(q_counts) | set(d_counts):
        w = float(idf.get(t, 1.0))
        qv = q_counts.get(t, 0) * w
        dv = d_counts.get(t, 0) * w
        num += qv * dv
        qn += qv * qv
        dn += dv * dv
    if qn <= 0 or dn <= 0:
        return 0.0
    return min(3.0, 3.0 * (num / ((qn ** 0.5) * (dn ** 0.5))))


def _rerank_score(q: dict[str, Any], chunk: dict[str, Any], vector: dict[str, Any]) -> tuple[float, list[str]]:
    score = 0.0
    matched = []
    title = str(chunk.get('title', ''))
    heading = str(chunk.get('heading', ''))
    text = str(chunk.get('text', ''))
    filename = Path(str(chunk.get('relative_path', ''))).stem
    category = str(chunk.get('category', ''))
    expanded = q['expandedTerms']
    entities = q['entities']
    normalized_compact = q['normalized'].replace(' ', '')
    if normalized_compact and normalized_compact in _normalize_text(title).replace(' ', ''):
        score += 5; matched.append('title_exact')
    if any(t in title for t in expanded):
        score += 3; matched.append('title_contains')
    if any(t in filename for t in expanded):
        score += 2.5; matched.append('filename_match')
    if any(t in heading for t in expanded):
        score += 2; matched.append('heading_match')
    if any(t in ' '.join(chunk.get('keywords', []) or []) for t in expanded):
        score += 3; matched.append('alias_match')
    if any(e in text or e in title or e in heading for e in entities):
        score += 2; matched.append('entity_match')
    if any(k in text for k in INTENT_EXPANSIONS.get(q['intent'], [])):
        score += 1.5; matched.append('intent_keyword_match')
    body_hits = sum(1 for t in expanded if t and t in text)
    if body_hits:
        score += 1 + min(2, body_hits * 0.2); matched.append('body_match')
    if body_hits >= 2:
        score += 1; matched.append('same_chunk_co_occurrence')
    if entities and all(e in text for e in entities[: min(2, len(entities))]):
        score += 1; matched.append('proximity_boost')
    score += _vector_score(q, chunk, vector)
    if chunk.get('source_type') == 'content':
        score += 1
    else:
        score -= 3
    if any(x in category for x in ['规则', '军团', '群组', 'test']):
        score += 0.8
    return score, unique_tokens(matched)


def _apply_mmr(rows: list[dict[str, Any]], top_k: int, lambda_mult: float) -> list[dict[str, Any]]:
    selected = []
    per_doc = defaultdict(int)
    for row in rows:
        doc = row['relative_path']
        if per_doc[doc] >= 2:
            continue
        if selected and any(s['relative_path'] == doc for s in selected):
            row = dict(row)
            row['score'] = row['score'] * lambda_mult - (1 - lambda_mult)
        selected.append(row)
        per_doc[doc] += 1
        if len(selected) >= top_k:
            break
    return selected


def search_knowledge_base(query: str, config: dict[str, Any] | None = None) -> dict[str, Any]:
    if not should_trigger_kb_search(query):
        return {'ok': True, 'query': query, 'normalized_query': _normalize_text(query), 'results': [], 'embedding_backend': detect_embedding_backend()[0], 'vector_available': detect_embedding_backend()[1], 'kb_search_hit': False}
    q = normalize_query(query)
    docs, chunks, vector, meta = _ensure_index(config)
    idf = vector.get('idf', {}) or {}
    rows = []
    for chunk in chunks:
        recall = _bm25_like_score(q['expandedTerms'], chunk.get('keywords', []) or [], idf)
        if recall <= 0 and not any(e in chunk.get('text', '') for e in q['entities']):
            continue
        score, matched = _rerank_score(q, chunk, vector)
        if score < float(((config or {}).get('knowledge_base', {}) or {}).get('min_score', 0.15)):
            continue
        rows.append({**chunk, 'score': score, 'matched_fields': matched})
    rows.sort(key=lambda x: x['score'], reverse=True)
    kb_cfg = ((config or {}).get('knowledge_base', {}) or {})
    top_k = int(kb_cfg.get('top_k', 5) or 5)
    candidate_multiplier = int(kb_cfg.get('candidate_multiplier', 8) or 8)
    rows = rows[: max(top_k * candidate_multiplier, top_k)]
    rows = _apply_mmr(rows, top_k, float(kb_cfg.get('mmr_lambda', 0.7) or 0.7)) if bool(kb_cfg.get('enable_mmr', True)) else rows[:top_k]
    results = []
    total_chars = 0
    for row in rows:
        snippet = row['text'][:420]
        if total_chars + len(snippet) > int(kb_cfg.get('max_context_chars', 2500) or 2500):
            break
        total_chars += len(snippet)
        results.append({'source': row['relative_path'], 'title': row['title'], 'heading': row['heading'], 'snippet': snippet, 'score': round(float(row['score']), 4), 'matched_fields': row['matched_fields'], 'source_type': row.get('source_type', 'content')})
    return {'ok': True, 'query': query, 'normalized_query': q['normalized'], 'results': results, 'embedding_backend': vector.get('backend', 'lexical_only'), 'vector_available': bool(vector.get('vector_available', False)), 'kb_search_hit': bool(results), 'documents_indexed': meta.get('documents_indexed', 0), 'chunks_indexed': meta.get('chunks_indexed', 0)}
