from __future__ import annotations

import contextlib
import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from qq_agent_service.app.config_service import load_runtime_config
from qq_agent_service.app.group_registry import is_feature_enabled
from qq_agent_service.app.napcat_client import get_napcat_client
from qq_agent_service.app.openclaw_persistent_backend import generate_reply_via_persistent_session
from qq_agent_service.skills import wotb_stats

SERVICE_ROOT = Path(__file__).resolve().parents[1]
STATE_DIR = SERVICE_ROOT / 'state/join_request'
PROCESSED_PATH = STATE_DIR / 'processed_requests.json'
PENDING_CARD_PATH = STATE_DIR / 'pending_card_updates.json'
HISTORY_PATH = STATE_DIR / 'join_request_history.jsonl'


def _log(audit, event_type: str, payload: dict[str, Any]) -> None:
    try:
        audit(event_type, payload)
    except Exception:
        pass


def _load_json(path: Path, default: Any) -> Any:
    try:
        if not path.exists():
            return default
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return default


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def _append_history(payload: dict[str, Any]) -> None:
    HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    with HISTORY_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps(payload, ensure_ascii=False) + '\n')


def _cfg() -> dict[str, Any]:
    cfg = load_runtime_config()
    out = (cfg.get('join_request_review') or {}) if isinstance(cfg, dict) else {}
    if not out:
        legacy = (cfg.get('join_request') or {}) if isinstance(cfg, dict) else {}
        out = {
            'enabled': bool(legacy.get('enabled', False)),
            'verify_game_id_with_blitzstars': bool(legacy.get('verify_game_id_with_blitzstars', True)),
            'auto_approve': True,
            'require_game_id': bool(legacy.get('require_game_id', True)),
            'allow_actual_clan_override': True,
        }
    out.setdefault('qqma_assist_enabled', True)
    out.setdefault('core_strict_groups', ['111840729'])
    out.setdefault('qqma_min_confidence_auto_approve', 0.78)
    out.setdefault('qqma_min_confidence_candidate_retry', 0.70)
    out.setdefault('qqma_fail_policy', 'manual_review')
    out.setdefault('allow_qqma_assisted_approve_non_core', True)
    out.setdefault('allow_qqma_only_approve_core', False)
    out.setdefault('require_wotb_verified_core', True)
    out.setdefault('require_division_and_game_id_core', True)
    out.setdefault('non_core_require_wotb_verified_for_auto_approve', False)
    return out


def _enabled(group_id: str) -> bool:
    c = _cfg()
    if not bool(c.get('enabled', False)):
        return False
    gid = str(group_id or '').strip()
    return bool(is_feature_enabled(gid, 'join_request_review') or is_feature_enabled(gid, 'join_request_auto_approve'))


def _join_wotb_identity_cfg() -> tuple[set[str], dict[str, str]]:
    runtime = load_runtime_config()
    cfg = (runtime.get('wotb_identity') or {}) if isinstance(runtime, dict) else {}
    managed = {str(x).strip().upper() for x in list(cfg.get('managed_clan_tags', []) or []) if str(x).strip()}
    mapping: dict[str, str] = {}
    div_map = cfg.get('division_clan_map', {}) if isinstance(cfg.get('division_clan_map'), dict) else {}
    for div, clans in div_map.items():
        for clan in list(clans or []):
            ctag = str(clan or '').strip().upper()
            if ctag:
                mapping[ctag] = str(div or '').strip()
    return managed, mapping


def _normalize_join_text(text: str) -> str:
    raw = str(text or '').replace('\u3000', ' ').strip()
    raw = raw.replace('｜', '|')
    raw = re.sub(r'[\t\r\f\v]+', ' ', raw)
    raw = re.sub(r'\n+', '\n', raw)
    return raw.strip()


