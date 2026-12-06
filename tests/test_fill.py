"""Filling a day the mirror never loaded from regulations.gov's API (src/fill.py, collect.collect). 2026-12-01: the
mirror had none of the 62 comments the API listed for Sun Nov 29, and holding the week for a person to accept the
gap would have needed her most weeks. The fake API below answers like the real one (checked 2026-12-01): pages of
`page[size]`, page[number] above MAX_PAGES refused, lastModifiedDate windows, totalElements in meta."""
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

import duckdb
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))
import collect  # noqa: E402
import fill  # noqa: E402
import report  # noqa: E402
from test_weekly import TODAY, WE, WS, make_source  # noqa: E402

SUN = WE.isoformat()   # 2026-11-01, the day the mirror below is missing


def mirror_without(day: str | None) -> str:
    """The test mirror (test_weekly.make_source) with every post on `day` removed."""
    src = make_source(Path(tempfile.mkdtemp()))
    if day:
        con = duckdb.connect()
        con.execute(f"""COPY (SELECT * FROM read_parquet('{src}/comments.parquet') WHERE substr(posted_date, 1, 10)
                        <> '{day}') TO '{src}/c2.parquet' (FORMAT parquet)""")
        Path(src, "c2.parquet").replace(Path(src, "comments.parquet"))
    return src


def comment(cid: str, agency: str, day: str, modified: str) -> dict:
    return {"id": cid, "type": "comments", "attributes": {"agencyId": agency, "postedDate": day + "T05:00:00Z",
                                                          "lastModifiedDate": modified}}


class FakeApi(fill.Api):
    """regulations.gov as a dict: {day: [comment, ...]}, plus dockets and documents. Counts and records requests."""

    def __init__(self, days=None, dockets=None, documents=None, fail=None, short_by=0):
        super().__init__(key="test")
        self.days, self.dockets_, self.documents_ = days or {}, dockets or {}, documents or {}
        self.fail, self.short_by, self.asked = fail, short_by, []

    def get(self, path, q):
        self.requests += 1
        self.asked.append((path, dict(q)))
        if self.fail and self.fail(path, q):
            raise fill.FillError(f"regulations.gov {path} failed: HTTP 503")
        if path.startswith("dockets/"):
            return {"data": {"attributes": self.dockets_[path.split("/", 1)[1]]}}
        if path == "documents":
            return {"data": [{"attributes": a} for a in self.documents_.get(q["filter[docketId]"], [])]}
        rows = list(self.days.get(q["filter[postedDate]"], []))
        if "filter[lastModifiedDate][ge]" in q:   # "YYYY-MM-DD HH:MM:SS"; the fake's stamps compare as text
            lo, hi = q["filter[lastModifiedDate][ge]"], q["filter[lastModifiedDate][le]"]
            rows = [r for r in rows if lo <= r["attributes"]["lastModifiedDate"].replace("T", " ").rstrip("Z") <= hi]
        rows.sort(key=lambda r: (r["attributes"]["lastModifiedDate"], r["id"]))
        size, page = int(q["page[size]"]), int(q.get("page[number]", 1))
        assert page <= fill.MAX_PAGES, "the API refuses this page"
        total = len(rows)
        rows = rows[:max(0, total - self.short_by)]   # a list that comes up short of its own total
        return {"data": rows[(page - 1) * size: page * size], "meta": {"totalElements": total}}


def sunday(n_g=200, n_h=250) -> dict:
    """Sun Nov 1 on regulations.gov: G-1's 200 (as in the mirror before it lost the day) plus a docket the mirror
    has never heard of."""
    rows = [comment(f"G-1-{i:04d}", "GGG", SUN, f"2026-11-01T1{i % 10}:00:{i % 60:02d}Z") for i in range(n_g)]
    rows += [comment(f"HHS-2026-0001-{i:04d}", "HHS", SUN, f"2026-11-02T0{i % 10}:30:{i % 60:02d}Z")
             for i in range(n_h)]
    return {SUN: rows}


H_DOCKET = {"title": "A rule the mirror lacks", "docketType": "Rulemaking", "dkAbstract": "This rule  would  do things."}
H_DOCS = [{"commentEndDate": "2026-11-12T04:59:59Z"}, {"commentEndDate": None}]


