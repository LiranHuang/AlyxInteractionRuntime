from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from qq_agent_service.app.audit_logger import audit, preview_text

SERVICE_ROOT = Path(__file__).resolve().parents[1]
STICKER_ROOT = (SERVICE_ROOT / 'assets' / 'stickers').resolve()
MANIFEST_PATH = STICKER_ROOT / 'manifest.json'
TOKEN_RE = re.compile(r'(\[\[\s*sticker\s*:\s*([A-Za-z0-9_-]{1,64})\s*\]\]|\[\s*STICKER\s*:\s*([A-Za-z0-9_-]{1,64})\s*\])', re.I)
ALLOWED_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.webp', '.gif'}


def _load_manifest() -> dict[str, Any]:
    try:
        data = json.loads(MANIFEST_PATH.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _manifest_stickers() -> dict[str, Any]:
    data = _load_manifest()
    stickers = data.get('stickers') if isinstance(data.get('stickers'), dict) else {}
    return stickers


def sticker_ids() -> list[str]:
    return sorted(_manifest_stickers().keys())


def sticker_catalog(max_items: int = 20) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for sid, item in sorted(_manifest_stickers().items()):
        if not re.fullmatch(r'[a-z0-9_-]{1,64}', str(sid or '')):
            continue
        if isinstance(item, str):
            out.append({'id': sid, 'file': item, 'description': '', 'tags': []})
        elif isinstance(item, dict):
            tags = item.get('tags') if isinstance(item.get('tags'), list) else []
            out.append({
                'id': sid,
                'file': str(item.get('file') or ''),
                'description': str(item.get('description') or ''),
                'tags': [str(x) for x in tags[:8] if str(x or '').strip()],
            })
        if len(out) >= max(1, int(max_items or 20)):
            break
    return out


def sticker_prompt_catalog(max_items: int = 20) -> str:
    lines: list[str] = []
    for item in sticker_catalog(max_items=max_items):
        sid = str(item.get('id') or '')
        desc = str(item.get('description') or '').strip()
        tags = '、'.join(str(x) for x in (item.get('tags') or []) if str(x).strip())
        hint = desc or tags or '无说明'
        if desc and tags:
            hint = f'{desc}；标签：{tags}'
        lines.append(f'- [[sticker:{sid}]]：{hint}')
    return '\n'.join(lines)


def resolve_sticker_path(sticker_id: str) -> Path | None:
    sid = str(sticker_id or '').strip().lower()
    if not re.fullmatch(r'[a-z0-9_-]{1,64}', sid):
        audit('sticker_id_rejected', sticker_id=preview_text(sticker_id, 80), reason='invalid_id')
        return None
    item = _manifest_stickers().get(sid)
    if isinstance(item, str):
        file_name = item
    elif isinstance(item, dict):
        file_name = str(item.get('file') or '')
    else:
        audit('sticker_id_rejected', sticker_id=sid, reason='not_in_manifest')
        return None
    if not file_name or Path(file_name).is_absolute() or '..' in Path(file_name).parts:
        audit('sticker_id_rejected', sticker_id=sid, reason='unsafe_manifest_path', file=preview_text(file_name, 120))
        return None
    candidate = (STICKER_ROOT / file_name).resolve()
    try:
        candidate.relative_to(STICKER_ROOT)
    except Exception:
        audit('sticker_id_rejected', sticker_id=sid, reason='outside_root', file=preview_text(str(candidate), 160))
        return None
    if candidate.suffix.lower() not in ALLOWED_EXTENSIONS:
        audit('sticker_id_rejected', sticker_id=sid, reason='bad_extension', file=preview_text(str(candidate), 160))
        return None
    if not candidate.exists() or not candidate.is_file():
        audit('sticker_id_rejected', sticker_id=sid, reason='missing_file', file=preview_text(str(candidate), 160))
        return None
    return candidate


def has_sticker_token(text: str) -> bool:
    return bool(TOKEN_RE.search(str(text or '')))


def split_text_and_stickers(text: str) -> list[dict[str, str]]:
    src = str(text or '')
    out: list[dict[str, str]] = []
    pos = 0
    for match in TOKEN_RE.finditer(src):
        if match.start() > pos:
            out.append({'type': 'text', 'text': src[pos:match.start()]})
        sid = str(match.group(2) or match.group(3) or '').strip().lower()
        path = resolve_sticker_path(sid)
        if path:
            out.append({'type': 'sticker', 'id': sid, 'path': str(path)})
        else:
            out.append({'type': 'text', 'text': match.group(0)})
        pos = match.end()
    if pos < len(src):
        out.append({'type': 'text', 'text': src[pos:]})
    # Avoid sending whitespace-only text around standalone stickers.
    cleaned: list[dict[str, str]] = []
    for part in out:
        if part.get('type') == 'text' and not str(part.get('text') or '').strip():
            continue
        cleaned.append(part)
    return cleaned
