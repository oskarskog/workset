import pytest
from typer.testing import CliRunner

from workset.cli import app
from workset.skills import bundled_skill


def test_install_skill_preserves_existing_config_and_does_not_run_git(workspace, cli, monkeypatch):
    path, _, _ = workspace
    before = path.read_bytes()
    modified = path.stat().st_mtime_ns

    def forbidden(*args, **kwargs):
        pytest.fail("skill installation must not inspect clones or call Git/GitHub")

    monkeypatch.setattr("workset.cli.repo_details", forbidden)
    monkeypatch.setattr("workset.git.execute", forbidden)
    monkeypatch.setattr("workset.cli.api_pages", forbidden)
    result = cli(path, "skill", "install")
    assert result.exit_code == 0, result.output
    destination = path.parent / ".agents/skills/workset/SKILL.md"
    assert destination.read_text() == bundled_skill()
    assert str(destination) in result.output
    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == modified
    assert not (path.parent / ".workset").exists()


def test_install_skill_dry_run_changes_nothing(workspace, cli):
    path, _, _ = workspace
    before = path.read_bytes()
    result = cli(path, "skill", "install", "--dry-run")
    assert result.exit_code == 0, result.output
    assert "Would install agent skill" in result.output
    assert str(path.parent / ".agents/skills/workset/SKILL.md") in result.output
    assert not (path.parent / ".agents").exists()
    assert path.read_bytes() == before


def test_install_skill_uses_config_directory_not_cwd(workspace, cli, monkeypatch):
    path, _, _ = workspace
    elsewhere = path.parent / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    result = cli(path, "skill", "install")
    assert result.exit_code == 0, result.output
    assert (path.parent / ".agents/skills/workset/SKILL.md").is_file()
    assert not (elsewhere / ".agents").exists()


def test_install_skill_discovers_ancestor_configuration(workspace, monkeypatch):
    path, _, sources = workspace
    monkeypatch.chdir(sources["core"])
    result = CliRunner().invoke(app, ["skill", "install"])
    assert result.exit_code == 0, result.output
    assert (path.parent / ".agents/skills/workset/SKILL.md").read_text() == bundled_skill()
    assert not (sources["core"] / ".agents").exists()


@pytest.mark.parametrize("dry_run", [False, True])
def test_install_skill_preserves_existing_skill(workspace, cli, dry_run):
    path, _, _ = workspace
    destination = path.parent / ".agents/skills/workset/SKILL.md"
    destination.parent.mkdir(parents=True)
    destination.write_text("Customized instructions")
    before = path.read_bytes()
    args = ["skill", "install"]
    if dry_run:
        args.append("--dry-run")
    result = cli(path, *args)
    assert result.exit_code == 1
    assert "Refusing to overwrite existing skill" in result.output
    assert destination.read_text() == "Customized instructions"
    assert path.read_bytes() == before


@pytest.mark.parametrize("component", [".agents", ".agents/skills/workset"])
def test_install_skill_refuses_symlinked_destination(workspace, cli, component):
    path, _, _ = workspace
    outside = path.parent / "outside"
    outside.mkdir()
    target = path.parent / component
    target.parent.mkdir(parents=True, exist_ok=True)
    target.symlink_to(outside, target_is_directory=True)
    before = path.read_bytes()
    result = cli(path, "skill", "install")
    assert result.exit_code == 1
    assert "Refusing symlinked skill directory" in result.output
    assert path.read_bytes() == before
    assert list(outside.iterdir()) == []


def test_install_skill_requires_existing_config(tmp_path, cli):
    path = tmp_path / "workset.yaml"
    result = cli(path, "skill", "install")
    assert result.exit_code == 1
    assert "Configuration not found" in result.output
    assert not path.exists()
    assert not (tmp_path / ".agents").exists()


def test_install_skill_rejects_invalid_config(tmp_path, cli):
    path = tmp_path / "workset.yaml"
    path.write_text("repos: invalid\n")
    result = cli(path, "skill", "install")
    assert result.exit_code == 1
    assert "Invalid configuration" in result.output
    assert path.read_text() == "repos: invalid\n"
    assert not (tmp_path / ".agents").exists()


def test_install_skill_recovers_failed_init_installation(
    tmp_path, repository_factory, cli, monkeypatch
):
    repository_factory("service")
    path = tmp_path / "workset.yaml"

    def fail_install(root, content):
        raise OSError("Injected disk failure")

    with monkeypatch.context() as patch:
        patch.setattr("workset.cli.install_skill", fail_install)
        failed = cli(path, "init", "--repo", "service=service", "--include-skill")
    assert failed.exit_code == 1
    before = path.read_bytes()
    result = cli(path, "skill", "install")
    assert result.exit_code == 0, result.output
    assert path.read_bytes() == before
    assert (path.parent / ".agents/skills/workset/SKILL.md").read_text() == bundled_skill()
