import pytest
from typer.main import get_command
from typer.testing import CliRunner

from workset.cli import app


def test_commands_are_organized_by_resource():
    root = get_command(app)
    assert set(root.commands) == {"init", "doctor", "repo", "feature", "skill"}
    assert set(root.commands["repo"].commands) == {"list", "add", "remove"}
    assert set(root.commands["feature"].commands) == {"start", "open", "status"}
    assert set(root.commands["skill"].commands) == {"install"}


@pytest.mark.parametrize(
    ("group", "commands"),
    [
        ("repo", ["list", "add", "remove"]),
        ("feature", ["start", "open", "status"]),
        ("skill", ["install"]),
    ],
)
def test_group_help_does_not_require_configuration(tmp_path, monkeypatch, group, commands):
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["--config", str(tmp_path / "missing.yaml"), group, "--help"])
    assert result.exit_code == 0, result.output
    for command in commands:
        assert command in result.output
    assert not (tmp_path / "missing.yaml").exists()
    assert not (tmp_path / ".agents").exists()


@pytest.mark.parametrize("group", ["repo", "feature", "skill"])
def test_bare_group_shows_help(tmp_path, monkeypatch, group):
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, [group])
    assert "Usage:" in result.output
    assert "Commands" in result.output


@pytest.mark.parametrize(
    "old_command",
    ["add-repo", "remove-repo", "list-repos", "install-skill", "start", "open", "status"],
)
def test_flat_commands_are_not_registered(tmp_path, monkeypatch, old_command):
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, [old_command])
    assert result.exit_code == 2, result.output
    assert "No such command" in result.output
    assert not (tmp_path / "workset.yaml").exists()
    assert not (tmp_path / ".workset").exists()
