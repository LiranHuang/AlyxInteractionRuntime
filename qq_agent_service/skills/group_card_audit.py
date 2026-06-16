from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from qq_agent_service.app.acl import is_deputy_or_above, is_leader_or_above
from qq_agent_service.app.config_service import get_feature_config, get_wotb_bindings_path
from qq_agent_service.app.group_registry import is_feature_enabled

SERVICE_ROOT = Path(__file__).resolve().parents[1]
QQAGENT_ROOT = SERVICE_ROOT.parent
NAPCAT_CFG_PATH = QQAGENT_ROOT / 'config' / 'adapters' / 'napcat.yaml'
WOTB_BINDINGS_PATH = get_wotb_bindings_path()
STATE_DIR = SERVICE_ROOT / 'state' / 'group_card_audit'
LAST_PREVIEW_PATH = STATE_DIR / 'last_preview.json'
ROLLBACK_LAST_PATH = STATE_DIR / 'rollback_last.json'
CHANGE_HISTORY_PATH = STATE_DIR / 'change_history.jsonl'
AUDIT_LOG_PATH = QQAGENT_ROOT / 'logs' / 'audit.jsonl'
MASTER_USER_ID = '534612161'
BOT_SELF_ID = '2267236706'
PREVIEW_COMMANDS = {'检查群名片格式', '预览群名片整改', '检查本群名片'}
EXECUTE_COMMANDS = {'执行群名片整改', '标记不规范群名片'}
ROLLBACK_COMMANDS = {'回滚上次群名片整改'}
MARKER_REASON = 'invalid_group_card_format'
QQ_CARD_MAX_LENGTH = 60
SEPARATOR_PATTERN = re.compile(r'[\s\-|｜·/]+')
GAME_ID_PATTERN = re.compile(r'^[A-Za-z0-9_-]{3,32}$')
SUFFIX_NOTE_PATTERN = re.compile(r'^(?P<gid>[A-Za-z0-9_-]{3,32})(?:\s*[\(（\[【].*?[\)）\]】]\s*)$')
LEADING_GAME_ID_WITH_SUFFIX_PATTERN = re.compile(r'^(?P<gid>[A-Za-z0-9_-]{3,32})(?P<suffix>[^A-Za-z0-9_-].+)$')
DIVISION_VALUES = tuple([f'{chr(code)}团' for code in range(ord('A'), ord('Z') + 1)] + ['HHC总部', '总部', 'HHC'])
DIVISION_PATTERN = re.compile(r'^(?:' + '|'.join(re.escape(x) for x in sorted(DIVISION_VALUES, key=len, reverse=True)) + r')')
MISFORMATTED_DIVISION_PATTERN = re.compile(r'^[A-Za-z0-9一二三四五六七八九十]+(?:组|团)')
DIVISION_ALIAS_MAP = {'总部': 'HHC总部', 'HHC': 'HHC总部'}
SEPARATOR_EDGE_PATTERN = re.compile(r'^[\s\-|｜·/]+|[\s\-|｜·/]+$')
AMBIGUOUS_JOINED_TITLE_PREFIXES = ('长', '副', '干部', '队长', '指挥')
MISMATCH_REASON = '与已绑定游戏ID不一致'
AMBIGUOUS_REASON = '分团后缺少清晰分隔，无法确认游戏ID'
NON_CLAN_REASON = '非军团成员'
ROLE_PREFIX_SPECS: list[tuple[str, str, str]] = []
for _c in range(ord('A'), ord('Z') + 1):
    _div = f"{chr(_c)}团"
    ROLE_PREFIX_SPECS.append((f"{chr(_c)}团长", _div, '团长'))
    ROLE_PREFIX_SPECS.append((f"{chr(_c)}团副", _div, '团副'))
ROLE_PREFIX_SPECS.extend([
    ('HHC总部团长', 'HHC总部', '团长'),
    ('HHC总部副团', 'HHC总部', '副团'),
    ('总部团长', 'HHC总部', '团长'),
    ('总部副团', 'HHC总部', '副团'),
    ('HHC团长', 'HHC总部', '团长'),
    ('HHC副团', 'HHC总部', '副团'),
    ('军团长', '军团', '军团长'),
    ('副军团长', '军团', '副军团长'),
    ('军团副', '军团', '军团副'),
])
ROLE_PREFIX_SPECS = sorted(ROLE_PREFIX_SPECS, key=lambda x: len(x[0]), reverse=True)


