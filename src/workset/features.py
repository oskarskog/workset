"""Local feature lifecycle. Persist intent first, reconcile rather than roll back."""

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, TypedDict

from workset.git import Git
from workset.models import Feature, FeatureRepo, WorksetError, WorkspaceConfig
from workset.storage import (
    anchored,
    atomic_write,
    feature_lock,
    feature_path,
    read_feature,
)


def branch_name(feature_id: str, title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:50].rstrip("-")
    if not slug:
        raise WorksetError("Title must contain at least one ASCII letter or digit.")
    return f"feat/{feature_id}-{slug}"


def repo_details(config_path: Path, config: WorkspaceConfig, alias: str) -> tuple[Git, str]:
    if alias not in config.repos:
        raise WorksetError(f"Unknown repository: {alias}. Available: {', '.join(config.repos)}")
    entry = config.repos[alias]
    git = Git(anchored(config_path, entry.path))
    git.validate()
    identity = git.remote(entry.remote)
    if identity.startswith("github.com/") and entry.github is not None:
        if identity.removeprefix("github.com/").lower() != entry.github.lower():
            raise WorksetError(
                f"{alias}: configured GitHub repository differs from remote {entry.remote}. "
                "Fork mappings are not supported in this MVP."
            )
    return git, identity


def github_repo(identity: str, configured: str | None) -> str | None:
    return configured or (
        identity.removeprefix("github.com/") if identity.startswith("github.com/") else None
    )


def new_feature(
    config_path: Path,
    config: WorkspaceConfig,
    directory: Path,
    feature_id: str,
    title: str | None,
    aliases: list[str] | None,
    *,
    dry_run: bool,
) -> Feature:
    if not title or not title.strip():
        raise WorksetError("A new workset requires --title.")
    if not aliases:
        raise WorksetError("A new workset requires --repos (comma-separated repository aliases).")
    if len(set(aliases)) != len(aliases):
        raise WorksetError("Duplicate repository aliases in --repos.")
    if directory.exists():
        raise WorksetError(
            f"Directory exists without a manifest; refusing to adopt it: {directory}"
        )
    branch = branch_name(feature_id, title)
    entries: dict[str, FeatureRepo] = {}
    common_dirs: set[Path] = set()
    for alias in aliases:
        git, identity = repo_details(config_path, config, alias)
        entry = config.repos[alias]
        git.check_branch(branch)
        if git.branch_commit(branch) is not None:
            raise WorksetError(f"{alias}: branch {branch} already exists; refusing to adopt it.")
        common = git.common_dir()
        if common in common_dirs:
            raise WorksetError("Two aliases refer to the same Git repository.")
        common_dirs.add(common)
        target = directory / alias
        if target.resolve() in git.worktrees():
            raise WorksetError(f"Worktree is already registered at {target}")
        if entry.base:
            base = entry.base
            git.check_branch(base)
        elif dry_run:
            try:
                base = git.default_branch(entry.remote, offline=True)
            except WorksetError:
                base = "<remote-default; resolved at start>"
        else:
            base = git.default_branch(entry.remote, offline=False)
            git.check_branch(base)
        entries[alias] = FeatureRepo(
            source=str(git.path),
            common_dir=str(common),
            worktree=str(target),
            remote=entry.remote,
            remote_identity=identity,
            github=github_repo(identity, entry.github),
            base=base,
        )
    return Feature(
        id=feature_id,
        title=title.strip(),
        branch=branch,
        created_at=datetime.now(UTC).isoformat(),
        repos=entries,
    )


def validate_feature(
    config_path: Path, config: WorkspaceConfig, directory: Path, feature: Feature
) -> None:
    """Never trust paths or repository identity merely because a manifest contains them."""
    if feature.branch != branch_name(feature.id, feature.title):
        raise WorksetError("Manifest branch does not match the workset ID/title.")
    seen: set[Path] = set()
    for alias, entry in feature.repos.items():
        git, identity = repo_details(config_path, config, alias)
        git.check_branch(feature.branch)
        git.check_branch(entry.base)
        expected = directory / alias
        if (
            Path(entry.source) != git.path
            or Path(entry.common_dir) != git.common_dir()
            or Path(entry.worktree) != expected
            or expected.is_symlink()
            or expected.resolve().parent != directory.resolve()
            or entry.remote != config.repos[alias].remote
            or entry.remote_identity != identity
            or entry.github != github_repo(identity, config.repos[alias].github)
        ):
            raise WorksetError(
                f"{alias}: repository/path/remote identity changed; "
                "refusing to reuse this workset. "
                "Check configuration and shared host/sandbox paths."
            )
        common = git.common_dir()
        if common in seen:
            raise WorksetError("Two aliases refer to the same Git repository.")
        seen.add(common)
        configured_base = config.repos[alias].base
        if configured_base is not None and configured_base != entry.base:
            raise WorksetError(f"{alias}: configured base differs from recorded base {entry.base}.")
        if entry.state != "pending" and entry.base_commit is None:
            raise WorksetError(f"{alias}: progressed manifest is missing its starting commit.")


