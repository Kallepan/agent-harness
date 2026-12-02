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


def test_parse_raw_entry_literals() -> None:
    simple = sync_repos.parse_raw_entry("catalog/git")
    assert simple.path == "catalog/git"
    assert simple.provider == "gitlab"
    assert simple.name is None
    literal = sync_repos.parse_raw_entry(
        {"path": "administration/homelab", "name": "homelab-administration", "branch": "main"}
    )
    assert literal.name == "homelab-administration"
    assert literal.branch == "main"


@pytest.mark.parametrize("provider", [None, "gitlab", "github"])
@pytest.mark.parametrize("path", ["group/*", "group/**", "group/repo*", "group/repo?", "group/[ab]"])
def test_parse_raw_entry_rejects_wildcards(provider, path) -> None:
    entry = {"provider": provider, "path": path, "name": "Repo"} if provider else path
    with pytest.raises(ValueError, match="Wildcard repository paths are not supported"):
        sync_repos.parse_raw_entry(entry)


def test_load_config_prefers_yaml_host_and_parses_excludes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = tmp_path / "repos.yaml"
    cfg.write_text(
        "gitlab_host: gitlab.svc.home.arpa\n"
        "exclude:\n"
        "  - homelab/old-experiment\n"
        "repos:\n"
        "  - homelab/app-a\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GITLAB_HOST", "stale.example.com")

    host, entries, excludes, sync_main = sync_repos.load_config(cfg)
    assert host == "gitlab.svc.home.arpa"
    assert excludes == {"homelab/old-experiment"}
    assert len(entries) == 1 and entries[0].path == "homelab/app-a"
    assert sync_main is True


def test_current_manifest_resolves_explicit_entries() -> None:
    _, entries, excludes, _ = sync_repos.load_config(REPO_ROOT / "repos.yaml")
    repos = sync_repos.resolve_entries(entries, excludes)
    expected = [
        (entry.provider, entry.path, entry.name or entry.path, entry.branch)
        for entry in entries if entry.provider != "gitlab" or entry.path not in excludes
    ]
    assert [(repo.provider, repo.path, repo.rel_target, repo.branch) for repo in repos] == expected


@pytest.mark.parametrize("entry", ["'group/**'", "{path: 'group/*', name: Repo}"])
def test_main_rejects_wildcards_before_credentials_or_commands(tmp_path, monkeypatch, capsys, entry) -> None:
    cfg = tmp_path / "repos.yaml"
    cfg.write_text(f"gitlab_host: gitlab.example.com\nrepos:\n  - {entry}\n")

    def unexpected(*args, **kwargs):
        raise AssertionError("Wildcard rejection must happen before authentication or commands")

    monkeypatch.setattr(sync_repos, "read_token", unexpected)
    monkeypatch.setattr(sync_repos, "run_cmd", unexpected)
    workspace = tmp_path / "ws"
    assert sync_repos.main(["--config", str(cfg), "--workspace", str(workspace)]) == 1
    assert "Wildcard repository paths are not supported" in capsys.readouterr().err
    assert not workspace.exists()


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


def test_resolve_entries_excludes_and_deduplicates() -> None:
    entries = [
        sync_repos.parse_raw_entry("homelab/app-a"),
        sync_repos.parse_raw_entry("homelab/old-experiment"),
        sync_repos.parse_raw_entry("homelab/app-b"),
        sync_repos.parse_raw_entry("homelab/app-a"),
        sync_repos.parse_raw_entry(
            {"path": "administration/homelab", "name": "homelab-administration", "branch": "main"}
        ),
    ]
    resolved = sync_repos.resolve_entries(entries, {"homelab/old-experiment"})

    assert [(r.path, r.rel_target, r.branch) for r in resolved] == [
        ("homelab/app-a", "homelab/app-a", None),
        ("homelab/app-b", "homelab/app-b", None),
        ("administration/homelab", "homelab-administration", "main"),
    ]


def test_sync_repo_clones_over_https_and_fetches_existing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], Path | None]] = []

    def fake_run_cmd(cmd: list[str], env: dict[str, str], secrets: list[str], cwd: Path | None = None):
        calls.append((cmd, cwd))
        stdout = "https://gitlab.svc.home.arpa/catalog/git.git\n" if cmd[1:3] == ["remote", "get-url"] else ""
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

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
        stdout = "https://gitlab.example.com/catalog/git.git\n" if cmd[1:3] == ["remote", "get-url"] else ""
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

    monkeypatch.setenv("GITLAB_TOKEN", "dummy-token")
    monkeypatch.setattr(sync_repos.shutil, "which", lambda name: "/usr/bin/glab")
    monkeypatch.setattr(sync_repos, "ensure_glab_https", lambda *args: None)
    monkeypatch.setattr(sync_repos, "run_cmd", fake_run_cmd)
    assert sync_repos.main(["--config", str(cfg), "--workspace", str(tmp_path)]) == 0
    assert calls == [["git", "remote", "get-url", "--all", "origin"], ["git", "fetch", "--all", "--prune"]]


