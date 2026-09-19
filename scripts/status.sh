#!/usr/bin/env bash
set -euo pipefail
printf '== services ==\n'
printf '-- qqagent-worker --\n'
systemctl --user --no-pager --full status qqagent-worker.service --lines=0 || true
printf '\n-- qqagent --\n'
systemctl --user --no-pager --full status qqagent.service --lines=0 || true
printf '\n== rollback standby ==\n'
systemctl --user --no-pager --full status qqmanager.service --lines=0 || true
printf '\n== health ==\n'
printf '18910: '
curl -fsS http://127.0.0.1:18910/health || echo 'down'
printf '\n18916: '
curl -fsS http://127.0.0.1:18916/health || echo 'down'
printf '\n18913: '
curl -fsS http://127.0.0.1:18913/health || echo 'down'
printf '\n\n== listening ports ==\n'
ss -ltnp | grep -E ':(18910|18913|18914|18916)\\b' || true
