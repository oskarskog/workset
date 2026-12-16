"""Workset's local-first command line interface."""

import json
import shlex
import shutil
from contextlib import nullcontext
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.table import Table
from rich.text import Text

from workset import __version__
from workset.features import get_feature, list_features, local_status, repo_details, start_feature
from workset.git import execute
from workset.github import api_pages, remote_status
from workset.models import RepoConfig, WorksetError, WorkspaceConfig, safe_component
from workset.publishing import push_feature
from workset.repositories import add_repo, remove_repo
from workset.skills import bundled_skill, install_skill, skill_destination
from workset.storage import anchored, atomic_write, config_lock, find_config, read_config

app = typer.Typer(
    no_args_is_help=True,
    help="Feature workspaces for multi-repository projects.",
    context_settings={"help_option_names": ["-h", "--help"]},
)
repo_app = typer.Typer(no_args_is_help=True, help="Manage repositories in the workspace config.")
feature_app = typer.Typer(
    no_args_is_help=True, help="Create, inspect and publish feature workspaces."
)
skill_app = typer.Typer(no_args_is_help=True, help="Manage the bundled agent skill.")
app.add_typer(repo_app, name="repo")
app.add_typer(feature_app, name="feature")
app.add_typer(skill_app, name="skill")
console = Console()
errors = Console(stderr=True)


def fail(exc: Exception) -> None:
    errors.print(f"Error: {exc}", markup=False)
    raise typer.Exit(1)


def version_callback(value: bool) -> None:
    if value:
        typer.echo(__version__)
        raise typer.Exit()


@app.callback()
def main(
    ctx: typer.Context,
    config: Annotated[
        Path | None, typer.Option("--config", "-c", help="Path to workset.yaml.")
    ] = None,
    version: Annotated[
        bool, typer.Option("--version", callback=version_callback, is_eager=True)
    ] = False,
):
    ctx.obj = {"config": config}


def configuration(ctx: typer.Context):
    path = find_config(ctx.obj["config"])
    return path, read_config(path)


@app.command()
def init(
    ctx: typer.Context,
    repo: Annotated[
        list[str], typer.Option("--repo", help="ALIAS=PATH; repeat for each existing checkout.")
    ],
    feature_root: Annotated[str, typer.Option(help="Relative to the configuration file.")] = (
        ".workset/features"
    ),
    include_skill: Annotated[
        bool,
        typer.Option(
            "--include-skill",
            help="Install the agent skill under .agents/skills/workset beside the config file.",
        ),
    ] = False,
    dry_run: bool = False,
):
    """Create configuration for existing clones. Never clone or fetch repositories."""
    try:
        path = (ctx.obj["config"] or Path.cwd() / "workset.yaml").expanduser().absolute()
        if path.exists() or path.is_symlink():
            raise WorksetError(f"Refusing to overwrite configuration: {path}")
        entries = {}
        for item in repo:
            alias, separator, value = item.partition("=")
            if not separator or not value:
                raise WorksetError("--repo must be ALIAS=PATH.")
            safe_component(alias)
            if alias in entries:
                raise WorksetError(f"Duplicate alias: {alias}")
            entries[alias] = RepoConfig(path=value)
        config = WorkspaceConfig(feature_root=feature_root, repos=entries)
        for alias in config.repos:
            repo_details(path, config, alias)
        skill_path = skill_destination(path.parent) if include_skill else None
        skill_content = bundled_skill() if include_skill else None
        if dry_run:
            typer.echo(json.dumps(config.model_dump(), indent=2))
            typer.echo(f"Would write {path}; no changes made.")
            if skill_path is not None:
                typer.echo(f"Would install agent skill at {skill_path}; no changes made.")
        else:
            atomic_write(path, config.model_dump())
            typer.echo(f"Created {path}")
            if skill_content is not None:
                try:
                    installed = install_skill(path.parent, skill_content)
                except (WorksetError, OSError) as exc:
                    raise WorksetError(
                        f"Configuration was created at {path}, but skill installation failed: {exc}"
                    ) from exc
                typer.echo(f"Installed agent skill at {installed}")
            typer.echo("Review remote/base settings before starting a workset.")
    except (WorksetError, ValueError, OSError) as exc:
        fail(exc)


