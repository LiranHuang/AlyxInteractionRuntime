#!/usr/bin/env bash
set -euo pipefail
/home/leon/.npm-global/bin/openclaw agent --agent qqmanageragent --local --json --thinking minimal --timeout 20 --message '只返回JSON:{"reply":"ok","safety":"ok","reason":""}{"content":"hi","task_type":"chat","recent":[],"reply_style":"concise"}' >/dev/null
printf 'warmup done\n'
