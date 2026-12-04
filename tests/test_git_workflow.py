from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "git_workflow.py"


def git(path, *args):
    return subprocess.check_output(["git", "-C", str(path), *args], text=True).strip()


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    for key in os.environ.copy():
        if key.startswith(("GIT_", "HARNESS_GIT_")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    root = tmp_path / "workflow root"
    repo = tmp_path / "original checkout"
    remote = tmp_path / "bare remote.git"
    git(tmp_path, "init", "--bare", "--initial-branch=trunk", str(remote))
    git(tmp_path, "init", "--initial-branch=trunk", str(repo))
    git(repo, "config", "user.name", "Workflow Test")
    git(repo, "config", "user.email", "test@example.invalid")
    (repo / "app.txt").write_text("original\n")
    git(repo, "add", "app.txt")
    git(repo, "commit", "-m", "initial")
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "push", "origin", "trunk")

    def run(*args, ok=True, use_root=root, cwd=None):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--root", str(use_root), *map(str, args)],
            text=True, capture_output=True, check=False, cwd=cwd,
        )
        data = json.loads(result.stdout)
        assert data["ok"] is ok, data
        assert result.returncode == (0 if ok else 1)
        return data

    return repo, remote, root, run


def start(sandbox, branch="feat/add-cache", **kwargs):
    repo, _, _, run = sandbox
    return run("start", "--repo", repo, "--branch", branch, **kwargs)


def check(run, workflow, code="pass", *paths, ok=True):
    paths = [arg for path in (paths or ("app.txt",)) for arg in ("--path", path)]
    return run("validate", workflow, *paths, "--check", json.dumps([sys.executable, "-c", code]), ok=ok)


@pytest.mark.parametrize("branch", ["feature/not-allowed", "fix/Upper", "chore/a--b", "feat/a/b", "main", "master"])
def test_invalid_branch(sandbox, branch):
    assert "branch" in start(sandbox, branch, ok=False)["error"]


@pytest.mark.parametrize(("url", "provider"), [
    ("https://github.com/owner/repo.git", "github"),
    ("https://GITHUB.COM/owner/repo.git", "github"),
    ("https://gitlab.example/team/repo.git", "gitlab"),
    ("https://github.com.evil.example/owner/repo.git", None),
    ("https://other.example/owner/repo.git", None),
    ("https://github.com:444/owner/repo.git", None),
    ("http://github.com/owner/repo.git", None),
    ("ssh://git@github.com/owner/repo.git", None),
    ("git@github.com:owner/repo.git", None),
    (None, None),
])
def test_workflow_git_credentials_are_provider_and_host_scoped(tmp_path, monkeypatch, url, provider):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    helper = importlib.import_module("git_change.git")
    for key in os.environ.copy():
        if key.startswith("GIT_CONFIG_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("GITLAB_HOST", "gitlab.example")
    monkeypatch.setenv("GITLAB_TOKEN", "gitlab-secret")
    monkeypatch.setenv("GITHUB_TOKEN", "github-secret")
    monkeypatch.setenv("GH_TOKEN", "unused-secret")
    monkeypatch.setenv("GIT_DIR", "/untrusted")
    monkeypatch.setenv("GIT_TRACE_CURL", "1")
    monkeypatch.setenv("GIT_CURL_VERBOSE", "1")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "test.key")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "existing")
    captured = []

    def run(cmd, **kwargs):
        captured.append((cmd, kwargs["env"]))
        return subprocess.CompletedProcess(cmd, 0, stdout="ok\n", stderr="")

    monkeypatch.setattr(helper.subprocess, "run", run)
    assert helper.git(tmp_path, "fetch", "origin", auth_url=url) == "ok\n"
    cmd, env = captured[0]
    assert not {"GITHUB_TOKEN", "GH_TOKEN", "GITLAB_TOKEN", "GIT_DIR", "GIT_TRACE_CURL", "GIT_CURL_VERBOSE"} & env.keys()
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_CONFIG_KEY_0"] == "test.key"
    assert env["GIT_CONFIG_VALUE_0"] == "existing"
    assert "github-secret" not in repr(cmd) and "gitlab-secret" not in repr(cmd)
    if provider:
        import base64
        host, username, token = (
            ("github.com", "x-access-token", "github-secret") if provider == "github"
            else ("gitlab.example", "oauth2", "gitlab-secret")
        )
        encoded = base64.b64encode(f"{username}:{token}".encode()).decode()
        assert env["GIT_CONFIG_COUNT"] == "2"
        assert env["GIT_CONFIG_KEY_1"] == f"http.https://{host}/.extraHeader"
        assert env["GIT_CONFIG_VALUE_1"] == f"Authorization: Basic {encoded}"
        assert "http.followRedirects=false" in cmd
    else:
        assert env["GIT_CONFIG_COUNT"] == "1"
        assert "http.followRedirects=false" not in cmd


