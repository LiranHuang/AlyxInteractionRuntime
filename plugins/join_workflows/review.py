from __future__ import annotations

import ast
import asyncio
import contextlib
import json
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from alyx_plugin_sdk import FrameworkBridge
from alyx_interaction_runtime.app.runtime_paths import state_root

from plugins.wotb import runtime as wotb_stats

SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'alyx_interaction_runtime'
STATE_DIR = state_root() / 'join_request'
PROCESSED_PATH = STATE_DIR / 'processed_requests.json'
PENDING_CARD_PATH = STATE_DIR / 'pending_card_updates.json'
HISTORY_PATH = STATE_DIR / 'join_request_history.jsonl'
PROCESSED_CLAIM_LOCK = threading.Lock()
MANUAL_REVIEW_NOTIFY_GROUP_ID = '469117293'
_FRAMEWORK_BRIDGE: FrameworkBridge | None = None


def configure_framework_bridge(bridge: FrameworkBridge | None) -> None:
    """Bind the framework facts and outbound adapter used by review policy."""
    global _FRAMEWORK_BRIDGE
    _FRAMEWORK_BRIDGE = bridge


def _framework_bridge() -> FrameworkBridge:
    if _FRAMEWORK_BRIDGE is None:
        raise RuntimeError('join request review framework bridge is not configured')
    return _FRAMEWORK_BRIDGE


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


def _store_pending_card_update(
    *,
    group_id: str,
    user_id: str,
    division: str,
    game_id: str,
    comment: str,
    parsed: dict[str, Any],
    flag: str,
    status: str,
    audit,
) -> dict[str, Any] | None:
    clean_division = str(division or '').strip()
    clean_game_id = str(game_id or '').strip()
    card = f'{clean_division} {clean_game_id}'.strip()
    if not clean_game_id:
        _log(audit, 'join_request_review_pending_card_skipped', {'group_id': group_id, 'user_id': user_id, 'flag': flag, 'reason': 'missing_game_id', 'status': status})
        return None
    pending = _load_json(PENDING_CARD_PATH, {})
    pending = pending if isinstance(pending, dict) else {}
    key = f'{group_id}:{user_id}'
    item = {
        'group_id': group_id,
        'user_id': user_id,
        'division': clean_division,
        'game_id': clean_game_id,
        'card': card,
        'raw_comment': comment[:300],
        'answer_text': str(parsed.get('answer_text') or '')[:300],
        'created_at': datetime.utcnow().isoformat(),
        'expires_at': datetime.utcnow().timestamp() + 86400,
        'flag': flag,
        'status': status,
    }
    pending[key] = item
    _save_json(PENDING_CARD_PATH, pending)
    _log(audit, 'join_request_review_pending_card_created', {'group_id': group_id, 'user_id': user_id, 'flag': flag, 'card': card, 'status': status})
    return item


def _append_history(payload: dict[str, Any]) -> None:
    HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    with HISTORY_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps(payload, ensure_ascii=False) + '\n')


def processed_status(flag: str) -> str:
    """Return the canonical recorded status for a join-request flag."""
    with PROCESSED_CLAIM_LOCK:
        processed = _load_json(PROCESSED_PATH, {})
        item = processed.get(str(flag or '').strip()) if isinstance(processed, dict) else None
        return str(item.get('status') or '').strip() if isinstance(item, dict) else ''


def cleanup_state(now_ts: float | None = None) -> dict[str, int]:
    """Apply the single compatible retention policy for join workflow state."""
    now = float(now_ts if now_ts is not None else time.time())
    removed_processed = 0
    removed_pending = 0
    with PROCESSED_CLAIM_LOCK:
        processed = _load_json(PROCESSED_PATH, {})
        if isinstance(processed, dict):
            for key, item in list(processed.items()):
                value = item if isinstance(item, dict) else {}
                timestamp = str(value.get('approved_at') or value.get('at') or '')
                try:
                    recorded_at = datetime.fromisoformat(timestamp).timestamp()
                except Exception:
                    recorded_at = now
                if now - recorded_at > 30 * 86400:
                    processed.pop(key, None)
                    removed_processed += 1
            _save_json(PROCESSED_PATH, processed)

        pending = _load_json(PENDING_CARD_PATH, {})
        if isinstance(pending, dict):
            for key, item in list(pending.items()):
                value = item if isinstance(item, dict) else {}
                expires_at = value.get('expires_at')
                if expires_at is not None:
                    try:
                        if now > float(expires_at):
                            pending.pop(key, None)
                            removed_pending += 1
                            continue
                    except Exception:
                        pending.pop(key, None)
                        removed_pending += 1
                        continue
                timestamp = str(value.get('created_at') or '')
                try:
                    recorded_at = datetime.fromisoformat(timestamp).timestamp()
                except Exception:
                    recorded_at = now
                if now - recorded_at > 86400:
                    pending.pop(key, None)
                    removed_pending += 1
            _save_json(PENDING_CARD_PATH, pending)
    return {'removed_processed': removed_processed, 'removed_pending': removed_pending}


def operator_command(command: str) -> dict[str, Any] | None:
    """Render operator-facing join-review state from the canonical protocol."""
    text = str(command or '').strip()
    if text not in {'查看加群审核记录', '查看待设置名片', '清理过期加群记录'}:
        return None
    if text == '清理过期加群记录':
        result = cleanup_state()
        return {
            'handled': True,
            'reply': f"已清理过期记录：processed {result['removed_processed']} 条，pending {result['removed_pending']} 条。",
        }
    with PROCESSED_CLAIM_LOCK:
        processed = _load_json(PROCESSED_PATH, {})
        pending = _load_json(PENDING_CARD_PATH, {})
    processed = processed if isinstance(processed, dict) else {}
    pending = pending if isinstance(pending, dict) else {}
    if text == '查看待设置名片':
        rows = list(pending.values())[:10]
        if not rows:
            return {'handled': True, 'reply': '当前没有待设置名片记录喵。'}
        lines = ['待设置名片（最多10条）：']
        for row in rows:
            item = row if isinstance(row, dict) else {}
            lines.append(f"- 群{item.get('group_id', '')} 用户{item.get('user_id', '')}: {item.get('division', '')} {item.get('game_id', '')}")
        return {'handled': True, 'reply': '\n'.join(lines)}
    approved = manual = failed = 0
    for value in processed.values():
        status = str((value or {}).get('status') or '') if isinstance(value, dict) else ''
        if status == 'approved':
            approved += 1
        elif status == 'manual_review':
            manual += 1
        elif status == 'failed':
            failed += 1
    return {
        'handled': True,
        'reply': (
            '加群审核统计：\n'
            f'- 自动通过：{approved}\n'
            f'- 人工审核：{manual}\n'
            f'- 自动处理失败：{failed}\n'
            f'- 待设置名片：{len(pending)}'
        ),
    }


