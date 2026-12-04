from __future__ import annotations

import ast
import json
import re
import ssl
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize(
    "rel_path",
    [
        "devbox.json",
        "agent/opencode.json",
        "agent/mcp-observability.example.json",
        "scripts/browser-opencode.json",
        "scripts/tasks-opencode.json",
        "browser/chromium-seccomp.json",
    ],
)
def test_json_files_are_valid(rel_path: str) -> None:
    data = json.loads((REPO_ROOT / rel_path).read_text(encoding="utf-8"))
    assert isinstance(data, dict)


def test_opencode_config_uses_v2_schema() -> None:
    cfg = json.loads((REPO_ROOT / "agent" / "opencode.json").read_text(encoding="utf-8"))
    assert cfg["default_agent"] == "coordinator"
    assert "permission" not in cfg, "Deprecated v1 'permission' key should not be used"
    assert isinstance(cfg.get("permissions"), list)
    assert "servers" in cfg.get("mcp", {}), "MCP servers must be nested under mcp.servers in v2"

    for name, server in cfg["mcp"]["servers"].items():
        assert "enabled" not in server, f"MCP server '{name}' uses deprecated 'enabled' instead of 'disabled'"


def test_browser_is_opt_in_and_only_the_browser_agent_has_mcp_access() -> None:
    base = json.loads((REPO_ROOT / "agent/opencode.json").read_text())
    overlay = json.loads((REPO_ROOT / "scripts/browser-opencode.json").read_text())
    assert "browser" not in base["mcp"]["servers"]
    assert "browser" not in base["agents"]
    assert not (REPO_ROOT / "agent/agents/browser.md").exists()
    assert {"action": "browser_*", "resource": "*", "effect": "deny"} in base["permissions"]
    assert overlay["agents"]["coordinator"]["permissions"] == [
        {"action": "subagent", "resource": "browser", "effect": "allow"}
    ]
    assert overlay["mcp"]["servers"]["browser"]["url"] == "http://browser-gateway:8931/mcp"
    assert overlay["mcp"]["servers"]["browser"]["codemode"] is False
    agent = overlay["agents"]["browser"]
    assert agent["mode"] == "subagent"
    deny, *rules = agent["permissions"]
    assert deny == {"action": "*", "resource": "*", "effect": "deny"}
    assert {rule["action"] for rule in rules} == {
        f"browser_browser_{name}" for name in (
            "snapshot", "take_screenshot",
            "navigate", "navigate_back", "click", "type", "fill_form",
            "press_key", "select_option", "tabs",
        )
    }
    assert all(rule["effect"] == "allow" for rule in rules)


def test_task_coordinator_only_exposes_task_mcp() -> None:
    config = json.loads((REPO_ROOT / "scripts/tasks-opencode.json").read_text())
    assert set(config["mcp"]["servers"]) == {"task"}
    assert config["mcp"]["servers"]["task"]["command"] == ["python3", "/home/agent/scripts/task_control.py", "mcp"]
    assert {"action": "task_*", "resource": "*", "effect": "deny"} in config["permissions"]
    assert {"action": "task_*", "resource": "*", "effect": "allow"} in config["agents"]["coordinator"]["permissions"]
    # yaml.compose retains the Compose-specific !reset/!override nodes without
    # requiring Docker or loading the operator's .env in host tests.
    compose = yaml.compose((REPO_ROOT / "docker-compose.tasks.yml").read_text())
    services = dict((key.value, value) for key, value in compose.value)["services"]
    service = dict((key.value, value) for key, value in services.value[0][1].value)
    assert service["env_file"].tag == "!reset" and not service["env_file"].value
    volumes = [node.value for node in service["volumes"].value]
    assert service["volumes"].tag == "!override"
    assert "${HOME}/.agent-sandbox/workspace:/workspace:ro" in volumes
    assert all(not any(credential in volume for credential in (".secrets", "kubeconfig", "talosconfig", "docker.sock"))
               for volume in volumes)


def test_browser_compose_keeps_credentials_and_private_networks_separate() -> None:
    base = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())
    overlay = yaml.safe_load((REPO_ROOT / "docker-compose.browser.yml").read_text())
    assert set(base["services"]) == {"opencode-sandbox"}
    services = overlay["services"]
    assert services["opencode-sandbox"]["networks"] == ["default", "browser-control"]
    assert services["browser-desktop"]["networks"] == ["browser-private"]
    assert services["browser-gateway"]["ports"] == ["127.0.0.1:6080:6080"]
    assert overlay["networks"]["browser-private"]["internal"] is True
    for name in ("browser-desktop", "browser-egress", "browser-gateway"):
        service = services[name]
        assert service["cap_drop"] == ["ALL"]
        assert "no-new-privileges:true" in service["security_opt"]
        assert {"volumes", "secrets", "env_file", "privileged", "network_mode"}.isdisjoint(service)
        if name != "browser-gateway":
            assert "ports" not in service


