import sys
from datetime import date, timedelta
from pathlib import Path

import duckdb
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
import collect  # noqa: E402
import report  # noqa: E402

TODAY = date(2026, 11, 8)           # a Sunday: the last complete week is Oct 26 - Nov 1
WS, WE = date(2026, 10, 26), date(2026, 11, 1)


def day(d: date) -> str:
    return d.isoformat() + "T05:00:00Z"


def make_source(tmp_path):
    """A small mirror: one docket per behaviour we care about."""
    con = duckdb.connect()
    con.execute("create table comments(docket_id varchar, agency_code varchar, posted_date varchar)")
    con.execute("create table dockets(docket_id varchar, agency_code varchar, title varchar, docket_type varchar, abstract varchar)")
    con.execute("create table documents(docket_id varchar, comment_end_date varchar)")
    rows = []

    def post(docket, agency, d, n):
        rows.extend([(docket, agency, d if isinstance(d, str) else day(d))] * n)

    # A: brand new, 300 posted across the week
    for i in range(3):
        post("A-1", "AAA", WS + timedelta(days=i), 100)
    # B: a jump: 4 prior weeks of 10 each, then 600 spread over the week
    for k in range(1, 5):
        post("B-1", "BBB", WS - timedelta(days=7 * k), 10)
    for i in range(6):
        post("B-1", "BBB", WS + timedelta(days=i), 100)
    # C: 1,000 posted on a single day, with older history -> bulk, and not new or a jump
    post("C-1", "CCC", date(2026, 3, 1), 5000)
    post("C-1", "CCC", date(2026, 10, 30), 1000)
    # D: 250 this week, comment period ends in 4 days, plus a junk date that must be ignored
    post("D-1", "DDD", "0000-12-30T00:00:00Z", 2)
    post("D-1", "DDD", date(2026, 10, 1), 10)
    post("D-1", "DDD", date(2026, 10, 28), 250)
    # E: posted only the week before -> not in this week's list
    post("E-1", "EEE", WS - timedelta(days=3), 50)
    # G: boundary days: Sun Oct 25 and Mon Nov 2 are outside, Mon Oct 26 and Sun Nov 1 inside
    post("G-1", "GGG", date(2026, 10, 25), 200)
    post("G-1", "GGG", date(2026, 10, 26), 200)
    post("G-1", "GGG", date(2026, 11, 1), 200)
    post("G-1", "GGG", date(2026, 11, 2), 200)
    con.executemany("insert into comments values (?, ?, ?)", rows)
    con.executemany("insert into dockets values (?, ?, ?, ?, ?)", [
        ("A-1", "AAA", "A new rule | with a pipe", "Rulemaking", "OPEN"), ("B-1", "BBB", "B title", "Rulemaking", None),
        ("C-1", "CCC", "C title", "Nonrulemaking",
         "This proposed rule would let the U.S. Department of Examples send notices by email.  It would also end paper mail."),
        ("D-1", "DDD", "D title", "Rulemaking", ""), ("G-1", "GGG", "G title", "Rulemaking", None)])
    con.executemany("insert into documents values (?, ?)", [
        ("D-1", "2026-11-12T04:59:59Z"), ("D-1", "0001-01-01T00:00:00Z"), ("A-1", None)])
    for t in ("comments", "dockets", "documents"):
        con.execute(f"copy {t} to '{tmp_path}/{t}.parquet' (format parquet)")
    return str(tmp_path)


def test_week_bounds_is_the_last_complete_monday_to_sunday():
    assert collect.week_bounds(date(2026, 11, 8)) == (WS, WE)     # Sunday
    assert collect.week_bounds(date(2026, 11, 9)) == (date(2026, 11, 2), date(2026, 11, 8))   # Monday
    assert collect.week_bounds(date(2026, 11, 11)) == (date(2026, 11, 2), date(2026, 11, 8))  # Wednesday