# ---- the id rule ---------------------------------------------------------------------------------------------------

def test_the_docket_is_the_comment_id_without_its_last_segment():
    assert fill.docket_of("FS-2026-0199-0803") == "FS-2026-0199"
    assert fill.docket_of("EPA-HQ-OPPT-2018-0430-0191") == "EPA-HQ-OPPT-2018-0430"
    assert fill.docket_of("NOAA-NMFS-2026-2410-13001") == "NOAA-NMFS-2026-2410"
    assert fill.docket_of("ED-2025-OPE-0016-DRAFT-7212") == "ED-2025-OPE-0016"   # seen in the mirror, 2025
    for bad in ("FS", "FS-0803", "FS-2026-0199-08A3", ""):
        with pytest.raises(fill.FillError):
            fill.docket_of(bad)


# ---- a missing day is filled ---------------------------------------------------------------------------------------

def test_a_missing_day_is_filled_into_every_count():
    full = collect.collect(TODAY, make_source(Path(tempfile.mkdtemp())))
    api = FakeApi(sunday(), {"HHS-2026-0001": H_DOCKET}, {"HHS-2026-0001": H_DOCS})
    data = collect.collect(TODAY, mirror_without(SUN), api=api)
    assert data["days"][SUN] == 0 and data["filled"] == {SUN: 450}
    by = {c["docket_id"]: c for c in data["counts"]}
    # G-1 is back to what the full mirror had, and the new docket is counted
    assert by["G-1"] == {c["docket_id"]: c for c in full["counts"]}["G-1"]
    assert by["HHS-2026-0001"] == {"docket_id": "HHS-2026-0001", "agency": "HHS", "this_week": 250, "prior_week": 0,
                                   "prior_avg": 0.0}
    assert data["totals"] == {"this_week": full["totals"]["this_week"] + 250, "prior_week": full["totals"]["prior_week"],
                              "dockets": full["totals"]["dockets"] + 1}
    assert data["history"]["G-1"] == full["history"]["G-1"]
    assert data["history"]["HHS-2026-0001"] == {"total": 250, "first_posted": SUN}
    assert data["busiest"]["HHS-2026-0001"] == (SUN, 250)
    # its title, type, abstract and closing date come from the API, since the mirror's tables don't have it
    assert data["info"]["HHS-2026-0001"] == {"title": "A rule the mirror lacks", "type": "Rulemaking",
                                             "abstract": "This rule would do things.", "closes": "2026-11-12"}
    assert data["info"]["G-1"] == full["info"]["G-1"]
    assert "HHS-2026-0001" in [c["docket_id"] for c in data["candidates"]]
    assert data["corrected"] == {}   # the day was empty, not partly loaded
    assert data["api_requests"] == api.requests == 7 + 2 + 2   # 7 day totals, 2 pages of 250, docket + documents


def test_the_filled_week_reaches_the_ranking_and_sections_and_says_which_day_in_one_line():
    api = FakeApi(sunday(), {"HHS-2026-0001": H_DOCKET}, {"HHS-2026-0001": H_DOCS})
    data = collect.collect(TODAY, mirror_without(SUN), api=api)
    rows = {r["docket_id"]: r for r in report.annotate(data)}
    assert rows["HHS-2026-0001"]["new"] and rows["HHS-2026-0001"]["closing"]
    for style in ("story", "table"):
        md = report.render(data, {}, style=style)
        assert md.count("Counts for Nov 1 come straight from regulations.gov.") == 1
        assert "HHS-2026-0001" in md and f"{data['totals']['this_week']:,} comments" in md
    full = collect.collect(TODAY, make_source(Path(tempfile.mkdtemp())))
    assert "come straight from" not in report.render(full, {}, style="story")   # no line when nothing was filled


