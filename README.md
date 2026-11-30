# OpenCode Agentic Coding Harness

Production-ready, credential-isolated sandbox for running **OpenCode** inside **Docker + Devbox** as a non-root `agent` user — with a unified `agent/` configuration directory that also works locally outside Docker.

## Architecture

- **Devbox + Docker Isolation:** `devbox.json` pins `python@3.12`, `uv`, `git`, `kubectl`, and `nodejs@22`. The `Dockerfile` pre-initializes Devbox and OpenCode as non-root `agent` (`/home/agent`).
- **Unified `agent/` Config:** `agent/` holds `opencode.json`, `AGENTS.md`, custom `agents/`, and reusable `skills/`. Docker mounts it read-only to `/home/agent/.config/opencode` and sets `OPENCODE_CONFIG_DIR` and `OPENCODE_CONFIG`.
- **Default `coordinator` Agent:** OpenCode launches directly into `coordinator` (`"default_agent": "coordinator"`), which triages work, enforces repo/branch safety, and delegates MR reviews (`@gitlab-reviewer`) or SRE debugging (`@debugger`).
- **Strict Host Credential Isolation:** `docker-compose.yml` never mounts `~/.ssh`, `~/.kube`, or your home directory. Runtime secrets load via gitignored `.env` (`env_file`), while isolated files live under `~/.agent-sandbox/`.

## Repository Layout

```text
.
├── .env.example
├── devbox.json
├── Dockerfile
├── docker-compose.yml
├── justfile
├── repos.yaml
├── agent/
│   ├── AGENTS.md
│   ├── opencode.json
│   ├── mcp-observability.example.json
│   ├── agents/
│   │   ├── coordinator.md
│   │   ├── ask.md
│   │   ├── debugger.md
│   │   └── gitlab-reviewer.md
│   └── skills/
│       └── gitlab-issue/
│           └── SKILL.md
└── scripts/
    ├── init_host_sandbox.sh
    ├── run_local.sh
    └── sync_repos.py
```

## Setup

### 1. Initialize the Host Sandbox

Run the host initializer once. It creates `~/.agent-sandbox/{workspace,secrets,ssh}` (`chmod 700`) and placeholder credential files (`chmod 600`) without touching your real `~/.ssh` or `~/.kube`:

```bash
./scripts/init_host_sandbox.sh
```

### 2. Configure Secrets in `.env`

Copy `.env.example` to `.env` (gitignored) and fill in the keys you need:

```bash
cp .env.example .env
chmod 600 .env
```

- Set at least one LLM provider key (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, or `OPENROUTER_API_KEY`), or run `/connect` inside OpenCode.
- Set `GITLAB_TOKEN` (used by GitLab MCP via `{env:GITLAB_TOKEN}` and by `scripts/sync_repos.py`).
  - *File-based fallback:* If you prefer mounting a secret file instead of an env var, populate `~/.agent-sandbox/secrets/gitlab-pat` and change `agent/opencode.json` to `"PRIVATE-TOKEN": "{file:/home/agent/.secrets/gitlab-pat}"`. `sync_repos.py` automatically falls back to `/home/agent/.secrets/gitlab-pat` when `GITLAB_TOKEN` is unset.
- *(Optional)* Place a dedicated, read-only kubeconfig at `~/.agent-sandbox/kubeconfig` (`chmod 600`) and a read-only (`os:reader`) talosconfig at `~/.agent-sandbox/talosconfig` (`chmod 600`), then edit `repos.yaml` with your GitLab project paths.

### 3. Build & Launch (Docker Sandbox)

With [`just`](https://github.com/casey/just) (recommended):

```bash
just build   # Build the container image
just agent   # Start OpenCode inside the isolated sandbox (alias: just start)
just sync    # Sync GitLab repos into /workspace
just local   # Run local opencode using ./agent config
```

Or with Docker Compose directly:

```bash
docker compose build
docker compose run --rm opencode-sandbox
```

*(On Linux, pass your UID/GID if they differ from `1000`: `AGENT_UID=$(id -u) AGENT_GID=$(id -g) docker compose build`.)*

### 4. Run Locally (Outside Docker)

To run your local `opencode` CLI with the exact same `agent/` config, agents, skills, and `.env`:

```bash
./scripts/run_local.sh
```

### 5. Sync Repositories

Run inside the container to clone missing repos into `/workspace/<repo-name>` and fetch updates:

```bash
docker compose run --rm --entrypoint "" opencode-sandbox \
  devbox run --config /opt/harness -- uv run /opt/harness/scripts/sync_repos.py
```

Or ask `coordinator` inside a session to run `uv run /opt/harness/scripts/sync_repos.py`.

## Invoking Custom Agents & Skills

- **`coordinator`** (default primary agent): Active automatically on startup. Triages tasks, handles coding in `/workspace`, and delegates to specialists.
- **`ask`** (`mode: primary`, read-only): Press **`Tab`** to switch to `ask` for technical Q&A and copy-pasteable CLI commands (`kubectl`, `git`, `docker`).
- **`gitlab-reviewer`** (`mode: all`, read-only): Invoke with:

  ```text
  @gitlab-reviewer https://gitlab.com/<group>/<project>/-/merge_requests/<iid>
  ```

- **`debugger`** (`mode: all`, read-only SRE): Invoke with:

  ```text
  @debugger Investigate CrashLoopBackOff in namespace payments around 14:20 UTC
  ```

- **`gitlab-issue` skill:** Located at `agent/skills/gitlab-issue/SKILL.md`; loaded on demand when implementing a GitLab issue URL/IID.

## Phase 2: Enabling Observability MCP Servers

See `agent/mcp-observability.example.json` (and the disabled `prometheus`, `loki`, and `kubernetes` entries in `agent/opencode.json`). Add scoped read-only tokens under `~/.agent-sandbox/secrets/` and set `"enabled": true` when ready.
