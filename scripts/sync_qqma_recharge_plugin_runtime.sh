#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PLUGIN_DIR="${ROOT}/plugins/qqma-recharge-action"
OPENCLAW_PACKAGE_DIR=""

while IFS= read -r openclaw_command; do
  candidate_package_dir="$(dirname "$(readlink -f "${openclaw_command}")")"
  if node -e 'const p = require(process.argv[1]); process.exit(p.name === "openclaw" ? 0 : 1)' \
    "${candidate_package_dir}/package.json" 2>/dev/null; then
    OPENCLAW_PACKAGE_DIR="${candidate_package_dir}"
    break
  fi
done < <(type -aP openclaw)

if [[ -z "${OPENCLAW_PACKAGE_DIR}" ]]; then
  echo "Unable to resolve the active OpenClaw package" >&2
  exit 1
fi

cd "${PLUGIN_DIR}"

# Dependency installation is a separate bootstrap step. Deployment must not
# erase a working toolchain when registry egress is unavailable.
if [[ ! -d node_modules ]]; then
  echo "Plugin dependencies are missing; bootstrap node_modules before deployment" >&2
  exit 1
fi
if [[ -e node_modules/openclaw && ! -L node_modules/openclaw ]]; then
  echo "node_modules/openclaw must be the active runtime peer symlink" >&2
  exit 1
fi
ln -sfn "${OPENCLAW_PACKAGE_DIR}" node_modules/openclaw
npm ls --depth=0
npm test
npm run build
openclaw plugins validate --entry ./dist/index.js

INSTALL_DIR="$(
  openclaw plugins inspect qqma-recharge-action --runtime --json \
    | python3 -c 'import json,sys; data=json.load(sys.stdin); print((((data.get("plugin") or {}).get("rootDir")) or ((data.get("install") or {}).get("installPath")) or ""))'
)"

if [[ -z "${INSTALL_DIR}" || ! -d "${INSTALL_DIR}" || "$(basename "${INSTALL_DIR}")" != "qqma-recharge-action" ]]; then
  echo "Unable to resolve the installed qqma-recharge-action rootDir safely" >&2
  exit 1
fi

STAGED_DIST="$(mktemp -d "${INSTALL_DIR}/.dist.stage.XXXXXX")"
PREVIOUS_DIST="${INSTALL_DIR}/.dist.previous.$$"

cleanup() {
  rm -rf "${STAGED_DIST}"
  if [[ -d "${PREVIOUS_DIST}" ]]; then
    rm -rf "${INSTALL_DIR}/dist"
    mv "${PREVIOUS_DIST}" "${INSTALL_DIR}/dist"
  fi
}
trap cleanup EXIT

cp -R "${PLUGIN_DIR}/dist/." "${STAGED_DIST}/"
find "${STAGED_DIST}" -type d -exec chmod 0755 {} +
find "${STAGED_DIST}" -type f -exec chmod 0644 {} +

mv "${INSTALL_DIR}/dist" "${PREVIOUS_DIST}"
mv "${STAGED_DIST}" "${INSTALL_DIR}/dist"

for filename in openclaw.plugin.json package.json README.md; do
  staged_file="${INSTALL_DIR}/.${filename}.stage.$$"
  install -m 0644 "${PLUGIN_DIR}/${filename}" "${staged_file}"
  mv -f "${staged_file}" "${INSTALL_DIR}/${filename}"
done

find "${INSTALL_DIR}" -type d -exec chmod 0755 {} +
find "${INSTALL_DIR}" -type f -exec chmod 0644 {} +

if find "${INSTALL_DIR}" -xdev \( -type f -o -type d \) -perm -0002 -print -quit | grep -q .; then
  echo "Installed plugin still contains a world-writable path" >&2
  exit 1
fi

if ! diff -qr "${PLUGIN_DIR}/dist" "${INSTALL_DIR}/dist" >/dev/null; then
  echo "Installed plugin dist does not match the verified build" >&2
  exit 1
fi

rm -rf "${PREVIOUS_DIST}"
trap - EXIT

openclaw plugins doctor
openclaw plugins inspect qqma-recharge-action --runtime --json \
  | python3 -c 'import json,sys; data=json.load(sys.stdin); tools=set(((data.get("plugin") or {}).get("toolNames") or [])); imported=bool((data.get("plugin") or {}).get("imported")); raise SystemExit(0 if imported and tools == {"qqma_recharge_action","arsenal_catalog_action"} else 1)'

echo "qqma-recharge-action verified and installed: qqma_recharge_action arsenal_catalog_action"
