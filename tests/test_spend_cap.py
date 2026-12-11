"""Reaching the Claude spending limit fails the run and nothing is sent (Abigail, Dec 1, 2026): no digest, CSV, samples
or opening file (so nothing is committed, opened as an issue or emailed), no draft, no send, no note. Both ways of
reaching it count: the worst-case estimate before a call (refused up front) and the running tally of what the calls
cost. run.py and newsletter.py exit spend.CAP_EXIT (4, not the held 3), so the step fails and the notify job opens an
issue. No test calls the API: the client is a fake that returns fixed answers and usage."""
import json
import sys
import tempfile
from datetime import date
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))
import collect  # noqa: E402
import newsletter as N  # noqa: E402
import opening  # noqa: E402
import run  # noqa: E402
import sample  # noqa: E402
import spend  # noqa: E402
import subject as S  # noqa: E402
from test_weekly import TODAY, make_source  # noqa: E402

ROWS = {f"id{i}": {"comment": f"comment number {i} with enough words in it to count as usable text", "text_content": ""}
        for i in range(5)}


class FakeClient:
    """Stands in for anthropic.Anthropic(): answers the label, check, verify, opening and subject calls by their
    schema; each reports 1,000 input tokens and `out[kind]` output tokens (Sonnet 5.5 at $10 per million: 100,000
    tokens = $1.00; Haiku 5.5 at $0.50)."""

    def __init__(self, out=None):
        self.calls, self.out = [], {"label": 200, "check": 100, "verify": 100, "opening": 200, "subject": 100,
                                    **(out or {})}
        self.messages = self

    def create(self, *, model, max_tokens, messages, output_config, **kw):
        props = output_config["format"]["schema"]["properties"]
        if "summary" in props:
            what, ans = "label", {"summary": [{"sentence": "They oppose it.", "comments": [1]}],
                                  "labels": [{"index": i, "stance": "oppose"} for i in range(1, 6)], "themes": []}
        elif "labels" in props:
            what, ans = "check", {"labels": [{"index": i, "stance": "oppose"} for i in range(1, 6)]}
        elif "checks" in props:
            what, ans = "verify", {"checks": [{"pair": 1, "makes_point": True, "reason": "yes"}]}
        elif "supported" in props:   # the subject judge
            what, ans = "subject", {"supported": True, "unsupported": ""}
        elif "options" in props:
            what, ans = "subject", {"options": ["Agency plan drew the most comments"]}
        else:
            what, ans = "opening", {"sentences": []}
        self.calls.append(what)
        return NS(stop_reason="end_turn", content=[NS(type="text", text=json.dumps(ans))],
                  usage=NS(input_tokens=1_000, output_tokens=self.out[what]))