def test_counts_use_exact_week_boundaries_and_ignore_junk_dates():
    data = collect.collect(TODAY, make_source(Path(__import__("tempfile").mkdtemp())))
    by = {c["docket_id"]: c for c in data["counts"]}
    assert by["G-1"]["this_week"] == 400 and by["G-1"]["prior_week"] == 200      # Oct 25 and Nov 2 excluded
    assert by["D-1"]["this_week"] == 250                                         # the 0000-12-30 rows never count
    assert "E-1" not in by                                                       # nothing posted this week
    assert by["B-1"]["prior_avg"] == 10.0 and by["B-1"]["prior_week"] == 10
    assert [c["docket_id"] for c in data["counts"]][0] == "C-1"                  # sorted by this week, desc
    assert data["totals"] == {"this_week": 300 + 600 + 1000 + 250 + 400, "prior_week": 10 + 50 + 200 + 0, "dockets": 5}


def test_flags_new_jump_bulk_closing_and_first_posted_ignores_junk():
    data = collect.collect(TODAY, make_source(Path(__import__("tempfile").mkdtemp())))
    rows = {r["docket_id"]: r for r in report.annotate(data)}
    assert rows["A-1"]["new"] and not rows["A-1"]["jump"]
    assert rows["B-1"]["jump"] and not rows["B-1"]["new"] and rows["B-1"]["factor"] == 60.0
    # C-1 was dormant for four weeks, so 1,000 posted in one day is a jump by the rule, and a batch by the bulk rule
    assert rows["C-1"]["bulk"] and rows["C-1"]["jump"] and not rows["C-1"]["new"]
    assert not rows["B-1"]["bulk"]                                               # spread over six days
    assert rows["D-1"]["first_posted"] == "2026-10-01" and rows["D-1"]["closes"] == "2026-11-12"
    assert rows["D-1"]["closing"] and not rows["G-1"]["closing"]
    assert rows["G-1"]["total"] == 800


def test_render_has_sections_links_clean_titles_and_the_data_freshness_warning():
    src = make_source(Path(__import__("tempfile").mkdtemp()))
    data = collect.collect(TODAY, src)
    text = report.render(data, {"AAA": "Agency A"})
    assert text.startswith("# Regulations.gov comments, Oct 26 – Nov 1, 2026")
    assert "## Most comments posted" in text and "## New dockets drawing comments" in text
    assert "## Sudden jumps" in text and "## Comment periods closing soon" in text
    assert "[A-1](https://www.regulations.gov/docket/A-1) | Agency A | A new rule / with a pipe" in text   # pipe would break the table
    assert "likely a batch" in text                                                # C-1
    assert "⚠️" not in text                                                        # data runs through the end of the week
    data["data_through"] = "2026-10-30"
    assert "⚠️ The mirror only has posts through 2026-10-30" in report.render(data, {})


def test_a_week_with_no_candidates_still_renders():
    con = duckdb.connect()
    con.execute("create table comments(docket_id varchar, agency_code varchar, posted_date varchar)")
    con.execute("insert into comments values ('X-1', 'X', '2026-10-27T05:00:00Z')")
    tmp = Path(__import__("tempfile").mkdtemp())
    con.execute(f"copy comments to '{tmp}/comments.parquet' (format parquet)")
    con.execute("create table dockets(docket_id varchar, agency_code varchar, title varchar, docket_type varchar)")
    con.execute(f"copy dockets to '{tmp}/dockets.parquet' (format parquet)")
    con.execute("create table documents(docket_id varchar, comment_end_date varchar)")
    con.execute(f"copy documents to '{tmp}/documents.parquet' (format parquet)")
    text = report.render(collect.collect(TODAY, str(tmp)), {})
    assert "1 comments were posted across 1 dockets" in text and "| " not in text.split("---")[0]


# ---- fixes from the 2026-11-08 code review -----------------------------------

