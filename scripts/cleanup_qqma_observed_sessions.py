#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alyx_interaction_runtime.app.qqma_session_routes import cleanup_expired_observed_sessions


def main() -> int:
    result = cleanup_expired_observed_sessions()
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result.get('listener_release_ok') is True else 1


if __name__ == '__main__':
    raise SystemExit(main())
