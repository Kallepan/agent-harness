from __future__ import annotations

import ast
import json
import os
import ssl
import subprocess
import tomllib
import urllib.request
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

REPO_ROOT = Path(__file__).resolve().parent.parent
OPENCODE_SCHEMA_URL = "https://opencode.ai/config.json"


@pytest.fixture(scope="session")
def opencode_schema() -> dict:
    ssl_ctx = ssl.create_default_context(cafile=os.environ.get("SSL_CERT_FILE") or None)
    req = urllib.request.Request(
        OPENCODE_SCHEMA_URL,
        headers={
            "Accept": "application/json",
            "User-Agent": "opencode-harness-tests/1.0",
        },
    )
    with urllib.request.urlopen(req, context=ssl_ctx, timeout=15) as resp:
        schema = json.loads(resp.read().decode("utf-8"))
    Draft202012Validator.check_schema(schema)
    return schema


@pytest.mark.parametrize(
    "rel_path",
    [
        "devbox.json",
        "agent/opencode.json",
        "agent/mcp-observability.example.json",
    ],
)
def test_json_files_are_valid(rel_path: str) -> None:
    data = json.loads((REPO_ROOT / rel_path).read_text(encoding="utf-8"))
    assert isinstance(data, dict)


@pytest.mark.parametrize(
    "rel_path",
    [
        "agent/opencode.json",
        "agent/mcp-observability.example.json",
    ],
)
def test_opencode_configs_match_v2_json_schema(rel_path: str, opencode_schema: dict) -> None:
    validator = Draft202012Validator(opencode_schema)

    cfg = json.loads((REPO_ROOT / rel_path).read_text(encoding="utf-8"))
    errors = sorted(validator.iter_errors(cfg), key=lambda e: list(e.path))
    assert not errors, "\n".join(f"{list(e.path)}: {e.message}" for e in errors)

    # Also reject any top-level keys marked deprecated in the live schema
    top_props = opencode_schema.get("properties", {})
    for key in cfg:
        assert not top_props.get(key, {}).get("deprecated", False), (
            f"{rel_path} uses deprecated top-level key '{key}'"
        )


def test_opencode_config_uses_v2_schema() -> None:
    cfg = json.loads((REPO_ROOT / "agent" / "opencode.json").read_text(encoding="utf-8"))
    assert cfg["default_agent"] == "coordinator"
    assert "permission" not in cfg, "Deprecated v1 'permission' key should not be used"
    assert isinstance(cfg.get("permissions"), list)
    assert "servers" in cfg.get("mcp", {}), "MCP servers must be nested under mcp.servers in v2"

    for name, server in cfg["mcp"]["servers"].items():
        assert "enabled" not in server, f"MCP server '{name}' uses deprecated 'enabled' instead of 'disabled'"


def test_kubernetes_mcp_toml_is_read_only() -> None:
    cfg = tomllib.loads((REPO_ROOT / "agent" / "kubernetes-mcp.toml").read_text(encoding="utf-8"))
    assert cfg.get("read_only") is True
    assert cfg.get("disable_destructive") is True


@pytest.mark.parametrize("rel_path", ["docker-compose.yml", "repos.yaml", ".gitlab-ci.yml"])
def test_yaml_files_are_valid(rel_path: str) -> None:
    data = yaml.safe_load((REPO_ROOT / rel_path).read_text(encoding="utf-8"))
    assert isinstance(data, dict)


def test_compose_uses_agent_home_for_harness_files() -> None:
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    service = compose["services"]["opencode-sandbox"]
    home = service["environment"]["HOME"]

    assert home == "/home/agent"
    assert service["entrypoint"] == [
        "devbox", "run", "--config", home, "--", f"{home}/scripts/entrypoint.sh",
    ]
    assert f"./scripts:{home}/scripts:ro" in service["volumes"]
    assert f"./repos.yaml:{home}/repos.yaml:ro" in service["volumes"]
    assert service["working_dir"] == "/workspace"


def test_agent_and_skill_frontmatter() -> None:
    agent_files = sorted((REPO_ROOT / "agent" / "agents").glob("*.md"))
    skill_files = sorted((REPO_ROOT / "agent" / "skills").glob("*/SKILL.md"))
    assert agent_files, "Expected at least one agent definition"
    assert skill_files, "Expected at least one skill definition"

    for path in agent_files:
        text = path.read_text(encoding="utf-8")
        assert text.startswith("---\n"), f"Missing frontmatter in {path}"
        fm = yaml.safe_load(text.split("---\n", 2)[1])
        assert isinstance(fm, dict)
        assert fm.get("description"), f"Missing description in {path}"
        assert fm.get("mode") in {"primary", "subagent", "all"}, f"Invalid mode in {path}"

    for path in skill_files:
        text = path.read_text(encoding="utf-8")
        assert text.startswith("---\n"), f"Missing frontmatter in {path}"
        fm = yaml.safe_load(text.split("---\n", 2)[1])
        assert isinstance(fm, dict)
        assert fm.get("name"), f"Missing name in {path}"
        assert fm.get("description"), f"Missing description in {path}"


def test_python_scripts_parse_cleanly() -> None:
    scripts = sorted((REPO_ROOT / "scripts").rglob("*.py"))
    assert scripts
    for script in scripts:
        ast.parse(script.read_text(encoding="utf-8"), filename=str(script))


