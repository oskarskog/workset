import json
from types import SimpleNamespace

import pytest

from workset.features import start_feature
from workset.git import redact, remote_identity
from workset.github import api_pages, check_summary, remote_status
from workset.models import WorksetError
from workset.storage import atomic_write


def test_ssh_https_identity_and_credential_redaction(tmp_path):
    ssh = remote_identity("git@github.com:org/repo.git", tmp_path)
    https = remote_identity("https://token@github.com/org/repo.git", tmp_path)
    assert ssh == https == "github.com/org/repo"
    assert "secret" not in redact("https://secret@github.com/org/repo ghp_secret")
    assert remote_identity("../local.git", tmp_path) == f"file:{tmp_path.parent / 'local.git'}"


def test_api_only_uses_get_and_structured_arguments(monkeypatch):
    observed = []

    def fake(args):
        observed.append(args)
        return SimpleNamespace(stdout='[{"number":1}]')

    monkeypatch.setattr("workset.github.execute", fake)
    assert api_pages("repos/org/repo/pulls") == [[{"number": 1}]]
    assert observed == [
        [
            "gh",
            "api",
            "--hostname",
            "github.com",
            "--method",
            "GET",
            "--paginate",
            "repos/org/repo/pulls",
        ]
    ]


def test_api_parses_paginated_json_stream(monkeypatch):
    monkeypatch.setattr(
        "workset.github.execute",
        lambda args: SimpleNamespace(stdout='[{"number":1}]\n[{"number":2}]\n'),
    )
    assert api_pages("repos/org/repo/pulls") == [[{"number": 1}], [{"number": 2}]]


@pytest.mark.parametrize("body", ["", "not json", "{}trailing", "null", "true"])
def test_api_rejects_empty_or_malformed_responses(monkeypatch, body):
    monkeypatch.setattr("workset.github.execute", lambda args: SimpleNamespace(stdout=body))
    with pytest.raises(WorksetError):
        api_pages("repos/org/repo/pulls")


def feature_with_github(workspace):
    path, config, _ = workspace
    config.repos["core"].github = "example/core"
    atomic_write(path, config.model_dump())
    return start_feature(path, config, "TEST-1", "Example", ["core"])[0]


def test_remote_failure_is_unknown_not_no_pr(workspace, monkeypatch):
    feature = feature_with_github(workspace)

    def forbidden(endpoint):
        raise WorksetError("HTTP 403 forbidden")

    monkeypatch.setattr("workset.github.api_pages", forbidden)
    result = remote_status(feature, "core")
    assert result["state"] == "unknown"
    assert result["checks"] == "unknown"
    assert "403" in result["error"]


def test_no_pr_only_after_successful_lookup(workspace, monkeypatch):
    feature = feature_with_github(workspace)
    monkeypatch.setattr("workset.github.api_pages", lambda endpoint: [[]])
    result = remote_status(feature, "core")
    assert result["state"] == "no-pr"
    assert result["checks"] == "not-applicable"
    assert result["error"] is None


def pull():
    return {
        "number": 12,
        "html_url": "https://github.com/example/core/pull/12",
        "state": "open",
        "draft": True,
        "head": {"sha": "a" * 40},
        "merged_at": None,
    }


def test_pr_preserved_when_checks_forbidden(workspace, monkeypatch):
    feature = feature_with_github(workspace)

    def fake(endpoint):
        if "/pulls?" in endpoint:
            return [[pull()]]
        raise WorksetError("checks permission missing")

    monkeypatch.setattr("workset.github.api_pages", fake)
    result = remote_status(feature, "core")
    assert result["state"] == "open"
    assert result["pr"]["number"] == 12
    assert result["checks"] == "unknown"
    assert result["error"]


def test_status_with_paginated_checks(workspace, monkeypatch):
    feature = feature_with_github(workspace)

    def fake(endpoint):
        if "/pulls?" in endpoint:
            return [[pull()]]
        if "/check-runs?" in endpoint:
            return [
                {"check_runs": [{"status": "completed", "conclusion": "success"}]},
                {"check_runs": [{"status": "in_progress", "conclusion": None}]},
            ]
        return [{"state": "success", "statuses": [{"context": "test"}]}]

    monkeypatch.setattr("workset.github.api_pages", fake)
    result = remote_status(feature, "core")
    assert result["checks"] == "pending"
    assert result["error"] is None


@pytest.mark.parametrize(
    ("runs", "statuses", "expected"),
    [
        ([], [], "none"),
        ([{"status": "completed", "conclusion": "success"}], [], "passing"),
        ([{"status": "queued"}], [], "pending"),
        ([{"status": "completed", "conclusion": None}], [], "unknown"),
        ([{"status": "completed", "conclusion": "failure"}], [], "failing"),
        ([], [{"state": "pending", "statuses": []}], "none"),
        ([], [{"state": "pending", "statuses": [{}]}], "pending"),
        ([], [{"state": "failure", "statuses": [{}]}], "failing"),
        ([], [{"statuses": [{}]}], "unknown"),
        ([], [{"state": None, "statuses": [{}]}], "unknown"),
        ([], [{"state": [], "statuses": [{}]}], "unknown"),
        ([], [{"state": "unexpected", "statuses": [{}]}], "unknown"),
    ],
)
def test_check_summary(runs, statuses, expected):
    assert check_summary(runs, statuses) == expected


def test_cli_remote_failure_keeps_local_status_usable(workspace, cli, monkeypatch):
    path, _, _ = workspace
    feature = feature_with_github(workspace)

    def unavailable(endpoint):
        raise WorksetError("HTTP 401 bad credentials")

    monkeypatch.setattr("workset.github.api_pages", unavailable)
    result = cli(path, "feature", "status", feature.id, "--github", "--json")
    assert result.exit_code == 0, result.output
    row = json.loads(result.stdout)["repos"][0]
    assert row["state"] == "ready"
    assert row["github"]["state"] == "unknown"
    assert "401" in row["github"]["error"]
