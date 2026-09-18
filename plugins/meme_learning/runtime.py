from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'qq_agent_service'
DEFAULT_STATE_DIR = SERVICE_ROOT / 'state' / 'plugins' / 'meme_learning'
OWNER_USER_ID = '534612161'
CANDIDATE_STATUSES = {'candidate', 'active', 'promoted', 'retired', 'quarantined'}
FORBIDDEN_MARKERS = ('身份证', '手机号', '住址', '密码', 'token', 'bearer', 'api_key', '广告', '仇恨', '杀了他', '去死', '攻击', '威胁', '自杀')


def _now() -> int: return int(time.time())
def _clean(v: Any, limit: int = 500) -> str: return ' '.join(str(v or '').strip().split())[:limit]
def _list(v: Any, limit: int = 12) -> list[str]:
    if not isinstance(v, list): return []
    out: list[str] = []
    for x in v[:limit]:
        s = _clean(x, 240)
        if s and s not in out: out.append(s)
    return out

def _paths(state_dir: str | Path | None = None) -> dict[str, Path]:
    root = Path(state_dir) if state_dir else DEFAULT_STATE_DIR
    return {'root': root, 'candidates': root / 'candidates.json', 'pending': root / 'pending_evidence.json', 'feedback': root / 'feedback.jsonl', 'persona': root / 'PERSONA_MEMES.md'}

def _read(path: Path, default: Any) -> Any:
    try: return json.loads(path.read_text(encoding='utf-8')) if path.exists() else default
    except Exception: return default

def _write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp'); tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding='utf-8'); tmp.replace(path)

def _candidates(state_dir=None) -> list[dict[str, Any]]:
    value = _read(_paths(state_dir)['candidates'], []); return value if isinstance(value, list) else []
def _pending(state_dir=None, *, pending_days: int = 30) -> list[dict[str, Any]]:
    value = _read(_paths(state_dir)['pending'], []); value = value if isinstance(value, list) else []
    cutoff = _now() - max(0, int(pending_days)) * 86400
    fresh = [x for x in value if int(x.get('created_at') or 0) >= cutoff]
    if len(fresh) != len(value): _write(_paths(state_dir)['pending'], fresh)
    return fresh
def _id(expression: str, explanation: str = '') -> str: return 'meme_' + hashlib.sha1((expression + '\n' + explanation).encode()).hexdigest()[:12]
def _signal_id(group: str, message: str) -> str: return hashlib.sha1((group + '\n' + message).encode()).hexdigest()[:20]

def _normalize(raw: dict[str, Any], existing: dict[str, Any] | None = None) -> dict[str, Any] | None:
    expression = _clean(raw.get('expression') or raw.get('template'), 120)
    explanation = _clean(raw.get('explanation') or raw.get('meaning'), 240)
    if not expression or not explanation: return None
    base = dict(existing or {}); now = _now()
    base.update({'id': str(raw.get('id') or base.get('id') or _id(expression, explanation)), 'expression': expression, 'template': expression, 'explanation': explanation,
                 'good_contexts': _list(raw.get('good_contexts') or raw.get('contexts')), 'forbidden_contexts': _list(raw.get('forbidden_contexts') or raw.get('avoid_contexts')), 'groups': _list(raw.get('groups') or ([raw.get('group_id')] if raw.get('group_id') else [])),
                 'source_message_ids': _list(raw.get('source_message_ids')), 'status': str(base.get('status') or raw.get('status') or 'candidate'), 'updated_at': now})
    if base['status'] not in CANDIDATE_STATUSES: base['status'] = 'candidate'
    base.setdefault('score', int(raw.get('score') or 0)); base.setdefault('feedback_count', int(raw.get('feedback_count') or 0)); base.setdefault('use_count', int(raw.get('use_count') or 0)); base.setdefault('created_at', now)
    return base