def test_titles_with_newlines_do_not_break_the_table():
    row = {"docket_id": "X-1", "agency": "XXX", "title": "A title\nthat wraps | and has a pipe", "this_week": 5, "prior_week": 1,
           "total": 9, "closes": None, "new": False, "jump": False, "bulk": False, "factor": 1.0, "first_posted": None,
           "bulk_share": 0.0, "bulk_day": None}
    out = "\n".join(report.table([row], {}))
    assert "A title that wraps / and has a pipe" in out and out.count("\n") == 2


def test_the_digest_file_is_written_last_so_a_failed_run_can_be_retried(monkeypatch, tmp_path):
    import run
    data = {"week_start": WS, "week_end": WE, "today": TODAY, "candidates": [], "history": {}, "info": {}, "busiest": {},
            "totals": {"this_week": 5, "prior_week": 1, "dockets": 1}, "data_through": "2026-11-06",
            "counts": [{"docket_id": "A-1", "agency": "A", "this_week": 5}]}      # no prior_week: writing the CSV fails
    monkeypatch.setattr(run, "ROOT", tmp_path)
    monkeypatch.setattr(collect, "collect", lambda today, src: data)
    monkeypatch.setattr(sys, "argv", ["run.py", "--today", "2026-11-08"])
    with pytest.raises(KeyError):
        run.main()
    assert not (tmp_path / "digests" / "2026-10-26.md").exists()   # an existing digest means "done", so it must come last


# ---- the narrative style ------------------------------------------------------

def test_story_style_leads_with_prose_and_puts_the_table_after_it():
    data = collect.collect(TODAY, make_source(Path(__import__("tempfile").mkdtemp())))
    text = report.render(data, {"AAA": "Agency A"}, style="story")
    head, _, tail = text.partition("## The numbers")
    assert head.startswith("# Regulations.gov comments, Oct 26 – Nov 1, 2026")
    assert "comments were posted across 5 dockets" in head
    # 2026-11-27: no week-over-week percentages or top-3 share in the prose; they are in the table
    assert "the top 3 dockets drew" not in head and "than the week before" not in head and "up from" not in head
    assert "|" not in head.replace("A / title", "")              # no table before the numbers section
    assert "| Docket |" in tail
    assert "of the week's posts came on Oct 30, so this looks like a batch release" in head
    assert "## Also moving" in head and "new in the past four weeks (first comment Oct 26)" in head
    assert "2026-" not in head                                   # dates are written for people, not as ISO strings


def test_story_sample_sentence_says_all_when_the_whole_sample_agrees():
    import sample as s
    r = {"readable_ids": list("abcde"), "stances": {"oppose": 5, "support": 0, "mixed": 0, "unclear": 0, "off_topic": 0},
         "duplicate_groups": []}
    assert report.sample_sentence(r) == "In a random sample of 5, all 5 opposed; a script found no near-copies among them."
    r["stances"] = {"oppose": 3, "support": 2, "mixed": 0, "unclear": 0, "off_topic": 0}
    assert "3 opposed and 2 supported" in report.sample_sentence(r) and s is not None


def test_story_quotes_the_first_sentence_of_a_real_abstract_and_skips_placeholders():
    data = collect.collect(TODAY, make_source(Path(__import__("tempfile").mkdtemp())))
    assert data["info"]["C-1"]["abstract"].startswith("This proposed rule would let the U.S. Department")
    head = report.render(data, {}, style="story").partition("## The numbers")[0]
    assert "From the docket's abstract: “This proposed rule would let the U.S. Department of Examples send notices by email.”" in head
    assert "It would also end paper mail" not in head      # first sentence only
    assert head.count("From the docket's abstract") == 1   # A-1's "OPEN" placeholder is skipped


