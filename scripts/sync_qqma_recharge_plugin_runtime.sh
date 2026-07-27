#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PLUGIN_DIR="${ROOT}/plugins/qqma-recharge-action"

cd "${PLUGIN_DIR}"

npm ci
npm test
npm run build
npm run plugin:validate

INSTALL_DIR="$(
  openclaw plugins inspect qqma-recharge-action --runtime --json \
    | python3 -c 'import json,sys; data=json.load(sys.stdin); print((((data.get("plugin") or {}).get("rootDir")) or ((data.get("install") or {}).get("installPath")) or ""))'
)"

if [[ -z "${INSTALL_DIR}" || ! -d "${INSTALL_DIR}" ]]; then
  echo "Unable to resolve installed qqma-recharge-action rootDir" >&2
  exit 1
fi

rm -rf "${INSTALL_DIR}/dist"
cp -a "${PLUGIN_DIR}/dist" "${INSTALL_DIR}/dist"
cp -a "${PLUGIN_DIR}/openclaw.plugin.json" "${INSTALL_DIR}/openclaw.plugin.json"
cp -a "${PLUGIN_DIR}/package.json" "${INSTALL_DIR}/package.json"
cp -a "${PLUGIN_DIR}/README.md" "${INSTALL_DIR}/README.md"

systemctl --user restart openclaw-gateway.service

for _ in $(seq 1 30); do
  if openclaw plugins inspect qqma-recharge-action --runtime --json \
    | python3 -c 'import json,sys; data=json.load(sys.stdin); tools=set(((data.get("plugin") or {}).get("toolNames") or [])); imported=bool((data.get("plugin") or {}).get("imported")); raise SystemExit(0 if imported and {"qqma_recharge_action","arsenal_catalog_action","recording_product"} <= tools else 1)'; then
    echo "qqma-recharge-action runtime import OK: qqma_recharge_action arsenal_catalog_action recording_product"
    exit 0
  fi
  sleep 1
done

echo "qqma-recharge-action runtime import did not recover all expected tools after gateway restart" >&2
exit 1
