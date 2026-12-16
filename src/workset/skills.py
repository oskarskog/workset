"""Install the bundled agent skill without overwriting local instructions."""

import os
import tempfile
from importlib.resources import files
from pathlib import Path

from workset.models import WorksetError


def bundled_skill() -> str:
    return (
        files("workset")
        .joinpath("resources", "skills", "workset", "SKILL.md")
        .read_text(encoding="utf-8")
    )


def skill_destination(root: Path) -> Path:
    """Validate even in dry-run, without creating directories or following skill symlinks."""
    directory = root.resolve()
    for component in (".agents", "skills", "workset"):
        directory = directory / component
        if directory.is_symlink():
            raise WorksetError(f"Refusing symlinked skill directory: {directory}")
        if directory.exists() and not directory.is_dir():
            raise WorksetError(f"Skill directory path is not a directory: {directory}")
    path = directory / "SKILL.md"
    if path.exists() or path.is_symlink():
        raise WorksetError(f"Refusing to overwrite existing skill: {path}")
    return path


def install_skill(root: Path, content: str) -> Path:
    path = skill_destination(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".SKILL.md.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        # Unlike replace(), link() fails if any entry already occupies the destination.
        # Readers only see the complete file, and local instructions are never replaced.
        os.link(temporary, path)
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return path
