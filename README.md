# Workset

**Feature workspaces for multi-repository projects.**

Workset groups isolated Git worktrees for one feature into a VS Code workspace.
Your original checkouts stay on their current branches, including any uncommitted
work. Each repository retains its own history, tests and pull requests.

This is the **local-workflow MVP**, organized into command groups:

```text
workset init [--include-skill]     Initialize the workspace configuration
workset doctor                    Validate configuration and clones
workset repo list|add|remove       Manage configured repositories
workset feature list|start|open|status|push  Manage feature workspaces
workset skill install              Install agent instructions in an existing workspace
```

GitHub API integration only reads PRs and check results. `feature push` explicitly
publishes branches through Git using existing credentials. Automated PR creation,
tracker synchronization, integration-test adapters, and cleanup are not implemented yet.
Both `-h` and `--help` work at every level: `workset -h`, `workset repo -h`,
and `workset repo add -h`. The former flat command names are no longer supported.

## Requirements and installation

- macOS or Linux, Python 3.11+, Git 2.40+.
- Existing clones with at least one commit on their remote base branch.
- Optional: VS Code's `code` command and GitHub CLI `gh`.

From this repository:

```bash
uv sync --locked
uv run workset --help
```

Or install the CLI into an isolated environment:

```bash
uv tool install .
workset --version
```

No dependency installation or code execution occurs in managed repositories as
part of workspace creation, apart from Git's normal hook/filter behavior.

## Quick start

Given sibling clones `api/`, `web/`, and `docs/`, run from their parent:

```bash
workset init --repo api=api --repo web=web --repo docs=docs
workset doctor
workset feature list
workset feature start FEATURE-42 --title "User preferences" --repos api,web,docs --dry-run
workset feature start FEATURE-42 --title "User preferences" --repos api,web,docs
workset feature open FEATURE-42
workset feature status FEATURE-42
workset feature status FEATURE-42 --github
```

If not installed, substitute `uv run --project /path/to/workset workset` for
`workset`. An explicit config works from anywhere:

```bash
workset --config /path/to/projects/workset.yaml feature status FEATURE-42 --json
```

Configuration lookup walks upward from the current directory; it never searches
sibling directories. Inside a generated worktree, pass `--config` if the config
is not in an ancestor directory. Commands that operate on a feature require an
explicit feature ID. IDs are local identifiers, not implicitly GitHub issue numbers.

## Agent skill

To include agent instructions when initializing a workspace, add `--include-skill`:

```bash
workset init --repo api=api --repo web=web --include-skill
```

For an already initialized workspace, install the skill without reinitializing or
changing its configuration:

```bash
workset skill install --dry-run
workset skill install
# Or specify a configuration from anywhere:
workset --config /path/to/projects/workset.yaml skill install
```

This installs the bundled skill at `.agents/skills/workset/SKILL.md` in the workspace
root (the directory containing `workset.yaml`). With an explicit `--config`, the
skill is installed beside that configuration, not in the invocation directory or
under `--feature-root`. The skill ships with the tool, including wheel installs;
no download or access to the tool's source checkout is required.

Both installation methods refuse to overwrite an existing skill or follow symlinks
in its destination, and leave unrelated skills intact. `skill install` requires a
valid existing configuration, but does not inspect clones, invoke Git, or need
network access. It never rewrites the configuration. Use `--dry-run` to preview
without writing files or directories.

The `init --include-skill` flag remains optional, and initialization still refuses
an existing configuration. If initialization writes the configuration but fails to
install the skill, it reports that the configuration was retained; resolve the
error and use `skill install` to retry without reinitializing.

## Configuration

`init` validates your clones and their `origin` remotes, then creates:

```yaml
schema_version: 1
feature_root: .workset/features
repos:
  api:
    path: api
    remote: origin
    # base: main                # optional; otherwise discover remote HEAD
    # github: organization/api  # inferred for github.com SSH/HTTPS remotes
  web:
    path: web
    remote: origin
  docs:
    path: docs
    remote: origin
```