def test_collect_works_on_a_mirror_without_an_abstract_column(tmp_path):
    src = make_source(tmp_path)
    con = duckdb.connect()
    con.execute(f"copy (select * exclude (abstract) from read_parquet('{src}/dockets.parquet')) to '{src}/d2.parquet' (format parquet)")
    import os
    os.replace(f"{src}/d2.parquet", f"{src}/dockets.parquet")
    data = collect.collect(TODAY, src)
    assert data["info"]["C-1"]["abstract"] == "" and "From the docket's abstract" not in report.render(data, {}, style="story")


def test_also_moving_is_one_line_per_docket_capped_and_says_what_it_leaves_out():
    # 2026-11-27: a docket that is both new and closing soon is listed once, with both flags; only the
    # ALSO_N busiest are listed, and the digest says how many others met the rules
    base = {"title": "T", "agency": "A", "first_posted": "2026-11-10", "closes": "2026-11-24", "factor": 1.0,
            "jump": False, "total": 1}
    rows = [dict(base, docket_id=f"X-{i}", this_week=1000 - i, new=True, closing=(i == 0)) for i in range(8)]
    data = {"counts": [{"docket_id": "Z-1"}], "today": date(2026, 11, 18)}
    listed, left = report.also_moving(data, rows, top_n=0)
    assert [r["docket_id"] for r in listed] == [f"X-{i}" for i in range(report.ALSO_N)] and left == 8 - report.ALSO_N
    line = report.also_line(rows[0], {})
    assert line == "**T** (A): new in the past four weeks (first comment Nov 10); 1,000 comments this week; closes Nov 24."
    text = "\n".join(report.story({**data, "totals": {"this_week": 1, "prior_week": 0, "dockets": 1}}, {}, None, rows, top_n=0))
    assert text.count("**T** (A)") == report.ALSO_N and "3 more dockets new, jumping or closing soon are in" in text


def test_digest_ends_with_the_how_this_is_made_line():
    # 2026-11-28: one line at the end linking the about page; "Written with Claude." only with Claude-written text
    src = make_source(Path(__import__("tempfile").mkdtemp()))
    data = collect.collect(TODAY, src)
    link = ("[How this is made](https://reg-comments-weekly.abigailhaddad.com/about) · "
            "[Code](https://github.com/abigailhaddad/reg-comments-weekly)")
    for style in ("table", "story"):
        assert report.render(data, {}, style=style).rstrip("\n").splitlines()[-1] == link
        kept = {"status": "kept", "model": "m", "cost_usd": 0.0, "sentences": []}
        assert report.render(data, {}, style=style, opening=kept).rstrip("\n").splitlines()[-1] == \
            "Written with Claude. " + link
    assert report.how_line(False) == link
    # and that line is all there is after the rule: no model, cost, mirror or threshold notes (they are on about.md)
    for style in ("table", "story"):
        tail = report.render(data, {}, style=style).split("\n---\n")[-1]
        assert tail.strip() == link


def test_every_digest_states_its_data_through_date():
    # 2026-11-28: readers need the as-of date; it is in the intro sentence, in both styles
    src = make_source(Path(__import__("tempfile").mkdtemp()))
    data = collect.collect(TODAY, src)
    assert data["data_through"]
    want = f"Counts through {report.nice_day(data['data_through'])}. "
    for style in ("table", "story"):
        intro = report.render(data, {}, style=style).split("\n\n")
        assert any(p.startswith(f"{data['totals']['this_week']:,} comments were posted") and want in p for p in intro), style
    data["data_through"] = "2026-10-30"
    assert "Counts through Oct 30. " in report.render(data, {}, style="story")


# ---- 2026-11-29: a week is built only once the mirror covers it -------------------------------------------------
# The Nov 16-22 digest was built on Nov 24 from a mirror with posts only through Nov 20; it was written once, with
# the mirror_short warning, and never redone, because an existing digest meant "done".

