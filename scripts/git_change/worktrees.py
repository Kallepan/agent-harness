"""Worktree creation and safe removal."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from uuid import uuid4

from .git import (
    BRANCH, REF, clean, common, default_branch, git, identity, output,
    project_hint, protection, refs, remote_url, require, top, valid_ref, verify_remote,
)
from .records import locked, save


def outside_worktrees(repo, root):
    registered = git(repo, "worktree", "list", "--porcelain", "-z").split("\0")
    require(not any(root.is_relative_to(Path(line[9:]).resolve())
                    for line in registered if line.startswith("worktree ")),
            "Worktree root must be outside existing checkouts")


def outside_checkout(path):
    existing = next(p for p in (path, *path.parents) if p.is_dir())
    require(output(existing, "rev-parse", "--is-inside-work-tree", ok=(0, 128)) != "true",
            "Worktree root must not be inside any Git checkout")


def start(root, records, args):
    repo = top(Path(args.repo).resolve())
    require(repo == Path(args.repo).resolve(), "Supply the repository root")
    common_dir = common(repo)
    require(common_dir == (repo / ".git").resolve(), "Start from the original checkout")
    branch = args.branch
    require(len(branch) <= 80 and BRANCH.fullmatch(branch),
            "Expected a feat/, fix/, or chore/ kebab-case branch (max 80 characters)")
    valid_ref(repo, branch)
    key = hashlib.sha256(os.fsencode(common_dir)).hexdigest()[:20]
    workflow_id = uuid4().hex
    path = records / f"{workflow_id}.json"
    worktree = root / "trees" / key / branch
    with locked(records / f"start-{key}.lock"):
        require(not os.path.lexists(worktree) and worktree.resolve() == worktree,
                "Worktree path already exists or traverses a symlink")
        outside_worktrees(repo, worktree)
        remote = args.remote
        url = remote_url(repo, remote)
        default = default_branch(repo, remote, url)
        base = args.base or default
        valid_ref(repo, base)
        protection(branch, default, base)
        local = output(repo, "for-each-ref", "--format=%(refname)", "refs/heads").splitlines()
        require(not any(ref == REF + branch or ref.startswith(REF + branch + "/")
                        or (REF + branch).startswith(ref + "/") for ref in local),
                "Local task branch collision")
        namespace = REF + branch.split("/")[0]
        remote_refs = refs(repo, remote, url, namespace, REF + branch, REF + branch + "/*", REF + base)
        require(not any(name in {namespace, REF + branch} or name.startswith(REF + branch + "/")
                        for name in remote_refs), "Remote task branch collision")
        require(REF + base in remote_refs, "Remote base branch not found")
        temp_ref = f"refs/git-workflow/{workflow_id}"
        git(repo, "fetch", "--no-tags", "--no-prune", "--no-prune-tags", "--no-recurse-submodules", "--no-auto-maintenance",
            "--no-write-fetch-head", "--refmap=", "--", remote, f"{REF + base}:{temp_ref}", auth_url=url)
        try:
            base_sha = output(repo, "rev-parse", "--verify", f"{temp_ref}^{{commit}}")
            state = {
                "workflow_id": workflow_id, "repository": str(repo), "remote": remote,
                "base_branch": base, "default_branch": default, "task_branch": branch,
                "worktree": str(worktree), "base_sha": base_sha, "phase": "starting",
                "project_hint": project_hint(url),
                "remote_fingerprint": hashlib.sha256(os.fsencode(url)).hexdigest(),
            }
            save(path, state)
            worktree.parent.mkdir(parents=True, exist_ok=True)
            git(repo, "worktree", "add", "--no-track", "-b", branch, str(worktree), base_sha)
            state["phase"] = "active"
            save(path, state)
            return state
        finally:
            git(repo, "update-ref", "-d", temp_ref)


def cleanup(repo, tree, head, state):
    remote = state["remote"]
    branch_ref = REF + state["task_branch"]
    require(clean(tree, ignored=True), "Refusing to remove a worktree with local files or changes")
    url = verify_remote(state, repo)
    require(head == state["base_sha"] or refs(tree, remote, url, branch_ref).get(branch_ref) == head,
            "Refusing to remove a worktree with unpushed commits")
    git(repo, "worktree", "remove", "--", str(tree))
    state["phase"] = "cleaned"


def verify_location(state):
    """Verify the caller's implicit working directory; do not write or contact a remote."""
    require(state["phase"] != "cleaned", "Workflow worktree was removed")
    require(Path.cwd().resolve() == Path(state["worktree"]),
            "Current directory is not the workflow worktree root")
    _, tree, branch, head = identity(state)
    return {"workflow_id": state["workflow_id"], "worktree": str(tree),
            "task_branch": branch, "head_sha": head}