def _cfg() -> dict[str, Any]:
    cfg = _framework_bridge().runtime_config()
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
    out.setdefault('qqma_min_confidence_auto_reject', 0.85)
    out.setdefault('qqma_min_confidence_auto_reject_non_core', 0.80)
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
    framework = _framework_bridge()
    return bool(framework.feature_enabled(gid, 'join_request_review') or framework.feature_enabled(gid, 'join_request_auto_approve'))


def _join_wotb_identity_cfg() -> tuple[set[str], dict[str, str]]:
    runtime = _framework_bridge().runtime_config()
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
    if re.fullmatch(r'HHC[A-Z]', compact):
        return f'HHC-{compact[-1]}'
    if re.fullmatch(r'HHV[A-Z]', compact):
        return f'HHV-{compact[-1]}'
    if compact in {'HHC总部', '总部'}:
        return 'HHC总部' if compact == 'HHC总部' else '总部'
    if re.fullmatch(r'[A-Z]团', compact):
        return compact
    if compact == 'HCSR' or re.fullmatch(r'HHC-[A-Z0-9]+', compact):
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
    division_names = {str(value or '').strip().upper() for value in tag_to_div.values() if str(value or '').strip()}
    return norm in division_names or norm in {'HHC总部', '总部'}


def _extract_game_id_candidates_from_join_answer(answer_text: str) -> list[str]:
    text = _normalize_join_text(answer_text)
    slash_candidates: list[str] = []
    # Applicants often write "游戏昵称/QQ号 原因".  The game nickname is the token
    # immediately before the slash; the numeric token after it is the QQ/account note.
    for m in re.finditer(r'(?<![A-Za-z0-9_.-])([A-Za-z0-9_][A-Za-z0-9_.-]{2,31})\s*/\s*\d{5,12}(?![A-Za-z0-9_.-])', text):
        slash_candidates.append(str(m.group(1) or '').strip())
    return slash_candidates + list(wotb_stats.extract_game_id_candidates_from_card(text) or [])


def parse_join_request_comment(text: str) -> dict[str, Any]:
    raw_comment = _normalize_join_text(text)
    answer_text, has_answer_label = _extract_answer_text(raw_comment)
    managed_tags, tag_to_div = _join_wotb_identity_cfg()
    division_hint = _extract_division_hint(answer_text)
    candidates_raw = _extract_game_id_candidates_from_join_answer(answer_text)
    candidates: list[str] = []
    for cand in candidates_raw:
        value = str(cand or '').strip()
        if not value:
            continue
        if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]{2,31}', value):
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


def _parse_qqma_review(text: str) -> dict[str, Any]:
    raw = str(text or '').strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        try:
            parsed = ast.literal_eval(raw)
        except (SyntaxError, ValueError):
            return {}
    return dict(parsed) if isinstance(parsed, dict) else {}


def _submit_qqma_review(
    payload: dict[str, Any],
    *,
    completion: dict[str, Any],
    audit,
    framework: FrameworkBridge | None,
    group_id: str,
    user_id: str,
    flag: str,
) -> dict[str, Any]:
    _log(audit, 'join_request_qqma_review_started', {'group_id': group_id, 'user_id': user_id, 'flag': flag, 'is_core_strict_group': bool(payload.get('is_core_strict_group', False))})
    ask = {
        'task_type': 'join_request_review',
        'content': (
            '你是入群审核辅助器。只输出JSON对象，不要markdown，不要代码块，不要前后缀。\n'
            'schema={suggested_decision:"approve|manual_review|reject",confidence:0..1,parsed:{division_hint:"",game_id:"",likely_standard_division:"",likely_clan_tag:""},risk_flags:[],reason:"",recommended_card:""}\n'
            '审核规则：HHC分团名单=A团/总部/R团/K团/L团/B团/M团/V团/C团/S团/U团。不在名单的是外团。外部群(894271601)：WOTB能搜到ID且来意合理即可approve；未提供游戏昵称且理由为被主群移除/不符合主群要求等异常来意时可reject，并在reason里写给申请人的拒绝原因；已提供游戏昵称但仍有这类异常来意时应manual_review，不要只因无分团或非管理军团拒绝外部群申请。主群(111840729)：必须分团+ID都符合；已解析游戏ID但WOTB显示无军团/非受管理军团，或该WOTB账号已绑定到其他QQ时可reject，并在reason里写给申请人的拒绝原因；临时查询失败且无法判断时manual_review；不要编造game_id。'
        ),
        'current_user_message': '请按schema输出审核建议JSON。payload中join_request_review_payload包含申请信息、解析结果、WOTB查询等上下文。',
        'quoted_context': {'present': False, 'author': '', 'text': ''},
        'current_speaker': {'user_id': 'system', 'group_id': group_id, 'display_name': 'join_request_review', 'card': '', 'nickname': 'join_request_review', 'roles': ['system']},
        'group': {'group_id': group_id},
        'user': {'user_id': user_id},
        'user_profile_context': {'enabled': False, 'user_id': 'system', 'profile_summary': '', 'recent_user_memories': []},
        'knowledge_context': [],
        'source_facts': [],
        'attachments': [],
        'join_request_review_payload': payload,
        'plugin_completion': completion,
        '_ingress_started_at': time.time(),
    }
    if framework is None:
        _log(audit, 'join_request_qqma_review_failed', {'group_id': group_id, 'user_id': user_id, 'flag': flag, 'error': 'framework_bridge_unavailable'})
        return {}
    try:
        result = framework.submit_air_model_task(
            ask,
            scene='group',
            user_id=user_id,
            group_id=group_id,
            message_id=flag,
            session_id=f'business:join_request_review:{group_id}',
        )
        _log(audit, 'join_request_qqma_review_queued', {
            'group_id': group_id,
            'user_id': user_id,
            'flag': flag,
            'task_id': str(result.get('task_id') or ''),
            'session_id': str(result.get('session_id') or ''),
        })
        return dict(result)
    except Exception as exc:
        _log(audit, 'join_request_qqma_review_failed', {'group_id': group_id, 'user_id': user_id, 'flag': flag, 'error': str(exc)[:180]})
        return {}


