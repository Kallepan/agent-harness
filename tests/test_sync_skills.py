from __future__ import annotations

import runpy
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
script = runpy.run_path(str(REPO_ROOT / "scripts/sync_skills.py"))
sync = script["sync"]
vendor = script["VENDOR"]
lock = script["LOCK"]


def write_manifest(root: Path, entries: list[dict]) -> None:
    config = yaml.safe_load((REPO_ROOT / "vendir.yml").read_text())
    config["directories"][0]["contents"] = entries
    (root / "vendir.yml").write_text(yaml.safe_dump(config))


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
         "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
        cwd=root, text=True,
    ).strip()


def test_vendir_config_matches_the_read_only_skill_mount() -> None:
    paths = script["source_paths"](REPO_ROOT / "vendir.yml")
    assert paths == {entry["path"] for entry in script["manifest_entries"](REPO_ROOT / lock)}
    if paths:
        script["validate_skills"](REPO_ROOT / vendor, paths, REPO_ROOT / vendor.parent)

    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())
    assert f"./{vendor.parent}:/home/agent/.config/opencode/skills:ro" in (
        compose["services"]["opencode-sandbox"]["volumes"]
    )


@pytest.mark.parametrize("path", ["..", "../outside", "/tmp/escape", "_licenses/../outside"])
def test_manifest_rejects_destinations_outside_vendor(tmp_path: Path, path: str) -> None:
    write_manifest(tmp_path, [{"path": path, "git": {"url": "https://example.com/skills"}}])
    with pytest.raises(ValueError, match="Invalid vendir destination"):
        sync(tmp_path, locked=False)


def test_staged_symlink_cannot_escape_the_imports(tmp_path: Path) -> None:
    output = tmp_path / vendor
    skill = output / "review"
    skill.mkdir(parents=True)
    (tmp_path / "outside.md").touch()
    (skill / "reference.md").symlink_to("../../../../outside.md")
    with pytest.raises(ValueError, match="Unsupported skill symlink"):
        script["validate_skills"](output, {"review"}, output.parent)


def test_failed_lockfile_install_restores_the_original_skills(tmp_path: Path) -> None:
    stage = tmp_path / "stage"
    previous = tmp_path / vendor / "previous"
    imported = stage / vendor / "imported"
    previous.mkdir(parents=True)
    imported.mkdir(parents=True)
    (stage / lock).write_text("new lock")
    (tmp_path / lock).mkdir()  # A directory can't be replaced by the staged lockfile.

    with pytest.raises(OSError):
        script["install"](tmp_path, stage, locked=False)
    assert previous.is_dir()
    assert imported.is_dir()


@pytest.mark.skipif(shutil.which("vendir") is None, reason="vendir is not on PATH")
def test_sync_update_replay_validation_and_removal(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    git(source, "init", "--initial-branch=main")
    upstream = source / ".agents/skills/review"
    (upstream / "references").mkdir(parents=True)
    skill = upstream / "SKILL.md"
    skill.write_text("---\nname: Review\ndescription: Review changes\n---\nFirst version.\n")
    (upstream / "references/style.md").write_text("Style guidance.\n")
    (source / "LICENSE").write_text("Test license.\n")
    (source / "unrelated.md").write_text("Do not import.\n")
    git(source, "add", ".")
    git(source, "commit", "-m", "Add skill")
    first_sha = git(source, "rev-parse", "HEAD")

    checkout = tmp_path / "harness"
    checkout.mkdir()
    bundled = checkout / vendor.parent / "bundled" / "SKILL.md"
    bundled.parent.mkdir(parents=True)
    bundled.write_text("Bundled skill.\n")
    git_source = {"url": source.as_uri(), "ref": "origin/main"}
    entry = {
        "path": "team-review",
        "git": git_source,
        "newRootPath": ".agents/skills/review",
        "includePaths": [".agents/skills/review/**/*"],
    }
    notices = {"path": "_licenses/team", "git": git_source, "includePaths": ["LICENSE"]}
    write_manifest(checkout, [entry, notices])
    sync(checkout, locked=False)

    installed = checkout / vendor / "team-review"
    installed_skill = installed / "SKILL.md"
    previous_lock = (checkout / lock).read_text()
    assert first_sha in previous_lock
    assert installed_skill.read_text() == skill.read_text()
    assert (installed / "references/style.md").read_text() == "Style guidance.\n"
    assert (checkout / vendor / "_licenses/team/LICENSE").is_file()
    assert not list((checkout / vendor).rglob("unrelated.md"))

    skill.write_text(skill.read_text().replace("First version.", "Second version."))
    git(source, "commit", "-am", "Update skill")
    sync(checkout, locked=True)
    assert "First version." in installed_skill.read_text()
    assert (checkout / lock).read_text() == previous_lock
    sync(checkout, locked=False)
    assert "Second version." in installed_skill.read_text()
    previous_lock = (checkout / lock).read_text()

    write_manifest(checkout, [{**entry, "path": "bundled"}])
    with pytest.raises(ValueError, match="conflicts with a bundled skill"):
        sync(checkout, locked=False)
    assert "Second version." in installed_skill.read_text()
    assert (checkout / lock).read_text() == previous_lock

    skill.unlink()
    git(source, "add", ".")
    git(source, "commit", "-m", "Remove skill definition")
    write_manifest(checkout, [entry])
    with pytest.raises(ValueError, match="missing SKILL.md"):
        sync(checkout, locked=False)
    assert "Second version." in installed_skill.read_text()
    assert (checkout / lock).read_text() == previous_lock

    write_manifest(checkout, [])
    with pytest.raises(ValueError, match="does not match"):
        sync(checkout, locked=True)
    assert "Second version." in installed_skill.read_text()
    sync(checkout, locked=False)
    assert not list((checkout / vendor).iterdir())
    assert bundled.read_text() == "Bundled skill.\n"