def test_main_dry_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    cfg = tmp_path / "repos.yaml"
    cfg.write_text(
        "gitlab_host: gitlab.svc.home.arpa\n"
        "repos:\n"
        "  - path: catalog/git\n"
        "    name: Git\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GITLAB_TOKEN", "dummy-token")
    monkeypatch.setattr(sync_repos.shutil, "which", lambda name: "/usr/bin/glab")
    calls = []

    def run(cmd, env, secrets, cwd=None):
        calls.append(cmd)
        raise AssertionError("Dry-run must not invoke commands")

    monkeypatch.setattr(sync_repos, "run_cmd", run)

    rc = sync_repos.main(["--config", str(cfg), "--workspace", str(tmp_path / "ws"), "--dry-run"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "[dry-run] clone catalog/git" in out
    assert f"-> {tmp_path / 'ws' / 'Git'}" in out
    assert "Resolved 1 repositories." in out
    assert not calls
    assert not (tmp_path / "ws").exists()


@pytest.mark.parametrize("entry", [
    {"provider": "unknown", "path": "owner/repo"},
    {"provider": "github", "path": "owner/*"},
    {"provider": "github", "path": "owner/**"},
    {"provider": "github", "path": "group/subgroup/repo"},
    {"provider": "github", "path": "owner/.."},
    {"provider": "github", "path": "owner/repo?query"},
])
def test_invalid_provider_entries(entry) -> None:
    with pytest.raises(ValueError):
        sync_repos.parse_raw_entry(entry)


def test_github_token_optional_env(monkeypatch) -> None:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    assert sync_repos.read_github_token() == ""
    monkeypatch.setenv("GITHUB_TOKEN", "REPLACE_WITH_YOUR_GITHUB_PAT")
    assert sync_repos.read_github_token() == ""
    monkeypatch.setenv("GITHUB_TOKEN", " env-token\n")
    assert sync_repos.read_github_token() == "env-token"


def test_github_environment_is_scoped_and_redacted(monkeypatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "test.key")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "test-value")
    monkeypatch.setenv("GITLAB_TOKEN", "other-secret")
    monkeypatch.setenv("GITHUB_TOKEN", "github-secret")
    monkeypatch.setenv("GH_TOKEN", "gh-secret")
    env, secrets = sync_repos.build_cmd_env("github.com", "github-secret", "github")
    assert not {"GITLAB_TOKEN", "GITHUB_TOKEN", "GH_TOKEN"} & env.keys()
    assert env["GIT_CONFIG_COUNT"] == "2"
    assert env["GIT_CONFIG_KEY_0"] == "test.key"
    assert env["GIT_CONFIG_KEY_1"] == "http.https://github.com/.extraHeader"
    encoded = base64.b64encode(b"x-access-token:github-secret").decode()
    assert env["GIT_CONFIG_VALUE_1"] == f"Authorization: Basic {encoded}"
    assert sync_repos.redact(f"github-secret {encoded}", secrets) == "***REDACTED*** ***REDACTED***"
    public_env, public_secrets = sync_repos.build_cmd_env("github.com", "", "github")
    assert public_env["GIT_CONFIG_COUNT"] == "1"
    assert public_secrets == []


def test_mixed_resolution_keeps_providers_distinct() -> None:
    entries = [
        sync_repos.parse_raw_entry({"path": "owner/repo", "name": "gitlab-repo"}),
        sync_repos.parse_raw_entry({"provider": "github", "path": "owner/repo"}),
        sync_repos.parse_raw_entry({"provider": "github", "path": "OWNER/REPO"}),
    ]
    repos = sync_repos.resolve_entries(entries, set())
    assert [(r.provider, r.rel_target) for r in repos] == [
        ("gitlab", "gitlab-repo"), ("github", "owner/repo"),
    ]
    # Legacy excludes must not accidentally exclude GitHub repositories.
    repos = sync_repos.resolve_entries(entries, {"owner/repo"})
    assert len(repos) == 1 and repos[0].provider == "github"


@pytest.mark.parametrize("targets", [("same", "same"), ("parent", "parent/child"), ("parent/child", "parent")])
def test_checkout_overlap_rejected(tmp_path, targets) -> None:
    repos = [sync_repos.RepoSpec(path=f"owner/repo{i}", rel_target=t) for i, t in enumerate(targets)]
    with pytest.raises(ValueError, match="Overlapping"):
        sync_repos.validate_targets(repos, tmp_path)


def test_checkout_symlink_escape_rejected(tmp_path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "escape").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match="escapes"):
        sync_repos.validate_targets([sync_repos.RepoSpec("owner/repo", "escape/repo")], workspace)