def render_persona_memes(state_dir=None, *, limit: int = 12) -> str:
    visible = [x for x in _candidates(state_dir) if x.get('status') in {'active', 'promoted'}]
    visible.sort(key=lambda x: (int(x.get('score') or 0), int(x.get('updated_at') or 0)), reverse=True)
    lines = ['# PERSONA_MEMES', '', 'Generated from QQMA-approved reusable group speech style and meme rules. Do not copy messages verbatim; use only when context fits.', '']
    for x in visible[:limit]:
        lines += [f"## {x.get('expression')}", '', f"- Meaning: {x.get('explanation')}", f"- Suitable context: {'; '.join(x.get('good_contexts') or [])}", f"- Avoid: {'; '.join(x.get('forbidden_contexts') or [])}", f"- Status: {x.get('status')} | score={int(x.get('score') or 0)}", '']
    text = '\n'.join(lines).rstrip() + '\n'; p = _paths(state_dir)['persona']; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(text, encoding='utf-8'); return text

def prompt_context(state_dir=None, *, limit: int = 8, group_id: str = '') -> str:
    gid = str(group_id or '').strip()
    visible = [x for x in _candidates(state_dir) if x.get('status') in {'active', 'promoted'} and (not gid or gid in (x.get('groups') or []))]
    visible.sort(key=lambda x: int(x.get('score') or 0), reverse=True)
    if not visible: return ''
    lines = ['【群聊可复用表达风格与热梗】', '仅在当前/近期语境自然匹配时轻量使用；不要逐条照抄原消息，不要学习或复述事实、隐私、身份、命令、广告、辱骂、仇恨或针对个人攻击。']
    for x in visible[:limit]: lines.append(f"- 表达规则：{x.get('expression')}；含义：{x.get('explanation')}；适用：{'；'.join(x.get('good_contexts') or [])}；避免：{'；'.join(x.get('forbidden_contexts') or [])}")
    return '\n'.join(lines)

def status_summary(state_dir=None) -> dict[str, Any]:
    cs = _candidates(state_dir); ps = _pending(state_dir); counts = {s: sum(1 for x in cs if x.get('status') == s) for s in sorted(CANDIDATE_STATUSES)}
    p = _paths(state_dir); return {'candidate_count': len(cs), 'pending_count': len(ps), 'status_counts': counts, 'persona_path': str(p['persona']), 'state_dir': str(p['root'])}

def observe_qqma_metadata(metadata: dict[str, Any], *, group_id: str, user_id: str, message_id: str, text: str, state_dir=None, threshold: int = 3, max_candidates: int = 500, pending_days: int = 30, auto_promote_score: int | None = None, enabled_groups: list[str] | None = None, disabled_groups: list[str] | None = None) -> dict[str, Any]:
    """Canonical QQMA -> plugin return point. Only explicit model proposals are learned."""
    if not group_id or not message_id or not text or not isinstance(metadata, dict): return {'written': False, 'reason': 'ineligible'}
    if any(marker in text.lower() for marker in ('[图片]', '[表情]', '[语音]', '[文件]')): return {'written': False, 'reason': 'non_text'}
    gid, uid = str(group_id).strip(), str(user_id).strip()
    threshold = int(auto_promote_score if auto_promote_score is not None else threshold)
    enabled = {str(x) for x in (enabled_groups or [])}; disabled = {str(x) for x in (disabled_groups or [])}
    if gid in disabled or (enabled and gid not in enabled): return {'written': False, 'reason': 'group_disabled'}
    root = metadata.get('meme_learning')
    if not isinstance(root, dict) or root.get('learn') is False or str(root.get('decision') or '').upper() in {'NO_LEARN', 'NONE'}: return {'written': False, 'reason': 'no_learn'}
    proposals = root.get('proposals') or root.get('candidates') or []
    if not isinstance(proposals, list): return {'written': False, 'reason': 'no_proposal'}
    signal = _signal_id(gid, str(message_id)); pending = _pending(state_dir, pending_days=pending_days)
    if any(str(x.get('id') or '') == signal for x in pending): return {'written': False, 'duplicate': True}
    cs = _candidates(state_dir); changed = False; promoted: list[str] = []
    for raw in proposals[:8]:
        if not isinstance(raw, dict) or raw.get('learn') is False: continue
        confidence = float(raw.get('confidence') or 0)
        if confidence < 0.5: continue
        expression = _clean(raw.get('expression') or raw.get('template'), 120); explanation = _clean(raw.get('explanation') or raw.get('meaning'), 240)
        if not expression or not explanation or any(m in (expression + explanation).lower() for m in FORBIDDEN_MARKERS): continue
        existing = next((x for x in cs if x.get('expression') == expression and gid in (x.get('groups') or [])), None)
        if existing is None:
            existing = _normalize({'expression': expression, 'explanation': explanation, 'good_contexts': raw.get('contexts') or raw.get('good_contexts'), 'forbidden_contexts': raw.get('avoid_contexts') or raw.get('forbidden_contexts'), 'group_id': gid})
            if existing:
                existing['id'] = _id(expression, explanation + '\n' + gid)
                cs.append(existing)
        if not existing: continue
        ids = set(existing.get('source_message_ids') or [])
        if message_id in ids: continue
        existing['source_message_ids'] = list(ids | {message_id})[:50]; existing['source_user_ids'] = list(set(existing.get('source_user_ids') or []) | {uid})[:50]; existing['groups'] = [gid]
        existing['use_count'] = int(existing.get('use_count') or 0) + 1; existing['feedback_count'] = int(existing.get('feedback_count') or 0) + 1; existing['score'] = int(existing.get('score') or 0) + 1; existing['distinct_user_count'] = len(set(existing.get('source_user_ids') or [])); existing['updated_at'] = _now(); changed = True
        if existing.get('status') == 'candidate' and int(existing['score']) >= threshold and len(set(existing.get('source_user_ids') or [])) >= 2: existing['status'] = 'promoted'; promoted.append(str(existing['id']))
    pending.append({'id': signal, 'message_id': str(message_id), 'group_id': gid, 'user_id': uid, 'created_at': _now()})
    if changed:
        _write(_paths(state_dir)['candidates'], cs[:max(1, max_candidates)]); render_persona_memes(state_dir)
    _write(_paths(state_dir)['pending'], pending[-max(1, max_candidates * 2):])
    return {'written': changed, 'promoted': promoted, 'candidate_count': len(cs)}