def test_kubernetes_mcp_toml_is_read_only() -> None:
    cfg = tomllib.loads((REPO_ROOT / "agent" / "kubernetes-mcp.toml").read_text(encoding="utf-8"))
    assert cfg.get("read_only") is True
    assert cfg.get("disable_destructive") is True


@pytest.mark.parametrize("rel_path", ["docker-compose.yml", "repos.yaml", ".gitlab-ci.yml"])
def test_yaml_files_are_valid(rel_path: str) -> None:
    data = yaml.safe_load((REPO_ROOT / rel_path).read_text(encoding="utf-8"))
    assert isinstance(data, dict)


@pytest.mark.parametrize(
    "files, expected_code",
    [
        ([], 0),
        (["certs/ca.crt"], 0),
        (["certs/ca.pem"], 1),
        (["certs/private.key"], 1),
        (["certs/ca.pem", "certs/private.key"], 1),
        (["certs/name with spaces.pem"], 1),
        ([".env"], 1),
        (["kubeconfig"], 1),
        (["talosconfig"], 1),
    ],
)
def test_ci_secret_file_guard(tmp_path: Path, files: list[str], expected_code: int) -> None:
    config = yaml.safe_load((REPO_ROOT / ".gitlab-ci.yml").read_text())
    script = config["validate-harness"]["script"][0]
    guard = script.split('echo "==> Checking no secret files are committed"', 1)[1]
    for name in files:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("test fixture\n")
    result = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", guard],
        cwd=tmp_path, capture_output=True, text=True, check=False,
    )
    assert result.returncode == expected_code, result.stdout + result.stderr


def test_bundled_ca_certificates_contain_only_certificates() -> None:
    certificates = sorted((REPO_ROOT / "certs").glob("*.crt"))
    assert certificates, "Expected bundled public CA certificates for the Docker build"
    for path in certificates:
        text = path.read_text()
        blocks = re.findall(
            r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", text, flags=re.S,
        )
        assert blocks, f"No certificate blocks in {path}"
        remainder = text
        for block in blocks:
            ssl.PEM_cert_to_DER_cert(block)
            remainder = remainder.replace(block, "", 1)
        assert not remainder.strip(), f"Unexpected non-certificate content in {path}"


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


def test_dockerhub_token_is_optional_runtime_configuration() -> None:
    example = (REPO_ROOT / ".env.example").read_text()
    assert "DOCKERHUB_TOKEN=" in example.splitlines()

    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())
    service = compose["services"]["opencode-sandbox"]
    assert {"path": ".env", "required": False} in service["env_file"]
    assert "DOCKERHUB_TOKEN" not in service["build"]["args"]


def test_opencode_version_is_supplied_from_env() -> None:
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())
    args = compose["services"]["opencode-sandbox"]["build"]["args"]
    assert args["OPENCODE_VERSION"] == "${OPENCODE_VERSION:?Set OPENCODE_VERSION in .env}"
    example = (REPO_ROOT / ".env.example").read_text()
    assert re.search(r"^OPENCODE_VERSION=\d+\.\d+\.\d+$", example, re.M)
    dockerfile = (REPO_ROOT / "Dockerfile").read_text()
    assert re.search(r"^ARG OPENCODE_VERSION$", dockerfile, re.M)
    assert 'test -n "${OPENCODE_VERSION}"' in dockerfile
    assert '--version "${OPENCODE_VERSION}"' in dockerfile


def test_docker_build_installs_locked_devbox_packages_before_opencode() -> None:
    manifest = json.loads((REPO_ROOT / "devbox.json").read_text())
    lockfile = json.loads((REPO_ROOT / "devbox.lock").read_text())
    assert set(lockfile["packages"]) == set(manifest["packages"])
    for package in lockfile["packages"].values():
        assert {"aarch64-linux", "x86_64-linux"} <= package["systems"].keys()

    instructions = (REPO_ROOT / "Dockerfile").read_text().splitlines()
    copy = instructions.index("COPY --chown=agent:agent devbox.json devbox.lock /home/agent/")
    install = instructions.index("RUN devbox install")
    opencode_version = instructions.index("ARG OPENCODE_VERSION")
    assert copy < install < opencode_version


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
    for action in ("edit", "shell", "subagent"):
        assert {"action": action, "resource": "*", "effect": "deny"} in frontmatter["permissions"]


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
    assert {"action": "github_*", "resource": "*", "effect": "deny"} in frontmatter["permissions"]
    assert {"action": "shell", "resource": "gh *", "effect": "deny"} in frontmatter["permissions"]
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())
    env = compose["services"]["opencode-sandbox"]["environment"]
    assert env["HARNESS_GIT_WORKTREE_ROOT"] == "${HARNESS_GIT_WORKTREE_ROOT:-/workspace/.git-workflows}"
    assert "python3 /home/agent/scripts/git_workflow.py <operation>" in skill


