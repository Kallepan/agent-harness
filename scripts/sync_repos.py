#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = [
#   "pyyaml>=6.0",
# ]
# ///
"""Sync explicitly listed GitLab and GitHub repositories from repos.yaml.

Uses `glab repo clone` (GitLab) or `git clone` (GitHub) to clone repositories into
`/workspace/<namespace/repo>` (unless a `name:` override is provided), then runs
`git fetch --all --prune` on existing repositories. By default, also fast-forwards
local `main` from `origin/main` when safe. Authenticates via `GITLAB_TOKEN` / `GIT_CONFIG_*`
environment variables so tokens never leak into CLI args, logs, or `.git/config`.

GitHub entries require `provider: github` and an explicit `owner/repo` path on
github.com. Private repositories use GITHUB_TOKEN;
public repositories need no credentials.
"""

from __future__ import annotations

import argparse
import base64
import os
import re
import shutil
import subprocess
import sys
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
    provider: str = "gitlab"


@dataclass(frozen=True)
class RepoSpec:
    path: str
    rel_target: str
    branch: str | None = None
    provider: str = "gitlab"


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
    provider = entry.get("provider", "gitlab") if isinstance(entry, dict) else "gitlab"
    if provider not in ("gitlab", "github"):
        raise ValueError(f"Unsupported repository provider: {provider!r}")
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

    if any(ch in repo_path for ch in "*?[]"):
        raise ValueError(f"Wildcard repository paths are not supported; list each repository explicitly: {repo_path!r}")
    if provider == "github" and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+", repo_path):
        raise ValueError("GitHub entries require an explicit owner/repo path.")
    validate_rel_path(repo_path, "repository path")
    parsed = RawEntry(path=repo_path, name=name, branch=branch, provider=provider)
    if parsed.name is not None:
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
    host = normalize_host(raw_host) if isinstance(raw_host, str) and raw_host else ""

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

    entries = [parse_raw_entry(item) for item in raw_repos]
    if any(entry.provider == "gitlab" for entry in entries) and not host:
        raise ValueError("Missing or invalid 'gitlab_host' in repos.yaml (or GITLAB_HOST env)")
    return host, entries, excludes, sync_main


def read_github_token() -> str:
    """Public repositories need no token; ignore unset/placeholder credentials."""
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    return "" if token.startswith("REPLACE_WITH_") else token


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