def _qqma_manual_review_notice_required(qqma_review: dict[str, Any], *, final_reason: str = '') -> bool:
    if not isinstance(qqma_review, dict) or 'suggested_decision' not in qqma_review:
        return True
    return str(qqma_review.get('suggested_decision') or '').strip() == 'manual_review'


def _manual_review_notice_text(*, group_id: str, user_id: str, flag: str, comment: str, parsed: dict[str, Any], wotb: dict[str, Any], qqma_review: dict[str, Any], final_reason: str) -> str:
    q_parsed = qqma_review.get('parsed') if isinstance(qqma_review.get('parsed'), dict) else {}
    q_risks = [str(x).strip() for x in (qqma_review.get('risk_flags') if isinstance(qqma_review.get('risk_flags'), list) else []) if str(x).strip()]
    parsed_division = str(parsed.get('division_hint') or q_parsed.get('division_hint') or '').strip()
    parsed_game_id = str(parsed.get('selected_game_id') or q_parsed.get('game_id') or '').strip()
    reason = str(qqma_review.get('reason') or '').strip()
    card = str(qqma_review.get('recommended_card') or '').strip()
    answer, _ = _extract_answer_text(comment)
    gaps: list[str] = []
    if not parsed_game_id:
        gaps.append('游戏ID未识别')
    if not parsed_division:
        gaps.append('分团未识别')
    review_items = [item for item in q_risks[:5] if 'wotb' not in item.lower() and '验证' not in item and '未确认' not in item]
    review_items.extend(gap for gap in gaps if gap not in review_items)
    raw_reason = reason or final_reason or '需要人工核对申请信息。'
    lines = [
        '入群审核：需要人工确认',
        f'申请：群 {group_id} / QQ {user_id} / flag {flag}',
        f'回答：{answer[:120] or "无"}',
        f'理由：{raw_reason}',
    ]
    if parsed_game_id or parsed_division:
        lines.insert(3, f'识别：{parsed_division or "分团未识别"} / {parsed_game_id or "游戏ID未识别"}')
    if review_items:
        insert_at = 4 if parsed_game_id or parsed_division else 3
        lines.insert(insert_at, f'核对项：{"、".join(review_items)}')
    if card:
        lines.append(f'建议名片：{card}')
    return '\n'.join(lines)


def _notify_qqma_manual_review(*, audit, framework: FrameworkBridge | None, group_id: str, user_id: str, flag: str, comment: str, parsed: dict[str, Any], wotb: dict[str, Any], qqma_review: dict[str, Any], final_reason: str) -> dict[str, Any]:
    if not _qqma_manual_review_notice_required(qqma_review, final_reason=final_reason):
        return {'sent': False, 'reason': 'qqma_decision_not_manual_review'}
    text = _manual_review_notice_text(
        group_id=group_id,
        user_id=user_id,
        flag=flag,
        comment=comment,
        parsed=parsed,
        wotb=wotb,
        qqma_review=qqma_review,
        final_reason=final_reason,
    )
    if framework is None:
        _log(audit, 'join_request_qqma_manual_review_notice_failed', {'group_id': group_id, 'user_id': user_id, 'flag': flag, 'reason': 'framework_bridge_unavailable'})
        return {'sent': False, 'reason': 'framework_bridge_unavailable'}
    try:
        sent = framework.send_group_reply(
            MANUAL_REVIEW_NOTIFY_GROUP_ID,
            text,
            source='join_request_qqma_manual_review',
            context={'source_group_id': group_id, 'join_user_id': user_id, 'flag': flag, 'final_reason': final_reason},
            dedupe_ttl_seconds=6 * 60 * 60,
        )
    except Exception as exc:
        _log(audit, 'join_request_qqma_manual_review_notice_failed', {'group_id': group_id, 'user_id': user_id, 'flag': flag, 'reason': 'group_reply_unavailable', 'error': str(exc)[:180]})
        return {'sent': False, 'reason': 'group_reply_unavailable'}
    result = {'sent': bool(sent.get('success')), 'group_id': MANUAL_REVIEW_NOTIFY_GROUP_ID, 'send_result': sent}
    _log(audit, 'join_request_qqma_manual_review_notice_sent', {'group_id': group_id, 'user_id': user_id, 'flag': flag, 'notify_group_id': MANUAL_REVIEW_NOTIFY_GROUP_ID, 'sent': bool(result.get('sent')), 'final_reason': final_reason})
    return result


def _selected_clan_tag(selected: dict[str, Any]) -> str:
    # Admission review must use the same trusted clan authority as WOTB display:
    # rendered page only. API/search clan_tag and selected.clan are intentionally
    # ignored because they can lag after clan changes.
    rendered = wotb_stats.wotb_resolver.rendered_clan_from_profile(selected.get('browser_profile') if isinstance(selected.get('browser_profile'), dict) else None)
    return str(rendered.get('tag') or '').upper().strip()


def _inside_running_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