def _days(**zero) -> dict:
    """The week's posts per day in the mirror: 5 a day, except the days named (d0 = Monday ... d6 = Sunday) at 0."""
    return {(WS + timedelta(days=i)).isoformat(): 0 if f"d{i}" in zero else 5 for i in range(7)}


def _data(through: str, days: dict | None = None) -> dict:
    return {"week_start": WS, "week_end": WE, "today": TODAY, "candidates": [], "history": {}, "info": {}, "busiest": {},
            "days": days if days is not None else _days(),
            "totals": {"this_week": 5, "prior_week": 1, "dockets": 1}, "data_through": through,
            "counts": [{"docket_id": "A-1", "agency": "A", "this_week": 5, "prior_week": 1, "prior_avg": 1.0}]}


def _run(monkeypatch, tmp_path, through, *args, sent=False, days=None, api=None):
    """run.main() for the week of WS with the mirror's data through `through`; returns (exit code, $GITHUB_OUTPUT).
    `api` stands in for regulations.gov's per-day totals (a dict, or a function); never the network."""
    import run
    monkeypatch.setattr(run, "ROOT", tmp_path)
    monkeypatch.setattr(collect, "collect", lambda today, src: _data(through, days))
    asked = []

    def api_total(d):
        asked.append(d)
        if callable(api):
            return api(d)
        if api is None:
            raise AssertionError(f"the API was asked about {d}, a day the mirror has posts for")
        return api[d]
    monkeypatch.setattr(collect, "api_day_total", api_total)
    _run.asked = asked
    monkeypatch.setattr(run, "email_sent", lambda ws: sent)
    gh = tmp_path / "gh_output"
    gh.write_text("")
    monkeypatch.setenv("GITHUB_OUTPUT", str(gh))
    monkeypatch.setattr(sys, "argv", ["run.py", "--today", "2026-11-08", *args])
    return run.main(), dict(l.split("=", 1) for l in gh.read_text().splitlines())


def test_covers_needs_posts_dated_after_the_week():
    assert collect.covers("2026-11-02", WE) and not collect.covers("2026-11-01", WE)
    assert not collect.covers("2026-10-30", WE) and not collect.covers(None, WE)


def test_a_short_mirror_writes_nothing_and_holds(monkeypatch, tmp_path, capsys):
    """Mirror through Fri Oct 30 (or Sun Nov 1, the week's last day): no digest, no CSV, no file output (so the issue
    and email steps don't run), exit 3."""
    for through in ("2026-10-30", "2026-11-01"):
        code, out = _run(monkeypatch, tmp_path, through)
        assert code == 3 and out["file"] == "" and out["written"] == "false"
        assert not (tmp_path / "digests" / "2026-10-26.md").exists()
        assert not (tmp_path / "digests" / "data" / "2026-10-26.csv").exists()
        assert "HELD" in capsys.readouterr().out


def test_allow_short_writes_the_week_with_its_warning(monkeypatch, tmp_path):
    code, out = _run(monkeypatch, tmp_path, "2026-10-30", "--allow-short")
    md = (tmp_path / "digests" / "2026-10-26.md").read_text()
    assert code == 0 and out["written"] == "true" and report.built_short(md)


def test_a_short_digest_not_yet_emailed_is_rebuilt_once_the_mirror_covers_the_week(monkeypatch, tmp_path):
    _run(monkeypatch, tmp_path, "2026-10-30", "--allow-short")
    code, _ = _run(monkeypatch, tmp_path, "2026-10-31")                 # still short: held, the short file stays
    assert code == 3 and report.built_short((tmp_path / "digests" / "2026-10-26.md").read_text())
    code, out = _run(monkeypatch, tmp_path, "2026-11-03")
    md = (tmp_path / "digests" / "2026-10-26.md").read_text()
    assert code == 0 and out["written"] == "true" and out["file"] == "digests/2026-10-26.md"
    assert not report.built_short(md) and "Counts through Nov 3" in md


