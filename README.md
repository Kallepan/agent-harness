# OpenCode Agentic Coding Harness

Run **OpenCode v2** as a non-root user in **Docker + Devbox**, with isolated credentials and GitLab, Grafana, and Kubernetes MCP integrations.

## Overview

- The [Dockerfile](Dockerfile) and [devbox.json](devbox.json) define the pinned image and toolchain.
- [Docker Compose](docker-compose.yml) mounts the runtime config and dedicated credential files read-only, without mounting your real `~/.ssh`, `~/.kube`, or `~/.talos`. Repositories in `/workspace` persist under `~/.agent-sandbox/workspace`. The GitLab OAuth callback is exposed only on host loopback (`127.0.0.1:19876`).
- See [AGENTS.md](AGENTS.md) for maintaining and testing this harness, or [agent/AGENTS.md](agent/AGENTS.md) for runtime workspace paths and rules.

## Setup

### 1. Initialize the Host Sandbox

`just init` creates private directories and placeholder credential files under `~/.agent-sandbox`:

```bash
just init
```

### 2. Add Custom CA Certificates (Optional)

If your homelab services use a private CA, place the root CA `.pem` or `.crt` file in `certs/` before building (gitignored by `.gitignore`).

### 3. Configure Secrets in `.env`

```bash
cp .env.example .env
chmod 600 .env
```

Set only the variables you need from [`.env.example`](.env.example). You can also configure your model provider with `/connect` in OpenCode.

- To set the agent's Git commit identity, fill in `GIT_AUTHOR_NAME`, `GIT_AUTHOR_EMAIL`, `GIT_COMMITTER_NAME`, and `GIT_COMMITTER_EMAIL` in `.env`, then relaunch OpenCode. These override Git's configured author and committer for both launch modes without editing Git config. Leave them unset to use Git's normal defaults.
- Use a GitLab PAT for HTTPS repository sync and Git operations. GitLab MCP authenticates separately via OAuth, with tokens persisted in the `opencode-data` Docker volume.
- For Grafana, use a Viewer service account token. For Kubernetes or Talos, place dedicated read-only configs at `~/.agent-sandbox/kubeconfig` and `~/.agent-sandbox/talosconfig` (`chmod 600`).

### 4. Build, Sync & Launch

```bash
just build    # Build the pinned Docker + Devbox image
just sync     # Clone/fetch repos and update local main
just agent    # Launch OpenCode interactively (publishes 127.0.0.1:19876 for OAuth)
```

List each repository explicitly in [repos.yaml](repos.yaml);. When `origin/main` exists, sync creates a missing local
`main` or fast-forwards it without switching branches. It skips a diverged
`main`, a dirty checkout of `main`, or `main` checked out in another worktree.
Set `sync_main: false` at the top level of `repos.yaml` to clone and fetch only.

Entries default to GitLab. To sync GitHub repositories alongside them:

```yaml
repos:
  - path: catalog/git           # GitLab is the default provider
    name: Git
  - provider: github
    path: my-org/my-repo
    name: My Repo               # Optional; defaults to my-org/my-repo
    branch: main                # Optional; used only when cloning
```

GitHub sync supports explicit `owner/repo` entries on `github.com`, not wildcards
or Enterprise hosts. Public repositories need no token. For private repositories,
set `GITHUB_TOKEN` in `.env` to a fine-grained PAT with **Contents: read-only**
on selected repositories;
no GitHub CLI or MCP integration is needed. Tokens are passed through the Git
subprocess environment, never clone URLs or `.git/config`.

Run `just sync --dry-run` to preview provider and checkout targets without
calling repository APIs. Sync rejects overlapping checkout paths and
existing checkouts whose `origin` is not the expected HTTPS repository, rather
than repointing them. Choose distinct `name` overrides for matching paths on
different providers. Top-level `exclude` applies only to GitLab.

GitHub-only manifests need neither `gitlab_host`, a GitLab token, nor `glab`.
For host-side sync, pass `--config repos.yaml --workspace <directory>` to
`uv run scripts/sync_repos.py`, with `GITHUB_TOKEN` exported for private repositories.
The local agent launcher loads `.env` too, but does not sync repositories.

