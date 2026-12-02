"""Regression checks for authored V2 rules, not a substitute for runtime enforcement tests."""

import json
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "agent/opencode.json").read_text())
AGENTS = ("ask", "debugger", "implementer", "gitlab-reviewer", "github-reviewer", "coordinator")
HELPER = "python3 /home/agent/scripts/git_workflow.py"


def frontmatter(agent):
    return yaml.safe_load((ROOT / f"agent/agents/{agent}.md").read_text().split("---", 2)[1])


def matches(pattern, value):
    # OpenCode uses only * and ?, not fnmatch's character classes.
    regex = re.escape(pattern).replace(r"\*", ".*").replace(r"\?", ".")
    return re.fullmatch(regex, value) or (
        pattern.endswith(" *") and value == pattern[:-2]
    )


def decision(agent, action, resource="*"):
    rules = [
        {"action": "*", "resource": "*", "effect": "allow"},
        *CONFIG["permissions"],
        *frontmatter(agent)["permissions"],
        *CONFIG["agents"].get(agent, {}).get("permissions", []),
    ]
    return next(
        rule["effect"] for rule in reversed(rules)
        if matches(rule["action"], action) and matches(rule["resource"], resource)
    )


@pytest.mark.parametrize("agent", AGENTS)
def test_native_v2_frontmatter(agent):
    config = frontmatter(agent)
    assert not {"permission", "tools", "prompt", "disable", "maxSteps"} & config.keys()
    for rule in config["permissions"]:
        assert set(rule) == {"action", "resource", "effect"}
        assert rule["effect"] in {"allow", "ask", "deny"}
        assert all(isinstance(value, str) for value in rule.values())


@pytest.mark.parametrize("agent", AGENTS)
def test_unlisted_mcp_tools_and_delegation_are_denied(agent):
    for server in CONFIG["mcp"]["servers"]:
        assert decision(agent, f"{server}_unexpected_new_write") == "deny"
    assert decision(agent, "subagent", "general") == "deny"
    assert decision(agent, "subagent", "build") == "deny"
    for action in ("opencode_list_mcp_resources", "opencode_read_mcp_resource"):
        assert decision(agent, action, "kubernetes:secret") == "deny"


def test_ask_is_read_only_without_shell_or_mcp():
    for action in ("edit", "shell", "subagent"):
        assert decision("ask", action) == "deny"
    for server in CONFIG["mcp"]["servers"]:
        assert decision("ask", f"{server}_get_project") == "deny"
    assert decision("ask", "read", "README.md") == "allow"


def test_debugger_only_permits_inspection():
    for command in ("kubectl get pods", "kubectl logs pod", "talosctl health"):
        assert decision("debugger", "shell", command) == "ask"
    for command in (
        "kubectl delete pod x", "kubectl exec pod -- sh", "talosctl reboot",
        "talosctl service kubelet stop", "python3 -c pass", "bash script.sh",
    ):
        assert decision("debugger", "shell", command) == "deny"
    for action in (
        "kubernetes_pods_exec", "kubernetes_resources_scale",
        "kubernetes_resources_create_or_update", "kubernetes_configuration_view",
        "grafana_update_dashboard", "grafana_query_sql", "gitlab_save_note",
        "github_add_issue_comment",
    ):
        assert decision("debugger", action) == "deny"
    for action in ("kubernetes_pods_log", "grafana_query_prometheus", "grafana_query_loki_logs"):
        assert decision("debugger", action) == "allow"


@pytest.mark.parametrize("agent,read,comment,effect", [
    ("gitlab-reviewer", "gitlab_get_merge_request", "gitlab_save_note", "ask"),
    ("github-reviewer", "github_pull_request_read", "github_add_issue_comment", "allow"),
])
def test_reviewers_only_read_and_comment(agent, read, comment, effect):
    assert decision(agent, read) == "allow"
    assert decision(agent, comment) == effect
    for action in (
        "gitlab_accept_merge_request", "gitlab_save_merge_request",
        "gitlab_save_merge_request_review", "gitlab_save_pipeline", "gitlab_save_pipeline_job",
        "github_merge_pull_request", "github_pull_request_review_write",
        "github_update_pull_request", "github_actions_run_trigger",
    ):
        assert decision(agent, action) == "deny"
    other_read = "github_pull_request_read" if agent == "gitlab-reviewer" else "gitlab_get_merge_request"
    assert decision(agent, other_read) == "deny"


def test_implementer_cannot_publish_or_access_external_directories():
    for command in ("git commit -m x", "git push", "gh pr create", "glab mr create",
                    f"{HELPER} push {'a' * 32}", f"{HELPER} validate {'a' * 32}"):
        assert decision("implementer", "shell", command) == "deny"
    assert decision("implementer", "shell", f"{HELPER} status {'a' * 32} --verify-location") == "allow"
    assert decision("implementer", "edit", "src/app.py") == "allow"
    assert decision("implementer", "external_directory", "/workspace/sibling/*") == "deny"
    assert decision("implementer", "edit", ".git") == "deny"


def test_coordinator_delegation_and_guarded_publishing():
    for child in ("implementer", "debugger", "gitlab-reviewer", "github-reviewer"):
        assert decision("coordinator", "subagent", child) == "allow"
    for operation in ("start", "status", "commit", "push"):
        assert decision("coordinator", "shell", f"{HELPER} {operation} abc") == "allow"
    for operation in ("validate", "cleanup"):
        assert decision("coordinator", "shell", f"{HELPER} {operation} abc") == "ask"
    for action in ("gitlab_save_merge_request", "github_issue_write", "github_update_pull_request"):
        assert decision("coordinator", action) == "ask"
    for action in ("gitlab_accept_merge_request", "github_merge_pull_request", "github_actions_run_trigger"):
        assert decision("coordinator", action) == "deny"
