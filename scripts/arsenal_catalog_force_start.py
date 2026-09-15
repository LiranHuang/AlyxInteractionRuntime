#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qq_agent_service.app import arsenal_catalog_update_runner


def main() -> int:
    parser = argparse.ArgumentParser(description='Issue and consume one local single-use arsenal catalog forced-start request.')
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--url', default='http://127.0.0.1:18910/internal/arsenal-catalog-start')
    parser.add_argument('--wait-launch-seconds', type=int, default=90)
    args = parser.parse_args()

    issued = arsenal_catalog_update_runner.issue_forced_start_request(args.run_id)
    payload = json.dumps({
        'nonce': issued['nonce'],
        'run_id': issued['run_id'],
        'wait_launch_seconds': max(1, min(300, int(args.wait_launch_seconds))),
    }).encode('utf-8')
    request = urllib.request.Request(
        args.url,
        data=payload,
        headers={'Content-Type': 'application/json'},
        method='POST',
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=30) as response:
        result = json.loads(response.read().decode('utf-8'))
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if bool(result.get('ok')) else 1


if __name__ == '__main__':
    raise SystemExit(main())
