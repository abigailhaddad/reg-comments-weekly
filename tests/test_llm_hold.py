"""2026-12-06, the owner's rule: any model call behind the week's email that fails after its retries holds the send
(draft saved, exit 3), and so does a missing ANTHROPIC_API_KEY. The calls are the samples and opening (run.py, read
back from digests/samples/ and digests/openings/ by calls.py) and the subject (newsletter.py). An opening dropped by
its checks, or a docket with too few comments with text, is not a failure. The Friday retry rebuilds a digest whose
calls failed unless its email has gone out, and a rerun of a week already sent exits 0. Buttondown is faked at
topic_mail.core's HTTP helpers, so topic_mail's real send() decides; no test calls any API."""
import json
import shutil
import sys
from datetime import date
from pathlib import Path

import pytest
import topic_mail.core as core
from topic_mail import LLMCheck

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))
import calls  # noqa: E402
import newsletter as N  # noqa: E402
import run  # noqa: E402
import sample  # noqa: E402
from test_spend_cap import ROWS, FakeClient  # noqa: E402
from test_weekly import _run  # noqa: E402

WEEK = "2026-11-16"
TODAY = date(2026, 11, 24)


class Broken(FakeClient):
    """Every call of the kinds in `fail` raises, as the SDK does once its own retries are used up."""

    def __init__(self, fail=("label", "check", "verify", "opening", "subject")):
        super().__init__()
        self.fail = set(fail)

    def create(self, **kw):
        r = super().create(**kw)
        if self.calls[-1] in self.fail:
            raise ConnectionError("API unreachable after retries")
        return r


@pytest.fixture
def buttondown(monkeypatch):
    """topic_mail's Buttondown calls, faked: returns the list of writes; .sent marks an edition already gone out."""
    class Writes(list):
        state = {"existing": []}
    writes = Writes()
    state = writes.state
    monkeypatch.setattr(core, "_key", lambda k=None: "k")
    monkeypatch.setattr(core, "topic_tag_id", lambda topic, key=None: "tag_1")
    monkeypatch.setattr(core, "find_edition", lambda topic, edition, key=None: state["existing"])
    monkeypatch.setattr(core, "_get", lambda key, url, params=None: {"id": "em_1", "status": "draft"})
    monkeypatch.setattr(core, "_check_stored", lambda *a: None)

    def write(key, method, url, payload, live=False, ok=(200, 201)):
        writes.append({"method": method, "url": url, "status": payload.get("status"), "live": live})
        return {"id": "em_1", "status": payload.get("status")}
    monkeypatch.setattr(core, "_write", write)
    return writes


def week_files(tmp_path, samples=None, opening=None) -> Path:
    """The committed Nov 16 digest, CSV, samples and opening, copied; samples/opening replace those files' contents
    (False: no file)."""
    d = tmp_path / "digests"
    for sub in ("data", "samples", "openings"):
        (d / sub).mkdir(parents=True)
    shutil.copy(ROOT / "digests" / f"{WEEK}.md", d)
    shutil.copy(ROOT / "digests" / "data" / f"{WEEK}.csv", d / "data")
    for sub, value in (("samples", samples), ("openings", opening)):
        if value is False:
            continue
        text = json.dumps(value) if value is not None else (ROOT / "digests" / sub / f"{WEEK}.json").read_text()
        (d / sub / f"{WEEK}.json").write_text(text)
    return d / f"{WEEK}.md"


def email(monkeypatch, md, client, mode="send", key=True):
    if key:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    else:
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(sample, "make_client", lambda: client)
    return N.main([str(md), "--mode", mode], today=TODAY)


def went_out(writes) -> bool:
    return any(w["live"] or w["status"] in ("about_to_send", "scheduled") for w in writes)


def test_every_call_working_sends(monkeypatch, tmp_path, buttondown):
    c = FakeClient()
    assert email(monkeypatch, week_files(tmp_path), c) == 0
    assert c.calls == ["subject", "subject"] and went_out(buttondown)