LIST = {"claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50)}


def test_prices_are_the_list_prices_in_every_table():
    # Anthropic list prices per million tokens (claude-api pricing table, cached 2026-11-03): Sonnet 5.5 $2 / $10,
    # Haiku 5.5 $0.10 / $0.50 (prompts up to 100K tokens; a comment is cut at sample.max_chars). The opening's table
    # said Sonnet $3 / $15 until 2026-12-01.
    assert spend.PRICES == LIST
    for stage in ("opening", "sample", "subject"):
        for m, p in spend.CONFIG[stage]["prices"].items():
            assert tuple(p) == LIST[m], (stage, m)
    assert opening.PRICES == {"claude-sonnet-5-5": LIST["claude-sonnet-5-5"]}
    assert {sample.MODEL, sample.CHECK_MODEL, opening.MODEL, S.MODEL} <= set(spend.PRICES)


def test_estimate_over_the_limit_refuses_before_any_call(monkeypatch):
    monkeypatch.setattr(spend, "LEDGER", spend.Ledger(0.03))    # a Sonnet call's worst case alone: 4,000 tokens = $0.04
    c = FakeClient()
    with pytest.raises(spend.CapReached, match="could take Claude spend"):
        sample.call(c, sample.MODEL, "prompt", sample.LABEL_SCHEMA)
    assert c.calls == []


def test_running_tally_over_the_limit_raises(monkeypatch):
    monkeypatch.setattr(spend, "LEDGER", spend.Ledger(1.0))
    with pytest.raises(spend.CapReached, match="passed the run's limit"):
        sample.call(FakeClient({"label": 100_000}), sample.MODEL, "prompt", sample.LABEL_SCHEMA)
    assert spend.LEDGER.usd == pytest.approx(1.002)


def test_a_model_with_no_price_is_refused_before_the_call():
    c = FakeClient()
    with pytest.raises(spend.CapReached, match="no price"):
        sample.call(c, "claude-new-model", "prompt", sample.LABEL_SCHEMA)
    assert c.calls == []


@pytest.mark.parametrize("cap, out, stops_after", [
    (0.03, {}, []),                                          # the label call's worst case ($0.041) won't fit
    (0.10, {"label": 10_000}, ["label"]),                    # the label call cost $0.102
    (0.10, {"label": 9_000, "check": 13_000}, ["label", "check"]),   # $0.0986 spent: the verify call's $0.002 won't fit
])
def test_the_summaries_do_not_swallow_the_limit(monkeypatch, cap, out, stops_after):
    # any other failure is an error line in the digest (summarize_docket), or no links (verify_citations); the
    # limit goes through
    monkeypatch.setattr(spend, "LEDGER", spend.Ledger(cap))
    c = FakeClient(out)
    with pytest.raises(spend.CapReached):
        sample.summarize_docket(c, "D-1", "title", 100, ROWS, list(ROWS))
    assert c.calls == stops_after


def test_the_opening_and_the_subject_do_not_swallow_the_limit(monkeypatch):
    monkeypatch.setattr(spend, "LEDGER", spend.Ledger(0.0001))
    c = FakeClient()
    monkeypatch.setattr(opening, "facts", lambda *a: ({"dockets": []}, ["D-1"]))
    with pytest.raises(spend.CapReached):
        opening.write(c, {}, [], {}, ["D-1"])
    with pytest.raises(spend.CapReached):
        S.make({"title": "A plan", "agency": "Agency", "code": "AAA", "docket": "AAA-2026-0001"}, c)
    assert c.calls == []


@pytest.fixture
def week(monkeypatch, tmp_path):
    """run.main for the test mirror's week, with samples of 2 dockets and the opening, all through the fake client."""
    src = make_source(Path(tempfile.mkdtemp()))
    real = collect.collect
    monkeypatch.setattr(collect, "collect", lambda today, s, **kw: real(today, src, **kw) | {"data_through": "2026-11-06"})
    monkeypatch.setattr(run, "ROOT", tmp_path)
    monkeypatch.setattr(sample, "sample_ids", lambda *a: list(ROWS))
    monkeypatch.setattr(sample, "fetch_rows", lambda *a: ROWS)
    gh = tmp_path / "gh_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(gh))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")   # without a key run.py makes no calls (the email then holds)

    def main(client, *args):
        monkeypatch.setattr(sample, "make_client", lambda: client)
        monkeypatch.setattr(sys, "argv", ["run.py", "--today", str(TODAY), "--samples", "2", "--opening", *args])
        return run.main()
    return main, tmp_path, gh


DOCKET = ["label", "check", "verify"]   # $0.0043 a docket with the fake's default usage


@pytest.mark.parametrize("out, cap, calls", [
    ({"label": 100_000}, "1.0", ["label"]),                  # the first call costs $1.002
    ({}, "0.043", DOCKET),                                   # the second docket's label call ($0.041 worst case) won't fit
    ({}, "0.047", DOCKET * 2),                               # both dockets ($0.0086); the opening's worst case won't fit
    ({"opening": 100_000}, "1.0", DOCKET * 2 + ["opening"]),   # the opening cost $1.002
])
def test_limit_reached_writes_nothing_and_fails(week, capsys, out, cap, calls):
    main, tmp, gh = week
    c = FakeClient(out)
    assert main(c, "--cap", cap) == spend.CAP_EXIT == 4
    assert c.calls == calls
    assert not (tmp / "digests").exists() or not [p for p in (tmp / "digests").rglob("*") if p.is_file()]
    assert not gh.exists() or "written=true" not in gh.read_text()
    assert "::error::SPEND CAP REACHED, nothing sent" in capsys.readouterr().err