@repo_app.command("add")
def add_repository(
    ctx: typer.Context,
    alias: Annotated[str, typer.Argument(help="Unique repository alias.")],
    path: Annotated[
        Path, typer.Argument(help="Existing checkout; relative to the current directory.")
    ],
    remote: str = "origin",
    base: Annotated[
        str | None, typer.Option(help="Base branch; otherwise use remote HEAD.")
    ] = None,
    github: Annotated[
        str | None, typer.Option(help="GitHub OWNER/REPO; normally inferred.")
    ] = None,
    dry_run: bool = False,
):
    """Add an existing local clone to the configuration. Never clone or fetch."""
    try:
        config_path = find_config(ctx.obj["config"])
        config = add_repo(
            config_path, alias, path, remote=remote, base=base, github=github, dry_run=dry_run
        )
        if dry_run:
            typer.echo(json.dumps(config.model_dump(), indent=2))
            typer.echo(f"Would add repository {alias} to {config_path}; no changes made.")
        else:
            typer.echo(f"Added repository {alias} ({config.repos[alias].path}) to {config_path}")
    except (WorksetError, ValueError, OSError) as exc:
        fail(exc)


@repo_app.command("remove")
def remove_repository(ctx: typer.Context, alias: str, dry_run: bool = False):
    """Remove an unused config entry, never its checkout, branches or worktrees."""
    try:
        config_path = find_config(ctx.obj["config"])
        config = remove_repo(config_path, alias, dry_run=dry_run)
        if dry_run:
            typer.echo(json.dumps(config.model_dump(), indent=2))
            typer.echo(f"Would remove repository {alias} from {config_path}; no changes made.")
        else:
            typer.echo(f"Removed repository {alias} from {config_path}; no Git resources deleted.")
    except (WorksetError, ValueError, OSError) as exc:
        fail(exc)


@repo_app.command("list")
def list_repositories(
    ctx: typer.Context,
    json_output: Annotated[bool, typer.Option("--json")] = False,
):
    """List configured repositories without inspecting clones or accessing the network."""
    try:
        path, config = configuration(ctx)
        rows = [
            {"alias": alias, **entry.model_dump(), "resolved_path": str(anchored(path, entry.path))}
            for alias, entry in config.repos.items()
        ]
        if json_output:
            typer.echo(json.dumps({"config": str(path), "repos": rows}, indent=2))
        else:
            console.print(Text(f"Configuration: {path}"))
            table = Table("Repo", "Path", "Remote", "Base", "GitHub")
            for alias, entry in config.repos.items():
                table.add_row(
                    *(
                        Text(value)
                        for value in (
                            alias,
                            entry.path,
                            entry.remote,
                            entry.base or "(remote default)",
                            entry.github or "(auto)",
                        )
                    )
                )
            console.print(table)
    except (WorksetError, OSError) as exc:
        fail(exc)


@skill_app.command("install")
def install_agent_skill(
    ctx: typer.Context,
    dry_run: Annotated[
        bool, typer.Option(help="Preview the skill path without creating files or directories.")
    ] = False,
):
    """Install the agent skill in an existing workspace without changing its configuration."""
    try:
        path, _ = configuration(ctx)
        destination = skill_destination(path.parent)
        content = bundled_skill()
        if dry_run:
            typer.echo(f"Would install agent skill at {destination}; no changes made.")
        else:
            installed = install_skill(path.parent, content)
            typer.echo(f"Installed agent skill at {installed}")
    except (WorksetError, OSError) as exc:
        fail(exc)


@app.command()
def doctor(
    ctx: typer.Context,
    github: Annotated[
        bool, typer.Option("--github", help="Also probe GitHub read access.")
    ] = False,
    json_output: Annotated[bool, typer.Option("--json")] = False,
):
    """Validate tools, configuration and source clones without modifying them."""
    try:
        path, config = configuration(ctx)
        result = {
            "config": str(path),
            "feature_root": str(anchored(path, config.feature_root)),
            "git": shutil.which("git"),
            "code": shutil.which("code"),
            "gh": shutil.which("gh"),
            "repos": [],
            "ok": True,
        }
        for alias in config.repos:
            row = {"repo": alias, "ok": True}
            try:
                git, identity = repo_details(path, config, alias)
                base = config.repos[alias].base
                if base:
                    git.check_branch(base)
                row.update(path=str(git.path), common_dir=str(git.common_dir()), remote=identity)
                if github:
                    repository = config.repos[alias].github
                    if repository is None and identity.startswith("github.com/"):
                        repository = identity.removeprefix("github.com/")
                    if repository is None:
                        raise WorksetError("No GitHub repository configured or inferred.")
                    api_pages(f"repos/{repository}")
                    row["github"] = "readable"
            except WorksetError as exc:
                row.update(ok=False, error=str(exc))
                result["ok"] = False
            result["repos"].append(row)
        if json_output:
            typer.echo(json.dumps(result, indent=2))
        else:
            typer.echo(f"Configuration: {path}")
            typer.echo(f"Feature root: {result['feature_root']}")
            for row in result["repos"]:
                typer.echo(
                    f"{'OK' if row['ok'] else 'FAIL'} {row['repo']}: "
                    f"{row.get('error', row.get('path', ''))}"
                )
            typer.echo(
                f"VS Code: {result['code'] or 'not found (feature open --print-path still works)'}"
            )
            typer.echo(f"GitHub CLI: {result['gh'] or 'not found (optional)'}")
            typer.echo(
                "Host/sandbox: source clones, Git common dirs and feature paths must all "
                "be shared at the same absolute paths. Host visibility cannot be proven here."
            )
        if not result["ok"]:
            raise typer.Exit(1)
    except (WorksetError, OSError) as exc:
        fail(exc)