def test_a_short_digest_already_emailed_and_a_complete_digest_are_left_alone(monkeypatch, tmp_path):
    _run(monkeypatch, tmp_path, "2026-10-30", "--allow-short")
    code, out = _run(monkeypatch, tmp_path, "2026-11-03", sent=True)
    assert code == 0 and out["written"] == "false"
    assert report.built_short((tmp_path / "digests" / "2026-10-26.md").read_text())
    (tmp_path / "digests" / "2026-10-26.md").unlink()
    _run(monkeypatch, tmp_path, "2026-11-03")
    code, out = _run(monkeypatch, tmp_path, "2026-11-05")
    assert code == 0 and out["written"] == "false"                       # complete digests are never rewritten


def test_the_nov_16_digest_counts_as_built_short():
    """The first Nov 16-22 digest (mirror through Nov 20; kept as a fixture since the Nov 30 rebuild) is recognised as
    short; the rebuilt one and its neighbours are not."""
    assert report.built_short((ROOT / "tests" / "fixtures" / "short" / "2026-11-16.md").read_text())
    assert not report.built_short((ROOT / "digests" / "2026-11-16.md").read_text())
    assert not report.built_short((ROOT / "digests" / "2026-11-09.md").read_text())


def test_email_sent_reads_buttondown_only_with_a_key_and_a_failed_read_counts_as_sent(monkeypatch):
    import run
    import topic_mail.core as core
    monkeypatch.delenv("BUTTONDOWN_API_KEY", raising=False)
    assert run.email_sent(WS) is False
    monkeypatch.setenv("BUTTONDOWN_API_KEY", "x")
    monkeypatch.setattr(core, "find_edition", lambda topic, edition: [{"status": "draft"}])
    assert run.email_sent(WS) is False
    monkeypatch.setattr(core, "find_edition", lambda topic, edition: [{"status": "sent"}])
    assert run.email_sent(WS) is True

    def boom(topic, edition):
        raise RuntimeError("rate limited")
    monkeypatch.setattr(core, "find_edition", boom)
    assert run.email_sent(WS) is True


# ---- 2026-12-01: a day missing from the mirror holds the week ----------------------------------------------------
# On Dec 1 the mirror had 1,047 posts for Mon Nov 30 and 0 for Sun Nov 29, which regulations.gov's API listed 62 for.
# covers() passed (posts dated after the week's Sunday exist), so the Nov 23-29 digest would have been built a day short.

def test_day_counts_fills_every_day_of_the_week(tmp_path):
    src = make_source(tmp_path)
    days = collect.day_counts(duckdb.connect(), src, WS, WE)
    assert list(days) == [(WS + timedelta(days=i)).isoformat() for i in range(7)]
    assert all(isinstance(n, int) for n in days.values()) and sum(days.values()) > 0
    assert collect.collect(TODAY, src)["days"] == days


def test_day_gaps_only_asks_about_empty_days_and_flags_the_ones_the_api_has():
    asked = []

    def api(d):
        asked.append(d)
        return {"2026-10-31": 0, "2026-11-01": 62}[d]
    gaps = collect.day_gaps(_days(d5=0, d6=0), api)
    assert asked == ["2026-10-31", "2026-11-01"]                   # days with posts are never asked about
    assert gaps == ["2026-11-01: 0 posts in the mirror, 62 on regulations.gov"]   # Sat with 0 in both is quiet
    assert collect.day_gaps(_days(), api) == [] and asked == ["2026-10-31", "2026-11-01"]


def test_day_gaps_counts_a_failed_api_check_as_a_gap():
    def api(d):
        raise OSError("HTTP Error 429: Too Many Requests")
    gaps = collect.day_gaps(_days(d6=0), api)
    assert len(gaps) == 1 and gaps[0].startswith("2026-11-01: 0 posts in the mirror, and regulations.gov's API could not")
    assert "429" in gaps[0]


