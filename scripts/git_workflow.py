#!/usr/bin/env python3
"""Guarded local Git operations for the coordinator's git-workflow skill."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
from pathlib import Path

from git_change.git import REF, WorkflowError, clean, common, identity, refs, require, top, verify_remote
from git_change.publish import commit, push, verify_commit
from git_change.records import locked, save
from git_change.validation import validate
from git_change.worktrees import cleanup, outside_checkout, outside_worktrees, start, verify_location


def task(args, path, state):
    if args.operation == "status" and state["phase"] == "cleaned":
        return state
    repo, tree, branch, head = identity(state)
    remote = state["remote"]
    branch_ref = REF + branch
    if state["phase"] == "starting":
        require(head == state["start_sha"], "Interrupted start requires manual inspection")
        state["phase"] = "active"
        save(path, state)
    if "pending_commit" in state and "commit_sha" not in state and head != state["start_sha"]:
        verify_commit(tree, head, state)
        state["commit_sha"] = head
        save(path, state)
    if args.operation == "status":
        state.update(head_sha=head, dirty=not clean(tree))
        if args.remote_check:
            url = verify_remote(state, repo)
            remote_refs = refs(tree, remote, url, branch_ref, REF + state["base_branch"])
            state.update(remote_sha=remote_refs.get(branch_ref),
                         target_exists=REF + state["base_branch"] in remote_refs)
        return state
    if args.operation == "cleanup":
        cleanup(repo, tree, head, state)
    elif args.operation == "validate":
        validate(path, state, tree, head, args)
    elif args.operation == "commit":
        commit(path, state, repo, tree, branch, head, args)
    elif args.operation == "push":
        push(state, repo, tree, branch, head)
    save(path, state)
    return state


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise WorkflowError("Invalid arguments; see --help")


def main():
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--root", default=os.getenv("HARNESS_GIT_WORKTREE_ROOT", "/workspace/.git-workflows"))
    commands = parser.add_subparsers(dest="operation", required=True, parser_class=Parser)
    cmd = commands.add_parser("start", allow_abbrev=False)
    cmd.add_argument("--repo", required=True)
    cmd.add_argument("--branch", required=True)
    cmd.add_argument("--existing-branch", action="store_true",
                     help="Continue the named local or remote task branch")
    cmd.add_argument("--remote", default=os.getenv("HARNESS_GIT_REMOTE", "origin"))
    cmd.add_argument("--base")
    commands.add_parser("list")
    for operation in ("status", "validate", "commit", "push", "cleanup"):
        cmd = commands.add_parser(operation, allow_abbrev=False)
        cmd.add_argument("id")
        if operation == "status":
            mode = cmd.add_mutually_exclusive_group()
            mode.add_argument("--remote-check", action="store_true")
            mode.add_argument("--verify-location", action="store_true")
        if operation == "commit":
            cmd.add_argument("--message", required=True)
        if operation == "validate":
            cmd.add_argument("--path", action="append", required=True)
            cmd.add_argument("--check", action="append", required=True)
    args = parser.parse_args()
    root = Path(args.root).expanduser().resolve()
    records = root / "records"
    if args.operation == "start":
        repo = top(Path(args.repo).resolve())
        require(not root.is_relative_to(repo) and not root.is_relative_to(common(repo)),
                "Worktree root must be outside the original checkout and Git directory")
        outside_worktrees(repo, root)
        outside_checkout(root)
        require(not records.is_symlink(), "Workflow records directory must not be a symlink")
        records.mkdir(parents=True, exist_ok=True, mode=0o700)
        return start(root, records, args)
    if args.operation == "list":
        return {"workflows": [json.loads(path.read_text()) for path in sorted(records.glob("*.json"))]}
    require(re.fullmatch(r"[0-9a-f]{32}", args.id), "Invalid workflow identifier")
    path = records / f"{args.id}.json"
    require(path.is_file(), "Workflow not found")
    if args.operation == "status" and args.verify_location:
        # This check is intentionally read-only, unlike status recovery.
        return verify_location(read_record(path, args.id))
    with locked(records / f"{args.id}.lock"):
        return task(args, path, read_record(path, args.id))


def read_record(path, workflow_id):
    state = json.loads(path.read_text())
    require(state["workflow_id"] == workflow_id, "Workflow record identity mismatch")
    state.setdefault("start_sha", state["base_sha"])
    return state


if __name__ == "__main__":
    try:
        print(json.dumps({"ok": True, **main()}))
    except WorkflowError as error:
        print(json.dumps({"ok": False, "error": str(error)}))
        raise SystemExit(1)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(json.dumps({"ok": False, "error": f"Workflow could not complete ({type(error).__name__})"}))
        raise SystemExit(1)
