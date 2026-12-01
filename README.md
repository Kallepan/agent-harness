# OpenCode Agentic Coding Harness

Production-ready, credential-isolated sandbox for running **OpenCode v2** (`2.4.1`) inside **Docker + Devbox** as a non-root `agent` user — with a unified `agent/` config directory, custom CA trust, GitLab/Grafana/Kubernetes MCP integrations, and automated `pytest` + OpenCode v2 JSON schema validation.

## Architecture

- **Pinned Docker + Devbox Sandbox:** [Dockerfile](Dockerfile) pins `debian:bookworm-slim` by SHA-256 digest and installs OpenCode `2.4.1` alongside [devbox.json](devbox.json) packages (`python@3.12`, `uv`, `git`, `glab`, `kubectl`, `talosctl`, `nodejs@22`) as non-root `agent` (`/home/agent`).
- **Custom Homelab CA Trust:** Any `*.pem` / `*.crt` files placed in `certs/` are installed into `/etc/ssl/certs/ca-certificates.crt` during build and wired via `SSL_CERT_FILE`, `GIT_SSL_CAINFO`, `CURL_CA_BUNDLE`, `REQUESTS_CA_BUNDLE`, and `NODE_EXTRA_CA_CERTS`.
- **Unified `agent/` Config (OpenCode v2 Schema):** `agent/` holds `opencode.json`, `AGENTS.md`, `kubernetes-mcp.toml`, custom `agents/`, and reusable `skills/`. Docker mounts each file/directory read-only into `/home/agent/.config/opencode/` while keeping the directory itself writable for OpenCode v2's runtime `service.json`.
- **Harness Files:** The image installs `devbox.json` in `/home/agent`, and Compose mounts `scripts/` and `repos.yaml` there read-only. The writable repository workspace stays at `/workspace`.
- **Strict Host Credential Isolation:** [docker-compose.yml](docker-compose.yml) never mounts host `~/.ssh`, `~/.kube`, or `~/.talos`. Runtime tokens load from gitignored `.env` (`env_file`), while isolated workspace and cluster configs live under `~/.agent-sandbox/`.
- **OAuth Callback Relay:** [scripts/entrypoint.sh](scripts/entrypoint.sh) relays container `0.0.0.0:19877` → `127.0.0.1:19876` (published on host `127.0.0.1:19876`) so GitLab MCP OAuth 2.0 Dynamic Client Registration callbacks reach OpenCode cleanly without `network_mode: host`.

## Repository Layout

```text
.
├── .env.example
├── .gitlab-ci.yml
├── Dockerfile
├── README.md
├── devbox.json
├── docker-compose.yml
├── justfile
├── pyproject.toml
├── repos.yaml
├── certs/                         # Optional custom CA certs (*.pem / *.crt, gitignored)
├── agent/
│   ├── AGENTS.md
│   ├── opencode.json              # OpenCode v2 config (permissions, GitLab/Grafana/K8s MCP)
│   ├── kubernetes-mcp.toml        # Read-only TOML config for kubernetes-mcp-server
│   ├── mcp-observability.example.json
│   ├── agents/
│   │   ├── coordinator.md         # Default primary agent (granular shell permissions)
│   │   ├── ask.md                 # Primary read-only Q&A & CLI generator
│   │   ├── debugger.md            # Read-only SRE / K8s / Talos / Grafana specialist
│   │   └── gitlab-reviewer.md     # GitLab MR reviewer via MCP (confirms before posting)
│   └── skills/
│       ├── gitlab-issue/SKILL.md  # Issue-to-branch implementation & test workflow
│       ├── k8s-triage/SKILL.md    # Read-only K8s + Grafana (PromQL/LogQL) triage
│       ├── talos-inspect/SKILL.md # Read-only Talos Linux node inspection via talosctl
│       └── tofu-plan/SKILL.md     # Safe OpenTofu/Terraform review workflow
├── scripts/
│   ├── entrypoint.sh              # Loopback OAuth callback relay + exec opencode
│   ├── init_host_sandbox.sh       # Initializes ~/.agent-sandbox safely on host
│   ├── run_local.sh               # Runs local opencode with ./agent config & .env
│   └── sync_repos.py              # Syncs GitLab repos & recursive wildcards via glab
└── tests/
    ├── test_harness_config.py     # Live OpenCode v2 JSON schema, YAML/TOML/frontmatter checks
    └── test_sync_repos.py         # Unit tests for sync_repos.py
```

