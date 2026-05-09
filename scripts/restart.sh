#!/usr/bin/env bash
set -euo pipefail
systemctl --user restart qqagent-worker.service
systemctl --user restart qqagent.service
printf '== qqagent-worker ==\n'
systemctl --user --no-pager --full status qqagent-worker.service --lines=0 || true
printf '\n== qqagent ==\n'
systemctl --user --no-pager --full status qqagent.service --lines=0 || true
