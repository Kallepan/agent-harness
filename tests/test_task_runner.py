from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import start_agent as runner_module
import task_publisher as publisher
import task_worker as worker
from git_change.git import WorkflowError


def git(path, *args):
    return subprocess.check_output(
        ["git", "-C", str(path), "-c", "user.name=Task Test", "-c", "user.email=task@example.test", *args],
        stderr=subprocess.DEVNULL, text=True,
    ).strip()


@pytest.fixture
def candidate(tmp_path, monkeypatch):
    remote = tmp_path / "remote"
    remote.mkdir()
    git(remote, "init", "-b", "main")
    (remote / "note").write_text("Before\n")
    git(remote, "add", "note")
    git(remote, "commit", "-m", "chore: seed repository")
    base = git(remote, "rev-parse", "HEAD")
    git(remote, "branch", "seed")
    seed = tmp_path / "seed"
    git(remote, "bundle", "create", str(seed), "refs/heads/seed")

    checkout = tmp_path / "repo"
    monkeypatch.setattr(worker, "REPO", checkout)
    request = {"base": base, "branch": "fix/note", "seed": base64.b64encode(seed.read_bytes()).decode()}
    worker.seed(request)
    (checkout / "note").write_text("After\n")
    git(checkout, "add", "note")
    git(checkout, "commit", "-m", "fix: update note")
    head = worker.candidate(base, "fix/note")
    bundle = tmp_path / "bundle"
    git(checkout, "bundle", "create", str(bundle), "HEAD", "^" + base)
    request.update(sha=head, bundle=base64.b64encode(bundle.read_bytes()).decode())

    monkeypatch.setattr(publisher, "ROOT", tmp_path)
    monkeypatch.setattr(publisher, "BARE", tmp_path / "publisher.git")
    monkeypatch.setattr(publisher, "STATE", tmp_path / "publisher.json")
    publisher.git("init", "--bare", "--template=", str(publisher.BARE))
    publisher.bare("fetch", str(seed), "refs/heads/seed:refs/heads/seed")
    state = {
        "base": base, "base_branch": "main", "branch": "fix/note",
        "provider": "github", "host": "github.com", "project": "team/repo", "url": str(remote),
        "defaults": {"assignees": [], "reviewers": []},
    }
    return state, request, remote


def test_review_and_validate_the_same_bundle(candidate, tmp_path, monkeypatch):
    state, request, remote = candidate
    review = publisher.review(state, request)
    assert review["sha"] == request["sha"]
    assert review["paths"] == ["note"]
    assert "-Before\n+After" in review["diff"]
    assert git(remote, "rev-parse", "HEAD") == request["base"]
    with pytest.raises(WorkflowError, match="named candidate"):
        publisher.review(state, {**request, "sha": request["base"]})
    monkeypatch.setattr(worker, "REPO", tmp_path / "validation")
    result = worker.validate({
        **request, "checks": [[sys.executable, "-c", "assert open('note').read() == 'After\\n'"]],
    })
    assert result["ok"]


def test_publish_resumes_after_draft_failure(candidate, monkeypatch):
    state, request, remote = candidate
    publisher.review(state, request)
    monkeypatch.setenv("TASK_PUBLISH_TOKEN", "test-token")
    calls = []

    def api(_state, method, path, body=None):
        calls.append((method, path, body))
        if path == "/repos/team/repo":
            return {"full_name": "team/repo"}
        if method == "POST":
            raise WorkflowError("Draft request interrupted")
        if len([call for call in calls if call[0] == "POST"]) == 0:
            return []
        return [{
            "number": 17, "draft": True, "html_url": "https://github.com/team/repo/pull/17",
            "head": {"sha": request["sha"], "ref": "fix/note", "repo": {"full_name": "team/repo"}},
            "base": {"ref": "main", "repo": {"full_name": "team/repo"}},
        }]

    monkeypatch.setattr(publisher, "api", api)
    publish = {**request, "title": "Update note", "body": "Validated."}
    with pytest.raises(WorkflowError, match="interrupted"):
        publisher.publish(state, publish)
    assert git(remote, "rev-parse", "fix/note") == request["sha"]
    assert calls[-1][2]["draft"] is True
    reopened = json.loads(publisher.STATE.read_text())
    assert reopened["pushed_sha"] == request["sha"]
    assert publisher.publish(reopened, publish)["url"].endswith("/pull/17")
    assert sum(method == "POST" for method, *_ in calls) == 1


def test_create_only_lease_rejects_racing_fast_forward(candidate):
    state, request, remote = candidate
    publisher.review(state, request)
    git(remote, "branch", "fix/note")
    with pytest.raises(WorkflowError):
        publisher.bare("push", "--no-force", "--force-with-lease=refs/heads/fix/note:",
                       "--", str(remote), f"{request['sha']}:refs/heads/fix/note")
    assert git(remote, "rev-parse", "fix/note") == request["base"]


def test_runner_dispatches_and_requires_exact_validation(tmp_path, monkeypatch):
    monkeypatch.setattr(runner_module, "TASK_ROOT", tmp_path)
    runner = runner_module.Runner({"HARNESS_TASK_MODEL": "test", "OPENAI_API_KEY": "test"})
    sha, base = "1" * 40, "2" * 40
    operations = []

    def publisher_call(state, operation, request):
        operations.append(operation)
        if operation == "prepare":
            return {"base": base, "base_branch": "main", "seed": "seed"}
        if operation == "review":
            return {"sha": sha, "paths": ["note"], "diff": "diff"}
        assert state["validated_sha"] == sha
        assert request["sha"] == sha
        return {"sha": sha, "url": "https://github.com/example/pull/1"}

    def worker_call(_state, operation, request):
        operations.append(operation)
        if operation == "implement":
            assert request["base"] == base
            return {"sha": sha, "summary": "updated note", "bundle": "bundle"}
        assert request["sha"] == sha
        return {"ok": True, "checks": [{"exit": 0}]}

    monkeypatch.setattr(runner, "publisher", publisher_call)
    monkeypatch.setattr(runner, "worker", worker_call)

    def call(method, **args):
        return runner.call({"method": method, "args": args})

    try:
        with pytest.raises(runner_module.TaskError, match="repos.yaml"):
            call("start", repo="/tmp", branch="fix/note", brief="Edit note")
        with pytest.raises(runner_module.TaskError, match="Unexpected task arguments"):
            call("start", repo="catalog/git", branch="fix/note", brief="Edit note", mount="/")
        task = call("start", repo="catalog/git", branch="fix/note", brief="Edit note")["id"]
        assert call("status", id=task)["diff"] == "diff"
        with pytest.raises(runner_module.TaskError, match="Validate"):
            call("publish", id=task, sha=sha, title="Update note", body="")
        with pytest.raises(runner_module.TaskError, match="SHA"):
            call("validate", id=task, sha=base, checks=[["pytest"]])
        call("validate", id=task, sha=sha, checks=[["pytest"]])
        assert call("status", id=task)["validated_sha"] == sha
        call("publish", id=task, sha=sha, title="Update note", body="")
        assert call("status", id=task)["phase"] == "published"
        assert operations == ["prepare", "implement", "review", "validate", "publish"]
    finally:
        runner.pool.shutdown()


def test_mcp_catalog_is_usable_without_credentials():
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/task_control.py"), "mcp"],
        text=True, input=json.dumps(request) + "\n", capture_output=True, check=True,
        env={"PATH": os.environ["PATH"]},
    )
    names = {tool["name"] for tool in json.loads(result.stdout)["result"]["tools"]}
    assert names == {"start", "status", "revise", "validate", "publish", "cancel"}
