#!/usr/bin/env bash
set -euo pipefail

BASE="/home/leon/OpenClawWorkspaces/message_bridge"
SYSTEMD_USER_DIR="$HOME/.config/systemd/user"
mkdir -p "$SYSTEMD_USER_DIR"

cp "$BASE/deploy/systemd/openclaw-message-bridge.service" "$SYSTEMD_USER_DIR/"
cp "$BASE/deploy/systemd/openclaw-mock-inbound.service" "$SYSTEMD_USER_DIR/"

systemctl --user daemon-reload
systemctl --user enable openclaw-message-bridge.service
systemctl --user enable openclaw-mock-inbound.service

echo "Installed user services to: $SYSTEMD_USER_DIR"
echo "Next:"
echo "  systemctl --user start openclaw-mock-inbound.service"
echo "  systemctl --user start openclaw-message-bridge.service"
