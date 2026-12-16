from pathlib import Path

import pytest

from workset.features import start_feature
from workset.git import Git
from workset.models import WorksetError
from workset.publishing import plan_push, verify_upstream
from workset.storage import atomic_write

from .conftest import git
from .test_push import remote, start


def objects(path):
    """Enumerate local objects without requesting any missing OID (works on Git 2.40 too)."""
    return set(
        git(path, "cat-file", "--batch-all-objects", "--batch-check=%(objectname)").splitlines()
    )


def object_files(source):
    root = Path(Git(source).text("rev-parse", "--path-format=absolute", "--git-path", "objects"))
    return {
        str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()
    }


@pytest.mark.parametrize("dry_run", [False, True])
def test_partial_clone_missing_tree_is_refused_without_lazy_fetch(
    workspace, cli, monkeypatch, dry_run
):
    path, config, sources = workspace
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    bare = remote(sources["core"])
    git(bare.path, "config", "uploadpack.allowFilter", "true")
    partial = path.parent / "partial"
    git(path.parent, "clone", "--filter=tree:0", bare.path.as_uri(), str(partial))
    config.repos["core"].path = "partial"
    atomic_write(path, config.model_dump())
    feature, directory = start_feature(path, config, "FEATURE-1", "Partial clone", ["core"])
    (sources["core"] / "new.txt").write_text("New promised tree")
    git(sources["core"], "add", ".")
    git(sources["core"], "commit", "-m", "New tree")
    new_commit = git(sources["core"], "rev-parse", "HEAD")
    new_tree = git(sources["core"], "rev-parse", "HEAD^{tree}")
    git(sources["core"], "push", "origin", "main")
    git(partial, "fetch", "--filter=tree:0", "origin", "main")
    target = directory / "core"
    git(target, "reset", "--soft", new_commit)
    assert new_tree not in objects(target)
    before = object_files(partial)
    config_before = (partial / ".git/config").read_bytes()
    trace = path.parent / "trace.log"
    monkeypatch.setenv("GIT_TRACE", str(trace))
    args = ["feature", "push", feature.id]
    if dry_run:
        args.append("--dry-run")
    result = cli(path, *args)
    assert result.exit_code == 1, result.output
    assert "partial/promisor clones are not supported" in " ".join(result.output.split())
    assert " fetch " not in trace.read_text()
    assert "upload-pack" not in trace.read_text()
    assert object_files(partial) == before
    assert new_tree not in objects(target)
    assert (partial / ".git/config").read_bytes() == config_before
    assert bare.branch_commit(feature.branch) is None
    if dry_run:
        assert not path.with_name(f".{path.name}.lock").exists()


def test_promisor_pack_markers_fail_closed_even_without_remote_flags(workspace, cli):
    path, _, sources = workspace
    feature, _ = start(workspace)
    marker = sources["core"] / ".git/objects/pack/pack-placeholder.promisor"
    marker.write_text("")
    result = cli(path, "feature", "push", feature.id, "--dry-run")
    assert result.exit_code == 1
    assert "partial/promisor" in result.output
    assert remote(sources["core"]).branch_commit(feature.branch) is None


def test_preview_does_not_read_partial_submodule_worktrees(
    workspace, repository_factory, cli, monkeypatch
):
    path, _, _ = workspace
    child_source = repository_factory("child-source")
    child_bare = remote(child_source)
    git(child_bare.path, "config", "uploadpack.allowFilter", "true")
    feature, directory = start(workspace)
    target = directory / "core"
    git(
        target,
        "-c",
        "protocol.file.allow=always",
        "submodule",
        "add",
        str(child_bare.path),
        "child",
    )
    git(target, "commit", "-am", "Add submodule")
    child = target / "child"
    git(child, "config", "remote.origin.promisor", "true")
    git(child, "config", "remote.origin.partialclonefilter", "tree:0")
    (child_source / "new.txt").write_text("New child tree")
    git(child_source, "add", ".")
    git(child_source, "commit", "-m", "New child tree")
    new_commit = git(child_source, "rev-parse", "HEAD")
    new_tree = git(child_source, "rev-parse", "HEAD^{tree}")
    git(child_source, "push", "origin", "main")
    git(child, "fetch", "--filter=tree:0", "origin", "main")
    git(child, "reset", "--soft", new_commit)
    assert new_tree not in objects(child)
    before = object_files(child)
    trace = path.parent / "trace.log"
    monkeypatch.setenv("GIT_TRACE", str(trace))
    result = cli(path, "feature", "push", feature.id, "--repos", "core", "--dry-run")
    assert result.exit_code == 0, result.output
    assert "--ignore-submodules=all" in trace.read_text()
    assert " fetch " not in trace.read_text()
    assert "upload-pack" not in trace.read_text()
    assert object_files(child) == before
    assert new_tree not in objects(child)


