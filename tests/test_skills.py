import re
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from workset.cli import app
from workset.skills import bundled_skill, install_skill


def test_bundled_skill_is_valid_and_generic():
    text = bundled_skill()
    _, frontmatter, body = text.split("---", 2)
    metadata = yaml.safe_load(frontmatter)
    assert metadata["name"] == "workset"
    assert metadata["description"]
    assert "workset" in body
    assert text.count("```") % 2 == 0
    assert re.search(r"\bhive\b", text, flags=re.IGNORECASE) is None


def test_init_includes_skill_in_current_root_by_default(tmp_path, repository_factory, monkeypatch):
    repository_factory("service")
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["init", "--repo", "service=service", "--include-skill"])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "workset.yaml").is_file()
    assert (tmp_path / ".agents/skills/workset/SKILL.md").read_text() == bundled_skill()


def test_init_invalid_repo_does_not_install_skill(tmp_path, cli):
    config = tmp_path / "workset.yaml"
    result = cli(config, "init", "--repo", "missing=missing", "--include-skill")
    assert result.exit_code == 1
    assert not config.exists()
    assert not (tmp_path / ".agents").exists()


def test_init_includes_skill_at_config_root(tmp_path, repository_factory, cli, monkeypatch):
    repository_factory("service")
    config = tmp_path / "workspace/workset.yaml"
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    result = cli(
        config,
        "init",
        "--repo",
        "service=../service",
        "--feature-root",
        "../feature-trees",
        "--include-skill",
    )
    assert result.exit_code == 0, result.output
    skill = config.parent / ".agents/skills/workset/SKILL.md"
    assert skill.read_text() == bundled_skill()
    assert str(skill) in result.output
    assert config.is_file()
    assert not (elsewhere / ".agents").exists()
    assert not (tmp_path / "feature-trees").exists()


def test_init_without_flag_does_not_install_skill(tmp_path, repository_factory, cli):
    repository_factory("service")
    config = tmp_path / "workset.yaml"
    result = cli(config, "init", "--repo", "service=service")
    assert result.exit_code == 0, result.output
    assert not (tmp_path / ".agents").exists()


def test_init_skill_dry_run_writes_nothing(tmp_path, repository_factory, cli):
    repository_factory("service")
    config = tmp_path / "workspace/workset.yaml"
    result = cli(config, "init", "--repo", "service=../service", "--include-skill", "--dry-run")
    assert result.exit_code == 0, result.output
    assert "Would install agent skill" in result.output
    assert str(config.parent / ".agents/skills/workset/SKILL.md") in result.output
    assert not config.parent.exists()


def test_init_skill_preserves_unrelated_skills(tmp_path, repository_factory, cli):
    repository_factory("service")
    unrelated = tmp_path / ".agents/skills/another/SKILL.md"
    unrelated.parent.mkdir(parents=True)
    unrelated.write_text("User instructions")
    result = cli(tmp_path / "workset.yaml", "init", "--repo", "service=service", "--include-skill")
    assert result.exit_code == 0, result.output
    assert unrelated.read_text() == "User instructions"


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("existing", ["file", "directory", "symlink", "dangling-symlink"])
def test_init_skill_refuses_existing_destination(
    tmp_path, repository_factory, cli, dry_run, existing
):
    repository_factory("service")
    config = tmp_path / "workset.yaml"
    skill = tmp_path / ".agents/skills/workset/SKILL.md"
    skill.parent.mkdir(parents=True)
    outside = tmp_path / "outside.md"
    outside.write_text("Do not change")
    if existing == "file":
        skill.write_text("Customized instructions")
    elif existing == "directory":
        skill.mkdir()
    elif existing == "symlink":
        skill.symlink_to(outside)
    else:
        skill.symlink_to(tmp_path / "missing.md")
    args = ["init", "--repo", "service=service", "--include-skill"]
    if dry_run:
        args.append("--dry-run")
    result = cli(config, *args)
    assert result.exit_code == 1
    assert "Refusing to overwrite existing skill" in result.output
    assert not config.exists()
    assert outside.read_text() == "Do not change"
    if existing == "file":
        assert skill.read_text() == "Customized instructions"


@pytest.mark.parametrize("component", [".agents", ".agents/skills", ".agents/skills/workset"])
def test_init_refuses_symlinked_skill_directories(tmp_path, repository_factory, cli, component):
    repository_factory("service")
    config = tmp_path / "workset.yaml"
    outside = tmp_path / "outside"
    outside.mkdir()
    target = tmp_path / component
    target.parent.mkdir(parents=True, exist_ok=True)
    target.symlink_to(outside, target_is_directory=True)
    result = cli(config, "init", "--repo", "service=service", "--include-skill")
    assert result.exit_code == 1
    assert "Refusing symlinked skill directory" in result.output
    assert not config.exists()
    assert list(outside.iterdir()) == []


def test_init_refuses_non_directory_skill_parent(tmp_path, repository_factory, cli):
    repository_factory("service")
    config = tmp_path / "workset.yaml"
    (tmp_path / ".agents").write_text("Keep")
    result = cli(config, "init", "--repo", "service=service", "--include-skill")
    assert result.exit_code == 1
    assert "not a directory" in result.output
    assert not config.exists()
    assert (tmp_path / ".agents").read_text() == "Keep"


def test_init_reports_partial_failure(tmp_path, repository_factory, cli, monkeypatch):
    repository_factory("service")
    config = tmp_path / "workset.yaml"

    def fail_install(root, content):
        raise OSError("Injected disk failure")

    monkeypatch.setattr("workset.cli.install_skill", fail_install)
    result = cli(config, "init", "--repo", "service=service", "--include-skill")
    assert result.exit_code == 1
    assert config.is_file()
    assert "Configuration was created" in result.output
    assert "skill installation failed" in result.output
    assert "Injected disk failure" in result.output


def test_init_existing_config_unchanged_with_skill_flag(tmp_path, repository_factory, cli):
    repository_factory("service")
    config = tmp_path / "workset.yaml"
    config.write_text("Existing configuration")
    result = cli(config, "init", "--repo", "service=service", "--include-skill")
    assert result.exit_code == 1
    assert config.read_text() == "Existing configuration"
    assert not (tmp_path / ".agents").exists()


def test_install_does_not_overwrite_file_created_after_preflight(tmp_path, monkeypatch):
    from workset import skills

    original_link = skills.os.link

    def race(source, destination):
        Path(destination).write_text("Created by someone else")
        original_link(source, destination)

    monkeypatch.setattr(skills.os, "link", race)
    with pytest.raises(FileExistsError):
        install_skill(tmp_path, bundled_skill())
    target = tmp_path / ".agents/skills/workset/SKILL.md"
    assert target.read_text() == "Created by someone else"
    assert list(target.parent.iterdir()) == [target]
