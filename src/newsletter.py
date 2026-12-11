"""Send the week's digest as this project's topic of the Federal Data Stories newsletter (Buttondown, via topic-mail).

    BUTTONDOWN_API_KEY=... python src/newsletter.py digests/<week>.md [--mode draft|send|dry-run] [--example]
        [--preview-to me@x] [--print]

The email is built from two committed files: the digest (digests/<week>.md) and its CSV (digests/data/<week>.csv).
It reuses the digest's own text (the featured dockets' count lines, sample sentences and sample summaries, and the
"Also moving" lines). Its one model call is for the subject (src/subject.py): no date, the name and a short version
of the top item; if no option passes the checks, the top docket's title cut at a word. Without ANTHROPIC_API_KEY, or
if the call fails, the draft gets that same subject, but a send is held (below). It changes what the house rules ask:
* the lead is one sentence with one number (the week's total, the sum of the CSV, the same as the digest's intro);
* the busiest docket goes under a "Top item" heading; each docket is shown by its docket ID, linked to
  regulations.gov, with its short title unlinked. The ID comes from the CSV: the row with the docket's agency and
  its comments posted this week. A featured docket that doesn't match exactly one row stops the email; an
  "Also moving" line that doesn't is left out of it (it stays on the week's page);
* the abstract quote is left out (no quotes in the email), and so are the table and notes (on the week's page).
Every word added here is in text: in config/reg-comments-weekly.yaml.

topic_mail sends only to subscribers tagged text.email_topic, always saves and checks a draft first, and never
sends the same edition (the week's Monday) twice. --example labels the draft text.email_example and gives it its
own edition. A send is held (saved as a draft, reason on stderr, exit code 3 so the workflow run fails) when the
digest says the mirror stopped before the week's end, or when the digest isn't for the last complete week, or
(2026-12-05, topic_mail.LLMCheck) when any model call behind the email failed after its retries or there is no
ANTHROPIC_API_KEY (one sampled docket whose mirror read failed is logged, not held, unless more than half fail): the subject call here, and the week's samples and opening as run.py saved them (calls.py). An
edition that has already gone out is left alone: a rerun with a failed call then exits 0, not 3.

Named newsletter.py, not email.py: src/ is on sys.path, and an email.py there would shadow the standard library.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from topic_mail import HELD_EXIT, HeldSend, LLMCheck, retry_waited, send  # noqa: E402

import calls  # noqa: E402
import collect  # noqa: E402
import report  # noqa: E402
import spend  # noqa: E402
import subject as subject_line  # noqa: E402
from report import T  # noqa: E402

TOPIC = T["email_topic"]   # the Buttondown tag; must equal the hub's site.yaml tag
HELD = HELD_EXIT           # 3: exit code when a send was held and saved as a draft instead


def static(key: str) -> str:
    """A text value's words before its first placeholder: how the digest's own lines are recognised."""
    return T[key].split("{")[0]


# "16,504 comments were posted this week": the featured docket's count, in the words of text.lead_counts
POSTED = re.compile(r"([\d,]+)" + re.escape(T["lead_counts"].split("{posted}")[1].split("{")[0].rstrip(", ")))
ALSO = re.compile(r"^\*\*(?P<title>.+?)\*\* (?P<rest>\(.*)$")


def docket_url(d: str) -> str:
    return f"https://www.regulations.gov/docket/{d}"


def load_csv(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as fh:
        return [{**r, "posted_this_week": int(r["posted_this_week"])} for r in csv.DictReader(fh)]


def match(rows: list[dict], names: dict, text: str, prefix: str, posted: set[int]) -> str | None:
    """The docket ID of the one CSV row whose agency, as the digest writes it (prefix.format(agency=...)), starts
    `text` and whose comments posted this week are in `posted`; None if there are none or several. Only rows with
    at least collect.MIN_CANDIDATE posted can be featured or "Also moving", so smaller numbers in the line (days,
    and smaller dockets) can't match."""
    found = {r["docket_id"] for r in rows
             if r["posted_this_week"] >= collect.MIN_CANDIDATE and r["posted_this_week"] in posted
             and text.startswith(prefix.format(agency=names.get(r["agency"], r["agency"])))}
    return found.pop() if len(found) == 1 else None


