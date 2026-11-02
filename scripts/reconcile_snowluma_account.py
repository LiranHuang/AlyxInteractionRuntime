#!/usr/bin/env python3
"""Compatibility CLI for the AIR-owned SnowLuma account lifecycle."""

from __future__ import annotations

import argparse
import asyncio
import json
import os

from alyx_interaction_runtime.app.snowluma_account_lifecycle import reconcile_once, run_account_lifecycle


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--interval", type=float, default=None)
    args = parser.parse_args()
    if args.interval is not None:
        os.environ["ALYX_SNOWLUMA_ACCOUNT_POLL_SECONDS"] = str(max(1.0, args.interval))
    if not args.watch:
        state = reconcile_once()
        print(
            json.dumps(
                {key: value for key, value in state.items() if key != "webui_credential"},
                ensure_ascii=False,
            )
        )
        return 0
    try:
        asyncio.run(run_account_lifecycle(asyncio.Event()))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
