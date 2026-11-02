from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from alyx_interaction_runtime.app.config_service import get_qqmanager_memory_knowledge_root

KB_ROOT = get_qqmanager_memory_knowledge_root().resolve()
MANIFEST_PATH = KB_ROOT / 'manifest.json'
ALIASES_PATH = KB_ROOT / 'aliases.json'
ALLOWED_SUFFIXES = {'.md', '.txt', '.json'}
MAX_FILE_CHARS = 8000
MAX_SNIPPET_TOTAL = 3000
MAX_RESULTS = 3
PATH_DENY_TOKENS = (
    '../', '/home/', '/etc/', '/root/', '/var/', '~/.openclaw', '.env', 'auth-profile', 'token', 'secret', 'private key'
)
PREFER_DIRS = ('群组资料/', '军团资料/', '规则制度/')
DEMOTE_NAMES = ('manifest.json', 'aliases.json')
DEMOTE_PATH_PARTS = ('_index.', 'classification', '报告索引/')


def _error(code: str, message: str) -> dict[str, Any]:
    return {'ok': False, 'error': {'code': code, 'message': message}}


def _ok(payload: dict[str, Any]) -> dict[str, Any]:
    return {'ok': True, **payload}


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return None


def read_knowledge_manifest_snapshot() -> dict[str, Any]:
    """Read the configured manifest without rebuilding or modifying it."""
    manifest = _load_json(MANIFEST_PATH)
    return dict(manifest) if isinstance(manifest, dict) else {}


def _contains_denied_token(value: str) -> bool:
    lowered = str(value or '').lower()
    return any(token in lowered for token in PATH_DENY_TOKENS)


def _safe_relative_path(relative_path: str) -> Path:
    raw = str(relative_path or '').strip().replace('\\', '/')
    if not raw:
        raise ValueError('empty_relative_path')
    if raw.startswith('/') or _contains_denied_token(raw):
        raise ValueError('unsafe_relative_path')
    candidate = (KB_ROOT / raw).resolve()
    try:
        candidate.relative_to(KB_ROOT)
    except Exception as exc:
        raise ValueError('path_outside_root') from exc
    if candidate.is_symlink():
        raise ValueError('symlink_not_allowed')
    if candidate.suffix.lower() not in ALLOWED_SUFFIXES:
        raise ValueError('file_type_not_allowed')
    return candidate


def _safe_source(path: Path) -> str:
    return path.resolve().relative_to(KB_ROOT).as_posix()


def _safe_read(path: Path, *, max_chars: int | None = MAX_FILE_CHARS) -> str:
    resolved = path.resolve()
    try:
        resolved.relative_to(KB_ROOT)
    except Exception as exc:
        raise ValueError('path_outside_root') from exc
    if resolved.suffix.lower() not in ALLOWED_SUFFIXES:
        raise ValueError('file_type_not_allowed')
    if resolved.is_symlink():
        raise ValueError('symlink_not_allowed')
    if not resolved.exists() or not resolved.is_file():
        raise FileNotFoundError(str(resolved))
    text = resolved.read_text(encoding='utf-8', errors='ignore')
    return text if max_chars is None else text[:max_chars]


def read_static_knowledge(relative_path: str, *, max_chars: int | None = MAX_FILE_CHARS) -> dict[str, Any]:
    try:
        path = _safe_relative_path(relative_path)
        text = _safe_read(path, max_chars=max_chars)
        return _ok({'source': _safe_source(path), 'content': text, 'truncated': max_chars is not None and len(text) >= max_chars})
    except FileNotFoundError:
        return _error('not_found', 'knowledge base file not found')
    except ValueError as exc:
        return _error(str(exc), 'knowledge base read blocked by safety policy')
    except Exception:
        return _error('read_failed', 'knowledge base read failed')


def _title_from_doc(doc: dict[str, Any]) -> str:
    title = str(doc.get('title', '') or '').strip()
    if title:
        return title
    path = str(doc.get('path', '') or '').replace('\\', '/').split('/')[-1]
    return re.sub(r'\.(md|txt|json)$', '', path, flags=re.I) or '知识库记录'


def _snippet_from_text(text: str, query: str) -> str:
    lines = [line.strip() for line in str(text or '').splitlines() if line.strip()]
    if not lines:
        return ''
    q_tokens = [tok for tok in re.split(r'\s+|[，。、《》“”\-_/]+', str(query or '')) if tok]
    scored: list[tuple[int, str]] = []
    for line in lines:
        score = sum(3 for tok in q_tokens if tok and tok in line)
        if any(key in line for key in ['摘要', '正文', '阶段', '任务', '职责', '目标', '梯队', '发展', '编年', '信条']):
            score += 2
        if line.startswith('#'):
            score -= 2
        scored.append((score, line))
    scored.sort(key=lambda item: item[0], reverse=True)
    picked: list[str] = []
    total = 0
    for _, line in scored:
        clean = re.sub(r'^#+\s*', '', line).strip()
        if not clean:
            continue
        if total + len(clean) > 420:
            clean = clean[: max(0, 420 - total)].rstrip()
        if clean:
            picked.append(clean)
            total += len(clean)
        if len(picked) >= 2 or total >= 240:
            break
    return ' / '.join(picked)[:420]


