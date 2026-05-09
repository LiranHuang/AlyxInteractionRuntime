#!/usr/bin/env bash
set -euo pipefail
cd /home/leon/OpenClawWorkspaces/message_bridge
python3 -m uvicorn app.server:app --host 127.0.0.1 --port 18910 --reload
