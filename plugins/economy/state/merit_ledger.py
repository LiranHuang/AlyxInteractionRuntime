from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Any

from alyx_interaction_runtime.app.time_service import beijing_iso

# The default is the exact pre-migration state location.  Deployments may bind
# one private volume per AIR instance through ALYX_ECONOMY_STATE_DIR without
# coupling this plugin-owned store to the framework configuration loader.
_PROJECT_ROOT = Path(__file__).resolve().parents[3]
STATE_DIR = Path(os.getenv('ALYX_ECONOMY_STATE_DIR') or (_PROJECT_ROOT / 'alyx_interaction_runtime' / 'state' / 'merit')).expanduser().resolve()
LEDGER_PATH = STATE_DIR / 'ledger.jsonl'
AUDIT_PATH = STATE_DIR / 'audit.jsonl'


def ensure_state_dir() -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)


def new_tx_id(prefix: str = 'tx') -> str:
    return f'{prefix}_{beijing_iso().replace(":", "").replace("-", "").replace("+", "p")}_{uuid.uuid4().hex[:8]}'


def append_jsonl(path: Path, row: dict[str, Any]) -> None:
    ensure_state_dir()
    with path.open('a', encoding='utf-8') as f:
        f.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + '\n')


def append_ledger(row: dict[str, Any]) -> dict[str, Any]:
    record = dict(row)
    record.setdefault('tx_id', new_tx_id('tx'))
    record.setdefault('created_at', beijing_iso())
    append_jsonl(LEDGER_PATH, record)
    return record


def append_audit(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    record = {
        'audit_id': new_tx_id('audit'),
        'event_type': event_type,
        'payload': payload,
        'created_at': beijing_iso(),
    }
    append_jsonl(AUDIT_PATH, record)
    return record


def read_ledger_for_user(user_id: str, limit: int = 10) -> list[dict[str, Any]]:
    uid = str(user_id or '').strip()
    if not uid or not LEDGER_PATH.exists():
        return []
    rows: list[dict[str, Any]] = []
    try:
        with LEDGER_PATH.open('r', encoding='utf-8') as f:
            for line in f:
                try:
                    row = json.loads(line)
                except Exception:
                    continue
                if str(row.get('user_id') or '') == uid:
                    rows.append(row)
    except Exception:
        return []
    return rows[-max(1, int(limit)):]


def read_all_ledger(limit: int = 50) -> list[dict[str, Any]]:
    if not LEDGER_PATH.exists():
        return []
    rows: list[dict[str, Any]] = []
    try:
        with LEDGER_PATH.open('r', encoding='utf-8') as f:
            for line in f:
                try:
                    rows.append(json.loads(line))
                except Exception:
                    continue
    except Exception:
        return []
    return rows[-max(1, int(limit)):]
