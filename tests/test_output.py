import os
import subprocess
import sys

import pytest

from workset.output import print_table


def test_plain_table_is_aligned_and_not_wrapped(capsys, monkeypatch):
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.setenv("COLUMNS", "20")
    long_path = "/projects/" + "long-path/" * 20
    print_table(["Repo", "Path"], [["api", "./api"], ["web", long_path]])
    output = capsys.readouterr().out
    assert output.splitlines() == ["Repo  Path", "api   ./api", f"web   {long_path}"]
    assert "\x1b" not in output
    assert not any(border in output for border in "╭╮╰╯│─")


def test_plain_table_keeps_markup_literal_and_escapes_line_breaks(capsys):
    print_table(["Title"], [["[bold]Literal[/bold]\nnext\tvalue\r"]])
    assert capsys.readouterr().out == "Title\n[bold]Literal[/bold]\\nnext\\tvalue\\r\n"


def test_plain_table_rejects_mismatched_columns():
    with pytest.raises(ValueError, match="same number of columns"):
        print_table(["Repo", "Path"], [["api"]])


@pytest.mark.parametrize(
    ("args", "expected_code"),
    [
        (["-h"], 0),
        (["repo", "add", "-h"], 0),
        (["feature", "push", "-h"], 0),
        (["skill", "install", "-h"], 0),
        (["unknown-command"], 2),
        (["repo", "add"], 2),
        (["feature", "status"], 2),
    ],
)
def test_fresh_process_help_and_errors_are_plain_with_ci_colors(tmp_path, args, expected_code):
    # Exercise Typer's import-time CI/color detection, not just already-imported test modules.
    env = {
        **os.environ,
        "FORCE_COLOR": "1",
        "GITHUB_ACTIONS": "true",
        "CLICOLOR_FORCE": "1",
        "PY_COLORS": "1",
        "TERM": "xterm-256color",
    }
    env.pop("NO_COLOR", None)
    result = subprocess.run(
        [sys.executable, "-c", "from workset.cli import app; app()", *args],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == expected_code, result.stdout + result.stderr
    output = result.stdout + result.stderr
    assert "Usage:" in output
    assert "\x1b" not in output
    assert not any(border in output for border in "╭╮╰╯│─")
    assert not (tmp_path / "workset.yaml").exists()
    assert not (tmp_path / ".workset").exists()
