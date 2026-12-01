"""2026-11-30: the email subject has no date. It is the name and a short version of the top item (the docket with the
most comments posted), written by one model call and checked (src/subject.py), or else the top docket's title cut at
a word. The model is faked here; the checks and the fallback are what's tested."""
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
import newsletter as N  # noqa: E402
import subject as S  # noqa: E402
from settings import CONFIG  # noqa: E402

TOP = {"title": "Decennial Census of the Population of Americans; Proposed Residence Criteria and Proposed "
                "Regulations for...", "agency": "Bureau of the Census", "code": "USBC", "docket": "USBC-2026-0001"}
RFI = {"title": "Request for Information: Categories Used in Federal Vaccine Recommendations and the Role of Shared "
                "Clinical...", "agency": "Department of Health and Human Services", "code": "HHS",
       "docket": "HHS-OS-2026-0001"}
PREFIX = "Regulations.gov comments: "


class FakeClient:
    """Stands in for anthropic.Anthropic: returns the given options (or raises) and records the prompt."""

    def __init__(self, options=None, exc=None, stop="end_turn"):
        self.options, self.exc, self.stop, self.prompts = options, exc, stop, []
        self.messages = self

    def create(self, **kw):
        self.prompts.append(kw["messages"][0]["content"])
        if self.exc:
            raise self.exc
        import json
        return SimpleNamespace(stop_reason=self.stop, usage=SimpleNamespace(input_tokens=1000, output_tokens=50),
                               content=[SimpleNamespace(type="text", text=json.dumps({"options": self.options}))])


def test_the_words_and_model_are_in_the_yaml():
    assert CONFIG["subject"]["model"] == "claude-haiku-5-5" and CONFIG["subject"]["max_chars"] == 70
    assert S.prefix() == PREFIX and S.room() == 70 - len(PREFIX)


def test_model_subject_has_the_name_and_no_date():
    c = FakeClient(["Census residence criteria proposal"])
    subj, log = S.make(TOP, c)
    assert subj == PREFIX + "Census residence criteria proposal" and log["source"] == "model"
    assert log["cost_usd"] > 0


def test_the_model_sees_only_the_top_docket():
    c = FakeClient(["Census residence criteria proposal"])
    S.make(TOP, c)
    p = c.prompts[0]
    assert "Title: Decennial Census of the Population of Americans; Proposed Residence Criteria and Proposed " \
           "Regulations for\n" in p   # the digest's "..." is taken off
    assert "Agency: Bureau of the Census (USBC)" in p and "Docket ID: USBC-2026-0001" in p
    assert "<<" not in p and f"At most {S.room()} characters" in p and PREFIX.strip() in p


def test_first_option_that_fits_and_passes_wins():
    c = FakeClient(["Proposed census residence criteria rules",          # "rules": its title says Regulations
                    "Census residence criteria proposal draws the most comments, again and again",   # too long
                    "Census residence criteria proposal"])
    subj, log = S.make(TOP, c)
    assert subj == PREFIX + "Census residence criteria proposal"
    reasons = [t["reason"] for t in log["turned_down"]]
    assert "calls it 'rules'" in reasons[0] and reasons[1].startswith("longer than 44 characters")


def test_each_check():
    assert S.problems("Census residence criteria proposal", TOP) == []
    assert S.problems("Census residence criteria draws the most comments", TOP) == []   # the top item's fact
    assert S.problems("USBC residence criteria proposal", TOP) == []                    # the agency code
    assert "has a number" in S.problems("Census residence criteria, 37,741 comments", TOP)
    assert any("name not in" in p for p in S.problems("Census residence criteria from Commerce", TOP))
    assert any("word not in" in p for p in S.problems("Census to count only citizens", TOP))
    assert any("calls it 'rule'" in p for p in S.problems("HHS vaccine categories rule", RFI))
    assert any("calls it 'proposal'" in p for p in S.problems("HHS vaccine categories proposal", RFI))
    assert S.problems("HHS vaccine categories request", RFI) == []                      # its title says Request
    assert any("hype word" in p for p in S.problems("Controversial Census residence criteria", TOP))
    assert any("counting word" in p for p in S.problems("Thousands weigh in on Census residence criteria", TOP))
    assert any("stance" in p for p in S.problems("Census residence criteria opposed", TOP))
    assert any("exclamation" in p for p in S.problems("Census residence criteria!", TOP))
    assert any("word not in" in p for p in S.problems("Census residence criteria week of Nov", TOP))


def test_model_failures_fall_back_to_the_title_cut_at_a_word():
    for c in (FakeClient(exc=RuntimeError("boom")), FakeClient(["x"], stop="max_tokens"),
              FakeClient(["Census to count only citizens"]), FakeClient([])):
        subj, log = S.make(TOP, c)
        assert subj == PREFIX + "Decennial Census of the Population", log
        assert log["source"].startswith("fallback")
    subj, log = S.make(TOP, None)   # no API key: no call
    assert subj == PREFIX + "Decennial Census of the Population" and "options" not in log


def test_cut_at_a_word_without_ellipsis_or_dangling_word():
    assert S.cut("Decennial Census of the Population of Americans", 44) == "Decennial Census of the Population"
    assert S.cut("Request for Information: Categories Used in Federal", 44) == "Request for Information: Categories Used"
    assert S.cut("Removing 30-Day Refugee Termination Notice", 44) == "Removing 30-Day Refugee Termination Notice"
    assert S.cut("Short title...", 44) == "Short title"
    assert S.cut("A" * 60, 44) == "A" * 44
    for t in ("Electronic Disclosure by Group Health Plans Under ERISA and the", "One, two; three: four and of the x"):
        out = S.cut(t, 20)
        assert len(out) <= 20 and not out.endswith(("…", ",", ";", ":")) and out.split()[-1].lower() not in S.DANGLING


def test_no_top_item_is_the_name_alone():
    subj, log = S.make(None, FakeClient(["never used"]))
    assert subj == "Regulations.gov comments" and "options" not in log


def test_every_committed_digest_has_a_subject_without_a_date():
    import re
    for f in sorted((ROOT / "digests").glob("2026-*.md")):
        subj, _ = N.build(f)
        assert subj.startswith(PREFIX) and len(subj) <= 70, subj
        assert not re.search(r"\d{4}|Nov \d|Oct \d", subj), subj
