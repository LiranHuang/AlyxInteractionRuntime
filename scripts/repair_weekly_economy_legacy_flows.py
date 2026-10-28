#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import shutil
from datetime import datetime
from pathlib import Path

from plugins.economy.state import merit_economy


def main() -> int:
    parser = argparse.ArgumentParser(description='Repair legacy weekly economy flows that incorrectly paid subgroups from the legion fund.')
    parser.add_argument('week_id')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()

    backup_path = ''
    if args.apply and merit_economy.ECONOMY_PATH.exists():
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
        backup = merit_economy.ECONOMY_PATH.with_suffix(merit_economy.ECONOMY_PATH.suffix + f'.bak-legacy-flow-{args.week_id}-{stamp}')
        shutil.copy2(merit_economy.ECONOMY_PATH, backup)
        backup_path = str(backup)
        result = merit_economy.repair_legacy_weekly_settlement_flows(args.week_id)
    else:
        with merit_economy.EconomyLock():
            data = merit_economy.load_economy_unlocked()
            rows = [
                row for row in data.get('transactions', []) if isinstance(row, dict)
                and str(row.get('week_id') or '') == args.week_id
                and str(row.get('type') or '') == 'weekly_merit_settlement'
                and str(row.get('source') or '') == '军团基金'
                and not bool((row.get('meta') or {}).get('legacy_flow_repaired'))
            ]
        result = {'changed': bool(rows), 'week_id': args.week_id, 'dry_run': True, 'candidate_count': len(rows), 'candidate_rows': rows}
    if backup_path:
        result['backup_path'] = backup_path
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