def test_workflow_github_without_token_never_uses_gitlab_credentials(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    helper = importlib.import_module("git_change.git")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("GITLAB_HOST", "github.com")
    monkeypatch.setenv("GITLAB_TOKEN", "gitlab-secret")
    for key in os.environ.copy():
        if key.startswith("GIT_CONFIG_"):
            monkeypatch.delenv(key)

    def run(cmd, **kwargs):
        assert "GIT_CONFIG_COUNT" not in kwargs["env"]
        return subprocess.CompletedProcess(cmd, 1, stdout="github-secret", stderr="gitlab-secret")

    monkeypatch.setattr(helper.subprocess, "run", run)
    with pytest.raises(helper.WorkflowError, match="Git fetch failed") as error:
        helper.git(tmp_path, "fetch", "origin", auth_url="https://github.com/owner/repo.git")
    assert "secret" not in str(error.value)


def test_latest_default_and_dirty_original_preserved(sandbox, tmp_path):
    repo, remote, _, _ = sandbox
    old = git(repo, "rev-parse", "HEAD")
    other = tmp_path / "other"
    git(tmp_path, "clone", str(remote), str(other))
    git(other, "-c", "user.name=Other", "-c", "user.email=other@example.invalid",
        "commit", "--allow-empty", "-m", "remote update")
    git(other, "push")
    (repo / "app.txt").write_text("staged\n")
    git(repo, "add", "app.txt")
    (repo / "app.txt").write_text("unstaged\n")
    (repo / "untracked").write_text("retain\n")
    before = git(repo, "status", "--porcelain")
    task = start(sandbox)
    assert task["base_branch"] == task["default_branch"] == "trunk"
    assert task["base_sha"] == git(other, "rev-parse", "HEAD")
    tree = Path(task["worktree"])
    assert tree.is_absolute() and not tree.is_relative_to(repo)
    assert git(tree, "branch", "--show-current") == task["task_branch"]
    assert (tree / "app.txt").read_text() == "original\n"
    assert git(repo, "rev-parse", "HEAD") == old
    assert git(repo, "status", "--porcelain") == before
    assert git(repo, "show", ":app.txt") == "staged"
    assert (repo / "app.txt").read_text() == "unstaged\n"
    assert (repo / "untracked").read_text() == "retain\n"


def test_explicit_base_and_remote(sandbox, monkeypatch):
    repo, remote, _, run = sandbox
    git(repo, "remote", "add", "upstream", str(remote))
    git(repo, "push", "upstream", "trunk:stable")
    monkeypatch.setenv("HARNESS_GIT_REMOTE", "upstream")
    monkeypatch.setenv("HARNESS_GIT_BASE", "stable")  # Removed setting must have no effect.
    assert start(sandbox)["base_branch"] == "trunk"
    task = run("start", "--repo", repo, "--branch", "fix/cache", "--base", "stable")
    assert (task["base_branch"], task["default_branch"], task["remote"]) == ("stable", "trunk", "upstream")


def test_collisions(sandbox):
    repo, _, _, run = sandbox
    git(repo, "branch", "fix/local")
    assert "Local" in start(sandbox, "fix/local", ok=False)["error"]
    git(repo, "push", "origin", "trunk:fix/remote")
    assert "Remote" in start(sandbox, "fix/remote", ok=False)["error"]
    task = start(sandbox)
    assert "Worktree" in start(sandbox, ok=False)["error"]
    assert "outside" in run("start", "--repo", repo, "--branch", "fix/cache",
                            use_root=repo / "inside", ok=False)["error"]
    assert run("list")["workflows"][0]["workflow_id"] == task["workflow_id"]


def test_continue_remote_branch(sandbox, tmp_path):
    repo, remote, root, run = sandbox
    branch = "team/cache/FollowUp"
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "push", "origin", "trunk:stable")
    other = tmp_path / "other"
    git(tmp_path, "clone", str(remote), str(other))
    git(other, "switch", "-c", branch)
    (other / "app.txt").write_text("existing change\n")
    git(other, "add", "app.txt")
    git(other, "-c", "user.name=Other", "-c", "user.email=other@example.invalid",
        "commit", "-m", "existing change")
    git(other, "push", "origin", branch)
    starting_tip = git(other, "rev-parse", "HEAD")

    task = run("start", "--repo", repo, "--branch", branch, "--existing-branch", "--base", "stable")
    workflow = task["workflow_id"]
    tree = Path(task["worktree"])
    assert task["existing_branch"] and task["base_branch"] == "stable"
    assert task["base_sha"] == base
    assert task["start_sha"] == task["remote_start_sha"] == starting_tip
    assert (tree / "app.txt").read_text() == "existing change\n"
    assert run("status", workflow, "--verify-location", cwd=tree)["head_sha"] == starting_tip

    record = root / "records" / f"{workflow}.json"
    state = json.loads(record.read_text())
    record.write_text(json.dumps({**state, "phase": "starting"}))
    assert run("status", workflow)["phase"] == "active"
    (tree / "app.txt").write_text("follow-up change\n")
    check(run, workflow)
    commit = run("commit", workflow, "--message", "fix: follow up on cache")["commit_sha"]
    state = json.loads(record.read_text())
    del state["commit_sha"]
    record.write_text(json.dumps(state))
    assert run("status", workflow)["commit_sha"] == commit
    assert git(tree, "rev-parse", "HEAD^") == starting_tip
    assert "unpushed" in run("cleanup", workflow, ok=False)["error"]
    assert run("push", workflow)["pushed_sha"] == commit
    assert run("push", workflow)["pushed_sha"] == commit
    status = run("status", workflow, "--remote-check")
    assert status["remote_sha"] == commit and status["target_exists"]
    assert git(repo, "branch", "--show-current") == "trunk"
    assert git(repo, "status", "--porcelain") == ""
    assert run("cleanup", workflow)["phase"] == "cleaned"
    assert git(repo, "rev-parse", f"refs/heads/{branch}") == commit


