#!/usr/bin/env bash
set -euo pipefail

systemctl --user restart openclaw-mock-inbound.service
systemctl --user restart openclaw-message-bridge.service

echo 'restarted:'
systemctl --user --no-pager --full status openclaw-mock-inbound.service openclaw-message-bridge.service || true
