"""The weekly run: find last week's comment counts, write the digest and a CSV of every docket.

    python src/run.py [--today 2026-11-10] [--force] [--samples 3] [--opening] [--allow-short]

Writes digests/<week start>.md and digests/data/<week start>.csv. If the digest for that week
already exists nothing is overwritten (a rerun must not change what was sent), unless --force.
Outputs go to $GITHUB_OUTPUT: written=true|false, file=<digest path>.

The mirror must cover the whole week (posts dated after its Sunday, collect.covers) and miss no day
of it (a day with 0 posts in the mirror that regulations.gov's API shows posts for, or that the API
couldn't be asked about: collect.day_gaps) before a digest is written. If it doesn't, nothing is written, file= is empty, and the run exits 3
(HELD_EXIT) so the workflow fails and its notify job opens an issue; rerun the workflow once
the mirror has caught up (any day before the next Monday). --allow-short writes it anyway, with
the text.mirror_short warning; it does not override a missing day. A digest that carries that warning (built short before this check,
or with --allow-short) is rebuilt by a plain rerun once the mirror covers the week, unless its
email has gone out (topic-mail's Buttondown record for the edition, the week's Monday).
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

from topic_mail import HELD_EXIT  # noqa: E402

import collect  # noqa: E402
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
            ids = sample.sample_ids(con, a.src, d, ws, data["week_end"], a.sample_size)
            r = sample.summarize_docket(client, d, data["info"].get(d, {}).get("title", ""), c["this_week"],
                                        sample.fetch_rows(con, a.src, ids), ids)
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
    ap.add_argument("--accept-missing", action="append", default=[], metavar="YYYY-MM-DD",
                    help="a day the mirror never loaded that a person has decided to go without (a manual run only); "
                         "the email says its comments are not counted")
    ap.add_argument("--cap", type=float, help="this run's Claude spending limit in USD (default: "
                                              "spend.cap_usd_per_run in config/reg-comments-weekly.yaml)")
    a = ap.parse_args()
    today = date.fromisoformat(a.today) if a.today else date.today()

    ws, we = collect.week_bounds(today)
    out = ROOT / "digests" / f"{ws}.md"
    written, held, build = False, None, True
    short = out.exists() and report.built_short(out.read_text(encoding="utf-8"))
    if out.exists() and not a.force:
        if not short:
            print(f"{out.name} already exists; not overwriting")
            build = False
        elif email_sent(ws):
            print(f"{out.name} was built before the mirror covered the week, but its email has gone out; not rebuilding")
            build = False
        else:
            print(f"{out.name} was built before the mirror covered the week and its email hasn't gone out; rebuilding")
    if build:
        data = collect.collect(today, a.src)
        if not collect.covers(data["data_through"], we) and not a.allow_short:
            held = (f"the mirror has posts only through {data['data_through']}, not past the week's end ({we}); "
                    f"not writing {out.name}. Rerun once the mirror has caught up.")
            print(f"HELD: {held}")
            build = False
    if build:
        # days after data_through are short, not missing (held above unless --allow-short, which says so)
        accepted = set(a.accept_missing)
        checked = {d: n for d, n in data["days"].items() if d <= (data["data_through"] or "") and d not in accepted}
        data["missing_accepted"] = [(d, collect.api_day_total(d)) for d in sorted(accepted)
                                    if d in data["days"] and not data["days"][d]]
        if gaps := collect.day_gaps(checked):
            held = (f"the mirror is missing {len(gaps)} day(s) of the week {ws} to {we}: " + "; ".join(gaps)
                    + f". Not writing {out.name}. Rerun once the mirror has the day(s).")
            print(f"HELD: {held}")
            build = False
        else:
            print("every day of the week is in the mirror: " + ", ".join(f"{d} {n:,}" for d, n in data["days"].items()))
    if build:
        out.parent.mkdir(exist_ok=True)
        samples, sample_cost = None, 0.0
        spend.LEDGER = spend.Ledger(spend.CAP_USD if a.cap is None else a.cap)   # this run's spending, from zero
        try:
            if a.samples:
                samples, sample_cost = sampled_summaries(data, a, ws)
            opening = written_opening(data, ws) if a.opening and a.style == "story" else None
        except spend.CapReached as e:
            # before the samples, opening, CSV or digest file is written: nothing to commit, open as an issue or
            # email; the step and the run fail (no written=/file= output, so the later steps don't run either)
            print(spend.error_line(e), file=sys.stderr)
            return spend.CAP_EXIT
        print(f"Claude spend: {json.dumps(spend.LEDGER.as_dict())}")
        if a.samples:
            save_samples(samples, sample_cost, a, ws)
        csv_path = ROOT / "digests" / "data" / f"{ws}.csv"
        csv_path.parent.mkdir(exist_ok=True)
        with open(csv_path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["docket_id", "agency", "posted_this_week", "posted_prior_week", "mean_posted_prior_4_weeks"])
            w.writerows([c["docket_id"], c["agency"], c["this_week"], c["prior_week"], round(c["prior_avg"], 2)]
                        for c in data["counts"])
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
