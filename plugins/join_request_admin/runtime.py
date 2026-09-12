from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

from qq_agent_service.app import acl

SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'qq_agent_service'
STATE_DIR = SERVICE_ROOT / 'state/join_request'
PROCESSED = STATE_DIR / 'processed_requests.json'
PENDING = STATE_DIR / 'pending_card_updates.json'


def _load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    except Exception:
        return {}


def _save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def _cleanup() -> tuple[int, int]:
    now = time.time()
    removed_processed = 0
    removed_pending = 0
    p1 = _load(PROCESSED)
    for k, v in list(p1.items()):
        ts = str((v or {}).get('approved_at') or '')
        try:
            t = datetime.fromisoformat(ts).timestamp()
        except Exception:
            t = now
        if now - t > 30 * 86400:
            p1.pop(k, None)
            removed_processed += 1
    _save(PROCESSED, p1)
    p2 = _load(PENDING)
    for k, v in list(p2.items()):
        ts = str((v or {}).get('created_at') or '')
        try:
            t = datetime.fromisoformat(ts).timestamp()
        except Exception:
            t = now
        if now - t > 86400:
            p2.pop(k, None)
            removed_pending += 1
    _save(PENDING, p2)
    return removed_processed, removed_pending


def try_handle(content: str, context: dict | None = None):
    text = str(content or '').strip()
    if text not in {'查看加群审核记录', '查看待设置名片', '清理过期加群记录'}:
        return None
    uid = str((context or {}).get('user_id') or '')
    if not acl.is_leader_or_above(uid):
        return {'handled': True, 'reply': '该功能仅团长/副团长可用喵。'}
    processed = _load(PROCESSED)
    pending = _load(PENDING)
    if text == '查看待设置名片':
        rows = list(pending.values())[:10]
        if not rows:
            return {'handled': True, 'reply': '当前没有待设置名片记录喵。'}
        lines = ['待设置名片（最多10条）：']
        for r in rows:
            lines.append(f"- 群{r.get('group_id','')} 用户{r.get('user_id','')}: {r.get('division','')} {r.get('game_id','')}")
        return {'handled': True, 'reply': '\n'.join(lines)}
    if text == '清理过期加群记录':
        rp, rpd = _cleanup()
        return {'handled': True, 'reply': f'已清理过期记录：processed {rp} 条，pending {rpd} 条。'}
    approved = manual = failed = 0
    for v in processed.values() if isinstance(processed, dict) else []:
        s = str((v or {}).get('status') or '')
        if s == 'approved':
            approved += 1
        elif s == 'manual_review':
            manual += 1
        elif s == 'failed':
            failed += 1
    reply = (
        '加群审核统计：\n'
        f'- 自动通过：{approved}\n'
        f'- 人工审核：{manual}\n'
        f'- 自动处理失败：{failed}\n'
        f'- 待设置名片：{len(pending) if isinstance(pending, dict) else 0}'
    )
    return {'handled': True, 'reply': reply}
