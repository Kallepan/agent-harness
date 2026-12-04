"""Commit and push safeguards for validated changes."""

from __future__ import annotations

import re
from pathlib import Path

from .git import (
    REF, clean, default_branch, git, identity, output,
    protection, refs, require, verify_remote,
)
from .records import save
from .validation import matches_validation, require_validation


def can_publish(state, repo, branch):
    remote = state["remote"]
    url = verify_remote(state, repo)
    default = default_branch(repo, remote, url)
    protection(branch, state["default_branch"], state["base_branch"])
    protection(branch, default, state["base_branch"])
    return url


def verify_commit(tree, head, state):
    start = state["start_sha"]
    require(output(tree, "rev-list", "--parents", "-n", "1", head) == f"{head} {start}"
            and output(tree, "rev-parse", f"{head}^{{tree}}") == state["validation"]["tree"]
            and output(tree, "show", "-s", "--format=%s", head) == state["pending_commit"],
            "Commit does not match the validated contents, parent or subject; not publishable")


def commit(path, state, repo, tree, branch, head, args):
    branch_ref = REF + branch
    remote = state["remote"]
    url = can_publish(state, repo, branch)
    require(refs(tree, remote, url, branch_ref).get(branch_ref) == state.get("remote_start_sha"),
            "Remote task branch changed since start; refusing to commit")
    require(head == state["start_sha"] and "commit_sha" not in state, "Workflow already has a commit or HEAD advanced")
    validation = require_validation(state)
    for marker in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "sequencer"):
        marker_path = output(tree, "rev-parse", "--path-format=absolute", "--git-path", marker)
        require(not Path(marker_path).exists(), "Git operation in progress; refusing to commit")
    matches_validation(tree, validation)
    prefix = branch.replace("feature/", "feat/", 1).split("/")[0]
    if state.get("existing_branch"):
        prefix = r"(?:feat|fix|chore)"
    require(re.fullmatch(rf"{prefix}(?:\([a-z0-9][a-z0-9./_-]*\))?!?: \S[^\r\n]*", args.message),
            "Expected a Conventional Commit subject matching the change type")
    state["pending_commit"] = args.message
    save(path, state)
    git(tree, "commit", "-m", args.message)
    commit = identity(state)[3]
    verify_commit(tree, commit, state)
    state["commit_sha"] = commit


def push(state, repo, tree, branch, head):
    branch_ref = REF + branch
    remote = state["remote"]
    url = can_publish(state, repo, branch)
    require(state.get("commit_sha") == head and clean(tree),
            "Push requires the recorded validated commit and a clean worktree")
    require_validation(state)
    before = refs(tree, remote, url, branch_ref).get(branch_ref)
    require(before in {state.get("remote_start_sha"), head},
            "Remote task branch has a different commit or was deleted; refusing to update it")
    # Override config that could add refs or activate force/mirror behavior.
    git(tree, "-c", f"remote.{remote}.mirror=false", "-c", "push.followTags=false",
        "-c", "push.recurseSubmodules=no", "-c", "push.pushOption=", "push", "--no-force",
        "--", remote, f"{head}:{branch_ref}",
        auth_url=url)
    require(refs(tree, remote, url, branch_ref).get(branch_ref) == head,
            "Unable to verify the pushed commit on the remote")
    require(identity(state)[3] == head, "Local branch changed during push")
    # A pinned object ID cannot be used with push --set-upstream. Configure
    # the same tracking tuple only after checking the pushed object.
    git(tree, "config", "--local", "--replace-all", f"branch.{branch}.remote", remote)
    git(tree, "config", "--local", "--replace-all", f"branch.{branch}.merge", branch_ref)
    require(output(tree, "config", "--get", f"branch.{branch}.remote") == remote
            and output(tree, "config", "--get", f"branch.{branch}.merge") == branch_ref,
            "Push landed but upstream tracking could not be verified")
    state["pushed_sha"] = head
