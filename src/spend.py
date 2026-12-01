"""The run's Claude spending limit (Abigail, Dec 1, 2026).

A weekly run's Claude calls: the sampled summaries (sample.py: a label call, a check call and a citation check per
docket), the opening (opening.py), both in run.py's step, and the subject (subject.py), in newsletter.py's step. Together
they may cost at most spend.cap_usd_per_run in config/reg-comments-weekly.yaml. Before each call, check() refuses if
the call's worst case (the prompt at CHARS_PER_TOKEN characters a token, plus every output token max_tokens allows)
could take the run past the limit; after it, add() adds the real cost and raises once the total has passed it. Either
way CapReached is raised and the step exits CAP_EXIT: run.py before the digest, CSV, samples or opening file is written
(so nothing is committed, opened as an issue or emailed), newsletter.py before the email is drafted or sent. The
newsletter step starts from what the week's samples and opening cost (their files' cost_usd). No partial email.

Prices: the config has a price table for each step (opening, sample, subject); they must agree (tests/test_spend_cap.py
pins them to the list prices). Should they ever differ, every call here is counted at the highest price any table gives.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

from settings import CONFIG

CAP_USD = float(CONFIG["spend"]["cap_usd_per_run"])
CHARS_PER_TOKEN = 3   # for the up-front estimate; English prose runs about 4, so 3 overestimates the input
CAP_EXIT = 4          # not 3 (HELD_EXIT, a held week or send)


def _prices() -> dict[str, tuple[float, float]]:
    out: dict[str, tuple[float, float]] = {}
    for stage in ("opening", "sample", "subject"):
        for m, (pin, pout) in CONFIG[stage]["prices"].items():
            a, b = out.get(m, (0.0, 0.0))
            out[m] = (max(a, float(pin)), max(b, float(pout)))
    return out


PRICES = _prices()


class CapReached(RuntimeError):
    """The run's Claude spending limit was reached, or the next call could pass it."""


def price(model: str) -> tuple[float, float]:
    if model not in PRICES:
        raise CapReached(f"no price for model {model!r} in config/reg-comments-weekly.yaml, so its cost can't be "
                         f"counted against the limit")
    return PRICES[model]


class Ledger:
    def __init__(self, cap: float = CAP_USD, spent: float = 0.0):
        self.cap, self.usd, self.calls = float(cap), float(spent), 0

    def check(self, model: str, prompt: str, max_tokens: int, what: str) -> None:
        pin, pout = price(model)
        est = (math.ceil(len(prompt) / CHARS_PER_TOKEN) * pin + max_tokens * pout) / 1e6
        if self.usd + est > self.cap:
            raise CapReached(f"{what}: the next call (worst case ${est:.3f}) could take Claude spend from "
                             f"${self.usd:.3f} past the run's limit ${self.cap:.2f}")

    def add(self, model: str, usage, what: str) -> None:
        pin, pout = price(model)
        tin = sum(int(getattr(usage, k, 0) or 0) for k in ("input_tokens", "cache_read_input_tokens",
                                                            "cache_creation_input_tokens"))
        self.usd += (tin * pin + int(getattr(usage, "output_tokens", 0) or 0) * pout) / 1e6
        self.calls += 1
        if self.usd > self.cap:
            raise CapReached(f"{what}: Claude spend ${self.usd:.3f} passed the run's limit ${self.cap:.2f} "
                             f"after {self.calls} calls")

    def as_dict(self) -> dict:
        return {"calls": self.calls, "usd": round(self.usd, 4), "cap_usd": self.cap}


def recorded(digests: Path, week: str) -> float:
    """What the week's samples and opening cost, from their files (0 for a file that isn't there)."""
    total = 0.0
    for sub in ("samples", "openings"):
        f = digests / sub / f"{week}.json"
        if f.exists():
            total += float(json.loads(f.read_text(encoding="utf-8")).get("cost_usd") or 0.0)
    return total


def error_line(exc: Exception) -> str:
    return (f"::error::SPEND CAP REACHED, nothing sent: {exc}. The limit is set well above real spend "
            f"(config/reg-comments-weekly.yaml spend.cap_usd_per_run), so find out why the run cost that much "
            f"before rerunning.")


LEDGER = Ledger()   # run.py and newsletter.py start a new one for each run
