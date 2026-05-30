#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys

from qq_agent_service.app.local_tank_db import build_local_db, load_local_db, validate_local_tank_database


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--force', action='store_true')
    ap.add_argument('--tank', type=str, default='')
    ap.add_argument('--report-missing', action='store_true')
    ap.add_argument('--validate-only', action='store_true')
    args = ap.parse_args()

    if args.validate_only:
        db = load_local_db()
        vr = validate_local_tank_database(db if isinstance(db, dict) else {})
        print(json.dumps(vr, ensure_ascii=False, indent=2))
        return 0 if vr.get('valid') else 2

    out = build_local_db(
        force_refresh_defs=True,
        dry_run=args.dry_run,
        force=args.force,
        only_tank=args.tank,
        report_missing=args.report_missing,
    )
    print({'tank_count': out.get('tank_count'), 'generated_at': out.get('generated_at')})
    return 0


if __name__ == '__main__':
    sys.exit(main())
