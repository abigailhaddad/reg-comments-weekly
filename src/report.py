"""Turn a week's counts into the digest. Plain rules, no model.

Sections (a docket can appear in more than one):
  Most comments posted   the top TOP_N dockets by comments posted that week.
  New dockets            first posted comment within NEW_WITHIN_DAYS before the week, >= MIN_CANDIDATE posted.
  Sudden jumps           not new, >= SURGE_MIN posted, and >= SURGE_FACTOR times its mean of the 4 prior weeks.
  Closing soon           comment period ends within CLOSING_DAYS of the report date, >= MIN_CANDIDATE posted.

A docket gets a "bulk" note when one day holds BULK_SHARE or more of its week's posts and it posted
at least BULK_MIN: agencies often post in batches, so that week is likely a release, not a surge.
"""
from __future__ import annotations

import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from topic_mail import footer  # noqa: E402

from collect import MIN_CANDIDATE, covers  # noqa: E402
from settings import CONFIG  # noqa: E402

# Thresholds: config/reg-comments-weekly.yaml (selection)
_SEL = CONFIG["selection"]
TOP_N = _SEL["top_n"]
STORY_TABLE_N = _SEL["story_table_n"]   # the story style's table (every docket is in the CSV)
SECTION_N = _SEL["section_n"]
NEW_WITHIN_DAYS = _SEL["new_within_days"]
SURGE_MIN = _SEL["surge_min"]
SURGE_FACTOR = _SEL["surge_factor"]
BULK_SHARE = _SEL["bulk_share"]
BULK_MIN = _SEL["bulk_min"]
CLOSING_DAYS = _SEL["closing_days"]
T = CONFIG["text"]   # every word the digest shows (config/reg-comments-weekly.yaml)
LINKS_PER_SENTENCE = CONFIG["sample"]["links_per_sentence"]
COMMENT_URL = "https://www.regulations.gov/comment/{}"


def agency_names() -> dict[str, str]:
    return json.loads((ROOT / "agency_names.json").read_text())


def annotate(data: dict) -> list[dict]:
    """The candidate dockets with every flag worked out."""
    ws, today = data["week_start"], data["today"]
    new_after = (ws - timedelta(days=NEW_WITHIN_DAYS)).isoformat()
    rows = []
    for c in data["candidates"]:
        d = c["docket_id"]
        hist = data["history"].get(d, {"total": c["this_week"], "first_posted": None})
        info = {"abstract": "", **data["info"].get(d, {"title": "", "type": "", "closes": None})}
        day, day_n = data["busiest"].get(d, (None, 0))
        base = max(c["prior_avg"], 1.0)
        is_new = bool(hist["first_posted"]) and hist["first_posted"] >= new_after
        rows.append({
            **c, **info, "total": hist["total"], "first_posted": hist["first_posted"],
            "new": is_new,
            "jump": (not is_new) and c["this_week"] >= SURGE_MIN and c["this_week"] >= SURGE_FACTOR * base,
            "factor": c["this_week"] / base,
            "bulk": c["this_week"] >= BULK_MIN and day_n / c["this_week"] >= BULK_SHARE,
            "bulk_day": day, "bulk_share": day_n / c["this_week"] if c["this_week"] else 0.0,
            "closing": bool(info["closes"]) and today.isoformat() <= info["closes"]
                       <= (today + timedelta(days=CLOSING_DAYS)).isoformat(),
        })
    return rows


def note(r: dict) -> str:
    bits = []
    if r["new"]:
        bits.append(T["note_new"].format(day=r['first_posted']))
    if r["jump"]:
        bits.append(T["note_jump"].format(factor=f"{r['factor']:.0f}"))
    if r["bulk"]:
        bits.append(T["note_bulk"].format(share=f"{r['bulk_share']:.0%}", day=r['bulk_day']))
    return "; ".join(bits)


# A cut title never ends on one of these: "Commercial Fishing in the" reads as cut mid-thought.
FUNCTION_WORDS = {"a", "an", "and", "as", "at", "by", "for", "from", "in", "into", "of", "on", "or", "the", "to",
                  "under", "with", "via", "per", "&"}
