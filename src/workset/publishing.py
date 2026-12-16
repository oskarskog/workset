"""Explicit, non-force branch pushes. Git handles authentication; no GitHub API writes."""

import re
from contextlib import nullcontext
from pathlib import Path
from typing import NotRequired, TypedDict

from workset.features import get_feature, reconcile_repo
from workset.git import Git, redact, remote_identity
from workset.models import Feature, WorksetError, WorkspaceConfig
from workset.storage import feature_lock


class PushPlan(TypedDict):
    repo: str
    path: str
    branch: str
    commit: str
    target: str
    dirty: bool
    diagnostics: NotRequired[str]


def require_full_clone(git: Git, alias: str) -> None:
    """Git 2.40 lacks a portable no-lazy-fetch guarantee: refuse promisor metadata locally."""
    extension = git.run("config", "--get", "extensions.partialClone", check=False)
    promisors = git.run("config", "--bool", "--get-regexp", r"^remote\..*\.promisor$", check=False)
    if extension.returncode not in (0, 1) or promisors.returncode not in (0, 1):
        raise WorksetError(f"{alias}: cannot inspect partial-clone configuration.")
    pack_directory = Path(
        git.text("rev-parse", "--path-format=absolute", "--git-path", "objects/pack")
    )
    if (
        extension.returncode == 0
        or any(line.rsplit(" ", 1)[-1] == "true" for line in promisors.stdout.splitlines())
        or any(pack_directory.glob("*.promisor"))
    ):
        raise WorksetError(
            f"{alias}: partial/promisor clones are not supported by feature push or its preview. "
            "Use a full clone; planning must not lazily fetch missing objects."
        )


def require_tracking_mapping(git: Git, alias: str, branch: str) -> None:
    """Accept only canonical origin fetch mappings, without changing them or contacting origin."""
    result = git.run("config", "--get-all", "remote.origin.fetch", check=False)
    if result.returncode not in (0, 1):
        raise WorksetError(f"{alias}: cannot inspect origin fetch mapping.")
    mapped = False
    for spec in result.stdout.splitlines():
        source, separator, destination = spec.removeprefix("+").partition(":")
        if (
            not separator
            or not source.startswith("refs/heads/")
            or source.count("*") > 1
            or destination != "refs/remotes/origin/" + source.removeprefix("refs/heads/")
        ):
            raise WorksetError(
                f"{alias}: unsupported origin fetch mapping; cannot guarantee upstream tracking."
            )
        pattern = re.escape(source).replace(r"\*", ".*")
        mapped = mapped or re.fullmatch(pattern, f"refs/heads/{branch}") is not None
    if not mapped:
        raise WorksetError(
            f"{alias}: origin fetch mapping does not track the feature branch (for example, "
            "a single-branch clone). Configure an explicit canonical feature mapping "
            "or use a full clone; no fetch settings were changed."
        )


def verify_upstream(git: Git, plan: PushPlan) -> None:
    branch = plan["branch"]
    for key, expected in (("remote", "origin"), ("merge", f"refs/heads/{branch}")):
        value = git.run("config", "--get-all", f"branch.{branch}.{key}", check=False)
        if value.returncode != 0 or value.stdout.splitlines() != [expected]:
            raise WorksetError(f"branch.{branch}.{key} was not stored as {expected!r}.")
    expected_ref = f"refs/remotes/origin/{branch}"
    upstream = git.run("rev-parse", "--symbolic-full-name", "--verify", "@{upstream}", check=False)
    if upstream.returncode != 0 or upstream.stdout.strip() != expected_ref:
        raise WorksetError("The origin upstream cannot be resolved as a remote-tracking branch.")
    if git.text("rev-parse", "--verify", expected_ref) != plan["commit"]:
        raise WorksetError("The upstream tracking ref does not match the published commit.")


