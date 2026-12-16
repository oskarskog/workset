import json

import pytest

from workset import features
from workset.features import get_feature, local_status, start_feature
from workset.git import Git
from workset.models import RepoConfig, WorksetError, WorkspaceConfig
from workset.storage import atomic_write, feature_lock, read_feature

from .conftest import git


def start(workspace, **kwargs):
    path, config, _ = workspace
    return start_feature(path, config, "TEST-42", "My feature", ["core", "cells"], **kwargs)


def test_create_preserves_dirty_original_checkouts(workspace):
    path, config, sources = workspace
    before = {}
    for alias, source in sources.items():
        (source / "README.md").write_text("uncommitted edit\n")
        (source / "untracked.txt").write_text("keep me\n")
        (source / "staged.txt").write_text("staged work\n")
        git(source, "add", "staged.txt")
        before[alias] = (
            git(source, "symbolic-ref", "HEAD"),
            git(source, "rev-parse", "HEAD"),
            git(source, "status", "--porcelain"),
        )
    feature, directory = start(workspace)
    assert feature.branch == "feat/TEST-42-my-feature"
    for alias, source in sources.items():
        assert before[alias] == (
            git(source, "symbolic-ref", "HEAD"),
            git(source, "rev-parse", "HEAD"),
            git(source, "status", "--porcelain"),
        )
        target = directory / alias
        assert git(target, "branch", "--show-current") == feature.branch
        assert (target / "README.md").read_text() == f"# {alias}\n"
        assert not (target / "untracked.txt").exists()
    document = json.loads((directory / "feature.code-workspace").read_text())
    assert document["folders"] == [{"name": alias, "path": alias} for alias in ("core", "cells")]
    saved, _ = get_feature(path, config, "TEST-42")
    assert all(entry.state == "ready" and entry.base_commit for entry in saved.repos.values())
    assert all(row["dirty"] is False for row in local_status(saved))


def test_dry_run_changes_nothing_and_makes_no_network_calls(workspace, monkeypatch):
    path, config, sources = workspace
    before = {alias: git(source, "show-ref") for alias, source in sources.items()}
    original = Git.run

    def no_network(self, *args, **kwargs):
        assert args[0] not in {"fetch", "ls-remote", "branch", "worktree"} or (
            args[0] == "worktree" and args[1] == "list"
        )
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Git, "run", no_network)
    feature, directory = start(workspace, dry_run=True)
    assert feature.repos["core"].base == "main"
    assert not directory.parent.exists()  # No state, directories, or lock files.
    for alias, source in sources.items():
        assert before[alias] == git(source, "show-ref")
    assert not (path.parent / ".workset").exists()


def test_dry_run_uncached_default_uses_placeholder(workspace):
    path, config, sources = workspace
    for alias, source in sources.items():
        config.repos[alias].base = None
        Git(source).run("symbolic-ref", "--delete", "refs/remotes/origin/HEAD", check=False)
    feature, directory = start(workspace, dry_run=True)
    assert "resolved at start" in feature.repos["core"].base
    assert not directory.exists()


def test_paths_with_spaces_are_supported(workspace):
    path, config, _ = workspace
    path = path.parent / "configuration files/workset.yaml"
    config.feature_root = "feature worktrees"
    for repo in config.repos.values():
        repo.path = f"../{repo.path}"
    feature, directory = start_feature(path, config, "SPACES-1", "Example", ["core", "cells"])
    assert "feature worktrees" in str(directory)
    assert all(row["state"] == "ready" for row in local_status(feature))
    assert git(directory / "core", "branch", "--show-current") == feature.branch


def test_discover_non_main_default_branch(tmp_path, repository_factory):
    repository_factory("service", base="trunk")
    path = tmp_path / "workset.yaml"
    config = WorkspaceConfig(repos={"service": RepoConfig(path="service")})
    feature, directory = start_feature(path, config, "F1", "Feature", ["service"])
    assert feature.repos["service"].base == "trunk"
    assert git(directory / "service", "log", "-1", "--format=%s") == "Initial commit"


def test_existing_branch_refused_before_any_repo_is_created(workspace):
    _, _, sources = workspace
    git(sources["cells"], "branch", "feat/TEST-42-my-feature")
    with pytest.raises(WorksetError, match="refusing to adopt"):
        start(workspace)
    assert Git(sources["core"]).branch_commit("feat/TEST-42-my-feature") is None