@pytest.mark.parametrize("published", [False, True])
def test_continue_existing_local_branch(sandbox, published):
    repo, remote, _, run = sandbox
    branch = "feature/FollowUp"
    git(repo, "switch", "-c", branch)
    git(repo, "commit", "--allow-empty", "-m", "existing change")
    tip = git(repo, "rev-parse", "HEAD")
    if published:
        git(repo, "push", "origin", branch)
    git(repo, "switch", "trunk")

    task = run("start", "--repo", repo, "--branch", branch, "--existing-branch")
    workflow = task["workflow_id"]
    assert task["start_sha"] == tip
    assert task["remote_start_sha"] == (tip if published else None)
    tree = Path(task["worktree"])
    if not published:
        assert "unpushed" in run("cleanup", workflow, ok=False)["error"]
    (tree / "app.txt").write_text("follow-up change\n")
    check(run, workflow)
    commit = run("commit", workflow, "--message", "chore: continue branch")["commit_sha"]
    assert run("push", workflow)["pushed_sha"] == commit
    assert git(remote, "rev-parse", f"refs/heads/{branch}^") == tip


def test_existing_branch_blockers(sandbox):
    repo, _, _, run = sandbox

    def rejected(branch, *options):
        return run("start", "--repo", repo, "--branch", branch, "--existing-branch", *options, ok=False)["error"]

    assert "not found" in rejected("missing")
    git(repo, "push", "origin", "trunk:stable", "trunk:main", "trunk:release/1.0")
    for protected in ("trunk", "main", "release/1.0"):
        assert "protected" in rejected(protected)
    assert "protected" in rejected("stable", "--base", "stable")
    git(repo, "switch", "-c", "follow-up")
    assert "already checked out" in rejected("follow-up")
    git(repo, "push", "origin", "follow-up")
    git(repo, "commit", "--allow-empty", "-m", "local change")
    tip = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "trunk")
    assert "different commits" in rejected("follow-up")
    assert git(repo, "rev-parse", "follow-up") == tip
    assert run("list")["workflows"] == []


