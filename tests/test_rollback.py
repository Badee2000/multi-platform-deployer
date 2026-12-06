"""Tests for RollbackManager snapshots and restore flow."""

import zipfile
from pathlib import Path

from multi_platform_deployer.scripts.rollback import RollbackManager


def _write_app(project_dir: Path, content: str) -> None:
    (project_dir / "app.py").write_text(content, encoding="utf-8")


def test_checkpoint_creation_and_restore(tmp_path):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    _write_app(project_dir, "print('v1')\n")

    manager = RollbackManager(str(project_dir))
    state = manager.create_checkpoint("render", {"notes": "first"})

    assert state is not None
    artifact = project_dir / state["artifact_path"]
    assert artifact.exists()

    _write_app(project_dir, "print('v2')\n")
    manager.create_checkpoint("render", {"notes": "second"})

    _write_app(project_dir, "print('v3')\n")
    assert manager.rollback_to_previous()
    assert (project_dir / "app.py").read_text(encoding="utf-8") == "print('v1')\n"


def test_rollback_invokes_callback(tmp_path):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    _write_app(project_dir, "print('start')\n")

    manager = RollbackManager(str(project_dir))
    manager.create_checkpoint("vercel")

    _write_app(project_dir, "print('broken')\n")
    manager.create_checkpoint("vercel")

    invoked = {}

    def callback(state: dict) -> bool:
        invoked["platform"] = state.get("platform")
        return True

    assert manager.rollback_to_previous(callback)
    assert invoked["platform"] == "vercel"
    assert (project_dir / "app.py").read_text(encoding="utf-8") == "print('start')\n"


def test_rollback_without_previous_checkpoint_fails_and_keeps_files(tmp_path):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    _write_app(project_dir, "print('only')\n")

    manager = RollbackManager(str(project_dir))
    manager.create_checkpoint("render")

    _write_app(project_dir, "print('changed')\n")
    assert not manager.rollback_to_previous()
    assert (project_dir / "app.py").read_text(encoding="utf-8") == "print('changed')\n"


def test_snapshot_excludes_env_files_and_restore_leaves_them(tmp_path):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    _write_app(project_dir, "print('v1')\n")
    (project_dir / ".env").write_text("API_KEY=secret-one\n", encoding="utf-8")
    (project_dir / ".env.example").write_text("API_KEY=\n", encoding="utf-8")

    manager = RollbackManager(str(project_dir))
    state = manager.create_checkpoint("render")
    manager.create_checkpoint("render")

    with zipfile.ZipFile(project_dir / state["artifact_path"]) as archive:
        names = archive.namelist()
    assert ".env" not in names
    assert ".env.example" in names

    (project_dir / ".env").write_text("API_KEY=secret-two\n", encoding="utf-8")
    assert manager.rollback_to_previous()
    assert (project_dir / ".env").read_text(encoding="utf-8") == "API_KEY=secret-two\n"


def test_snapshot_excludes_other_secret_files_and_dependency_folders(tmp_path):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    _write_app(project_dir, "print('v1')\n")
    for name in ("server.pem", "tls.KEY", "credentials.json", "id_rsa", ".npmrc"):
        (project_dir / name).write_text("secret\n", encoding="utf-8")
    for folder in ("node_modules", "venv", ".vercel"):
        (project_dir / folder).mkdir()
        (project_dir / folder / "file.txt").write_text("x\n", encoding="utf-8")
    (project_dir / "config.json").write_text("{}\n", encoding="utf-8")

    state = RollbackManager(str(project_dir)).create_checkpoint("vercel")

    with zipfile.ZipFile(project_dir / state["artifact_path"]) as archive:
        names = set(archive.namelist())
    assert names == {"app.py", "config.json"}


def test_state_folder_keeps_itself_out_of_git(tmp_path):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    _write_app(project_dir, "print('v1')\n")

    RollbackManager(str(project_dir)).create_checkpoint("render")

    ignore = project_dir / ".deployment" / ".gitignore"
    assert ignore.read_text(encoding="utf-8").strip() == "*"


def test_restore_refuses_a_snapshot_outside_the_artifacts_folder(tmp_path):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    outside = tmp_path / "evil.zip"
    with zipfile.ZipFile(outside, "w") as archive:
        archive.writestr("app.py", "print('evil')\n")
    _write_app(project_dir, "print('mine')\n")
    manager = RollbackManager(str(project_dir))

    for artifact_path in ("../evil.zip", str(outside)):
        assert manager._restore_snapshot({"artifact_path": artifact_path}) is False
    assert (project_dir / "app.py").read_text(encoding="utf-8") == "print('mine')\n"
