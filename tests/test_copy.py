"""2026-11-28: every word a reader sees in the digest, on the site and in the feed lives in
config/reg-comments-weekly.yaml (text:), once. Fails if a text value is also typed into the code as a string, or
if a text key is never used (topic_mail.checks). Comments and docstrings may name a section. The footer's words
are topic-mail's (its text.yaml)."""
import re
import sys
from pathlib import Path

from topic_mail import checks

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from settings import CONFIG  # noqa: E402

TEXT = CONFIG["text"]
CODE = sorted([*(ROOT / "src").rglob("*.py"), *(ROOT / "scripts").rglob("*.py")])
SRC = "\n".join(p.read_text(encoding="utf-8") for p in CODE)
# table columns are looked up as T[f"col_{c}"] for c in ["docket", ...]
COLUMNS = [k for k in TEXT if k.startswith("col_")]
# site.yml once passed the site title and description. weekly.yml's issue title is a note to the owner, not reader
# text, and is left out.
SITE_YML = (ROOT / ".github/workflows/site.yml").read_text(encoding="utf-8")


def test_no_text_typed_into_code():
    assert not checks.text_in_code_problems(TEXT, CODE)


def test_every_text_key_is_used():
    assert not checks.unused_text_keys(TEXT, CODE, ignore=COLUMNS)
    for k in COLUMNS:
        assert "col_{" in SRC and re.search(rf"""["']{k[4:]}["']""", SRC), f"text.{k} is never used"


def test_site_yml_repeats_no_text():
    for key, v in checks.text_leaves(TEXT):
        head = v.split("{")[0].strip()[:40]
        assert len(head) < 15 or head not in SITE_YML, f"site.yml repeats text.{'.'.join(map(str, key))}: {head!r}"


def test_the_name_is_typed_only_in_the_yaml():
    assert TEXT["name"] not in SITE_YML
    for p in CODE:
        assert TEXT["name"] not in p.read_text(encoding="utf-8"), p.name
