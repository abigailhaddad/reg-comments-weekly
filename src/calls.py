"""Which of the model calls behind a week's digest failed, read from the files run.py saves (2026-12-06).

The owner's rule: any model call that still fails after its retries holds the newsletter send, and so does a missing
ANTHROPIC_API_KEY or a failed read of the week's comments. The week's calls happen in two processes: run.py writes
the sampled summaries (digests/samples/<week>.json) and the opening (digests/openings/<week>.json), and newsletter.py
makes the subject call and sends. record() turns the first two files into failures on the send's
topic_mail.LLMCheck; run.py uses the same check to decide whether an existing digest is rebuilt (unless its email
has gone out).

What counts as failed:
* no samples or openings file for the week (the calls never ran, e.g. no API key);
* a sampled docket with an error (a failed call, a reply that couldn't be read or validated, or a failed read of
  the mirror), except too few comments with text (too_few_texts), which is the data, not a call;
* a sampled docket whose citation check call failed (its links were all dropped);
* an opening with status "error". An opening dropped by opening.py's checks is the checks working, not a failure.
"""
from __future__ import annotations

import json
from pathlib import Path


def sample_failure(r: dict) -> str | None:
    """Why this docket's sampled summary counts as a failed call, or None."""
    if r.get("error") and not r.get("too_few_texts"):
        return str(r["error"])
    if err := (r.get("citations") or {}).get("verify_error"):
        return f"citation check: {err}"
    return None


def record(llm, digests: Path, week: str, samples: bool = True, opening: bool = True) -> None:
    """Add to llm (a topic_mail.LLMCheck) each failed call behind digests/<week>.md. samples / opening: whether the
    week's run was meant to make those calls (the weekly workflow always asks for both)."""
    if samples:
        path = digests / "samples" / f"{week}.json"
        if not path.exists():
            llm.failed("sampled summaries", f"no samples/{path.name}: the calls didn't run")
        else:
            for r in json.loads(path.read_text(encoding="utf-8")).get("results", []):
                why = sample_failure(r)
                if why:
                    llm.failed(f"sampled summary {r.get('docket_id')}", why)
                else:
                    llm.ok()
    if opening:
        path = digests / "openings" / f"{week}.json"
        if not path.exists():
            llm.failed("opening", f"no openings/{path.name}: the call didn't run")
        else:
            o = json.loads(path.read_text(encoding="utf-8"))
            if o.get("status") == "error":
                llm.failed("opening", "; ".join(o.get("problems") or []) or "error")
            else:
                llm.ok()
