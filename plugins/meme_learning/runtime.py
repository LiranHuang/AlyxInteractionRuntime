from __future__ import annotations

import difflib
import hashlib
import json
import re
import string
import time
import unicodedata
from pathlib import Path
from typing import Any

from alyx_plugin_runtime import load_plugin_manifests
from alyx_interaction_runtime.app.config_service import get_state_root

SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'alyx_interaction_runtime'
DEFAULT_STATE_DIR = get_state_root() / 'plugins' / 'meme_learning'
OWNER_USER_ID = '534612161'
CANDIDATE_STATUSES = {'candidate', 'active', 'promoted', 'retired', 'quarantined'}
SAFE_CLASSIFICATIONS = {'safe', 'benign', 'non_sensitive', 'expression', 'reusable_expression'}
DANGEROUS_CLASSIFICATIONS = {'person_targeted', 'abuse', 'hate', 'privacy', 'advertising', 'command', 'fact', 'identity'}
RISK_FIELDS = DANGEROUS_CLASSIFICATIONS | {'unsafe', 'violence', 'threat', 'self_harm', 'sexual', 'illegal'}


def _canonical_text(value: Any) -> str:
    """Normalize only form; deliberately make no semantic/classifier decision."""
    value = unicodedata.normalize('NFKC', str(value or '')).casefold()
    return ''.join(ch for ch in value if not ch.isspace() and not unicodedata.category(ch).startswith('P') and ch not in string.punctuation)


def _ngram_set(value: str, size: int = 2) -> set[str]:
    return {value[i:i + size] for i in range(max(0, len(value) - size + 1))}


def _source_reuse_rejected(source: str, expression: str) -> bool:
    source_n, expression_n = _canonical_text(source), _canonical_text(expression)
    if not source_n or not expression_n:
        return True
    if source_n == expression_n or source_n in expression_n or expression_n in source_n:
        return True
    # Sequence and character n-gram overlap catch punctuation, case, and small
    # deletion/rewrites without attempting to understand the meme's meaning.
    ratio = difflib.SequenceMatcher(None, source_n, expression_n).ratio()
    grams_a, grams_b = _ngram_set(source_n), _ngram_set(expression_n)
    overlap = len(grams_a & grams_b) / max(1, len(grams_a | grams_b))
    return ratio >= 0.80 or overlap >= 0.80


def _sensitive_structure_reused(source: str, expression: str) -> bool:
    # Preserve no raw text and do not classify semantics: reject retained long
    # numeric/contact/ID structures only.
    source_digits = {x for x in re.findall(r'\d{5,}', str(source or ''))}
    expression_text = str(expression or '')
    if any(digits in expression_text for digits in source_digits):
        return True
    source_contacts = {x for x in re.findall(r'(?<!\d)1\d{10}(?!\d)', str(source or ''))}
    return any(contact in expression_text for contact in source_contacts)


def canonical_safety_verdict(metadata: dict[str, Any]) -> Any:
    """Return the one backend/QQMA safety result used by learning.

    ``safety_classification`` is proposal text and is intentionally excluded.
    """
    if not isinstance(metadata, dict):
        return None
    for key in ('canonical_safety_verdict', 'safety_verdict', 'moderation_verdict', 'canonical_moderation'):
        if key in metadata:
            return metadata[key]
    return None


def _verdict_rejects(verdict: Any) -> bool:
    if verdict is None:
        return True
    values: list[str] = []
    if isinstance(verdict, dict):
        for key in ('decision', 'verdict', 'action', 'classification', 'category', 'risk', 'label'):
            value = verdict.get(key)
            if isinstance(value, (list, tuple, set)):
                values.extend(str(x).strip().casefold() for x in value)
            elif value is not None:
                values.append(str(value).strip().casefold())
        if verdict.get('allowed') is False or verdict.get('safe') is False or verdict.get('is_safe') is False:
            return True
    elif isinstance(verdict, (list, tuple, set)):
        values = [str(x).strip().casefold() for x in verdict]
    else:
        values = [str(verdict).strip().casefold()]
    if any(value in RISK_FIELDS or value in {'deny', 'reject', 'blocked', 'unsafe', 'no_learn', 'disallow'} for value in values):
        return True
    return not any(value in {'allow', 'allowed', 'safe', 'benign', 'clear', 'none', 'ok'} for value in values)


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

