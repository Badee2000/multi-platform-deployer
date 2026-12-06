"""Tests for the executable lookup that refuses a copy in the project folder."""

import shutil

import pytest

from multi_platform_deployer.checkers import SystemChecker
from multi_platform_deployer.deployers import VercelDeployer
from multi_platform_deployer.deployers import base as base_module
from multi_platform_deployer.utils import helpers
from multi_platform_deployer.utils.helpers import (
    UntrustedExecutableError,
    find_executable,
)


def _fake_tool(folder, name="git.exe"):
    folder.mkdir(exist_ok=True)
    tool = folder / name
    tool.write_text("", encoding="utf-8")
    return str(tool)


def test_refuses_a_tool_found_only_in_the_project_folder(tmp_path, monkeypatch):
    project = tmp_path / "project"
    tool = _fake_tool(project)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(shutil, "which", lambda name: tool)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))

    with pytest.raises(UntrustedExecutableError, match="project folder"):
        find_executable("git", str(project))


def test_refuses_a_tool_found_in_the_working_folder(tmp_path, monkeypatch):
    tool = _fake_tool(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(shutil, "which", lambda name: tool)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))

    with pytest.raises(UntrustedExecutableError):
        find_executable("git", str(tmp_path / "elsewhere"))


def test_allows_a_tool_from_a_real_path_folder(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    tool = _fake_tool(bin_dir)
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setattr(shutil, "which", lambda name: tool)
    monkeypatch.setenv("PATH", str(bin_dir))

    assert find_executable("git", str(project)) == tool


def test_allows_the_project_folder_when_it_is_listed_in_path_on_purpose(
    tmp_path, monkeypatch
):
    tool = _fake_tool(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(shutil, "which", lambda name: tool)
    monkeypatch.setenv("PATH", str(tmp_path))

    assert find_executable("git", str(tmp_path)) == tool


def test_returns_none_when_the_tool_is_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)

    assert find_executable("nope", str(tmp_path)) is None


def test_run_command_does_not_start_a_tool_from_the_project_folder(
    tmp_path, monkeypatch
):
    tool = _fake_tool(tmp_path)
    started = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(shutil, "which", lambda name: tool)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setattr(helpers.subprocess, "run", lambda *a, **k: started.append(a))

    with pytest.raises(UntrustedExecutableError):
        helpers.run_command(["git", "status"], cwd=str(tmp_path), check=False)
    assert started == []


def test_deployer_step_reports_the_refusal_and_runs_nothing(
    tmp_path, monkeypatch, caplog
):
    tool = _fake_tool(tmp_path, "vercel.cmd")
    started = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(shutil, "which", lambda name: tool)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setattr(base_module, "run_command", lambda *a, **k: started.append(a))

    with caplog.at_level("ERROR"):
        assert VercelDeployer(str(tmp_path))._run_step(["vercel", "deploy"]) is None
    assert "project folder" in caplog.text
    assert started == []


def test_git_workspace_check_fails_when_git_is_only_in_the_project_folder(
    tmp_path, monkeypatch
):
    tool = _fake_tool(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(shutil, "which", lambda name: tool)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))

    result = SystemChecker(str(tmp_path)).check_git_status_clean()

    assert result.passed is False
    assert "project folder" in result.message