@pytest.mark.parametrize("locked_repo", ["core", "cells"])
def test_zero_exit_with_config_lock_is_published_but_upstream_failed(workspace, cli, locked_repo):
    path, _, sources = workspace
    feature, directory = start(workspace)
    lock = sources[locked_repo] / ".git/config.lock"
    lock.write_text("")
    result = cli(path, "feature", "push", feature.id)
    assert result.exit_code == 1, result.output
    output = " ".join(result.output.split())
    assert f"Branch published for {locked_repo}, but upstream setup failed" in output
    assert "unable to write upstream branch configuration" in output
    assert "Git diagnostics:" in output
    assert "origin upstream verified" not in output
    assert remote(sources[locked_repo]).branch_commit(feature.branch)
    assert lock.is_file()  # Never delete Git locks automatically.
    if locked_repo == "core":
        assert "Completed: none" in output
        assert "Not attempted: cells" in output
        assert remote(sources["cells"]).branch_commit(feature.branch) is None
    else:
        assert "Completed: core" in output
        assert "Published (Git reported success): core, cells" in output
    assert (
        Git(directory / locked_repo)
        .run("config", "--get", f"branch.{feature.branch}.remote", check=False)
        .returncode
        == 1
    )
    lock.unlink()  # Test-owner recovery, not a Workset action.
    retry = cli(path, "feature", "push", feature.id)
    assert retry.exit_code == 0, retry.output
    for alias in sources:
        assert git(directory / alias, "rev-parse", "--symbolic-full-name", "@{upstream}") == (
            f"refs/remotes/origin/{feature.branch}"
        )


@pytest.mark.parametrize("fail_later", [False, True])
def test_successful_git_diagnostics_are_preserved_and_redacted(workspace, cli, fail_later):
    path, _, sources = workspace
    feature, _ = start(workspace)
    hook = remote(sources["core"]).path / "hooks/pre-receive"
    hook.write_text("#!/bin/sh\necho 'warning: ghp_FAKESECRET' >&2\nexit 0\n")
    hook.chmod(0o755)
    if fail_later:
        rejecting_hook = remote(sources["cells"]).path / "hooks/pre-receive"
        rejecting_hook.write_text("#!/bin/sh\nexit 1\n")
        rejecting_hook.chmod(0o755)
    result = cli(path, "feature", "push", feature.id)
    assert result.exit_code == (1 if fail_later else 0), result.output
    assert "warning: <redacted>" in result.stderr
    assert "ghp_FAKESECRET" not in result.output
    if fail_later:
        assert "Completed: core" in result.output
    else:
        assert "origin upstream verified" in result.stdout


@pytest.mark.parametrize("dry_run", [False, True])
def test_single_branch_clone_is_refused_before_any_push(workspace, cli, dry_run):
    path, config, sources = workspace
    bare = remote(sources["core"])
    single = path.parent / "single"
    git(path.parent, "clone", "--single-branch", "--branch", "main", str(bare.path), str(single))
    config.repos["core"].path = "single"
    atomic_write(path, config.model_dump())
    feature, _ = start(workspace)
    before = git(single, "config", "--get-all", "remote.origin.fetch")
    args = ["feature", "push", feature.id]
    if dry_run:
        args.append("--dry-run")
    result = cli(path, *args)
    assert result.exit_code == 1, result.output
    assert "origin fetch mapping does not track the feature branch" in " ".join(
        result.output.split()
    )
    assert bare.branch_commit(feature.branch) is None
    assert remote(sources["cells"]).branch_commit(feature.branch) is None
    assert git(single, "config", "--get-all", "remote.origin.fetch") == before


def test_explicit_canonical_feature_mapping_is_supported_without_widening_it(workspace, cli):
    path, _, sources = workspace
    feature, directory = start(workspace)
    target = directory / "core"
    git(
        target,
        "config",
        "--replace-all",
        "remote.origin.fetch",
        "+refs/heads/main:refs/remotes/origin/main",
    )
    git(
        target,
        "config",
        "--add",
        "remote.origin.fetch",
        f"+refs/heads/{feature.branch}:refs/remotes/origin/{feature.branch}",
    )
    before = git(target, "config", "--get-all", "remote.origin.fetch")
    result = cli(path, "feature", "push", feature.id, "--repos", "core")
    assert result.exit_code == 0, result.output
    assert "origin upstream verified" in result.output
    assert git(target, "config", "--get-all", "remote.origin.fetch") == before
    assert remote(sources["core"]).branch_commit(feature.branch)


@pytest.mark.parametrize(
    "mapping",
    [
        "^refs/heads/feat/*",
        "+refs/heads/*:refs/remotes/custom/*",
        "refs/heads/main",
    ],
)
def test_unsupported_fetch_mappings_fail_before_pushing(workspace, cli, mapping):
    path, _, sources = workspace
    feature, directory = start(workspace)
    git(directory / "core", "config", "--add", "remote.origin.fetch", mapping)
    result = cli(path, "feature", "push", feature.id)
    assert result.exit_code == 1
    assert "unsupported origin fetch mapping" in " ".join(result.output.split())
    assert all(remote(source).branch_commit(feature.branch) is None for source in sources.values())


@pytest.mark.parametrize("broken", ["remote", "merge", "tracking-ref", "tracking-commit"])
def test_upstream_postcondition_checks_config_and_tracking_ref(workspace, cli, broken):
    path, _, _ = workspace
    feature, directory = start(workspace)
    target = directory / "core"
    (target / "commit.txt").write_text("New commit")
    git(target, "add", ".")
    git(target, "commit", "-m", "New commit")
    result = cli(path, "feature", "push", feature.id, "--repos", "core")
    assert result.exit_code == 0, result.output
    plan = plan_push(feature, "core")
    if broken in {"remote", "merge"}:
        git(target, "config", f"branch.{feature.branch}.{broken}", "wrong-value")
    elif broken == "tracking-ref":
        git(target, "update-ref", "-d", f"refs/remotes/origin/{feature.branch}")
    else:
        git(target, "update-ref", f"refs/remotes/origin/{feature.branch}", "HEAD~1")
    with pytest.raises(WorksetError):
        verify_upstream(Git(target), plan)
