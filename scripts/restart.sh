#!/usr/bin/env bash
set -euo pipefail

RELEASE_ROOT="${QQAGENT_RELEASE_ROOT:-$HOME/.local/share/qqagent/releases}"
RUNTIME_MARKER_NAME=".qqagent-runtime-version"

fail() {
  printf '%s\n' "$1" >&2
  exit 1
}

service_working_directory() {
  systemctl --user show "$1" -p WorkingDirectory --value
}

verify_runtime_version() {
  local qqagent_dir worker_dir runtime_dir marker_file marker_sha runtime_sha

  qqagent_dir="$(service_working_directory qqagent.service)"
  worker_dir="$(service_working_directory qqagent-worker.service)"
  [[ -n "$qqagent_dir" && "$qqagent_dir" == "$worker_dir" ]] \
    || fail "BLOCKED_RUNTIME_VERSION_MISMATCH: qqagent and worker must use one release directory"

  runtime_dir="$(realpath -e "$qqagent_dir")"
  case "$runtime_dir" in
    "$(realpath -m "$RELEASE_ROOT")"/*) ;;
    *) fail "BLOCKED_MUTABLE_RUNTIME_SOURCE: $runtime_dir is not under $RELEASE_ROOT" ;;
  esac

  marker_file="$runtime_dir/$RUNTIME_MARKER_NAME"
  [[ -f "$marker_file" ]] \
    || fail "BLOCKED_RUNTIME_VERSION_MARKER_MISSING: $marker_file"
  marker_sha="$(tr -d '[:space:]' < "$marker_file")"
  [[ "$marker_sha" =~ ^[0-9a-f]{40}$ ]] \
    || fail "BLOCKED_RUNTIME_VERSION_MARKER_INVALID: $marker_file"

  runtime_sha="${runtime_dir##*/}"
  [[ "$runtime_sha" == "$marker_sha" ]] \
    || fail "BLOCKED_RUNTIME_VERSION_MARKER_MISMATCH: directory=$runtime_sha marker=$marker_sha"
  git cat-file -e "$marker_sha^{commit}" 2>/dev/null \
    || fail "BLOCKED_RUNTIME_VERSION_UNKNOWN_COMMIT: $marker_sha"

  printf 'runtime_version=%s\nruntime_dir=%s\n' "$marker_sha" "$runtime_dir"
}

wait_health() {
  local name="$1"
  local url="$2"
  local attempts="${3:-30}"
  local delay="${4:-1}"

  printf '%s: ' "$name"
  for ((i = 1; i <= attempts; i++)); do
    if curl -fsS --max-time 2 "$url"; then
      printf '\n'
      return 0
    fi
    if (( i < attempts )); then
      sleep "$delay"
    fi
  done
  printf 'health check failed after %s attempts\n' "$attempts" >&2
  return 1
}

verify_runtime_version

if [[ "${1:-}" == "--check" ]]; then
  exit 0
fi

systemctl --user restart qqagent-worker.service
systemctl --user restart qqagent.service

systemctl --user is-active --quiet qqagent-worker.service
systemctl --user is-active --quiet qqagent.service

printf '== qqagent-worker ==\n'
systemctl --user --no-pager --full status qqagent-worker.service --lines=0 || true
printf '\n== qqagent ==\n'
systemctl --user --no-pager --full status qqagent.service --lines=0 || true
printf '\n== health ==\n'
wait_health '18910' 'http://127.0.0.1:18910/health'
wait_health '18916' 'http://127.0.0.1:18916/health'