@feature_app.command("list")
def list_feature_workspaces(
    ctx: typer.Context,
    json_output: Annotated[bool, typer.Option("--json")] = False,
):
    """List ongoing local worksets from manifests, including partially created ones."""
    try:
        path, config = configuration(ctx)
        rows = list_features(path, config)
        root = anchored(path, config.feature_root)
        if json_output:
            typer.echo(
                json.dumps(
                    {"config": str(path), "feature_root": str(root), "features": rows}, indent=2
                )
            )
        elif not rows:
            typer.echo(f"No ongoing features found in {root}.")
        else:
            console.print(Text(f"Feature root: {root}"))
            table = Table("Feature", "Title", "Repos", "Creation", "Created")
            for row in rows:
                created = row["created_at"]
                table.add_row(
                    *(
                        Text(value)
                        for value in (
                            row["id"],
                            row["title"] or "—",
                            ", ".join(row["repos"]) or "—",
                            row["creation"],
                            created.split("T", 1)[0] if created else "—",
                        )
                    )
                )
            console.print(table)
            typer.echo("Creation is recorded setup progress, not Git health or PR/release status.")
            for row in rows:
                if row["error"]:
                    errors.print(f"{row['id']}: {row['error']}", markup=False)
        if any(row["error"] for row in rows):
            raise typer.Exit(1)
    except (WorksetError, OSError) as exc:
        fail(exc)


@feature_app.command()
def start(
    ctx: typer.Context,
    feature_id: Annotated[str, typer.Argument(help="Local workset ID, e.g. FEATURE-42.")],
    title: str | None = None,
    repos: Annotated[str | None, typer.Option(help="Comma-separated configured aliases.")] = None,
    dry_run: Annotated[
        bool, typer.Option(help="Inspect a plan without fetching, writing or taking a lock.")
    ] = False,
):
    """Create isolated branches/worktrees, or safely resume a partial creation."""
    try:
        path = find_config(ctx.obj["config"])
        # Shared locks allow parallel starts but prevent config removal during creation.
        with nullcontext() if dry_run else config_lock(path, shared=True):
            config = read_config(path)
            aliases = [alias.strip() for alias in repos.split(",")] if repos is not None else None
            feature, directory = start_feature(
                path, config, feature_id, title, aliases, dry_run=dry_run
            )
        if dry_run:
            typer.echo(json.dumps(feature.model_dump(), indent=2))
            typer.echo(f"Would create/resume {directory}; no changes made.")
        else:
            typer.echo(f"Ready: {feature.id} · {feature.title}")
            typer.echo(f"Branch: {feature.branch}")
            typer.echo(f"Workspace: {directory / 'feature.code-workspace'}")
            typer.echo(
                "Open with: "
                + shlex.join(["workset", "--config", str(path), "feature", "open", feature.id])
            )
    except (WorksetError, ValidationError, OSError) as exc:
        fail(exc)