@pytest.mark.parametrize("origin", [
    "https://github.com/owner/other.git", "https://gitlab.com/owner/repo.git",
    "https://token@github.com/owner/repo.git", "git@github.com:owner/repo.git", "",
    "https://github.com/owner/repo.git\nhttps://github.com/owner/other.git",
])
def test_origin_mismatch_stops_before_fetch(tmp_path, monkeypatch, origin) -> None:
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    calls = []
    def run(cmd, env, secrets, cwd=None):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout=origin, stderr="")
    monkeypatch.setattr(sync_repos, "run_cmd", run)
    with pytest.raises(RuntimeError, match="origin does not match"):
        sync_repos.sync_repo(sync_repos.RepoSpec("owner/repo", "repo", provider="github"),
                             "github.com", tmp_path, {}, [])
    assert len(calls) == 1


def test_github_clone_uses_git_and_branch(tmp_path, monkeypatch) -> None:
    calls = []
    def run(cmd, env, secrets, cwd=None):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
    monkeypatch.setattr(sync_repos, "run_cmd", run)
    spec = sync_repos.RepoSpec("owner/repo", "repo", branch="develop", provider="github")
    sync_repos.sync_repo(spec, "github.com", tmp_path, {}, [], sync_main=False)
    assert calls == [["git", "clone", "--branch", "develop", "--", "https://github.com/owner/repo.git", str(tmp_path / "repo")]]


def test_public_github_only_sync(tmp_path, monkeypatch, capsys) -> None:
    cfg = tmp_path / "repos.yaml"
    cfg.write_text("sync_main: false\nrepos:\n  - provider: github\n    path: owner/repo\n")
    monkeypatch.delenv("GITLAB_HOST", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(sync_repos.shutil, "which", lambda name: None)
    calls = []
    def run(cmd, env, secrets, cwd=None):
        calls.append(cmd)
        assert secrets == []
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
    monkeypatch.setattr(sync_repos, "run_cmd", run)
    args = ["--config", str(cfg), "--workspace", str(tmp_path / "ws")]
    assert sync_repos.main([*args, "--dry-run"]) == 0
    assert not calls and not (tmp_path / "ws").exists()
    assert "[github]" in capsys.readouterr().out
    assert sync_repos.main(args) == 0
    assert calls[0][:3] == ["git", "clone", "--"]


def test_mixed_main_uses_separate_credentials(tmp_path, monkeypatch) -> None:
    cfg = tmp_path / "repos.yaml"
    cfg.write_text("gitlab_host: gitlab.example.com\nsync_main: false\nrepos:\n"
                   "  - group/project\n  - provider: github\n    path: owner/repo\n")
    monkeypatch.setenv("GITLAB_TOKEN", "gitlab-secret")
    monkeypatch.setenv("GITHUB_TOKEN", "github-secret")
    monkeypatch.setattr(sync_repos.shutil, "which", lambda name: "/bin/glab")
    monkeypatch.setattr(sync_repos, "ensure_glab_https", lambda *args: None)
    calls = []
    def run(cmd, env, secrets, cwd=None):
        calls.append((cmd, env))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
    monkeypatch.setattr(sync_repos, "run_cmd", run)
    assert sync_repos.main(["--config", str(cfg), "--workspace", str(tmp_path / "ws")]) == 0
    assert len(calls) == 2
    assert calls[0][0][0] == "glab"
    assert calls[0][1]["GITLAB_TOKEN"] == "gitlab-secret"
    assert "GITHUB_TOKEN" not in calls[0][1]
    assert calls[1][0][0] == "git"
    assert "GITLAB_TOKEN" not in calls[1][1]


def test_github_existing_checkout_fetches_after_origin_check(tmp_path, monkeypatch) -> None:
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    calls = []

    def run(cmd, env, secrets, cwd=None):
        calls.append(cmd)
        stdout = "https://github.com/OWNER/REPO.git\n" if cmd[1:3] == ["remote", "get-url"] else ""
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(sync_repos, "run_cmd", run)
    spec = sync_repos.RepoSpec("owner/repo", "repo", provider="github")
    sync_repos.sync_repo(spec, "github.com", tmp_path, {}, [], sync_main=False)
    assert calls == [["git", "remote", "get-url", "--all", "origin"], ["git", "fetch", "--all", "--prune"]]


def test_github_command_failure_redacts_token_and_header(monkeypatch) -> None:
    env, secrets = sync_repos.build_cmd_env("github.com", "github-secret", "github")

    def run(*args, **kwargs):
        return subprocess.CompletedProcess(args[0], 1, stdout="", stderr=" ".join(secrets))

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(RuntimeError) as error:
        sync_repos.run_cmd(["git", "fetch"], env, secrets)
    assert all(secret not in str(error.value) for secret in secrets)


def test_main_collision_fails_without_clone(tmp_path, monkeypatch, capsys) -> None:
    cfg = tmp_path / "repos.yaml"
    cfg.write_text("repos:\n  - provider: github\n    path: owner/one\n    name: same\n"
                   "  - provider: github\n    path: owner/two\n    name: same\n")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    assert sync_repos.main(["--config", str(cfg), "--workspace", str(tmp_path / "ws")]) == 1
    assert "Overlapping checkout target" in capsys.readouterr().err
    assert not (tmp_path / "ws").exists()
