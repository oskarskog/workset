---
name: workset
description: Use Workset to manage feature branches and isolated worktrees across multiple repositories. Use when starting or resuming cross-repository feature work, locating a feature workspace, or inspecting its local and GitHub status.
---

# Workset

Workset groups related Git worktrees into a feature workspace. Each repository
keeps its own branch, history, tests and PR. Workset does not automatically connect
runtime dependencies between repositories.

This skill is installed by `workset init --include-skill` under
`.agents/skills/workset/` beside the configuration file. For an existing workspace,
`workset skill install` installs it without changing the configuration. Both methods
refuse to overwrite existing skills; `--dry-run` previews without writing.

## Locate the configuration and check capabilities

1. Locate `workset.yaml` in the workspace or its ancestors. Read it to identify
   repository aliases, source paths, remotes, and the feature root. Relative paths
   are anchored to the configuration file, not the current directory.
2. Use an explicit absolute `--config` path in commands, especially after changing
   into a worktree. Do not initialize a second configuration just because discovery
   fails from a particular directory.
3. Check `workset --version` and `workset --help`. Use `workset doctor` to validate
   local repositories. Add `--github` only when remote read access is needed.

CLI output (including help and errors) is plain text without colors or box borders.
Use `--json` where available for structured data rather than parsing aligned columns.

In the examples below, set `WORKSET_CONFIG` to the actual absolute configuration
path. IDs, titles and repository aliases are illustrative; resolve them from the
user's task and configuration before executing commands.

```bash
workset --config "$WORKSET_CONFIG" doctor
workset --config "$WORKSET_CONFIG" doctor --github
```

If `workset` is not on PATH, try a fresh login shell. An available source checkout
can also be run with `uv run --project /path/to/workset workset ...`. Do not change
credentials, install tools, or rewrite remotes merely to make a diagnostic pass.

## Manage configured repositories

Use `workset --config "$WORKSET_CONFIG" repo list` (or `--json`) to inspect
configured aliases and paths. This reads configuration only, not clone health.

When the user asks to change the repository set:

```bash
workset --config "$WORKSET_CONFIG" repo add docs ./docs --dry-run
workset --config "$WORKSET_CONFIG" repo add docs ./docs
workset --config "$WORKSET_CONFIG" repo remove docs --dry-run
workset --config "$WORKSET_CONFIG" repo remove docs
```

The `repo add` checkout path is relative to the current directory and is stored
relative to the config. Optional `--remote`, `--base` and `--github` override the
new entry. Addition validates locally without fetching or cloning. Removal only
edits config; it refuses the last repo or aliases used by existing feature
manifests. Do not edit manifests to bypass this check. Dry-run makes no changes;
actual config edits preserve values but rewrite YAML comments/formatting.

## Find ongoing features

```bash
workset --config "$WORKSET_CONFIG" feature list
workset --config "$WORKSET_CONFIG" feature list --json
```

This reads local manifests only; it does not inspect Git or query GitHub. All
recorded worksets remain listed until retired, including partial creations; there
is no completed/archive lifecycle state yet. `ready` means recorded setup progress,
not Git health or delivery. Unknown entries have errors and make the command exit
nonzero; do not silently ignore them. Use `feature status <ID>` to inspect a selected
feature before resuming it instead of guessing its ID or creating a duplicate.

## Start a feature

Before creating resources:

- Establish the feature ID, title and affected repositories. Ask if the task does
  not provide enough information; do not guess which feature existing work belongs to.
- Include only repositories that actually need changes. Do not create branches
  across every configured repository by default.
- Check whether a manifest already exists at `<feature_root>/<ID>/feature.yaml`.
  If it does, inspect status and resume it rather than inventing another ID.
- Inspect configured remotes and bases. Do not assume the default branch is `main`.
  Existing branches cannot be silently adopted, and fork mappings are unsupported.

Preview creation first:

```bash
workset --config "$WORKSET_CONFIG" feature start FEATURE-42 \
  --title "User preferences" --repos api,web,docs --dry-run
```

Dry-run performs no fetch or writes. It may show an unresolved default branch if
remote HEAD is not cached; it does not guarantee network operations will succeed.

When resource creation is authorized and the plan is correct:

```bash
(umask 077; workset --config "$WORKSET_CONFIG" feature start FEATURE-42 \
  --title "User preferences" --repos api,web,docs)
```

Use a restrictive umask because the current MVP otherwise creates directories
with ambient permissions, potentially exposing copies of private source contents.
A restrictive umask does not repair existing accessible directories. Inspect them
and report concerns; do not silently chmod shared storage.

`feature start` fetches base branches and creates local resources, but does not push,
stage, commit, or switch the original checkouts' branches. It runs Git with normal
hook/filter behavior: only use trusted clones and configuration.

## Work in the feature worktrees

