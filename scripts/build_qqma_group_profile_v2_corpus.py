"""Build the deployable group_profile_v2 corpus for all active L2 groups.

Deterministic mode is the safe deploy path (no model/session dependency); pass
--mode llm explicitly when an operator has approved extractor calls.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from qq_agent_service.app.qqma_memory_v2.build_l3_user_profile import build_l3_group_profiles


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--db-path')
    parser.add_argument('--output-root')
    parser.add_argument('--mode', choices=('deterministic_debug', 'llm'), default='deterministic_debug')
    parser.add_argument('--max-groups', type=int, default=100)
    parser.add_argument('--min-l2-items', type=int, default=2)
    parser.add_argument('--max-l2-items-per-group', type=int, default=48)
    parser.add_argument('--refresh-kg', action=argparse.BooleanOptionalAction, default=True)
    args = parser.parse_args()
    result = build_l3_group_profiles(
        db_path=Path(args.db_path) if args.db_path else None,
        output_root=Path(args.output_root) if args.output_root else None,
        mode=args.mode,
        max_groups=args.max_groups,
        min_l2_items=args.min_l2_items,
        max_l2_items_per_group=args.max_l2_items_per_group,
        refresh_kg=args.refresh_kg,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get('ok') else 1


if __name__ == '__main__':
    raise SystemExit(main())
