"""The Federal Data Stories rounding rule for dollar amounts (2026-11-30), and the check that a dollar figure in
model text is a source amount rounded that way.

Rule (absolute value, sign kept; half-up on the decimal value, not float round()):
  under $9.95 million -> millions with one decimal, ".0" dropped: $4.7 million, $5 million, $9.9 million
  then, while whole-million rounding is under 1,000 -> whole millions: $10 million (from $9.95M-$10.49M), $136 million
  else -> billions with one decimal, ".0" dropped (2026-12-01): $999.6M -> $1 billion, $1.05B -> $1.1 billion,
          $1.53B -> $1.5 billion, $40 billion
Amounts under $1 million are not covered. Same rule (copied, not imported) in each newsletter repo.
"""
from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal


def _q(d: Decimal, places: int) -> Decimal:
    return d.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def _s(d: Decimal) -> str:
    s = f"{d:f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def round_money(x: float) -> str:
    """$4.7 million, $136 million, $1 billion, $1.5 billion. Under $1 million: the whole dollar figure ($4,747)."""
    sign = "-" if x < 0 else ""
    a = abs(Decimal(repr(float(x))))
    if a < 10**6:
        return f"{sign}${_q(a, 0):,f}"
    m1 = _q(a / 10**6, 1)
    if m1 < 10:
        return f"{sign}${_s(m1)} million"
    m0 = _q(a / 10**6, 0)
    if m0 < 1000:
        return f"{sign}${_s(m0)} million"
    return f"{sign}${_s(_q(a / 10**9, 1))} billion"


# $1,234,567 / $1,234,567.89 / $45 million / $1.2 billion / $45M / $1.2B
MONEY_RE = re.compile(r"\$\s?(\d[\d,]*(?:\.\d+)?)(?:\s*(million|billion)\b|([MB])\b)?", re.I)
_MULT = {"million": 1e6, "billion": 1e9, "m": 1e6, "b": 1e9}


def amounts(text: str) -> list[tuple[str, float]]:
    """Every dollar figure in the text: (as written, dollars)."""
    out = []
    for m in MONEY_RE.finditer(text or ""):
        num = m.group(1).rstrip(".,")
        unit = (m.group(2) or m.group(3) or "").lower()
        try:
            out.append((m.group(0), float(num.replace(",", "")) * _MULT.get(unit, 1)))
        except ValueError:
            continue
    return out


def rounded_from(text: str, source: str) -> list[str]:
    """The dollar figures in text that are not written as in the source but are, exactly, the rounding rule's form
    of a dollar amount in the source ("$316 million" for a source "$315,700,000" or "$315.7 million"). A
    differently rounded figure ("$300 million", "$315.7M") is not in the list."""
    allowed = {round_money(v) for _, v in amounts(source) if abs(v) >= 1e6}
    out = []
    for written, v in amounts(text):
        if abs(v) >= 1e6 and round_money(v) == _canon(written) and round_money(v) in allowed:
            out.append(written)
    return out


def _canon(written: str) -> str:
    """'$316M' -> '$316 million', '$1.5B' -> '$1.5 billion'; anything else unchanged apart from spacing."""
    m = MONEY_RE.fullmatch(written.strip())
    if not m:
        return written
    unit = (m.group(2) or m.group(3) or "").lower()
    unit = {"m": "million", "b": "billion"}.get(unit, unit)
    return f"${m.group(1)} {unit}" if unit else f"${m.group(1)}"