def _fetch_player_profile_with_browser_from_safe_thread(url: str, nickname: str, server: str, *, audit=None) -> dict[str, Any] | None:
    if not _inside_running_event_loop():
        return wotb_stats._fetch_player_profile_with_browser(url, nickname, server)

    result: dict[str, Any] = {}

    def _target() -> None:
        try:
            result['profile'] = wotb_stats._fetch_player_profile_with_browser(url, nickname, server)
        except BaseException as exc:
            result['exception'] = exc

    _log(audit, 'join_request_rendered_profile_thread_offload_started', {'server': server, 'nickname': nickname, 'url': url[:220]})
    thread = threading.Thread(target=_target, name='join-request-rendered-profile-fetch', daemon=True)
    thread.start()
    thread.join()
    if isinstance(result.get('exception'), BaseException):
        raise result['exception']
    profile = result.get('profile')
    return profile if isinstance(profile, dict) else None


def _rendered_profile_for_selected(selected: dict[str, Any], query: str, *, audit=None) -> dict[str, Any] | None:
    if isinstance(selected.get('browser_profile'), dict):
        selected['_rendered_profile_attempted'] = False
        selected['_rendered_profile_source'] = 'resolver_selected_browser_profile'
        return selected.get('browser_profile')
    nickname = str(selected.get('canonical_nickname') or selected.get('nickname') or query or '').strip()
    server = str(selected.get('region') or selected.get('server') or 'asia').strip().lower() or 'asia'
    if not nickname:
        selected['_rendered_profile_attempted'] = False
        selected['_rendered_profile_error'] = 'missing_nickname'
        return None
    selected['_rendered_profile_attempted'] = True
    selected['_rendered_profile_source'] = 'join_review_browser_fetch'
    selected['_rendered_profile_query'] = nickname
    try:
        url = f'https://www.blitzstars.com/player/{server}/{quote(nickname)}'
        profile = _fetch_player_profile_with_browser_from_safe_thread(url, nickname, server, audit=audit)
        if isinstance(profile, dict):
            selected['browser_profile'] = profile
            return profile
        selected['_rendered_profile_error'] = 'browser_profile_empty'
    except Exception as exc:
        selected['_rendered_profile_error'] = f'{exc.__class__.__name__}: {str(exc)[:120]}'
    return None


def _managed_lookup(candidates: list[str], managed_tags: set[str], *, require_rendered_clan: bool = False, audit=None) -> dict[str, Any]:
    out = {'attempted': False, 'success': False, 'canonical_nickname': '', 'server': '', 'account_id': '', 'clan_tag': '', 'managed_clan': False, 'error': '', 'clan_source': '', 'rendered_clan_required': bool(require_rendered_clan), 'rendered_profile_attempted': False, 'rendered_profile_source': '', 'rendered_profile_error': ''}
    for c in candidates[:6]:
        out['attempted'] = True
        with contextlib.suppress(Exception):
            resolved = wotb_stats.resolve_wotb_player(c, server='asia', force_refresh=False, broad_search=True)
            sel = resolved.get('selected') if isinstance(resolved, dict) else None
            if isinstance(sel, dict):
                if require_rendered_clan:
                    _rendered_profile_for_selected(sel, c, audit=audit)
                clan = _selected_clan_tag(sel)
                canonical = str(sel.get('canonical_nickname') or sel.get('nickname') or c)
                clan_source = 'browser_rendered_profile' if clan else 'player_resolved_clan_unconfirmed'
                out.update({
                    'canonical_nickname': canonical,
                    'server': str(sel.get('region') or sel.get('server') or 'asia').lower(),
                    'account_id': str(sel.get('account_id') or sel.get('_id') or sel.get('player_id') or ''),
                    'clan_tag': clan,
                    'managed_clan': clan in managed_tags,
                    'clan_source': clan_source,
                    'rendered_profile_attempted': bool(sel.get('_rendered_profile_attempted')),
                    'rendered_profile_source': str(sel.get('_rendered_profile_source') or ''),
                    'rendered_profile_error': str(sel.get('_rendered_profile_error') or ''),
                })
                if require_rendered_clan and not clan:
                    out.update({'success': False, 'error': 'rendered_clan_unconfirmed_or_not_managed'})
                    continue
                out.update({'success': True, 'error': ''})
                if clan in managed_tags:
                    return out
    if out['attempted'] and not out['success'] and not out.get('error'):
        out['error'] = 'lookup_failed'
    elif out['attempted'] and out['success'] and not out['managed_clan']:
        out['error'] = 'rendered_clan_unconfirmed_or_not_managed' if require_rendered_clan else 'not_managed_clan'
    return out


def _normalize_wotb_identity(value: Any) -> str:
    return re.sub(r'\s+', '', str(value or '')).strip().lower()


def _bound_wotb_duplicate(*, applicant_user_id: str, game_id: str, wotb: dict[str, Any]) -> dict[str, Any]:
    if not str(game_id or '').strip():
        return {'found': False}
    account_ids = {
        str(v).strip()
        for v in (wotb.get('account_id'), wotb.get('player_id'), wotb.get('_id'))
        if str(v or '').strip()
    }
    nickname = _normalize_wotb_identity(wotb.get('canonical_nickname') or game_id)
    server = str(wotb.get('server') or wotb.get('region') or 'asia').strip().lower() or 'asia'
    if not account_ids and not nickname:
        return {'found': False}
    try:
        bindings = wotb_stats._load_bindings()
    except Exception:
        return {'found': False, 'error': 'binding_load_failed'}
    bucket = bindings.get(getattr(wotb_stats, 'GLOBAL_BINDINGS_KEY', 'global'), {}) if isinstance(bindings, dict) else {}
    if not isinstance(bucket, dict):
        return {'found': False}
    applicant = str(applicant_user_id or '').strip()
    for bound_user_id, raw in bucket.items():
        if str(bound_user_id or '').strip() == applicant:
            continue
        if not isinstance(raw, dict):
            continue
        bound_ids = {
            str(v).strip()
            for v in (raw.get('account_id'), raw.get('player_id'), raw.get('_id'))
            if str(v or '').strip()
        }
        bound_server = str(raw.get('region') or raw.get('server') or 'asia').strip().lower() or 'asia'
        bound_nickname = _normalize_wotb_identity(raw.get('nickname') or raw.get('canonical_nickname'))
        if (account_ids and account_ids.intersection(bound_ids)) or (not account_ids and nickname and nickname == bound_nickname and server == bound_server):
            return {
                'found': True,
                'bound_user_id': str(bound_user_id or '').strip(),
                'bound_display_name': str(raw.get('qq_display_name') or '').strip(),
                'nickname': str(raw.get('nickname') or wotb.get('canonical_nickname') or game_id).strip(),
                'server': bound_server,
                'account_id': next(iter(account_ids.intersection(bound_ids) or bound_ids or account_ids), ''),
            }
    return {'found': False}


