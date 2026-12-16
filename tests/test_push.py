from pathlib import Path

import pytest

from workset.features import local_status, start_feature
from workset.git import Git
from workset.models import RepoConfig
from workset.storage import atomic_write, config_lock, feature_lock

from .conftest import git


def start(workspace, repos=None):
    path, config, _ = workspace
    return start_feature(path, config, "FEATURE-1", "Example", repos or ["core", "cells"])


def remote(source):
    return Git(Path(git(source, "remote", "get-url", "origin")))


def test_push_all_sets_feature_upstreams_without_changing_original_checkouts(workspace, cli):
    path, _, sources = workspace
    feature, directory = start(workspace)
    original_heads = {alias: git(source, "rev-parse", "HEAD") for alias, source in sources.items()}
    original_config = path.read_bytes()
    manifest = (directory / "feature.yaml").read_bytes()
    (directory / "core/uncommitted.txt").write_text("Leave local")
    (sources["core"] / "README.md").write_text("Original checkout edit")
    result = cli(path, "feature", "push", feature.id)
    assert result.exit_code == 0, result.output
    assert "origin upstream verified" in result.output
    assert "uncommitted changes are not included" in result.output
    for alias, source in sources.items():
        target = directory / alias
        assert remote(source).branch_commit(feature.branch) == git(target, "rev-parse", "HEAD")
        assert git(target, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}") == (
            f"origin/{feature.branch}"
        )
        assert git(source, "branch", "--show-current") == "main"
        assert git(source, "rev-parse", "HEAD") == original_heads[alias]
        assert git(source, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}") == (
            "origin/main"
        )
    assert (directory / "core/uncommitted.txt").read_text() == "Leave local"
    assert (sources["core"] / "README.md").read_text() == "Original checkout edit"
    assert "uncommitted.txt" not in remote(sources["core"]).text(
        "ls-tree", "--name-only", feature.branch
    )
    assert path.read_bytes() == original_config
    assert (directory / "feature.yaml").read_bytes() == manifest
    assert all(row["ahead"] == row["behind"] == 0 for row in local_status(feature))


def test_push_subset_and_repeat_pushes(workspace, cli):
    path, _, sources = workspace
    feature, directory = start(workspace)
    result = cli(path, "feature", "push", feature.id, "--repos", "core")
    assert result.exit_code == 0, result.output
    assert remote(sources["cells"]).branch_commit(feature.branch) is None
    target = directory / "core"
    (target / "committed.txt").write_text("Feature change")
    git(target, "add", ".")
    git(target, "commit", "-m", "Feature change")
    for _ in range(2):
        result = cli(path, "feature", "push", feature.id, "--repos", "core")
        assert result.exit_code == 0, result.output
    assert remote(sources["core"]).branch_commit(feature.branch) == git(target, "rev-parse", "HEAD")
    assert remote(sources["cells"]).branch_commit(feature.branch) is None


def test_push_dry_run_never_contacts_remote_or_sets_upstream(workspace, cli, monkeypatch):
    path, _, sources = workspace
    feature, directory = start(workspace)
    (directory / "core/README.md").write_text("Dirty working tree")
    configs = {alias: (source / ".git/config").read_bytes() for alias, source in sources.items()}
    indexes = {
        alias: Path(Git(directory / alias).text("rev-parse", "--git-path", "index"))
        for alias in sources
    }
    before = {
        alias: (index.read_bytes(), index.stat().st_mtime_ns) for alias, index in indexes.items()
    }
    original_run = Git.run

    def no_network(self, *args, **kwargs):
        assert args[0] not in {"push", "fetch", "ls-remote"}
        return original_run(self, *args, **kwargs)

    monkeypatch.setattr(Git, "run", no_network)
    result = cli(path, "feature", "push", feature.id, "--dry-run")
    assert result.exit_code == 0, result.output
    assert "no changes made" in result.output
    assert "uncommitted changes are not included" in result.output
    for alias, source in sources.items():
        assert (source / ".git/config").read_bytes() == configs[alias]
        assert (indexes[alias].read_bytes(), indexes[alias].stat().st_mtime_ns) == before[alias]
        assert remote(source).branch_commit(feature.branch) is None
    assert not path.with_name(f".{path.name}.lock").exists()


@pytest.mark.parametrize("repos", ["core,core", "missing", "", "core,"])
def test_push_rejects_bad_selection_before_pushing(workspace, cli, repos):
    path, _, sources = workspace
    feature, _ = start(workspace)
    result = cli(path, "feature", "push", feature.id, "--repos", repos)
    assert result.exit_code == 1
    assert all(remote(source).branch_commit(feature.branch) is None for source in sources.values())


def test_push_preflights_every_selected_worktree(workspace, cli):
    path, _, sources = workspace
    feature, directory = start(workspace)
    git(directory / "cells", "switch", "-c", "unexpected")
    result = cli(path, "feature", "push", feature.id)
    assert result.exit_code == 1
    assert "different branch" in result.output
    assert all(remote(source).branch_commit(feature.branch) is None for source in sources.values())