def test_a_failed_subject_call_holds_the_send_and_saves_the_draft(monkeypatch, tmp_path, buttondown, capsys):
    assert email(monkeypatch, week_files(tmp_path), Broken()) == N.HELD == 3
    assert not went_out(buttondown)
    assert [w["status"] for w in buttondown] == ["draft"]          # the draft is saved
    err = capsys.readouterr().err
    assert "NOT SENDING" in err and "subject: ConnectionError" in err


def test_a_failed_call_in_draft_mode_still_saves_the_draft(monkeypatch, tmp_path, buttondown):
    assert email(monkeypatch, week_files(tmp_path), Broken(), mode="draft") == 0
    assert [w["status"] for w in buttondown] == ["draft"]


def test_no_api_key_holds_the_send(monkeypatch, tmp_path, buttondown, capsys):
    c = FakeClient()
    assert email(monkeypatch, week_files(tmp_path), c, key=False) == 3
    assert c.calls == [] and not went_out(buttondown)
    assert "no ANTHROPIC_API_KEY" in capsys.readouterr().err


@pytest.mark.parametrize("samples, opening, why", [
    ({"results": [{"docket_id": "D-1", "error": "CallFailed: claude-sonnet-5-5: max_tokens"}]}, None, "D-1"),
    ({"results": [{"docket_id": "D-1", "summary": "x", "citations": {"verify_error": "APIError: overloaded"}}]},
     None, "citation check"),
    (None, {"status": "error", "problems": ["APIConnectionError: down"]}, "opening"),
    (False, None, "no samples"),
    (None, False, "no openings"),
])
def test_a_failed_or_missing_sample_or_opening_holds_the_send(monkeypatch, tmp_path, buttondown, capsys, samples,
                                                              opening, why):
    assert email(monkeypatch, week_files(tmp_path, samples, opening), FakeClient()) == 3
    assert not went_out(buttondown) and why in capsys.readouterr().err


def test_one_docket_whose_mirror_read_failed_is_logged_and_does_not_hold(monkeypatch, tmp_path, buttondown, capsys):
    ok = {"docket_id": "D-2", "summary": "x"}
    samples = {"results": [{"docket_id": "D-1", "error": "OSError: mirror read failed", "mirror_error": True}, ok, ok]}
    assert email(monkeypatch, week_files(tmp_path, samples), FakeClient()) == 0
    assert went_out(buttondown) and "item failed" in capsys.readouterr().err


def test_a_mirror_read_error_in_an_older_samples_file_counts_the_same(monkeypatch, tmp_path, buttondown):
    samples = {"results": [{"docket_id": "D-1", "error": "OSError: mirror read failed"}] + [{"docket_id": "D-2"}] * 2}
    assert email(monkeypatch, week_files(tmp_path, samples), FakeClient()) == 0 and went_out(buttondown)


def test_more_than_half_the_sampled_dockets_failing_to_read_holds(monkeypatch, tmp_path, buttondown, capsys):
    bad = {"error": "OSError: mirror read failed", "mirror_error": True}
    samples = {"results": [{"docket_id": "D-1", **bad}, {"docket_id": "D-2", **bad}, {"docket_id": "D-3"}]}
    assert email(monkeypatch, week_files(tmp_path, samples), FakeClient()) == 3
    assert not went_out(buttondown) and "more than 50%" in capsys.readouterr().err


def test_half_the_sampled_dockets_failing_to_read_does_not_hold(monkeypatch, tmp_path, buttondown):
    bad = {"error": "OSError: mirror read failed", "mirror_error": True}
    samples = {"results": [{"docket_id": "D-1", **bad}, {"docket_id": "D-2"}]}
    assert email(monkeypatch, week_files(tmp_path, samples), FakeClient()) == 0 and went_out(buttondown)


