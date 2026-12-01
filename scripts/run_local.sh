#!/usr/bin/env bash
set -euo pipefail

# Lightweight local launcher so running `opencode` outside Docker reads the exact
# same `agent/` config (opencode.json, AGENTS.md, agents/, skills/, and MCP).

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

if [[ -f "${REPO_ROOT}/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "${REPO_ROOT}/.env"
  set +a
fi

export OPENCODE_CONFIG_DIR="${REPO_ROOT}/agent"
export OPENCODE_CONFIG="${REPO_ROOT}/agent/opencode.json"
export HARNESS_GIT_WORKFLOW="${SCRIPT_DIR}/git_workflow.py"

if ! command -v opencode >/dev/null 2>&1; then
  echo "[error] 'opencode' is not installed on your PATH." >&2
  echo "Install it via 'npm install -g opencode-ai' or run inside Docker with 'docker compose run --rm opencode-sandbox'." >&2
  exit 1
fi

exec opencode "$@"