def _extract_answer_text(text: str) -> tuple[str, bool]:
    raw = _normalize_join_text(text)
    if not raw:
        return '', False
    matches = re.findall(r'答案\s*[:：]\s*(.+)', raw, flags=re.I)
    if matches:
        return _normalize_join_text(matches[-1]), True
    for line in reversed([str(x).strip() for x in raw.splitlines() if str(x).strip()]):
        m = re.match(r'^答案\s*[:：]\s*(.+)$', line, flags=re.I)
        if m:
            return _normalize_join_text(str(m.group(1) or '')), True
    return raw, False


def _normalize_division_or_clan_hint(token: str) -> str:
    raw = str(token or '').strip()
    if not raw:
        return ''
    compact = raw.upper().replace('_', '-').replace(' ', '')
    compact = compact.replace('—', '-').replace('–', '-')
    if re.fullmatch(r'HHC[ABCKLMV]', compact):
        return f'HHC-{compact[-1]}'
    if re.fullmatch(r'HHV[ABCKLMV]', compact):
        return f'HHV-{compact[-1]}'
    if compact in {'HHC总部', '总部'}:
        return 'HHC总部' if compact == 'HHC总部' else '总部'
    if re.fullmatch(r'[ABCKLMV]团', compact):
        return compact
    if compact in {'HHC', 'HHC-A', 'HHC-B', 'HHC-C', 'HHC-K', 'HHC-L', 'HHC-M', 'HHC-V', 'HCSR'}:
        return compact
    return raw.strip()


def _extract_division_hint(text: str) -> str:
    raw = _normalize_join_text(text)
    if not raw:
        return ''
    m = re.search(r'(HHC总部|总部|[A-Za-z]团|HHC-[A-Za-z0-9]+|HHC[A-Za-z]|HHV[A-Za-z])', raw, flags=re.I)
    if not m:
        return ''
    return _normalize_division_or_clan_hint(str(m.group(1) or ''))


def _is_division_like_candidate(token: str, managed_tags: set[str], tag_to_div: dict[str, str]) -> bool:
    raw = str(token or '').strip()
    if not raw:
        return False
    norm = _normalize_division_or_clan_hint(raw).upper()
    if norm in managed_tags or norm in tag_to_div:
        return True
    return norm in {'HHC总部', '总部', 'A团', 'B团', 'C团', 'K团', 'L团', 'M团', 'V团'}


def parse_join_request_comment(text: str) -> dict[str, Any]:
    raw_comment = _normalize_join_text(text)
    answer_text, has_answer_label = _extract_answer_text(raw_comment)
    managed_tags, tag_to_div = _join_wotb_identity_cfg()
    division_hint = _extract_division_hint(answer_text)
    candidates_raw = wotb_stats.extract_game_id_candidates_from_card(answer_text)
    candidates: list[str] = []
    for cand in candidates_raw:
        value = str(cand or '').strip()
        if not value:
            continue
        if not re.fullmatch(r'[A-Za-z0-9_-]{3,32}', value):
            continue
        if _is_division_like_candidate(value, managed_tags, tag_to_div):
            continue
        if value not in candidates:
            candidates.append(value)
    return {
        'raw_comment': raw_comment,
        'answer_text': answer_text,
        'has_answer_label': has_answer_label,
        'division_hint': division_hint,
        'game_id_candidates': candidates,
        'selected_game_id': str(candidates[0] if candidates else ''),
        'parse_success': bool(division_hint and candidates),
    }


def _parse_comment(text: str) -> tuple[str, list[str]]:
    parsed = parse_join_request_comment(text)
    return str(parsed.get('division_hint') or ''), list(parsed.get('game_id_candidates') or [])


