import json
from pathlib import Path

from typer.testing import CliRunner

from workset.cli import app
from workset.storage import find_config, read_config

from .conftest import git


def test_init_and_doctor(tmp_path, repository_factory, cli):
    repository_factory("service")
    config_path = tmp_path / "workset.yaml"
    result = cli(config_path, "init", "--repo", "service=service")
    assert result.exit_code == 0, result.output
    config = read_config(config_path)
    assert config.repos["service"].path == "service"
    result = cli(config_path, "doctor", "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["repos"][0]["ok"]
    refused = cli(config_path, "init", "--repo", "service=service")
    assert refused.exit_code == 1
    assert "overwrite" in refused.output


def test_init_dry_run_and_invalid_input(tmp_path, repository_factory, cli):
    repository_factory("service")
    config_path = tmp_path / "nested/workset.yaml"
    result = cli(config_path, "init", "--repo", "service=../service", "--dry-run")
    assert result.exit_code == 0, result.output
    assert not config_path.parent.exists()
    result = cli(config_path, "init", "--repo", "invalid")
    assert result.exit_code == 1
    assert not config_path.exists()


def test_end_to_end_start_status_open_path(workspace, cli):
    path, _, _ = workspace
    result = cli(
        path, "feature", "start", "CLI-1", "--title", "Example feature", "--repos", "core,cells"
    )
    assert result.exit_code == 0, result.output
    result = cli(path, "feature", "status", "CLI-1", "--json")
    assert result.exit_code == 0, result.output
    document = json.loads(result.stdout)
    assert document["id"] == "CLI-1"
    assert [row["state"] for row in document["repos"]] == ["ready", "ready"]
    result = cli(path, "feature", "open", "CLI-1", "--print-path")
    assert result.exit_code == 0, result.output
    assert Path(result.stdout.strip()).is_file()
    assert cli(path, "feature", "start", "CLI-1").exit_code == 0


def test_start_requires_title_and_repositories(workspace, cli):
    path, _, _ = workspace
    result = cli(path, "feature", "start", "CLI-1")
    assert result.exit_code == 1
    assert "--title" in result.output
    result = cli(path, "feature", "start", "CLI-1", "--title", "Example")
    assert result.exit_code == 1
    assert "--repos" in result.output
    result = cli(path, "feature", "start", "CLI-1", "--title", "Example", "--repos", "missing")
    assert result.exit_code == 1
    assert "Unknown repository" in result.output


def test_status_does_not_require_gh_or_fetch(workspace, cli, monkeypatch):
    path, _, _ = workspace
    assert (
        cli(path, "feature", "start", "CLI-1", "--title", "Example", "--repos", "core").exit_code
        == 0
    )

    def forbidden(*args, **kwargs):
        raise AssertionError("local status must not use gh")

    monkeypatch.setattr("workset.cli.remote_status", forbidden)
    result = cli(path, "feature", "status", "CLI-1")
    assert result.exit_code == 0, result.output
    assert "clean" in result.output
    assert "no fetch performed" in result.output


def test_status_reports_dirty_and_commits(workspace, cli):
    path, _, _ = workspace
    assert (
        cli(path, "feature", "start", "CLI-1", "--title", "Example", "--repos", "core").exit_code
        == 0
    )
    target = path.parent / ".workset/features/CLI-1/core"
    (target / "added.txt").write_text("hello")
    git(target, "add", ".")
    git(target, "commit", "-m", "Add file")
    (target / "dirty.txt").write_text("not committed")
    result = cli(path, "feature", "status", "CLI-1", "--json")
    assert result.exit_code == 0, result.output
    row = json.loads(result.stdout)["repos"][0]
    assert row["dirty"] is True
    assert row["commits_since_base"] == 1
    assert row["upstream"] is None


def test_bad_worktree_makes_status_nonzero(workspace, cli):
    path, _, sources = workspace
    assert (
        cli(path, "feature", "start", "CLI-1", "--title", "Example", "--repos", "core").exit_code
        == 0
    )
    target = path.parent / ".workset/features/CLI-1/core"
    git(sources["core"], "worktree", "remove", str(target))
    result = cli(path, "feature", "status", "CLI-1", "--json")
    assert result.exit_code == 1
    assert json.loads(result.stdout)["repos"][0]["state"] == "unknown"


def test_config_paths_anchor_to_file_not_cwd(workspace, cli, monkeypatch, tmp_path):
    path, _, _ = workspace
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    result = cli(path, "feature", "start", "CLI-1", "--title", "Example", "--repos", "core")
    assert result.exit_code == 0, result.output
    assert (path.parent / ".workset/features/CLI-1/core").is_dir()
    assert not (elsewhere / ".workset").exists()


def test_config_discovery_walks_ancestors(workspace):
    path, _, sources = workspace
    assert find_config(None, sources["core"]) == path


def test_doctor_github_uses_actual_read_not_auth_status(workspace, cli, monkeypatch):
    path, config, _ = workspace
    config.repos["core"].github = "example/core"
    config.repos["cells"].github = "example/cells"
    from workset.storage import atomic_write

    atomic_write(path, config.model_dump())
    endpoints = []

    def probe(endpoint):
        endpoints.append(endpoint)
        return [{"full_name": endpoint.removeprefix("repos/")}]

    monkeypatch.setattr("workset.cli.api_pages", probe)
    result = cli(path, "doctor", "--github", "--json")
    assert result.exit_code == 0, result.output
    assert endpoints == ["repos/example/core", "repos/example/cells"]


def test_unknown_yaml_fields_rejected(workspace, cli):
    path, _, _ = workspace
    path.write_text(path.read_text() + "typo: true\n")
    result = cli(path, "doctor")
    assert result.exit_code == 1
    assert "Invalid configuration" in result.output


def test_version():
    result = CliRunner().invoke(app, ["--version"])
    assert result.exit_code == 0
    assert "0.1.0" in result.output
