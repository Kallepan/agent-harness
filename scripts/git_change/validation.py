"""Candidate staging and validation."""

from __future__ import annotations

import json
import subprocess

from .git import git, identity, output, require
from .records import save


def changed_paths(tree):
    return set(filter(None, git(tree, "diff", "--cached", "--name-only", "--no-renames", "-z", "--").split("\0")))


def safe_path(path):
    parts = path.split("/")
    require(all(p not in {"", ".", "..", ".git"} for p in parts) and
            not any(c in path for c in "\r\n\\") and not path.startswith("-"),
            "Expected literal repository-relative file paths")
    name = parts[-1].lower()
    require(not (name in {"kubeconfig", "talosconfig", "id_rsa", "id_ed25519", ".netrc"}
                 or name.endswith((".key", ".p12", ".pfx"))
                 or (name.endswith(".pem") and "certs" in parts[:-1])
                 or (name.startswith(".env") and name not in {".env.example", ".env.template"})
                 or {".secrets", ".ssh"} & set(parts)), "Sensitive file path is not allowed")


def matches_validation(tree, validation):
    require(output(tree, "write-tree") == validation["tree"]
            and not git(tree, "diff", "--name-only", "--ignore-submodules=none", "--"),
            "Validated contents changed; review and revalidate")


def validate(path, state, tree, head, args):
    require(head == state["start_sha"] and "commit_sha" not in state, "Workflow already has a commit")
    state.pop("validation", None)
    state.pop("pending_commit", None)
    save(path, state)
    paths = set(args.path)
    for file in paths:
        safe_path(file)
    require(changed_paths(tree) <= paths, "Index contains unrelated staged changes")
    git(tree, "--literal-pathspecs", "add", "--", *sorted(paths))
    changed = changed_paths(tree)
    require(changed and changed == paths, "Expected exactly the intended changed files; no empty commits")
    git(tree, "diff", "--cached", "--check", "--")
    require(not git(tree, "--literal-pathspecs", "grep", "--cached", "-I", "-l", "-E",
                    "-e", "-----BEGIN ([A-Z0-9]+ )*PRIVATE KEY-----", "--", *sorted(paths), ok=(0, 1)),
            "Potential private key in candidate files")
    validation = {"tree": output(tree, "write-tree"), "checks": []}
    for index, raw in enumerate(args.check, 1):
        command = json.loads(raw)
        require(isinstance(command, list) and command and all(
            isinstance(arg, str) and "\0" not in arg for arg in command
        ) and bool(command[0]), "Validation check must be a nonempty JSON argv array")
        # Capture no potentially secret build output. Rerun a failed check in the
        # worktree for diagnostics, with the same permissions as ordinary tests.
        result = subprocess.run(command, cwd=tree, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=600, check=False)
        require(result.returncode == 0, f"Validation check {index} failed (exit {result.returncode})")
        validation["checks"].append({"number": index, "exit_code": 0})
    matches_validation(tree, validation)
    require(identity(state)[3] == head, "Branch changed during validation")
    state["validation"] = validation
    save(path, state)


def require_validation(state):
    validation = state.get("validation")
    require(validation, "No successful validation")
    return validation
