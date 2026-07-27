#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qq_agent_service.app import qqma_recharge_queue


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Start the QQMA intervention WOTB recharge flow for one confirmed order.")
    parser.add_argument("--order-id", required=True, help="Confirmed arsenal order id")
    parser.add_argument("--operator-user-id", required=True, help="Operator user id")
    parser.add_argument("--skip-final-authorization-click", action="store_true", help="Do not click the final Steam authorization button")
    parser.add_argument("--dry-run", action="store_true", help="Build the dispatch without starting runtime flow")
    parser.add_argument("--no-runtime-notice", action="store_true", help="Suppress the human-readable runtime notice in the output")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    result = qqma_recharge_queue.dispatch_qqma_intervention_order(
        args.order_id,
        args.operator_user_id,
        skip_final_authorization_click=bool(args.skip_final_authorization_click),
        dry_run=bool(args.dry_run),
        include_runtime_notice=not bool(args.no_runtime_notice),
    )
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
