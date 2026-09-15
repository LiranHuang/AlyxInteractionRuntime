#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qq_agent_service.app import arsenal_catalog_update_runner


def main() -> int:
    parser = argparse.ArgumentParser(description='Resume one existing canonical arsenal catalog run.')
    parser.add_argument('run_id')
    parser.add_argument('--timeout-seconds', type=int, default=12)
    args = parser.parse_args()
    result = arsenal_catalog_update_runner.resume_catalog_session(
        args.run_id,
        timeout_seconds=max(1, min(60, int(args.timeout_seconds))),
    )
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if bool(result.get('submitted')) else 1


if __name__ == '__main__':
    raise SystemExit(main())
