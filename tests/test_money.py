"""2026-11-30 (billions to one decimal: 2026-12-01): the newsletter rounding rule for dollar amounts (src/money.py) and the opening's check that a rounded
dollar figure comes from its cited docket."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))
import money  # noqa: E402


def test_rule_boundaries():
    cases = {4.7e6: "$4.7 million", 5e6: "$5 million", 9.94e6: "$9.9 million", 9.95e6: "$10 million",
             10e6: "$10 million", 10.4e6: "$10 million", 10.5e6: "$11 million", 135.6e6: "$136 million",
             315.7e6: "$316 million", 999.4e6: "$999 million", 999.5e6: "$1 billion", 999.6e6: "$1 billion",
             1.05e9: "$1.1 billion", 1.005e9: "$1 billion", 1.2e9: "$1.2 billion", 1_533_124_563: "$1.5 billion",
             63.55e9: "$63.6 billion", 264.834e9: "$264.8 billion", 2.2e9: "$2.2 billion", 40e9: "$40 billion",
             -845.2e6: "-$845 million", 4747: "$4,747"}
    for x, want in cases.items():
        assert money.round_money(x) == want, (x, money.round_money(x), want)


def test_rounded_from_accepts_the_rule_form_only():
    src = "The rule would cost $315,700,000 over ten years and $1.2 billion in total."
    assert money.rounded_from("It would cost $316 million.", src) == ["$316 million"]
    assert money.rounded_from("It would cost $316M.", src) == ["$316M"]
    assert money.rounded_from("It would cost $1.2 billion.", src) == ["$1.2 billion"]
    assert money.rounded_from("It would cost $300 million.", src) == []      # wrongly rounded
    assert money.rounded_from("It would cost $315.7 million.", src) == []    # not the rule's precision
    assert money.rounded_from("It would cost $317 million.", "costs $315.7 million") == []
    assert money.rounded_from("It would cost $316 million.", "costs $315.7 million") == ["$316 million"]
    assert money.rounded_from("It would cost $1.5 billion.", "costs $1,533,124,563") == ["$1.5 billion"]
    assert money.rounded_from("It would cost $1.5B.", "costs $1,533,124,563") == ["$1.5B"]
    assert money.rounded_from("It would cost $1.53 billion.", "costs $1,533,124,563") == []   # two decimals


def test_opening_accepts_a_rounded_dollar_figure_and_refuses_a_wrong_one():
    import test_opening as T
    import opening
    ebsa = {**T.EBSA, "abstract": T.EBSA["abstract"] + " The Department estimates savings of $315,700,000 a year."}
    rows = [ebsa, T.USCIS, T.FDA]
    f, items = opening.facts(T.DATA, rows, T.NAMES, T.DOCKETS)
    src = [{"docket": "EBSA-2026-0331", "quote": "to provide documents and information electronically"}]

    def run(text):
        return opening.problems([{"text": text, "sources": src}], f, items)
    base = "An Employee Benefits Security Administration proposal would let plans provide documents electronically, "
    assert run(base + "with savings estimated at $316 million a year.") == []
    assert run(base + "with savings estimated at $315,700,000 a year.") == []
    assert any("numbers not in" in p for p in run(base + "with savings estimated at $300 million a year."))
