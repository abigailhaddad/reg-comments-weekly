"""2026-11-28: the weekly workflow sends email only on a scheduled run with SEND_ENABLED=true, a held send fails
the run after the digest is committed, an example dispatch runs only the email, and a failed run opens an issue.
2026-11-29: the email's arguments come from topic-mail's send-mode action, and failures open issues through its
notify workflow."""
from pathlib import Path

import yaml

WF = yaml.safe_load((Path(__file__).resolve().parent.parent / ".github" / "workflows" / "weekly.yml").read_text())
STEPS = [s for s in WF["jobs"]["weekly"]["steps"]]
BY = {s.get("name"): s for s in STEPS if s.get("name")}
EMAIL = "Email the digest"
FAIL = "Fail the run if the email step failed or held a send"
TOPIC_MAIL = "abigailhaddad/topic-mail/.github/"
PIN = "@afb669023da7264360579969c7f1ed7086425790"


def test_email_step_sends_only_on_a_scheduled_run_with_send_enabled():
    s = BY[EMAIL]
    assert s["uses"] == TOPIC_MAIL + "actions/send-mode" + PIN
    w = s["with"]
    assert w["send-enabled"] == "${{ vars.SEND_ENABLED }}" and w["example"] == "${{ inputs.example }}"
    # the default automatic events are schedule and workflow_run (this workflow has no workflow_run), so a manual
    # run without example drafts: default-mode draft
    assert "automatic-events" not in w and "send-args" not in w and "draft-args" not in w
    assert w["default-mode"] == "draft" and w["example-args"] == "--example"
    assert w["preview-required"] == "false" and w["skip-if-unconfigured"] == "true"
    # the week's digest from the run step; an example takes the newest committed digest
    assert s["env"] == {"EXAMPLE_RUN": "${{ inputs.example }}", "DIGEST_FILE": "${{ steps.run.outputs.file }}",
                        # the subject's model call (src/subject.py)
                        "ANTHROPIC_API_KEY": "${{ secrets.ANTHROPIC_API_KEY }}",
                        "ANTHROPIC_WORKSPACE_ID": "${{ secrets.ANTHROPIC_WORKSPACE_ID }}"}
    assert 'python src/newsletter.py "$f" "$@"' in w["run"] and "digests/[0-9]*.md" in w["run"]


def test_email_comes_after_the_commit_and_a_failure_fails_the_run_at_the_end():
    names = [s.get("name") for s in STEPS]
    assert names.index("Commit the digest and CSV") < names.index(EMAIL)
    assert BY[EMAIL]["continue-on-error"] is True and BY[EMAIL]["id"] == "newsletter"
    assert "held-exit" not in BY[EMAIL]["with"]   # send-mode's default, 3 = topic_mail.HELD_EXIT = newsletter.HELD
    assert names[-1] == FAIL and "steps.newsletter.outcome == 'failure'" in BY[FAIL]["if"]


def test_example_skips_the_digest():
    assert WF[True]["workflow_dispatch"]["inputs"]["example"]["type"] == "boolean"
    assert BY["Count last week's comments and write the digest"]["if"] == "${{ !inputs.example }}"
    # the commit and issue steps already depend on the digest step's outputs, so they skip too
    assert "steps.run.outputs" in BY["Commit the digest and CSV"]["if"]
    assert "steps.run.outputs" in BY["Open the digest as an issue (emails you)"]["if"]


def test_notify_skips_example_runs_and_can_open_issues():
    n = WF["jobs"]["notify"]
    assert n["uses"] == TOPIC_MAIL + "workflows/notify.yml" + PIN
    assert n["needs"] == "weekly" and n["if"] == "always()" and n["permissions"] == {"issues": "write"}
    assert n["with"] == {"result": "${{ needs.weekly.result }}", "title": "Weekly comment counts run failed",
                         "example": "${{ inputs.example == true }}", "scheduled": "${{ inputs.scheduled == true }}"}
    # the weekly job opens the digest as an issue
    assert WF["permissions"] == {"contents": "write", "issues": "write"}


def test_a_scheduled_dispatch_acts_as_the_scheduled_run():
    # The newsletter-cron Worker (abigailhaddad/topic-mail cron-trigger/) starts the Thursday run (and Friday retry) with a dispatch,
    # scheduled: true, because GitHub's schedule fired hours late or not at all. send-mode gives it the scheduled run's
    # arguments (send with SEND_ENABLED "true"), not a manual run's draft; notify treats it as a real run. The
    # keepalive already runs on both events; force stays false, as on a schedule.
    on = WF[True]
    assert on["workflow_dispatch"]["inputs"]["scheduled"] == {
        "description": "Act as the scheduled run (used by the newsletter-cron Worker)", "type": "boolean", "default": False}
    assert on["workflow_dispatch"]["inputs"]["force"]["default"] is False
    assert BY[EMAIL]["with"]["scheduled"] == "${{ inputs.scheduled }}"
    text = (Path(__file__).resolve().parent.parent / ".github" / "workflows" / "weekly.yml").read_text()
    assert text.count("event_name") == 2
    assert "(github.event_name == 'schedule' || github.event_name == 'workflow_dispatch')" in text


def test_thursday_with_a_friday_retry():
    # moved from Tuesday on 2026-11-30: Thursday 9:00 am Eastern, Friday 9:00 am retry, both started by the
    # newsletter-cron Worker; GitHub's schedule is gone. A rerun with the week's digest already sent changes nothing.
    assert set(WF[True]) == {"workflow_dispatch"}
    text = (Path(__file__).resolve().parent.parent / ".github" / "workflows" / "weekly.yml").read_text()
    assert "Tuesday" not in text


def test_the_samples_and_opening_are_asked_for_with_or_without_the_key():
    # 2026-12-06: a missing key holds the send. Before, the run step passed --samples 0 and no --opening without
    # the key, and the email went out without them. Now run.py is always asked for both; without the key it skips
    # them and the email step holds (src/calls.py).
    s = BY["Count last week's comments and write the digest"]
    assert s["run"].endswith("--samples 3 --opening")
    assert "SAMPLES" not in s["env"] and "OPENING" not in s["env"]
    assert s["env"]["ANTHROPIC_API_KEY"] == "${{ secrets.ANTHROPIC_API_KEY }}"
    text = (Path(__file__).resolve().parent.parent / ".github" / "workflows" / "weekly.yml").read_text()
    assert "secrets.ANTHROPIC_API_KEY != ''" not in text
