#!/usr/bin/env python3
"""Use vendir to stage and validate OpenCode skills before installing them."""

from __future__ import annotations

import argparse
import fcntl
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import yaml

SKILLS = Path("agent/skills")
VENDOR = SKILLS / "vendor"
MANIFEST = "vendir.yml"
LOCK = "vendir.lock.yml"
LICENSES = "_licenses"
SKILL_ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def manifest_entries(config_file: Path) -> list[dict]:
    config = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    directories = config.get("directories") if isinstance(config, dict) else None
    if not isinstance(directories, list) or len(directories) != 1:
        raise ValueError(f"{config_file.name} must declare exactly {VENDOR}")
    directory = directories[0]
    if not isinstance(directory, dict) or directory.get("path") != VENDOR.as_posix():
        raise ValueError(f"{config_file.name} must declare exactly {VENDOR}")
    contents = directory.get("contents")
    if contents is None and config_file.name == LOCK:
        return []
    if not isinstance(contents, list) or any(
        not isinstance(entry, dict) or not isinstance(entry.get("path"), str)
        for entry in contents
    ):
        raise ValueError(f"{config_file.name} must declare a contents list with destination paths")
    return contents


def source_paths(manifest: Path) -> set[str]:
    paths: set[str] = set()
    for entry in manifest_entries(manifest):
        path = entry["path"]
        identifier = path.removeprefix(f"{LICENSES}/")
        if len(identifier) > 64 or not SKILL_ID.fullmatch(identifier) or path == "venv":
            raise ValueError(f"Invalid vendir destination: {path!r}")
        if path in paths:
            raise ValueError(f"Duplicate vendir destination: {path}")
        paths.add(path)

        git = entry.get("git")
        if not isinstance(git, dict) or not isinstance(git.get("url"), str) or not git["url"]:
            raise ValueError(f"{path}: expected a Git source URL")
        url = urlsplit(git["url"])
        if url.password is not None or (
            url.scheme in {"http", "https"} and (url.username or url.query or url.fragment)
        ):
            raise ValueError(f"{path}: use a Git URL without embedded credentials")
        if git.get("dangerousSkipTLSVerify"):
            raise ValueError(f"{path}: Git TLS verification must stay enabled")
    return paths


def validate_skills(output: Path, paths: set[str], local_skills: Path) -> None:
    for path in output.rglob("*"):
        if path.is_symlink():
            target = path.resolve(strict=True)
            if path.readlink().is_absolute() or not target.is_relative_to(output) or target.is_dir():
                raise ValueError(f"Unsupported skill symlink: {path.relative_to(output)}")

    local_ids = {path.stem for path in local_skills.glob("*.md")}
    local_ids.update(
        path.parent.name
        for path in local_skills.rglob("SKILL.md")
        if not path.is_relative_to(local_skills / VENDOR.name)
    )
    for path in sorted(paths):
        entry = output / path
        if path.startswith(f"{LICENSES}/"):
            if not entry.is_dir() or any(entry.rglob("SKILL.md")):
                raise ValueError(f"{path}: expected a directory containing only license material")
            continue
        if path in local_ids:
            raise ValueError(f"Imported skill ID conflicts with a bundled skill: {path}")
        skill = entry / "SKILL.md"
        if not skill.is_file():
            raise ValueError(f"{path}: missing SKILL.md at the root of the imported directory")
        lines = skill.read_text(encoding="utf-8-sig").splitlines()
        if not lines or lines[0] != "---" or "---" not in lines[1:]:
            raise ValueError(f"{path}/SKILL.md: expected YAML frontmatter")
        fields = yaml.safe_load("\n".join(lines[1:lines.index("---", 1)]))
        description = fields.get("description") if isinstance(fields, dict) else None
        if not isinstance(description, str) or not description.strip():
            raise ValueError(f"{path}/SKILL.md: expected a description in the frontmatter")
        if "name" in fields and not isinstance(fields["name"], str):
            raise ValueError(f"{path}/SKILL.md: name must be a string")


def install(root: Path, stage: Path, *, locked: bool) -> None:
    output = root / VENDOR
    staged_output = stage / VENDOR
    backup = stage / "previous"
    if output.is_symlink() or (output.exists() and not output.is_dir()):
        raise ValueError(f"{VENDOR} must be a directory")
    try:
        if output.exists():
            output.rename(backup)
        staged_output.rename(output)
        if not locked:
            (stage / LOCK).replace(root / LOCK)
    except BaseException:
        if not staged_output.exists():
            output.rename(staged_output)
        if backup.exists():
            backup.rename(output)
        raise


def sync(root: Path, *, locked: bool) -> None:
    with (root / ".skills-sync.lock").open("a") as process_lock:
        fcntl.flock(process_lock, fcntl.LOCK_EX)
        with tempfile.TemporaryDirectory(prefix=".skills-sync-", dir=root) as temporary:
            stage = Path(temporary)
            manifest = stage / MANIFEST
            shutil.copyfile(root / MANIFEST, manifest)
            paths = source_paths(manifest)
            if locked:
                shutil.copyfile(root / LOCK, stage / LOCK)
                if {entry["path"] for entry in manifest_entries(stage / LOCK)} != paths:
                    raise ValueError(f"{LOCK} does not match {MANIFEST}; run just sync-skills to update it")

            command = ["vendir", "sync", "--chdir", str(stage), "--lazy=false"]
            if locked:
                command.append("--locked")
            subprocess.run(command, cwd=root, check=True)
            output = stage / VENDOR
            validate_skills(output, paths, root / SKILLS)
            if (output / LICENSES).exists():
                (output / LICENSES).chmod(0o755)
            install(root, stage, locked=locked)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--locked", action="store_true", help="use revisions in vendir.lock.yml")
    args = parser.parse_args()
    try:
        sync(Path(__file__).resolve().parents[1], locked=args.locked)
    except (OSError, ValueError, RuntimeError, yaml.YAMLError, subprocess.CalledProcessError) as error:
        print(f"Skill sync failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
