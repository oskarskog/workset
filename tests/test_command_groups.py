import pytest
from typer.main import get_command
from typer.testing import CliRunner

from workset.cli import app


def command_paths(command, prefix=()):
    yield prefix
    for name, child in getattr(command, "commands", {}).items():
        yield from command_paths(child, (*prefix, name))


@pytest.mark.parametrize("force_color", [False, True], ids=["normal", "forced-color"])
@pytest.mark.parametrize(
    "path", list(command_paths(get_command(app))), ids=lambda path: " ".join(path) or "root"
)
def test_short_help_matches_long_help_at_every_level(tmp_path, monkeypatch, path, force_color):
    monkeypatch.chdir(tmp_path)
    # Help must stay plain even when a caller/CI requests colored terminal output.
    if force_color:
        monkeypatch.setenv("FORCE_COLOR", "1")
        monkeypatch.setenv("GITHUB_ACTIONS", "true")
    else:
        monkeypatch.delenv("FORCE_COLOR", raising=False)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")

    def forbidden(*args, **kwargs):
        pytest.fail("help must not load configuration or execute a command")

    monkeypatch.setattr("workset.cli.configuration", forbidden)
    monkeypatch.setattr("workset.cli.find_config", forbidden)
    before = set(tmp_path.iterdir())
    args = ["--config", str(tmp_path / "missing.yaml"), *path]
    runner = CliRunner()
    short = runner.invoke(app, [*args, "-h"], color=force_color)
    long = runner.invoke(app, [*args, "--help"], color=force_color)
    assert short.exit_code == 0, short.output
    assert long.exit_code == 0, long.output
    assert "\x1b" not in short.output + long.output
    assert not any(border in short.output for border in "╭╮╰╯│─")
    assert short.stdout == long.stdout
    assert "Usage:" in short.stdout
    assert "-h" in short.stdout
    assert "--help" in short.stdout
    assert set(tmp_path.iterdir()) == before


def test_commands_are_organized_by_resource():
    root = get_command(app)
    assert set(root.commands) == {"init", "doctor", "repo", "feature", "skill"}
    assert set(root.commands["repo"].commands) == {"list", "add", "remove"}
    assert set(root.commands["feature"].commands) == {"list", "start", "open", "status", "push"}
    assert set(root.commands["skill"].commands) == {"install"}


@pytest.mark.parametrize(
    ("group", "commands"),
    [
        ("repo", ["list", "add", "remove"]),
        ("feature", ["list", "start", "open", "status", "push"]),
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
