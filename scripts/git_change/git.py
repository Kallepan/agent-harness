"""Git commands, repository identity, and branch policy."""

from __future__ import annotations

import fnmatch
import hashlib
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from sync_repos import DEFAULT_TOKEN_PATH, build_cmd_env, read_github_token, read_token


BLOCKED = ("main", "master", "release", "release/*", "release-*", "releases/*")
BRANCH = re.compile(r"(feat|fix|chore)/[a-z0-9]+(?:-[a-z0-9]+)*")
SHA = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
REF = "refs/heads/"
GIT_CONTEXT = {
    "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_PREFIX",
    "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE",
    "GIT_GRAFT_FILE", "GIT_SHALLOW_FILE", "GIT_QUARANTINE_PATH",
}


class WorkflowError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise WorkflowError(message)


def git(path, *args, ok=(0,), auth_url=None):
    env = {k: v for k, v in os.environ.items()
           if k not in GIT_CONTEXT | {"GITHUB_TOKEN", "GH_TOKEN", "GITLAB_TOKEN"}
           and not k.startswith(("GIT_TRACE", "GIT_CURL_VERBOSE"))}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1")
    options = []
    if auth_url and urlsplit(auth_url).scheme == "https":
        host = urlsplit(auth_url).netloc.lower()
        token, provider = "", "gitlab"
        if host == "github.com":
            token, provider = read_github_token(), "github"
        elif host == os.getenv("GITLAB_HOST", "").lower():
            try:
                token = read_token(DEFAULT_TOKEN_PATH)
            except FileNotFoundError:
                pass  # Existing Git credential helpers may provide authentication.
        if token:
            auth_env, _ = build_cmd_env(host, token, provider)
            env.update({k: v for k, v in auth_env.items() if k.startswith("GIT_CONFIG_")})
            options = ["-c", "http.followRedirects=false"]
    result = subprocess.run(
        ["git", "-C", str(path), *options, *args], env=env, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, errors="surrogateescape",
    )
    # Git/hook/remote output can contain credentials. Do not echo it in JSON.
    require(result.returncode in ok, f"Git {args[0]} failed (exit {result.returncode}); check Git credentials, hooks, and repository configuration")
    return result.stdout


def output(path, *args, **kwargs):
    return git(path, *args, **kwargs).rstrip("\n")


def top(path):
    require(Path(path).is_dir(), "Repository or worktree directory not found")
    return Path(output(path, "rev-parse", "--show-toplevel")).resolve()


def common(path):
    return Path(output(path, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()


def remote_url(repo, remote):
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", remote), "Invalid remote name")
    require(remote in output(repo, "remote").splitlines(), "Remote not configured")
    fetch = output(repo, "remote", "get-url", "--all", remote)
    push = output(repo, "remote", "get-url", "--push", "--all", remote)
    require(fetch and fetch == push and "\n" not in fetch, "Expected one identical fetch and push URL")
    require(not any(c in fetch for c in "\r\t") and not fetch.startswith("-"), "Invalid remote URL")
    parsed = urlsplit(fetch)
    if "://" in fetch:
        require(parsed.scheme in {"https", "http", "ssh", "file"}, "Unsupported Git transport")
        require(not parsed.password and not parsed.query and not parsed.fragment
                and (parsed.scheme == "ssh" or not parsed.username), "Remote URL must not embed credentials")
    else:
        require("::" not in fetch, "Unsupported Git transport")
    return fetch


def verify_remote(state, repo):
    url = remote_url(repo, state["remote"])
    require(hashlib.sha256(os.fsencode(url)).hexdigest() == state["remote_fingerprint"],
            "Remote destination changed since start")
    return url


def project_hint(url):
    parsed = urlsplit(url)
    if parsed.scheme in {"http", "https", "ssh"}:
        host, path = parsed.netloc.rsplit("@", 1)[-1], parsed.path
        if parsed.scheme == "ssh":
            host = parsed.hostname
    elif match := re.fullmatch(r"(?:[a-zA-Z0-9_-]+@)?([a-zA-Z0-9.-]+):/?(.+)", url):
        host, path = match.groups()
    else:
        return None
    path = path.strip("/").removesuffix(".git")
    if host and re.fullmatch(r"[\w.-]+(?:/[\w.-]+)+", path, re.ASCII) and not any(
        part in {".", ".."} for part in path.split("/")
    ):
        return {"host": host, "path": path}
    return None


def refs(repo, remote, url, *names):
    args = ["ls-remote", "--refs", "--", remote, *names]
    return {name: value for value, name in
            (line.split("\t", 1) for line in git(repo, *args, auth_url=url).splitlines())}


def default_branch(repo, remote, url):
    # HEAD has both a symbolic and an object line; keep the symbolic one.
    lines = git(repo, "ls-remote", "--symref", "--", remote, "HEAD", auth_url=url).splitlines()
    choices = [line.removeprefix("ref: " + REF).removesuffix("\tHEAD") for line in lines
               if line.startswith("ref: " + REF) and line.endswith("\tHEAD")]
    require(len(choices) == 1, "Cannot establish the remote default branch")
    return choices[0]


def valid_ref(repo, branch):
    require(branch and not branch.startswith("-"), "Invalid branch")
    git(repo, "check-ref-format", REF + branch)


def protection(branch, default, base):
    require(branch not in {default, base} and not any(
        fnmatch.fnmatchcase(branch, pattern) for pattern in BLOCKED
    ), "Task branch is protected or is the default/target branch")


def identity(state):
    repo, tree = Path(state["repository"]), Path(state["worktree"])
    branch = state["task_branch"]
    if state.get("existing_branch"):
        valid_ref(repo, branch)
    else:
        # Keep old feature/ workflow records resumable without renaming branches.
        require(BRANCH.fullmatch(branch.replace("feature/", "feat/", 1)), "Invalid workflow branch")
    require(top(tree) == tree and tree != repo
            and common(tree) == common(repo) == (repo / ".git").resolve(),
            "Worktree does not match workflow repository")
    entries = git(repo, "worktree", "list", "--porcelain", "-z").split("\0\0")
    require(any(entry.split("\0")[0] == f"worktree {tree}" and f"branch {REF + branch}" in entry.split("\0")
                for entry in entries), "Worktree is not registered on the task branch")
    require(output(tree, "symbolic-ref", "-q", "HEAD", ok=(0, 1)) == REF + branch,
            "HEAD is detached or not on the workflow branch")
    head = output(tree, "rev-parse", "--verify", "HEAD")
    require(SHA.fullmatch(head), "Invalid HEAD")
    return repo, tree, branch, head


def clean(tree, *, ignored=False):
    return not git(tree, "status", "--porcelain=v1", "-z", "--untracked-files=all",
                   "--ignore-submodules=none", *(["--ignored=matching"] if ignored else []))