def test_gitlab_reviewer_inspects_ci_before_presenting_a_verdict() -> None:
    prompt = (REPO_ROOT / "agent" / "agents" / "gitlab-reviewer.md").read_text(
        encoding="utf-8"
    )
    inspection = prompt.split("**Inspect CI via GitLab MCP:**", 1)[1].split(
        "**Review Thoroughly:**", 1
    )[0]
    assert 'include: ["pipelines"]' in inspection
    assert 'include: ["jobs"]' in inspection
    assert 'include: ["log"]' in inspection
    assert "never as proof that the current revision passes" in inspection
    assert "without waiting or treating missing evidence as a pass" in inspection
    assert prompt.index("**CI assessment:**") < prompt.index("**Automatically Post the Review:**")


def test_gitlab_reviewer_automatic_posting_policy() -> None:
    prompt = (REPO_ROOT / "agent/agents/gitlab-reviewer.md").read_text()
    posting = prompt.split("**Automatically Post the Review:**", 1)[1]
    assert "one MR comment" in posting
    assert "without asking for confirmation" in posting
    assert 'requested "draft only" or "do not post"' in posting
    assert "do not call any GitLab write operation" in posting
    assert "Post even when there are no findings" in posting
    assert "reviewed head SHA" in posting
    assert "re-read MR comments before retrying" in posting
    assert "complete read confirms the comment is absent" in posting
    assert "do not retry blindly" in posting
    assert "posted comment link" in posting
    assert "return the complete draft" in posting
    assert "never claim it was posted without evidence" in posting
    assert "Never approve, merge, or change MR state or mutate CI" in prompt
    assert "not a GitLab approval" in prompt
    assert "Existing tool permissions still apply" in prompt
    assert "Confirm Before Posting" not in prompt

    frontmatter = yaml.safe_load(prompt.split("---\n", 2)[1])
    assert "tools" not in frontmatter
    assert "permission" not in frontmatter
    assert frontmatter["permissions"] == [
        {"action": "edit", "resource": "*", "effect": "deny"},
        {"action": "shell", "resource": "*", "effect": "deny"},
    ]


@pytest.mark.parametrize(
    "rel_path",
    ["agent/agents/coordinator.md", "agent/AGENTS.md", "README.md"],
)
def test_review_posting_guidance_is_consistent(rel_path: str) -> None:
    text = (REPO_ROOT / rel_path).read_text()
    assert "automatically post" in text
    assert "without asking for confirmation" in text
    assert '"draft only"' in text
    assert '"do not post"' in text
    assert "confirms before posting" not in text
    assert "Do not post comments without explicit authorization" not in text
    assert "Posting comments requires explicit authorization" not in text


def test_coordinator_workflow_wiring() -> None:
    agent = REPO_ROOT / "agent"
    coordinator = (agent / "agents/coordinator.md").read_text()
    implementer = (agent / "agents/implementer.md").read_text()
    skill = (agent / "skills/git-workflow/SKILL.md").read_text()
    assert "invoke `skill` with ID `git-workflow`" in coordinator
    assert "using `subagent`" in coordinator
    assert "opencode.session_move" in skill
    assert "status <workflow-id> --verify-location" in implementer
    assert "without** a `workdir` override" in implementer
    assert "Do not run `find`" in implementer
    assert "including new files" in skill
    frontmatter = yaml.safe_load(implementer.split("---\n", 2)[1])
    assert {"action": "gitlab_*", "resource": "*", "effect": "deny"} in frontmatter["permissions"]
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())
    env = compose["services"]["opencode-sandbox"]["environment"]
    assert env["HARNESS_GIT_WORKFLOW"] == "/home/agent/scripts/git_workflow.py"
    assert 'HARNESS_GIT_WORKFLOW="${SCRIPT_DIR}/git_workflow.py"' in (
        REPO_ROOT / "scripts/run_local.sh"
    ).read_text()


def test_shell_discovery_and_python_interpreter_checks_are_auto_approved() -> None:
    config = json.loads((REPO_ROOT / "agent/opencode.json").read_text())
    shell_rules = [rule for rule in config["permissions"] if rule["action"] == "shell"]
    assert shell_rules[0] == {"action": "shell", "resource": "*", "effect": "ask"}
    assert {rule["resource"] for rule in shell_rules if rule["effect"] == "allow"} == {
        "command -v *", "python --version", "python -V", "python3 --version", "python3 -V",
        *(
            f"{python} -c {quote}import sys; print(sys.executable){quote}"
            for python in ("python", "python3") for quote in ("'", '"')
        ),
    }


def test_workflow_permissions_are_scoped_to_the_launcher_helper() -> None:
    config = json.loads((REPO_ROOT / "agent/opencode.json").read_text())
    agents = config["agents"]
    helper = "{env:HARNESS_GIT_WORKFLOW}"
    command = f"python3 {helper}"
    shell_allows = lambda agent: {
        rule["resource"] for rule in agents[agent]["permissions"]
        if rule["action"] == "shell" and rule["effect"] == "allow"
    }
    assert shell_allows("coordinator") == {
        "printenv HARNESS_GIT_WORKFLOW", f"{command} list",
        *(f"{command} {operation} *" for operation in ("start", "status", "commit", "push")),
    }
    assert shell_allows("implementer") == {f"{command} status {'?' * 32} --verify-location"}
    external = [rule for rule in agents["implementer"]["permissions"]
                if rule["action"] == "external_directory"]
    assert external == [
        {"action": "external_directory", "resource": "*", "effect": "deny"},
        {"action": "external_directory", "resource": helper, "effect": "allow"},
    ]


def test_shell_scripts_syntax() -> None:
    scripts = sorted((REPO_ROOT / "scripts").glob("*.sh"))
    assert scripts
    for script in scripts:
        result = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True, check=False)
        assert result.returncode == 0, f"bash -n failed for {script}: {result.stderr}"