def build_cmd_env(host: str, token: str, provider: str = "gitlab") -> tuple[dict[str, str], list[str]]:
    """Build subprocess env for `glab` and `git` without leaking tokens into CLI args or .git/config."""
    username = "x-access-token" if provider == "github" else "oauth2"
    basic_b64 = base64.b64encode(f"{username}:{token}".encode("utf-8")).decode("ascii")
    env = os.environ.copy()
    # Do not expose the other provider's credentials to this subprocess.
    for key in ("GITHUB_TOKEN", "GH_TOKEN", "GITLAB_TOKEN"):
        env.pop(key, None)
    if provider == "gitlab":
        env["GITLAB_HOST"] = host
        env["GITLAB_TOKEN"] = token
        env["GLAB_CHECK_UPDATE"] = "0"
        env["GLAB_NO_PROMPT"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    if not token:
        return env, []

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


def resolve_entries(
    entries: list[RawEntry],
    excludes: set[str],
) -> list[RepoSpec]:
    resolved: list[RepoSpec] = []
    seen_paths: set[tuple[str, str]] = set()

    for entry in entries:
        project_path = validate_rel_path(entry.path, "repository path")
        identity = (entry.provider, project_path.lower() if entry.provider == "github" else project_path)
        if (entry.provider == "gitlab" and project_path in excludes) or identity in seen_paths:
            continue
        seen_paths.add(identity)
        rel_target = validate_rel_path(entry.name, "target directory name") if entry.name else project_path
        resolved.append(RepoSpec(path=project_path, rel_target=rel_target, branch=entry.branch, provider=entry.provider))

    return resolved


def validate_targets(repos: list[RepoSpec], workspace: Path) -> None:
    root = workspace.resolve()
    targets: list[Path] = []
    for spec in repos:
        target = (root / spec.rel_target).resolve()
        if target == root or not target.is_relative_to(root):
            raise ValueError(f"Target escapes workspace: {spec.rel_target}")
        if any(target == other or target.is_relative_to(other) or other.is_relative_to(target) for other in targets):
            raise ValueError(f"Overlapping checkout target: {spec.rel_target}")
        targets.append(target)


def verify_origin(target: Path, remote_url: str, env: dict[str, str], secrets: list[str]) -> None:
    # Require the expected HTTPS transport, without embedded credentials or rewrites.
    urls = run_cmd(["git", "remote", "get-url", "--all", "origin"], env, secrets, cwd=target).stdout.splitlines()

    def normalized(url: str) -> str:
        cleaned = url.rstrip("/").removesuffix(".git")
        # GitHub owner/repository names are case insensitive. Preserve GitLab paths.
        return cleaned.casefold() if remote_url.startswith("https://github.com/") else cleaned

    if len(urls) != 1 or normalized(urls[0]) != normalized(remote_url):
        raise RuntimeError(f"origin does not match the configured HTTPS repository in {target}")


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
        clone_cmd = (
            ["git", "clone", "--", remote_url, str(target_dir)]
            if spec.provider == "github" else ["glab", "repo", "clone", remote_url, str(target_dir)]
        )
        if spec.branch:
            if spec.provider == "github":
                clone_cmd[2:2] = ["--branch", spec.branch]
            else:
                clone_cmd.extend(["--", "--branch", spec.branch])
        run_cmd(clone_cmd, env=env, secrets=secrets)
        message = f"cloned {spec.path} -> {target_dir}"
    else:
        if not (target_dir / ".git").exists():
            raise RuntimeError(f"Target directory exists but is not a git repository: {target_dir}")

        verify_origin(target_dir, remote_url, env, secrets)
        run_cmd(["git", "fetch", "--all", "--prune"], env=env, secrets=secrets, cwd=target_dir)
        message = f"fetched {spec.path} in {target_dir}"
    if sync_main:
        message += sync_main_branch(target_dir, env, secrets)
    return message


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Sync GitLab and GitHub repositories and safely update local main.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH, help="Path to repos.yaml")
    parser.add_argument("--token-file", type=Path, default=DEFAULT_TOKEN_PATH, help="Path to GitLab PAT file")
    parser.add_argument("--workspace", type=Path, default=DEFAULT_WORKSPACE_DIR, help="Workspace directory")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print configured repositories and targets without updating local repositories.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])

    try:
        host, entries, excludes, sync_main = load_config(args.config)
        contexts = {}
        for provider in {entry.provider for entry in entries}:
            if provider == "gitlab":
                if shutil.which("glab") is None:
                    raise RuntimeError("'glab' CLI not found on PATH. Ensure glab is installed in devbox.json.")
                contexts[provider] = build_cmd_env(host, read_token(args.token_file))
            else:
                contexts[provider] = build_cmd_env("github.com", read_github_token(), provider)
    except Exception as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1

    if not entries:
        print("[info] No repositories configured in repos.yaml.")
        return 0

    try:
        repos = resolve_entries(entries, excludes)
        validate_targets(repos, args.workspace)
    except ValueError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1

    if args.dry_run:
        for spec in repos:
            target_dir = args.workspace / spec.rel_target
            action = "fetch" if (target_dir / ".git").exists() else "clone"
            branch_info = f" (branch: {spec.branch})" if spec.branch else ""
            print(f"[dry-run] {action:5s} {spec.path}{branch_info} [{spec.provider}] -> {target_dir}")
        print(f"[dry-run] Resolved {len(repos)} repositories.")
        return 0

    args.workspace.mkdir(parents=True, exist_ok=True)
    if "gitlab" in contexts:
        ensure_glab_https(host, *contexts["gitlab"])
    failures = 0
    for spec in repos:
        env, secrets = contexts[spec.provider]
        repo_host = "github.com" if spec.provider == "github" else host
        try:
            message = sync_repo(spec, repo_host, args.workspace, env, secrets, sync_main=sync_main)
            print(f"[ok] [{spec.provider}] {message}")
        except Exception as exc:
            failures += 1
            print(f"[error] {spec.path}: {redact(str(exc), secrets)}", file=sys.stderr)

    total = len(repos)
    succeeded = total - failures
    print(f"[done] Synced {succeeded}/{total} repositories.")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