def plan_push(feature: Feature, alias: str) -> PushPlan:
    entry = feature.repos[alias]
    if entry.state != "ready":
        raise WorksetError(
            f"{alias}: worktree is incomplete; resume 'workset feature start' first."
        )
    git = Git(Path(entry.worktree))
    # Check metadata before reconciliation/status can read any promised objects.
    require_full_clone(git, alias)
    if reconcile_repo(feature, alias) != "ready":
        raise WorksetError(
            f"{alias}: worktree is incomplete; resume 'workset feature start' first."
        )
    if git.remote("origin") != entry.remote_identity:
        raise WorksetError(
            f"{alias}: origin differs from the recorded repository; refusing to push."
        )
    urls = git.text("remote", "get-url", "--push", "--all", "origin").splitlines()
    if len(urls) != 1:
        raise WorksetError(f"{alias}: origin must have exactly one push URL.")
    target = remote_identity(urls[0], git.path)
    if target != entry.remote_identity:
        raise WorksetError(f"{alias}: origin push URL differs from the recorded repository.")
    mirror = git.run("config", "--bool", "--get", "remote.origin.mirror", check=False)
    if mirror.returncode not in (0, 1):
        raise WorksetError(f"{alias}: cannot inspect origin mirror configuration.")
    if mirror.stdout.strip() == "true":
        raise WorksetError(f"{alias}: refusing to push to an origin configured as a mirror.")
    require_tracking_mapping(git, alias, feature.branch)
    return PushPlan(
        repo=alias,
        path=entry.worktree,
        branch=feature.branch,
        commit=git.text("rev-parse", "HEAD"),
        target=target,
        # Avoid index refreshes and nested partial-clone reads in submodule worktrees.
        dirty=bool(
            git.run(
                "--no-optional-locks", "status", "--ignore-submodules=all", "--porcelain=v1", "-z"
            ).stdout
        ),
    )


def push_feature(
    config_path: Path,
    config: WorkspaceConfig,
    feature_id: str,
    aliases: list[str] | None = None,
    *,
    dry_run: bool = False,
) -> list[PushPlan]:
    feature, directory = get_feature(config_path, config, feature_id)
    selected = list(feature.repos) if aliases is None else aliases
    if not selected or len(set(selected)) != len(selected):
        raise WorksetError("Select one or more distinct repository aliases.")
    for alias in selected:
        if alias not in feature.repos:
            raise WorksetError(f"Repository is not part of {feature_id}: {alias!r}")
    with nullcontext() if dry_run else feature_lock(directory.parent, feature_id):
        # Re-read after locking; start/recovery or another push may have just finished.
        feature, _ = get_feature(config_path, config, feature_id)
        plans = [plan_push(feature, alias) for alias in selected]
        if dry_run:
            return plans
        pushed: list[str] = []
        published: list[str] = []
        diagnostic_log: list[str] = []
        for index, plan in enumerate(plans):
            alias = plan["repo"]
            diagnostics = ""
            try:
                current = plan_push(feature, alias)
                if any(current[key] != plan[key] for key in ("commit", "branch", "path", "target")):
                    raise WorksetError("Worktree HEAD or push target changed after preflight.")
                git = Git(Path(plan["path"]))
                result = git.run(
                    "push",
                    "--set-upstream",
                    "--no-follow-tags",
                    "--recurse-submodules=no",
                    "origin",
                    "HEAD",
                )
                published.append(alias)
                diagnostics = redact(
                    "\n".join(
                        output.strip()
                        for output in (result.stdout, result.stderr)
                        if output.strip()
                    )
                )
                if diagnostics:
                    diagnostic_log.append(f"{alias}:\n{diagnostics}")
                verify_upstream(git, plan)
                plan["diagnostics"] = diagnostics
            except (WorksetError, OSError) as exc:
                remaining = [entry["repo"] for entry in plans[index + 1 :]]
                headline = (
                    f"Branch published for {alias}, but upstream setup failed: {exc}"
                    if alias in published
                    else f"Push failed for {alias}: {exc}"
                )
                raise WorksetError(
                    f"{headline}\n"
                    + (
                        "Git diagnostics:\n" + "\n".join(diagnostic_log) + "\n"
                        if diagnostic_log
                        else ""
                    )
                    + f"Completed: {', '.join(pushed) or 'none'}. "
                    f"Published (Git reported success): {', '.join(published) or 'none'}. "
                    f"Not attempted: {', '.join(remaining) or 'none'}.\n"
                    "No rollback was attempted. Verify remote state before retrying; "
                    "a failed request may have been accepted remotely. "
                    "Use an environment authorized to push; "
                    "do not broaden read-only sandbox credentials."
                ) from exc
            pushed.append(alias)
        return plans
