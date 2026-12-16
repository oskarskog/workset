"""Optional read-only GitHub status. Failure is unknown, never absence or success."""

import json
from typing import Any, NotRequired, TypedDict
from urllib.parse import quote, urlencode

from workset.git import execute
from workset.models import Feature, WorksetError


class PullRequestStatus(TypedDict):
    number: int
    url: str
    draft: bool
    head: str


class RemoteStatus(TypedDict):
    state: str
    pr: PullRequestStatus | None
    checks: str
    error: str | None
    matches_local_commit: NotRequired[bool]


def api_pages(endpoint: str) -> list[Any]:
    # REST endpoints work with fine-grained PATs; never inspect or print auth credentials.
    result = execute(
        [
            "gh",
            "api",
            "--hostname",
            "github.com",
            "--method",
            "GET",
            "--paginate",
            endpoint,
        ]
    )
    # Older gh versions lack --slurp. --paginate emits a stream of JSON documents.
    decoder = json.JSONDecoder()
    remaining = result.stdout.lstrip()
    pages: list[Any] = []
    try:
        while remaining:
            page, end = decoder.raw_decode(remaining)
            if not isinstance(page, (list, dict)):
                raise WorksetError("GitHub returned an unexpected response.")
            pages.append(page)
            remaining = remaining[end:].lstrip()
    except json.JSONDecodeError as exc:
        raise WorksetError("GitHub returned invalid JSON.") from exc
    if not pages:
        raise WorksetError("GitHub returned an empty response.")
    return pages


def check_summary(runs: list[dict[str, Any]], statuses: list[dict[str, Any]]) -> str:
    states: list[str] = []
    for run in runs:
        if run.get("status") != "completed":
            states.append("pending")
        elif run.get("conclusion") in {"success", "neutral", "skipped"}:
            states.append("passing")
        elif run.get("conclusion") in {
            "failure",
            "cancelled",
            "timed_out",
            "action_required",
            "startup_failure",
            "stale",
        }:
            states.append("failing")
        else:
            states.append("unknown")
    # The combined status endpoint already uses the latest status per context.
    for status in statuses:
        if not status.get("statuses"):
            continue
        state = status.get("state")
        if not isinstance(state, str):
            states.append("unknown")
            continue
        states.append(
            {
                "success": "passing",
                "failure": "failing",
                "error": "failing",
                "pending": "pending",
            }.get(state, "unknown")
        )
    if "failing" in states:
        return "failing"
    if "unknown" in states:
        return "unknown"
    if "pending" in states:
        return "pending"
    return "passing" if states else "none"


def remote_status(feature: Feature, alias: str) -> RemoteStatus:
    entry = feature.repos[alias]
    result: RemoteStatus = {"state": "unknown", "pr": None, "checks": "unknown", "error": None}
    if entry.github is None:
        result["error"] = "No github OWNER/REPO configured or inferred."
        return result
    owner = entry.github.split("/", 1)[0]
    query = urlencode(
        {"state": "all", "head": f"{owner}:{feature.branch}", "base": entry.base, "per_page": 100}
    )
    try:
        pages = api_pages(f"repos/{entry.github}/pulls?{query}")
        pulls = [pull for page in pages for pull in page]
        if not pulls:
            result["state"] = "no-pr"
            result["checks"] = "not-applicable"
            return result
        pull = max(pulls, key=lambda value: value["number"])
        result["state"] = "merged" if pull.get("merged_at") else pull["state"]
        result["pr"] = {
            "number": pull["number"],
            "url": pull["html_url"],
            "draft": pull.get("draft", False),
            "head": pull["head"]["sha"],
        }
        sha = quote(pull["head"]["sha"], safe="")
        check_pages = api_pages(f"repos/{entry.github}/commits/{sha}/check-runs?per_page=100")
        status_pages = api_pages(f"repos/{entry.github}/commits/{sha}/status?per_page=100")
        runs = [run for page in check_pages for run in page["check_runs"]]
        result["checks"] = check_summary(runs, status_pages)
    except (WorksetError, KeyError, TypeError, ValueError) as exc:
        # Preserve PR information if a later check endpoint is forbidden/unavailable.
        result["error"] = str(exc)
    return result
