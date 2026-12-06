"""Which of the model calls behind a week's digest failed, read from the files run.py saves.

The owner's rule (revised 2026-12-05): a model call that still fails after its retries holds the newsletter send,
and so does a missing ANTHROPIC_API_KEY or a failed read of the week's comments. One item that breaks on the mirror's
side does not: it goes out as a plain line and is logged. The week's calls happen in two processes: run.py writes
the sampled summaries (digests/samples/<week>.json) and the opening (digests/openings/<week>.json), and newsletter.py
makes the subject call and sends. record() turns the first two files into entries on the send's
topic_mail.LLMCheck; run.py uses the same check to decide whether an existing digest is rebuilt (unless its email
has gone out).

What counts as failed (holds):
* no samples or openings file for the week: the step that makes the calls never ran or died before saving it, so the
  digest's summaries or opening are missing without the email saying so. That is our side, not a source, so it is a
  failed call (llm.failed), not source_down. (With no API key it holds anyway.)
* a sampled docket with an error from its model call (a failed call, a reply that couldn't be read or validated),
  except too few comments with text (too_few_texts), which is the data, not a call;
* a sampled docket whose citation check call failed (its links were all dropped);
* an opening with status "error". An opening dropped by opening.py's checks is the checks working, not a failure.
What does not hold on its own (llm.item_failed, denominator: the dockets sampled that week): a sampled docket whose
read of the mirror failed (mirror_error in the file; older files: an error starting "OSError", "IOException" or
"HTTPException"). More than half of the sampled dockets failing that way holds.
"""
from __future__ import annotations

import json
from pathlib import Path


MIRROR_ERRORS = ("OSError:", "IOException:", "HTTPException:")   # files from before run.py set mirror_error


def is_mirror_error(r: dict) -> bool:
    """Whether this docket's error is a failed read of the mirror (not a model call)."""
    return bool(r.get("mirror_error")) or str(r.get("error", "")).startswith(MIRROR_ERRORS)


def sample_failure(r: dict) -> str | None:
    """Why this docket's sampled summary counts as a failed call (not a mirror read), or None."""
    if is_mirror_error(r):
        return None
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
            results = json.loads(path.read_text(encoding="utf-8")).get("results", [])
            llm.items(len(results))   # the dockets sampled: the denominator for mirror-read failures
            for r in results:
                why = sample_failure(r)
                if is_mirror_error(r):
                    llm.item_failed(f"sampled summary {r.get('docket_id')}", r.get("error"))
                elif why:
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