def _ensure_state_dir() -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)


def _load_config() -> dict[str, Any]:
    return {'group_card_audit': get_feature_config('group_card_audit')}


def _cfg() -> dict[str, Any]:
    return (_load_config().get('group_card_audit', {}) if isinstance(_load_config(), dict) else {}) or {}


def _audit(event_type: str, payload: dict[str, Any]) -> None:
    AUDIT_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with AUDIT_LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def _append_change_history(entry: dict[str, Any]) -> None:
    _ensure_state_dir()
    with CHANGE_HISTORY_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps(entry, ensure_ascii=False) + '\n')


def _now_ts() -> float:
    return time.time()


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return default


def _save_json(path: Path, data: Any) -> None:
    _ensure_state_dir()
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def _is_deputy_or_above(user_id: str | None) -> bool:
    return is_deputy_or_above(user_id)


def _is_leader_or_above(user_id: str | None) -> bool:
    return is_leader_or_above(user_id)


def _strip_mentions(text: str, context: dict[str, Any]) -> str:
    result = str(text or '')
    for seg in context.get('message_segments', []) or []:
        if not isinstance(seg, dict) or seg.get('type') != 'at':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        for token in [str(data.get('name') or ''), str(data.get('qq') or ''), str(data.get('display') or '')]:
            token = token.strip()
            if token:
                result = result.replace(f'@{token}', ' ')
    return re.sub(r'\s+', ' ', result).strip()


def _command_kind(text: str, context: dict[str, Any]) -> str | None:
    cleaned = _strip_mentions(text, context)
    if cleaned in PREVIEW_COMMANDS:
        return 'preview'
    if cleaned in EXECUTE_COMMANDS:
        return 'execute'
    if cleaned in ROLLBACK_COMMANDS:
        return 'rollback'
    return None


def _napcat_headers() -> tuple[str, dict[str, str]]:
    cfg = yaml.safe_load(NAPCAT_CFG_PATH.read_text(encoding='utf-8')) or {}
    napcat_cfg = (cfg.get('napcat', {}) if isinstance(cfg, dict) else {}) or {}
    api_base = str(napcat_cfg.get('api_base', 'http://127.0.0.1:3001')).rstrip('/')
    auth = napcat_cfg.get('auth', {}) if isinstance(napcat_cfg.get('auth'), dict) else {}
    headers: dict[str, str] = {'Content-Type': 'application/json'}
    if auth.get('enabled') and auth.get('token'):
        headers[str(auth.get('header_name', 'Authorization'))] = str(auth.get('token'))
    return api_base, headers