def _core_bound_duplicate_reject_reason(*, is_core: bool, duplicate: dict[str, Any]) -> str:
    if not is_core or not bool(duplicate.get('found')):
        return ''
    nickname = str(duplicate.get('nickname') or '该游戏ID').strip()
    bound_user_id = str(duplicate.get('bound_user_id') or '').strip()
    if bound_user_id:
        return f'主群申请游戏ID需与申请人本人一致；{nickname} 已绑定到 QQ {bound_user_id}，请使用本人账号申请，或先联系管理员处理换绑。'
    return f'主群申请游戏ID需与申请人本人一致；{nickname} 已存在绑定记录，请使用本人账号申请，或先联系管理员处理换绑。'


def _core_unmanaged_clan_reject_reason(*, is_core: bool, division: str, game_id: str, wotb: dict[str, Any]) -> str:
    if not is_core or not division or not game_id:
        return ''
    if not bool(wotb.get('attempted')) or bool(wotb.get('managed_clan')):
        return ''
    if not str(wotb.get('canonical_nickname') or game_id).strip():
        return ''
    error = str(wotb.get('error') or '')
    if error not in {'rendered_clan_unconfirmed_or_not_managed', 'not_managed_clan'}:
        return ''
    nickname = str(wotb.get('canonical_nickname') or game_id).strip()
    clan = str(wotb.get('clan_tag') or '').strip()
    if clan:
        return f'主群要求游戏ID在受管理军团内；{nickname} 当前军团为 {clan}，不在受管理军团名单中，请加入对应分团后再申请。'
    return f'主群要求游戏ID在受管理军团内；{nickname} 当前未验证到军团，请先加入对应分团后再申请。'


