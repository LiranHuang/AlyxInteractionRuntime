#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PLUGIN_DIR="${ROOT}/plugins/qqma-recharge-action"
OPENCLAW_PACKAGE_DIR=""
OPENCLAW_NODE_BIN=""

SERVICE_EXEC="$(systemctl --user show openclaw-gateway.service -p ExecStart --value 2>/dev/null || true)"
if [[ -n "${SERVICE_EXEC}" ]]; then
  OPENCLAW_NODE_BIN="$(printf '%s\n' "${SERVICE_EXEC}" | sed -n 's/.*path=\([^ ;]*\).*/\1/p')"
  OPENCLAW_ENTRY="$(printf '%s\n' "${SERVICE_EXEC}" | sed -n 's/.*argv\[\]=[^ ]* \([^ ]*\/openclaw\/dist\/index\.js\).*/\1/p')"
  if [[ -n "${OPENCLAW_ENTRY}" ]]; then
    candidate_package_dir="$(dirname "$(dirname "${OPENCLAW_ENTRY}")")"
    if python3 -c 'import json,sys; p=json.load(open(sys.argv[1], encoding="utf-8")); raise SystemExit(0 if p.get("name") == "openclaw" else 1)' \
      "${candidate_package_dir}/package.json" 2>/dev/null; then
      OPENCLAW_PACKAGE_DIR="${candidate_package_dir}"
    fi
  fi
fi

if [[ -z "${OPENCLAW_PACKAGE_DIR}" ]]; then
  while IFS= read -r openclaw_command; do
    for candidate_package_dir in \
      "$(dirname "$(readlink -f "${openclaw_command}")")" \
      "$(dirname "${openclaw_command}")/node_modules/openclaw"; do
      if python3 -c 'import json,sys; p=json.load(open(sys.argv[1], encoding="utf-8")); raise SystemExit(0 if p.get("name") == "openclaw" else 1)' \
        "${candidate_package_dir}/package.json" 2>/dev/null; then
        OPENCLAW_PACKAGE_DIR="$(cd "${candidate_package_dir}" && pwd)"
        OPENCLAW_NODE_BIN="$(dirname "${openclaw_command}")/node"
        break 2
      fi
    done
  done < <(type -aP openclaw)
fi

if [[ -z "${OPENCLAW_PACKAGE_DIR}" || -z "${OPENCLAW_NODE_BIN}" || ! -x "${OPENCLAW_NODE_BIN}" ]]; then
  echo "Unable to resolve the active OpenClaw package" >&2
  exit 1
fi

OPENCLAW_BIN_DIR="$(dirname "${OPENCLAW_NODE_BIN}")"
OPENCLAW_CLI="${OPENCLAW_BIN_DIR}/openclaw"
NPM_CLI="${OPENCLAW_BIN_DIR}/npm"
if [[ ! -x "${OPENCLAW_CLI}" || ! -x "${NPM_CLI}" ]]; then
  echo "Unable to resolve the active OpenClaw CLI toolchain" >&2
  exit 1
fi
export PATH="${OPENCLAW_BIN_DIR}:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

# 2026.9.8 owns integrity proof admission/retention. Do not replay the retired
# 9.6 validation handoff or generic tool-replay classifier patches here.
OPENCLAW_VERSION="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "${OPENCLAW_PACKAGE_DIR}/package.json")"
if [[ "${OPENCLAW_VERSION}" != "2026.9.8" ]]; then
  echo "Deploy with the reviewed official OpenClaw 2026.9.8 runtime" >&2
  exit 1
fi
python3 "${ROOT}/scripts/ensure_openclaw_managed_flow_context_compaction.py" \
  --package-dir "${OPENCLAW_PACKAGE_DIR}"
python3 "${ROOT}/scripts/ensure_openclaw_session_identity_snapshot.py" \
  --package-dir "${OPENCLAW_PACKAGE_DIR}"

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
"${NPM_CLI}" ls --depth=0
"${NPM_CLI}" test
"${NPM_CLI}" run build
"${OPENCLAW_CLI}" plugins validate --entry ./dist/index.js

INSTALL_DIR="$(
  "${OPENCLAW_CLI}" plugins inspect qqma-recharge-action --runtime --json \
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

"${OPENCLAW_CLI}" plugins doctor
"${OPENCLAW_CLI}" plugins inspect qqma-recharge-action --runtime --json \
  | python3 -c 'import json,sys; data=json.load(sys.stdin); tools=set(((data.get("plugin") or {}).get("toolNames") or [])); imported=bool((data.get("plugin") or {}).get("imported")); raise SystemExit(0 if imported and tools == {"qqma_recharge_action","arsenal_catalog_action"} else 1)'

echo "qqma-recharge-action verified and installed: qqma_recharge_action arsenal_catalog_action"