def test_a_day_missing_from_the_mirror_holds_the_week(monkeypatch, tmp_path, capsys):
    """Mirror through Nov 2 (covers() passes) but nothing for Sun Nov 1, which the API has 62 for: nothing is
    written, no file output, exit 3."""
    code, out = _run(monkeypatch, tmp_path, "2026-11-02", days=_days(d6=0), api={"2026-11-01": 62})
    assert code == 3 and out["file"] == "" and out["written"] == "false"
    assert not (tmp_path / "digests" / "2026-10-26.md").exists()
    assert not (tmp_path / "digests" / "data" / "2026-10-26.csv").exists()
    msg = capsys.readouterr().out
    assert "HELD" in msg and "2026-11-01: 0 posts in the mirror, 62 on regulations.gov" in msg


def test_a_weekday_missing_from_the_mirror_holds_and_allow_short_does_not_override_it(monkeypatch, tmp_path):
    code, out = _run(monkeypatch, tmp_path, "2026-11-02", "--allow-short", days=_days(d2=0), api={"2026-10-28": 10819})
    assert code == 3 and out["file"] == "" and not (tmp_path / "digests" / "2026-10-26.md").exists()


def test_an_api_failure_on_an_empty_day_holds_the_week(monkeypatch, tmp_path):
    def down(d):
        raise OSError("timed out")
    code, out = _run(monkeypatch, tmp_path, "2026-11-02", days=_days(d5=0), api=down)
    assert code == 3 and out["file"] == "" and not (tmp_path / "digests" / "2026-10-26.md").exists()


def test_a_quiet_day_with_no_posts_anywhere_is_not_a_gap(monkeypatch, tmp_path):
    """Sat Nov 21, 2026 had 0 posts in the mirror and 0 on regulations.gov: the week is built and sent as normal."""
    code, out = _run(monkeypatch, tmp_path, "2026-11-02", days=_days(d5=0), api={"2026-10-31": 0})
    assert code == 0 and out["written"] == "true" and out["file"] == "digests/2026-10-26.md"
    assert _run.asked == ["2026-10-31"]


def test_a_full_week_never_calls_the_api(monkeypatch, tmp_path):
    code, out = _run(monkeypatch, tmp_path, "2026-11-02")             # api=None: any call fails the test
    assert code == 0 and out["written"] == "true" and _run.asked == []


def test_allow_short_checks_only_the_days_the_mirror_reaches(monkeypatch, tmp_path):
    """Mirror through Fri Oct 30 with --allow-short: Sat and Sun are short (the warning says so), not missing."""
    code, out = _run(monkeypatch, tmp_path, "2026-10-30", "--allow-short", days=_days(d5=0, d6=0))
    assert code == 0 and out["written"] == "true" and _run.asked == []


def test_titles_are_cut_at_a_word_and_never_end_on_a_function_word():
    """Digest of Nov 16-22, 2026: "Pacific Island Fisheries; Commercial Fishing in the Pacific Remote Islands Marine
    Natio..." was cut mid-word at 90 characters."""
    t = ("Pacific Island Fisheries; Commercial Fishing in the Pacific Remote Islands Marine National Monument; "
         "Pacific Remote Islands Marine National Monument Fishing Regulations and Other Matters of Interest")
    assert report.cut(t, 150).endswith("; Pacific Remote Islands Marine National Monument…")
    assert report.cut(t, 50) == "Pacific Island Fisheries; Commercial Fishing…"   # not "... Fishing in the"
    for limit in range(20, 160, 7):
        c = report.cut(t, limit)
        assert len(c) <= limit + 1 and c.endswith("…")
        last = c[:-1].split()[-1].lower()
        assert last not in report.FUNCTION_WORDS and t.startswith(c[:-1])
        assert t[len(c) - 1] in " ;,:"    # cut at a word boundary (trailing punctuation dropped)
    assert report.cut("Short title", 150) == "Short title"
    assert report.short_title("Commercial Fishing in the Pacific Remote Islands", 30) == "Commercial Fishing…"
    assert report.cut("Rules for Cutting (Administrative Requirements) Again", 25) == "Rules for Cutting…"


