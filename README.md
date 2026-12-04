# OpenCode Agentic Coding Harness

Run **OpenCode v2** as a non-root user in **Docker + Devbox**, with isolated credentials and GitLab, optional GitHub, Grafana, and Kubernetes MCP integrations.

Set the OpenCode version with `OPENCODE_VERSION` in `.env`; [devbox.json](devbox.json) pins the remaining toolchain. Docker mounts dedicated credentials and runtime config read-only—not your real SSH, Kubernetes, or Talos directories. Repositories persist in `~/.agent-sandbox/workspace`; OAuth uses host loopback only (`127.0.0.1:19876`).

## Setup

```bash
just init                  # Create private ~/.agent-sandbox directories and placeholders
cp .env.example .env
chmod 600 .env
```

Configure `.env` using [`.env.example`](.env.example) as a reference. Keep `OPENCODE_VERSION` set and run `just build` after changing it.

- **Models:** Set provider credentials or use `/connect` in OpenCode.
- **GitLab:** Use a PAT for HTTPS Git/sync. MCP uses separate OAuth credentials persisted in the `opencode-data` volume.
- **GitHub:** Set `GITHUB_TOKEN` for PR workflows; GitHub MCP is enabled by default. To disable it, set `mcp.servers.github.disabled` to `true` in `agent/opencode.json`. The hosted MCP uses the same PAT in Docker and locally. See [`.env.example`](.env.example) for fine-grained permissions; read-only sync credentials cannot push or publish PRs.
- **Observability:** Use a Grafana Viewer token and dedicated read-only `~/.agent-sandbox/kubeconfig` and `talosconfig` files (`chmod 600`).
- **Git identity:** Optionally set `GIT_AUTHOR_NAME`, `GIT_AUTHOR_EMAIL`, `GIT_COMMITTER_NAME`, and `GIT_COMMITTER_EMAIL`; relaunch to apply. Otherwise Git defaults apply.
- **Private CA:** Public CA certificates in the tracked `certs/` directory are baked into the image's trust store. Add certificates as `.crt` files before building; never add private keys.

```bash
just build
just sync-repos # Clone/fetch configured repositories and fast-forward local main
just sync-skills # Fetch remote skills using vendir configuration
just agent
```

On Linux with a UID/GID other than `1000`, build with `AGENT_UID=$(id -u) AGENT_GID=$(id -g) docker compose build`.

## Repository Sync

List repositories explicitly in [repos.yaml](repos.yaml); GitLab is the default provider:

```yaml
repos:
  - path: catalog/git           # GitLab is the default provider
    name: Git
  - provider: github
    path: my-org/my-repo
    name: My Repo               # Optional checkout path; defaults to owner/repo
    branch: main                # Optional clone-time branch
```

- Sync creates or fast-forwards local `main` from `origin/main` without switching branches. Diverged, dirty checked-out, or elsewhere-checked-out `main` branches are skipped. Set top-level `sync_main: false` to fetch only.
- `just sync-repos --dry-run` previews targets without repository API calls. Overlapping paths and mismatched HTTPS origins are rejected; use distinct names across providers. Top-level `exclude` is GitLab-only.
- GitHub supports explicit `owner/repo` entries on `github.com`, not wildcards or Enterprise. Public repos need no credentials; private repos need `GITHUB_TOKEN` with **Contents: read-only**. Tokens stay out of URLs and Git config. GitHub-only manifests need no GitLab configuration or `glab`.
- Host sync: `uv run scripts/sync_repos.py --config repos.yaml --workspace <directory>` (export credentials first).

### Skill Sync

Add entries under `contents` in [vendir.yml](vendir.yml). Each entry maps one Git directory to an OpenCode skill ID:

```yaml
- path: team-review
  git:
    url: https://github.com/example/team-skills.git
    ref: v1.2.0
    skipInitSubmodules: true
  newRootPath: skills/team-review
  includePaths:
    - skills/team-review/**/*
```