def reconcile_repo(feature: Feature, alias: str) -> str:
    """Return missing/branch/ready, rejecting ambiguous partial resources."""
    entry = feature.repos[alias]
    git = Git(Path(entry.source))
    path = Path(entry.worktree)
    trees = git.worktrees()
    registered = trees.get(path.resolve())
    commit = git.branch_commit(feature.branch)
    others = [
        location
        for location, tree in trees.items()
        if tree.get("branch") == f"refs/heads/{feature.branch}" and location != path.resolve()
    ]
    if others:
        raise WorksetError(f"{alias}: feature branch is checked out elsewhere: {others[0]}")
    if registered:
        if not path.is_dir() or registered.get("branch") != f"refs/heads/{feature.branch}":
            raise WorksetError(f"{alias}: registered worktree is missing or on a different branch.")
        target_git = Git(path)
        target_git.validate()
        if target_git.common_dir() != Path(entry.common_dir):
            raise WorksetError(f"{alias}: worktree belongs to another repository.")
        if target_git.text("symbolic-ref", "--quiet", "HEAD") != f"refs/heads/{feature.branch}":
            raise WorksetError(f"{alias}: worktree branch does not match the manifest.")
        if entry.base_commit is None:
            raise WorksetError(f"{alias}: worktree exists without recorded creation intent.")
        return "ready"
    if path.exists() or path.is_symlink():
        raise WorksetError(
            f"{alias}: unexpected unregistered directory at {path}; not touching it."
        )
    if entry.state == "ready":
        raise WorksetError(f"{alias}: previously completed worktree is missing; not recreating it.")
    if commit is not None:
        if entry.base_commit is None or commit != entry.base_commit:
            raise WorksetError(f"{alias}: partial branch differs from recorded starting commit.")
        return "branch"
    if entry.state == "branch-created":
        raise WorksetError(f"{alias}: previously created branch is missing; not recreating it.")
    return "missing"


def write_workspace(directory: Path, feature: Feature) -> Path:
    path = directory / "feature.code-workspace"
    if path.is_symlink():
        raise WorksetError(f"Refusing symlinked workspace file: {path}")
    if not path.exists():
        atomic_write(path, {"folders": [{"name": alias, "path": alias} for alias in feature.repos]})
    return path


def start_feature(
    config_path: Path,
    config: WorkspaceConfig,
    feature_id: str,
    title: str | None,
    aliases: list[str] | None,
    *,
    dry_run: bool = False,
) -> tuple[Feature, Path]:
    root = anchored(config_path, config.feature_root)
    directory = feature_path(root, feature_id)
    # Reject bad layouts before taking a lock (which itself creates directories).
    for alias, configured_repo in config.repos.items():
        source = anchored(config_path, configured_repo.path)
        if root.is_relative_to(source):
            raise WorksetError(
                f"Feature root must be outside managed checkouts; it is inside {alias}: {root}"
            )

    def prepare() -> Feature:
        if (directory / "feature.yaml").exists():
            feature = read_feature(directory)
            validate_feature(config_path, config, directory, feature)
            if title is not None and title.strip() != feature.title:
                raise WorksetError("Title differs from the existing manifest.")
            if aliases is not None and set(aliases) != set(feature.repos):
                raise WorksetError("Repositories differ from the existing manifest.")
            # Validate the complete plan before making further changes.
            for alias in feature.repos:
                reconcile_repo(feature, alias)
            return feature
        return new_feature(
            config_path, config, directory, feature_id, title, aliases, dry_run=dry_run
        )

    if dry_run:
        return prepare(), directory

    with feature_lock(root, feature_id):
        feature = prepare()
        manifest = directory / "feature.yaml"
        if not manifest.exists():
            atomic_write(manifest, feature.model_dump())
        try:
            for alias, entry in feature.repos.items():
                git = Git(Path(entry.source))
                actual = reconcile_repo(feature, alias)
                if actual == "ready":
                    if entry.state != "ready":
                        entry.state = "ready"
                        atomic_write(manifest, feature.model_dump())
                    continue
                if entry.base_commit is None:
                    entry.base_commit = git.fetch_base(entry.remote, entry.base)
                    atomic_write(manifest, feature.model_dump())
                if actual == "missing":
                    # No hooks are invoked by `git branch`; worktree hooks retain Git's behavior.
                    git.run("branch", "--", feature.branch, entry.base_commit)
                    entry.state = "branch-created"
                    atomic_write(manifest, feature.model_dump())
                git.run("worktree", "add", "--", entry.worktree, feature.branch)
                entry.state = "ready"
                atomic_write(manifest, feature.model_dump())
            write_workspace(directory, feature)
        except (WorksetError, OSError) as exc:
            raise WorksetError(
                f"{exc}\nStopped {feature_id}; resources were retained. "
                f"Fix the problem and rerun 'workset feature start {feature_id}'."
            ) from exc
        return feature, directory