**All relative paths are anchored to the configuration file**, not to the shell's
working directory. The feature root must be outside all configured source
checkouts so creation does not add files to their working trees.
Use a separate `--config` file for a different machine layout;
there is no implicit local-overlay merging. Do not commit credentials. Add
`.workset/` to the containing repository's `.gitignore` if applicable.

Repo aliases and feature IDs must be 1–64 ASCII letters, digits, underscores or
hyphens, beginning with a letter/digit. A workset only includes selected repos.
The common branch is `feat/<ID>-<title-slug>`; titles need an ASCII letter/digit.
Branches are not automatically adopted if they already exist. Fork head/base
mappings and GitHub Enterprise API access are not supported in this MVP. Point
`remote` at the single repository whose base and PRs you intend to use.

`feature start` fetches the selected remote base branches. It does not merge, stash,
reset, install packages, push, create PRs, or edit the original working files.
The starting commit and base branch are recorded, not silently updated on retry.
Starting a new feature needs remote access; an already completed start can be
repeated without fetching. Dry-run never fetches or writes anything. If remote
HEAD isn't cached, dry-run shows a placeholder; set `base` for an exact offline
plan. A successful dry-run cannot guarantee a later network operation succeeds.

## Manage repositories

List the configured repos without inspecting clones, fetching or contacting GitHub:

```bash
workset repo list
workset repo list --json
```

The table shows aliases, configured paths, remotes, and base/GitHub overrides. JSON
also includes absolute resolved paths. This is a configuration listing, not a
health check; use `doctor` to validate the clones.

Add an existing checkout:

```bash
workset repo add docs ./docs --dry-run
workset repo add docs ./docs
# Optional overrides:
workset repo add worker ../worker --remote upstream --base trunk --github organization/worker
```

Unlike paths written directly in YAML or passed to `init --repo`, the `repo add`
path argument is relative to the **current directory**. It is saved relative to the
configuration file so subsequent commands do not depend on where you invoked it.
The command checks the new clone, selected remote and base syntax locally. It does
not fetch or verify that the base exists remotely. Duplicate aliases, Git common
directories, and selected remote identities are refused (when existing clones are
available to inspect); existing entries aren't overwritten.

Remove an unused configuration entry:

```bash
workset repo remove worker --dry-run
workset repo remove worker
```

Removal never deletes checkouts, branches, worktrees, or feature manifests. It
refuses the last configured repo and any alias referenced by a recorded feature,
including completed or partially created worksets. Retire those worksets before
removing their repo. Unreadable/invalid feature manifests prevent removal rather
than being ignored. Missing source clones can still be removed if unused.

Both edit commands support the global `--config` option and mutation-free
`--dry-run`. Successful edits atomically rewrite YAML; values are preserved but
comments and formatting are not. Edits take an exclusive configuration lock;
feature creation and pushes take a shared lock so they cannot race with removal. The empty
`.workset.yaml.lock` file beside the default config remains after use; locks release
on process exit. Manual editors and external Git operations do not use these locks.

## List ongoing features

```bash
workset feature list
workset feature list --json
```

This lists worksets recorded under the configured feature root, sorted by ID.
The table shows IDs, titles, repositories, creation progress and creation dates.
JSON also includes branches, directory paths, per-repo setup states and errors.
No feature ID is required, and listing never invokes Git, fetches, contacts GitHub,
or creates directories or locks. Missing clones do not prevent listing.

Here, **ongoing** means the local workset still exists. Workset has no completed or
archived lifecycle state yet; merged PRs are not automatically excluded. `ready`
means setup was recorded as complete, not that the worktree is clean or the feature
is delivered. Use `feature status <ID>` for current Git health and `--github` there
for remote status. Partially created worksets appear as `incomplete`.

