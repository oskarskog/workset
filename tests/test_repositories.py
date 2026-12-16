import json

import pytest
from typer.testing import CliRunner

from workset.cli import app
from workset.features import start_feature
from workset.git import Git
from workset.models import WorksetError
from workset.repositories import add_repo, remove_repo
from workset.storage import atomic_write, config_lock, read_config

from .conftest import git


def test_add_repo_preserves_other_config_and_source(
    workspace, repository_factory, cli, monkeypatch
):
    path, config, _ = workspace
    source = repository_factory("worker", base="trunk")
    git(source, "remote", "rename", "origin", "upstream")
    (source / "README.md").write_text("Uncommitted changes")
    before = git(source, "status", "--porcelain"), git(source, "show-ref")
    original_run = Git.run

    def no_network(self, *args, **kwargs):
        assert args[0] not in {"fetch", "ls-remote", "branch", "worktree", "push"}
        return original_run(self, *args, **kwargs)

    monkeypatch.setattr(Git, "run", no_network)
    result = cli(
        path,
        "repo",
        "add",
        "worker",
        str(source),
        "--remote",
        "upstream",
        "--base",
        "trunk",
        "--github",
        "example/worker",
    )
    assert result.exit_code == 0, result.output
    updated = read_config(path)
    assert updated.feature_root == config.feature_root
    for alias, entry in config.repos.items():
        assert updated.repos[alias] == entry
    entry = updated.repos["worker"]
    assert entry.path == "worker"
    assert entry.remote == "upstream"
    assert entry.base == "trunk"
    assert entry.github == "example/worker"
    assert (git(source, "status", "--porcelain"), git(source, "show-ref")) == before
    assert not (path.parent / ".workset").exists()


def test_add_repo_path_is_relative_to_cwd(workspace, repository_factory, cli, monkeypatch):
    path, _, _ = workspace
    source = repository_factory("worker")
    elsewhere = path.parent / "some directory"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    result = cli(path, "repo", "add", "worker", "../worker")
    assert result.exit_code == 0, result.output
    configured = read_config(path).repos["worker"].path
    assert configured == "worker"
    assert (path.parent / configured).resolve() == source


def test_add_repo_uses_ancestor_configuration(workspace, repository_factory, monkeypatch):
    path, _, sources = workspace
    source = repository_factory("worker")
    monkeypatch.chdir(sources["core"])
    result = CliRunner().invoke(app, ["repo", "add", "worker", str(source)])
    assert result.exit_code == 0, result.output
    assert "worker" in read_config(path).repos


def test_add_repo_dry_run_changes_nothing(workspace, repository_factory, cli):
    path, _, _ = workspace
    source = repository_factory("worker")
    before = path.read_bytes()
    result = cli(path, "repo", "add", "worker", str(source), "--dry-run")
    assert result.exit_code == 0, result.output
    assert "Would add repository worker" in result.output
    assert path.read_bytes() == before
    assert not path.with_name(f".{path.name}.lock").exists()
    assert not (path.parent / ".workset").exists()


def test_add_repo_does_not_replace_alias(workspace, repository_factory, cli):
    path, _, _ = workspace
    source = repository_factory("worker")
    before = path.read_bytes()
    result = cli(path, "repo", "add", "core", str(source))
    assert result.exit_code == 1
    assert "alias already configured" in result.output
    assert path.read_bytes() == before


def test_add_repo_rejects_duplicate_source_path(workspace, cli):
    path, _, sources = workspace
    before = path.read_bytes()
    result = cli(path, "repo", "add", "duplicate", str(sources["core"]))
    assert result.exit_code == 1
    assert "already configured as core" in result.output
    assert path.read_bytes() == before


def test_add_repo_rejects_other_clone_of_same_remote(workspace, cli):
    path, _, sources = workspace
    remote = git(sources["core"], "remote", "get-url", "origin")
    another = path.parent / "another"
    git(path.parent, "clone", remote, str(another))
    before = path.read_bytes()
    result = cli(path, "repo", "add", "duplicate", str(another))
    assert result.exit_code == 1
    assert "same remote repository" in result.output
    assert path.read_bytes() == before


def test_add_repo_rejects_other_worktree_of_same_repository(workspace, cli):
    path, _, sources = workspace
    another = path.parent / "another"
    git(sources["core"], "worktree", "add", "-b", "test-other", str(another))
    before = path.read_bytes()
    result = cli(path, "repo", "add", "duplicate", str(another))
    assert result.exit_code == 1
    assert "same Git repository" in result.output
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "extra",
    [
        ["--base=--bad"],
        ["--base", "invalid:branch"],
        ["--remote=--bad"],
        ["--github", "not-owner-repo"],
    ],
)
def test_add_repo_rejects_invalid_overrides(workspace, repository_factory, cli, extra):
    path, _, _ = workspace
    source = repository_factory("worker")
    before = path.read_bytes()
    result = cli(path, "repo", "add", "worker", str(source), *extra)
    assert result.exit_code == 1
    assert path.read_bytes() == before