def test_an_api_error_in_a_sample_holds_even_with_one_sampled_docket_among_many(monkeypatch, tmp_path, buttondown):
    samples = {"results": [{"docket_id": f"D-{i}"} for i in range(9)]
               + [{"docket_id": "D-X", "error": "APIConnectionError: down"}]}
    assert email(monkeypatch, week_files(tmp_path, samples), FakeClient()) == 3 and not went_out(buttondown)


def test_a_dropped_opening_and_too_few_texts_do_not_hold(monkeypatch, tmp_path, buttondown):
    samples = {"results": [{"docket_id": "D-1", "error": "only 3 comments had text", "too_few_texts": True}]}
    opening = {"status": "dropped", "problems": ["sentence 'x': hype word: 'major'"]}
    assert email(monkeypatch, week_files(tmp_path, samples, opening), FakeClient()) == 0
    assert went_out(buttondown)


def test_a_rerun_of_a_week_already_sent_exits_0_even_with_a_failed_call(monkeypatch, tmp_path, buttondown):
    buttondown.state["existing"] = [{"id": "em_0", "status": "sent", "absolute_url": "u"}]
    assert email(monkeypatch, week_files(tmp_path), Broken()) == 0
    assert buttondown == []


def test_a_rerun_of_a_sent_week_makes_no_subject_call_and_clears_the_marker(monkeypatch, tmp_path, buttondown):
    """The automatic retry after a send: nothing is called, written or held."""
    buttondown.state["existing"] = [{"id": "em_0", "status": "sent", "absolute_url": "u"}]
    md = week_files(tmp_path)
    N.mark_held(md, "model calls: stale")
    c = FakeClient()
    assert email(monkeypatch, md, c) == 0
    assert c.calls == [] and buttondown == [] and not N.held_marker(md).exists()


def test_a_rerun_of_a_held_week_still_sends(monkeypatch, tmp_path, buttondown):
    """The retry after a hold: the earlier run left only a draft, so the email is built and goes out."""
    buttondown.state["existing"] = [{"id": "em_0", "status": "draft"}]
    c = FakeClient()
    assert email(monkeypatch, week_files(tmp_path), c) == 0
    assert c.calls == ["subject", "subject"] and went_out(buttondown)


def test_the_model_client_is_topic_mails_retrying_one(monkeypatch):
    import topic_mail
    made = []
    monkeypatch.setattr(topic_mail, "anthropic_client", lambda **kw: made.append(kw) or "retrying client")
    monkeypatch.setenv("ANTHROPIC_WORKSPACE_ID", "ws_1")
    assert sample.make_client() == "retrying client"
    assert made == [{"default_headers": {"anthropic-workspace-id": "ws_1"}}]


def test_calls_record_reads_the_files():
    llm = LLMCheck(env=None)
    calls.record(llm, ROOT / "digests", WEEK)
    assert llm.problems == [] and llm.calls == 4                   # 3 sampled dockets and the opening
    llm = LLMCheck(env=None)
    calls.record(llm, ROOT / "digests", "2026-10-26")               # before the opening existed
    assert "no openings/2026-10-26.json" in llm.problems[0]
    llm = LLMCheck(env=None)
    calls.record(llm, ROOT / "digests", "2026-10-26", opening=False)
    assert llm.problems == []


# ---- run.py: the samples and opening, and the Friday retry ---------------------------------------------------

@pytest.fixture
def week_run(monkeypatch):
    """run.main (through test_weekly._run, whose week has one docket) with --samples 1 --opening and a given client."""
    monkeypatch.setattr(sample, "sample_ids", lambda *a: list(ROWS))
    monkeypatch.setattr(sample, "fetch_rows", lambda *a: ROWS)

    def opening(data, ws):   # a kept opening, saved where calls.py reads it (opening.py is tested on its own)
        path = run.ROOT / "digests" / "openings" / f"{ws}.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text('{"status": "kept"}')
        return None
    monkeypatch.setattr(run, "written_opening", opening)

    def go(tmp_path, client, sent=False, key=True):
        if key:
            monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
        else:
            monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.setattr(sample, "make_client", lambda: client)
        return _run(monkeypatch, tmp_path, "2026-11-03", "--samples", "1", "--opening", sent=sent)
    return go


