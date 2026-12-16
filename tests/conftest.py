import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from workset.cli import app
from workset.models import RepoConfig, WorkspaceConfig
from workset.storage import atomic_write


def git(path: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(path), *args], text=True, capture_output=True, check=True
    )
    return result.stdout.strip()


@pytest.fixture(autouse=True)
def isolated_git(tmp_path, monkeypatch):
    # Never use host credentials, Git config, commit signing or global hooks in tests.
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Workset Test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "test@example.invalid")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Workset Test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "test@example.invalid")
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")
    # GitHub tests mock execution; don't make real secrets available to any test subprocess.
    for key in ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN"):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def repository_factory(tmp_path):
    def create(name: str, base: str = "main") -> Path:
        remote = tmp_path / f"{name}.git"
        remote.mkdir()
        git(remote, "init", "--bare", f"--initial-branch={base}")
        source = tmp_path / name
        git(tmp_path, "clone", str(remote), str(source))
        (source / "README.md").write_text(f"# {name}\n")
        git(source, "add", "README.md")
        git(source, "commit", "-m", "Initial commit")
        git(source, "push", "-u", "origin", base)
        return source

    return create


@pytest.fixture
def workspace(tmp_path, repository_factory):
    sources = {alias: repository_factory(alias) for alias in ("core", "cells")}
    config = WorkspaceConfig(
        repos={alias: RepoConfig(path=alias, base="main") for alias in sources}
    )
    path = tmp_path / "workset.yaml"
    atomic_write(path, config.model_dump())
    return path, config, sources


@pytest.fixture
def cli():
    runner = CliRunner()

    def invoke(path: Path, *args: str):
        result = runner.invoke(app, ["--config", str(path), *args], color=True)
        assert "\x1b" not in result.output, "CLI output must not contain terminal escape sequences"
        return result

    return invoke