TABLE_TITLE = 150     # characters, the table style's About column
COMPACT_TITLE = 100   # the story style's table
CODE_AT_END = re.compile(r"[.;:,]\s+(\(?[A-Z]{2,}[A-Z0-9]*(?:-[A-Z0-9]+)+\)?)$")


def clean_title(title: str | None) -> str:
    """One line, no table pipes, and a trailing document code set off in parentheses: "... (CARE) in Patient Care.
    CMS-3484-P" -> "... (CARE) in Patient Care (CMS-3484-P)"."""
    t = " ".join((title or T["no_title"]).split()).replace("|", "/")
    m = CODE_AT_END.search(t)
    if m:
        code = m.group(1).strip("()")
        t = t[:m.start()].rstrip() + f" ({code})"
    return t


def cut(text: str, limit: int) -> str:
    """At most `limit` characters, cut at a word boundary, never ending on a function word or punctuation, with "…"
    when anything was cut."""
    if len(text) <= limit:
        return text
    words = text[:limit].split(" ")
    if len(text) > limit and text[limit] != " ":
        words = words[:-1]   # the last word was cut mid-word
    while words and (words[-1].lower().strip(",;:.") in FUNCTION_WORDS or not words[-1].strip(",;:.-–—(")):
        words.pop()
    out = " ".join(words).rstrip(",;:-–—( ")
    if out.count("(") > out.count(")"):   # never leave a parenthesis open
        out = out[:out.rfind("(")].rstrip(",;:-–— ")
    return out + "…"


def table(rows: list[dict], names: dict[str, str], compact: bool = False) -> list[str]:
    """compact (the story style): shorter titles and no week-before column (it is in the CSV)."""
    cols = ["docket", "agency", "about", "posted"] + ([] if compact else ["week_before"]) + ["all_time", "closes", "note"]
    out = ["| " + " | ".join(T[f"col_{c}"] for c in cols) + " |",
           "|---|---|---|---:|---:|---|---|" if compact else "|---|---|---|---:|---:|---:|---|---|"]
    limit = COMPACT_TITLE if compact else TABLE_TITLE
    for r in rows:
        title = cut(clean_title(r["title"]), limit)
        agency = names.get(r["agency"], r["agency"] or "")
        prior = "" if compact else f" | {r['prior_week']:,}"
        out.append(f"| [{r['docket_id']}](https://www.regulations.gov/docket/{r['docket_id']}) | {agency} | {title} "
                   f"| {r['this_week']:,}{prior} | {r['total']:,} | {r['closes'] or ''} | {note(r)} |")
    return out


def fmt_week(ws: date, we: date) -> str:
    if ws.month == we.month:
        return f"{ws:%b} {ws.day}–{we.day}, {we.year}"
    return f"{ws:%b} {ws.day} – {we:%b} {we.day}, {we.year}"


def sample_section(samples: list[dict], data: dict) -> list[str]:
    """What a random sample of comments says, for the top dockets. Counts are by script from model labels."""
    L = ["", f"## {T['samples_heading']}", "", T["samples_intro"]]
    for r in samples:
        d = r["docket_id"]
        raw = data["info"].get(d, {}).get("title") or ""
        L += ["", f"### {d}" + (f": {cut(clean_title(raw), TABLE_TITLE)}" if raw.strip() else "")]
        if r.get("error"):
            L.append(T["samples_error"].format(error=r['error']))
            continue
        n = len(r["readable_ids"])
        none = len(r["no_text"])
        detail = T["samples_detail"].format(n=n) + (T["samples_detail_none"].format(n=none) if none else "")
        L.append(T["samples_drawn"].format(size=r['sample_size'], total=f"{r['total_posted']:,}", detail=detail))
        stances = ", ".join(f"{s} {c}" for s, c in sorted(r["stances"].items(), key=lambda kv: -kv[1]) if c)
        L.append(T["samples_stance"].format(stances=stances, agree=r['check_agree'], n=r['check_n']))
        dup = sum(len(g) for g in r["duplicate_groups"])
        L.append(T["samples_dups"].format(dup=dup, n=n, groups=len(r['duplicate_groups'])) if dup else T["samples_no_dups"])
        L += ["", summary_text(r)]
        if r["themes"]:
            L += [""] + [T["samples_theme"].format(label=t['label'], k=len(t['indices']), n=n) for t in r["themes"]]
    return L


