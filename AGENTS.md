# Maintaining the OpenCode Harness

These instructions are for agents editing this repository from the host or CI. [`agent/AGENTS.md`](agent/AGENTS.md) is shipped as runtime guidance by Docker Compose and the local launcher. It describes the launched agent's workspace, not this checkout. Keep maintenance instructions here and change the runtime file only when the launched agent's guidance should change.

## Where to Make Changes

- `Dockerfile` and `devbox.json`: image, OpenCode version, and toolchain. Check these files for current versions rather than relying on the README.
- `docker-compose.yml`, `justfile`, and `scripts/`: mounts, host setup, launch, OAuth callback relay, and repository sync. Check both Docker and `scripts/run_local.sh` when changing shared configuration; the local launcher does not provide Docker isolation.
- `agent/opencode.json`, `agent/agents/`, and `agent/skills/`: runtime configuration, permissions, and prompts. Use OpenCode v2 configuration syntax and preserve YAML frontmatter. `agent/kubernetes-mcp.toml` configures the read-only Kubernetes MCP server.
- `repos.yaml` and `scripts/sync_repos.py`: repository selection and GitLab sync. Cover sync behavior with mocked tests in `tests/test_sync_repos.py`, not live GitLab calls.
- `tests/test_harness_config.py` and `.gitlab-ci.yml`: configuration, syntax, and schema checks. Update tests and `README.md` when changing behavior or setup.

## Safety Boundaries

- Preserve the non-root container, read-only config and credential mounts, and loopback-only host OAuth port. Do not mount the host's real SSH, Kubernetes, or Talos directories or broaden runtime permissions as a workaround.
- Use `.env.example` for documented variables. Never print or commit `.env`, tokens, credential files, or private keys. Do not disable TLS verification to work around custom CA issues.
- Prefer checks that do not need credentials. Don't initialize or change `~/.agent-sandbox`, launch an authenticated session, sync real repositories, or make external writes without the user's approval. Keep Kubernetes and observability integrations read-only.

## Validation

Run checks from the repository root. The host test suite uses `uv` and Python 3.14+ and needs neither Docker nor runtime credentials:

```sh
uv run --project scripts --locked pytest -c scripts/pyproject.toml tests
```

The full suite fetches the live OpenCode schema over HTTPS. If network access is unavailable, append `-k 'not test_opencode_configs_match_v2_json_schema'` and report that live schema validation was skipped.

For container changes, use `docker compose config --quiet` to validate Compose without printing resolved environment values. When runtime testing is in scope, use `just build`, `just test`, and `just verify`; the smoke checks include `opencode mcp list`, so be mindful of configured integrations and credentials.