def get_config() -> dict[str, Any]:
    """Read the live meme_learning manifest; this is the sole runtime config source."""
    config_path = SERVICE_ROOT / 'config' / 'plugins.yaml'
    manifest = next((item for item in load_plugin_manifests(config_path) if item.name == 'meme_learning'), None)
    raw = dict(manifest.config) if manifest is not None and isinstance(manifest.config, dict) else {}
    scope = raw.get('scope') if isinstance(raw.get('scope'), dict) else {}
    retention = raw.get('retention') if isinstance(raw.get('retention'), dict) else {}
    feedback = raw.get('feedback') if isinstance(raw.get('feedback'), dict) else {}
    return {
        'scope': {'default': str(scope.get('default') or 'enabled'), 'enabled_groups': [str(x) for x in (scope.get('enabled_groups') or [])], 'disabled_groups': [str(x) for x in (scope.get('disabled_groups') or [])]},
        'retention': {'pending_days': int(retention.get('pending_days') or 30), 'max_candidates': int(retention.get('max_candidates') or 500)},
        'feedback': {'auto_promote_score': int(feedback.get('auto_promote_score') or 3)},
    }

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

def prompt_context(state_dir=None, *, limit: int = 8, group_id: str = '', config: dict[str, Any] | None = None) -> str:
    gid = str(group_id or '').strip()
    cfg = config or get_config(); scope = cfg.get('scope') or {}
    enabled = {str(x) for x in (scope.get('enabled_groups') or [])}; disabled = {str(x) for x in (scope.get('disabled_groups') or [])}
    if str(scope.get('default') or 'enabled') != 'enabled' or gid in disabled or (enabled and gid not in enabled): return ''
    visible = [x for x in _candidates(state_dir) if x.get('status') in {'active', 'promoted'} and (not gid or gid in (x.get('groups') or []))]
    visible.sort(key=lambda x: int(x.get('score') or 0), reverse=True)
    if not visible: return ''
    lines = ['【群聊可复用表达风格与热梗】', 'QQMA 仅在可复用的说话方式或热梗出现时提出抽象规则；普通句、攻击、事实、隐私、身份、命令、广告、辱骂或仇恨必须 NO_LEARN。提议必须使用 kind=hot_meme|speech_style、decision=LEARN、expression_rule、usage_context/reason、safety_classification=safe，并且不得保存原文。', '仅在当前/近期语境自然匹配时轻量使用；不要逐条照抄原消息。']
    for x in visible[:limit]: lines.append(f"- 表达规则：{x.get('expression')}；含义：{x.get('explanation')}；适用：{'；'.join(x.get('good_contexts') or [])}；避免：{'；'.join(x.get('forbidden_contexts') or [])}")
    return '\n'.join(lines)

def status_summary(state_dir=None) -> dict[str, Any]:
    cs = _candidates(state_dir); ps = _pending(state_dir); counts = {s: sum(1 for x in cs if x.get('status') == s) for s in sorted(CANDIDATE_STATUSES)}
    p = _paths(state_dir); return {'candidate_count': len(cs), 'pending_count': len(ps), 'status_counts': counts, 'persona_path': str(p['persona']), 'state_dir': str(p['root'])}

def normalize_proposal(value: Any) -> dict[str, Any] | None:
    """Validate the model proposal at its owning plugin boundary."""
    if not isinstance(value, dict):
        return None
    proposals = value.get('proposals', value.get('candidates', []))
    clean: list[dict[str, Any]] = []
    if isinstance(proposals, list):
        for item in proposals[:8]:
            if not isinstance(item, dict):
                continue
            row: dict[str, Any] = {}
            for name in ('kind', 'decision', 'expression_rule', 'usage_context', 'safety_classification'):
                if name in item:
                    row[name] = str(item.get(name) or '').strip()[:500]
            if 'confidence' in item:
                try:
                    row['confidence'] = max(0.0, min(1.0, float(item['confidence'])))
                except (TypeError, ValueError):
                    pass
            for name in ('evidence', 'reason'):
                if name in item and isinstance(item[name], str):
                    row[name] = item[name].strip()[:500]
            ids = item.get('evidence_message_ids')
            if isinstance(ids, list):
                row['evidence_message_ids'] = [str(x).strip()[:80] for x in ids[:8] if re.fullmatch(r'\d{1,20}', str(x).strip())]
            for name in ('avoid_contexts', 'forbidden_contexts'):
                values = item.get(name)
                if isinstance(values, list):
                    unique: list[str] = []
                    for raw in values:
                        text = str(raw or '').strip()[:240]
                        if text and text not in unique:
                            unique.append(text)
                        if len(unique) >= 8:
                            break
                    if unique:
                        row[name] = unique
            if row.get('kind') and row.get('expression_rule'):
                clean.append(row)
    return {'learn': bool(value.get('learn', True)), 'decision': str(value.get('decision') or '')[:24], 'proposals': clean}


