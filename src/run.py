"""The weekly run: find last week's comment counts, write the digest and a CSV of every docket.

    python src/run.py [--today 2026-11-10] [--force] [--samples 3] [--opening] [--allow-short]

Writes digests/<week start>.md and digests/data/<week start>.csv. If the digest for that week
already exists nothing is overwritten (a rerun must not change what was sent), unless --force.
Outputs go to $GITHUB_OUTPUT: written=true|false, file=<digest path>.

The mirror must cover the whole week (posts dated after its Sunday, collect.covers) before a digest is
written. Every day of the week is compared with regulations.gov's API total; a day the mirror has no posts for, or is short on
beyond a small tolerance, is counted from the API's list (collect.collect, src/fill.py), and digests/data/<week>.meta.json
says which days were corrected. If the mirror doesn't cover the week, or a day can't
be filled (the API fails, or what it lists doesn't add up to its own total for the day), nothing is
written, file= is empty, and the run exits 3 (HELD_EXIT) so the workflow fails and its notify job opens
an issue; rerun the workflow once the mirror has caught up or the API answers (any day before the next
Monday). --allow-short writes a short week anyway, with the text.mirror_short warning; it never
overrides a day that couldn't be filled. A digest that carries that warning (built short before this check,
or with --allow-short) is rebuilt by a plain rerun once the mirror covers the week, unless its
email has gone out (topic-mail's Buttondown record for the edition, the week's Monday).

Model calls (2026-12-06): any call behind the samples or opening that fails after its retries, or no
ANTHROPIC_API_KEY, holds the email (newsletter.py, via calls.py and topic_mail.LLMCheck). The digest is still
written, with the failure said in it, and committed. A digest whose samples or opening failed, or never ran, is
rebuilt by a plain rerun (the Friday retry) unless its email has gone out, the same as a short digest. Without a
key no call is tried: the digest is written without samples or opening, and the email holds.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from topic_mail import HELD_EXIT, LLMCheck, retry_waited  # noqa: E402

import calls  # noqa: E402
import collect  # noqa: E402
import fill  # noqa: E402
import report  # noqa: E402
import spend  # noqa: E402

HELD = HELD_EXIT   # 3: the week is held, not built


def email_sent(ws) -> bool:
    """Whether this week's email has gone out (sent or scheduled). Reads Buttondown through topic-mail when
    BUTTONDOWN_API_KEY is set; without a key nothing can have been sent by this repo. A failed read counts as
    sent, so a digest is never rebuilt under an email that may already have gone out."""
    if not os.environ.get("BUTTONDOWN_API_KEY"):
        return False
    try:
        from topic_mail.core import DONE, find_edition
        return any(e.get("status") in DONE for e in find_edition(report.T["email_topic"], ws.isoformat()))
    except Exception as e:   # noqa: BLE001
        print(f"could not check Buttondown for the week of {ws} ({type(e).__name__}: {e}); treating it as sent")
        return True


def sampled_summaries(data: dict, a, ws) -> tuple[list[dict], float]:
    """A random sample summarized for each of the top dockets. A failure is recorded, not skipped; the spending limit
    (spend.CapReached) raises. main writes digests/samples/<week>.json (save_samples) once the opening is done too."""
    import duckdb

    import sample
    con, client, results, cost = duckdb.connect(), sample.make_client(), [], 0.0
    for c in data["counts"][:a.samples]:
        d = c["docket_id"]
        try:
            try:
                ids = sample.sample_ids(con, a.src, d, ws, data["week_end"], a.sample_size)
                rows = sample.fetch_rows(con, a.src, ids)
            except spend.CapReached:
                raise
            except Exception as e:   # this docket's mirror read failed: the mirror's side, not a model call (calls.py)
                results.append({"docket_id": d, "error": f"{type(e).__name__}: {e}"[:200], "mirror_error": True})
                continue
            r = sample.summarize_docket(client, d, data["info"].get(d, {}).get("title", ""), c["this_week"], rows, ids)
        except spend.CapReached:   # the spending limit stops the run (main) before anything is written
            raise
        except Exception as e:   # loud in the digest, never silently dropped
            r = {"docket_id": d, "error": f"{type(e).__name__}: {e}"[:200]}
        results.append(r)
        cost += r.get("cost_usd", 0.0)
    return results, cost


def save_samples(results: list[dict], cost: float, a, ws) -> None:
    path = ROOT / "digests" / "samples" / f"{ws}.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"week_start": str(ws), "sample_size": a.sample_size, "results": results,
                                "cost_usd": round(cost, 4)}, indent=1, ensure_ascii=False))


def written_opening(data: dict, ws) -> dict:
    """The checked opening paragraph (opening.py), saved with its facts and checks to digests/openings/<week>.json."""
    import opening
    import sample
    names = report.agency_names()
    rows = report.annotate(data)
    dockets = report.story_dockets(data, rows)
    try:
        client = sample.make_client()
    except Exception as e:  # noqa: BLE001 - no client means no opening, said in the file
        o = {"status": "error", "text": None, "sources": [], "problems": [f"{type(e).__name__}: {e}"[:300]], "cost_usd": 0.0}
    else:
        o = opening.write(client, data, rows, names, dockets)
    f, _ = opening.facts(data, rows, names, dockets)
    path = ROOT / "digests" / "openings" / f"{ws}.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({**o, "facts": f}, indent=1, ensure_ascii=False))
    print(f"opening: {o['status']}" + (f" ({'; '.join(o['problems'])})" if o["problems"] else ""))
    return o


def call_problems(ws, a) -> list[str]:
    """The failed or missing model calls behind the existing digest for the week (calls.py); empty when none."""
    llm = LLMCheck(env=None)
    calls.record(llm, ROOT / "digests", ws.isoformat(), samples=bool(a.samples),
                 opening=a.opening and a.style == "story")
    return llm.problems


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--today", help="pretend today is this ISO date (default: today)")
    ap.add_argument("--force", action="store_true", help="overwrite an existing digest for the week")
    ap.add_argument("--src", default=collect.SOURCE, help="base URL or folder holding the parquet files")
    ap.add_argument("--samples", type=int, default=0, help="summarize a random sample of comments for this many top dockets (0 = off; uses the API key)")
    ap.add_argument("--sample-size", type=int, default=25, help="comments drawn per docket")
    ap.add_argument("--opening", action="store_true", help="write the checked opening paragraph (story style; uses the API key)")
    ap.add_argument("--style", choices=("story", "table"), default="story", help="narrative digest (default) or tables only")
    ap.add_argument("--allow-short", action="store_true",
                    help="write the digest even when the mirror stops before the week's end (it says so)")
    ap.add_argument("--cap", type=float, help="this run's Claude spending limit in USD (default: "
                                              "spend.cap_usd_per_run in config/reg-comments-weekly.yaml)")
    a = ap.parse_args()
    today = date.fromisoformat(a.today) if a.today else date.today()

    ws, we = collect.week_bounds(today)
    out = ROOT / "digests" / f"{ws}.md"
    written, held, build = False, None, True
    short = out.exists() and report.built_short(out.read_text(encoding="utf-8"))
    if out.exists() and not a.force:
        why = "was built before the mirror covered the week" if short else None
        if not why and (failed := call_problems(ws, a)):
            why = "has model calls that failed or didn't run (" + " | ".join(failed) + ")"
        if not why:
            print(f"{out.name} already exists; not overwriting")
            build = False
        elif email_sent(ws):
            print(f"{out.name} {why}, but its email has gone out; not rebuilding")
            build = False
        else:
            print(f"{out.name} {why} and its email hasn't gone out; rebuilding")
    if build:
        try:
            data = collect.collect(today, a.src, allow_short=a.allow_short)
        except fill.FillError as e:
            held = f"a day the mirror is missing couldn't be filled from regulations.gov: {e}. Not writing {out.name}."
            print(f"HELD: {held}")
            build = False
    if build:
        if not collect.covers(data["data_through"], we) and not a.allow_short:
            held = (f"the mirror has posts only through {data['data_through']}, not past the week's end ({we}); "
                    f"not writing {out.name}. Rerun once the mirror has caught up.")
            print(f"HELD: {held}")
            build = False
    if build:
        print("posts per day in the mirror: " + ", ".join(f"{d} {n:,}" for d, n in data["days"].items()))
        for d, n in (data.get("filled") or {}).items():
            was = (data.get("corrected") or {}).get(d)
            print(f"filled {d} from regulations.gov: {n:,} comments" if not was else
                  f"corrected {d} from regulations.gov: the mirror had {was['mirror']:,}, the API lists {n:,}")
        if data.get("api_requests"):
            print(f"regulations.gov requests: {data['api_requests']}")
    if build:
        out.parent.mkdir(exist_ok=True)
        samples, sample_cost = None, 0.0
        spend.LEDGER = spend.Ledger(spend.CAP_USD if a.cap is None else a.cap)   # this run's spending, from zero
        opening, want_opening = None, a.opening and a.style == "story"
        if (a.samples or want_opening) and not LLMCheck().available:
            # nothing to call with: no samples or opening, and no file for them, so the email holds (calls.py)
            print("no ANTHROPIC_API_KEY: writing the digest without sampled summaries or opening; the email will be held",
                  file=sys.stderr)
            a.samples, want_opening = 0, False
            for kind in ("samples", "openings"):   # an earlier run's files would no longer match the digest
                (ROOT / "digests" / kind / f"{ws}.json").unlink(missing_ok=True)
        try:
            if a.samples:
                samples, sample_cost = sampled_summaries(data, a, ws)
            opening = written_opening(data, ws) if want_opening else None
        except spend.CapReached as e:
            # before the samples, opening, CSV or digest file is written: nothing to commit, open as an issue or
            # email; the step and the run fail (no written=/file= output, so the later steps don't run either)
            print(spend.error_line(e), file=sys.stderr)
            return spend.CAP_EXIT
        print(f"Claude spend: {json.dumps(spend.LEDGER.as_dict())}; retry_waited_s {retry_waited():.1f}")
        if a.samples:
            save_samples(samples, sample_cost, a, ws)
        csv_path = ROOT / "digests" / "data" / f"{ws}.csv"
        csv_path.parent.mkdir(exist_ok=True)
        with open(csv_path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["docket_id", "agency", "posted_this_week", "posted_prior_week", "mean_posted_prior_4_weeks"])
            w.writerows([c["docket_id"], c["agency"], c["this_week"], c["prior_week"], round(c["prior_avg"], 2)]
                        for c in data["counts"])
        meta = {"week_start": str(ws), "week_end": str(we), "data_through": data["data_through"],
                "mirror_days": data["days"], "api_days": data.get("api_days") or {},
                "filled_whole_days": {d: n for d, n in (data.get("filled") or {}).items() if d not in (data.get("corrected") or {})},
                "corrected_days": data.get("corrected") or {}, "api_requests": data.get("api_requests", 0)}
        (ROOT / "digests" / "data" / f"{ws}.meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        # the digest goes last: an existing digest means "done", so a run that fails earlier can be retried
        out.write_text(report.render(data, samples=samples, sample_cost=sample_cost, style=a.style,
                                      opening=opening), encoding="utf-8")
        written = True
        print(f"wrote {out.relative_to(ROOT)} and {csv_path.relative_to(ROOT)}: {data['totals']['this_week']:,} comments, "
              f"{data['totals']['dockets']:,} dockets, data through {data['data_through']}")
    if gh := os.environ.get("GITHUB_OUTPUT"):
        with open(gh, "a") as fh:
            fh.write(f"written={'true' if written else 'false'}\nfile={'' if held else out.relative_to(ROOT)}\n"
                     f"week={ws}\n")
    return HELD if held else 0


if __name__ == "__main__":
    sys.exit(main())
