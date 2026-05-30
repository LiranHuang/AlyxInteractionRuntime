from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SERVICE_ROOT = Path(__file__).resolve().parents[1]
CACHE_PATH = SERVICE_ROOT / 'state' / 'tank_stats' / 'wotinspector_armor_cache.json'
LOG_PATH = SERVICE_ROOT / 'logs' / 'qqagent.log'
CACHE_TTL = timedelta(days=30)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _log(event_type: str, payload: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return default


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(path)


def _cache_get(key: str) -> dict[str, Any] | None:
    data = _load_json(CACHE_PATH, {})
    if not isinstance(data, dict):
        return None
    item = data.get(key)
    if not isinstance(item, dict):
        return None
    try:
        fetched = datetime.fromisoformat(str(item.get('fetched_at') or ''))
        if _utc_now() - fetched > CACHE_TTL:
            return None
    except Exception:
        return None
    return item


def _cache_set(key: str, value: dict[str, Any]) -> None:
    data = _load_json(CACHE_PATH, {})
    if not isinstance(data, dict):
        data = {}
    data[key] = value
    _save_json(CACHE_PATH, data)


def _fetch_text(url: str) -> tuple[str, int, str]:
    req = urllib.request.Request(url, headers={'User-Agent': 'QQAgent/1.0'})
    with urllib.request.urlopen(req, timeout=15) as resp:
        body = resp.read().decode('utf-8', errors='replace')
        return body, int(getattr(resp, 'status', 200) or 200), str(resp.headers.get('content-type') or '')


def _try_parse_triplet(html: str) -> tuple[dict[str, Any], str] | None:
    text = re.sub(r'<[^>]+>', ' ', html)
    text = re.sub(r'\s+', ' ', text)
    # very tolerant fallback parse: find two armor triplets near hull/turret words
    def pick_triplet(anchor: str) -> dict[str, int] | None:
        m = re.search(rf'{anchor}.{{0,80}}?(\d{{2,3}})\D+(\d{{2,3}})\D+(\d{{2,3}})', text, re.I)
        if not m:
            return None
        return {'front': int(m.group(1)), 'side': int(m.group(2)), 'rear': int(m.group(3))}

    hull = pick_triplet('hull|车体')
    turret = pick_triplet('turret|炮塔')
    if not hull and not turret:
        return None
    return ({'hull': hull or {'front': None, 'side': None, 'rear': None}, 'turret': turret or {'front': None, 'side': None, 'rear': None}, 'source': 'WotInspector'}, 'parsed_text')


def fetch_armor(canonical_name: str, slug: str, tank_id: str = '') -> dict[str, Any] | None:
    key = (slug or canonical_name or '').strip().lower()
    if not key:
        return None
    cached = _cache_get(key)
    if cached:
        _log('tank_stats_armor_cache_hit', {'tank': canonical_name or slug, 'field': 'armor', 'primary_source': 'BlitzKit', 'fallback_source': 'WotInspector', 'cache_hit': True})
        return cached.get('armor') if isinstance(cached.get('armor'), dict) else None

    # WotInspector URL styles vary; try a couple.
    cands = [
        f"https://armor.wotinspector.com/en/blitz/{urllib.parse.quote((canonical_name or '').replace(' ', '_'))}",
        f"https://armor.wotinspector.com/en/blitz/{urllib.parse.quote(slug or '')}",
    ]
    if str(tank_id or '').strip() and str(slug or '').strip():
        cands.insert(0, f"https://armor.wotinspector.com/en/blitz/{urllib.parse.quote(str(tank_id))}-{urllib.parse.quote(str(slug))}/")
    for url in cands:
        try:
            html, status, ctype = _fetch_text(url)
            _log('tank_stats_armor_fallback_http_summary', {
                'url': url,
                'http_status': status,
                'content_length': len(html),
                'content_type': ctype,
                'body_preview': html[:150].replace('\n', ' '),
            })
            parsed = _try_parse_triplet(html)
            if parsed:
                armor, mode = parsed
                _cache_set(key, {'fetched_at': _utc_now().isoformat(), 'url': url, 'armor': armor, 'mode': mode})
                return {'hull': armor.get('hull'), 'turret': armor.get('turret'), 'source': 'WotInspector', 'url': url}
            if 'script' in html.lower() and 'not found' not in html.lower():
                _log('wotinspector_armor_dynamic_page_unparseable', {'url': url, 'http_status': status, 'content_length': len(html)})
        except Exception:
            continue
    return None
