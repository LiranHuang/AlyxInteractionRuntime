from __future__ import annotations

import os
from pathlib import Path


OPENCLAW_BIN = str(Path(os.environ.get('OPENCLAW_BIN') or '/home/leon/.npm-global/bin/openclaw').expanduser())
OPENCLAW_NODE_BIN_DIR = str(Path(os.environ.get('OPENCLAW_NODE_BIN_DIR') or '/home/leon/.nvm/versions/node/v24.18.0/bin').expanduser())


def openclaw_cli_env() -> dict[str, str]:
    env = dict(os.environ)
    path_parts = [
        OPENCLAW_NODE_BIN_DIR,
        str(Path(OPENCLAW_BIN).expanduser().parent),
        str(env.get('PATH') or ''),
    ]
    env['PATH'] = ':'.join(part for part in path_parts if part)
    return env