def plain_list(items: list[str]) -> str:
    items = [i for i in items if i]
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + T["list_and"] + items[-1] if items else ""


def short_title(title: str, limit: int = 110) -> str:
    return cut(clean_title(title), limit)


def nice_day(iso: str) -> str:
    """"2026-11-03" -> "Nov 3"."""
    d = date.fromisoformat(iso[:10])
    return f"{d:%b} {d.day}"


def delta_phrase(this: int, prior: int) -> str:
    if prior == 0:
        return "none the week before"
    return f"up from {prior:,}" if this > prior else f"down from {prior:,}" if this < prior else "the same as the week before"


STANCE_WORDS = T["stance_words"]


def sample_sentence(r: dict) -> str:
    n = len(r["readable_ids"])
    counts = [(s, c) for s, c in sorted(r["stances"].items(), key=lambda kv: -kv[1]) if c]
    parts = [T["sample_all" if c == n else "sample_some"].format(n=c, stance=STANCE_WORDS[s]) for s, c in counts]
    dup = sum(len(g) for g in r["duplicate_groups"])
    copies = T["sample_copies"].format(n=dup) if dup else T["sample_no_copies"]
    return T["sample_in_n"].format(n=n, parts=plain_list(parts), copies=copies)


def summary_text(r: dict) -> str:
    """The sample summary, each sentence followed by links to the sampled comments that the check confirmed it draws
    on (sample.verify_citations), at most LINKS_PER_SENTENCE, inside the sentence's final period: "... too little
    time ([3](url), [7](url))." The link text is the comment's number in the sample. A summary stored before
    citations existed (no "summary_sentences") is shown as it was, without links."""
    sentences = r.get("summary_sentences")
    if not sentences:
        return r["summary"]
    out = []
    for s in sentences:
        text = s["sentence"]
        # the first ones the model cited (its most direct), shown in number order
        kept = sorted((s.get("kept") or [])[:LINKS_PER_SENTENCE], key=lambda k: k["number"])
        if kept:
            links = T["summary_links"].format(links=", ".join(
                T["summary_link"].format(n=k["number"], url=COMMENT_URL.format(k["comment_id"])) for k in kept))
            end = re.search(r"[.!?][\"'”’)]*$", text)
            text = text[:end.start()] + links + text[end.start():] if end else text + links
        out.append(text)
    return " ".join(out)


def first_sentence(text: str, limit: int = 400) -> str:
    """The abstract's first sentence, verbatim (a period after a capital, as in "U.S.", doesn't end it)."""
    t = " ".join((text or "").split())
    m = re.search(r"(?<=[a-z0-9)\]]\.)\s+(?=[A-Z(])", t)
    s = t[:m.start()] if m else t
    return s if len(s) <= limit else s[:limit].rsplit(" ", 1)[0].rstrip(",;:") + " …"


def story_parts(data: dict, rows: list[dict], top_n: int = 3) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    """The dockets the story writes about: the top ones, then every new one, jump and closing soon. These three lists
    are not capped here: "Also moving" (also_moving) caps their union at ALSO_N and counts the rest, so a cap here
    would drop dockets from that count without saying so."""
    by = {r["docket_id"]: r for r in rows}
    lead = [by[c["docket_id"]] for c in data["counts"][:top_n] if c["docket_id"] in by]
    rest_new = [r for r in rows if r["new"] and r not in lead]
    rest_jump = [r for r in rows if r["jump"] and r not in lead]
    rest_close = sorted([r for r in rows if r["closing"] and r not in lead], key=lambda r: r["closes"])
    return lead, rest_new, rest_jump, rest_close


def story_dockets(data: dict, rows: list[dict]) -> list[str]:
    """The dockets the story shows: the featured ones, then those under "Also moving"."""
    lead = story_parts(data, rows)[0]
    return [r["docket_id"] for r in lead] + [r["docket_id"] for r in also_moving(data, rows)[0]]


def built_short(md: str) -> bool:
    """True when a digest's text carries text.mirror_short: it was built while the mirror stopped before the week's
    end, so its counts are low."""
    return T["mirror_short"].split("{")[0].strip() in md