```bash
workset --config "$WORKSET_CONFIG" feature status FEATURE-42 --json
workset --config "$WORKSET_CONFIG" feature open FEATURE-42 --print-path
```

- Use the `repos[].path` values from status to locate worktrees. Edit and run tests
  there, not in the original clones or another feature's worktrees.
- Read each target repository's `AGENTS.md` and applicable project instructions
  before editing. A workset does not override repository-specific guidance.
- Keep commits repository-specific and follow the user's commit policy. Local
  commits do not require GitHub write permissions; do not auto-commit without authorization.
- Use `feature open FEATURE-42` to launch VS Code when requested and available. Opening
  workspace files is not sanitization; preserve normal VS Code trust precautions.
- Explicitly configure local package paths, template refs, service endpoints or
  image versions using each project's supported mechanisms. Matching branch names
  alone do not select each other's changes.
- Test each changed repo and the relevant cross-repo flow. Do not claim Workset
  provides integration-test execution or reproducibility evidence in this version.

## Inspect status and recover

```bash
workset --config "$WORKSET_CONFIG" feature status FEATURE-42
workset --config "$WORKSET_CONFIG" feature status FEATURE-42 --github
```

Local status requires no token and does not fetch. Ahead/behind counts use cached
upstream refs. A new branch may have no upstream. GitHub failures mean **unknown**,
not "no PR" or "checks passed". Check results are not a merge-readiness verdict.

On partial creation failure:

1. Read the error and inspect status and the manifest. Existing resources are retained.
2. Resolve the specific cause without discarding user work.
3. Resume the same recorded intent:

   ```bash
   workset --config "$WORKSET_CONFIG" feature start FEATURE-42
   ```

Do not hand-edit manifests to bypass identity checks, delete unexpected paths,
prune Git metadata, or recreate missing completed worktrees automatically. Do not
reset, stash, rebase, force-push, or remove branches/worktrees as a recovery shortcut.
Report ownership or path mismatches and ask for a decision if needed. Lock files
normally remain after use; their existence alone does not mean a lock is held.

## Push feature branches

Only when the user authorizes publishing, and from an environment with Git write
access:

```bash
workset --config "$WORKSET_CONFIG" feature push FEATURE-42 --dry-run
workset --config "$WORKSET_CONFIG" feature push FEATURE-42
# Or select feature repositories explicitly:
workset --config "$WORKSET_CONFIG" feature push FEATURE-42 --repos api,web
```

This pushes existing commits with `origin HEAD` and sets feature upstreams. It
never stages/commits, force-pushes, or creates PRs. Uncommitted changes stay local.
The default is all feature repos. Origins must match the recorded repository and
have one matching push URL; mirror/fork targets are refused. Push/preview reject
partial/promisor clones to avoid lazy fetches on supported Git versions. Planning
skips submodule worktrees, so their uncommitted changes are not checked. Canonical
origin fetch mappings must cover the feature branch; unsupported/narrow mappings
are refused without being widened. Dry-run is local and cannot prove write access.

After Git exits zero, Workset verifies upstream config/resolution and the tracking
commit, and preserves sanitized Git diagnostics. If a branch is published but
tracking fails, the command exits nonzero and reports that distinction. Later
repos are not attempted; earlier pushes are not rolled back. Never delete Git
config locks automatically. A failed request may still have been accepted by the
remote; inspect before retrying.
Do not use the read-only sandbox credential to attempt publishing or broaden its
permissions; report the host-side command instead.

## Publishing and security boundaries

The MVP provides workspace-level `init` and `doctor`, `repo add/list/remove`,
`feature list/start/open/status/push`, and `skill install`. Use `workset <group> --help` to
inspect a group's commands; do not use the former flat command names. It does **not**
provide `publish`, tracker synchronization, integration adapters, or cleanup.
Do not invent commands for these operations.

- Respect the current environment's authorization and credential limits. With a
  read-only sandbox token, prepare local changes and report the host-side publishing
  steps; do not try to obtain write access or bypass the restriction.
- Use `feature push`, manual Git pushes, or PR creation via `gh` only when explicitly
  authorized in an environment that permits writes. Never embed tokens in commands, manifests or logs.
- Shared host/sandbox worktrees require source clones, Git common directories and
  worktrees to be accessible at the same absolute paths. Clone-mode sandboxes need
  an explicit commit transfer; sharing a manifest is insufficient.
- Shared writable `.git` metadata is not isolation from an untrusted sandbox.
  Hooks/configuration and workspace settings can affect later host execution;
  reviewing tracked diffs alone does not establish safety. This is an existing
  shared-checkout trust limitation, not protection supplied by Workset.
- There is no automatic cross-repo merge or release. Report PR dependencies,
  compatibility requirements and delivery order separately.

When reporting completion, include the workset ID, affected repos/worktree paths,
changes and validation results, remote-status limitations, and remaining publishing
or coordination steps. Distinguish a dry-run plan from resources actually created.