def observe_qqma_metadata(metadata: dict[str, Any], *, group_id: str, user_id: str, message_id: str, text: str, state_dir=None, config: dict[str, Any] | None = None, canonical_verdict: Any = None) -> dict[str, Any]:
    """Canonical QQMA -> plugin return point. Only explicit model proposals are learned."""
    if not group_id or not message_id or not text or not isinstance(metadata, dict): return {'written': False, 'reason': 'ineligible'}
    verdict = canonical_verdict if canonical_verdict is not None else canonical_safety_verdict(metadata)
    if _verdict_rejects(verdict): return {'written': False, 'reason': 'safety_verdict_rejected'}
    if metadata.get('moderation_actions'): return {'written': False, 'reason': 'moderation_action_present'}
    if any(marker in text.lower() for marker in ('[图片]', '[表情]', '[语音]', '[文件]')): return {'written': False, 'reason': 'non_text'}
    gid, uid = str(group_id).strip(), str(user_id).strip()
    cfg = config or get_config(); scope = cfg.get('scope') or {}; retention = cfg.get('retention') or {}; feedback = cfg.get('feedback') or {}
    threshold = int(feedback.get('auto_promote_score') or 3); max_candidates = int(retention.get('max_candidates') or 500); pending_days = int(retention.get('pending_days') or 30)
    enabled = {str(x) for x in (scope.get('enabled_groups') or [])}; disabled = {str(x) for x in (scope.get('disabled_groups') or [])}
    if str(scope.get('default') or 'enabled') != 'enabled' or gid in disabled or (enabled and gid not in enabled): return {'written': False, 'reason': 'group_disabled'}
    root = normalize_proposal(metadata.get('meme_learning'))
    if not isinstance(root, dict) or root.get('learn') is False or str(root.get('decision') or '').upper() in {'NO_LEARN', 'NONE'}: return {'written': False, 'reason': 'no_learn'}
    proposals = root.get('proposals') or root.get('candidates') or []
    if not isinstance(proposals, list): return {'written': False, 'reason': 'no_proposal'}
    signal = _signal_id(gid, str(message_id)); pending = _pending(state_dir, pending_days=pending_days)
    if any(str(x.get('id') or '') == signal for x in pending): return {'written': False, 'duplicate': True}
    cs = _candidates(state_dir); changed = False; promoted: list[str] = []
    for raw in proposals[:8]:
        if not isinstance(raw, dict): continue
        if str(raw.get('kind') or '') not in {'hot_meme', 'speech_style'} or str(raw.get('decision') or '').upper() != 'LEARN': continue
        expression = _clean(raw.get('expression_rule'), 120); usage = _clean(raw.get('usage_context') or raw.get('reason'), 240)
        safety = str(raw.get('safety_classification') or '').strip().lower()
        if not expression or not usage or safety not in SAFE_CLASSIFICATIONS or safety in DANGEROUS_CLASSIFICATIONS: continue
        if _source_reuse_rejected(text, expression) or _sensitive_structure_reused(text, expression): continue
        existing = next((x for x in cs if x.get('expression') == expression and gid in (x.get('groups') or [])), None)
        if existing is None:
            existing = _normalize({'expression': expression, 'explanation': usage, 'good_contexts': [usage], 'forbidden_contexts': raw.get('avoid_contexts') or raw.get('forbidden_contexts'), 'group_id': gid})
            if existing:
                existing['id'] = _id(expression, usage + '\n' + gid)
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