def complete_join_request_review(
    completion: dict[str, Any],
    model_reply: str,
    *,
    audit,
    framework: FrameworkBridge | None,
) -> dict[str, Any]:
    """Resume a durable join review after an AIR MCP client returns the model result."""
    group_id = str(completion.get('group_id') or '')
    user_id = str(completion.get('user_id') or '')
    flag = str(completion.get('flag') or '')
    comment = str(completion.get('comment') or '')
    parsed = dict(completion.get('parsed') or {}) if isinstance(completion.get('parsed'), dict) else {}
    wotb = dict(completion.get('wotb') or {}) if isinstance(completion.get('wotb'), dict) else {}
    candidates = [str(item) for item in (completion.get('candidates') or []) if str(item).strip()]
    is_core = completion.get('is_core_strict_group') is True
    if not group_id or not user_id or not flag:
        return {'accepted': True, 'handled': True, 'status': 'invalid_completion'}

    with PROCESSED_CLAIM_LOCK:
        processed = _load_json(PROCESSED_PATH, {})
        processed = processed if isinstance(processed, dict) else {}
        existing = processed.get(flag) if isinstance(processed.get(flag), dict) else {}
        existing_status = str(existing.get('status') or '')
        if existing_status in {'approved', 'rejected', 'manual_review', 'failed'}:
            _log(audit, 'join_request_qqma_review_completion_duplicate', {
                'group_id': group_id, 'user_id': user_id, 'flag': flag, 'status': existing_status,
            })
            return {'accepted': True, 'handled': True, 'status': existing_status, 'duplicate': True}

    cfg = _cfg()
    managed_tags, tag_to_div = _join_wotb_identity_cfg()
    division_hint = str(parsed.get('division_hint') or '')
    selected_game_id = str(parsed.get('selected_game_id') or '')
    qqma_review = _parse_qqma_review(model_reply)
    if qqma_review:
        _log(audit, 'join_request_qqma_review_success', {
            'group_id': group_id, 'user_id': user_id, 'flag': flag,
            'is_core_strict_group': is_core,
            'qqma_confidence': float(qqma_review.get('confidence', 0.0) or 0.0),
            'qqma_decision': str(qqma_review.get('suggested_decision') or 'manual_review'),
        })
    else:
        _log(audit, 'join_request_qqma_review_parse_failed', {'group_id': group_id, 'user_id': user_id, 'flag': flag})

    if not wotb.get('success'):
        q_conf = float(qqma_review.get('confidence', 0.0) or 0.0)
        q_parsed = qqma_review.get('parsed') if isinstance(qqma_review.get('parsed'), dict) else {}
        q_gid = str(q_parsed.get('game_id') or '').strip()
        if q_gid and q_conf >= float(cfg.get('qqma_min_confidence_candidate_retry', 0.70) or 0.70):
            _log(audit, 'join_request_qqma_candidate_retry_started', {'group_id': group_id, 'user_id': user_id, 'flag': flag, 'candidate': q_gid, 'qqma_confidence': q_conf})
            retry = _managed_lookup([q_gid], managed_tags, require_rendered_clan=True, audit=audit)
            if retry.get('success') and retry.get('managed_clan'):
                wotb = retry
                if q_gid not in candidates:
                    candidates.insert(0, q_gid)
                _log(audit, 'join_request_qqma_candidate_retry_success', {'group_id': group_id, 'user_id': user_id, 'flag': flag, 'candidate': q_gid, 'clan_tag': str(retry.get('clan_tag') or '')})
            else:
                _log(audit, 'join_request_qqma_candidate_retry_failed', {'group_id': group_id, 'user_id': user_id, 'flag': flag, 'candidate': q_gid})

    q_raw_decision = str(qqma_review.get('suggested_decision') or '').strip()
    q_decision = q_raw_decision if q_raw_decision in {'approve', 'manual_review', 'reject'} else 'manual_review'
    qqma_has_decision = q_raw_decision in {'approve', 'manual_review', 'reject'}
    q_conf = float(qqma_review.get('confidence', 0.0) or 0.0)
    q_risks = {str(item) for item in list(qqma_review.get('risk_flags') or [])}
    approve_threshold = float(cfg.get('qqma_min_confidence_auto_approve', 0.78) or 0.78)
    reject_threshold = float(
        cfg.get('qqma_min_confidence_auto_reject', 0.85) if is_core
        else cfg.get('qqma_min_confidence_auto_reject_non_core', 0.80)
    )
    q_parsed = qqma_review.get('parsed') if isinstance(qqma_review.get('parsed'), dict) else {}
    division = _division_from_hint_or_clan(
        division_hint or str(q_parsed.get('division_hint') or ''),
        str(wotb.get('clan_tag') or ''),
        tag_to_div,
    )
    game_id = str(wotb.get('canonical_nickname') or selected_game_id or q_parsed.get('game_id') or '').strip()
    bound_duplicate = _bound_wotb_duplicate(applicant_user_id=user_id, game_id=game_id, wotb=wotb)
    core_bound_duplicate_reject_reason = _core_bound_duplicate_reject_reason(is_core=is_core, duplicate=bound_duplicate)
    core_unmanaged_reject_reason = _core_unmanaged_clan_reject_reason(is_core=is_core, division=division, game_id=game_id, wotb=wotb)

    final_decision = 'manual_review'
    final_reason = 'manual_review_default'
    if q_decision == 'approve' and q_conf >= approve_threshold:
        final_decision = 'auto_approve'
        final_reason = 'qqma_high_confidence_approve'
    elif q_decision == 'reject' and q_conf >= reject_threshold:
        final_decision = 'auto_reject'
        final_reason = 'qqma_high_confidence_reject'
    elif not qqma_has_decision:
        final_reason = 'qqma_decision_unavailable'
    elif q_decision == 'manual_review':
        final_reason = 'qqma_manual_review'
    else:
        final_reason = f'qqma_low_confidence_{q_decision}'
    _log(audit, 'join_request_final_decision_qqma_controlled', {
        'group_id': group_id, 'user_id': user_id, 'flag': flag, 'is_core_strict_group': is_core,
        'qqma_confidence': q_conf, 'qqma_decision': q_decision,
        'wotb_verified': bool(wotb.get('success')), 'managed_clan': bool(wotb.get('managed_clan')),
        'local_duplicate_detected': bool(core_bound_duplicate_reject_reason),
        'local_unmanaged_detected': bool(core_unmanaged_reject_reason),
        'final_decision': final_decision, 'final_reason': final_reason,
    })

    qqma_conclusion = {
        'called': bool(cfg.get('qqma_assist_enabled', True)),
        'suggested_decision': q_decision,
        'confidence': q_conf,
        'risk_flags': sorted(q_risks),
        'reason': str(qqma_review.get('reason') or '')[:160],
        'recommended_card': str(qqma_review.get('recommended_card') or '')[:80],
    }
    if final_decision == 'auto_reject':
        reason = str(qqma_review.get('reason') or '').strip()[:180] or '申请信息不符合入群要求'
        _log(audit, 'join_request_review_reject_attempt', {'group_id': group_id, 'user_id': user_id, 'flag': flag, 'reason': reason[:120]})
        res = _review_join_request_api(group_id=group_id, user_id=user_id, request_id=flag, approve=False, reason=reason)
        body = res.get('body') if isinstance(res.get('body'), dict) else {}
        _log(audit, 'join_request_review_reject_response', {
            'group_id': group_id, 'user_id': user_id, 'flag': flag,
            'http_status': int(res.get('status_code') or 0), 'retcode': body.get('retcode'),
            'status': body.get('status'), 'message': str(body.get('message') or '')[:120],
            'wording': str(body.get('wording') or '')[:120],
            'has_data': 'data' in body and body.get('data') not in (None, '', {}, []),
        })
        if not bool(res.get('ok', False)):
            processed[flag] = {
                'group_id': group_id, 'user_id': user_id, 'status': 'failed',
                'final_decision': 'auto_reject', 'final_reason': 'reject_api_failed',
                'action_failure_reason': str(res.get('failure_reason') or ''), 'qqma_review': qqma_conclusion,
            }
            _save_json(PROCESSED_PATH, processed)
            return {'accepted': True, 'handled': True, 'status': 'failed', 'qqma_review': qqma_conclusion, 'final_reason': 'reject_api_failed'}
        processed[flag] = {
            'group_id': group_id, 'user_id': user_id, 'status': 'rejected', 'is_core_strict_group': is_core,
            'raw_comment': comment[:300], 'answer_text': str(parsed.get('answer_text') or '')[:300],
            'qqma_review': qqma_conclusion, 'final_decision': 'auto_reject', 'final_reason': final_reason,
            'rejected_at': datetime.utcnow().isoformat(),
        }
        _save_json(PROCESSED_PATH, processed)
        _append_history({'event': 'rejected', 'group_id': group_id, 'user_id': user_id, 'flag': flag, 'final_reason': final_reason})
        _log(audit, 'join_request_review_rejected', {'group_id': group_id, 'user_id': user_id, 'flag': flag})
        return {'accepted': True, 'handled': True, 'status': 'rejected', 'qqma_review': qqma_conclusion, 'final_reason': final_reason}

    if final_decision != 'auto_approve':
        _log(audit, 'join_request_final_decision_manual_review', {
            'group_id': group_id, 'user_id': user_id, 'flag': flag, 'is_core_strict_group': is_core,
            'qqma_confidence': q_conf, 'qqma_decision': q_decision,
            'wotb_verified': bool(wotb.get('success')), 'managed_clan': bool(wotb.get('managed_clan')),
            'final_decision': 'manual_review', 'final_reason': final_reason,
        })
        pending_card = _store_pending_card_update(
            group_id=group_id, user_id=user_id, division=division, game_id=game_id,
            comment=comment, parsed=parsed, flag=flag, status='manual_review', audit=audit,
        )
        notice = _notify_qqma_manual_review(
            audit=audit, framework=framework, group_id=group_id, user_id=user_id, flag=flag,
            comment=comment, parsed=parsed, wotb=wotb, qqma_review=qqma_review, final_reason=final_reason,
        )
        processed[flag] = {
            'group_id': group_id, 'user_id': user_id, 'status': 'manual_review', 'is_core_strict_group': is_core,
            'raw_comment': comment[:300], 'answer_text': str(parsed.get('answer_text') or '')[:300],
            'pending_card_created': bool(pending_card), 'qqma_review': qqma_conclusion,
            'final_decision': 'manual_review', 'final_reason': final_reason,
            'manual_review_notice': {'sent': bool(notice.get('sent')), 'group_id': str(notice.get('group_id') or ''), 'reason': str(notice.get('reason') or '')},
        }
        _save_json(PROCESSED_PATH, processed)
        _append_history({'event': 'manual_review', 'group_id': group_id, 'user_id': user_id, 'flag': flag, 'final_reason': final_reason})
        return {'accepted': True, 'handled': True, 'status': 'manual_review', 'qqma_review': qqma_conclusion, 'manual_review_notice': notice, 'final_reason': final_reason}

    _log(audit, 'join_request_review_approve_attempt', {'group_id': group_id, 'user_id': user_id, 'flag': flag, 'division': division, 'game_id': game_id})
    res = _review_join_request_api(group_id=group_id, user_id=user_id, request_id=flag, approve=True, reason='')
    body = res.get('body') if isinstance(res.get('body'), dict) else {}
    _log(audit, 'join_request_review_approve_response', {
        'group_id': group_id, 'user_id': user_id, 'flag': flag,
        'http_status': int(res.get('status_code') or 0), 'retcode': body.get('retcode'),
        'status': body.get('status'), 'message': str(body.get('message') or '')[:120],
        'wording': str(body.get('wording') or '')[:120],
        'has_data': 'data' in body and body.get('data') not in (None, '', {}, []),
    })
    if not bool(res.get('ok', False)):
        processed[flag] = {
            'group_id': group_id, 'user_id': user_id, 'status': 'failed',
            'final_decision': 'auto_approve', 'final_reason': 'approve_api_failed',
            'action_failure_reason': str(res.get('failure_reason') or ''),
        }
        _save_json(PROCESSED_PATH, processed)
        return {'accepted': True, 'handled': True, 'status': 'failed'}
    pending_card = _store_pending_card_update(
        group_id=group_id, user_id=user_id, division=division, game_id=game_id,
        comment=comment, parsed=parsed, flag=flag, status='approved', audit=audit,
    )
    processed[flag] = {
        'group_id': group_id, 'user_id': user_id, 'division': division, 'game_id': game_id,
        'status': 'approved', 'approved_at': datetime.utcnow().isoformat(),
        'raw_comment': comment[:300], 'answer_text': str(parsed.get('answer_text') or '')[:300],
        'pending_card_created': bool(pending_card), 'qqma_review': qqma_conclusion,
        'final_decision': 'auto_approve', 'final_reason': final_reason, 'is_core_strict_group': is_core,
    }
    _save_json(PROCESSED_PATH, processed)
    _append_history({'event': 'approved', 'group_id': group_id, 'user_id': user_id, 'flag': flag, 'division': division, 'game_id': game_id, 'final_reason': final_reason})
    _log(audit, 'join_request_review_approved', {'group_id': group_id, 'user_id': user_id, 'flag': flag})
    return {'accepted': True, 'handled': True, 'status': 'approved'}


