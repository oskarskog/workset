"""Local-only configuration edits. Never clone, fetch, or remove Git resources."""

import os
from contextlib import nullcontext
from pathlib import Path

from workset.features import repo_details
from workset.git import Git
from workset.models import RepoConfig, WorksetError, WorkspaceConfig, safe_component
from workset.storage import anchored, atomic_write, config_lock, read_config, read_feature


def add_repo(
    config_path: Path,
    alias: str,
    source: Path,
    *,
    remote: str = "origin",
    base: str | None = None,
    github: str | None = None,
    dry_run: bool = False,
) -> WorkspaceConfig:
    safe_component(alias)
    source = source.expanduser().resolve()
    entry = RepoConfig(
        path=os.path.relpath(source, config_path.parent), remote=remote, base=base, github=github
    )
    with nullcontext() if dry_run else config_lock(config_path):
        config = read_config(config_path)
        if alias in config.repos:
            raise WorksetError(f"Repository alias already configured: {alias}")
        proposed = config.model_copy(deep=True)
        proposed.repos[alias] = entry
        git, identity = repo_details(config_path, proposed, alias)
        if base is not None:
            git.check_branch(base)
        common = git.common_dir()
        for existing_alias, existing in config.repos.items():
            existing_path = anchored(config_path, existing.path)
            if existing_path == source:
                raise WorksetError(f"Repository is already configured as {existing_alias}.")
            existing_git = Git(existing_path)
            try:
                existing_common = existing_git.common_dir()
            except WorksetError:
                # An unavailable old clone should not prevent adding a different one.
                continue
            if existing_common == common:
                raise WorksetError(
                    f"The same Git repository is already configured as {existing_alias}."
                )
            try:
                existing_identity = existing_git.remote(existing.remote)
            except WorksetError:
                continue
            if existing_identity == identity:
                raise WorksetError(
                    f"The same remote repository is already configured as {existing_alias}."
                )
        root = anchored(config_path, config.feature_root)
        if root.is_relative_to(source) or root.is_relative_to(common):
            raise WorksetError(
                "Feature root must be outside the new checkout and its Git metadata."
            )
        if not dry_run:
            atomic_write(config_path, proposed.model_dump())
        return proposed


def referencing_features(config_path: Path, config: WorkspaceConfig, alias: str) -> list[str]:
    """Fail closed when feature ownership cannot be checked; do not inspect Git state."""
    root = anchored(config_path, config.feature_root)
    if not root.exists():
        return []
    if not root.is_dir():
        raise WorksetError(f"Feature root is not a directory: {root}")
    references = []
    for directory in sorted(root.iterdir()):
        if directory.name == ".locks":
            continue
        if directory.is_symlink():
            raise WorksetError(f"Cannot safely inspect symlinked feature entry: {directory}")
        if not directory.is_dir():
            continue
        try:
            feature = read_feature(directory)
        except WorksetError as exc:
            raise WorksetError(f"Cannot check repository usage in {directory}: {exc}") from exc
        if alias in feature.repos:
            references.append(feature.id)
    return references


def remove_repo(config_path: Path, alias: str, *, dry_run: bool = False) -> WorkspaceConfig:
    safe_component(alias)
    with nullcontext() if dry_run else config_lock(config_path):
        config = read_config(config_path)
        if alias not in config.repos:
            raise WorksetError(f"Repository alias is not configured: {alias}")
        if len(config.repos) == 1:
            raise WorksetError("Cannot remove the last configured repository.")
        references = referencing_features(config_path, config, alias)
        if references:
            raise WorksetError(
                f"Cannot remove {alias}; referenced by feature worksets: {', '.join(references)}. "
                "Keep it configured until those worksets have been retired."
            )
        proposed = config.model_copy(deep=True)
        del proposed.repos[alias]
        if not dry_run:
            atomic_write(config_path, proposed.model_dump())
        return proposed
