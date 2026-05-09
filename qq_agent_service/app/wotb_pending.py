from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any, Callable


def log_refactor_called(log: Callable[[str, dict[str, Any]], None]) -> None:
    log('wotb_refactor_module_called', {'module': 'pending'})
    log('wotb_pending_called', {'module': 'pending'})


def pending_key(context: dict[str, Any]) -> str:
    return f"{str(context.get('group_id') or '').strip()}:{str(context.get('user_id') or '').strip()}"


def pending_path(kind: str, *, pending_bind_path: Path, pending_query_path: Path, pending_clan_query_path: Path) -> Path:
    if kind == 'bind':
        return pending_bind_path
    if kind == 'query':
        return pending_query_path
    if kind == 'clan':
        return pending_clan_query_path
    raise ValueError(f'unknown pending kind: {kind}')


def load_pending(kind: str, *, load_json: Callable[[Path, Any], Any], pending_bind_path: Path, pending_query_path: Path, pending_clan_query_path: Path) -> dict[str, Any]:
    path = pending_path(kind, pending_bind_path=pending_bind_path, pending_query_path=pending_query_path, pending_clan_query_path=pending_clan_query_path)
    return load_json(path, {})


def load_pending_entry(kind: str, context: dict[str, Any], *, load_json: Callable[[Path, Any], Any], parse_iso: Callable[[str], datetime | None], utc_now: Callable[[], datetime], pending_ttl_seconds: int, pending_bind_path: Path, pending_query_path: Path, pending_clan_query_path: Path, save_json: Callable[[Path, Any], None]) -> tuple[dict[str, Any] | None, bool]:
    data = load_pending(kind, load_json=load_json, pending_bind_path=pending_bind_path, pending_query_path=pending_query_path, pending_clan_query_path=pending_clan_query_path)
    key = pending_key(context)
    entry = data.get(key) if isinstance(data.get(key), dict) else None
    if not entry:
        return None, False
    created_at = parse_iso(str(entry.get('created_at') or ''))
    if created_at and (utc_now() - created_at).total_seconds() > pending_ttl_seconds:
        data.pop(key, None)
        save_json(pending_path(kind, pending_bind_path=pending_bind_path, pending_query_path=pending_query_path, pending_clan_query_path=pending_clan_query_path), data)
        return None, True
    return entry, False


def store_pending_entry(kind: str, context: dict[str, Any], *, query: str, candidates: list[dict[str, Any]], server_hint: str | None = None, extra: dict[str, Any] | None = None, load_json: Callable[[Path, Any], Any], save_json: Callable[[Path, Any], None], utc_now: Callable[[], datetime], pending_bind_path: Path, pending_query_path: Path, pending_clan_query_path: Path) -> None:
    path = pending_path(kind, pending_bind_path=pending_bind_path, pending_query_path=pending_query_path, pending_clan_query_path=pending_clan_query_path)
    data = load_json(path, {})
    payload: dict[str, Any] = {
        'query': query,
        'server_hint': server_hint,
        'candidates': candidates[:5],
        'created_at': utc_now().isoformat(),
    }
    if extra:
        payload.update(extra)
    data[pending_key(context)] = payload
    save_json(path, data)


def clear_pending_entry(kind: str, context: dict[str, Any], *, load_json: Callable[[Path, Any], Any], save_json: Callable[[Path, Any], None], pending_bind_path: Path, pending_query_path: Path, pending_clan_query_path: Path) -> None:
    path = pending_path(kind, pending_bind_path=pending_bind_path, pending_query_path=pending_query_path, pending_clan_query_path=pending_clan_query_path)
    data = load_json(path, {})
    data.pop(pending_key(context), None)
    save_json(path, data)


def load_pending_auto_bindings(*, load_json: Callable[[Path, Any], Any], pending_auto_bind_path: Path) -> dict[str, Any]:
    return load_json(pending_auto_bind_path, {})


def save_pending_auto_bindings(data: dict[str, Any], *, save_json: Callable[[Path, Any], None], pending_auto_bind_path: Path) -> None:
    save_json(pending_auto_bind_path, data)


def load_pending_delegate_bindings(*, load_json: Callable[[Path, Any], Any], pending_delegate_bind_path: Path) -> dict[str, Any]:
    return load_json(pending_delegate_bind_path, {})


def save_pending_delegate_bindings(data: dict[str, Any], *, save_json: Callable[[Path, Any], None], pending_delegate_bind_path: Path) -> None:
    save_json(pending_delegate_bind_path, data)


def purge_expired_auto_pending(data: dict[str, Any], *, parse_iso: Callable[[str], datetime | None], utc_now: Callable[[], datetime]) -> dict[str, Any]:
    now = utc_now()
    cleaned: dict[str, Any] = {}
    for key, item in (data or {}).items():
        if not isinstance(item, dict):
            continue
        exp = parse_iso(str(item.get('expires_at') or ''))
        if exp and exp >= now:
            cleaned[key] = item
    return cleaned


