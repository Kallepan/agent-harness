# Task runner for the OpenCode Agentic Coding Harness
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

# Rebuild the container image without Docker layer cache
rebuild:
    docker compose build --no-cache

# Start OpenCode interactively inside the isolated Docker + Devbox sandbox
start *args:
    docker compose run --rm --service-ports {{service}} {{args}}

# Alias for starting the agent in Docker
agent *args: (start args)

# Start OpenCode locally outside Docker using this repo's ./agent config and .env
local *args:
    ./scripts/run_local.sh {{args}}

# Sync GitLab repositories from repos.yaml into /workspace inside the container
sync:
    docker compose run --rm --entrypoint "" {{service}} devbox run --config /opt/harness -- uv run /opt/harness/scripts/sync_repos.py

# Run Python unit and schema validation tests inside the container
test *args:
    docker compose run --rm --entrypoint "" -v "$(pwd):/opt/harness/repo:ro" {{service}} devbox run --config /opt/harness -- uv run --no-project --with pytest --with jsonschema --with pyyaml pytest -c /opt/harness/repo/pyproject.toml -o cache_dir=/tmp/pytest_cache /opt/harness/repo/tests {{args}}

# Run non-interactive smoke checks inside the built container
verify:
    docker compose run --rm --entrypoint "" {{service}} devbox run --config /opt/harness -- opencode --version
    docker compose run --rm --entrypoint "" {{service}} devbox run --config /opt/harness -- opencode debug agents
    docker compose run --rm --entrypoint "" {{service}} devbox run --config /opt/harness -- opencode debug config
    docker compose run --rm --entrypoint "" {{service}} devbox run --config /opt/harness -- opencode mcp list
    docker compose run --rm --entrypoint "" {{service}} devbox run --config /opt/harness -- python3 -c "import ast, glob; [ast.parse(open(f).read()) for f in glob.glob('/opt/harness/scripts/*.py')]"

# Validate docker-compose.yml configuration
config:
    docker compose config
