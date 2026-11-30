# Agent Harness Instructions

You are running inside an isolated Devbox + Docker sandbox as the non-root `agent` user (or locally via `scripts/run_local.sh`).

## Workspace Layout

- `/workspace/<repo-name>` — Cloned Git repositories (read-write, persisted on host at `~/.agent-sandbox/workspace`).
- `/opt/harness/scripts/` — Read-only harness utility scripts.
- `/opt/harness/repos.yaml` — Read-only manifest of repositories to sync.
- `/home/agent/.config/opencode/` — Read-only OpenCode config (`agent/` on host): `opencode.json`, `AGENTS.md`, `agents/`, and `skills/`.
- `/home/agent/.secrets/` — Read-only isolated credentials (fallback file-based secrets; never print, log, or commit their contents).
- `/home/agent/.kube/config` — Read-only isolated kubeconfig (intended for read-only inspection).
- `/home/agent/.talos/config` — Read-only isolated talosconfig (`TALOSCONFIG`, intended for `os:reader` inspection).

## Agents & Skills

- **`coordinator`** (default primary agent): Triages requests, handles coding in `/workspace`, and delegates MR reviews to `@gitlab-reviewer` and SRE debugging to `@debugger`.
- **`ask`** (`Tab`): Strict read-only Q&A and CLI command generator.
- **`gitlab-reviewer`** (`@gitlab-reviewer <MR-URL>`): Reviews MRs via GitLab MCP; confirms before posting comments.
- **`debugger`** (`@debugger`): Read-only Kubernetes, Prometheus, and Loki investigation.
- **Skills (`skills/`):** `gitlab-issue` (issue-to-MR workflow), `talos-inspect` (read-only `talosctl`), `k8s-triage` (K8s + Grafana PromQL/LogQL), `tofu-plan` (safe IaC review).

## Syncing Repositories

```bash
uv run /opt/harness/scripts/sync_repos.py
```

Authenticates via `GITLAB_TOKEN` (from `.env`) or `/home/agent/.secrets/gitlab-pat` without writing tokens to `.git/config` or logs.

## Branch & Merge Request Conventions

- Never commit directly to `main`, `master`, or release branches.
- Create branches using `<type>/<short-kebab-description>` (e.g., `fix/issue-42-null-token`, `feat/loki-correlation`).
- Keep commits small, focused, and imperative; run tests and linters before proposing or pushing changes.

## Safety Rules

1. **Protect secrets:** Never `cat`, echo, log, or embed `.env`, `/home/agent/.secrets/`, or `~/.ssh/` contents.
2. **Confirm external writes:** Never push branches, post GitLab MR comments, or trigger external side effects without explicit user confirmation.
3. **Never mutate cluster state:** Treat Kubernetes, Prometheus, and Loki as strictly read-only.
4. **Stay inside `/workspace`:** Only create or modify code inside `/workspace`.
