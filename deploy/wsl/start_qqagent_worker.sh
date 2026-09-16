#!/usr/bin/env bash
set -euo pipefail

repo_root="${QQAGENT_REPO_ROOT:-/home/leon/OpenClawWorkspaces/QQAgent}"
node_bin="${QQAGENT_NODE_BIN:-/home/leon/.nvm/versions/node/v24.18.0/bin/node}"

exec "${node_bin}" "${repo_root}/qq_agent_service/node_helpers/openclaw_gateway_worker_server.js"
