"""2026-11-28: the newsletter email (src/newsletter.py), built from a committed digest and its CSV, follows the
house rules, finds each docket's ID, and hands topic_mail the right topic, edition and mode."""
import csv
import re
import sys
import tempfile
from datetime import date
from pathlib import Path

import pytest
from topic_mail import checks

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))
import collect  # noqa: E402
import newsletter as N  # noqa: E402
import report  # noqa: E402
from test_weekly import TODAY, make_source  # noqa: E402

DIGEST = ROOT / "tests" / "fixtures" / "short" / "2026-11-16.md"   # the first (short) build; digests/ now has the full week
ALL = sorted((ROOT / "digests").glob("2026-*.md"))
HOW_URL = "https://reg-comments-weekly.abigailhaddad.com/about"
REPO_URL = "https://github.com/abigailhaddad/reg-comments-weekly"


@pytest.fixture
def calls(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)   # main() makes the subject's model call only with a key
    seen = []

    def fake_send(topic, subject, body, edition, mode="draft", preview_to=None, **kw):
        seen.append({"topic": topic, "subject": subject, "body": body, "edition": edition, "mode": mode,
                     "preview_to": preview_to})
        return {"action": "fake", "id": "em_1", "status": "draft", "url": None}
    monkeypatch.setattr(N, "send", fake_send)
    return seen