@pytest.mark.parametrize("remote_change", ["advance", "delete"])
@pytest.mark.parametrize("operation", ["commit", "push"])
def test_existing_branch_remote_changes_block_publication(sandbox, operation, remote_change):
    repo, remote, _, run = sandbox
    branch = "follow-up"
    git(repo, "push", "origin", f"trunk:{branch}")
    task = run("start", "--repo", repo, "--branch", branch, "--existing-branch")
    workflow = task["workflow_id"]
    (Path(task["worktree"]) / "app.txt").write_text("follow-up change\n")
    check(run, workflow)
    message = ("--message", "fix: follow up")
    if operation == "push":
        run("commit", workflow, *message)
    if remote_change == "advance":
        git(repo, "commit", "--allow-empty", "-m", "concurrent change")
        git(repo, "push", "origin", f"trunk:{branch}")
    else:
        git(repo, "push", "origin", "--delete", branch)
    before = git(remote, "for-each-ref", "--format=%(refname) %(objectname)")
    error = run(operation, workflow, *(message if operation == "commit" else ()), ok=False)["error"]
    assert "Remote task branch" in error
    assert git(remote, "for-each-ref", "--format=%(refname) %(objectname)") == before


def test_concurrent_isolation(sandbox):
    with ThreadPoolExecutor(max_workers=2) as pool:
        one, two = pool.map(lambda branch: start(sandbox, branch), ["fix/one", "fix/two"])
    assert one["worktree"] != two["worktree"]
    assert one["workflow_id"] != two["workflow_id"]
    assert one["base_sha"] == two["base_sha"]


def test_default_branch_is_protected(sandbox):
    _, remote, _, run = sandbox
    task = start(sandbox)
    workflow = task["workflow_id"]
    (Path(task["worktree"]) / "app.txt").write_text("new\n")
    check(run, workflow)
    git(remote, "branch", task["task_branch"], "trunk")
    git(remote, "symbolic-ref", "HEAD", "refs/heads/" + task["task_branch"])
    assert "protected" in run("commit", workflow, "--message", "feat: change", ok=False)["error"]


def test_commit_and_push(sandbox):
    _, _, _, run = sandbox
    task = start(sandbox)
    workflow = task["workflow_id"]
    (Path(task["worktree"]) / "app.txt").write_text("new\n")
    check(run, workflow)
    commit = run("commit", workflow, "--message", "feat: change")["commit_sha"]
    assert run("push", workflow)["pushed_sha"] == commit


def test_commit_uses_git_identity_from_environment(sandbox, monkeypatch):
    repo, _, _, run = sandbox
    identity = {
        "GIT_AUTHOR_NAME": "Agent Author",
        "GIT_AUTHOR_EMAIL": "author@example.invalid",
        "GIT_COMMITTER_NAME": "Agent Committer",
        "GIT_COMMITTER_EMAIL": "committer@example.invalid",
    }
    for key, value in identity.items():
        monkeypatch.setenv(key, value)
    task = start(sandbox)
    workflow = task["workflow_id"]
    tree = Path(task["worktree"])
    (tree / "app.txt").write_text("new\n")
    check(run, workflow)
    commit = run("commit", workflow, "--message", "feat: change")["commit_sha"]

    assert git(tree, "show", "-s", "--format=%an%n%ae%n%cn%n%ce", commit).splitlines() == list(identity.values())
    assert git(repo, "config", "--local", "user.name") == "Workflow Test"
    assert git(repo, "config", "--local", "user.email") == "test@example.invalid"


