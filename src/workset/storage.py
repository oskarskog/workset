"""Configuration, atomic state writes and crash-releasing POSIX locks."""

import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

import yaml
from pydantic import ValidationError

from workset.models import Feature, WorksetError, WorkspaceConfig, safe_component


def load_yaml(path: Path) -> dict:
    try:
        value = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as exc:
        raise WorksetError(f"Cannot read {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise WorksetError(f"Expected a YAML mapping in {path}")
    return value


def find_config(explicit: Path | None, cwd: Path | None = None) -> Path:
    if explicit is not None:
        path = explicit.expanduser().resolve()
        if not path.is_file():
            raise WorksetError(f"Configuration not found: {path}")
        return path
    current = (cwd or Path.cwd()).resolve()
    for directory in (current, *current.parents):
        candidate = directory / "workset.yaml"
        if candidate.is_file():
            return candidate
    raise WorksetError("No workset.yaml found. Run 'workset init' or pass --config PATH.")


def read_config(path: Path) -> WorkspaceConfig:
    try:
        return WorkspaceConfig.model_validate(load_yaml(path))
    except ValidationError as exc:
        raise WorksetError(f"Invalid configuration in {path}: {exc}") from exc


def anchored(config_path: Path, value: str) -> Path:
    path = Path(value).expanduser()
    return (config_path.parent / path).resolve()


def feature_path(root: Path, feature_id: str) -> Path:
    try:
        safe_component(feature_id)
    except ValueError as exc:
        raise WorksetError(f"Invalid workset ID {feature_id!r}: {exc}") from exc
    candidate = root / feature_id
    if candidate.is_symlink() or candidate.resolve().parent != root.resolve():
        raise WorksetError(f"Feature path escapes configured feature root: {candidate}")
    return candidate


def atomic_write(path: Path, data: dict) -> None:
    """Replace a single file atomically; callers coordinate concurrent mutations."""
    if path.is_symlink():
        raise WorksetError(f"Refusing to overwrite symlink: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            if path.suffix == ".json" or path.suffix == ".code-workspace":
                json.dump(data, stream, indent=2)
                stream.write("\n")
            else:
                yaml.safe_dump(data, stream, sort_keys=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        Path(temporary).unlink(missing_ok=True)


def read_feature(directory: Path) -> Feature:
    path = directory / "feature.yaml"
    if path.is_symlink():
        raise WorksetError(f"Refusing symlinked manifest: {path}")
    try:
        feature = Feature.model_validate(load_yaml(path))
    except ValidationError as exc:
        raise WorksetError(f"Invalid feature manifest in {path}: {exc}") from exc
    if feature.id != directory.name:
        raise WorksetError(f"Manifest ID does not match directory: {directory}")
    return feature


@contextmanager
def config_lock(path: Path, *, shared: bool = False):
    """Serialize edits; feature operations share the lock while reading/using config."""
    try:
        import fcntl
    except ImportError as exc:
        raise WorksetError("This MVP requires macOS or Linux (POSIX file locks).") from exc
    lock_path = path.with_name(f".{path.name}.lock")
    if lock_path.is_symlink():
        raise WorksetError(f"Refusing symlinked configuration lock: {lock_path}")
    with lock_path.open("a") as stream:
        mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        try:
            fcntl.flock(stream, mode | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise WorksetError(
                f"Configuration is in use by another edit or feature operation: {path}"
            ) from exc
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


@contextmanager
def feature_lock(root: Path, feature_id: str):
    # flock releases on process exit, including crashes; lock files are intentionally retained.
    try:
        import fcntl
    except ImportError as exc:
        raise WorksetError("This MVP requires macOS or Linux (POSIX file locks).") from exc
    feature_path(root, feature_id)
    lock_dir = root / ".locks"
    if lock_dir.is_symlink():
        raise WorksetError(f"Refusing symlinked lock directory: {lock_dir}")
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / f"{feature_id}.lock"
    if lock_path.is_symlink():
        raise WorksetError(f"Refusing symlinked lock: {lock_path}")
    with lock_path.open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise WorksetError(f"Another operation is running for {feature_id}.") from exc
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)
