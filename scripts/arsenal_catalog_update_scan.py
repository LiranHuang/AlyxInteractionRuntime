#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from plugins.arsenal import catalog_update_flow as arsenal_catalog_update_flow


def main() -> int:
    parser = argparse.ArgumentParser(description='Start the QQMA-controlled arsenal catalog update scan.')
    parser.add_argument('--run-id', default='')
    parser.add_argument('--operator-user-id', default=arsenal_catalog_update_flow.DEFAULT_OPERATOR_USER_ID)
    parser.add_argument('--server', default=arsenal_catalog_update_flow.DEFAULT_SERVER)
    parser.add_argument('--wait-launch-seconds', type=int, default=90)
    args = parser.parse_args()
    result = arsenal_catalog_update_flow.start_catalog_update(
        run_id=args.run_id or None,
        operator_user_id=args.operator_user_id,
        server=args.server,
        wait_launch_seconds=args.wait_launch_seconds,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if result.get('started') else 1


if __name__ == '__main__':
    raise SystemExit(main())