def _call_napcat(path: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    api_base, headers = _napcat_headers()
    req = urllib.request.Request(
        f'{api_base}{path}',
        data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
        headers=headers,
        method='POST',
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = resp.read().decode('utf-8', errors='replace')
        parsed = json.loads(body)
        return parsed if isinstance(parsed, dict) else None
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError):
        return None


def _clean_napcat_cache() -> bool:
    result = _call_napcat('/clean_cache', {})
    if not isinstance(result, dict):
        return False
    status = str(result.get('status') or '').lower()
    retcode = result.get('retcode')
    return status == 'ok' or retcode in {0, '0', None}

def _marker_prefix() -> str:
    return str(_cfg().get('marker_prefix', '【未按正确格式命名】') or '【未按正确格式命名】')


def _max_changes_per_run() -> int:
    value = int(_cfg().get('max_changes_per_run', 50) or 0)
    return 0 if value <= 0 else value


def _allow_admin_card_change() -> bool:
    return bool(_cfg().get('allow_admin_card_change', False))


def _preview_ttl_seconds() -> int:
    return int(_cfg().get('preview_ttl_seconds', 600) or 600)


def _execute_readback_delay_seconds() -> float:
    value = _cfg().get('execute_readback_delay_seconds', 2)
    try:
        return max(0.0, float(value))
    except Exception:
        return 2.0


def _feature_enabled() -> bool:
    return bool(_cfg().get('enabled', False))


def _display_name(member: dict[str, Any]) -> str:
    card = str(member.get('card') or '').strip()
    nick = str(member.get('nickname') or '').strip()
    return card or nick or str(member.get('user_id') or '')


def _truncate_card(value: str, limit: int = QQ_CARD_MAX_LENGTH) -> tuple[str, bool]:
    text = str(value or '')
    if len(text) <= limit:
        return text, False
    return text[:limit], True


def _already_marked(display_value: str) -> bool:
    return str(display_value or '').startswith(_marker_prefix())


def _normalize_game_id_token(value: str) -> str:
    text = str(value or '').strip().lower()
    text = re.sub(r'[_./\-\s]+', '', text)
    return re.sub(r'[^a-z0-9]', '', text)


def _load_wotb_bindings() -> dict[str, Any]:
    data = _load_json(WOTB_BINDINGS_PATH, {})
    return data if isinstance(data, dict) else {}


def _bound_game_id_for_user(user_id: str) -> str:
    bindings = _load_wotb_bindings()
    global_bucket = bindings.get('global') if isinstance(bindings.get('global'), dict) else {}
    record = global_bucket.get(str(user_id or '')) if isinstance(global_bucket, dict) else None
    if not isinstance(record, dict):
        return ''
    return str(record.get('nickname') or '').strip()


def parse_group_card(card: str, expected_game_id: str = '') -> dict[str, Any]:
    raw = str(card or '').strip()
    marker_prefix = _marker_prefix()
    already_marked = raw.startswith(marker_prefix)
    text = raw[len(marker_prefix):].strip() if already_marked else raw
    result: dict[str, Any] = {
        'valid': False,
        'division': 'unknown',
        'division_source': '',
        'role_prefix': '',
        'modifier': '',
        'game_id': '',
        'suffix_note': '',
        'reason': '',
        'normalized_card': '',
        'already_marked': already_marked,
        'raw_card': raw,
    }
    if not text:
        result['reason'] = '缺少游戏ID'
        return result
    if already_marked and (text.startswith('缺少游戏ID') or text.startswith('缺少合法ID')):
        tail = text.removeprefix('缺少游戏ID').strip()
        if tail == text:
            tail = text.removeprefix('缺少合法ID').strip()
        tokens = [token for token in SEPARATOR_PATTERN.split(tail) if token]
        game_id_candidate = next((token for token in tokens if GAME_ID_PATTERN.fullmatch(token)), '')
        if game_id_candidate:
            result['game_id'] = game_id_candidate
            result['normalized_card'] = f'缺少游戏ID {game_id_candidate}'
        result['reason'] = '缺少游戏ID'
        return result
    if already_marked and (text.startswith('非军团成员') or text.startswith('非军团')):
        tail = text.removeprefix('非军团成员').strip()
        if tail == text:
            tail = text.removeprefix('非军团').strip()
        tokens = [token for token in SEPARATOR_PATTERN.split(tail) if token]
        game_id_candidate = next((token for token in tokens if GAME_ID_PATTERN.fullmatch(token)), '')
        if game_id_candidate:
            result['game_id'] = game_id_candidate
            result['normalized_card'] = f'{NON_CLAN_REASON} {game_id_candidate}'
        result['reason'] = NON_CLAN_REASON
        return result

    def _split_game_id_and_suffix_note(token: str) -> tuple[str, str]:
        t = str(token or '').strip()
        m = SUFFIX_NOTE_PATTERN.match(t)
        if m:
            gid = str(m.group('gid') or '').strip()
            suffix = t[len(gid):].strip()
            return gid, suffix
        m = LEADING_GAME_ID_WITH_SUFFIX_PATTERN.match(t)
        if m:
            gid = str(m.group('gid') or '').strip()
            suffix = str(m.group('suffix') or '').strip()
            return gid, suffix
        return t, ''

    def _select_game_id_from_tokens(tokens: list[str]) -> tuple[int, str, str] | None:
        expected_norm = _normalize_game_id_token(expected_game_id)
        legal: list[tuple[int, str, str]] = []
        for idx, token in enumerate(tokens):
            gid, suffix = _split_game_id_and_suffix_note(token)
            if GAME_ID_PATTERN.fullmatch(gid):
                legal.append((idx, gid, suffix))
        if not legal:
            return None
        if expected_norm:
            for item in legal:
                if _normalize_game_id_token(item[1]) == expected_norm:
                    return item
        if len(legal) == 1:
            return legal[0]
        return legal[-1]

    def _apply_game_id(division: str, role_prefix: str, modifier: str, game_id_candidate: str, suffix_note: str = '') -> dict[str, Any]:
        expected_norm = _normalize_game_id_token(expected_game_id)
        game_id_norm = _normalize_game_id_token(game_id_candidate)
        out = dict(result)
        out['division'] = division or 'unknown'
        out['role_prefix'] = role_prefix
        out['modifier'] = modifier.strip()
        out['game_id'] = game_id_candidate
        out['suffix_note'] = suffix_note
        out['normalized_card'] = ' '.join(part for part in [out['division'], out['role_prefix'], out['modifier'], game_id_candidate] if part)
        if expected_norm and game_id_norm != expected_norm:
            out['reason'] = MISMATCH_REASON
            return out
        out['valid'] = True
        return out

    for prefix, division, role_prefix in ROLE_PREFIX_SPECS:
        if not text.startswith(prefix):
            continue
        result['division'] = division
        result['role_prefix'] = role_prefix
        rest_raw = text[len(prefix):]
        tail = SEPARATOR_EDGE_PATTERN.sub('', rest_raw)
        if not tail:
            result['reason'] = '缺少游戏ID'
            return result
        tail, suffix_note = _split_game_id_and_suffix_note(tail)
        if GAME_ID_PATTERN.fullmatch(tail):
            return _apply_game_id(division, role_prefix, '', tail, suffix_note)
        tokens = [token for token in SEPARATOR_PATTERN.split(tail) if token]
        if not tokens:
            result['reason'] = '缺少游戏ID'
            return result
        selected = _select_game_id_from_tokens(tokens)
        if not selected:
            result['reason'] = '缺少合法游戏ID'
            return result
        selected_idx, game_id_candidate, suffix_note = selected
        modifier = ' '.join(tokens[:selected_idx]).strip()
        trailing_note = ' '.join(tokens[selected_idx + 1:]).strip()
        if trailing_note:
            suffix_note = ' '.join(part for part in [suffix_note, trailing_note] if part)
        return _apply_game_id(division, role_prefix, modifier, game_id_candidate, suffix_note)

    matched = DIVISION_PATTERN.match(text)
    if not matched:
        if MISFORMATTED_DIVISION_PATTERN.match(text):
            result['reason'] = '分团格式不正确'
            return result
        tokens = [token for token in SEPARATOR_PATTERN.split(text) if token]
        if tokens and GAME_ID_PATTERN.fullmatch(tokens[-1]) and len(tokens) == 1:
            result['reason'] = '缺少分团前缀'
            return result
        if len(tokens) == 1 and not GAME_ID_PATTERN.fullmatch(tokens[0]):
            result['reason'] = '缺少游戏ID'
            return result
        result['reason'] = '缺少分团前缀'
        return result

    division_raw = matched.group(0)
    division = DIVISION_ALIAS_MAP.get(division_raw, division_raw)
    result['division'] = division
    result['division_source'] = 'alias' if division_raw != division else 'prefix'
    rest_raw = text[len(division_raw):]
    if not rest_raw.strip():
        result['reason'] = '缺少游戏ID'
        return result

    tail = SEPARATOR_EDGE_PATTERN.sub('', rest_raw)
    if not tail:
        result['reason'] = '缺少游戏ID'
        return result
    tail, suffix_note = _split_game_id_and_suffix_note(tail)

    if GAME_ID_PATTERN.fullmatch(tail):
        return _apply_game_id(division, '', '', tail, suffix_note)

    tokens = [token for token in SEPARATOR_PATTERN.split(tail) if token]
    if not tokens:
        result['reason'] = '缺少游戏ID'
        return result

    selected = _select_game_id_from_tokens(tokens)
    if not selected:
        result['reason'] = '缺少游戏ID'
        return result
    selected_idx, game_id_candidate, suffix_note = selected
    modifier = ' '.join(tokens[:selected_idx]).strip()
    trailing_note = ' '.join(tokens[selected_idx + 1:]).strip()
    if trailing_note:
        suffix_note = ' '.join(part for part in [suffix_note, trailing_note] if part)
    return _apply_game_id(division, '', modifier, game_id_candidate, suffix_note)


def _list_group_members(group_id: str, refresh: bool = False) -> tuple[list[dict[str, Any]], str]:
    if refresh:
        _clean_napcat_cache()
    payload: dict[str, Any] = {'group_id': int(group_id)}
    if refresh:
        payload['no_cache'] = True
    result = _call_napcat('/get_group_member_list', payload)
    data = result.get('data') if isinstance(result, dict) else None
    if not isinstance(data, list):
        return [], 'NapCat 暂时没有返回群成员列表喵。'
    members: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        members.append({
            'user_id': str(item.get('user_id') or ''),
            'nickname': str(item.get('nickname') or ''),
            'card': str(item.get('card') or ''),
            'role': str(item.get('role') or ''),
            'join_time': item.get('join_time'),
            'last_sent_time': item.get('last_sent_time'),
        })
    return members, ''


def _get_group_member_info(group_id: str, user_id: str, refresh: bool = False) -> tuple[dict[str, Any], str]:
    if refresh:
        _clean_napcat_cache()
    payload: dict[str, Any] = {'group_id': int(group_id), 'user_id': int(user_id)}
    if refresh:
        payload['no_cache'] = True
    result = _call_napcat('/get_group_member_info', payload)
    data = result.get('data') if isinstance(result, dict) else None
    if not isinstance(data, dict):
        return {}, 'NapCat 暂时没有返回群成员详情喵。'
    return {
        'user_id': str(data.get('user_id') or user_id or ''),
        'nickname': str(data.get('nickname') or ''),
        'card': str(data.get('card') or ''),
        'role': str(data.get('role') or ''),
        'level': str(data.get('level') or ''),
        'title': str(data.get('title') or ''),
    }, ''


def _should_skip_member(member: dict[str, Any]) -> tuple[bool, str]:
    user_id = str(member.get('user_id') or '')
    role = str(member.get('role') or '')
    if user_id == BOT_SELF_ID:
        return True, 'bot'
    if not _allow_admin_card_change() and role in {'owner', 'admin'}:
        return True, role
    return False, ''


def _preview_from_members(group_id: str, members: list[dict[str, Any]], operator_user_id: str) -> dict[str, Any]:
    marker_prefix = _marker_prefix()
    invalid_examples: list[dict[str, Any]] = []
    invalid_targets: list[dict[str, Any]] = []
    compliant_count = 0
    invalid_count = 0
    bound_mismatch_count = 0
    ambiguous_count = 0
    skipped_admin_owner_bot = 0
    already_marked_count = 0
    for member in members:
        should_skip, _ = _should_skip_member(member)
        if should_skip:
            skipped_admin_owner_bot += 1
            continue
        display_value = _display_name(member)
        expected_game_id = _bound_game_id_for_user(str(member.get('user_id') or ''))
        parsed = parse_group_card(display_value, expected_game_id=expected_game_id)
        valid = bool(parsed.get('valid'))
        reason = str(parsed.get('reason') or '')
        if valid:
            compliant_count += 1
            continue
        invalid_count += 1
        if reason == MISMATCH_REASON:
            bound_mismatch_count += 1
        if reason == AMBIGUOUS_REASON:
            ambiguous_count += 1
        if _already_marked(display_value):
            already_marked_count += 1
        base_name = str(member.get('card') or '').strip() or str(member.get('nickname') or '').strip() or str(member.get('user_id') or '')
        new_card, truncated = _truncate_card(f'{marker_prefix}{base_name}')
        target = {
            'group_id': group_id,
            'user_id': str(member.get('user_id') or ''),
            'old_card': str(member.get('card') or ''),
            'old_nickname': str(member.get('nickname') or ''),
            'new_card': new_card,
            'reason': reason,
            'truncated': truncated,
            'already_marked': _already_marked(display_value),
        }
        if len(invalid_examples) < 5:
            invalid_examples.append({'display_name': display_value, 'reason': reason})
        if not target['already_marked']:
            invalid_targets.append(target)
    preview = {
        'created_at': _iso_now(),
        'created_at_ts': _now_ts(),
        'group_id': group_id,
        'operator_user_id': operator_user_id,
        'total_members': len(members),
        'compliant_count': compliant_count,
        'invalid_count': invalid_count,
        'bound_mismatch_count': bound_mismatch_count,
        'ambiguous_count': ambiguous_count,
        'already_marked_count': already_marked_count,
        'skipped_admin_owner_bot': skipped_admin_owner_bot,
        'invalid_examples': invalid_examples,
        'targets': invalid_targets,
        'marker_prefix': marker_prefix,
        'max_changes_per_run': _max_changes_per_run(),
    }
    return preview


def _format_preview(preview: dict[str, Any]) -> str:
    lines = [
        '本群名片检查完成喵：',
        f"总成员：{int(preview.get('total_members', 0) or 0)}",
        f"已合规：{int(preview.get('compliant_count', 0) or 0)}",
        f"不合规：{int(preview.get('invalid_count', 0) or 0)}",
        f"跳过管理员/群主/bot：{int(preview.get('skipped_admin_owner_bot', 0) or 0)}",
    ]
    bound_mismatch_count = int(preview.get('bound_mismatch_count', 0) or 0)
    ambiguous_count = int(preview.get('ambiguous_count', 0) or 0)
    if bound_mismatch_count:
        lines.append(f'绑定不一致：{bound_mismatch_count}')
    if ambiguous_count:
        lines.append(f'不清晰格式：{ambiguous_count}')
    already_marked_count = int(preview.get('already_marked_count', 0) or 0)
    if already_marked_count:
        lines.append(f'已带标记：{already_marked_count}')
    examples = preview.get('invalid_examples') or []
    if examples:
        lines.append('')
        lines.append('不合规示例：')
        for idx, item in enumerate(examples[:3], 1):
            lines.append(f"{idx}. {str(item.get('display_name') or '')} → {str(item.get('reason') or '')}")
    lines.append('')
    lines.append('确认无误后，可由团长发送：')
    lines.append('@Alyx 执行群名片整改')
    return '\n'.join(lines)[:800]


def _save_preview(preview: dict[str, Any]) -> None:
    _save_json(LAST_PREVIEW_PATH, preview)


def _load_valid_preview(group_id: str) -> tuple[dict[str, Any] | None, str]:
    preview = _load_json(LAST_PREVIEW_PATH, {})
    if not isinstance(preview, dict) or not preview:
        return None, '最近没有可用的预览结果喵，请先发送“检查群名片格式”。'
    if str(preview.get('group_id') or '') != str(group_id or ''):
        return None, '最近没有这个群可用的预览结果喵，请先重新检查。'
    if (_now_ts() - float(preview.get('created_at_ts', 0) or 0)) > _preview_ttl_seconds():
        return None, '上一次预览已经过期喵，请先重新检查群名片格式。'
    return preview, ''


def _set_group_card(group_id: str, user_id: str, card: str) -> tuple[bool, str]:
    result = _call_napcat('/set_group_card', {'group_id': int(group_id), 'user_id': int(user_id), 'card': card})
    if not isinstance(result, dict):
        return False, 'napcat_no_response'
    status = str(result.get('status') or '').lower()
    retcode = result.get('retcode')
    if status == 'ok' or retcode in {0, '0', None}:
        return True, ''
    return False, str(result.get('msg') or result.get('wording') or retcode or 'set_group_card_failed')


def _verify_applied_cards(group_id: str, changes: list[dict[str, Any]]) -> dict[str, Any]:
    delay_seconds = _execute_readback_delay_seconds()
    if delay_seconds > 0:
        time.sleep(delay_seconds)
    _clean_napcat_cache()
    confirmed_count = 0
    mismatches: list[dict[str, Any]] = []
    fetch_errors: list[str] = []
    for change in changes:
        user_id = str(change.get('user_id') or '')
        expected_card = str(change.get('new_card') or '')
        member, error = _get_group_member_info(group_id, user_id, refresh=True)
        if error:
            fetch_errors.append(f'{user_id}:{error}')
            mismatches.append({
                'user_id': user_id,
                'expected_card': expected_card,
                'actual_card': '',
                'actual_nickname': '',
                'error': error,
            })
            continue
        actual_card = str(member.get('card') or '').strip()
        actual_nickname = str(member.get('nickname') or '').strip()
        if actual_card == expected_card:
            confirmed_count += 1
            continue
        mismatches.append({
            'user_id': user_id,
            'expected_card': expected_card,
            'actual_card': actual_card,
            'actual_nickname': actual_nickname,
        })
    if fetch_errors and len(fetch_errors) == len(changes):
        return {
            'readback_ok': False,
            'readback_error': fetch_errors[0],
            'confirmed_count': confirmed_count,
            'pending_count': len(mismatches),
            'mismatches': mismatches,
        }
    return {
        'readback_ok': True,
        'readback_error': '; '.join(fetch_errors[:3]) if fetch_errors else '',
        'confirmed_count': confirmed_count,
        'pending_count': len(mismatches),
        'mismatches': mismatches,
    }


def _execute_preview(preview: dict[str, Any], operator_user_id: str) -> str:
    group_id = str(preview.get('group_id') or '')
    run_id = f'group-card-audit-{int(_now_ts())}'
    changes: list[dict[str, Any]] = []
    success = 0
    failed = 0
    targets = [item for item in (preview.get('targets') or []) if isinstance(item, dict)]
    max_changes = _max_changes_per_run()
    if max_changes > 0:
        targets = targets[:max_changes]
    _audit('group_card_audit_execute_requested', {'group_id': group_id, 'operator_user_id': operator_user_id, 'target_count': len(targets), 'run_id': run_id})
    for target in targets:
        user_id = str(target.get('user_id') or '')
        old_card = str(target.get('old_card') or '')
        old_nickname = str(target.get('old_nickname') or '')
        new_card = str(target.get('new_card') or '')
        ok, error = _set_group_card(group_id, user_id, new_card)
        record = {
            'run_id': run_id,
            'group_id': group_id,
            'user_id': user_id,
            'old_card': old_card,
            'old_nickname': old_nickname,
            'new_card': new_card,
            'reason': MARKER_REASON,
            'changed_at': _iso_now(),
            'success': ok,
            'error': error,
            'operator_user_id': operator_user_id,
        }
        _append_change_history(record)
        if ok:
            success += 1
            changes.append(record)
            _audit('group_card_audit_member_changed', {'group_id': group_id, 'user_id': user_id, 'old_card': old_card, 'new_card': new_card, 'run_id': run_id})
        else:
            failed += 1
            _audit('group_card_audit_member_change_failed', {'group_id': group_id, 'user_id': user_id, 'old_card': old_card, 'new_card': new_card, 'error': error[:200], 'run_id': run_id})
    rollback_payload = {
        'run_id': run_id,
        'group_id': group_id,
        'operator_user_id': operator_user_id,
        'created_at': _iso_now(),
        'changes': [{'user_id': item['user_id'], 'old_card': item['old_card'], 'old_nickname': item['old_nickname'], 'new_card': item['new_card']} for item in changes],
    }
    _save_json(ROLLBACK_LAST_PATH, rollback_payload)
    verification = _verify_applied_cards(group_id, changes)
    audit_payload = {
        'group_id': group_id,
        'operator_user_id': operator_user_id,
        'run_id': run_id,
        'submitted_success': success,
        'submit_failed': failed,
        'readback_ok': verification.get('readback_ok', False),
        'confirmed_count': verification.get('confirmed_count', 0),
        'pending_count': verification.get('pending_count', 0),
    }
    if verification.get('readback_error'):
        audit_payload['readback_error'] = str(verification.get('readback_error') or '')[:200]
    mismatch_preview = verification.get('mismatches') or []
    if mismatch_preview:
        audit_payload['mismatch_examples'] = mismatch_preview[:5]
    _audit('group_card_audit_execute_verified', audit_payload)
    lines = [
        '已完成群名片整改喵：',
        f'提交成功：{success}',
        f'提交失败：{failed}',
    ]
    if verification.get('readback_ok'):
        lines.append(f"回读确认已生效：{int(verification.get('confirmed_count', 0) or 0)}")
        pending_count = int(verification.get('pending_count', 0) or 0)
        if pending_count:
            lines.append(f'回读仍未生效：{pending_count}')
            mismatches = verification.get('mismatches') or []
            if mismatches:
                lines.append('未生效示例：')
                for idx, item in enumerate(mismatches[:3], 1):
                    actual_card = str(item.get('actual_card') or '')
                    actual_nickname = str(item.get('actual_nickname') or '')
                    shown = actual_card or actual_nickname or '（空）'
                    lines.append(f'{idx}. {shown}')
        else:
            lines.append('回读确认全部已生效。')
    else:
        lines.append('回读核验失败喵。')
    lines.append('已保存回滚记录。')
    return '\n'.join(lines)[:800]


def _rollback_last(group_id: str, operator_user_id: str) -> str:
    rollback = _load_json(ROLLBACK_LAST_PATH, {})
    if not isinstance(rollback, dict) or not rollback.get('changes'):
        return '没有可回滚的上次群名片整改记录喵。'
    if str(rollback.get('group_id') or '') != str(group_id or ''):
        return '这个群没有可回滚的最近整改记录喵。'
    changes = [item for item in (rollback.get('changes') or []) if isinstance(item, dict)]
    _audit('group_card_audit_rollback_requested', {'group_id': group_id, 'operator_user_id': operator_user_id, 'change_count': len(changes), 'run_id': str(rollback.get('run_id') or '')})
    success = 0
    failed = 0
    for item in changes:
        user_id = str(item.get('user_id') or '')
        restore_card = str(item.get('old_card') or '')
        ok, error = _set_group_card(group_id, user_id, restore_card)
        history = {
            'run_id': str(rollback.get('run_id') or ''),
            'group_id': group_id,
            'user_id': user_id,
            'old_card': str(item.get('new_card') or ''),
            'old_nickname': str(item.get('old_nickname') or ''),
            'new_card': restore_card,
            'reason': 'rollback_group_card_audit',
            'changed_at': _iso_now(),
            'success': ok,
            'error': error,
            'operator_user_id': operator_user_id,
        }
        _append_change_history(history)
        if ok:
            success += 1
        else:
            failed += 1
    _audit('group_card_audit_rollback_done', {'group_id': group_id, 'operator_user_id': operator_user_id, 'success': success, 'failed': failed, 'run_id': str(rollback.get('run_id') or '')})
    return f'已回滚上次群名片整改喵：\n成功恢复：{success}\n失败：{failed}'[:800]


def try_handle(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    ctx = context or {}
    scene = str(ctx.get('scene') or '')
    if scene != 'group' or not _feature_enabled():
        return None
    command_kind = _command_kind(str(content or ''), ctx)
    if not command_kind:
        return None
    group_id = str(ctx.get('group_id') or '').strip()
    user_id = str(ctx.get('user_id') or '').strip()
    _audit('group_card_audit_requested', {'group_id': group_id, 'user_id': user_id, 'command_kind': command_kind})
    if not is_feature_enabled(group_id, 'group_card_audit'):
        return {'handled': True, 'reply': '该群暂未开启群名片检查功能喵。'}
    if command_kind == 'preview':
        if not _is_deputy_or_above(user_id):
            return {'handled': True, 'reply': '群名片预览仅限副团长及以上使用喵。'}
    elif not _is_leader_or_above(user_id):
        return {'handled': True, 'reply': '群名片整改仅限团长及以上使用喵。'}
    if command_kind == 'preview':
        members, error = _list_group_members(group_id, refresh=True)
        if error:
            return {'handled': True, 'reply': error}
        preview = _preview_from_members(group_id, members, user_id)
        _save_preview(preview)
        _audit('group_card_audit_preview_done', {
            'group_id': group_id,
            'user_id': user_id,
            'total_members': preview.get('total_members', 0),
            'compliant_count': preview.get('compliant_count', 0),
            'invalid_count': preview.get('invalid_count', 0),
            'skipped_admin_owner_bot': preview.get('skipped_admin_owner_bot', 0),
            'already_marked_count': preview.get('already_marked_count', 0),
            'target_count': len(preview.get('targets') or []),
        })
        return {'handled': True, 'reply': _format_preview(preview)}
    if command_kind == 'execute':
        preview, error = _load_valid_preview(group_id)
        if error:
            return {'handled': True, 'reply': error}
        return {'handled': True, 'reply': _execute_preview(preview, user_id)}
    if command_kind == 'rollback':
        return {'handled': True, 'reply': _rollback_last(group_id, user_id)}
    return None
