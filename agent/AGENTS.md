# Agent Harness Instructions

You are running inside an isolated Devbox + Docker sandbox as the non-root `agent` user (or locally via `scripts/run_local.sh`).

## Workspace Layout

- `/workspace/<repo-name>` — Cloned Git repositories (read-write, persisted on host at `~/.agent-sandbox/workspace`).
- `/home/agent/scripts/` — Read-only harness utility scripts.
- `/home/agent/repos.yaml` — Read-only manifest of repositories to sync.
- `/home/agent/.config/opencode/` — Read-only OpenCode config (`agent/` on host): `opencode.json`, `AGENTS.md`, `agents/`, and `skills/`.
- `/home/agent/.secrets/` — Read-only isolated credentials (fallback file-based secrets; never print, log, or commit their contents).
- `/home/agent/.kube/config` — Read-only isolated kubeconfig (intended for read-only inspection).
- `/home/agent/.talos/config` — Read-only isolated talosconfig (`TALOSCONFIG`, intended for `os:reader` inspection).

## Agents & Skills

- **`coordinator`** (default primary agent): Runs `git-workflow` for repository changes; delegates coding to `implementer`, MR reviews to `gitlab-reviewer`, and SRE debugging to `debugger`.
- **`ask`** (`Tab`): Strict read-only Q&A and CLI command generator.
- **`gitlab-reviewer`** (`@gitlab-reviewer <MR-URL>`): Reviews MRs via GitLab MCP and automatically posts one review comment without asking for confirmation, unless the user requests "draft only" or "do not post".
- **`debugger`** (`@debugger`): Read-only Kubernetes, Prometheus, and Loki investigation.
- **Skills (`skills/`):** `git-workflow` (isolated change lifecycle), `gitlab-issue` (issue context), `talos-inspect` (read-only `talosctl`), `k8s-triage` (K8s + Grafana PromQL/LogQL), `tofu-plan` (safe IaC review).

## Syncing Repositories

```bash
uv run /home/agent/scripts/sync_repos.py
```

Authenticates via `GITLAB_TOKEN` (from `.env`) or `/home/agent/.secrets/gitlab-pat` without writing tokens to `.git/config` or logs.
Explicit `provider: github` entries sync from github.com using Git. Public repos
need no token; private repos use `GITHUB_TOKEN`
with Contents: read-only. GitHub PR publishing is not implemented: stop before
starting the coordinator change lifecycle for a GitHub remote.

## Branch & Merge Request Conventions

- Never commit directly to `main`, `master`, or release branches.
- Only the coordinator publishes, through `git-workflow`. Use `feat/`, `fix/`, or `chore/` with a lowercase kebab-case slug. Always open new merge requests as drafts.
- Keep commits small, focused, and imperative; run tests and linters before proposing or pushing changes.

## Safety Rules

1. **Protect secrets:** Never `cat`, echo, log, or embed `.env`, `/home/agent/.secrets/`, or `~/.ssh/` contents.
2. **Limit external writes to the authorized scope:** A repository modification request authorizes only its guarded commit, task-branch push and MR creation. Separately, an MR review request authorizes `gitlab-reviewer` to automatically post one review comment without asking for confirmation, unless the user requests "draft only" or "do not post". This exception does not authorize approvals, merges, MR state changes, or CI mutations. Other external writes still require explicit authorization. Never approve or merge through the change workflow.
3. **Never mutate cluster state:** Treat Kubernetes, Prometheus, and Loki as strictly read-only.
4. **Stay inside the assigned worktree:** Only modify repository files inside the verified task worktree. In Docker, the default is under `/workspace/.git-workflows`; the local launcher uses a separate host state directory.