def _division_from_hint_or_clan(hint: str, clan: str, tag_to_div: dict[str, str]) -> str:
    clan_u = _normalize_division_or_clan_hint(str(clan or '')).upper().strip()
    if clan_u in tag_to_div:
        return tag_to_div[clan_u]
    h = _normalize_division_or_clan_hint(str(hint or '')).strip().upper()
    if h in tag_to_div:
        return tag_to_div[h]
    if h in {'V', 'V团', 'HHC-V', 'HHV-V'}:
        return 'V团'
    if h in {'M', 'M团', 'HHC-M', 'HHC', '总部', 'HHC总部'}:
        return 'M团' if h not in {'总部', 'HHC总部'} else 'HHC总部'
    if h in {'A', 'A团', 'HHC-A'}:
        return 'A团'
    if h in {'B', 'B团', 'HHC-B'}:
        return 'B团'
    if h in {'C', 'C团', 'HHC-C'}:
        return 'C团'
    if h in {'K', 'K团', 'HHC-K'}:
        return 'K团'
    if h in {'L', 'L团', 'HHC-L'}:
        return 'L团'
    return ''


def _call_qqma_review(payload: dict[str, Any], *, audit, group_id: str, user_id: str, flag: str) -> dict[str, Any]:
    _log(audit, 'join_request_qqma_review_started', {'group_id': group_id, 'user_id': user_id, 'flag': flag, 'is_core_strict_group': bool(payload.get('is_core_strict_group', False))})
    ask = {
        'task_type': 'join_request_review',
        'content': (
            '你是入群审核辅助器。只输出JSON对象，不要markdown，不要代码块，不要前后缀。\n'
            'schema={suggested_decision:"approve|manual_review|reject",confidence:0..1,parsed:{division_hint:"",game_id:"",likely_standard_division:"",likely_clan_tag:""},risk_flags:[],reason:"",recommended_card:""}\n'
            '审核规则：HHC分团名单=A团/总部/R团/K团/L团/B团/M团/V团/C团/S团/U团。不在名单的是外团。外部群(894271601)：WOTB能搜到ID且来意合理即可approve。主群(111840729)：必须分团+ID都符合。无法验证时manual_review，不要编造game_id。'
        ),
        'current_user_message': '请按schema输出审核建议JSON。payload中join_request_review_payload包含申请信息、解析结果、WOTB查询等上下文。',
        'quoted_context': {'present': False, 'author': '', 'text': ''},
        'current_speaker': {'user_id': 'system', 'group_id': group_id, 'display_name': 'join_request_review', 'card': '', 'nickname': 'join_request_review', 'roles': ['system']},
        'user_profile_context': {'enabled': False, 'user_id': 'system', 'profile_summary': '', 'recent_user_memories': []},
        'memory': {'persona_context': ''},
        'knowledge_context': [],
        'source_facts': [],
        'attachments': [],
        'join_request_review_payload': payload,
        '_ingress_started_at': time.time(),
    }
    try:
        result = generate_reply_via_persistent_session(ask, 45)
        text = str(result.get('reply') or '').strip()
        parsed = json.loads(text)
        if not isinstance(parsed, dict):
            raise ValueError('qqma_not_object')
        _log(audit, 'join_request_qqma_review_success', {
            'group_id': group_id, 'user_id': user_id, 'flag': flag,
            'is_core_strict_group': bool(payload.get('is_core_strict_group', False)),
            'qqma_confidence': float(parsed.get('confidence', 0.0) or 0.0),
            'qqma_decision': str(parsed.get('suggested_decision') or 'manual_review'),
        })
        return parsed
    except json.JSONDecodeError:
        _log(audit, 'join_request_qqma_review_parse_failed', {'group_id': group_id, 'user_id': user_id, 'flag': flag})
        return {}
    except Exception as exc:
        _log(audit, 'join_request_qqma_review_failed', {'group_id': group_id, 'user_id': user_id, 'flag': flag, 'error': str(exc)[:180]})
        return {}


def _selected_clan_tag(selected: dict[str, Any]) -> str:
    browser_clan = (selected.get('browser_profile') or {}).get('clan') if isinstance(selected.get('browser_profile'), dict) else {}
    selected_clan = selected.get('clan') if isinstance(selected.get('clan'), dict) else {}
    return str(
        (browser_clan or {}).get('tag')
        or selected.get('clan_tag')
        or (selected_clan or {}).get('tag')
        or ''
    ).upper().strip()


