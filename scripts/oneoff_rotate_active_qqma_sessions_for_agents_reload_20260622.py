from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

from alyx_interaction_runtime.app.openclaw_persistent_backend import QQMA_SESSION_CONTRACT_GENERATION
from alyx_interaction_runtime.app.qqma_session_routes import ROUTES_PATH, SESSION_MAP_PATH, session_key_for_route


def _read_json(path: Path) -> dict[str, Any]:
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding='utf-8'))
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}
    return {}


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding='utf-8')
    tmp.replace(path)


def _now_iso() -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def _route_scope(route: dict[str, Any]) -> str:
    return 'group' if str(route.get('group_id') or '').strip() else 'private'


def rotate(*, dry_run: bool) -> dict[str, Any]:
    routes = _read_json(ROUTES_PATH)
    session_map = _read_json(SESSION_MAP_PATH)
    now = _now_iso()
    reset_generation = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + f'-agents-{int(time.time() * 1000) % 1000000:06d}'
    rotated: list[dict[str, str]] = []

    for route_key, route_value in sorted(routes.items()):
        if not isinstance(route_value, dict):
            continue
        route = dict(route_value)
        old_route_session = str(route.get('session_id') or '').strip()
        old_map = session_map.get(route_key) if isinstance(session_map.get(route_key), dict) else {}
        old_map_session = str(old_map.get('session_key') or '').strip()
        new_session = session_key_for_route(route_key, reset_generation)

        map_entry = dict(old_map)
        map_entry.update({
            'session_key': new_session,
            'scope': _route_scope(route),
            'group_id': str(route.get('group_id') or '').strip(),
            'user_id': '' if str(route.get('group_id') or '').strip() else str(route.get('user_id') or '').strip(),
            'lane': str(route.get('lane') or '').strip(),
            'updated_at': now,
            'reset_at': now,
            'reset_generation': reset_generation,
            'previous_session_key': old_map_session or old_route_session,
            'reset_reason': 'reload_AGENTS_md_for_active_qqma_conversations',
            'qqma_session_contract_generation': QQMA_SESSION_CONTRACT_GENERATION,
        })
        if not map_entry.get('created_at'):
            map_entry['created_at'] = str(route.get('created_at') or now)
        session_map[route_key] = map_entry

        route.update({
            'session_id': new_session,
            'previous_session_id': old_route_session,
            'updated_at': now,
            'agents_reload_at': now,
            'agents_reload_generation': reset_generation,
            'last_seen_output_id': '',
            'last_seen_output_ids': [],
            'last_seen_timestamp_ms': int(time.time() * 1000),
        })
        routes[route_key] = route
        rotated.append({
            'route_key': route_key,
            'old_route_session': old_route_session,
            'old_map_session': old_map_session,
            'new_session': new_session,
        })

    if not dry_run:
        _write_json(SESSION_MAP_PATH, session_map)
        _write_json(ROUTES_PATH, routes)

    return {
        'dry_run': dry_run,
        'routes_path': str(ROUTES_PATH),
        'session_map_path': str(SESSION_MAP_PATH),
        'reset_generation': reset_generation,
        'rotated_count': len(rotated),
        'rotated': rotated,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    result = rotate(dry_run=not args.apply)
    preview = dict(result)
    preview['rotated'] = result['rotated'][:20]
    if len(result['rotated']) > 20:
        preview['rotated_truncated'] = len(result['rotated']) - 20
    print(json.dumps(preview, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