def extract_selection_token(text: str) -> str | None:
    compact = re.sub(r'\s+', '', str(text or '').strip())
    compact = compact.translate(str.maketrans({
        '０': '0', '１': '1', '２': '2', '３': '3', '４': '4',
        '５': '5', '６': '6', '７': '7', '８': '8', '９': '9',
        '．': '.', '，': ',', '。': '.', '！': '!', '？': '?',
    }))
    compact = compact.strip(',.!?，。！？；;:：')
    trailing = re.search(r'第?([0-9]+|asia|eu|na|ru|亚服|亚洲服|欧服|美服|俄服|cn|国服)个?$', compact, re.I)
    if trailing:
        return str(trailing.group(1) or '').strip().lower() or None
    compact = re.sub(
        r'^(替他确认绑定|确认给他绑定|帮他绑定这个|代绑账号|代绑|确认绑定|绑定账号|绑定|选择|选|查战绩|查询战绩|查wotb|查WOTB|查坦闪|查询坦闪|查闪击战|查询闪击战|查玩家|查军团|查询军团|查战队|查询战队|查clan|clan|查|回复)',
        '',
        compact,
        flags=re.I,
    )
    m = re.match(r'^第?([0-9]+|asia|eu|na|ru|亚服|亚洲服|欧服|美服|俄服|cn|国服)个?$', compact, re.I)
    if m:
        return str(m.group(1) or '').strip().lower() or None
    compact = compact.replace('第', '').replace('个', '')
    compact = compact.strip(',.!?，。！？；;:：')
    return compact.lower() or None


def pick_candidate(candidates: list[dict[str, Any]], token: str | None, *, normalize_server: Callable[[str], str | None]) -> dict[str, Any] | None:
    if not token:
        return None
    if token.isdigit():
        idx = int(token) - 1
        if 0 <= idx < len(candidates):
            return candidates[idx]
        return None
    server = normalize_server(token)
    if not server:
        return None
    matches = [c for c in candidates if normalize_server(str(c.get('region', '') or c.get('server', ''))) == server]
    return matches[0] if len(matches) == 1 else None


def clear_user_pending(context: dict[str, Any], target_user_id: str, *, load_json: Callable[[Path, Any], Any], save_json: Callable[[Path, Any], None], pending_bind_path: Path, pending_query_path: Path, pending_clan_query_path: Path) -> None:
    pending_paths = {
        'bind': pending_bind_path,
        'query': pending_query_path,
        'clan': pending_clan_query_path,
    }
    group_id = str(context.get('group_id') or '')
    key = f'{group_id}:{target_user_id}'
    for path in pending_paths.values():
        data = load_json(path, {})
        data.pop(key, None)
        save_json(path, data)


def store_detail_query(group_id: str, user_id: str, payload: dict[str, Any], *, load_json: Callable[[Path, Any], Any], save_json: Callable[[Path, Any], None], pending_detail_query_path: Path) -> None:
    data = load_json(pending_detail_query_path, {})
    key = f"{str(group_id or '').strip()}:{str(user_id or '').strip()}"
    data[key] = payload
    save_json(pending_detail_query_path, data)


def load_detail_query(group_id: str, user_id: str, *, load_json: Callable[[Path, Any], Any], save_json: Callable[[Path, Any], None], parse_iso: Callable[[str], datetime | None], utc_now: Callable[[], datetime], pending_detail_query_path: Path) -> tuple[dict[str, Any] | None, bool]:
    data = load_json(pending_detail_query_path, {})
    key = f"{str(group_id or '').strip()}:{str(user_id or '').strip()}"
    item = data.get(key) if isinstance(data.get(key), dict) else None
    if not item:
        return None, False
    exp = parse_iso(str(item.get('expires_at') or ''))
    if exp and exp < utc_now():
        data.pop(key, None)
        save_json(pending_detail_query_path, data)
        return None, True
    return item, False


def clear_detail_query(group_id: str, user_id: str, *, load_json: Callable[[Path, Any], Any], save_json: Callable[[Path, Any], None], pending_detail_query_path: Path) -> None:
    data = load_json(pending_detail_query_path, {})
    key = f"{str(group_id or '').strip()}:{str(user_id or '').strip()}"
    data.pop(key, None)
    save_json(pending_detail_query_path, data)


def purge_expired_detail_queries(*, load_json: Callable[[Path, Any], Any], save_json: Callable[[Path, Any], None], parse_iso: Callable[[str], datetime | None], utc_now: Callable[[], datetime], pending_detail_query_path: Path) -> int:
    data = load_json(pending_detail_query_path, {})
    now = utc_now()
    removed = 0
    for k, v in list((data or {}).items()):
        if not isinstance(v, dict):
            data.pop(k, None)
            removed += 1
            continue
        exp = parse_iso(str(v.get('expires_at') or ''))
        if exp and exp < now:
            data.pop(k, None)
            removed += 1
    if removed:
        save_json(pending_detail_query_path, data)
    return removed