def _managed_lookup(candidates: list[str], managed_tags: set[str]) -> dict[str, Any]:
    out = {'attempted': False, 'success': False, 'canonical_nickname': '', 'server': '', 'clan_tag': '', 'managed_clan': False, 'error': ''}
    for c in candidates[:6]:
        out['attempted'] = True
        with contextlib.suppress(Exception):
            resolved = wotb_stats.resolve_wotb_player(c, server='asia', force_refresh=False, broad_search=True)
            sel = resolved.get('selected') if isinstance(resolved, dict) else None
            if isinstance(sel, dict):
                clan = _selected_clan_tag(sel)
                canonical = str(sel.get('canonical_nickname') or sel.get('nickname') or c)
                out.update({'success': True, 'canonical_nickname': canonical, 'server': str(sel.get('region') or sel.get('server') or 'asia').lower(), 'clan_tag': clan, 'managed_clan': clan in managed_tags, 'error': ''})
                if clan in managed_tags:
                    return out
    if out['attempted'] and not out['success']:
        out['error'] = 'lookup_failed'
    elif out['attempted'] and out['success'] and not out['managed_clan']:
        out['error'] = 'not_managed_clan'
    return out


def handle_group_add_request(event: dict[str, Any], *, audit) -> dict[str, Any]:
    group_id = str(event.get('group_id') or '')
    user_id = str(event.get('user_id') or '')
    flag = str(event.get('flag') or '')
    comment_source = 'comment' if event.get('comment') else ('answer' if event.get('answer') else ('reason' if event.get('reason') else ('message' if event.get('message') else 'missing')))
    comment = str(event.get('comment') or event.get('answer') or event.get('reason') or event.get('message') or '').strip()
    _log(audit, 'join_request_review_received', {'group_id': group_id, 'user_id': user_id, 'has_flag': bool(flag), 'comment': comment[:120]})
    if not _enabled(group_id):
        _log(audit, 'join_request_review_group_disabled', {'group_id': group_id, 'user_id': user_id})
        return {'accepted': True, 'ignored': True, 'reason': 'join_request_review_disabled'}
    if not flag:
        _log(audit, 'join_request_review_manual_review', {'group_id': group_id, 'user_id': user_id, 'reason': 'missing_flag'})
        return {'accepted': True, 'handled': True, 'status': 'manual_review'}

    processed = _load_json(PROCESSED_PATH, {})
    if isinstance(processed, dict) and flag in processed:
        _log(audit, 'join_request_review_duplicate_skipped', {'group_id': group_id, 'user_id': user_id, 'flag': flag})
        return {'accepted': True, 'handled': True, 'status': 'duplicate'}

    cfg = _cfg()
    core_groups = {str(x).strip() for x in list(cfg.get('core_strict_groups') or []) if str(x).strip()}
    is_core = group_id in core_groups

    _log(audit, 'join_request_review_parse_started', {'group_id': group_id, 'user_id': user_id, 'flag': flag})
    parsed = parse_join_request_comment(comment)
    division_hint = str(parsed.get('division_hint') or '')
    candidates = list(parsed.get('game_id_candidates') or [])
    selected_game_id = str(parsed.get('selected_game_id') or '')
    parse_success = bool(parsed.get('parse_success'))
    _log(audit, 'join_request_review_comment_normalized', {
        'group_id': group_id,
        'user_id': user_id,
        'flag': flag,
        'comment_source': comment_source,
        'has_answer_label': bool(parsed.get('has_answer_label')),
        'answer_text': str(parsed.get('answer_text') or '')[:120],
    })
    _log(audit, 'join_request_review_parse_success', {'group_id': group_id, 'user_id': user_id, 'division_hint': division_hint, 'candidates': candidates[:6]})

    managed_tags, tag_to_div = _join_wotb_identity_cfg()
    verify = bool(cfg.get('verify_game_id_with_blitzstars', True))
    wotb = _managed_lookup(candidates, managed_tags) if verify else {'attempted': False, 'success': False, 'canonical_nickname': '', 'server': '', 'clan_tag': '', 'managed_clan': False, 'error': 'verify_disabled'}

    qqma_payload = {
        'task_type': 'join_request_review',
        'group_id': group_id,
        'is_core_strict_group': is_core,
        'applicant_user_id': user_id,
        'question': '所在分团+游戏昵称',
        'raw_comment': comment[:300],
        'deterministic_parse': {
            'parse_success': parse_success,
            'division_hint': division_hint or None,
            'standard_division': _division_from_hint_or_clan(division_hint, str(wotb.get('clan_tag') or ''), tag_to_div) or None,
            'game_id_candidates': candidates[:6],
            'selected_game_id': selected_game_id or None,
            'parse_reason': 'ok' if parse_success else 'missing_division_or_game_id',
        },
        'wotb_lookup': wotb,
        'policy': {
            'core_strict_groups': sorted(core_groups),
            'managed_clan_tags': sorted(list(managed_tags)),
            'core_requires_division_and_game_id': bool(cfg.get('require_division_and_game_id_core', True)),
            'core_requires_wotb_verified': bool(cfg.get('require_wotb_verified_core', True)),
            'non_core_allows_qqma_assisted_approve': bool(cfg.get('allow_qqma_assisted_approve_non_core', True)),
            'qqma_min_confidence_auto_approve': float(cfg.get('qqma_min_confidence_auto_approve', 0.78) or 0.78),
        },
    }

    qqma_review = {}
    if bool(cfg.get('qqma_assist_enabled', True)):
        qqma_review = _call_qqma_review(qqma_payload, audit=audit, group_id=group_id, user_id=user_id, flag=flag)

    # qqma candidate retry
    if (not wotb.get('success')) and isinstance(qqma_review, dict):
        q_conf = float(qqma_review.get('confidence', 0.0) or 0.0)
        q_gid = str(((qqma_review.get('parsed') or {}) if isinstance(qqma_review.get('parsed'), dict) else {}).get('game_id') or '').strip()
        if q_gid and q_conf >= float(cfg.get('qqma_min_confidence_candidate_retry', 0.70) or 0.70):
            _log(audit, 'join_request_qqma_candidate_retry_started', {'group_id': group_id, 'user_id': user_id, 'flag': flag, 'candidate': q_gid, 'qqma_confidence': q_conf})
            retry = _managed_lookup([q_gid], managed_tags)
            if retry.get('success') and retry.get('managed_clan'):
                wotb = retry
                if q_gid not in candidates:
                    candidates.insert(0, q_gid)
                _log(audit, 'join_request_qqma_candidate_retry_success', {'group_id': group_id, 'user_id': user_id, 'flag': flag, 'candidate': q_gid, 'clan_tag': str(retry.get('clan_tag') or '')})
            else:
                _log(audit, 'join_request_qqma_candidate_retry_failed', {'group_id': group_id, 'user_id': user_id, 'flag': flag, 'candidate': q_gid})

    q_decision = str((qqma_review.get('suggested_decision') if isinstance(qqma_review, dict) else '') or 'manual_review')
    q_conf = float((qqma_review.get('confidence') if isinstance(qqma_review, dict) else 0.0) or 0.0)
    q_risks = set([str(x) for x in list((qqma_review.get('risk_flags') if isinstance(qqma_review, dict) else []) or [])])

    division = _division_from_hint_or_clan(division_hint or str(((qqma_review.get('parsed') or {}) if isinstance(qqma_review, dict) else {}).get('division_hint') or ''), str(wotb.get('clan_tag') or ''), tag_to_div)
    game_id = str(wotb.get('canonical_nickname') or selected_game_id or str(((qqma_review.get('parsed') or {}) if isinstance(qqma_review, dict) else {}).get('game_id') or '')).strip()

    final_decision = 'manual_review'
    final_reason = 'manual_review_default'

    if is_core:
        must_div_game = bool(cfg.get('require_division_and_game_id_core', True))
        must_wotb = bool(cfg.get('require_wotb_verified_core', True))
        disallow_risks = {'missing_game_id', 'ambiguous_game_id', 'not_managed_clan', 'wotb_not_verified', 'suspicious_comment'}
        core_ok = True
        if must_div_game and (not division or not game_id):
            core_ok = False
        if must_wotb and not bool(wotb.get('success')):
            core_ok = False
        if not bool(wotb.get('managed_clan')):
            core_ok = False
        if q_decision != 'approve' or q_conf < float(cfg.get('qqma_min_confidence_auto_approve', 0.78) or 0.78):
            core_ok = False
        if q_risks.intersection(disallow_risks):
            core_ok = False
        if core_ok:
            final_decision = 'auto_approve'
            final_reason = 'core_wotb_verified_high_confidence'
        else:
            final_decision = 'manual_review'
            final_reason = 'manual_review_core_strict'
        _log(audit, 'join_request_final_decision_core_strict', {'group_id': group_id, 'user_id': user_id, 'flag': flag, 'is_core_strict_group': True, 'qqma_confidence': q_conf, 'qqma_decision': q_decision, 'wotb_verified': bool(wotb.get('success')), 'managed_clan': bool(wotb.get('managed_clan')), 'final_decision': final_decision, 'final_reason': final_reason})
    else:
        if bool(wotb.get('success')) and bool(wotb.get('managed_clan')) and q_conf >= 0.70 and 'suspicious_comment' not in q_risks:
            final_decision = 'auto_approve'
            final_reason = 'non_core_wotb_verified'
        elif bool(cfg.get('allow_qqma_assisted_approve_non_core', True)) and q_decision == 'approve' and q_conf >= 0.85 and not q_risks.intersection({'suspicious_comment', 'ambiguous_game_id', 'low_confidence', 'not_managed_clan', 'clan_mismatch'}):
            if bool(cfg.get('non_core_require_wotb_verified_for_auto_approve', False)) and not bool(wotb.get('success')):
                final_decision = 'manual_review'
                final_reason = 'manual_review_non_core_require_wotb'
            else:
                final_decision = 'auto_approve'
                final_reason = 'non_core_qqma_high_confidence'
        else:
            final_decision = 'manual_review'
            final_reason = 'manual_review_non_core'
        _log(audit, 'join_request_final_decision_non_core_assisted', {'group_id': group_id, 'user_id': user_id, 'flag': flag, 'is_core_strict_group': False, 'qqma_confidence': q_conf, 'qqma_decision': q_decision, 'wotb_verified': bool(wotb.get('success')), 'managed_clan': bool(wotb.get('managed_clan')), 'final_decision': final_decision, 'final_reason': final_reason})

    if final_decision != 'auto_approve':
        _log(audit, 'join_request_final_decision_manual_review', {'group_id': group_id, 'user_id': user_id, 'flag': flag, 'is_core_strict_group': is_core, 'qqma_confidence': q_conf, 'qqma_decision': q_decision, 'wotb_verified': bool(wotb.get('success')), 'managed_clan': bool(wotb.get('managed_clan')), 'final_decision': 'manual_review', 'final_reason': final_reason})
        processed = processed if isinstance(processed, dict) else {}
        processed[flag] = {
            'group_id': group_id, 'user_id': user_id, 'status': 'manual_review', 'is_core_strict_group': is_core,
            'qqma_review': {
                'called': bool(cfg.get('qqma_assist_enabled', True)),
                'suggested_decision': q_decision,
                'confidence': q_conf,
                'risk_flags': sorted(list(q_risks)),
                'reason': str((qqma_review.get('reason') if isinstance(qqma_review, dict) else '') or '')[:160],
                'recommended_card': str((qqma_review.get('recommended_card') if isinstance(qqma_review, dict) else '') or '')[:80],
            },
            'final_decision': 'manual_review',
            'final_reason': final_reason,
        }
        _save_json(PROCESSED_PATH, processed)
        _append_history({'event': 'manual_review', 'group_id': group_id, 'user_id': user_id, 'flag': flag, 'final_reason': final_reason})
        return {'accepted': True, 'handled': True, 'status': 'manual_review'}

    _log(audit, 'join_request_review_approve_attempt', {'group_id': group_id, 'user_id': user_id, 'flag': flag, 'division': division, 'game_id': game_id})
    client = get_napcat_client()
    res = client.call_api('/set_group_add_request', {'flag': flag, 'sub_type': 'add', 'approve': True, 'reason': ''}, timeout=12)
    body = res.get('body') if isinstance(res.get('body'), dict) else {}
    _log(audit, 'join_request_review_approve_response', {
        'group_id': group_id,
        'user_id': user_id,
        'flag': flag,
        'http_status': int(res.get('status_code') or 0),
        'retcode': body.get('retcode'),
        'status': body.get('status'),
        'message': str(body.get('message') or '')[:120],
        'wording': str(body.get('wording') or '')[:120],
        'has_data': 'data' in body and body.get('data') not in (None, '', {}, []),
    })
    if not bool(res.get('ok', False)):
        _log(audit, 'join_request_review_approve_failed', {'group_id': group_id, 'user_id': user_id, 'flag': flag, 'status_code': int(res.get('status_code') or 0)})
        processed = processed if isinstance(processed, dict) else {}
        processed[flag] = {'group_id': group_id, 'user_id': user_id, 'status': 'failed', 'final_decision': 'auto_approve', 'final_reason': 'approve_api_failed'}
        _save_json(PROCESSED_PATH, processed)
        return {'accepted': True, 'handled': True, 'status': 'failed'}

    pending = _load_json(PENDING_CARD_PATH, {})
    pending = pending if isinstance(pending, dict) else {}
    key = f'{group_id}:{user_id}'
    pending[key] = {
        'group_id': group_id,
        'user_id': user_id,
        'division': division,
        'game_id': game_id,
        'card': f'{division} {game_id}'.strip(),
        'created_at': datetime.utcnow().isoformat(),
        'expires_at': datetime.utcnow().timestamp() + 86400,
        'flag': flag,
    }
    _save_json(PENDING_CARD_PATH, pending)

    processed = processed if isinstance(processed, dict) else {}
    processed[flag] = {
        'group_id': group_id, 'user_id': user_id, 'division': division, 'game_id': game_id, 'status': 'approved', 'approved_at': datetime.utcnow().isoformat(),
        'qqma_review': {
            'called': bool(cfg.get('qqma_assist_enabled', True)),
            'suggested_decision': q_decision,
            'confidence': q_conf,
            'risk_flags': sorted(list(q_risks)),
            'reason': str((qqma_review.get('reason') if isinstance(qqma_review, dict) else '') or '')[:160],
            'recommended_card': str((qqma_review.get('recommended_card') if isinstance(qqma_review, dict) else '') or '')[:80],
        },
        'final_decision': 'auto_approve',
        'final_reason': final_reason,
        'is_core_strict_group': is_core,
    }
    _save_json(PROCESSED_PATH, processed)
    _append_history({'event': 'approved', 'group_id': group_id, 'user_id': user_id, 'flag': flag, 'division': division, 'game_id': game_id, 'final_reason': final_reason})
    _log(audit, 'join_request_review_approved', {'group_id': group_id, 'user_id': user_id, 'flag': flag})
    _log(audit, 'join_request_review_pending_card_created', {'group_id': group_id, 'user_id': user_id, 'flag': flag, 'card': f'{division} {game_id}'.strip()})
    return {'accepted': True, 'handled': True, 'status': 'approved'}
