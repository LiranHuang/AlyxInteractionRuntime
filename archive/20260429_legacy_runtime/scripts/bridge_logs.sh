#!/usr/bin/env bash
set -euo pipefail

journalctl --user -u openclaw-mock-inbound.service -u openclaw-message-bridge.service -f
