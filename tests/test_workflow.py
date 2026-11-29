"""2026-11-28: the weekly workflow sends email only on a scheduled run with SEND_ENABLED=true, a held send fails
the run after the digest is committed, an example dispatch runs only the email, and a failed run opens an issue."""
from pathlib import Path

import yaml

WF = yaml.safe_load((Path(__file__).resolve().parent.parent / ".github" / "workflows" / "weekly.yml").read_text())
STEPS = [s for s in WF["jobs"]["weekly"]["steps"]]
BY = {s.get("name"): s for s in STEPS if s.get("name")}
EMAIL = "Email the digest"
FAIL = "Fail the run if the email step failed or held a send"


def test_email_step_sends_only_on_a_scheduled_run_with_send_enabled():
    run = BY[EMAIL]["run"]
    assert run.count("--mode send") == 1
    send_branch = run[:run.index("--mode send")].rsplit("if [", 1)[1]
    assert '"${{ github.event_name }}" = "schedule"' in send_branch and "vars.SEND_ENABLED }}\" = \"true\"" in send_branch
    assert "--mode draft" in run and "--example" in run and '--preview-to "$PREVIEW_TO"' in run
    assert "steps.run.outputs.file" in run


def test_email_comes_after_the_commit_and_a_failure_fails_the_run_at_the_end():
    names = [s.get("name") for s in STEPS]
    assert names.index("Commit the digest and CSV") < names.index(EMAIL)
    assert BY[EMAIL]["continue-on-error"] is True and BY[EMAIL]["id"] == "newsletter"
    assert names[-1] == FAIL and "steps.newsletter.outcome == 'failure'" in BY[FAIL]["if"]


def test_example_skips_the_digest():
    assert WF[True]["workflow_dispatch"]["inputs"]["example"]["type"] == "boolean"
    assert BY["Count last week's comments and write the digest"]["if"] == "${{ !inputs.example }}"
    # the commit and issue steps already depend on the digest step's outputs, so they skip too
    assert "steps.run.outputs" in BY["Commit the digest and CSV"]["if"]
    assert "steps.run.outputs" in BY["Open the digest as an issue (emails you)"]["if"]


def test_notify_skips_example_runs_and_can_open_issues():
    n = WF["jobs"]["notify"]
    assert n["needs"] == "weekly" and "always()" in n["if"] and "'cancelled'" in n["if"] and "'failure'" in n["if"]
    assert "github.event_name == 'workflow_dispatch' && inputs.example" in n["if"]
    assert "gh issue create" in n["steps"][0]["run"]
    assert WF["permissions"] == {"contents": "write", "issues": "write"}
