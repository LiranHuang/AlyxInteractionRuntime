#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json

from qq_agent_service.app import arsenal_catalog_update_recording


def main() -> int:
    parser = argparse.ArgumentParser(description='Apply recorded QQMA arsenal product facts to shop_front.json.')
    parser.add_argument('--run-id', required=True)
    args = parser.parse_args()
    result = arsenal_catalog_update_recording.apply_recorded_run(args.run_id)
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if result.get('ok') else 1


if __name__ == '__main__':
    raise SystemExit(main())