def test_under_the_limit_the_digest_is_written(week, capsys):
    main, tmp, gh = week
    c = FakeClient()
    assert main(c) == 0
    assert c.calls == ["label", "check", "verify"] * 2 + ["opening"]
    assert (tmp / "digests" / "2026-10-26.md").exists() and "written=true" in gh.read_text()
    assert '"calls": 7' in capsys.readouterr().out


@pytest.fixture
def email(monkeypatch):
    sent = []
    monkeypatch.setattr(N, "send", lambda *a, mode="draft", **k: sent.append(mode) or {"action": "fake"})
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    return sent


def digest_copy(tmp_path, samples_usd=None, opening_usd=None) -> Path:
    """The committed Nov 16 digest and its CSV, copied, with the week's recorded samples and opening cost."""
    d = tmp_path / "digests"
    (d / "data").mkdir(parents=True)
    md = d / "2026-11-16.md"
    md.write_text((ROOT / "digests" / "2026-11-16.md").read_text(encoding="utf-8"), encoding="utf-8")
    (d / "data" / "2026-11-16.csv").write_text((ROOT / "digests" / "data" / "2026-11-16.csv").read_text(encoding="utf-8"),
                                               encoding="utf-8")
    for sub, usd in (("samples", samples_usd), ("openings", opening_usd)):
        if usd is not None:
            (d / sub).mkdir()
            (d / sub / "2026-11-16.json").write_text(json.dumps({"cost_usd": usd}))
    return md


@pytest.mark.parametrize("mode", ["send", "draft"])
@pytest.mark.parametrize("recorded, out, cap", [(0.9995, 100, []),                  # the week's samples left no room
                                                (0.0, 1_000_000, ["--cap", "0.4"])])  # the subject call cost $0.50
def test_the_email_step_sends_nothing_when_the_limit_is_reached(email, monkeypatch, tmp_path, capsys, mode, recorded,
                                                                out, cap):
    md = digest_copy(tmp_path, samples_usd=recorded)
    c = FakeClient({"subject": out})
    monkeypatch.setattr(sample, "make_client", lambda: c)
    assert N.main([str(md), "--mode", mode, *cap], today=date(2026, 11, 24)) == spend.CAP_EXIT == 4
    assert email == []
    assert c.calls == ([] if recorded else ["subject"])
    assert "::error::SPEND CAP REACHED, nothing sent" in capsys.readouterr().err


def test_the_email_step_counts_the_weeks_recorded_spend(email, monkeypatch, tmp_path):
    md = digest_copy(tmp_path, samples_usd=0.15, opening_usd=0.10)
    monkeypatch.setattr(sample, "make_client", lambda: FakeClient())
    assert N.main([str(md), "--mode", "draft"], today=date(2026, 11, 24)) == 0 and email == ["draft"]
    assert spend.LEDGER.usd == pytest.approx(0.25 + 2 * (1_000 * 0.1 + 100 * 0.5) / 1e6)   # the subject and its judge
    assert spend.LEDGER.calls == 2


def test_the_email_step_does_not_run_after_a_failed_run_step():
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "weekly.yml").read_text())
    steps = wf["jobs"]["weekly"]["steps"]
    i = next(n for n, s in enumerate(steps) if s.get("id") == "run")
    assert "continue-on-error" not in steps[i]
    for s in steps[i + 1:]:
        if s.get("name") in ("Commit the digest and CSV", "Open the digest as an issue (emails you)", "Email the digest"):
            assert "always()" not in str(s.get("if", "")) and "failure()" not in str(s.get("if", ""))


def test_the_limit_against_recorded_spend():
    # every samples and openings file in digests/: the most any week cost, with the samples' Sonnet calls repriced at
    # the higher $3 / $15 (x1.5), is at most a third of the limit
    most = {}
    for sub, factor in (("samples", 1.5), ("openings", 1.0)):
        for f in (ROOT / "digests" / sub).glob("*.json"):
            most[f.stem] = most.get(f.stem, 0.0) + factor * float(json.loads(f.read_text()).get("cost_usd") or 0)
    assert 0.15 < max(most.values()) <= spend.CAP_USD / 3