def test_failed_validation_and_empty_prevent_publishing(sandbox):
    _, _, _, run = sandbox
    task = start(sandbox)
    workflow = task["workflow_id"]
    assert "no empty" in check(run, workflow, ok=False)["error"]
    tree = Path(task["worktree"])
    (tree / "app.txt").write_text("candidate\n")
    check(run, workflow)
    assert "failed" in check(run, workflow, "raise SystemExit(3)", ok=False)["error"]
    assert "validation" in run("commit", workflow, "--message", "feat: change", ok=False)["error"]
    run("push", workflow, ok=False)
    check(run, workflow, f"from pathlib import Path; assert Path.cwd() == Path({str(tree)!r})")
    (tree / "app.txt").write_text("unreviewed\n")
    assert "changed" in run("commit", workflow, "--message", "feat: change", ok=False)["error"]


def test_hook_detached_push_and_cleanup(sandbox):
    repo, remote, _, run = sandbox
    task = start(sandbox)
    workflow = task["workflow_id"]
    tree = Path(task["worktree"])
    (tree / "app.txt").write_text("new\n")
    assert "local files" in run("cleanup", workflow, ok=False)["error"]
    check(run, workflow)
    hook = repo / ".git/hooks/pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o700)
    run("commit", workflow, "--message", "feat: add cache", ok=False)
    hook.unlink()
    commit = run("commit", workflow, "--message", "feat: add cache")["commit_sha"]
    assert "unpushed" in run("cleanup", workflow, ok=False)["error"]
    git(tree, "checkout", "--detach")
    run("push", workflow, ok=False)
    git(tree, "checkout", task["task_branch"])
    monkeypatch_path = repo / ".git/hooks/pre-push"
    monkeypatch_path.write_text("#!/bin/sh\nexit 1\n")
    monkeypatch_path.chmod(0o700)
    run("push", workflow, ok=False)
    monkeypatch_path.unlink()
    git(repo, "tag", "-a", "not-published", "-m", "tag", commit)
    git(repo, "config", "remote.origin.mirror", "true")
    git(repo, "config", "push.followTags", "true")
    assert run("push", workflow)["pushed_sha"] == commit
    assert run("push", workflow)["pushed_sha"] == commit  # interrupted/repeated push
    assert git(tree, "rev-parse", "--abbrev-ref", "@{upstream}") == "origin/" + task["task_branch"]
    assert git(remote, "for-each-ref", "--format=%(refname)") == f"refs/heads/{task['task_branch']}\nrefs/heads/trunk"
    status = run("status", workflow, "--remote-check")
    assert status["remote_sha"] == commit and status["target_exists"]
    assert run("cleanup", workflow)["phase"] == "cleaned"
    assert not tree.exists()
    assert git(repo, "rev-parse", task["task_branch"]) == commit


def test_reject_remote_collision_and_unrelated_index(sandbox):
    repo, _, _, run = sandbox
    task = start(sandbox)
    workflow = task["workflow_id"]
    tree = Path(task["worktree"])
    (tree / "app.txt").write_text("new\n")
    (tree / "unrelated").write_text("don't stage\n")
    git(tree, "add", "unrelated")
    assert "unrelated" in check(run, workflow, ok=False)["error"]
    git(tree, "restore", "--staged", "--", "unrelated")
    (tree / "unrelated").unlink()
    check(run, workflow)
    run("commit", workflow, "--message", "feat: add cache")
    git(repo, "push", "origin", "trunk:" + task["task_branch"])
    assert "different commit" in run("push", workflow, ok=False)["error"]


