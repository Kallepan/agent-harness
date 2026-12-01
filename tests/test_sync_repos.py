from __future__ import annotations

import base64
import importlib.util
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "sync_repos.py"


def load_sync_repos_module():
    spec = importlib.util.spec_from_file_location("sync_repos", SCRIPT_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["sync_repos"] = module
    spec.loader.exec_module(module)
    return module


sync_repos = load_sync_repos_module()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("gitlab.com", "gitlab.com"),
        ("https://gitlab.svc.home.arpa/", "gitlab.svc.home.arpa"),
        ("  http://git.internal.local  ", "git.internal.local"),
    ],
)
def test_normalize_host_valid(raw: str, expected: str) -> None:
    assert sync_repos.normalize_host(raw) == expected


@pytest.mark.parametrize("raw", ["", "gitlab.com/group", "bad host"])
def test_normalize_host_invalid(raw: str) -> None:
    with pytest.raises(ValueError):
        sync_repos.normalize_host(raw)


@pytest.mark.parametrize("bad", ["", ".", "..", "../escape", "a/../b", r"a\b"])
def test_validate_rel_path_rejects_traversal(bad: str) -> None:
    with pytest.raises(ValueError):
        sync_repos.validate_rel_path(bad, "test path")


def test_parse_raw_entry_wildcards_and_literals() -> None:
    direct = sync_repos.parse_raw_entry("catalog/*")
    assert direct.is_direct_wildcard
    assert not direct.is_recursive_wildcard
    assert direct.group_path == "catalog"

    recursive = sync_repos.parse_raw_entry("infrastructure/containers/**")
    assert recursive.is_recursive_wildcard
    assert not recursive.is_direct_wildcard
    assert recursive.group_path == "infrastructure/containers"

    literal = sync_repos.parse_raw_entry(
        {"path": "administration/homelab", "name": "homelab-administration", "branch": "main"}
    )
    assert not literal.is_wildcard
    assert literal.name == "homelab-administration"
    assert literal.branch == "main"


def test_parse_raw_entry_rejects_name_on_wildcard() -> None:
    with pytest.raises(ValueError, match="cannot set a 'name' override"):
        sync_repos.parse_raw_entry({"path": "homelab/**", "name": "all-homelab"})


def test_load_config_prefers_yaml_host_and_parses_excludes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = tmp_path / "repos.yaml"
    cfg.write_text(
        "gitlab_host: gitlab.svc.home.arpa\n"
        "exclude:\n"
        "  - homelab/old-experiment\n"
        "repos:\n"
        "  - homelab/**\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GITLAB_HOST", "stale.example.com")

    host, entries, excludes, sync_main = sync_repos.load_config(cfg)
    assert host == "gitlab.svc.home.arpa"
    assert excludes == {"homelab/old-experiment"}
    assert len(entries) == 1 and entries[0].path == "homelab/**"
    assert sync_main is True