def through(data: dict) -> str:
    """The as-of date for the intro sentence (2026-11-28): "Counts through Nov 25. " (the mirror's data_through)."""
    return T["through"].format(day=nice_day(data['data_through'])) if data.get("data_through") else T["through_unknown"]


def story(data: dict, names: dict[str, str], samples: list[dict] | None, rows: list[dict], top_n: int = 3,
          opening: dict | None = None) -> list[str]:
    """The week as short paragraphs, not a table. Every number comes from the counts. `opening` is the checked
    paragraph from opening.py; it is used only if its status is "kept"."""
    t, today = data["totals"], data["today"]
    sample_by = {r["docket_id"]: r for r in (samples or [])}
    lead, rest_new, rest_jump, rest_close = story_parts(data, rows, top_n)
    out = []
    in_opening: set[str] = set()   # dockets the opening already describes from their abstract
    if opening and opening.get("status") == "kept" and opening.get("text"):
        out += [opening["text"], ""]
        in_opening = {src.get("docket") for src in opening.get("sources") or []}
    # the week-over-week change and the top dockets' share are in the table below, not in the prose
    out.append(T["story_intro"].format(comments=f"{t['this_week']:,}", dockets=f"{t['dockets']:,}")
               + through(data) + T["story_posted"])
    for r in lead:
        agency = names.get(r["agency"], r["agency"] or "")
        para = [f"### {short_title(r['title'])}", ""]
        if r.get("abstract") and len(r["abstract"]) >= 40 and r["docket_id"] not in in_opening:
            para += [T["abstract"].format(sentence=first_sentence(r['abstract'])), ""]
        para += [T["lead_counts"].format(agency=agency, posted=f"{r['this_week']:,}", total=f"{r['total']:,}")]
        if r["closes"]:
            para[-1] += T["lead_closed" if r["closes"] < today.isoformat() else "lead_open"].format(day=nice_day(r['closes']))
        if r["bulk"]:
            para[-1] += T["lead_bulk"].format(share=f"{r['bulk_share']:.0%}", day=nice_day(r['bulk_day']))
        if r["new"]:
            para[-1] += T["lead_first"].format(day=nice_day(r['first_posted']))
        sm = sample_by.get(r["docket_id"])
        if sm and not sm.get("error"):
            para += ["", sample_sentence(sm), "", summary_text(sm)]
        out += [""] + para

    listed, left = also_moving(data, rows, top_n)
    if listed:
        out += ["", f"## {T['also_heading']}", ""]
        for r in listed:
            out += [also_line(r, names), ""]
        if left:
            out += [T["also_left_one" if left == 1 else "also_left_many"].format(n=left), ""]
    return out


SITE_URL = "https://reg-comments-weekly.abigailhaddad.com"
HOW_URL = SITE_URL + "/about"
REPO_URL = "https://github.com/abigailhaddad/reg-comments-weekly"
ALSO_N = _SEL["also_n"]   # "Also moving" lists the busiest of the week's new, jumping and closing-soon dockets


def also_moving(data: dict, rows: list[dict], top_n: int = 3) -> tuple[list[dict], int]:
    """The dockets under "Also moving": new, jumping or closing soon, not already featured, one entry per docket,
    the ALSO_N with the most comments posted this week. Returns (listed, how many others met the rules)."""
    _, rest_new, rest_jump, rest_close = story_parts(data, rows, top_n)
    seen: dict[str, dict] = {}
    for r in rest_new + rest_jump + rest_close:
        seen.setdefault(r["docket_id"], r)
    ranked = sorted(seen.values(), key=lambda r: (-r["this_week"], r["docket_id"]))
    return ranked[:ALSO_N], max(0, len(ranked) - ALSO_N)


def also_line(r: dict, names: dict[str, str]) -> str:
    """One line per docket, with every flag it has (a docket both new and closing soon is listed once)."""
    bits = []
    if r["new"]:
        bits.append(T["also_new"].format(day=nice_day(r['first_posted'])))
    if r["jump"]:
        bits.append(T["note_jump"].format(factor=f"{r['factor']:.0f}"))
    bits.append(T["also_posted"].format(n=f"{r['this_week']:,}"))
    if r["closing"]:
        bits.append(T["also_closes"].format(day=nice_day(r['closes'])))
    return T["also_line"].format(title=short_title(r['title'], 80), agency=names.get(r['agency'], r['agency']),
                                 bits="; ".join(bits))