def test_a_day_over_the_query_limit_is_split_by_last_modified_time(monkeypatch):
    """The real API stops at page 40 of 250 (10,000 comments a query); Nov 27, 2026 had 15,707. Here the limit is
    3 pages of 50, and the day has 450."""
    monkeypatch.setattr(fill, "PAGE_SIZE", 50)
    monkeypatch.setattr(fill, "MAX_PAGES", 3)
    monkeypatch.setattr(fill, "MAX_PER_QUERY", 150)
    api = FakeApi(sunday())
    got = fill.comments_on(api, SUN, 450)
    assert len(got) == len({c for c, _ in got}) == 450
    windows = [q for _, q in api.asked if "filter[lastModifiedDate][ge]" in q]
    assert windows and all(int(q["page[number]"]) <= 3 for _, q in api.asked)


def test_a_mirror_day_that_agrees_with_the_api_is_only_counted_not_listed():
    """Every day of the week is in the mirror and the API agrees: one total request a day, no listing, and the counts
    are the mirror's."""
    src = make_source(Path(tempfile.mkdtemp()))
    base = collect.collect(TODAY, src)
    api = FakeApi({d: [comment(f"X-1-{i}", "X", d, "2026-11-01T10:00:00Z") for i in range(n)] for d, n in base["days"].items()})
    data = collect.collect(TODAY, src, api=api)
    assert api.requests == 7 and data["filled"] == {} and data["corrected"] == {}
    assert all(q["page[size]"] == 5 for _, q in api.asked)   # totals only
    assert data["counts"] == base["counts"] and data["api_days"] == base["days"]


def test_every_day_is_asked_about():
    api = FakeApi(sunday(), {"HHS-2026-0001": H_DOCKET}, {"HHS-2026-0001": H_DOCS})
    collect.collect(TODAY, mirror_without(SUN), api=api)
    assert {q["filter[postedDate]"] for p, q in api.asked if p == "comments"} == {
        (WE - timedelta(days=i)).isoformat() for i in range(7)}


# ---- a day the mirror loaded only in part (2026-12-05) --------------------------------------------------------------

MON = WS.isoformat()   # the mirror has 400 posts for this day (A-1 100, B-1 100, G-1 200)


def monday(extra: int, fewer: int = 0) -> dict:
    """regulations.gov for Mon Oct 26: what the mirror has plus `extra` comments in a docket it lacks."""
    rows = ([comment(f"A-1-{i:04d}", "AAA", MON, "2026-10-26T10:00:00Z") for i in range(100)]
            + [comment(f"B-1-{i:04d}", "BBB", MON, "2026-10-26T11:00:00Z") for i in range(100)]
            + [comment(f"G-1-{i:04d}", "GGG", MON, "2026-10-26T12:00:00Z") for i in range(200 - fewer)]
            + [comment(f"NEW-2026-0001-{i:04d}", "NEW", MON, "2026-10-26T13:00:00Z") for i in range(extra)])
    return {MON: rows}


def test_a_day_the_mirror_has_only_part_of_is_counted_from_the_api():
    full = collect.collect(TODAY, make_source(Path(tempfile.mkdtemp())))
    api = FakeApi(monday(20), {"NEW-2026-0001": H_DOCKET}, {"NEW-2026-0001": H_DOCS})
    data = collect.collect(TODAY, make_source(Path(tempfile.mkdtemp())), api=api)
    assert full["days"][MON] == 400
    assert data["filled"] == {MON: 420} and data["corrected"] == {MON: {"mirror": 400, "api": 420}}
    assert data["totals"]["this_week"] == full["totals"]["this_week"] + 20          # the day's rows are replaced, not added to
    by = {c["docket_id"]: c for c in data["counts"]}
    old = {c["docket_id"]: c for c in full["counts"]}
    for k in ("A-1", "B-1", "G-1"):
        assert by[k] == old[k]
    assert by["NEW-2026-0001"]["this_week"] == 20
    assert data["history"]["G-1"] == full["history"]["G-1"]                          # not counted twice
    assert data["days"] == full["days"]                                              # the mirror's own counts stay as logged
    assert "come straight from" in report.render(data, {}, style="story")


def test_a_day_within_the_tolerance_is_left_to_the_mirror():
    full = collect.collect(TODAY, make_source(Path(tempfile.mkdtemp())))
    api = FakeApi(monday(fill.TOLERANCE_MIN))
    data = collect.collect(TODAY, make_source(Path(tempfile.mkdtemp())), api=api)
    assert data["filled"] == {} and data["counts"] == full["counts"] and data["api_days"][MON] == 400 + fill.TOLERANCE_MIN
    assert fill.is_short(400, 400 + fill.TOLERANCE_MIN + 1) and not fill.is_short(400, 400)
    assert fill.is_short(10_000, 10_011) and not fill.is_short(10_000, 10_010)       # 0.1% of 10,011 is 10.011


