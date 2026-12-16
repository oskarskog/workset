import json

import pytest

from workset.features import start_feature
from workset.git import Git
from workset.storage import atomic_write


def record_feature(
    workspace, feature_id="FEATURE-1", title="Example", *, pending=False, repos=None
):
    path, config, _ = workspace
    feature, directory = start_feature(
        path, config, feature_id, title, repos or ["core"], dry_run=pending
    )
    if pending:
        atomic_write(directory / "feature.yaml", feature.model_dump())
    return feature, directory


def test_empty_feature_list_does_not_create_resources(workspace, cli):
    path, _, _ = workspace
    before = set(path.parent.iterdir())
    result = cli(path, "feature", "list")
    assert result.exit_code == 0, result.output
    assert "No ongoing features found" in result.output
    result = cli(path, "feature", "list", "--json")
    assert result.exit_code == 0, result.output
    listing = json.loads(result.stdout)
    assert listing["features"] == []
    assert listing["config"] == str(path)
    assert listing["feature_root"] == str(path.parent / ".workset/features")
    assert set(path.parent.iterdir()) == before


def test_list_features_is_sorted_and_preserves_metadata(workspace, cli):
    path, _, _ = workspace
    second, second_directory = record_feature(workspace, "Z-2", "Second")
    first, first_directory = record_feature(workspace, "A-1", "First", repos=["core", "cells"])
    before = {
        directory: (directory / "feature.yaml").read_bytes()
        for directory in (first_directory, second_directory)
    }
    result = cli(path, "feature", "list", "--json")
    assert result.exit_code == 0, result.output
    rows = json.loads(result.stdout)["features"]
    assert [row["id"] for row in rows] == [first.id, second.id]
    assert rows[0] == {
        "id": first.id,
        "title": first.title,
        "branch": first.branch,
        "created_at": first.created_at,
        "directory": str(first_directory),
        "repos": {"core": "ready", "cells": "ready"},
        "creation": "ready",
        "error": None,
    }
    result = cli(path, "feature", "list")
    assert result.exit_code == 0, result.output
    assert "First" in result.output
    assert "Second" in result.output
    assert "Creation" in result.output
    assert "not Git health" in result.output
    for directory, content in before.items():
        assert (directory / "feature.yaml").read_bytes() == content


def test_partial_creation_is_included(workspace, cli):
    path, _, sources = workspace
    feature, directory = record_feature(workspace, pending=True, repos=["core", "cells"])
    feature.repos["core"].state = "branch-created"
    feature.repos["core"].base_commit = Git(sources["core"]).text("rev-parse", "HEAD")
    atomic_write(directory / "feature.yaml", feature.model_dump())
    result = cli(path, "feature", "list", "--json")
    assert result.exit_code == 0, result.output
    row = json.loads(result.stdout)["features"][0]
    assert row["creation"] == "incomplete"
    assert row["repos"] == {"core": "branch-created", "cells": "pending"}
    assert row["error"] is None


def test_list_features_uses_no_git_or_github_even_with_unavailable_clones(
    workspace, cli, monkeypatch
):
    path, _, sources = workspace
    feature, _ = record_feature(workspace)
    sources["core"].rename(path.parent / "unavailable-core")
    before = path.read_bytes()

    def forbidden(*args, **kwargs):
        pytest.fail("feature list must not inspect Git or contact GitHub")

    monkeypatch.setattr(Git, "run", forbidden)
    monkeypatch.setattr("workset.cli.remote_status", forbidden)
    monkeypatch.setattr("workset.cli.api_pages", forbidden)
    result = cli(path, "feature", "list", "--json")
    assert result.exit_code == 0, result.output
    row = json.loads(result.stdout)["features"][0]
    assert row["id"] == feature.id
    assert row["creation"] == "ready"  # Recorded setup, explicitly not a health check.
    assert path.read_bytes() == before
    assert not path.with_name(f".{path.name}.lock").exists()


def test_feature_list_uses_configured_root_from_another_cwd(workspace, cli, monkeypatch):
    path, config, _ = workspace
    config.feature_root = "custom feature root"
    atomic_write(path, config.model_dump())
    feature, directory = record_feature(workspace, pending=True)
    elsewhere = path.parent / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    result = cli(path, "feature", "list", "--json")
    assert result.exit_code == 0, result.output
    listing = json.loads(result.stdout)
    assert listing["feature_root"] == str(directory.parent)
    assert listing["features"][0]["id"] == feature.id
    assert not (elsewhere / ".workset").exists()


def test_feature_list_ignores_locks_and_loose_files(workspace, cli):
    path, _, _ = workspace
    root = path.parent / ".workset/features"
    (root / ".locks").mkdir(parents=True)
    (root / ".locks/FEATURE-1.lock").write_text("")
    (root / "README.txt").write_text("Not a feature")
    result = cli(path, "feature", "list", "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["features"] == []


@pytest.mark.parametrize(
    "kind",
    [
        "invalid",
        "missing",
        "id-mismatch",
        "manifest-symlink",
        "dir-symlink",
        "dangling-symlink",
        "invalid-ID",
        "unreadable",
    ],
)
def test_bad_entries_are_reported_without_hiding_valid_features(workspace, cli, monkeypatch, kind):
    path, _, _ = workspace
    good, good_directory = record_feature(workspace)
    root = good_directory.parent
    bad = root / ("INVALID.ID" if kind == "invalid-ID" else "BAD-1")
    outside = path.parent / "outside"
    outside.mkdir()
    protected = outside / "feature.yaml"
    protected.write_text("Never read or change this")
    if kind == "dir-symlink":
        bad.symlink_to(outside, target_is_directory=True)
    elif kind == "dangling-symlink":
        bad.symlink_to(outside / "missing", target_is_directory=True)
    else:
        bad.mkdir()
        if kind == "invalid":
            (bad / "feature.yaml").write_text("invalid: true\n")
        elif kind == "id-mismatch":
            atomic_write(bad / "feature.yaml", good.model_dump())
        elif kind == "manifest-symlink":
            (bad / "feature.yaml").symlink_to(protected)
    from workset import features

    original_read = features.read_feature
    read_paths = []

    def checked_read(directory):
        assert directory.resolve().parent == root
        read_paths.append(directory)
        if kind == "unreadable" and directory == bad:
            raise PermissionError("Injected unreadable manifest")
        return original_read(directory)

    monkeypatch.setattr(features, "read_feature", checked_read)
    result = cli(path, "feature", "list", "--json")
    assert result.exit_code == 1, result.output
    rows = {row["id"]: row for row in json.loads(result.stdout)["features"]}
    assert rows[good.id]["creation"] == "ready"
    assert rows[bad.name]["creation"] == "unknown"
    assert rows[bad.name]["error"]
    assert rows[bad.name]["repos"] == {}
    assert protected.read_text() == "Never read or change this"
    if kind in {"dir-symlink", "dangling-symlink", "invalid-ID"}:
        assert bad not in read_paths
    result = cli(path, "feature", "list")
    assert result.exit_code == 1
    assert "unknown" in result.stdout
    assert bad.name in result.stderr


def test_feature_root_must_be_directory(workspace, cli):
    path, config, _ = workspace
    config.feature_root = "not-a-directory"
    atomic_write(path, config.model_dump())
    (path.parent / config.feature_root).write_text("Keep")
    result = cli(path, "feature", "list")
    assert result.exit_code == 1
    assert "Feature root is not a directory" in result.output
    assert (path.parent / config.feature_root).read_text() == "Keep"
