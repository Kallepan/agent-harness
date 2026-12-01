#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = [
#   "pyyaml>=6.0",
# ]
# ///
"""Sync GitLab repositories defined in repos.yaml into /workspace using `glab`.

Supports literal project paths as well as GitLab group wildcards:
  - `<group>/*`  -> direct non-archived projects (`include_subgroups=false`)
  - `<group>/**` -> recursive non-archived projects (`include_subgroups=true`)

Uses `glab api --paginate` for group expansion and `glab repo clone` to clone
missing repositories into `/workspace/<path_with_namespace>` (unless an explicit
`name:` override is provided on a literal entry), then runs `git fetch --all --prune`
 on existing repositories. By default, also fast-forwards local `main` from
 `origin/main` when safe. Authenticates via `GITLAB_TOKEN` / `GIT_CONFIG_*`
environment variables so tokens never leak into CLI args, logs, or `.git/config`.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import subprocess
import sys
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_CONFIG_PATH = Path(os.environ.get("HARNESS_REPOS_FILE", "/home/agent/repos.yaml"))
DEFAULT_TOKEN_PATH = Path(os.environ.get("GITLAB_PAT_FILE", "/home/agent/.secrets/gitlab-pat"))
DEFAULT_WORKSPACE_DIR = Path(os.environ.get("HARNESS_WORKSPACE_DIR", "/workspace"))


@dataclass(frozen=True)
class RawEntry:
    path: str
    name: str | None = None
    branch: str | None = None

    @property
    def is_recursive_wildcard(self) -> bool:
        return self.path.endswith("/**")

    @property
    def is_direct_wildcard(self) -> bool:
        return self.path.endswith("/*") and not self.is_recursive_wildcard

    @property
    def is_wildcard(self) -> bool:
        return self.is_direct_wildcard or self.is_recursive_wildcard

    @property
    def group_path(self) -> str:
        if self.is_recursive_wildcard:
            return self.path[:-3].strip("/")
        if self.is_direct_wildcard:
            return self.path[:-2].strip("/")
        raise ValueError(f"Not a wildcard entry: {self.path!r}")


@dataclass(frozen=True)
class RepoSpec:
    path: str
    rel_target: str
    branch: str | None = None


def normalize_host(raw_host: str) -> str:
    host = raw_host.strip().removeprefix("https://").removeprefix("http://").rstrip("/")
    if not host or "/" in host or any(ch.isspace() for ch in host):
        raise ValueError(f"Invalid gitlab_host value: {raw_host!r}")
    return host


def validate_rel_path(value: str, label: str) -> str:
    cleaned = value.strip().strip("/")
    parts = Path(cleaned).parts
    if not cleaned or not parts or cleaned.startswith("/") or "\\" in cleaned or any(p in {".", ".."} for p in parts):
        raise ValueError(f"Invalid {label}: {value!r}")
    return cleaned


def parse_raw_entry(entry: Any) -> RawEntry:
    if isinstance(entry, str):
        repo_path = entry.strip().strip("/")
        name = None
        branch = None
    elif isinstance(entry, dict):
        raw_path = entry.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise ValueError(f"Repo entry is missing a valid 'path': {entry!r}")
        repo_path = raw_path.strip().strip("/")
        raw_name = entry.get("name")
        name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else None
        raw_branch = entry.get("branch")
        branch = raw_branch.strip() if isinstance(raw_branch, str) and raw_branch.strip() else None
    else:
        raise ValueError(f"Unsupported repo entry type: {type(entry).__name__}")

    if not repo_path or ".." in Path(repo_path).parts:
        raise ValueError(f"Invalid repository path: {repo_path!r}")

    parsed = RawEntry(path=repo_path, name=name, branch=branch)
    if parsed.is_wildcard:
        if parsed.name is not None:
            raise ValueError(f"Wildcard entry {repo_path!r} cannot set a 'name' override.")
        if not parsed.group_path:
            raise ValueError(f"Wildcard entry {repo_path!r} is missing a group path.")
    elif parsed.name is not None:
        validate_rel_path(parsed.name, "target directory name")

    return parsed


def load_config(config_path: Path) -> tuple[str, list[RawEntry], set[str], bool]:
    import yaml

    if not config_path.is_file():
        raise FileNotFoundError(f"Config file not found: {config_path}")

    with config_path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)

    if not isinstance(data, dict):
        raise ValueError(f"Expected YAML mapping in {config_path}")

    env_host = os.environ.get("GITLAB_HOST", "").strip()
    raw_host = data.get("gitlab_host") or env_host
    if not isinstance(raw_host, str):
        raise ValueError("Missing or invalid 'gitlab_host' in repos.yaml (or GITLAB_HOST env)")
    host = normalize_host(raw_host)

    sync_main = data.get("sync_main", True)
    if not isinstance(sync_main, bool):
        raise ValueError("'sync_main' must be a boolean in repos.yaml")

    raw_exclude = data.get("exclude") or []
    if not isinstance(raw_exclude, list) or not all(isinstance(x, str) for x in raw_exclude):
        raise ValueError("'exclude' must be a list of project paths in repos.yaml")
    excludes = {item.strip().strip("/") for item in raw_exclude if item.strip()}

    raw_repos = data.get("repos")
    if raw_repos is None:
        return host, [], excludes, sync_main
    if not isinstance(raw_repos, list):
        raise ValueError("'repos' must be a list in repos.yaml")

    return host, [parse_raw_entry(item) for item in raw_repos], excludes, sync_main


def read_token(token_path: Path) -> str:
    env_token = os.environ.get("GITLAB_TOKEN", "").strip()
    if env_token and not env_token.startswith("REPLACE_WITH_"):
        return env_token

    if not token_path.is_file():
        raise FileNotFoundError(
            f"GITLAB_TOKEN is not set and GitLab PAT file was not found at {token_path}. "
            "Set GITLAB_TOKEN in .env or populate ~/.agent-sandbox/secrets/gitlab-pat on the host."
        )
    token = token_path.read_text(encoding="utf-8").strip()
    if not token or token.startswith("REPLACE_WITH_"):
        raise ValueError(
            f"GITLAB_TOKEN is unset and {token_path} is empty or still contains a placeholder."
        )
    return token


def build_cmd_env(host: str, token: str) -> tuple[dict[str, str], list[str]]:
    """Build subprocess env for `glab` and `git` without leaking tokens into CLI args or .git/config."""
    basic_b64 = base64.b64encode(f"oauth2:{token}".encode("utf-8")).decode("ascii")
    env = os.environ.copy()
    env["GITLAB_HOST"] = host
    env["GITLAB_TOKEN"] = token
    env["GLAB_CHECK_UPDATE"] = "0"
    env["GLAB_NO_PROMPT"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"

    base_count = int(env.get("GIT_CONFIG_COUNT", "0"))
    env["GIT_CONFIG_COUNT"] = str(base_count + 1)
    env[f"GIT_CONFIG_KEY_{base_count}"] = f"http.https://{host}/.extraHeader"
    env[f"GIT_CONFIG_VALUE_{base_count}"] = f"Authorization: Basic {basic_b64}"

    return env, [token, basic_b64]


def redact(text: str, secrets: list[str]) -> str:
    sanitized = text
    for secret in secrets:
        if secret:
            sanitized = sanitized.replace(secret, "***REDACTED***")
    return sanitized


def run_cmd(
    cmd: list[str],
    env: dict[str, str],
    secrets: list[str],
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        stderr = redact(result.stderr.strip(), secrets)
        stdout = redact(result.stdout.strip(), secrets)
        details = stderr or stdout or f"{cmd[0]} exited with code {result.returncode}"
        raise RuntimeError(details)
    return result


def parse_paginated_json_arrays(raw: str) -> list[dict[str, Any]]:
    """Parse one or more concatenated JSON arrays returned by `glab api --paginate`."""
    decoder = json.JSONDecoder()
    items: list[dict[str, Any]] = []
    idx = 0
    length = len(raw)
    while idx < length:
        while idx < length and raw[idx].isspace():
            idx += 1
        if idx >= length:
            break
        obj, idx = decoder.raw_decode(raw, idx)
        if isinstance(obj, list):
            items.extend(x for x in obj if isinstance(x, dict))
        elif isinstance(obj, dict):
            items.append(obj)
    return items


def fetch_group_projects(
    group_path: str,
    include_subgroups: bool,
    env: dict[str, str],
    secrets: list[str],
) -> list[str]:
    encoded_group = urllib.parse.quote(group_path, safe="")
    query = urllib.parse.urlencode(
        {
            "archived": "false",
            "include_subgroups": "true" if include_subgroups else "false",
            "per_page": "100",
        }
    )
    endpoint = f"groups/{encoded_group}/projects?{query}"
    result = run_cmd(["glab", "api", "--paginate", endpoint], env=env, secrets=secrets)
    payload = parse_paginated_json_arrays(result.stdout)

    projects: list[str] = []
    for item in payload:
        if item.get("empty_repo") is True:
            continue
        path_with_ns = item.get("path_with_namespace")
        if isinstance(path_with_ns, str) and path_with_ns.strip():
            projects.append(path_with_ns.strip().strip("/"))

    return projects


def resolve_entries(
    entries: list[RawEntry],
    excludes: set[str],
    env: dict[str, str],
    secrets: list[str],
) -> tuple[list[RepoSpec], list[str]]:
    resolved: list[RepoSpec] = []
    seen_paths: set[str] = set()
    errors: list[str] = []

    for entry in entries:
        if entry.is_wildcard:
            try:
                project_paths = fetch_group_projects(
                    group_path=entry.group_path,
                    include_subgroups=entry.is_recursive_wildcard,
                    env=env,
                    secrets=secrets,
                )
            except Exception as exc:
                errors.append(f"{entry.path}: {redact(str(exc), secrets)}")
                continue

            for project_path in sorted(project_paths):
                if project_path in excludes or project_path in seen_paths:
                    continue
                seen_paths.add(project_path)
                rel_target = validate_rel_path(project_path, "project path")
                resolved.append(RepoSpec(path=project_path, rel_target=rel_target, branch=entry.branch))
        else:
            project_path = validate_rel_path(entry.path, "repository path")
            if project_path in excludes or project_path in seen_paths:
                continue
            seen_paths.add(project_path)
            rel_target = validate_rel_path(entry.name, "target directory name") if entry.name else project_path
            resolved.append(RepoSpec(path=project_path, rel_target=rel_target, branch=entry.branch))

    return resolved, errors


def ensure_glab_https(host: str, env: dict[str, str], secrets: list[str]) -> None:
    """Configure glab to use HTTPS instead of SSH for git operations."""
    run_cmd(["glab", "config", "set", "-g", "git_protocol", "https"], env=env, secrets=secrets)
    run_cmd(["glab", "config", "set", "--host", host, "git_protocol", "https"], env=env, secrets=secrets)


def sync_main_branch(target_dir: Path, env: dict[str, str], secrets: list[str]) -> str:
    def git(*args: str) -> str:
        return run_cmd(["git", *args], env=env, secrets=secrets, cwd=target_dir).stdout.strip()

    local_main = "refs/heads/main"
    remote_main = "refs/remotes/origin/main"
    refs = git("for-each-ref", "--format=%(refname)", local_main, remote_main).splitlines()
    if remote_main not in refs:
        return ""
    if local_main not in refs:
        git("branch", "--track", "main", "origin/main")
        return "; created local main tracking origin/main"

    ahead, behind = map(int, git("rev-list", "--left-right", "--count", f"{local_main}...{remote_main}").split())
    if not behind:
        return ""
    if ahead:
        return "; skipped main (diverged from origin/main)"

    if git("branch", "--show-current") == "main":
        if git("status", "--porcelain", "--untracked-files=normal"):
            return "; skipped main (working tree is not clean)"
        git("merge", "--ff-only", remote_main)
    else:
        if git("branch", "--list", "--format=%(worktreepath)", "main"):
            return "; skipped main (checked out in another worktree)"
        # Fetch from the local repository so Git enforces fast-forward and
        # worktree safety without contacting the remote again.
        git("fetch", "--no-tags", "--no-prune", "--no-write-fetch-head", ".", f"{remote_main}:{local_main}")
    return "; fast-forwarded main"


def sync_repo(
    spec: RepoSpec, host: str, workspace: Path, env: dict[str, str], secrets: list[str], *, sync_main: bool = True
) -> str:
    target_dir = workspace / spec.rel_target
    remote_url = f"https://{host}/{spec.path}.git"

    if not target_dir.exists():
        target_dir.parent.mkdir(parents=True, exist_ok=True)
        clone_cmd = ["glab", "repo", "clone", remote_url, str(target_dir)]
        if spec.branch:
            clone_cmd.extend(["--", "--branch", spec.branch])
        run_cmd(clone_cmd, env=env, secrets=secrets)
        message = f"cloned {spec.path} -> {target_dir}"
    else:
        if not (target_dir / ".git").exists():
            raise RuntimeError(f"Target directory exists but is not a git repository: {target_dir}")

        run_cmd(["git", "fetch", "--all", "--prune"], env=env, secrets=secrets, cwd=target_dir)
        message = f"fetched {spec.path} in {target_dir}"
    if sync_main:
        message += sync_main_branch(target_dir, env, secrets)
    return message


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Clone or fetch GitLab repositories and safely update local main.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH, help="Path to repos.yaml")
    parser.add_argument("--token-file", type=Path, default=DEFAULT_TOKEN_PATH, help="Path to GitLab PAT file")
    parser.add_argument("--workspace", type=Path, default=DEFAULT_WORKSPACE_DIR, help="Workspace directory")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Resolve repositories (including wildcard groups) and print targets without updating local repositories.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])

    if shutil.which("glab") is None:
        print("[error] 'glab' CLI not found on PATH. Ensure glab is installed in devbox.json.", file=sys.stderr)
        return 1

    try:
        host, entries, excludes, sync_main = load_config(args.config)
        token = read_token(args.token_file)
    except Exception as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1

    if not entries:
        print("[info] No repositories configured in repos.yaml.")
        return 0

    env, secrets = build_cmd_env(host, token)
    repos, resolution_errors = resolve_entries(entries, excludes, env, secrets)
    for err in resolution_errors:
        print(f"[error] {err}", file=sys.stderr)

    if args.dry_run:
        for spec in repos:
            target_dir = args.workspace / spec.rel_target
            action = "fetch" if (target_dir / ".git").exists() else "clone"
            branch_info = f" (branch: {spec.branch})" if spec.branch else ""
            print(f"[dry-run] {action:5s} {spec.path}{branch_info} -> {target_dir}")
        print(f"[dry-run] Resolved {len(repos)} repositories ({len(resolution_errors)} group resolution errors).")
        return 1 if resolution_errors else 0

    args.workspace.mkdir(parents=True, exist_ok=True)
    ensure_glab_https(host, env, secrets)
    failures = len(resolution_errors)
    for spec in repos:
        try:
            message = sync_repo(spec, host, args.workspace, env, secrets, sync_main=sync_main)
            print(f"[ok] {message}")
        except Exception as exc:
            failures += 1
            print(f"[error] {spec.path}: {redact(str(exc), secrets)}", file=sys.stderr)

    total = len(repos)
    succeeded = total - (failures - len(resolution_errors))
    print(f"[done] Synced {succeeded}/{total} repositories.")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