def samples_of(tmp_path):
    return json.loads((tmp_path / "digests" / "samples" / "2026-10-26.json").read_text())["results"]


def test_thursday_failed_then_friday_rebuilds_an_unsent_digest(week_run, tmp_path):
    code, out = week_run(tmp_path, Broken(fail=("label",)))       # Thursday: the label call fails
    assert code == 0 and out["written"] == "true"                  # the digest is written (the email step holds)
    assert "error" in samples_of(tmp_path)[0]
    code, out = week_run(tmp_path, FakeClient())                   # Friday: the email hasn't gone out
    assert code == 0 and out["written"] == "true" and out["file"] == "digests/2026-10-26.md"
    assert "error" not in samples_of(tmp_path)[0]
    code, out = week_run(tmp_path, Broken())                       # a later rerun of the good digest: left alone
    assert out["written"] == "false"


def test_a_failed_digest_whose_email_went_out_is_left_alone(week_run, tmp_path):
    week_run(tmp_path, Broken(fail=("label",)))
    c = FakeClient()
    code, out = week_run(tmp_path, c, sent=True)
    assert code == 0 and out["written"] == "false" and c.calls == []
    assert "error" in samples_of(tmp_path)[0]


def test_no_key_writes_the_digest_without_calls_and_friday_rebuilds_it(week_run, tmp_path, capsys):
    c = FakeClient()
    code, out = week_run(tmp_path, c, key=False)
    assert code == 0 and out["written"] == "true" and c.calls == []
    assert not (tmp_path / "digests" / "samples" / "2026-10-26.json").exists()
    assert "the email will be held" in capsys.readouterr().err
    code, out = week_run(tmp_path, c)                              # Friday, with the key
    assert out["written"] == "true" and c.calls == ["label", "check", "verify"]


# ---------- a held week stays off the website (owner, 2026-12-05) ----------

def marker(md):
    return md.parent / "held" / f"{md.stem}.txt"


def test_a_held_send_writes_the_held_marker(monkeypatch, tmp_path, buttondown):
    md = week_files(tmp_path)
    assert email(monkeypatch, md, Broken()) == 3
    assert "subject: ConnectionError" in marker(md).read_text()


def test_a_failed_call_in_draft_mode_writes_the_marker_too(monkeypatch, tmp_path, buttondown):
    md = week_files(tmp_path)
    assert email(monkeypatch, md, Broken(), mode="draft") == 0
    assert marker(md).exists()


def test_a_clean_send_after_a_hold_deletes_the_marker(monkeypatch, tmp_path, buttondown):
    md = week_files(tmp_path)
    assert email(monkeypatch, md, Broken()) == 3 and marker(md).exists()
    assert email(monkeypatch, md, FakeClient()) == 0 and went_out(buttondown)
    assert not marker(md).exists()


def test_an_already_sent_week_is_never_marked(monkeypatch, tmp_path, buttondown):
    buttondown.state["existing"] = [{"id": "em_0", "status": "sent", "absolute_url": "u"}]
    md = week_files(tmp_path)
    assert email(monkeypatch, md, Broken()) == 0 and not marker(md).exists()


def test_an_example_or_dry_run_leaves_the_marker_alone(monkeypatch, tmp_path, buttondown):
    md = week_files(tmp_path)
    marker(md).parent.mkdir()
    marker(md).write_text("held earlier\n")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setattr(sample, "make_client", lambda: FakeClient())
    assert N.main([str(md), "--mode", "draft", "--example"], today=TODAY) == 0
    assert N.main([str(md), "--mode", "dry-run"], today=TODAY) == 0
    assert marker(md).read_text() == "held earlier\n"
