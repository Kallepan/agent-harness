#!/usr/bin/env bash
set -euo pipefail

# Initializes the isolated host sandbox directory (~/.agent-sandbox)
# without reading, modifying, or symlinking your real ~/.ssh or ~/.kube.

SANDBOX_ROOT="${HOME}/.agent-sandbox"
WORKSPACE_DIR="${SANDBOX_ROOT}/workspace"
SECRETS_DIR="${SANDBOX_ROOT}/secrets"
SSH_DIR="${SANDBOX_ROOT}/ssh"
GITLAB_PAT_FILE="${SECRETS_DIR}/gitlab-pat"
KUBECONFIG_FILE="${SANDBOX_ROOT}/kubeconfig"
TALOSCONFIG_FILE="${SANDBOX_ROOT}/talosconfig"

mkdir -p "${WORKSPACE_DIR}" "${SECRETS_DIR}" "${SSH_DIR}"
chmod 700 "${SANDBOX_ROOT}" "${WORKSPACE_DIR}" "${SECRETS_DIR}" "${SSH_DIR}"

if [[ ! -e "${GITLAB_PAT_FILE}" ]]; then
  cat > "${GITLAB_PAT_FILE}" <<'EOF'
REPLACE_WITH_YOUR_GITLAB_PAT
EOF
  chmod 600 "${GITLAB_PAT_FILE}"
  echo "[created] ${GITLAB_PAT_FILE} (mode 600)"
else
  chmod 600 "${GITLAB_PAT_FILE}"
  echo "[exists]  ${GITLAB_PAT_FILE} (left untouched)"
fi

if [[ ! -e "${KUBECONFIG_FILE}" ]]; then
  cat > "${KUBECONFIG_FILE}" <<'EOF'
# Replace with a dedicated, read-only Kubernetes kubeconfig for the agent sandbox.
# Do NOT copy your admin ~/.kube/config directly.
apiVersion: v1
kind: Config
clusters: []
contexts: []
current-context: ""
users: []
EOF
  chmod 600 "${KUBECONFIG_FILE}"
  echo "[created] ${KUBECONFIG_FILE} (mode 600)"
else
  chmod 600 "${KUBECONFIG_FILE}"
  echo "[exists]  ${KUBECONFIG_FILE} (left untouched)"
fi

if [[ ! -e "${TALOSCONFIG_FILE}" ]]; then
  cat > "${TALOSCONFIG_FILE}" <<'EOF'
# Replace with a dedicated, read-only (os:reader) Talos config for the agent sandbox.
# Do NOT copy your admin ~/.talos/config directly.
context: ""
contexts: {}
EOF
  chmod 600 "${TALOSCONFIG_FILE}"
  echo "[created] ${TALOSCONFIG_FILE} (mode 600)"
else
  chmod 600 "${TALOSCONFIG_FILE}"
  echo "[exists]  ${TALOSCONFIG_FILE} (left untouched)"
fi

cat <<EOF

Host sandbox initialized at ${SANDBOX_ROOT} (real ~/.ssh, ~/.kube, and ~/.talos were not touched).

Next steps:
  1. Copy .env.example to .env and set your API keys and GITLAB_TOKEN (or write a scoped GitLab PAT into ${GITLAB_PAT_FILE}).
     For GitHub sync/workflows, set GITHUB_TOKEN with the permissions documented in .env.example.
  2. (Optional) Place a read-only kubeconfig at:
       ${KUBECONFIG_FILE}
  3. (Optional) Place a read-only (os:reader) talosconfig at:
       ${TALOSCONFIG_FILE}
  4. (Optional) Place dedicated agent SSH keys/config in:
       ${SSH_DIR}
  5. Launch the OpenCode sandbox:
       just agent
EOF