def handle_group_add_request(event: dict[str, Any], *, audit, framework: FrameworkBridge | None) -> dict[str, Any]:
    group_id = str(event.get('group_id') or '')
    user_id = str(event.get('user_id') or '')
    flag = str(event.get('flag') or '')
    comment_source = 'comment' if event.get('comment') else ('answer' if event.get('answer') else ('reason' if event.get('reason') else ('message' if event.get('message') else 'missing')))
    comment = str(event.get('comment') or event.get('answer') or event.get('reason') or event.get('message') or '').strip()
    _log(audit, 'join_request_review_received', {'group_id': group_id, 'user_id': user_id, 'has_flag': bool(flag), 'comment': comment[:120]})
    if framework is None:
        _log(audit, 'join_request_review_manual_review', {'group_id': group_id, 'user_id': user_id, 'reason': 'framework_bridge_unavailable'})
        return {
            'accepted': True,
            'handled': True,
            'status': 'manual_review',
            'manual_review_notice': {'sent': False, 'reason': 'framework_bridge_unavailable'},
        }
    configure_framework_bridge(framework)
    try:
        enabled = _enabled(group_id)
    except RuntimeError as exc:
        _log(audit, 'join_request_review_manual_review', {
            'group_id': group_id,
            'user_id': user_id,
            'reason': 'framework_bridge_unavailable',
            'error_type': exc.__class__.__name__,
        })
        return {
            'accepted': True,
            'handled': True,
            'status': 'manual_review',
            'manual_review_notice': {'sent': False, 'reason': 'framework_bridge_unavailable'},
        }
    if not enabled:
        _log(audit, 'join_request_review_group_disabled', {'group_id': group_id, 'user_id': user_id})
        return {'accepted': True, 'ignored': True, 'reason': 'join_request_review_disabled'}
    if not flag:
        _log(audit, 'join_request_review_manual_review', {'group_id': group_id, 'user_id': user_id, 'reason': 'missing_flag'})
        return {'accepted': True, 'handled': True, 'status': 'manual_review'}

    with PROCESSED_CLAIM_LOCK:
        processed = _load_json(PROCESSED_PATH, {})
        processed = processed if isinstance(processed, dict) else {}
        if flag in processed:
            existing = processed.get(flag) if isinstance(processed.get(flag), dict) else {}
            if (
                str(existing.get('status') or '') == 'failed'
                and str(existing.get('action_failure_reason') or '') == 'framework_bridge_unavailable'
            ):
                processed.pop(flag, None)
                _log(audit, 'join_request_review_retry_after_bridge_unavailable', {'group_id': group_id, 'user_id': user_id, 'flag': flag})
            else:
                _log(audit, 'join_request_review_duplicate_skipped', {'group_id': group_id, 'user_id': user_id, 'flag': flag, 'existing_status': str(existing.get('status') or '')})
                return {'accepted': True, 'handled': True, 'status': 'duplicate'}
        processed[flag] = {
            'group_id': group_id,
            'user_id': user_id,
            'status': 'processing',
            'claimed_at': datetime.utcnow().isoformat(),
        }
        _save_json(PROCESSED_PATH, processed)
    _log(audit, 'join_request_review_claimed', {'group_id': group_id, 'user_id': user_id, 'flag': flag})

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
    wotb = _managed_lookup(candidates, managed_tags, require_rendered_clan=True, audit=audit) if verify else {'attempted': False, 'success': False, 'canonical_nickname': '', 'server': '', 'clan_tag': '', 'managed_clan': False, 'error': 'verify_disabled', 'clan_source': ''}
    pre_qqma_game_id = str(wotb.get('canonical_nickname') or selected_game_id or '').strip()
    pre_qqma_bound_duplicate = _bound_wotb_duplicate(applicant_user_id=user_id, game_id=pre_qqma_game_id, wotb=wotb)
    _log(audit, 'join_request_wotb_lookup_completed', {
        'group_id': group_id,
        'user_id': user_id,
        'flag': flag,
        'attempted': bool(wotb.get('attempted')),
        'success': bool(wotb.get('success')),
        'canonical_nickname': str(wotb.get('canonical_nickname') or '')[:80],
        'server': str(wotb.get('server') or ''),
        'account_id': str(wotb.get('account_id') or ''),
        'clan_tag': str(wotb.get('clan_tag') or ''),
        'managed_clan': bool(wotb.get('managed_clan')),
        'clan_source': str(wotb.get('clan_source') or ''),
        'rendered_clan_required': bool(wotb.get('rendered_clan_required')),
        'rendered_profile_attempted': bool(wotb.get('rendered_profile_attempted')),
        'rendered_profile_source': str(wotb.get('rendered_profile_source') or ''),
        'rendered_profile_error': str(wotb.get('rendered_profile_error') or ''),
        'error': str(wotb.get('error') or ''),
    })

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
        'wotb_binding_duplicate': pre_qqma_bound_duplicate,
        'policy': {
            'core_strict_groups': sorted(core_groups),
            'managed_clan_tags': sorted(list(managed_tags)),
            'core_requires_division_and_game_id': bool(cfg.get('require_division_and_game_id_core', True)),
            'core_requires_wotb_verified': bool(cfg.get('require_wotb_verified_core', True)),
            'core_rejects_wotb_account_bound_to_other_qq': True,
            'non_core_allows_qqma_assisted_approve': bool(cfg.get('allow_qqma_assisted_approve_non_core', True)),
            'qqma_min_confidence_auto_approve': float(cfg.get('qqma_min_confidence_auto_approve', 0.78) or 0.78),
        },
    }

    completion = {
        'plugin': 'join_workflows',
        'operation': 'join_request_review.complete.v1',
        'group_id': group_id,
        'user_id': user_id,
        'flag': flag,
        'comment': comment,
        'parsed': parsed,
        'wotb': wotb,
        'candidates': candidates,
        'is_core_strict_group': is_core,
    }
    if not bool(cfg.get('qqma_assist_enabled', True)):
        return complete_join_request_review(completion, '', audit=audit, framework=framework)
    submitted = _submit_qqma_review(
        qqma_payload,
        completion=completion,
        audit=audit,
        framework=framework,
        group_id=group_id,
        user_id=user_id,
        flag=flag,
    )
    if not submitted.get('task_id'):
        return complete_join_request_review(completion, '', audit=audit, framework=framework)
    with PROCESSED_CLAIM_LOCK:
        current = _load_json(PROCESSED_PATH, {})
        current = current if isinstance(current, dict) else {}
        existing = current.get(flag) if isinstance(current.get(flag), dict) else {}
        if str(existing.get('status') or '') in {'approved', 'rejected', 'manual_review', 'failed'}:
            return {
                'accepted': True,
                'handled': True,
                'status': str(existing.get('status')),
                'qqma_review': dict(existing.get('qqma_review') or {}) if isinstance(existing.get('qqma_review'), dict) else {},
                'manual_review_notice': dict(existing.get('manual_review_notice') or {}) if isinstance(existing.get('manual_review_notice'), dict) else {},
                'final_reason': str(existing.get('final_reason') or ''),
            }
        current[flag] = {
            **existing,
            'group_id': group_id,
            'user_id': user_id,
            'status': 'pending_model',
            'task_id': str(submitted.get('task_id') or ''),
            'session_id': str(submitted.get('session_id') or ''),
            'queued_at': datetime.utcnow().isoformat(),
        }
        _save_json(PROCESSED_PATH, current)
    return {
        'accepted': True,
        'handled': True,
        'status': 'pending_model',
        'task_id': str(submitted.get('task_id') or ''),
        'session_id': str(submitted.get('session_id') or ''),
    }


def _review_join_request_api(*, group_id: str, user_id: str, request_id: str, approve: bool, reason: str = '') -> dict[str, Any]:
    try:
        result = _framework_bridge().review_group_add_request(
            group_id,
            user_id,
            request_id,
            approve=approve,
            reason=reason,
        )
    except RuntimeError as exc:
        failure_reason = 'framework_bridge_unavailable' if str(exc) == 'group add request reviewer is not configured' else 'review_action_runtime_error'
        return {'ok': False, 'status_code': 0, 'body': {}, 'failure_reason': failure_reason}
    except Exception:
        return {'ok': False, 'status_code': 0, 'body': {}, 'failure_reason': 'review_action_exception'}
    if not isinstance(result, dict):
        return {'ok': False, 'status_code': 0, 'body': {}, 'failure_reason': 'review_action_invalid_result'}
    return dict(result)