*(On Linux, pass your UID/GID if they differ from `1000`: `AGENT_UID=$(id -u) AGENT_GID=$(id -g) docker compose build`.)*

### 5. Useful Commands

```bash
just test     # Run pytest unit tests + live OpenCode v2 JSON schema validation
just verify   # Run non-interactive container smoke checks, including infrastructure CLI versions
just local    # Run a host OpenCode binary with this repo's config and .env
docker compose config --quiet  # Validate Compose without printing resolved values
```

`just local` does **not** provide Docker isolation.

To run tests on the host without Docker, use the Python project and lockfile in `scripts/`:

```bash
uv run --project scripts --locked pytest -c scripts/pyproject.toml tests
```

## Using the Agents

- Use the default `coordinator` for repository changes, or press `Tab` to switch to `ask` for read-only Q&A.
- Use `@gitlab-reviewer <MR-URL>` for a diff and CI review. Posting comments requires explicit authorization.
- Use `@debugger <symptom>` for read-only infrastructure triage.

See the [runtime guide](agent/AGENTS.md#agents--skills) for agent roles and skills.

`command -v`, Python version checks, and `python -c 'import sys; print(sys.executable)'` (also with `python3`) run without prompting where the agent's shell rules permit. Other inline Python and general script execution still require approval unless explicitly allowed, as with the trusted Git workflow helper.

## Coordinator Git Workflow

The publishing workflow below is **GitLab-only**. GitHub repositories can be
synced and inspected, but the coordinator must stop before starting its change
lifecycle for a GitHub remote; draft GitHub PR publishing is not implemented.

Asking the coordinator to change a repository authorizes it to create a task branch in a separate worktree, validate and commit changes, push the branch, and open a draft MR via GitLab MCP (or reuse a matching open MR). The original checkout stays untouched. Read-only requests do not start this workflow, and change requests do not authorize force-pushes, approvals, merges, or unrelated writes.

The workflow requires Git, Python 3.12+, and a regular original checkout. Existing hooks, signing, and remote branch protection still apply. The helper keeps worktrees separate but is not an OS sandbox for repository code or tests. See the [workflow skill](agent/skills/git-workflow/SKILL.md) for helper commands and publishing rules.

### Configuration

Set `default_assignees` and `default_reviewers` at the top level of [repos.yaml](repos.yaml) to assign users and request reviews for new draft MRs:

```yaml
default_assignees:
  - alice
default_reviewers:
  - bob
```

Use usernames without `@`. An empty or omitted list skips that role. The coordinator sends assignees when creating a draft through GitLab MCP, so a missing assignee field in the read response doesn't block assignment. It reports separately if it can't verify who was assigned. Reviewer defaults are applied separately. Reused MRs are left unchanged unless you explicitly request an update, and replacing either list requires reading the full current list first.

Set these in `.env` or the launcher environment. In Docker, put the worktree root on the persistent `/workspace` mount, outside repository checkouts. Do not share linked worktrees between host and Docker launchers.

| Variable | Default and behavior |
| --- | --- |
| `HARNESS_GIT_WORKTREE_ROOT` | Docker: `/workspace/.git-workflows`. Local: `~/.local/state/agent-harness/git-workflow`. Use a private, trusted directory. |
| `HARNESS_GIT_REMOTE` | `origin`; the base defaults to the remote’s default branch. |
| `HARNESS_GIT_VALIDATION_RETRIES` | `2` additional correction attempts. |
| `HARNESS_GIT_RETENTION` | `keep`; `cleanup-published` opts in after a confirmed MR. Cleanup refuses dirty or unpushed work, including ignored files. |

### Recovery

Keep the workflow ID and check `status` before retrying. If the branch was pushed but the MR step failed, ask **“Resume MR publication for workflow `<id>`.”** The coordinator verifies the pushed branch and looks for an existing MR before creating one, without reimplementing or recommitting.