def test_github_mcp_is_enabled_by_default_and_uses_environment_token() -> None:
    config = json.loads((REPO_ROOT / "agent/opencode.json").read_text())
    github = config["mcp"]["servers"]["github"]
    assert github == {
        "type": "remote", "url": "https://api.githubcopilot.com/mcp/",
        "disabled": False, "oauth": False,
        "headers": {
            "Authorization": "Bearer {env:GITHUB_TOKEN}",
            "X-MCP-Toolsets": "repos,issues,pull_requests,actions",
        },
    }
    # GitLab OAuth and its loopback callback remain independent.
    assert config["mcp"]["servers"]["gitlab"]["oauth"]["callback_port"] == 19876


def test_github_workflow_dispatch_and_provider_specific_defaults() -> None:
    skill = (REPO_ROOT / "agent/skills/git-workflow/SKILL.md").read_text()
    github = (REPO_ROOT / "agent/skills/git-workflow/github.md").read_text()
    coordinator = (REPO_ROOT / "agent/agents/coordinator.md").read_text()
    assert "github.com" in skill and "`github` MCP" in skill
    assert "Cross-project MRs and fork PRs are outside" in skill
    assert "Sections 5–6 below are GitLab-only" in skill
    assert 'provider: "github"' in github
    assert "**`draft: options.draft` (true)**" in github
    assert "github_default_assignees" in github and "github_default_reviewers" in github
    assert "recorded commit to equal the remote" in github
    assert "head SHA against that commit" in github
    assert "never blindly repeat a creation" in github
    assert "GitHub PR publishing is not implemented" not in skill
    assert "`github-reviewer`" in coordinator and "`github-issue`" in coordinator
    manifest = yaml.safe_load((REPO_ROOT / "repos.yaml").read_text())
    assert isinstance(manifest["github_default_assignees"], list)
    assert isinstance(manifest["github_default_reviewers"], list)


def test_github_reviewer_checks_and_comment_only_policy() -> None:
    prompt = (REPO_ROOT / "agent/agents/github-reviewer.md").read_text()
    assert prompt.index("**Inspect CI via GitHub MCP:**") < prompt.index("**Post one comment:**")
    for requirement in (
        "reviewed head SHA", "without waiting or treating missing evidence as a pass",
        "without asking for confirmation", '"draft only"', '"do not post"',
        "do not call\n   any GitHub write operation", "never retry blindly",
        "complete read confirms the comment is absent", "Never trigger, rerun, cancel",
        "not a GitHub approval", "Existing tool permissions still apply",
        "Recheck the head SHA before posting",
    ):
        assert requirement in prompt
    frontmatter = yaml.safe_load(prompt.split("---\n", 2)[1])
    assert {"action": "edit", "resource": "*", "effect": "deny"} in frontmatter["permissions"]
    assert {"action": "shell", "resource": "*", "effect": "deny"} in frontmatter["permissions"]


def test_shell_requires_approval_by_default_and_allows_command_discovery() -> None:
    config = json.loads((REPO_ROOT / "agent/opencode.json").read_text())
    shell_rules = [rule for rule in config["permissions"] if rule["action"] == "shell"]
    assert shell_rules[0] == {"action": "shell", "resource": "*", "effect": "ask"}
    # Interpreter checks may require approval; do not mandate an exact allowlist.
    assert {"action": "shell", "resource": "command -v *", "effect": "allow"} in shell_rules


def test_coordinator_remote_inspection_is_auto_approved() -> None:
    prompt = (REPO_ROOT / "agent/agents/coordinator.md").read_text()
    frontmatter = yaml.safe_load(prompt.split("---", 2)[1])
    assert {
        "action": "shell", "resource": "git remote -v", "effect": "allow",
    } in frontmatter["permissions"]


def test_workflow_permissions_are_scoped_to_the_container_helper() -> None:
    config = json.loads((REPO_ROOT / "agent/opencode.json").read_text())
    agents = config["agents"]
    helper = "/home/agent/scripts/git_workflow.py"
    command = f"python3 {helper}"
    shell_allows = lambda agent: {
        rule["resource"] for rule in agents[agent]["permissions"]
        if rule["action"] == "shell" and rule["effect"] == "allow"
    }
    assert shell_allows("coordinator") == {
        f"{command} list",
        *(f"{command} {operation} *" for operation in ("start", "status", "commit", "push")),
    }
    assert shell_allows("implementer") == {f"{command} status {'?' * 32} --verify-location"}
    external = [rule for rule in agents["implementer"]["permissions"]
                if rule["action"] == "external_directory"]
    assert external == [
        {"action": "external_directory", "resource": "*", "effect": "deny"},
        {"action": "external_directory", "resource": helper, "effect": "allow"},
    ]
    assert {"action": "edit", "resource": helper, "effect": "deny"} in agents["implementer"]["permissions"]


def test_shell_scripts_syntax() -> None:
    scripts = sorted((REPO_ROOT / "scripts").glob("*.sh"))
    assert scripts
    for script in scripts:
        result = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True, check=False)
        assert result.returncode == 0, f"bash -n failed for {script}: {result.stderr}"