@feature_app.command()
def push(
    ctx: typer.Context,
    feature_id: str,
    repos: Annotated[
        str | None, typer.Option(help="Comma-separated feature repos; defaults to all.")
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option(help="Validate and preview locally without pushing or setting upstreams."),
    ] = False,
):
    """Push feature branches to origin and set their upstreams. Requires Git write access."""
    try:
        path = find_config(ctx.obj["config"])
        with nullcontext() if dry_run else config_lock(path, shared=True):
            config = read_config(path)
            aliases = [alias.strip() for alias in repos.split(",")] if repos is not None else None
            plans = push_feature(path, config, feature_id, aliases, dry_run=dry_run)
        if dry_run:
            typer.echo(json.dumps(plans, indent=2))
            typer.echo("Would push to origin HEAD and set upstreams; no changes made.")
        else:
            for plan in plans:
                if diagnostics := plan.get("diagnostics"):
                    errors.print(f"{plan['repo']}:\n{diagnostics}", markup=False)
                typer.echo(f"Pushed {plan['repo']}: {plan['branch']} (origin upstream verified).")
        for plan in plans:
            if plan["dirty"]:
                typer.echo(f"{plan['repo']}: uncommitted changes are not included in the push.")
    except (WorksetError, OSError) as exc:
        fail(exc)


@feature_app.command(name="open")
def open_feature(
    ctx: typer.Context,
    feature_id: str,
    print_path: Annotated[bool, typer.Option(help="Only print the workspace path.")] = False,
):
    """Open a completed workset in VS Code; never run repository tasks."""
    try:
        path, config = configuration(ctx)
        feature, directory = get_feature(path, config, feature_id)
        if any(row["state"] != "ready" for row in local_status(feature)):
            raise WorksetError(
                "Workset is incomplete or inconsistent; inspect 'workset feature status'."
            )
        workspace = directory / "feature.code-workspace"
        if workspace.is_symlink() or not workspace.is_file():
            raise WorksetError(
                "Workspace file missing/unsafe; rerun 'workset feature start' to repair it."
            )
        if print_path:
            typer.echo(str(workspace))
        else:
            code = shutil.which("code")
            if code is None:
                raise WorksetError(
                    "VS Code CLI not found; use --print-path or run open on the host."
                )
            execute([code, "--new-window", str(workspace)])
    except (WorksetError, OSError) as exc:
        fail(exc)


@feature_app.command()
def status(
    ctx: typer.Context,
    feature_id: str,
    github: Annotated[
        bool, typer.Option("--github", help="Read PR/check state using existing gh credentials.")
    ] = False,
    json_output: Annotated[bool, typer.Option("--json")] = False,
):
    """Show local state. No fetch, no authentication required unless --github is given."""
    try:
        path, config = configuration(ctx)
        feature, directory = get_feature(path, config, feature_id)
        rows = local_status(feature)
        if github:
            for row in rows:
                row["github"] = remote_status(feature, row["repo"])
                remote = row["github"]
                if remote["pr"]:
                    remote["matches_local_commit"] = (
                        row["commit"] == remote["pr"]["head"] and row["dirty"] is False
                    )
        result = {
            "id": feature.id,
            "title": feature.title,
            "branch": feature.branch,
            "directory": str(directory),
            "repos": rows,
            "tracking_refs_refreshed": False,
        }
        if json_output:
            typer.echo(json.dumps(result, indent=2))
        else:
            console.print(Text(f"{feature.id} · {feature.title}"))
            console.print(Text(feature.branch))
            table = Table()
            for heading in ("Repo", "Worktree", "Commits¹", "Upstream¹"):
                table.add_column(heading)
            if github:
                table.add_column("PR")
                table.add_column("Checks²")
            for row in rows:
                state = row["state"]
                if state == "ready":
                    state = "modified" if row["dirty"] else "clean"
                tracking = "not set"
                if row["upstream"]:
                    tracking = f"↑{row['ahead']} ↓{row['behind']}"
                commits = row["commits_since_base"]
                cells = [
                    row["repo"],
                    state,
                    "—" if commits is None else str(commits),
                    tracking if row["state"] == "ready" else "—",
                ]
                if github:
                    remote = row["github"]
                    pr = remote["state"]
                    if remote["pr"]:
                        pr = f"#{remote['pr']['number']} {pr}"
                        if remote["pr"]["draft"]:
                            pr += " (draft)"
                        if not remote["matches_local_commit"]:
                            pr += " ≠ local"
                    cells += [pr, remote["checks"]]
                table.add_row(*(Text(cell) for cell in cells))
            console.print(table)
            typer.echo("¹ Since recorded base / cached upstream refs; no fetch performed.")
            if github:
                typer.echo(
                    "² Check runs and commit statuses, not a mergeability or approval verdict."
                )
            for row in rows:
                for error in (row["error"], row.get("github", {}).get("error")):
                    if error:
                        errors.print(f"{row['repo']}: {error}", markup=False)
        if any(row["error"] for row in rows):
            raise typer.Exit(1)
    except (WorksetError, OSError) as exc:
        fail(exc)