@pytest.mark.parametrize("kind", ["fetch-url", "push-url", "multiple", "mirror"])
def test_push_rejects_ambiguous_or_mismatched_origin(workspace, cli, kind):
    path, _, sources = workspace
    feature, _ = start(workspace)
    core_remote = remote(sources["core"])
    other = git(sources["cells"], "remote", "get-url", "origin")
    if kind == "fetch-url":
        git(sources["core"], "remote", "set-url", "origin", other)
    elif kind == "push-url":
        git(sources["core"], "remote", "set-url", "--push", "origin", other)
    elif kind == "multiple":
        git(
            sources["core"], "remote", "set-url", "--add", "--push", "origin", str(core_remote.path)
        )
        git(sources["core"], "remote", "set-url", "--add", "--push", "origin", other)
    else:
        git(sources["core"], "config", "remote.origin.mirror", "true")
    result = cli(path, "feature", "push", feature.id)
    assert result.exit_code == 1
    assert core_remote.branch_commit(feature.branch) is None
    assert remote(sources["cells"]).branch_commit(feature.branch) is None


def test_push_requires_origin_even_if_base_uses_another_remote(workspace, cli):
    path, config, sources = workspace
    for alias, source in sources.items():
        git(source, "remote", "rename", "origin", "upstream")
        config.repos[alias].remote = "upstream"
    atomic_write(path, config.model_dump())
    feature, _ = start(workspace)
    result = cli(path, "feature", "push", feature.id)
    assert result.exit_code == 1
    assert "origin" in result.output


def test_push_disables_extra_tag_and_submodule_pushes(workspace, cli, monkeypatch):
    path, _, sources = workspace
    feature, directory = start(workspace)
    git(directory / "core", "tag", "-a", "private-tag", "-m", "Do not publish")
    git(directory / "core", "config", "push.followTags", "true")
    git(directory / "core", "config", "push.recurseSubmodules", "on-demand")
    observed = []
    original_run = Git.run

    def capture(self, *args, **kwargs):
        if args[0] == "push":
            observed.append(args)
        return original_run(self, *args, **kwargs)

    monkeypatch.setattr(Git, "run", capture)
    result = cli(path, "feature", "push", feature.id, "--repos", "core")
    assert result.exit_code == 0, result.output
    assert observed == [
        ("push", "--set-upstream", "--no-follow-tags", "--recurse-submodules=no", "origin", "HEAD")
    ]
    assert (
        remote(sources["core"])
        .run("show-ref", "--verify", "--quiet", "refs/tags/private-tag", check=False)
        .returncode
        == 1
    )


def test_push_failure_stops_and_reports_partial_progress(workspace, repository_factory, cli):
    path, config, sources = workspace
    sources["worker"] = repository_factory("worker")
    config.repos["worker"] = RepoConfig(path="worker", base="main")
    atomic_write(path, config.model_dump())
    feature, _ = start(workspace, ["core", "cells", "worker"])
    hook = remote(sources["cells"]).path / "hooks/pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    result = cli(path, "feature", "push", feature.id)
    assert result.exit_code == 1
    assert "Push failed for cells" in result.output
    assert "Completed: core" in result.output
    assert "Not attempted: worker" in result.output
    assert "No rollback" in result.output
    assert remote(sources["core"]).branch_commit(feature.branch)
    assert remote(sources["cells"]).branch_commit(feature.branch) is None
    assert remote(sources["worker"]).branch_commit(feature.branch) is None
    hook.unlink()
    repeated = cli(path, "feature", "push", feature.id)
    assert repeated.exit_code == 0, repeated.output
    assert all(remote(source).branch_commit(feature.branch) for source in sources.values())


def test_push_refuses_head_changes_after_preflight(workspace, cli, monkeypatch):
    path, _, sources = workspace
    feature, directory = start(workspace)
    from workset import publishing

    original_plan = publishing.plan_push
    count = 0

    def change_after_preflight(current, alias):
        nonlocal count
        count += 1
        if count == 3:
            (directory / "core/changed.txt").write_text("Concurrent edit")
            git(directory / "core", "add", ".")
            git(directory / "core", "commit", "-m", "Concurrent commit")
        return original_plan(current, alias)

    monkeypatch.setattr(publishing, "plan_push", change_after_preflight)
    result = cli(path, "feature", "push", feature.id)
    assert result.exit_code == 1
    assert "changed after preflight" in " ".join(result.output.split())
    assert remote(sources["core"]).branch_commit(feature.branch) is None


def test_push_never_force_updates_a_remote_branch(workspace, cli):
    path, _, sources = workspace
    feature, _ = start(workspace)
    another = path.parent / "another"
    git(path.parent, "clone", str(remote(sources["core"]).path), str(another))
    git(another, "switch", "-c", feature.branch)
    (another / "remote-change.txt").write_text("Remote change")
    git(another, "add", ".")
    git(another, "commit", "-m", "Remote ahead")
    git(another, "push", "origin", "HEAD")
    remote_head = git(another, "rev-parse", "HEAD")
    result = cli(path, "feature", "push", feature.id, "--repos", "core")
    assert result.exit_code == 1
    assert remote(sources["core"]).branch_commit(feature.branch) == remote_head


def test_push_refuses_incomplete_worksets(workspace, cli):
    path, config, _ = workspace
    feature, directory = start_feature(path, config, "FEATURE-1", "Example", ["core"], dry_run=True)
    atomic_write(directory / "feature.yaml", feature.model_dump())
    result = cli(path, "feature", "push", feature.id)
    assert result.exit_code == 1
    assert "incomplete" in result.output


def test_push_uses_config_and_feature_locks(workspace, cli):
    path, _, _ = workspace
    feature, directory = start(workspace)
    with config_lock(path):
        result = cli(path, "feature", "push", feature.id)
    assert result.exit_code == 1
    assert "Configuration is in use" in result.output
    with feature_lock(directory.parent, feature.id):
        result = cli(path, "feature", "push", feature.id)
    assert result.exit_code == 1
    assert "Another operation" in result.output