def test_a_trailing_document_code_is_set_off_from_the_title():
    assert report.clean_title("Cutting Administrative Requirements for Excellence (CARE) in Patient Care. CMS-3484-P") \
        == "Cutting Administrative Requirements for Excellence (CARE) in Patient Care (CMS-3484-P)"
    assert report.clean_title("Federal Scholarship Tax Credit (REG-117199-25)") == \
        "Federal Scholarship Tax Credit (REG-117199-25)"
    assert report.clean_title("Rangeland Management") == "Rangeland Management"
    assert report.clean_title("A rule | with a pipe") == "A rule / with a pipe"


def test_new_says_how_new():
    assert report.T["also_new"].format(day="Nov 10") == "new in the past four weeks (first comment Nov 10)"
    assert report.NEW_WITHIN_DAYS == 21    # 21 days before the week plus the week itself: four weeks


def test_a_week_the_mirror_does_not_cover_has_no_week_over_week_change():
    """The short-week guard (9589501) holds the digest and the email; the table style also drops the percentage, so a
    short week built with --allow-short never shows one."""
    assert "on the week before" not in report.render(_data("2026-10-30"), names={}, style="table")
    assert "on the week before" not in report.render(_data("2026-11-01"), names={}, style="table")
    assert "(+400% on the week before)" in report.render(_data("2026-11-02"), names={}, style="table")
    for through in ("2026-10-30", "2026-11-02"):    # the story style never has one
        assert "%" not in report.render(_data(through), names={}, style="story").split("## ")[0]


def test_also_moving_counts_every_docket_that_met_the_rules():
    # 2026-12-01: story_parts used to keep only the first SECTION_N closing-soon dockets (by close date) before
    # "Also moving" ranked and counted them, so a busy docket closing later, and the count of the rest, were lost.
    base = {"title": "T", "agency": "A", "first_posted": "2026-01-01", "factor": 1.0, "jump": False, "new": False,
            "total": 1, "closing": True}
    n = report.SECTION_N + 4
    rows = [dict(base, docket_id=f"C-{i}", this_week=300 + i, closes=f"2026-11-{10 + i:02d}") for i in range(n)]
    listed, left = report.also_moving({"counts": [], "today": date(2026, 11, 18)}, rows, top_n=0)
    assert [r["docket_id"] for r in listed][0] == f"C-{n - 1}"   # the busiest closes last
    assert left == n - report.ALSO_N


def test_a_day_a_person_accepts_going_without_is_built_and_said_plainly(monkeypatch, tmp_path):
    # 2026-12-01: a day the mirror never loads would hold the week for good; a manual run can accept it, and the
    # email says so with regulations.gov's number
    code, out = _run(monkeypatch, tmp_path, "2026-11-02", "--accept-missing", "2026-11-01",
                     days=_days(d6=0), api={"2026-11-01": 62})
    assert code == 0 and out["written"] == "true"
    md = (tmp_path / "digests" / "2026-10-26.md").read_text()
    assert "These counts leave out Nov 1" in md and "62 comments" in md


def test_accepting_one_day_does_not_excuse_another(monkeypatch, tmp_path):
    code, out = _run(monkeypatch, tmp_path, "2026-11-02", "--accept-missing", "2026-11-01",
                     days=_days(d5=0, d6=0), api={"2026-10-31": 40, "2026-11-01": 62})
    assert code == 3 and out["written"] == "false"


def test_the_worker_never_passes_an_accepted_day():
    # the newsletter-cron Worker dispatches with {scheduled: "true"} only; accept_missing comes only from a person
    wf = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "weekly.yml").read_text()
    assert "ACCEPT: ${{ inputs.accept_missing }}" in wf