def test_load_config_rejects_non_boolean_sync_main(tmp_path: Path) -> None:
    cfg = tmp_path / "repos.yaml"
    cfg.write_text('gitlab_host: gitlab.example.com\nsync_main: "false"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="'sync_main' must be a boolean"):
        sync_repos.load_config(cfg)


def test_read_token_env_and_file_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    token_file = tmp_path / "gitlab-pat"
    token_file.write_text("file-secret-token\n", encoding="utf-8")

    monkeypatch.setenv("GITLAB_TOKEN", "env-secret-token")
    assert sync_repos.read_token(token_file) == "env-secret-token"

    monkeypatch.delenv("GITLAB_TOKEN")
    assert sync_repos.read_token(token_file) == "file-secret-token"

    token_file.write_text("REPLACE_WITH_YOUR_GITLAB_PAT\n", encoding="utf-8")
    with pytest.raises(ValueError, match="placeholder"):
        sync_repos.read_token(token_file)


def test_parse_paginated_json_arrays() -> None:
    raw = '[{"path_with_namespace": "a/one"}]\n[{"path_with_namespace": "a/two"}]'
    items = sync_repos.parse_paginated_json_arrays(raw)
    assert [i["path_with_namespace"] for i in items] == ["a/one", "a/two"]


def test_build_cmd_env_and_redact(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GIT_CONFIG_COUNT", raising=False)
    token = "glpat-super-secret-value"
    env, secrets = sync_repos.build_cmd_env("gitlab.svc.home.arpa", token)

    assert env["GITLAB_HOST"] == "gitlab.svc.home.arpa"
    assert env["GITLAB_TOKEN"] == token
    assert env["GLAB_NO_PROMPT"] == "1"
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_CONFIG_KEY_0"] == "http.https://gitlab.svc.home.arpa/.extraHeader"

    expected_b64 = base64.b64encode(f"oauth2:{token}".encode()).decode()
    assert expected_b64 in secrets
    leaked = f"token={token} header=Basic {expected_b64}"
    redacted = sync_repos.redact(leaked, secrets)
    assert token not in redacted
    assert expected_b64 not in redacted


def test_fetch_group_projects_skips_empty_repos(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[list[str]] = []

    def fake_run_cmd(cmd: list[str], env: dict[str, str], secrets: list[str], cwd: Path | None = None):
        captured.append(cmd)
        stdout = (
            '[{"path_with_namespace": "infrastructure/containers/angular", "empty_repo": false},'
            ' {"path_with_namespace": "infrastructure/containers/empty", "empty_repo": true}]'
        )
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(sync_repos, "run_cmd", fake_run_cmd)
    projects = sync_repos.fetch_group_projects(
        "infrastructure/containers", include_subgroups=True, env={}, secrets=[]
    )

    assert projects == ["infrastructure/containers/angular"]
    assert captured == [
        [
            "glab",
            "api",
            "--paginate",
            "groups/infrastructure%2Fcontainers/projects?archived=false&include_subgroups=true&per_page=100",
        ]
    ]


def test_resolve_entries_excludes_and_deduplicates(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_fetch(group_path: str, include_subgroups: bool, env: dict[str, str], secrets: list[str]) -> list[str]:
        return ["homelab/app-a", "homelab/old-experiment", "homelab/app-b"]

    monkeypatch.setattr(sync_repos, "fetch_group_projects", fake_fetch)

    entries = [
        sync_repos.parse_raw_entry("homelab/**"),
        sync_repos.parse_raw_entry("homelab/app-a"),
        sync_repos.parse_raw_entry(
            {"path": "administration/homelab", "name": "homelab-administration", "branch": "main"}
        ),
    ]
    resolved, errors = sync_repos.resolve_entries(entries, {"homelab/old-experiment"}, env={}, secrets=[])

    assert errors == []
    assert [(r.path, r.rel_target, r.branch) for r in resolved] == [
        ("homelab/app-a", "homelab/app-a", None),
        ("homelab/app-b", "homelab/app-b", None),
        ("administration/homelab", "homelab-administration", "main"),
    ]


def test_sync_repo_clones_over_https_and_fetches_existing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], Path | None]] = []

    def fake_run_cmd(cmd: list[str], env: dict[str, str], secrets: list[str], cwd: Path | None = None):
        calls.append((cmd, cwd))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(sync_repos, "run_cmd", fake_run_cmd)

    spec_new = sync_repos.RepoSpec(path="administration/homelab", rel_target="homelab-administration", branch="main")
    msg_clone = sync_repos.sync_repo(spec_new, "gitlab.svc.home.arpa", tmp_path, env={}, secrets=[])
    assert "cloned administration/homelab" in msg_clone
    assert calls[-1] == (
        ["git", "for-each-ref", "--format=%(refname)", "refs/heads/main", "refs/remotes/origin/main"],
        tmp_path / "homelab-administration",
    )
    assert calls[-2] == (
        [
            "glab",
            "repo",
            "clone",
            "https://gitlab.svc.home.arpa/administration/homelab.git",
            str(tmp_path / "homelab-administration"),
            "--",
            "--branch",
            "main",
        ],
        None,
    )

    existing_dir = tmp_path / "catalog" / "git"
    (existing_dir / ".git").mkdir(parents=True)
    spec_existing = sync_repos.RepoSpec(path="catalog/git", rel_target="catalog/git")
    msg_fetch = sync_repos.sync_repo(spec_existing, "gitlab.svc.home.arpa", tmp_path, env={}, secrets=[])
    assert "fetched catalog/git" in msg_fetch
    assert calls[-2] == (["git", "fetch", "--all", "--prune"], existing_dir)
    assert calls[-1][0][:2] == ["git", "for-each-ref"]


@pytest.mark.parametrize(
    "state",
    ["no-remote-main", "no-local-main", "other-branch", "clean", "dirty", "ahead", "diverged", "other-worktree"],
)
def test_sync_main_branch_with_local_git(tmp_path: Path, state: str) -> None:
    def git(*args: str) -> str:
        return subprocess.check_output(
            [
                "git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
                "-c", "commit.gpgsign=false", *args,
            ],
            cwd=tmp_path,
            text=True,
        ).strip()

    git("init", "--initial-branch=main")
    git("commit", "--allow-empty", "-m", "base")
    base = git("rev-parse", "HEAD")
    git("branch", "feature")
    git("remote", "add", "origin", ".")
    git("switch", "--create", "remote-tip")
    (tmp_path / "upstream").write_text("upstream work", encoding="utf-8")
    git("add", "upstream")
    git("commit", "-m", "upstream")
    tip = git("rev-parse", "HEAD")
    if state != "no-remote-main":
        git("update-ref", "refs/remotes/origin/main", base if state == "ahead" else tip)

    git("switch", "main")
    local = base
    if state in {"ahead", "diverged"}:
        git("commit", "--allow-empty", "-m", "local")
        local = git("rev-parse", "HEAD")
    if state in {"no-local-main", "other-branch", "other-worktree"}:
        git("switch", "feature")
    if state == "no-local-main":
        git("branch", "-d", "main")
    if state == "other-worktree":
        git("worktree", "add", str(tmp_path.parent / f"{tmp_path.name}-worktree"), "main")
    if state in {"dirty", "other-branch"}:
        (tmp_path / "notes").write_text("local work", encoding="utf-8")

    active_branch = git("branch", "--show-current")
    status = git("status", "--porcelain")
    sync_repos.sync_main_branch(tmp_path, env={}, secrets=[])
    expected = tip if state in {"no-local-main", "other-branch", "clean"} else local
    assert git("rev-parse", "refs/heads/main") == expected
    assert git("branch", "--show-current") == active_branch
    assert git("status", "--porcelain") == status
    assert (tmp_path / "upstream").exists() == (state == "clean")
    if state == "no-local-main":
        assert git("rev-parse", "--abbrev-ref", "main@{upstream}") == "origin/main"


def test_main_can_disable_main_branch_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = tmp_path / "repos.yaml"
    cfg.write_text("gitlab_host: gitlab.example.com\nsync_main: false\nrepos: [catalog/git]\n", encoding="utf-8")
    target = tmp_path / "catalog" / "git"
    (target / ".git").mkdir(parents=True)
    calls = []

    def fake_run_cmd(cmd, env, secrets, cwd=None):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setenv("GITLAB_TOKEN", "dummy-token")
    monkeypatch.setattr(sync_repos.shutil, "which", lambda name: "/usr/bin/glab")
    monkeypatch.setattr(sync_repos, "ensure_glab_https", lambda *args: None)
    monkeypatch.setattr(sync_repos, "run_cmd", fake_run_cmd)
    assert sync_repos.main(["--config", str(cfg), "--workspace", str(tmp_path)]) == 0
    assert calls == [["git", "fetch", "--all", "--prune"]]


def test_main_dry_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    cfg = tmp_path / "repos.yaml"
    cfg.write_text(
        "gitlab_host: gitlab.svc.home.arpa\n"
        "repos:\n"
        "  - catalog/**\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GITLAB_TOKEN", "dummy-token")
    monkeypatch.setattr(sync_repos.shutil, "which", lambda name: "/usr/bin/glab")
    monkeypatch.setattr(sync_repos, "fetch_group_projects", lambda *a, **kw: ["catalog/git"])

    rc = sync_repos.main(["--config", str(cfg), "--workspace", str(tmp_path / "ws"), "--dry-run"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "[dry-run] clone catalog/git" in out
    assert "Resolved 1 repositories (0 group resolution errors)." in out
