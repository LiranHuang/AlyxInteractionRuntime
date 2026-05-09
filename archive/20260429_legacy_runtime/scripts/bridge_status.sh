#!/usr/bin/env bash
set -euo pipefail

echo '=== openclaw-message-bridge ==='
systemctl --user status openclaw-message-bridge.service --no-pager || true
echo
echo '=== openclaw-mock-inbound ==='
systemctl --user status openclaw-mock-inbound.service --no-pager || true
echo
echo '=== ports ==='
ss -ltnp | grep -E '18910|18912' || true
echo
echo '=== health ==='
curl -s http://127.0.0.1:18910/health || true
echo
curl -s http://127.0.0.1:18912/health || true
echo