def get_feature(config_path: Path, config: WorkspaceConfig, feature_id: str):
    directory = feature_path(anchored(config_path, config.feature_root), feature_id)
    feature = read_feature(directory)
    validate_feature(config_path, config, directory, feature)
    return feature, directory


class FeatureSummary(TypedDict):
    id: str
    title: str | None
    branch: str | None
    created_at: str | None
    directory: str
    repos: dict[str, Literal["pending", "branch-created", "ready"]]
    creation: Literal["ready", "incomplete", "unknown"]
    error: str | None


def list_features(config_path: Path, config: WorkspaceConfig) -> list[FeatureSummary]:
    """List recorded worksets, not Git health or delivery status; never follow entry symlinks."""
    root = anchored(config_path, config.feature_root)
    if not root.exists():
        return []
    if not root.is_dir():
        raise WorksetError(f"Feature root is not a directory: {root}")
    summaries: list[FeatureSummary] = []
    for directory in sorted(root.iterdir()):
        if directory.name == ".locks":
            continue
        if not directory.is_symlink() and not directory.is_dir():
            continue
        summary: FeatureSummary = {
            "id": directory.name,
            "title": None,
            "branch": None,
            "created_at": None,
            "directory": str(directory),
            "repos": {},
            "creation": "unknown",
            "error": None,
        }
        try:
            checked = feature_path(root, directory.name)
            feature = read_feature(checked)
            summary["title"] = feature.title
            summary["branch"] = feature.branch
            summary["created_at"] = feature.created_at
            summary["repos"] = {alias: entry.state for alias, entry in feature.repos.items()}
            summary["creation"] = (
                "ready"
                if all(entry.state == "ready" for entry in feature.repos.values())
                else "incomplete"
            )
        except (WorksetError, OSError) as exc:
            summary["error"] = str(exc)
        summaries.append(summary)
    return summaries


def local_status(feature: Feature) -> list[dict]:
    results = []
    for alias, entry in feature.repos.items():
        row = {
            "repo": alias,
            "path": entry.worktree,
            "branch": feature.branch,
            "base": entry.base,
            "base_commit": entry.base_commit,
            "state": "unknown",
            "dirty": None,
            "commit": None,
            "commits_since_base": None,
            "upstream": None,
            "ahead": None,
            "behind": None,
            "error": None,
        }
        try:
            row["state"] = reconcile_repo(feature, alias)
            if row["state"] == "ready":
                git = Git(Path(entry.worktree))
                row["dirty"] = bool(git.run("status", "--porcelain=v1", "-z").stdout)
                row["commit"] = git.text("rev-parse", "HEAD")
                row["commits_since_base"] = int(
                    git.text("rev-list", "--count", f"{entry.base_commit}..HEAD")
                )
                upstream = git.run(
                    "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}", check=False
                )
                if upstream.returncode == 0:
                    row["upstream"] = upstream.stdout.strip()
                    behind, ahead = git.text(
                        "rev-list", "--left-right", "--count", "@{upstream}...HEAD"
                    ).split()
                    row["ahead"], row["behind"] = int(ahead), int(behind)
        except (WorksetError, ValueError) as exc:
            row["state"] = "unknown"
            row["error"] = str(exc)
        results.append(row)
    return results