## Setup

### 1. Initialize the Host Sandbox

Creates `~/.agent-sandbox/{workspace,secrets,ssh}` (`chmod 700`) and placeholder credential files (`chmod 600`) without touching your real `~/.ssh`, `~/.kube`, or `~/.talos`:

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

Populate only what you need:
- **LLM Provider Key:** `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, or `OPENROUTER_API_KEY` (or run `/connect` inside OpenCode).
- **GitLab (`sync_repos.py` & `glab`):** `GITLAB_HOST` and a fine-grained `GITLAB_TOKEN` with `Project: Read` (group) and `Code: Download` (project).
  - *GitLab MCP* authenticates separately via **OAuth 2.0 Dynamic Client Registration** (`scope: mcp`) on first launch; tokens persist in the `opencode-data` Docker volume.
- **Grafana MCP (`uvx mcp-grafana`):** `GRAFANA_URL` (defaults to `https://grafana.svc.home.arpa`) and a read-only (`Viewer`) `GRAFANA_SERVICE_ACCOUNT_TOKEN` for Prometheus PromQL and Loki LogQL queries.
- **Cluster Configs (Optional):** Place dedicated read-only configs at `~/.agent-sandbox/kubeconfig` and `~/.agent-sandbox/talosconfig` (`chmod 600`).

### 4. Build, Sync & Launch

```bash
just build    # Build the pinned Docker + Devbox image
just sync     # Clone/fetch repos and update local main
just agent    # Launch OpenCode interactively (publishes 127.0.0.1:19876 for OAuth)
```

`just sync` supports `<group>/*` and `<group>/**` wildcards. When `origin/main`
exists, sync creates a missing local `main` or fast-forwards it without
switching branches. It leaves diverged branches, dirty checkouts of `main`,
and `main` checked out in another worktree alone. Set `sync_main: false` at
the top level of `repos.yaml` to keep the previous clone/fetch-only behavior.

*(On Linux, pass your UID/GID if they differ from `1000`: `AGENT_UID=$(id -u) AGENT_GID=$(id -g) docker compose build`.)*

### 5. Useful Commands

```bash
just test     # Run pytest unit tests + live OpenCode v2 JSON schema validation
just verify   # Run non-interactive container smoke checks (opencode, agents, config, AST)
just local    # Run a local host `opencode` binary using this repo's ./agent config & .env
just config   # Validate docker-compose.yml
```

## Agents & Skills

- **`coordinator`** *(default primary)*: Triages tasks, runs safe read-only Git/K8s/Talos/test commands without prompting, blocks destructive commands, and delegates specialist work.
- **`ask`** *(`Tab`)*: Strict read-only technical Q&A and copy-pasteable CLI command generator.
- **`gitlab-reviewer`** *(`@gitlab-reviewer <MR-URL>`)*: Reviews the MR diff alongside its three most recent pipelines, job results, relevant logs, and available test reports via GitLab MCP. It explains how CI evidence affects merge readiness and flags incomplete or inaccessible checks. CI inspection is read-only; posting comments still requires confirmation unless explicitly requested up front.
- **`debugger`** *(`@debugger <symptom>`)*: Read-only SRE specialist correlating live Kubernetes state (`kubernetes` MCP + `kubectl`), Talos nodes (`talosctl`), and Grafana Prometheus/Loki telemetry.
- **Skills (`agent/skills/`):** Loaded on demand — `gitlab-issue`, `k8s-triage`, `talos-inspect`, and `tofu-plan`.
