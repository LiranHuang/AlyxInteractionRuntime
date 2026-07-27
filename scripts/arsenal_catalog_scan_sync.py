#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qq_agent_service.app import arsenal_catalog_sync


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run one arsenal catalog live scan/update pass.")
    parser.add_argument("--no-notice", action="store_true", help="run the live scan but suppress QQMA group launch notices")
    parser.add_argument("--reuse-open-session", action="store_true", help="do not relaunch the game; reuse the already-open WOTB session")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    result = arsenal_catalog_sync.run_scan_and_update(
        force=True,
        send_notices=not args.no_notice,
        launch_game=not args.reuse_open_session,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("submitted") else 1


if __name__ == "__main__":
    raise SystemExit(main())
