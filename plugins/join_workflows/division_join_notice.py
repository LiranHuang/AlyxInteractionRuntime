from __future__ import annotations

import json
import re
import time
from pathlib import Path

from alyx_interaction_runtime.app.runtime_paths import state_root
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SERVICE_ROOT = PROJECT_ROOT / 'alyx_interaction_runtime'
IDENTITY_INDEX_PATH = state_root() / 'group_identity_index' / 'group_identity_index_111840729.json'
STATE_PATH = state_root() / 'join_request' / 'division_join_notices.json'
CADRE_GROUP_ID = '469117293'
EXTERNAL_GROUP_ID = '894271601'
NOTICE_TTL_SECONDS = 6 * 60 * 60

DIVISION_PATTERN = re.compile(r'(?:数据够|达到|符合|可申请|够)\s*(总部|[A-Z]团|HHC总部|HHC-[A-Z])\s*(?:线|门槛|要求|申请)?')
GAME_ID_PATTERNS = (
    re.compile(r'查到了喵[:：]\s*\n?\s*([A-Za-z0-9_][A-Za-z0-9_.-]{2,31})\s*/', re.I),
    re.compile(r'游戏昵称[:：]\s*([A-Za-z0-9_][A-Za-z0-9_.-]{2,31})', re.I),
    re.compile(r'玩家[:：]\s*([A-Za-z0-9_][A-Za-z0-9_.-]{2,31})', re.I),
)


def _load_json(path: Path, default: Any) -> Any:
    try:
        if path.exists():
            return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        pass
    return default


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding='utf-8')
    tmp.replace(path)


def _normalize_division(value: str) -> str:
    raw = str(value or '').strip().upper().replace(' ', '').replace('_', '-')
    if raw in {'总部', 'HHC总部', 'HHC'}:
        return '总部'
    m = re.fullmatch(r'HHC-?([A-Z])', raw)
    if m:
        return f'{m.group(1)}团'
    m = re.fullmatch(r'([A-Z])团', raw)
    if m:
        return f'{m.group(1)}团'
    return ''


def extract_notice_target(text: str) -> dict[str, str]:
    body = str(text or '')
    div = ''
    for m in DIVISION_PATTERN.finditer(body):
        div = _normalize_division(str(m.group(1) or ''))
        if div:
            break
    game_id = ''
    for pat in GAME_ID_PATTERNS:
        m = pat.search(body)
        if m:
            game_id = str(m.group(1) or '').strip()
            break
    return {'division': div, 'game_id': game_id}


def _leader_ids_from_identity_index(division: str) -> list[str]:
    target = _normalize_division(division)
    if not target:
        return []
    data = _load_json(IDENTITY_INDEX_PATH, {})
    index = data.get('index') if isinstance(data, dict) else {}
    rows: list[dict[str, Any]] = []
    if isinstance(index, dict):
        for value in index.values():
            if isinstance(value, dict):
                members = value.get('members')
                if isinstance(members, list):
                    rows.extend([x for x in members if isinstance(x, dict)])
                else:
                    rows.append(value)
    leaders: list[str] = []
    for row in rows:
        card = str(row.get('card') or row.get('nickname') or '').strip()
        uid = str(row.get('user_id') or '').strip()
        if not uid:
            continue
        if target == '总部':
            matched = bool(re.search(r'(?:总部|HHC)团长', card))
        else:
            letter = target[0]
            matched = bool(re.match(rf'^{re.escape(letter)}团长', card))
        if matched and uid not in leaders:
            leaders.append(uid)
    return leaders[:3]


def _claim_notice(group_id: str, user_id: str, division: str, game_id: str) -> bool:
    now = time.time()
    state = _load_json(STATE_PATH, {})
    if not isinstance(state, dict):
        state = {}
    state = {k: v for k, v in state.items() if isinstance(v, dict) and float(v.get('expires_at') or 0) > now}
    key = f'{group_id}:{user_id}:{division}:{game_id}'.lower()
    if key in state:
        _save_json(STATE_PATH, state)
        return False
    state[key] = {'created_at': now, 'expires_at': now + NOTICE_TTL_SECONDS}
    _save_json(STATE_PATH, state)
    return True


def maybe_notify_division_leader(*, framework: Any, group_id: str, user_id: str, text: str, task_type: str = '', source: str = 'qqma_reply') -> dict[str, Any]:
    gid = str(group_id or '').strip()
    uid = str(user_id or '').strip()
    if gid != EXTERNAL_GROUP_ID:
        return {'sent': False, 'reason': 'not_external_group'}
    if str(task_type or '').strip() not in {'newcomer_joined', 'newcomer_group_chat'}:
        return {'sent': False, 'reason': 'not_newcomer_task'}
    target = extract_notice_target(text)
    division = target.get('division') or ''
    game_id = target.get('game_id') or ''
    if not division:
        return {'sent': False, 'reason': 'division_not_matched'}
    leaders = _leader_ids_from_identity_index(division)
    if not leaders:
        return {'sent': False, 'reason': 'leader_not_found', 'division': division, 'game_id': game_id}
    if not _claim_notice(gid, uid, division, game_id):
        return {'sent': False, 'reason': 'duplicate', 'division': division, 'game_id': game_id, 'leaders': leaders}
    player = game_id or f'QQ {uid}'
    msg = f'入团审批提醒：外部群新人 {player} 数据匹配 {division}，请对应团长查看并安排入团审核。'
    if framework is None:
        raise RuntimeError('framework_bridge_unavailable')
    sent = framework.send_group_reply(CADRE_GROUP_ID, msg, source='division_join_notice', context={'source_group_id': gid, 'newcomer_user_id': uid, 'division': division, 'game_id': game_id, 'notice_source': source}, mention_user_ids=leaders, mention_sender=False, dedupe_ttl_seconds=NOTICE_TTL_SECONDS)
    return {'sent': bool(sent.get('success')), 'send_result': sent, 'division': division, 'game_id': game_id, 'leaders': leaders, 'cadre_group_id': CADRE_GROUP_ID}