@pytest.mark.parametrize("alias", ["../escape", "bad/name", "-bad"])
def test_add_repo_rejects_invalid_alias(workspace, repository_factory, alias):
    path, _, _ = workspace
    source = repository_factory("worker")
    before = path.read_bytes()
    with pytest.raises(ValueError):
        add_repo(path, alias, source)
    assert path.read_bytes() == before
    assert not path.with_name(f".{path.name}.lock").exists()


def test_add_repo_rejects_missing_or_nested_checkout(workspace, cli):
    path, _, sources = workspace
    before = path.read_bytes()
    result = cli(path, "repo", "add", "missing", str(path.parent / "missing"))
    assert result.exit_code == 1
    assert "does not exist" in result.output
    nested = sources["core"] / "nested"
    nested.mkdir()
    result = cli(path, "repo", "add", "nested", str(nested))
    assert result.exit_code == 1
    assert "repository root" in result.output
    assert path.read_bytes() == before


def test_add_repo_rejects_feature_root_inside_new_checkout(workspace, repository_factory, cli):
    path, config, _ = workspace
    source = repository_factory("worker")
    config.feature_root = "worker/features"
    atomic_write(path, config.model_dump())
    before = path.read_bytes()
    result = cli(path, "repo", "add", "worker", str(source))
    assert result.exit_code == 1
    assert "Feature root must be outside" in result.output
    assert path.read_bytes() == before
    assert not (source / "features").exists()


def test_add_repo_works_when_old_clone_is_unavailable(workspace, repository_factory, cli):
    path, config, _ = workspace
    config.repos["cells"].path = "unavailable"
    atomic_write(path, config.model_dump())
    source = repository_factory("worker")
    result = cli(path, "repo", "add", "worker", str(source))
    assert result.exit_code == 0, result.output
    assert read_config(path).repos["cells"].path == "unavailable"


def test_remove_repo_only_edits_configuration(workspace, cli, monkeypatch):
    path, config, sources = workspace
    before_head = git(sources["cells"], "rev-parse", "HEAD")

    def no_git(*args, **kwargs):
        pytest.fail("removing config must not execute Git")

    monkeypatch.setattr(Git, "run", no_git)
    result = cli(path, "repo", "remove", "cells")
    assert result.exit_code == 0, result.output
    updated = read_config(path)
    assert list(updated.repos) == ["core"]
    assert updated.repos["core"] == config.repos["core"]
    assert updated.feature_root == config.feature_root
    assert sources["cells"].is_dir()
    assert git(sources["cells"], "rev-parse", "HEAD") == before_head
    assert not (path.parent / ".workset").exists()


def test_remove_repo_dry_run_changes_nothing(workspace, cli):
    path, _, sources = workspace
    before = path.read_bytes()
    result = cli(path, "repo", "remove", "cells", "--dry-run")
    assert result.exit_code == 0, result.output
    assert "Would remove repository cells" in result.output
    assert path.read_bytes() == before
    assert sources["cells"].is_dir()
    assert not path.with_name(f".{path.name}.lock").exists()


def test_remove_repo_unknown_alias_leaves_config_unchanged(workspace, cli):
    path, _, _ = workspace
    before = path.read_bytes()
    result = cli(path, "repo", "remove", "unknown")
    assert result.exit_code == 1
    assert "not configured" in result.output
    assert path.read_bytes() == before


def test_remove_repo_refuses_last_entry(workspace, cli):
    path, config, _ = workspace
    del config.repos["cells"]
    atomic_write(path, config.model_dump())
    before = path.read_bytes()
    result = cli(path, "repo", "remove", "core")
    assert result.exit_code == 1
    assert "last configured repository" in result.output
    assert path.read_bytes() == before


@pytest.mark.parametrize("pending", [False, True])
@pytest.mark.parametrize("dry_run", [False, True])
def test_remove_repo_refuses_feature_references(workspace, cli, pending, dry_run):
    path, config, _ = workspace
    feature, directory = start_feature(
        path, config, "FEATURE-1", "Example", ["core"], dry_run=pending
    )
    if pending:
        atomic_write(directory / "feature.yaml", feature.model_dump())
    before = path.read_bytes()
    manifest_before = (directory / "feature.yaml").read_bytes()
    args = ["repo", "remove", "core"]
    if dry_run:
        args.append("--dry-run")
    result = cli(path, *args)
    assert result.exit_code == 1
    assert "referenced by feature worksets: FEATURE-1" in result.output
    assert path.read_bytes() == before
    assert (directory / "feature.yaml").read_bytes() == manifest_before