Malformed/unreadable manifests and symlinked feature entries appear as `unknown`
with an error rather than being silently hidden or followed. Other readable
features remain listed, but the command exits nonzero when any entry has an error.
A missing feature root produces an empty listing without creating it.

## Layout and recovery

```text
.workset/features/
  .locks/FEATURE-42.lock
  FEATURE-42/
    feature.yaml
    feature.code-workspace
    api/
    web/
    docs/
```

`feature.yaml` records resolved repository identities, source and worktree paths,
base branches and commits, and creation progress. It contains no tokens. Treat it
as ownership metadata: do not hand-edit it to adopt unrelated branches.

Intent is atomically saved before branch/worktree creation. If creation stops,
existing resources remain intact:

```bash
# Inspect the error, resolve its cause, then resume the same intent:
workset feature status FEATURE-42
workset feature start FEATURE-42
```

Retries reconcile the manifest against Git and refuse changed identities,
unexpected paths, branches checked out elsewhere, missing completed worktrees,
and ambiguous partial branches. There is no automatic rollback. POSIX locks
release on process exit; the harmless lock files remain. Workset cannot protect
against a concurrent external Git operation or a malicious process modifying
its state. Run it only against trusted local configuration and clones.

The generated VS Code workspace is created once and can be customized. Workset
does not install VS Code tasks or extensions. VS Code itself may execute
workspace settings/tasks according to its trust settings; review repositories
before trusting them.

There is no cleanup command yet. Remove worktrees with ordinary Git commands
**only after checking for uncommitted and unpushed work**. Remove the local
feature directory last; do not delete Git worktree metadata manually.

## Push feature branches

From an environment authorized to write to the repositories (for example, your host):

```bash
workset feature push FEATURE-42 --dry-run
workset feature push FEATURE-42
# Or push selected feature repos only:
workset feature push FEATURE-42 --repos api,web
```

This runs the equivalent of `git push -u origin HEAD` in each selected worktree,
setting its upstream to `origin/<feature-branch>`. All feature repos are selected
by default. It does not stage, commit, fetch, rebase, force-push, or create PRs.
Uncommitted changes remain local; non-submodule changes are explicitly called out.
Follow-tag and recursive-submodule pushes are disabled so only the selected branch
is pushed. Planning does not inspect submodule worktrees (including their dirtiness)
so a nested partial clone cannot trigger an implicit fetch.

Every selected worktree and push target is validated before any push begins.
`origin` must have a single push URL matching the repository recorded at creation;
mirror remotes and fork destinations are refused. An alternate configured base
remote does not change the push destination: this command always uses `origin`.
The entire manifest's source identities must still be valid, even with `--repos`.
Origin's fetch refspecs must use canonical `refs/heads/...:refs/remotes/origin/...`
mappings and include the feature branch, via a wildcard or an explicit mapping.
Negative/custom mappings and single-branch clones that only track the base are
refused before publishing. Workset never silently widens these settings.

Dry-run is a local, mutation-free plan: no push, network access, locks, or upstream
changes. To guarantee this across the supported Git 2.40+ versions, push and its
preview conservatively refuse repositories with partial/promisor metadata, even
when their objects happen to be cached. Use a non-partial checkout instead. It cannot prove write access or whether the remote will accept the push.
Actual pushes hold the config's shared lock and the feature lock, but cannot
prevent a concurrent external Git operation. After a successful Git exit, Workset
verifies the branch's origin/merge configuration, upstream resolution, and tracking
commit before reporting **upstream verified**. Sanitized Git diagnostics are shown
even when Git exits zero.

If publishing or upstream verification fails, subsequent repos are not attempted.
A branch accepted by Git but lacking usable tracking is reported as **branch
published, upstream setup failed**, with a nonzero exit. `Completed` means both
push and tracking were verified; `Published` records Git's successful push exits.
Neither is rolled back, and existing Git config locks are never deleted by Workset.
Verify remote state before retrying, because a connection failure can happen after
a server accepts a push. Fix non-fast-forward, credential or local config errors
explicitly; the tool never broadens credentials or retries with force.