def test_interrupted_commit(sandbox):
    _, remote, root, run = sandbox
    task = start(sandbox)
    workflow = task["workflow_id"]
    tree = Path(task["worktree"])
    (tree / "app.txt").write_text("new\n")
    check(run, workflow)
    assert "Conventional Commit" in run("commit", workflow, "--message", "fix: wrong type", ok=False)["error"]
    commit = run("commit", workflow, "--message", "feat: add cache")["commit_sha"]
    record = root / "records" / f"{workflow}.json"
    state = json.loads(record.read_text())
    del state["commit_sha"]  # Simulate termination just after Git committed.
    for added in ("start_sha", "existing_branch", "remote_start_sha"):
        del state[added]  # A workflow record written before existing branch support.
    record.write_text(json.dumps(state))
    assert run("status", workflow)["commit_sha"] == commit
    git(remote, "branch", task["task_branch"], "trunk")
    git(remote, "symbolic-ref", "HEAD", "refs/heads/" + task["task_branch"])
    assert "protected" in run("push", workflow, ok=False)["error"]


def test_cleanup_refuses_ignored_files(sandbox):
    repo, _, _, run = sandbox
    (repo / ".git/info/exclude").write_text("local.cache\n")
    task = start(sandbox)
    tree = Path(task["worktree"])
    (tree / "local.cache").write_text("keep\n")
    assert "local files" in run("cleanup", task["workflow_id"], ok=False)["error"]
    assert (tree / "local.cache").read_text() == "keep\n"


def test_same_slug_in_separate_repositories(sandbox, tmp_path):
    repo, remote, _, run = sandbox
    fork = tmp_path / "independent-remote.git"
    other = tmp_path / "independent-checkout"
    git(repo, "clone", "--bare", str(remote), str(fork))
    git(repo, "clone", str(fork), str(other))
    one = start(sandbox)
    two = run("start", "--repo", other, "--branch", one["task_branch"])
    assert one["worktree"] != two["worktree"]
    assert one["repository"] != two["repository"]
    assert one["base_sha"] == two["base_sha"]


def test_sensitive_candidate_rejected(sandbox):
    _, _, _, run = sandbox
    task = start(sandbox)
    tree = Path(task["worktree"])
    (tree / ".env").write_text("DEMO=placeholder\n")
    assert "Sensitive" in check(run, task["workflow_id"], "pass", ".env", ok=False)["error"]
    (tree / "app.txt").write_text("-----BEGIN TEST PRIVATE KEY-----\nplaceholder\n")
    assert "Potential private key" in check(run, task["workflow_id"], ok=False)["error"]


def test_verify_location_checks_cwd_branch_and_does_not_change_records(sandbox):
    repo, _, root, run = sandbox
    task = start(sandbox)
    workflow = task["workflow_id"]
    tree = Path(task["worktree"])
    records = root / "records"
    record = records / f"{workflow}.json"
    # Simulate an interrupted start. Normal status would recover the record;
    # the implementer's location probe must not.
    record.write_text(json.dumps({**json.loads(record.read_text()), "phase": "starting"}))
    before = record.read_bytes()
    assert "Current directory" in run("status", workflow, "--verify-location", cwd=repo, ok=False)["error"]
    subdir = tree / "src"
    subdir.mkdir()
    assert "Current directory" in run("status", workflow, "--verify-location", cwd=subdir, ok=False)["error"]
    assert run("status", workflow, "--verify-location", cwd=tree) == {
        "ok": True, "workflow_id": workflow, "worktree": str(tree),
        "task_branch": task["task_branch"], "head_sha": task["base_sha"],
    }
    assert record.read_bytes() == before
    assert not (records / f"{workflow}.lock").exists()
    git(tree, "checkout", "--detach")
    assert not run("status", workflow, "--verify-location", cwd=tree, ok=False)["ok"]


def test_validate_checks_whitespace_in_new_files(sandbox):
    _, _, _, run = sandbox
    task = start(sandbox)
    file = Path(task["worktree"]) / "test.tf"
    file.write_text("# trailing whitespace \n")
    assert "Git diff failed" in check(run, task["workflow_id"], "pass", "test.tf", ok=False)["error"]
    file.write_text("# clean\n")
    assert check(run, task["workflow_id"], "pass", "test.tf")["validation"]["checks"]