def numbers(s: str) -> set[int]:
    return {int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", s)}


def _count_line(key: str) -> re.Pattern:
    """A digest line written from text.<key>, with its {n} captured."""
    return re.compile("^" + re.escape(T[key]).replace(re.escape("{n}"), r"([\d,]+)") + "$")


ALSO_LEFT = [_count_line("also_left_one"), _count_line("also_left_many")]


def also_left(md: str) -> int:
    """How many more dockets the digest's "Also moving" says met its rules but aren't listed (0 when it says none)."""
    for line in md.splitlines():
        for p in ALSO_LEFT:
            m = p.match(line.strip())
            if m:
                return int(m.group(1).replace(",", ""))
    return 0


def parse(md: str) -> tuple[list[dict], list[str]]:
    """The digest's featured dockets ([{"title", "paras"}]) and its "Also moving" lines."""
    featured, also, block = [], [], None
    for line in md.splitlines():
        if line.startswith("### "):
            block = "featured"
            featured.append({"title": line[4:].strip(), "paras": []})
        elif line.startswith("## "):
            block = "also" if line[3:].strip() in (T["also_heading"], T["also_heading_old"]) else None
        elif line.startswith("# ") or line.startswith("---"):
            block = None
        elif block == "featured" and line.strip():
            featured[-1]["paras"].append(line.strip())
        elif block == "also" and line.startswith("**"):
            also.append(line.strip())
    return featured, also


def featured_docket(f: dict, rows: list[dict], names: dict) -> str:
    """The featured docket's ID, from the CSV; stops the email if there isn't exactly one."""
    counts = next((p for p in f["paras"] if POSTED.search(p)), None)
    # text.lead_counts starts "{agency}. "
    d = match(rows, names, counts, "{agency}. ", {int(POSTED.search(counts).group(1).replace(",", ""))}) if counts else None
    if not d:
        raise SystemExit(f"no single CSV row for the featured docket {f['title']!r}; not building the email")
    return d


def top_item(featured: list[dict], rows: list[dict], names: dict) -> dict | None:
    """What the subject is written from: the top item's title (as the digest shows it), agency and docket ID."""
    if not featured:
        return None
    d = featured_docket(featured[0], rows, names)
    code = next(r["agency"] for r in rows if r["docket_id"] == d)
    return {"title": featured[0]["title"], "agency": names.get(code, code), "code": code, "docket": d,
            "about": about(featured[0])}


def about(f: dict, limit: int = 1500) -> str:
    """What the featured docket is about, in the digest's own words (its abstract and the sampled-comment summary),
    for the subject call. Links, count lines and the sample-count line are left out."""
    keep = [p for p in f["paras"] if not POSTED.search(p) and not p.startswith("In a random sample")]
    text = re.sub(r"\s*\(\[[^\]]*\]\([^)]*\)(?:, \[[^\]]*\]\([^)]*\))*\)", "", " ".join(keep))
    return " ".join(text.split())[:limit]


def featured_entry(f: dict, rows: list[dict], names: dict) -> list[str]:
    paras = [p for p in f["paras"] if not p.startswith(static("abstract"))]   # the abstract quote stays on the page
    d = featured_docket(f, rows, names)
    out = [f"**[{d}]({docket_url(d)})** · {f['title']}", ""]
    for p in paras:
        out += [p, ""]
    return out


def also_entry(line: str, rows: list[dict], names: dict) -> str | None:
    m = ALSO.match(line)
    if not m:
        return None
    rest = m.group("rest")
    d = match(rows, names, rest, "({agency})", numbers(rest))   # text.also_line: "**{title}** ({agency})..."
    return f"- [{d}]({docket_url(d)}) · {m.group('title')} {rest}" if d else None


def build(md_path: Path, names: dict | None = None, client=None, llm=None) -> tuple[str, str]:
    """(subject, body) for the digest at md_path. client: an Anthropic client for the subject (subject.py), or
    None for the subject without a model call. llm: the run's topic_mail.LLMCheck; a failed subject call is
    recorded on it."""
    names = names if names is not None else report.agency_names()
    ws = date.fromisoformat(md_path.stem)
    md = md_path.read_text(encoding="utf-8")
    rows = load_csv(md_path.parent / "data" / f"{md_path.stem}.csv")
    featured, also = parse(md)
    url = f"{report.SITE_URL}/{ws}.html"
    out = [T["email_lead"].format(comments=f"{sum(r['posted_this_week'] for r in rows):,}"), ""]
    if featured:
        out += [f"## {T['email_top_heading']}", ""] + featured_entry(featured[0], rows, names)
    if featured[1:]:
        out += [f"## {T['email_more_heading']}", ""]
        for f in featured[1:]:
            out += featured_entry(f, rows, names)
    # the featured dockets are the week's busiest: say of how many, when there are more (every docket is in the CSV)
    with_any = sum(1 for r in rows if r["posted_this_week"] > 0)
    if featured and with_any > len(featured):
        out += [T["email_featured_of"].format(shown=len(featured), total=f"{with_any:,}"), ""]
    lines = [x for x in (also_entry(a, rows, names) for a in also) if x]
    for a in also:
        if not also_entry(a, rows, names):
            print(f"left out of the email (no single CSV row): {a[:80]}", file=sys.stderr)
    # dockets that met the "Also moving" rules but aren't in the email: those the digest's cap left out, and lines
    # dropped above for want of a single CSV row
    left = also_left(md) + len(also) - len(lines)
    if lines or left:
        out += [f"## {T['also_heading']}", ""] + lines + [""]
    if left:
        out += [T["email_also_left_one" if left == 1 else "email_also_left_many"].format(n=f"{left:,}"), ""]
    out += [T["email_everything"].format(url=url), ""]
    claude_wrote = any(p.startswith(static("sample_in_n")) for f in featured for p in f["paras"])
    out.append(report.how_line(claude_wrote))
    subject, log = subject_line.make(top_item(featured, rows, names), client)
    print(json.dumps({"subject": subject, **log, "retry_waited_s": round(retry_waited(), 1)}), file=sys.stderr)
    if llm is not None:
        if "error" in log:
            llm.failed("subject", log["error"])
        elif log.get("held"):   # no option passed the checks and the judge twice: a raw title is not sent
            llm.failed("subject", "no subject option passed the checks; the title cut at a word is not sent")
        elif "model" in log:
            llm.ok()
    return subject, "\n".join(out)


def held_reason(md_path: Path, today: date) -> str | None:
    """Why a send of this digest must be held, or None."""
    if report.built_short(md_path.read_text(encoding="utf-8")):
        return "the digest says the mirror stopped before the end of the week, so its counts are low"
    week = collect.week_bounds(today)[0]
    if md_path.stem != week.isoformat():
        return f"the digest is for the week of {md_path.stem}, not the last complete week ({week})"
    return None


def held_marker(md_path: Path) -> Path:
    """digests/held/<week>.txt: the week's email was held, so the site leaves its digest out (owner, 2026-12-05:
    a held week publishes nothing). The weekly workflow commits it; a later run that sends or drafts the week
    without holding deletes it."""
    return md_path.parent / "held" / f"{md_path.stem}.txt"


def mark_held(md_path: Path, why: str | None) -> None:
    """Write the week's held marker (why) or, with why None, delete it."""
    f = held_marker(md_path)
    if why is None:
        f.unlink(missing_ok=True)
        return
    f.parent.mkdir(exist_ok=True)
    f.write_text(why.strip() + "\n", encoding="utf-8")


def edition_sent(edition: str) -> bool:
    """True when Buttondown has this edition sent or scheduled. A failed lookup is False: send() looks again and
    reports the problem itself."""
    try:
        import topic_mail.core as core
        return any(e.get("status") in core.DONE for e in core.find_edition(TOPIC, edition))
    except Exception:   # noqa: BLE001
        return False


def main(argv=None, today: date | None = None) -> int:
    ap = argparse.ArgumentParser(prog="newsletter.py")
    ap.add_argument("digest", type=Path, help="digests/<week start>.md")
    ap.add_argument("--mode", choices=("dry-run", "draft", "send"), default="draft")
    ap.add_argument("--example", action="store_true", help="a labelled draft with its own edition; never sends")
    ap.add_argument("--preview-to", action="append", default=[], metavar="EMAIL",
                    help="also email a test copy of the draft to this address (repeatable)")
    ap.add_argument("--print", action="store_true", help="print the email and exit")
    ap.add_argument("--cap", type=float, help="this run's Claude spending limit in USD (default: "
                                              "spend.cap_usd_per_run in config/reg-comments-weekly.yaml)")
    a = ap.parse_args(argv)
    if a.example and a.mode == "send":
        ap.error("--example never sends")
    llm = LLMCheck()   # no ANTHROPIC_API_KEY, or any failed call behind the email, holds a send
    if a.mode == "send" and not a.example and edition_sent(a.digest.stem):
        # the automatic retry after a send: no subject call (it would cost money, and in an outage wait for retries
        # to no purpose), nothing to hold. send() would skip the email either way.
        print(f"the week's email has already gone out; nothing to do (week {a.digest.stem})", file=sys.stderr)
        mark_held(a.digest, None)
        return 0
    calls.record(llm, a.digest.parent, a.digest.stem)   # the week's samples and opening, from run.py's files
    client = None
    if llm.available:   # the subject's model call; without a key, the fallback subject (and a send holds)
        from sample import make_client
        client = make_client()
    # the run's limit covers the week's samples and opening (run.py) too: start from what they cost
    spend.LEDGER = spend.Ledger(spend.CAP_USD if a.cap is None else a.cap,
                                spent=spend.recorded(a.digest.parent, a.digest.stem))
    try:
        subject, body = build(a.digest, client=client, llm=llm)
    except spend.CapReached as e:   # before anything is drafted or sent; the step and the run fail
        print(spend.error_line(e), file=sys.stderr)
        return spend.CAP_EXIT
    if a.print:
        print(subject + "\n\n" + body)
        return 0
    mode, held, short = a.mode, False, None
    if mode == "send" and (why := held_reason(a.digest, today or date.today())):
        print(f"NOT SENDING; saving a draft: {why}", file=sys.stderr)
        mode, held = "draft", True
        # a short digest stays off the site too; one that's only not last week's is an older, already
        # published digest and stays on it
        short = why if report.built_short(a.digest.read_text(encoding="utf-8")) else None
    if a.example:
        subject = T["email_example"] + subject
    edition = a.digest.stem + ("-example" if a.example else "")
    try:
        r = send(TOPIC, subject[:250], body, edition=edition, mode=mode, preview_to=a.preview_to or None, llm=llm)
    except HeldSend as e:   # a failed or missing model call: send() saved a draft instead (reason on stderr)
        r = e.result
        print(json.dumps({k: r.get(k) for k in ("action", "id", "status", "url")}))
        if str(r.get("action", "")).startswith("skipped: already sent"):
            print("the week's email has already gone out; nothing to hold", file=sys.stderr)
            if not a.example:
                mark_held(a.digest, None)
            return 0
        if not a.example:
            mark_held(a.digest, "model calls: " + " | ".join(e.problems))
        return HELD
    print(json.dumps({k: r.get(k) for k in ("action", "id", "status", "url")}))
    if not a.example and mode != "dry-run":
        # sent or drafted cleanly: off the held list. A draft-mode run whose model calls failed (send() holds only a
        # send) stays off the site as well.
        failed = llm.problems
        mark_held(a.digest, short or ("model calls: " + " | ".join(failed) if failed else None))
    return HELD if held else 0


if __name__ == "__main__":
    sys.exit(main())
