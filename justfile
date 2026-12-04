# Task runner for the OpenCode Agentic Coding Harness
set shell := ["bash", "-euo", "pipefail", "-c"]
set dotenv-load := false

service := "opencode-sandbox"

# Show available recipes
default:
    @just --list

# Initialize ~/.agent-sandbox directories and placeholder secret files on host
init:
    ./scripts/init_host_sandbox.sh

# Build the OpenCode sandbox container image
build:
    docker compose build

# Start OpenCode interactively inside the isolated Docker + Devbox sandbox
start *args:
    if docker compose config --environment | grep -E '^HARNESS_TASK_MODEL=.' >/dev/null; then \
        uv run --project scripts --locked python scripts/start_agent.py {{args}}; \
    else \
        docker compose run --rm --service-ports {{service}} {{args}}; \
    fi

# Alias for starting the agent in Docker
agent *args: (start args)

# Start a shared browser desktop and launch OpenCode with the browser subagent
start-browser *args:
    bash scripts/start_browser.sh {{args}}

# Stop and remove the browser sidecars without touching OpenCode state
stop-browser:
    bash scripts/start_browser.sh --stop

# Sync GitLab/GitHub repositories; pass --dry-run to preview targets
sync-repos *args:
    docker compose run --rm --entrypoint "" {{service}} devbox run --config /home/agent -- uv run /home/agent/scripts/sync_repos.py {{args}}

# Sync skills on the host; pass --locked to replay vendir.lock.yml
sync-skills *args:
    uv run --project scripts --locked python scripts/sync_skills.py {{args}}

# Run Python unit and configuration tests inside the container
test *args:
    docker compose run --rm --entrypoint "" -v "$(pwd):/home/agent/repo:ro" {{service}} devbox run --config /home/agent -- env UV_PROJECT_ENVIRONMENT=/home/agent/.venv uv run --project /home/agent/repo/scripts --locked pytest -c /home/agent/repo/scripts/pyproject.toml -o cache_dir=/tmp/pytest_cache /home/agent/repo/tests {{args}}

# Run non-interactive smoke checks inside the built container
verify:
    docker compose run --rm --entrypoint "" {{service}} devbox run --config /home/agent -- opencode --version
    docker compose run --rm --entrypoint "" {{service}} devbox run --config /home/agent -- opencode debug agents
    docker compose run --rm --entrypoint "" {{service}} devbox run --config /home/agent -- opencode debug config
    docker compose run --rm --entrypoint "" {{service}} devbox run --config /home/agent -- opencode mcp list
    docker compose run --rm --entrypoint "" {{service}} devbox run --config /home/agent -- python3 -c "import ast, glob; [ast.parse(open(f).read()) for f in glob.glob('/home/agent/scripts/*.py')]"
    docker compose run --rm --entrypoint "" {{service}} devbox run --config /home/agent -- bash -ec 'CHECKPOINT_DISABLE=1 terraform version; terragrunt --version; tflint --version; helm version --short; vendir version'

# Validate docker-compose.yml configuration
config:
    docker compose config