def test_completed_retry_does_not_fetch_or_move_branch(workspace, monkeypatch):
    path, config, _ = workspace
    feature, directory = start(workspace)
    target = directory / "core"
    (target / "new.txt").write_text("feature\n")
    git(target, "add", ".")
    git(target, "commit", "-m", "Feature commit")
    commit = git(target, "rev-parse", "HEAD")
    (directory / "feature.code-workspace").write_text('{"folders": [], "custom": true}\n')

    def forbidden(*args, **kwargs):
        pytest.fail("completed retry must not fetch")

    monkeypatch.setattr(Git, "fetch_base", forbidden)
    repeated, _ = start_feature(path, config, "TEST-42", None, None)
    assert repeated.model_dump() == feature.model_dump()
    assert git(target, "rev-parse", "HEAD") == commit
    assert json.loads((directory / "feature.code-workspace").read_text())["custom"]
    assert local_status(repeated)[0]["commits_since_base"] == 1


def test_partial_worktree_failure_can_resume(workspace, monkeypatch):
    path, config, _ = workspace
    original = Git.run

    def fail_cells(self, *args, **kwargs):
        if self.path.name == "cells" and args[:2] == ("worktree", "add"):
            raise WorksetError("injected worktree failure")
        return original(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Git, "run", fail_cells)
        with pytest.raises(WorksetError, match="resources were retained"):
            start(workspace)
    directory = path.parent / ".workset/features/TEST-42"
    partial = read_feature(directory)
    assert partial.repos["core"].state == "ready"
    assert partial.repos["cells"].state == "branch-created"
    core_head = git(directory / "core", "rev-parse", "HEAD")
    resumed, _ = start_feature(path, config, "TEST-42", None, None)
    assert all(entry.state == "ready" for entry in resumed.repos.values())
    assert git(directory / "core", "rev-parse", "HEAD") == core_head


def test_crash_after_branch_creation_before_progress_write(workspace, monkeypatch):
    path, config, sources = workspace
    original = features.atomic_write

    def crash(path, data):
        if data.get("repos", {}).get("core", {}).get("state") == "branch-created":
            raise SystemExit("simulated process death")
        return original(path, data)

    with monkeypatch.context() as patch:
        patch.setattr(features, "atomic_write", crash)
        with pytest.raises(SystemExit):
            start(workspace)
    directory = path.parent / ".workset/features/TEST-42"
    saved = read_feature(directory)
    assert saved.repos["core"].state == "pending"
    assert saved.repos["core"].base_commit
    assert Git(sources["core"]).branch_commit(saved.branch) == saved.repos["core"].base_commit
    resumed, _ = start_feature(path, config, "TEST-42", None, None)
    assert all(entry.state == "ready" for entry in resumed.repos.values())


def test_crash_after_worktree_creation_before_progress_write(workspace, monkeypatch):
    path, config, _ = workspace
    original = features.atomic_write

    def crash(path, data):
        if data.get("repos", {}).get("core", {}).get("state") == "ready":
            raise SystemExit("simulated process death")
        return original(path, data)

    with monkeypatch.context() as patch:
        patch.setattr(features, "atomic_write", crash)
        with pytest.raises(SystemExit):
            start(workspace)
    feature, directory = start_feature(path, config, "TEST-42", None, None)
    assert git(directory / "core", "branch", "--show-current") == feature.branch


@pytest.mark.parametrize("feature_id", ["../escape", "/absolute", "-bad", "a/b", ".", "", "x" * 65])
def test_invalid_feature_ids_are_rejected_without_writes(workspace, feature_id):
    path, config, _ = workspace
    with pytest.raises(WorksetError, match="Invalid workset ID"):
        start_feature(path, config, feature_id, "Feature", ["core"])
    assert not (path.parent / ".workset").exists()


def test_unexpected_directory_refused(workspace):
    path, _, _ = workspace
    directory = path.parent / ".workset/features/TEST-42"
    directory.mkdir(parents=True)
    (directory / "precious.txt").write_text("keep")
    with pytest.raises(WorksetError, match="without a manifest"):
        start(workspace)
    assert (directory / "precious.txt").read_text() == "keep"


