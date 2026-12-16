"""Small Git adapter. Never invoke a shell or change the source checkout's branch."""

import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from workset.models import WorksetError


def redact(text: str) -> str:
    text = re.sub(r"(https?://)[^/\s@]+@", r"\1<redacted>@", text)
    return re.sub(r"\b(?:github_pat_|gh[pousr]_)[A-Za-z0-9_]+", "<redacted>", text)


def execute(args: list[str], cwd: Path | None = None, *, check: bool = True):
    try:
        result = subprocess.run(args, cwd=cwd, text=True, capture_output=True, check=False)
    except (OSError, ValueError) as exc:
        raise WorksetError(f"Cannot execute {args[0]}: {redact(str(exc))}") from exc
    if check and result.returncode:
        detail = redact(
            "\n".join(part for part in (result.stderr.strip(), result.stdout.strip()) if part)
        )
        raise WorksetError(f"{args[0]} failed: {detail or f'exit {result.returncode}'}")
    return result


def remote_identity(url: str, source: Path) -> str:
    """Credential-free identity, treating SSH and HTTPS GitHub remotes alike."""
    if "://" in url:
        parsed = urlsplit(url)
        if parsed.scheme == "file":
            return f"file:{Path(parsed.path).resolve()}"
        host = (parsed.hostname or "").lower()
        if not host:
            raise WorksetError("Remote URL has no hostname.")
        if parsed.port:
            host += f":{parsed.port}"
        return f"{host}/{parsed.path.strip('/').removesuffix('.git')}"
    scp = re.fullmatch(r"(?:[^/@:]+@)?([^/:]+):(.+)", url)
    if scp:
        return f"{scp[1].lower()}/{scp[2].strip('/').removesuffix('.git')}"
    return f"file:{(source / url).resolve()}"


class Git:
    def __init__(self, path: Path):
        self.path = path

    def run(self, *args: str, check: bool = True):
        return execute(["git", "-C", str(self.path), *args], check=check)

    def text(self, *args: str) -> str:
        return self.run(*args).stdout.strip()

    def validate(self) -> None:
        if not self.path.is_dir():
            raise WorksetError(f"Repository directory does not exist: {self.path}")
        if Path(self.text("rev-parse", "--show-toplevel")).resolve() != self.path.resolve():
            raise WorksetError(f"Expected a repository root, not a subdirectory: {self.path}")

    def common_dir(self) -> Path:
        return Path(self.text("rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()

    def remote(self, name: str) -> str:
        return remote_identity(self.text("remote", "get-url", name), self.path)

    def check_branch(self, branch: str) -> None:
        if branch == "HEAD" or branch.startswith("-"):
            raise WorksetError(f"Invalid branch name: {branch!r}")
        result = self.run("check-ref-format", "--branch", branch, check=False)
        if result.returncode:
            raise WorksetError(f"Invalid branch name: {branch!r}")

    def default_branch(self, remote: str, *, offline: bool) -> str:
        if not offline:
            output = self.text("ls-remote", "--symref", "--", remote, "HEAD")
            for line in output.splitlines():
                if line.startswith("ref: refs/heads/") and line.endswith("\tHEAD"):
                    return line.removeprefix("ref: refs/heads/").removesuffix("\tHEAD")
            raise WorksetError(
                f"Remote {remote} has no default branch; configure 'base' explicitly."
            )
        result = self.run("symbolic-ref", "--quiet", f"refs/remotes/{remote}/HEAD", check=False)
        if result.returncode:
            raise WorksetError("Default branch is not cached; set 'base' for an offline dry-run.")
        return result.stdout.strip().removeprefix(f"refs/remotes/{remote}/")

    def branch_commit(self, branch: str) -> str | None:
        ref = f"refs/heads/{branch}"
        result = self.run("show-ref", "--verify", "--quiet", ref, check=False)
        if result.returncode == 1:
            return None
        if result.returncode:
            raise WorksetError(f"Cannot inspect branch {branch} in {self.path}")
        return self.text("rev-parse", "--verify", ref)

    def worktrees(self) -> dict[Path, dict[str, str]]:
        output = self.run("worktree", "list", "--porcelain", "-z").stdout
        entries: dict[Path, dict[str, str]] = {}
        current: dict[str, str] = {}
        for field in output.split("\0"):
            if not field:
                if "worktree" in current:
                    entries[Path(current["worktree"]).resolve()] = current
                current = {}
            else:
                key, _, value = field.partition(" ")
                current[key] = value
        return entries

    def fetch_base(self, remote: str, base: str) -> str:
        target = f"refs/remotes/{remote}/{base}"
        self.run("fetch", "--no-tags", "--", remote, f"refs/heads/{base}:{target}")
        return self.text("rev-parse", "--verify", f"{target}^{{commit}}")