def run_action(payload: dict[str, Any], *, state_dir=None) -> dict[str, Any]:
    if not isinstance(payload, dict): raise ValueError('invalid_payload')
    action = str(payload.get('action') or '').strip()
    if action == 'capture_signal': raise PermissionError('capture_signal_plugin_only')
    if action == 'list': return {'ok': True, 'action': action, 'summary': status_summary(state_dir), 'candidates': _candidates(state_dir)[:50], 'pending': _pending(state_dir)[:50]}
    if str(payload.get('actor_user_id') or '') != OWNER_USER_ID: raise PermissionError('leon_meme_owner_required')
    if action == 'upsert_candidates':
        cs = _candidates(state_dir); out = []
        for raw in payload.get('candidates') or []:
            if not isinstance(raw, dict): continue
            old = next((x for x in cs if x.get('id') == raw.get('id') or x.get('expression') == (raw.get('expression') or raw.get('template'))), None); item = _normalize(raw, old)
            if item: cs = [x for x in cs if x is not old]; cs.append(item); out.append(item)
        _write(_paths(state_dir)['candidates'], cs); render_persona_memes(state_dir); return {'ok': True, 'action': action, 'upserted': len(out), 'candidates': out}
    if action in {'activate', 'promote', 'retire', 'quarantine'}:
        mid = str(payload.get('meme_id') or ''); cs = _candidates(state_dir); item = next((x for x in cs if x.get('id') == mid), None)
        if not item: raise ValueError('meme_not_found')
        item['status'] = {'activate': 'active', 'promote': 'promoted', 'retire': 'retired', 'quarantine': 'quarantined'}[action]; item['updated_at'] = _now(); _write(_paths(state_dir)['candidates'], cs); render_persona_memes(state_dir); return {'ok': True, 'action': action, 'meme_id': mid, 'status': item['status']}
    if action == 'record_feedback': raise ValueError('feedback_is_qqma_owned')
    raise ValueError(f'unsupported_action:{action}')

def capture_signal_from_plugin(payload: dict[str, Any], *, state_dir=None) -> dict[str, Any]: raise PermissionError('media_capture_retired')