## Status and GitHub permissions

Local status requires no token and performs no fetch. Upstream ahead/behind
counts use cached remote refs and may be stale. New workset branches have no
upstream until you explicitly set one (for example, with `feature push`). JSON output
is available for `feature list`, `feature status`, `repo list`, and `doctor`.

`feature status --github` uses read-only REST calls through the existing `gh`
configuration. It displays the latest matching PR (same repository, head and
base), check runs and commit statuses. These are **not** a branch-protection,
review-approval or merge-readiness verdict. A PR head differing from local work
is called out. API/auth failures produce `unknown` plus an error, never a fake
"no PR" or passing check. Remote failures don't prevent local status; local
inconsistency returns a nonzero exit code.

For read-only GitHub access, a fine-grained PAT should select only the managed
repositories, with:

- **Metadata: read** (automatic).
- **Contents: read** for private Git fetches.
- **Pull requests: read** for PR lookup.
- **Checks: read**
- **Commit statuses: read** for check reporting.

Local development and read-only diagnostics need no write, Actions, Workflows,
Issues or organization permissions. `feature push` additionally requires Git write
access; for HTTPS with a fine-grained PAT this means **Contents: read and write**
on the selected repositories. Pushing workflow-file changes may also require
**Workflows: write**; do not grant it by default. Keep the sandbox token read-only
and push from an authorized host when using the split-credential workflow.

Workset never reads a token value directly, stores credentials, runs
`gh auth setup-git`, or changes Git credential configuration. Fetch and GitHub
API calls can use different existing credentials. A PAT authenticates HTTPS Git
traffic, not SSH: SSH remotes still need working SSH authentication or an existing
Git URL rewrite. Don't forward write-capable SSH credentials into a sandbox you
intend to keep read-only. Workset never rewrites those settings. `doctor --github` probes an
actual read endpoint rather than relying on `gh auth status` (which can be
misleading under an authentication proxy).

Git and `gh` errors redact standard GitHub token formats and URL credentials,
but don't put secrets in repo paths, configuration, or arbitrary error messages.

## Host + read-only sandbox

Recommended flow:

1. Install Workset on the host and in the sandbox.
2. Put config, original clones **including their Git common directories**, and
   feature worktrees in shared storage at the same absolute paths.
3. Prefer creating worksets from the host, then edit/test/commit in the sandbox.
4. Review and push from the host with its write-enabled credentials.

On the host, after review:

```bash
workset feature push FEATURE-42
# PR creation is still a separate, explicitly authorized operation per repo:
cd .workset/features/FEATURE-42/api
gh pr create --draft
```

Read-only GitHub credentials do not prevent local commits. In direct-mount
sandboxes these commits are visible on the host. Clone-mode sandboxes need an
explicit transfer/fetch of commits first; merely copying a manifest is not
sufficient. `doctor` displays resolved paths, but cannot prove visibility from
another machine. Workset refuses path/identity changes rather than silently
rewriting worktree metadata.

## Boundaries and next steps

Git owns checkout state; GitHub owns PR/check state; the local manifest owns
layout and creation choices. Human feature scope and delivery order can live in
a tracking issue, but this version does not synchronize one.

Matching branches do **not** wire runtime dependencies together. Select template
sources, package versions, services and container images using the owning
projects' development settings. Workset currently makes no integration-test or
reproducibility claim.

Next stages: automated draft PR creation with bounded descriptions and optional
tracker linkage; one concrete integration scenario with pinned inputs
and evidence; conservative cleanup. No automatic committing, rebasing or merging.

## Development

```bash
uv sync --locked
uv run pytest
uv run pyright
uv run ruff check .
uv run ruff format --check .
```

Tests use disposable local bare remotes and real Git worktrees. GitHub responses
are mocked; no GitHub credentials, network access, or existing project changes
are required.