def test_remove_unused_repo_keeps_other_feature_working(workspace, cli):
    path, config, _ = workspace
    start_feature(path, config, "FEATURE-1", "Example", ["core"])
    result = cli(path, "repo", "remove", "cells")
    assert result.exit_code == 0, result.output
    result = cli(path, "feature", "status", "FEATURE-1", "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["repos"][0]["state"] == "ready"


@pytest.mark.parametrize("kind", ["invalid", "missing", "symlink", "manifest-symlink"])
def test_remove_repo_refuses_unverifiable_feature_state(workspace, cli, kind):
    path, _, _ = workspace
    directory = path.parent / ".workset/features/FEATURE-1"
    directory.parent.mkdir(parents=True)
    if kind == "symlink":
        directory.symlink_to(path.parent / "outside", target_is_directory=True)
    else:
        directory.mkdir()
        if kind == "invalid":
            (directory / "feature.yaml").write_text("repos: invalid\n")
        elif kind == "manifest-symlink":
            (directory / "feature.yaml").symlink_to(path.parent / "missing.yaml")
    before = path.read_bytes()
    result = cli(path, "repo", "remove", "cells")
    assert result.exit_code == 1
    assert "Cannot" in result.output
    assert path.read_bytes() == before


def test_remove_missing_clone_is_allowed_if_unused(workspace, cli):
    path, config, _ = workspace
    config.repos["cells"].path = "missing"
    atomic_write(path, config.model_dump())
    result = cli(path, "repo", "remove", "cells")
    assert result.exit_code == 0, result.output
    assert list(read_config(path).repos) == ["core"]


def test_list_repos_is_metadata_only(workspace, cli, monkeypatch):
    path, config, _ = workspace
    config.repos["cells"].path = "missing"
    config.repos["cells"].base = "trunk"
    config.repos["cells"].github = "example/cells"
    atomic_write(path, config.model_dump())
    before = path.read_bytes()

    def no_git(*args, **kwargs):
        pytest.fail("repo list must not execute Git")

    monkeypatch.setattr(Git, "run", no_git)
    result = cli(path, "repo", "list", "--json")
    assert result.exit_code == 0, result.output
    listing = json.loads(result.stdout)
    assert listing["config"] == str(path)
    assert [row["alias"] for row in listing["repos"]] == ["core", "cells"]
    cells = listing["repos"][1]
    assert cells["path"] == "missing"
    assert cells["resolved_path"] == str(path.parent / "missing")
    assert cells["base"] == "trunk"
    assert cells["github"] == "example/cells"
    result = cli(path, "repo", "list")
    assert result.exit_code == 0, result.output
    assert "core" in result.output
    assert "cells" in result.output
    assert "trunk" in result.output
    assert path.read_bytes() == before
    assert not path.with_name(f".{path.name}.lock").exists()
    assert not (path.parent / ".workset").exists()


def test_config_edit_refuses_shared_start_lock(workspace, repository_factory, cli):
    path, _, _ = workspace
    source = repository_factory("worker")
    before = path.read_bytes()
    with config_lock(path, shared=True):
        added = cli(path, "repo", "add", "worker", str(source))
        removed = cli(path, "repo", "remove", "cells")
    assert added.exit_code == removed.exit_code == 1
    assert "Configuration is in use" in added.output
    assert "Configuration is in use" in removed.output
    assert path.read_bytes() == before


def test_feature_start_refuses_exclusive_config_edit_lock(workspace, cli):
    path, _, _ = workspace
    with config_lock(path):
        result = cli(path, "feature", "start", "FEATURE-1", "--title", "Example", "--repos", "core")
    assert result.exit_code == 1
    assert "Configuration is in use" in result.output
    assert not (path.parent / ".workset").exists()


def test_feature_start_holds_shared_config_lock(workspace, cli, monkeypatch):
    path, _, _ = workspace
    from workset import cli as commands

    original_start = commands.start_feature

    def checking_start(*args, **kwargs):
        with pytest.raises(WorksetError, match="Configuration is in use"):
            remove_repo(path, "cells")
        return original_start(*args, **kwargs)

    monkeypatch.setattr(commands, "start_feature", checking_start)
    result = cli(path, "feature", "start", "FEATURE-1", "--title", "Example", "--repos", "core")
    assert result.exit_code == 0, result.output
    assert "cells" in read_config(path).repos


def test_config_lock_symlink_is_refused(workspace, cli):
    path, _, _ = workspace
    outside = path.parent / "outside"
    outside.write_text("Keep")
    path.with_name(f".{path.name}.lock").symlink_to(outside)
    before = path.read_bytes()
    result = cli(path, "repo", "remove", "cells")
    assert result.exit_code == 1
    assert "Refusing symlinked configuration lock" in result.output
    assert outside.read_text() == "Keep"
    assert path.read_bytes() == before


def test_feature_dry_run_does_not_take_config_lock(workspace, cli):
    path, _, _ = workspace
    result = cli(
        path, "feature", "start", "FEATURE-1", "--title", "Example", "--repos", "core", "--dry-run"
    )
    assert result.exit_code == 0, result.output
    assert not path.with_name(f".{path.name}.lock").exists()
    assert not (path.parent / ".workset").exists()