def fmt_day(d: str) -> str:
    """'Nov 29' from '2026-11-29'."""
    from datetime import date as _d
    x = _d.fromisoformat(d)
    return f"{x:%b} {x.day}"


def filled_line(filled: dict[str, int]) -> str:
    """"Counts for Nov 29 come straight from regulations.gov." for the days filled from the API."""
    return T["filled_day"].format(days=plain_list([fmt_day(d) for d in sorted(filled)]))


def render(data: dict, names: dict[str, str] | None = None, samples: list[dict] | None = None,
           sample_cost: float = 0.0, style: str = "table", opening: dict | None = None) -> str:
    names = names if names is not None else agency_names()
    ws, we, t = data["week_start"], data["week_end"], data["totals"]
    rows = annotate(data)
    by_week = {r["docket_id"]: r for r in rows}
    L = ["# " + T["heading"].format(name=T["name"], week=fmt_week(ws, we)), ""]
    if style == "story":
        L += story(data, names, samples, rows, opening=opening)
        if data.get("filled"):   # days the mirror never loaded, counted from regulations.gov's API (src/fill.py)
            L += ["", filled_line(data["filled"])]
        top_n = STORY_TABLE_N
        if data["data_through"] and data["data_through"] < we.isoformat():
            L += ["", T["mirror_short"].format(date=data['data_through'])]
        top = [by_week[c["docket_id"]] for c in data["counts"][:top_n] if c["docket_id"] in by_week]
        if top:
            L += ["", f"## {T['numbers_heading']}", "", T["numbers_intro"].format(n=len(top)), ""] + table(top, names, compact=True)
        if samples:
            L += ["", T["samples_note"]]
    else:
        short = not covers(data["data_through"], we)
        # no week-over-week change for a week the mirror doesn't cover: its count is low
        change = T["table_change"].format(pct=f"{t['this_week'] / t['prior_week'] - 1:+.0%}") \
            if t["prior_week"] and not short else ""
        L.append(T["table_intro"].format(comments=f"{t['this_week']:,}", dockets=f"{t['dockets']:,}", change=change)
                 + through(data) + T["table_posted"])
        if data.get("filled"):
            L += ["", filled_line(data["filled"])]
        if data["data_through"] and data["data_through"] < we.isoformat():
            L += ["", T["mirror_short"].format(date=data['data_through'])]
        top = [by_week[c["docket_id"]] for c in data["counts"][:TOP_N] if c["docket_id"] in by_week]
        if top:
            L += ["", f"## {T['top_heading']}", ""] + table(top, names)
        if samples:
            L += sample_section(samples, data)
        sections = [(T["new_heading"], [r for r in rows if r["new"]], T["new_rule"].format(days=NEW_WITHIN_DAYS)),
                    (T["jump_heading"], [r for r in rows if r["jump"]], T["jump_rule"].format(min=f"{SURGE_MIN:,}", factor=SURGE_FACTOR)),
                    (T["closing_heading"], sorted([r for r in rows if r["closing"]], key=lambda r: r["closes"]), T["closing_rule"].format(days=CLOSING_DAYS))]
        for title, found, rule in sections:
            if found:
                L += ["", f"## {title}", "", T["section_rule"].format(rule=rule, n=SECTION_N), ""] + table(found[:SECTION_N], names)
    # 2026-11-28: the digest ends with one line. The model, cost, mirror and threshold notes are on the about
    # page (about.md), which links the rules; the opening and sample records are in digests/openings|samples/.
    L += ["", "---", "", how_line(bool(opening and opening.get("status") == "kept")
                       or any("error" not in r for r in samples or []))]
    return "\n".join(L) + "\n"


def how_line(claude_wrote: bool) -> str:
    """The digest's and the email's last line (2026-11-28): topic_mail's footer, linking the site's about page.
    "Written with Claude." only when the digest has Claude-written text (the kept opening paragraph or a sampled
    summary). Its words are in topic-mail's text.yaml."""
    return footer(HOW_URL, REPO_URL, claude=claude_wrote)