def new_format_digest(data_through=None, samples=None) -> Path:
    """A digest as report.py writes it now (story style), with its CSV, from the test mirror in test_weekly."""
    data = collect.collect(TODAY, make_source(Path(tempfile.mkdtemp())))
    if data_through:
        data["data_through"] = data_through
    d = Path(tempfile.mkdtemp()) / "digests"
    (d / "data").mkdir(parents=True)
    ws = data["week_start"]
    with open(d / "data" / f"{ws}.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["docket_id", "agency", "posted_this_week", "posted_prior_week", "mean_posted_prior_4_weeks"])
        w.writerows([c["docket_id"], c["agency"], c["this_week"], c["prior_week"], c["prior_avg"]] for c in data["counts"])
    samples = samples or [{"docket_id": "C-1", "readable_ids": ["x"] * 5, "stances": {"oppose": 5}, "duplicate_groups": [],
                           "summary": "Every commenter opposes the change."}]
    (d / f"{ws}.md").write_text(report.render(data, {"AAA": "Agency A"}, samples=samples, style="story"))
    return d / f"{ws}.md"


def test_topic_is_the_hub_tag():
    # must equal the tag in data-stories src/data_stories/site.yaml exactly, or topic_mail refuses to send
    assert N.TOPIC == "Regulations.gov weekly"


def check_house_rules(subject: str, body: str):
    lines = body.splitlines()
    assert not [x for x in lines if x.lstrip().startswith(">")], "no quote lines"
    assert "“" not in body and "abstract" not in body.lower(), "the abstract quote stays on the page"
    assert "## Top item" in lines
    assert len(re.findall(r"\d[\d,.]*", lines[0])) <= 1, "at most one number in the lead"
    assert not [x for x in lines if x.startswith("#") and re.search(r"\d", x)], "no counts in headings"
    assert subject.startswith("Regulations.gov comments") and len(subject) <= 70
    assert not re.search(r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\w* \d|\b20\d\d\b", subject), \
        "no date in the subject (2026-11-30)"
    assert not re.search(r"\d[\d,]{2,}", subject), "no counts in the subject"
    assert not subject.endswith(("…", "...")), "cut at a word, without an ellipsis"
    for text in re.findall(r"\[([^\]]+)\]\(", body):   # links show docket IDs or short phrases, never a whole title
        assert len(text) <= 25, text
    top = lines[lines.index("## Top item") + 2]
    assert body.count(top) == 1, "the top item is not repeated below"
    claude = lines[-1].startswith("Written with Claude.")   # only with sample summaries; pinned in the tests below
    assert not checks.footer_problems(body, HOW_URL, REPO_URL, claude=claude)


@pytest.mark.parametrize("f", ALL, ids=lambda f: f.stem)
def test_house_rules_on_every_committed_digest(f):
    subject, body = N.build(f)
    check_house_rules(subject, body)
    assert not checks.footer_problems(body, HOW_URL, REPO_URL, claude=True)   # every committed digest has sample summaries


def test_rendered_email_from_a_committed_digest():
    subject, body = N.build(DIGEST)
    # no model call here (no client): the top docket's title, cut at a word to fit 70 characters
    assert subject == "Regulations.gov comments: Electronic Disclosure by Group Health Plans"
    # the lead's total is the CSV's sum, the same number as the digest's own intro
    assert body.startswith("35,704 comments were posted on regulations.gov this week")
    assert DIGEST.read_text().splitlines()[2].startswith("35,704 comments were posted")
    top = body.split("## Top item", 1)[1].split("\n## ", 1)[0]
    assert "**[EBSA-2026-0331](https://www.regulations.gov/docket/EBSA-2026-0331)** · Electronic Disclosure" in top
    more = body.split("## " + report.T["email_more_heading"], 1)[1].split("\n## ", 1)[0]
    assert "[CMS-2026-3631](" in more and "[USCIS-2026-0397](" in more   # "U.S. Citizenship ..." has a ". " in it
    also = body.split("## " + report.T["also_heading"], 1)[1]
    assert also.count("\n- [") == 7 and "- [IRS-2026-1354](https://www.regulations.gov/docket/IRS-2026-1354) · " in also
    assert "The numbers" not in body and "| Docket |" not in body
    assert "[The week's page](https://reg-comments-weekly.abigailhaddad.com/2026-11-16.html)" in body


def test_every_id_matches_the_digests_own_table():
    # a second route to each ID: the digest's table links the docket ID next to its title
    for f in ALL:
        md = f.read_text()
        table = {m.group(1): m.group(2).strip().replace("...", "")[:40]
                 for m in re.finditer(r"^\| \[([^\]]+)\]\([^)]*\) \| [^|]* \| ([^|]*) \|", md, re.M)}
        _, body = N.build(f)
        entries = re.findall(r"\[([A-Z][A-Z0-9-]+)\]\(https://www\.regulations\.gov/docket/\1\)\**? · (.*)", body)
        assert entries
        for d, rest in entries:
            assert d in table, (f.name, d)
            assert rest.startswith(table[d][:30]) or table[d].startswith(rest[:30].replace("...", "")), (f.name, d)


def test_new_format_digest():
    md = new_format_digest()
    subject, body = N.build(md, {"AAA": "Agency A"})
    check_house_rules(subject, body)
    assert "**[C-1](https://www.regulations.gov/docket/C-1)** · C title" in body.split("## Top item")[1]
    assert "[B-1](" in body and "[G-1](" in body
    also = body.split("## " + report.T["also_heading"], 1)[1]
    assert "- [A-1](https://www.regulations.gov/docket/A-1) · A new rule / with a pipe (Agency A): new" in also
    assert "- [D-1](" in also
    assert not checks.footer_problems(body, HOW_URL, REPO_URL, claude=True)


def test_an_ambiguous_also_moving_line_is_left_out(tmp_path, capsys):
    md = new_format_digest()
    rows = list(csv.reader(open(md.parent / "data" / f"{md.stem}.csv")))
    a1 = next(r for r in rows if r[0] == "A-1")
    rows.append(["A-2", a1[1], a1[2], "0", "0"])   # another AAA docket with the same count
    with open(md.parent / "data" / f"{md.stem}.csv", "w", newline="") as fh:
        csv.writer(fh).writerows(rows)
    _, body = N.build(md, {"AAA": "Agency A"})
    assert "[A-1](" not in body and "[A-2](" not in body and "[D-1](" in body
    assert "left out of the email" in capsys.readouterr().err
    # 2026-12-01: and the email counts it: a dropped line is never silent
    assert "1 more docket new, jumping or closing soon is not listed here." in body


def test_a_featured_docket_with_no_csv_row_stops_the_email():
    md = new_format_digest()
    csv_path = md.parent / "data" / f"{md.stem}.csv"
    csv_path.write_text("\n".join(l for l in csv_path.read_text().splitlines() if not l.startswith("C-1,")))
    with pytest.raises(SystemExit):
        N.build(md, {"AAA": "Agency A"})


def test_default_is_a_draft_of_the_week(calls):
    assert N.main([str(DIGEST)]) == 0
    c = calls[0]
    assert c["topic"] == "Regulations.gov weekly" and c["mode"] == "draft" and c["edition"] == "2026-11-16"
    assert c["preview_to"] is None


def test_send_of_the_last_complete_week(calls):
    assert N.main([str(ALL[0]), "--mode", "send"], today=date(2026, 11, 3)) == 0   # 10-26 had the whole week
    assert calls[0]["mode"] == "send"


def test_send_held_when_the_mirror_stopped_early(calls, capsys):
    # held -> red: 11-16's digest says the mirror only had posts through Nov 20; the draft is saved, exit 3
    assert N.main([str(DIGEST), "--mode", "send"], today=date(2026, 11, 24)) == N.HELD == 3
    assert calls[0]["mode"] == "draft" and "NOT SENDING" in capsys.readouterr().err
    md = new_format_digest(data_through="2026-10-30")
    assert "mirror stopped" in N.held_reason(md, TODAY)
    assert N.held_reason(new_format_digest(), TODAY) is None


def test_send_held_when_the_digest_is_not_last_weeks(calls):
    assert N.main([str(ALL[0]), "--mode", "send"], today=date(2026, 11, 10)) == N.HELD
    assert calls[0]["mode"] == "draft"


def test_example_is_a_labelled_draft_with_its_own_edition(calls):
    assert N.main([str(DIGEST), "--example", "--preview-to", "me@example.com"]) == 0
    c = calls[0]
    assert c["subject"] == "[Example] Regulations.gov comments: Electronic Disclosure by Group Health Plans"
    assert c["mode"] == "draft"
    assert c["edition"] == "2026-11-16-example" and c["preview_to"] == ["me@example.com"]


def test_example_never_sends(calls):
    with pytest.raises(SystemExit):
        N.main([str(DIGEST), "--example", "--mode", "send"])
    assert calls == []


def test_print_sends_nothing(calls, capsys):
    assert N.main([str(DIGEST), "--print"]) == 0
    assert calls == [] and "## Top item" in capsys.readouterr().out


def test_comment_links_in_the_summary_reach_the_email():
    sentences = [{"sentence": "They want the old deadline back.", "kept": [{"number": 2, "comment_id": "C-1-0002"}],
                  "dropped": []},
                 {"sentence": "Some cite cost.", "kept": [], "dropped": [{"number": 4, "comment_id": "C-1-0004", "reason": "no"}]}]
    samples = [{"docket_id": "C-1", "readable_ids": ["x"] * 5, "stances": {"oppose": 5}, "duplicate_groups": [],
                "summary": "They want the old deadline back. Some cite cost.", "summary_sentences": sentences}]
    subject, body = N.build(new_format_digest(samples=samples), {"AAA": "Agency A"})
    assert "They want the old deadline back ([2](https://www.regulations.gov/comment/C-1-0002)). Some cite cost." in body
    assert "C-1-0004" not in body
    check_house_rules(subject, body)


def test_the_email_says_how_many_dockets_it_leaves_out():
    # 2026-12-01: when a cap cuts a list, the email says so with numbers. The Nov 16 digest features 3 of the CSV's
    # 297 dockets and says 1 more docket met the "Also moving" rules; the email carries both counts.
    f = ROOT / "digests" / "2026-11-16.md"
    _, body = N.build(f)
    rows = N.load_csv(f.parent / "data" / "2026-11-16.csv")
    assert len(rows) == 297 and "across 297 dockets" in f.read_text()   # the same total, two routes
    assert "These 3 drew the most comments posted this week, of 297 dockets with any." in body
    assert N.also_left(f.read_text()) == 1
    also = body.split("## " + report.T["also_heading"], 1)[1]
    assert also.count("\n- [") == 5 and "1 more docket new, jumping or closing soon is not listed here." in also


def test_no_cut_note_when_nothing_is_left_out():
    md = new_format_digest()
    text = md.read_text()
    assert N.also_left(text) == 0
    rows = N.load_csv(md.parent / "data" / f"{md.stem}.csv")
    featured, _ = N.parse(text)
    _, body = N.build(md, {"AAA": "Agency A"})
    assert "not listed here" not in body
    # the test mirror has more dockets than are featured, so that note is there, with the CSV's count
    assert f"These {len(featured)} drew the most comments posted this week, of {len(rows)} dockets with any." in body
    # with every docket featured, there is nothing to say
    csv_path = md.parent / "data" / f"{md.stem}.csv"
    ids = {N.featured_docket(f, rows, {"AAA": "Agency A"}) for f in featured}
    csv_path.write_text("\n".join(l for i, l in enumerate(csv_path.read_text().splitlines())
                                  if i == 0 or l.split(",")[0] in ids) + "\n")
    _, body = N.build(md, {"AAA": "Agency A"})
    assert "drew the most comments posted this week, of" not in body


def test_also_left_reads_both_forms_of_the_digest_line():
    one = report.T["also_left_one"].format(n=1)
    many = report.T["also_left_many"].format(n="1,204")
    assert N.also_left(f"x\n\n{one}\n") == 1 and N.also_left(f"x\n\n{many}\n") == 1204
