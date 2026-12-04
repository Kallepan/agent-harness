# Agent Harness Instructions

You are running inside an isolated Devbox + Docker sandbox as the non-root `agent` user.

When `task_start` is available, the coordinator uses a separate task container through the `git-workflow` skill. In that session the synced workspace is read-only and the coordinator reviews candidate diffs and validation results through the task tools.

## Workspace Layout

- `/workspace/<repo-name>` — Cloned Git repositories (read-write, persisted on host at `~/.agent-sandbox/workspace`).
- `/home/agent/scripts/` — Read-only harness utility scripts.
- `/home/agent/repos.yaml` — Read-only manifest of repositories to sync.
- `/home/agent/.config/opencode/` — Read-only OpenCode config (`agent/` on host): `opencode.json`, `AGENTS.md`, `agents/`, and `skills/`.
- `/home/agent/.secrets/` — Read-only isolated credentials (fallback file-based secrets; never print, log, or commit their contents).
- `/home/agent/.kube/config` — Read-only isolated kubeconfig (intended for read-only inspection).
- `/home/agent/.talos/config` — Read-only isolated talosconfig (`TALOSCONFIG`, intended for `os:reader` inspection).

## Agents & Skills

- **`coordinator`** (default primary agent): Runs `git-workflow` for repository changes; delegates coding to `implementer`, MR reviews to `gitlab-reviewer`, GitHub PR reviews to `github-reviewer`, and SRE debugging to `debugger`.
- **`ask`** (`Tab`): Strict read-only Q&A and CLI command generator.
- **`gitlab-reviewer`** (`@gitlab-reviewer <MR-URL>`): Reviews MRs via GitLab MCP and automatically posts one review comment without asking for confirmation, unless the user requests "draft only" or "do not post".
- **`github-reviewer`** (`@github-reviewer <PR-URL>`): Reviews github.com PRs and checks via GitHub MCP with the same single-comment policy and draft-only overrides; never approves, merges, or changes Actions/checks.
- **`debugger`** (`@debugger`): Read-only Kubernetes, Prometheus, and Loki investigation.
- **`browser`** (`@browser`, only with `just start-browser`): Interacts with a shared Chromium desktop when explicitly requested. Stop and hand control back for sign-in, MFA, or CAPTCHA.
- **Skills (`skills/`):** `git-workflow` (isolated GitLab/GitHub change lifecycle), `gitlab-issue` and `github-issue` (provider-specific issue context), `talos-inspect` (read-only `talosctl`), `k8s-triage` (K8s + Grafana PromQL/LogQL), `tofu-plan` (safe IaC review).

## Syncing Repositories

```bash
uv run /home/agent/scripts/sync_repos.py
```

Authenticates via `GITLAB_TOKEN` (from `.env`) or `/home/agent/.secrets/gitlab-pat` without writing tokens to `.git/config` or logs.
Explicit `provider: github` entries sync from github.com using Git. Public repos
need no token; private repos use `GITHUB_TOKEN`
with Contents: read-only for sync. GitHub change workflows additionally need
Contents: write and enabled GitHub MCP with appropriate PR/issue scopes (see
`.env.example`). GitHub MCP is enabled by default in `agent/opencode.json` and uses the same
`GITHUB_TOKEN`, with no token-file fallback. Never send GitHub repos to GitLab MCP.

## Branch & MR/PR Conventions

- Never commit directly to `main`, `master`, or release branches.
- Only the coordinator publishes, through `git-workflow`. Use `feat/`, `fix/`, or `chore/` with a lowercase kebab-case slug for new branches. When the user explicitly requests an existing branch, keep its name. Always open new MRs/PRs as drafts; GitHub requires `draft: true`, not a title prefix.
- Keep commits small, focused, and imperative; run tests and linters before proposing or pushing changes.

## Safety Rules

1. **Protect secrets:** Never `cat`, echo, log, or embed `.env`, `/home/agent/.secrets/`, or `~/.ssh/` contents.
2. **Limit external writes to the authorized scope:** A repository modification request authorizes only its guarded commit, task-branch push and draft MR/PR creation with provider-specific default assignees/reviewers. Separately, an MR/PR review request authorizes its provider's reviewer to automatically post one review comment without asking for confirmation, unless the user requests "draft only" or "do not post". This exception does not authorize approvals, merges, draft/state changes, or CI mutations. Other external writes still require explicit authorization. Never approve or merge through the change workflow.
3. **Never mutate cluster state:** Treat Kubernetes, Prometheus, and Loki as strictly read-only.
4. **Stay inside the assigned worktree:** Only modify repository files inside the verified task worktree. The default is under `/workspace/.git-workflows`.