def _normalize_query_for_match(query: str) -> tuple[str, list[str]]:
    q = str(query or '').strip()
    fillers = ['是什么', '是啥', '讲了什么', '里讲了什么', '主要讲了什么', '重点是什么', '主要内容', '内容是什么', '是什么东西', '是什么？', '是什么?']
    core = q
    for filler in fillers:
        core = core.replace(filler, '')
    core = core.strip(' ，。！？?：:《》“”"\'')
    tokens = [tok.strip() for tok in re.split(r'\s+|[，。、《》“”\-_/？?！!：:]+', q) if tok.strip()]
    return core or q, tokens


def _score_doc(doc: dict[str, Any], query: str, aliases: dict[str, Any]) -> tuple[int, str]:
    path = str(doc.get('path', '') or '').replace('\\', '/')
    title = str(doc.get('title', '') or '')
    category = str(doc.get('category', '') or '')
    headings = ' '.join(str(x or '') for x in (doc.get('headings', []) or []))
    keyword_list = [str(x or '') for x in ((doc.get('keywords', []) or []) + (doc.get('aliases', []) or []))]
    keywords = ' '.join(keyword_list)
    basename = path.split('/')[-1]
    haystack = '\n'.join([title, path, category, headings, keywords])
    score = 0
    if any(path.startswith(prefix) for prefix in PREFER_DIRS):
        score += 25
    if path.endswith('.json'):
        score -= 20
    if any(path.endswith(name) for name in DEMOTE_NAMES):
        score -= 80
    if any(part in path for part in DEMOTE_PATH_PARTS):
        score -= 35
    q = str(query or '').strip()
    match_query, tokens = _normalize_query_for_match(q)
    core = re.sub(r'[？?。！!，,：:《》“”"\'\s]+', '', match_query)
    if core and core in re.sub(r'[？?。！!，,：:《》“”"\'\s]+', '', title):
        score += 120
    if core and core in re.sub(r'[？?。！!，,：:《》“”"\'\s]+', '', basename):
        score += 90
    if q and q in title:
        score += 60
    if q and q in path:
        score += 35
    for token in tokens:
        token = token.strip()
        if not token or len(token) < 2:
            continue
        if token in title:
            score += 24
        if token in basename:
            score += 14
        if token in haystack:
            score += 8
    anchor_terms = ['铁血编年史', '发展战略', '铁血信条', '铁血军团', '分团', '战团', '梯队']
    for term in anchor_terms:
        if term in q and (term in title or term in basename or term in keywords):
            score += 70
    for kw in keyword_list:
        if kw and kw in q:
            score += 16
    for alias, targets in (aliases.items() if isinstance(aliases, dict) else []):
        if alias and alias in q and path in [str(x or '') for x in (targets or [])]:
            score += 50
    return score, path


def search_static_knowledge(query: str) -> dict[str, Any]:
    try:
        q = str(query or '').strip()
        if not q:
            return _error('empty_query', 'query is required')
        if _contains_denied_token(q):
            return _error('unsafe_query', 'query blocked by safety policy')
        manifest = _load_json(MANIFEST_PATH)
        aliases = _load_json(ALIASES_PATH)
        if not isinstance(manifest, dict):
            return _error('manifest_unavailable', 'knowledge base manifest unavailable')
        documents = manifest.get('documents', []) if isinstance(manifest.get('documents'), list) else []
        ranked: list[tuple[int, str, dict[str, Any], str]] = []
        for doc in documents:
            if not isinstance(doc, dict):
                continue
            rel = str(doc.get('path', '') or '').replace('\\', '/')
            try:
                path = _safe_relative_path(rel)
                text = _safe_read(path)
            except Exception:
                continue
            score, rel_path = _score_doc(doc, q, aliases if isinstance(aliases, dict) else {})
            snippet = _snippet_from_text(text, q)
            if snippet:
                score += 5
            ranked.append((score, rel_path, doc, snippet))
        ranked.sort(key=lambda item: (item[0], -len(item[1])), reverse=True)
        results = []
        total_snippet = 0
        for score, rel_path, doc, snippet in ranked:
            if score <= 0:
                continue
            if total_snippet >= MAX_SNIPPET_TOTAL:
                break
            snippet = snippet[: min(420, MAX_SNIPPET_TOTAL - total_snippet)]
            results.append({
                'title': _title_from_doc(doc),
                'source': rel_path,
                'snippet': snippet,
                'score': score,
            })
            total_snippet += len(snippet)
            if len(results) >= MAX_RESULTS:
                break
        return _ok({'results': results, 'query': q, 'total': len(results), 'snippet_chars': total_snippet})
    except Exception:
        return _error('search_failed', 'knowledge base search failed')
