"""2026-11-28: every word a reader sees in the digest, on the site and in the feed lives in
config/reg-comments-weekly.yaml (text:), once. Fails if a text value is also typed into the code as a string, or
if a text key is never used. Comments and docstrings may name a section."""
import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from settings import CONFIG  # noqa: E402

TEXT = CONFIG["text"]
PY = {p: p.read_text(encoding="utf-8") for p in [*(ROOT / "src").rglob("*.py"), *(ROOT / "scripts").rglob("*.py")]}
# site.yml once passed the site title and description. weekly.yml's issue title is a note to the owner, not reader
# text, and is left out.
SITE_YML = (ROOT / ".github/workflows/site.yml").read_text(encoding="utf-8")


def _strings(src: str) -> list[str]:
    """Every string literal in the code (f-string pieces included), docstrings left out."""
    tree = ast.parse(src)
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef)) and n.body
            and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
    return [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
            and id(n) not in docs]


LITERALS = {p.name: _strings(src) for p, src in PY.items()}


def _values():
    for k, v in TEXT.items():
        if isinstance(v, dict):
            yield from ((f"{k}.{kk}", vv) for kk, vv in v.items())
        else:
            yield k, v


def test_every_text_key_is_used():
    code = "\n".join(PY.values())
    for k in TEXT:
        used = re.search(rf"""["']{k}["']""", code)
        if k.startswith("col_"):   # table columns: T[f"col_{c}"] for c in ["docket", ...]
            used = "col_{" in code and re.search(rf"""["']{k[4:]}["']""", code)
        assert used, f"text.{k} is never used"


def test_no_text_typed_into_code():
    for k, v in _values():
        head = v.split("{")[0].strip()[:40]   # the words before the first placeholder
        if len(head) < 4:
            continue
        assert len(head) < 15 or head not in SITE_YML, f"site.yml repeats text.{k}: {head!r}"
        for name, strings in LITERALS.items():
            for s in strings:
                # long text inside any string; a short phrase as the whole string; a word ("closes" is also a
                # dict key) only as link text, a table cell or a heading
                hit = (head in s if len(head) >= 15 else
                       (" " in head and s.strip() == head) or f">{head}<" in s or f"| {head} |" in s
                       or f"## {head}" in s)
                assert not hit, f"{name} repeats text.{k}: {head!r}"


def test_the_name_is_typed_only_in_the_yaml():
    assert TEXT["name"] not in SITE_YML
    for p, code in PY.items():
        assert TEXT["name"] not in code, p.name