def test_a_mirror_day_above_the_api_is_not_changed():
    full = collect.collect(TODAY, make_source(Path(tempfile.mkdtemp())))
    data = collect.collect(TODAY, make_source(Path(tempfile.mkdtemp())), api=FakeApi(monday(0, fewer=50)))
    assert data["filled"] == {} and data["counts"] == full["counts"]


def test_a_partly_loaded_day_that_cant_be_listed_raises():
    for api in (FakeApi(monday(20), fail=lambda p, q: q.get("page[number]") == 2),
                FakeApi(monday(20), short_by=1)):
        with pytest.raises(fill.FillError):
            collect.collect(TODAY, make_source(Path(tempfile.mkdtemp())), api=api)


def test_a_quiet_day_is_not_filled():
    """0 in the mirror and 0 on regulations.gov: one request, nothing filled, no line in the email."""
    api = FakeApi({})
    src = mirror_without(SUN)
    data = collect.collect(TODAY, src, api=api)
    assert api.requests == 7 and data["filled"] == {} and data["api_days"][SUN] == 0   # only totals were asked for
    assert "come straight from" not in report.render(data, {}, style="story")


def test_days_after_the_mirror_s_last_day_are_short_not_filled():
    """A mirror that stops before the week's end asks nothing (the run holds on covers), and with --allow-short
    asks only about days up to its last day."""
    src = mirror_without(SUN)
    con = duckdb.connect()
    con.execute(f"""COPY (SELECT * FROM read_parquet('{src}/comments.parquet') WHERE substr(posted_date, 1, 10)
                    <= '2026-10-30') TO '{src}/c2.parquet' (FORMAT parquet)""")
    Path(src, "c2.parquet").replace(Path(src, "comments.parquet"))
    api = FakeApi(sunday())
    assert collect.collect(TODAY, src, api=api)["data_through"] == "2026-10-30" and api.requests == 0   # holds anyway: asks nothing
    collect.collect(TODAY, src, api=api, allow_short=True)
    assert api.requests == 5   # one total each for Oct 26-30; Oct 31 and Nov 1 are after the mirror's last day


# ---- anything wrong holds the week ---------------------------------------------------------------------------------

@pytest.mark.parametrize("api", [
    FakeApi(sunday(), fail=lambda p, q: True),                                       # the API is down
    FakeApi(sunday(), fail=lambda p, q: q.get("page[number]") == 2),                  # fails part way
    FakeApi(sunday(), short_by=3),                                                    # lists fewer than its total
    FakeApi(sunday(), fail=lambda p, q: p.startswith("dockets/")),                    # the new docket's details
    FakeApi({SUN: sunday()[SUN] + sunday()[SUN][:1]}),                                # a duplicate id
    FakeApi({SUN: [comment("NODOCKET", "X", SUN, "2026-11-01T10:00:00Z")] * 1}),      # an id with no docket in it
])
def test_a_day_that_cant_be_filled_raises(api):
    with pytest.raises(fill.FillError):
        collect.collect(TODAY, mirror_without(SUN), api=api)


def test_no_key_raises_before_any_request(monkeypatch):
    monkeypatch.delenv("REGULATIONS_GOV_API_KEY", raising=False)
    for src in (mirror_without(SUN), make_source(Path(tempfile.mkdtemp()))):   # a day is missing; no day is missing
        with pytest.raises(fill.FillError, match="REGULATIONS_GOV_API_KEY"):
            collect.collect(TODAY, src, api=fill.Api())   # the real one, which every run now needs


def test_the_request_limit_stops_the_run(monkeypatch):
    api = fill.Api(key="k", max_requests=0)
    with pytest.raises(fill.FillError, match="stopped at 0"):
        api.get("comments", {})