Run `just sync-skills` on the host with `uv`, Python 3.14+, and [vendir](https://carvel.dev/vendir/) on `PATH` (the harness pins it in `devbox.json`). Git uses host authentication for private sources; keep credentials out of URLs and the manifest. Each selected directory must contain a `SKILL.md` with a description, and its supporting files are imported alongside it. If license notices live outside `newRootPath`, add a Git entry at `_licenses/<source>` using `includePaths` for those files.

Review and commit `vendir.lock.yml` and the generated `agent/skills/vendor/` files together for sources that can be redistributed here. The harness loads the synced skills on launch. Use `just sync-skills --locked` to restore the recorded revisions, or remove a manifest entry and run `just sync-skills` to remove its files.

## Commands

```bash
just test     # Container unit and configuration tests
just verify   # Container smoke checks, including MCP and CLI checks
docker compose config --quiet  # Validate without printing resolved environment values
```

Host tests (Python 3.14+, no Docker or runtime credentials):

```bash
uv run --project scripts --locked pytest -c scripts/pyproject.toml tests
```

## Using the Agents

- **`coordinator`** (default): Repository changes. **`ask`** (`Tab`): Read-only Q&A.
- **`@gitlab-reviewer <MR-URL>`**: Diff and CI review that automatically posts one comment without asking for confirmation in chat; the multipurpose GitLab comment tool still requires tool-level approval. Add "draft only" or "do not post" to keep it in chat. No approvals, merges, or CI changes.
- **`@github-reviewer <PR-URL>`**: GitHub diff/check review with the same single-comment policy and chat-only overrides.
- **`@debugger <symptom>`**: Read-only infrastructure triage.
- **`@browser <task>`**: In `just start-browser`, interact with a shared Chromium desktop you can open on your Mac. See [the browser guide](docs/browser.md).

## Git Workflow

A pilot runs implementation in a separate container. Set `HARNESS_TASK_MODEL` and `OPENAI_API_KEY` in `.env`, then run `just agent` as usual (requires host `uv`). Ask the coordinator for a change; it starts the task automatically. The pilot supports one manifest repository, a new branch from the remote default branch, and draft GitHub/GitLab publication. Tests run offline, so dependencies must already be available.

Store pilot-only publishing tokens in `~/.agent-sandbox/publisher/github-token` or `~/.agent-sandbox/publisher/gitlab-token` (`chmod 600`). Scope them to the intended repositories. GitHub needs Contents and Pull requests write, plus Issues write for assignees; GitLab needs API access and task-branch push permission. The pilot uses separate OpenCode state. Use the standard session with `HARNESS_TASK_MODEL` unset for existing worktrees, review, or observability commands.

A GitLab or github.com change request authorizes an isolated worktree/task branch, validation, commit, push, and draft MR/PR creation (or reuse). The verified remote selects the provider. The original checkout stays untouched. Read-only requests do not start this lifecycle; force-pushes, approvals, merges, and unrelated writes are not authorized. Fork PRs and GitHub Enterprise are not supported.

To continue an existing branch, say “Implement this on the existing branch `team/cache-update`.” The coordinator starts at that branch’s current commit, pushes to the same branch, and uses an existing same-repository MR/PR’s target when there’s a single match and you haven’t specified a target. The branch must not already be checked out, and its local and remote tips must agree if both exist.

Requires Git, Python 3.12+, and a regular original checkout. Hooks, signing, permissions, and branch protection still apply; worktree isolation is not an OS sandbox.

Set provider-specific top-level defaults in [repos.yaml](repos.yaml) using bare usernames; omitted or empty lists skip that role:

```yaml
default_assignees:
  - alice
default_reviewers:
  - bob
github_default_assignees: []
github_default_reviewers: []
```

GitLab assignees are sent on creation; GitHub assignees and both providers' reviewers are applied separately, with verification gaps reported. Reused MRs/PRs remain unchanged unless an update is requested; list updates preserve existing users after reading the complete list.

Configure workflow variables in `.env`. Keep worktrees on `/workspace`, outside checkouts.

| Variable | Default and behavior |
| --- | --- |
| `HARNESS_GIT_WORKTREE_ROOT` | `/workspace/.git-workflows`. Use a private, trusted directory. |
| `HARNESS_GIT_REMOTE` | `origin`; the base defaults to the remote’s default branch. |
| `HARNESS_GIT_VALIDATION_RETRIES` | `2` additional correction attempts. |
| `HARNESS_GIT_RETENTION` | `keep`; `cleanup-published` opts in after a confirmed MR. Cleanup refuses dirty or unpushed work, including ignored files. |

**Recovery:** Keep the workflow ID. If MR/PR creation fails after push, ask “Resume publication for workflow `<id>`.” The coordinator checks status and existing MRs/PRs before retrying, without reimplementing or recommitting.

See [AGENTS.md](AGENTS.md) for maintenance/testing, the [runtime guide](agent/AGENTS.md) for workspace rules and skills, and the [workflow skill](agent/skills/git-workflow/SKILL.md) for publishing details.
