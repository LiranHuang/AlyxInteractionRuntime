#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from typing import Any

RECOVERY_ID = 'merit_ledger_recovery_20260911'
RESET_CUTOFF = '2026-09-11T00:52:27+08:00'


def _is_real_qq_user(user_id: str) -> bool:
    return user_id.isdigit() and len(user_id) >= 6


def _load_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise RuntimeError(f'expected object: {path}')
    return data


def _load_ledger(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for line_no, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f'invalid ledger JSON at line {line_no}') from exc
        if not isinstance(row, dict):
            raise RuntimeError(f'invalid ledger row at line {line_no}')
        tx_id = str(row.get('tx_id') or '')
        if tx_id and tx_id in seen:
            raise RuntimeError(f'duplicate tx_id: {tx_id}')
        if tx_id:
            seen.add(tx_id)
        rows.append(row)
    return rows


def build_targets(rows: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    targets: dict[str, dict[str, int]] = {}
    for row in rows:
        if str(row.get('type') or '') == 'merit_balance_recovery':
            continue
        uid = str(row.get('user_id') or '').strip()
        if not _is_real_qq_user(uid):
            continue
        required = ('balance_before', 'balance_after', 'frozen_before', 'frozen_after')
        if any(key not in row for key in required):
            raise RuntimeError(f'incomplete balance row for {uid}: {row.get("tx_id")}')
        before_available = int(row['balance_before'] or 0)
        after_available = int(row['balance_after'] or 0)
        before_frozen = int(row['frozen_before'] or 0)
        after_frozen = int(row['frozen_after'] or 0)
        if uid not in targets:
            opening_total = before_available + before_frozen
            targets[uid] = {
                'available': before_available,
                'frozen': before_frozen,
                'lifetime_earned': max(0, opening_total),
                'lifetime_spent': 0,
            }
        target = targets[uid]
        available_delta = after_available - before_available
        frozen_delta = after_frozen - before_frozen
        total_delta = available_delta + frozen_delta
        target['available'] += available_delta
        target['frozen'] += frozen_delta
        if total_delta > 0:
            target['lifetime_earned'] += total_delta
        elif total_delta < 0:
            target['lifetime_spent'] += -total_delta
    for uid, target in targets.items():
        if target['available'] < 0 or target['frozen'] < 0:
            raise RuntimeError(f'negative reconstructed balance for {uid}: {target}')
        if target['lifetime_earned'] - target['lifetime_spent'] != target['available'] + target['frozen']:
            raise RuntimeError(f'incoherent reconstructed lifetime totals for {uid}: {target}')
    return targets


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    fd, tmp_name = tempfile.mkstemp(prefix='assets.recovery.', suffix='.tmp', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def prepare_recovery(assets: dict[str, Any], targets: dict[str, dict[str, int]], created_at: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    migrations = assets.setdefault('migrations', {})
    if migrations.get(RECOVERY_ID):
        raise RuntimeError(f'recovery already applied: {migrations[RECOVERY_ID]}')
    users = assets.setdefault('users', {})
    transactions = assets.setdefault('transactions', [])
    recovery_rows: list[dict[str, Any]] = []
    for uid in sorted(targets):
        target = targets[uid]
        user = users.get(uid)
        if not isinstance(user, dict):
            user = {'wallet': {}, 'items': {}, 'created_at': created_at, 'updated_at': created_at}
            users[uid] = user
        wallet = user.get('wallet') if isinstance(user.get('wallet'), dict) else {}
        before_available = int(wallet.get('available', 0) or 0)
        before_frozen = int(wallet.get('frozen', 0) or 0)
        wallet.update({
            'user_id': uid,
            'available': target['available'],
            'frozen': target['frozen'],
            'lifetime_earned': target['lifetime_earned'],
            'lifetime_spent': target['lifetime_spent'],
            'created_at': wallet.get('created_at') or user.get('created_at') or created_at,
            'updated_at': created_at,
        })
        user['wallet'] = wallet
        user.setdefault('items', {})
        user.setdefault('created_at', created_at)
        user['updated_at'] = created_at
        if before_available != target['available'] or before_frozen != target['frozen']:
            tx = {
                'tx_id': f'recovery_{uid}_{uuid.uuid4().hex[:10]}',
                'created_at': created_at,
                'user_id': uid,
                'type': 'merit_balance_recovery',
                'amount': abs(target['available'] - before_available) + abs(target['frozen'] - before_frozen),
                'balance_before': before_available,
                'balance_after': target['available'],
                'frozen_before': before_frozen,
                'frozen_after': target['frozen'],
                'reason': f'{RECOVERY_ID}: rebuild from canonical ledger through service freeze',
                'operator_user_id': 'system_recovery',
                'recovery_id': RECOVERY_ID,
                'reset_cutoff': RESET_CUTOFF,
            }
            transactions.append(dict(tx))
            recovery_rows.append(tx)
    if len(transactions) > 1000:
        assets['transactions'] = transactions[-1000:]
    migrations[RECOVERY_ID] = created_at
    return assets, recovery_rows


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--assets', type=Path, required=True)
    parser.add_argument('--ledger', type=Path, required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()

    assets = _load_json(args.assets)
    rows = _load_ledger(args.ledger)
    targets = build_targets(rows)
    current_users = assets.get('users') if isinstance(assets.get('users'), dict) else {}
    current_total = sum(int(((row or {}).get('wallet') or {}).get('available', 0) or 0) for row in current_users.values() if isinstance(row, dict))
    target_total = sum(row['available'] for row in targets.values())
    target_frozen = sum(row['frozen'] for row in targets.values())
    def current_wallet_value(uid: str, field: str) -> int:
        user = current_users.get(uid) if isinstance(current_users.get(uid), dict) else {}
        wallet = user.get('wallet') if isinstance(user.get('wallet'), dict) else {}
        return int(wallet.get(field, 0) or 0)

    changed = sum(
        1
        for uid, target in targets.items()
        if current_wallet_value(uid, 'available') != target['available']
        or current_wallet_value(uid, 'frozen') != target['frozen']
    )
    print(json.dumps({
        'recovery_id': RECOVERY_ID,
        'real_users': len(targets),
        'current_available_total': current_total,
        'target_available_total': target_total,
        'target_frozen_total': target_frozen,
        'changed_wallets': changed,
        'apply': args.apply,
    }, ensure_ascii=False, sort_keys=True))

    if not args.apply:
        return

    created_at = datetime.now(ZoneInfo('Asia/Shanghai')).isoformat(timespec='seconds')
    restored, recovery_rows = prepare_recovery(assets, targets, created_at)
    _atomic_write_json(args.assets, restored)
    if recovery_rows:
        with args.ledger.open('a', encoding='utf-8') as stream:
            for row in recovery_rows:
                stream.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + '\n')
            stream.flush()
            os.fsync(stream.fileno())
    print(json.dumps({'applied': True, 'recovery_transactions': len(recovery_rows)}, ensure_ascii=False, sort_keys=True))


if __name__ == '__main__':
    main()