def _run(monkeypatch, tmp_path, api, src):
    import run
    monkeypatch.setattr(run, "ROOT", tmp_path)
    real = collect.collect
    monkeypatch.setattr(collect, "collect", lambda today, s, **kw: real(today, src, api=api, **kw))
    monkeypatch.setattr(run, "email_sent", lambda ws: False)
    gh = tmp_path / "gh_output"
    gh.write_text("")
    monkeypatch.setenv("GITHUB_OUTPUT", str(gh))
    monkeypatch.setattr(sys, "argv", ["run.py", "--today", TODAY.isoformat()])
    return run.main(), dict(l.split("=", 1) for l in gh.read_text().splitlines())


def test_run_builds_a_week_with_a_filled_day(monkeypatch, tmp_path, capsys):
    api = FakeApi(sunday(), {"HHS-2026-0001": H_DOCKET}, {"HHS-2026-0001": H_DOCS})
    code, out = _run(monkeypatch, tmp_path, api, mirror_without(SUN))
    assert code == 0 and out["written"] == "true" and out["file"] == "digests/2026-10-26.md"
    md = (tmp_path / "digests" / "2026-10-26.md").read_text()
    assert "Counts for Nov 1 come straight from regulations.gov." in md
    csv = (tmp_path / "digests" / "data" / "2026-10-26.csv").read_text()
    assert "HHS-2026-0001,HHS,250,0,0.0" in csv and "G-1,GGG,400," in csv
    assert f"filled {SUN} from regulations.gov: 450 comments" in capsys.readouterr().out
    import json
    meta = json.loads((tmp_path / "digests" / "data" / "2026-10-26.meta.json").read_text())
    assert meta["filled_whole_days"] == {SUN: 450} and meta["corrected_days"] == {} and meta["api_days"][SUN] == 450
    # the line is on the week's page, with the table and notes; the email leaves notes to the page
    import newsletter
    _, body = newsletter.build(tmp_path / "digests" / "2026-10-26.md", client=None)
    total = sum(int(l.split(",")[2]) for l in csv.splitlines()[1:])
    assert "come straight from" not in body and body.startswith(f"{total:,} comments")


def test_run_records_the_corrected_day_in_the_meta_and_the_log(monkeypatch, tmp_path, capsys):
    import json
    api = FakeApi(monday(20), {"NEW-2026-0001": H_DOCKET}, {"NEW-2026-0001": H_DOCS})
    code, out = _run(monkeypatch, tmp_path, api, make_source(Path(tempfile.mkdtemp())))
    assert code == 0 and out["written"] == "true"
    meta = json.loads((tmp_path / "digests" / "data" / "2026-10-26.meta.json").read_text())
    assert meta["corrected_days"] == {MON: {"mirror": 400, "api": 420}} and meta["filled_whole_days"] == {}
    assert meta["mirror_days"][MON] == 400 and meta["api_days"][MON] == 420 and meta["week_end"] == "2026-11-01"
    assert f"corrected {MON} from regulations.gov: the mirror had 400, the API lists 420" in capsys.readouterr().out
    assert "NEW-2026-0001,NEW,20,0,0.0" in (tmp_path / "digests" / "data" / "2026-10-26.csv").read_text()


def test_run_holds_when_the_api_fails(monkeypatch, tmp_path, capsys):
    code, out = _run(monkeypatch, tmp_path, FakeApi(sunday(), fail=lambda p, q: True), mirror_without(SUN))
    assert code == 3 and out["written"] == "false" and out["file"] == ""
    assert not (tmp_path / "digests" / "2026-10-26.md").exists()
    assert not (tmp_path / "digests" / "data" / "2026-10-26.csv").exists()
    assert "HELD: a day the mirror is missing couldn't be filled" in capsys.readouterr().out


def test_run_holds_when_the_list_doesnt_add_up(monkeypatch, tmp_path):
    code, out = _run(monkeypatch, tmp_path, FakeApi(sunday(), short_by=1), mirror_without(SUN))
    assert code == 3 and out["file"] == "" and not (tmp_path / "digests" / "2026-10-26.md").exists()


def test_the_manual_accept_missing_override_is_gone():
    wf = (ROOT / ".github" / "workflows" / "weekly.yml").read_text()
    assert "accept" not in wf.lower() and "accept-missing" not in (ROOT / "src" / "run.py").read_text()