def test_feature_directory_symlink_refused(workspace, tmp_path):
    path, _, _ = workspace
    root = path.parent / ".workset/features"
    root.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "TEST-42").symlink_to(outside, target_is_directory=True)
    with pytest.raises(WorksetError, match="escapes"):
        start(workspace)
    assert list(outside.iterdir()) == []


def test_tampered_manifest_paths_refused(workspace):
    path, config, _ = workspace
    feature, directory = start(workspace)
    feature.repos["core"].worktree = str(path.parent / "outside")
    atomic_write(directory / "feature.yaml", feature.model_dump())
    with pytest.raises(WorksetError, match="identity changed"):
        start_feature(path, config, "TEST-42", None, None)


def test_changed_remote_identity_refused(workspace):
    path, config, sources = workspace
    start(workspace)
    git(sources["core"], "remote", "set-url", "origin", str(path.parent / "other.git"))
    with pytest.raises(WorksetError, match="identity changed"):
        start_feature(path, config, "TEST-42", None, None)


def test_same_git_repo_cannot_be_selected_twice(workspace):
    path, config, _ = workspace
    config.repos["cells"] = config.repos["core"].model_copy()
    with pytest.raises(WorksetError, match="same Git repository"):
        start(workspace)
    assert not (path.parent / ".workset/features/TEST-42/feature.yaml").exists()


def test_missing_completed_worktree_is_not_recreated(workspace):
    path, config, sources = workspace
    _, directory = start(workspace)
    git(sources["core"], "worktree", "remove", str(directory / "core"))
    with pytest.raises(WorksetError, match="previously completed worktree is missing"):
        start_feature(path, config, "TEST-42", None, None)
    assert not (directory / "core").exists()


def test_worktree_on_another_branch_reports_unknown(workspace):
    path, config, _ = workspace
    feature, directory = start(workspace)
    git(directory / "core", "switch", "-c", "unexpected")
    assert local_status(feature)[0]["state"] == "unknown"
    with pytest.raises(WorksetError, match="different branch"):
        start_feature(path, config, "TEST-42", None, None)


def test_retry_rejects_changed_title_or_repo_selection(workspace):
    path, config, _ = workspace
    start(workspace)
    with pytest.raises(WorksetError, match="Title differs"):
        start_feature(path, config, "TEST-42", "Something else", None)
    with pytest.raises(WorksetError, match="Repositories differ"):
        start_feature(path, config, "TEST-42", None, ["core"])


def test_lock_contention_is_actionable(workspace):
    path, _, _ = workspace
    root = path.parent / ".workset/features"
    with feature_lock(root, "TEST-42"):
        with pytest.raises(WorksetError, match="Another operation"):
            start(workspace)
    # The lock file persists but does not prevent subsequent work.
    start(workspace)


def test_feature_root_inside_managed_repo_refused_before_lock(workspace):
    path, config, sources = workspace
    config.feature_root = "core/.workset/features"
    with pytest.raises(WorksetError, match="outside managed checkouts"):
        start(workspace)
    assert not (sources["core"] / ".workset").exists()


def test_upstream_counts_use_cached_refs(workspace):
    feature, directory = start(workspace)
    target = directory / "core"
    git(target, "branch", "--set-upstream-to=origin/main")
    (target / "committed.txt").write_text("one")
    git(target, "add", ".")
    git(target, "commit", "-m", "One ahead")
    row = local_status(feature)[0]
    assert row["upstream"] == "origin/main"
    assert row["ahead"] == 1
    assert row["behind"] == 0


def test_partial_branch_checked_out_elsewhere_is_refused(workspace, monkeypatch):
    path, config, sources = workspace
    original = Git.run

    def fail_add(self, *args, **kwargs):
        if args[:2] == ("worktree", "add"):
            raise WorksetError("injected failure")
        return original(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Git, "run", fail_add)
        with pytest.raises(WorksetError):
            start(workspace)
    elsewhere = path.parent / "elsewhere"
    git(sources["core"], "worktree", "add", str(elsewhere), "feat/TEST-42-my-feature")
    with pytest.raises(WorksetError, match="checked out elsewhere"):
        start_feature(path, config, "TEST-42", None, None)
    assert elsewhere.is_dir()


def test_source_subdirectory_rejected(workspace):
    _, config, sources = workspace
    child = sources["core"] / "subdir"
    child.mkdir()
    config.repos["core"].path = str(child)
    with pytest.raises(WorksetError, match="repository root"):
        start(workspace)
