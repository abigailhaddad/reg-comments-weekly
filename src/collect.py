"""Weekly comment counts per docket, from the spicy-regs mirror of regulations.gov.

Reads three parquet files over HTTP range requests (no download, no API key):
  comments.parquet   one row per comment: docket_id, agency_code, posted_date, receive_date, ...
  dockets.parquet    docket_id, title, docket_type, abstract, ...
  documents.parquet  docket_id, comment_start_date, comment_end_date, ...

Counts are by POSTED date (the day the agency made the comment public), not the day it was
submitted. Submitted dates are incomplete for recent days because agencies post late, and
agencies often post in bulk, so a jump here can mean a backlog was released, not a surge of
public interest. The report flags weeks where most of a docket's posts came on one day.

A week is Monday to Sunday, by the date part of posted_date.

A week is complete only when the mirror has posts dated after its Sunday (covers) AND no day of the week is
missing: a day with 0 posts in the mirror is checked against regulations.gov's own API (day_gaps). The mirror can
move past a day without ever loading it: on 2026-12-01 it had 1,047 posts for Mon Nov 30 and none of the 62 the API
listed for Sun Nov 29, so covers() alone passed a week with a missing day.
"""
from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from datetime import date, timedelta

import duckdb

from settings import CONFIG

SOURCE = "https://r2.spicy-regs.dev"
N_PRIOR = CONFIG["selection"]["n_prior"]                # prior weeks averaged to judge a jump
MIN_CANDIDATE = CONFIG["selection"]["min_candidate"]    # comments in the week before a docket is considered


def covers(data_through: str | None, we: date) -> bool:
    """True when the mirror has posts dated after the week's last day, so it has the whole week. Posted dates are
    whole days, and posts for the week's Sunday can still be arriving until the mirror has moved past it."""
    return bool(data_through) and data_through > we.isoformat()


API = "https://api.regulations.gov/v4/comments"


def day_counts(con, src: str, ws: date, we: date) -> dict[str, int]:
    """Posts in the mirror for each day of the week, every day present (0 when the mirror has none)."""
    got = dict(con.sql(f"""SELECT substr(posted_date, 1, 10), count(*)
        FROM read_parquet('{src}/comments.parquet')
        WHERE substr(posted_date, 1, 10) BETWEEN '{ws}' AND '{we}' GROUP BY 1""").fetchall())
    days = [(ws + timedelta(days=i)).isoformat() for i in range((we - ws).days + 1)]
    return {d: int(got.get(d, 0)) for d in days}


def api_day_total(day: str) -> int:
    """Comments regulations.gov's API lists as posted on `day`. Uses $REGULATIONS_GOV_API_KEY, else the shared
    DEMO_KEY (a few calls an hour; the run asks only about days the mirror has none for). Raises on any failure."""
    key = os.environ.get("REGULATIONS_GOV_API_KEY") or "DEMO_KEY"
    q = {"filter[postedDate][ge]": day, "filter[postedDate][le]": day, "page[size]": 5, "api_key": key}
    req = urllib.request.Request(API + "?" + urllib.parse.urlencode(q), headers={"User-Agent": "reg-comments-weekly"})
    with urllib.request.urlopen(req, timeout=90) as r:
        return int(json.load(r)["meta"]["totalElements"])


def day_gaps(days: dict[str, int], api_total=None) -> list[str]:
    """The week's missing days: each day with 0 posts in the mirror that regulations.gov's API shows posts for, or
    that the API couldn't be asked about (a failed check holds too: the week can't be shown complete). A day with
    0 in both is a quiet day (weekends and holidays often are), not a gap. Days the mirror has any posts for are
    not checked: the mirror routinely runs 0-1.5% below the API, which isn't a missing day."""
    api_total = api_total or api_day_total
    gaps = []
    for d, n in sorted(days.items()):
        if n:
            continue
        try:
            api = api_total(d)
        except Exception as e:   # noqa: BLE001 - an unchecked day holds the week; the error is in the message
            gaps.append(f"{d}: 0 posts in the mirror, and regulations.gov's API could not be checked "
                        f"({type(e).__name__}: {str(e)[:120]})")
            continue
        if api:
            gaps.append(f"{d}: 0 posts in the mirror, {api:,} on regulations.gov")
    return gaps


def week_bounds(today: date) -> tuple[date, date]:
    """The most recent complete Monday-to-Sunday week strictly before `today`."""
    end = today - timedelta(days=today.weekday() + 1)
    return end - timedelta(days=6), end


def quote_list(ids: list[str]) -> str:
    return ",".join("'" + i.replace("'", "''") + "'" for i in ids)


def freshness(con, src: str, today: date) -> str:
    """Latest posted date in the mirror (ignoring junk future dates)."""
    return con.sql(f"""select max(substr(posted_date, 1, 10))
        from read_parquet('{src}/comments.parquet')
        where substr(posted_date, 1, 10) <= '{today.isoformat()}'""").fetchall()[0][0]


def weekly_counts(con, src: str, ws: date, we: date) -> list[dict]:
    """Every docket with posts in the week: this week, last week, and the mean of the 4 weeks before."""
    lo = ws - timedelta(days=7 * N_PRIOR)
    pws = ws - timedelta(days=7)
    rows = con.sql(f"""
        WITH c AS (
          SELECT docket_id, agency_code, CAST(substr(posted_date, 1, 10) AS DATE) AS d
          FROM read_parquet('{src}/comments.parquet')
          WHERE substr(posted_date, 1, 10) BETWEEN '{lo}' AND '{we}'
        )
        SELECT docket_id, any_value(agency_code),
               sum((d BETWEEN DATE '{ws}' AND DATE '{we}')::INT),
               sum((d BETWEEN DATE '{pws}' AND DATE '{ws - timedelta(days=1)}')::INT),
               sum((d BETWEEN DATE '{lo}' AND DATE '{ws - timedelta(days=1)}')::INT) / {N_PRIOR}.0
        FROM c GROUP BY 1
        HAVING sum((d BETWEEN DATE '{ws}' AND DATE '{we}')::INT) > 0
        ORDER BY 3 DESC, 1""").fetchall()
    return [{"docket_id": r[0], "agency": r[1], "this_week": int(r[2]), "prior_week": int(r[3]),
             "prior_avg": float(r[4])} for r in rows]


def week_totals(con, src: str, ws: date, we: date) -> dict:
    """Comments posted in the week and the week before, and how many dockets had any."""
    pws = ws - timedelta(days=7)
    r = con.sql(f"""
        SELECT sum((substr(posted_date, 1, 10) BETWEEN '{ws}' AND '{we}')::INT),
               sum((substr(posted_date, 1, 10) BETWEEN '{pws}' AND '{ws - timedelta(days=1)}')::INT),
               count(DISTINCT CASE WHEN substr(posted_date, 1, 10) BETWEEN '{ws}' AND '{we}' THEN docket_id END)
        FROM read_parquet('{src}/comments.parquet')
        WHERE substr(posted_date, 1, 10) BETWEEN '{pws}' AND '{we}'""").fetchall()[0]
    return {"this_week": int(r[0] or 0), "prior_week": int(r[1] or 0), "dockets": int(r[2] or 0)}


def busiest_day(con, src: str, ids: list[str], ws: date, we: date) -> dict[str, tuple[str, int]]:
    """For each docket, the day with the most posts in the week and that day's count."""
    rows = con.sql(f"""
        SELECT docket_id, substr(posted_date, 1, 10) AS d, count(*) AS n
        FROM read_parquet('{src}/comments.parquet')
        WHERE docket_id IN ({quote_list(ids)}) AND substr(posted_date, 1, 10) BETWEEN '{ws}' AND '{we}'
        GROUP BY 1, 2""").fetchall()
    best: dict[str, tuple[str, int]] = {}
    for docket, d, n in rows:
        if docket not in best or n > best[docket][1]:
            best[docket] = (d, int(n))
    return best


def history(con, src: str, ids: list[str]) -> dict[str, dict]:
    """Total comments in the mirror and the first posted date (dates before 1990 are junk)."""
    rows = con.sql(f"""
        SELECT docket_id, count(*),
               min(CASE WHEN substr(posted_date, 1, 4) >= '1990' THEN substr(posted_date, 1, 10) END)
        FROM read_parquet('{src}/comments.parquet')
        WHERE docket_id IN ({quote_list(ids)})
        GROUP BY 1""").fetchall()
    return {r[0]: {"total": int(r[1]), "first_posted": r[2]} for r in rows}


def docket_info(con, src: str, ids: list[str]) -> dict[str, dict]:
    """Title, type, abstract (the docket's own summary of the rule), and the latest comment-period end date
    among the docket's documents."""
    info = {i: {"title": "", "type": "", "closes": None, "abstract": ""} for i in ids}
    cols = {r[0] for r in con.sql(f"DESCRIBE SELECT * FROM read_parquet('{src}/dockets.parquet')").fetchall()}
    abstract = "any_value(abstract)" if "abstract" in cols else "''"
    for docket, title, kind, abst in con.sql(f"""
            SELECT docket_id, any_value(title), any_value(docket_type), {abstract}
            FROM read_parquet('{src}/dockets.parquet')
            WHERE docket_id IN ({quote_list(ids)}) GROUP BY 1""").fetchall():
        info[docket].update(title=title or "", type=kind or "", abstract=" ".join((abst or "").split()))
    for docket, closes in con.sql(f"""
            SELECT docket_id, max(substr(comment_end_date, 1, 10))
            FROM read_parquet('{src}/documents.parquet')
            WHERE docket_id IN ({quote_list(ids)})
              AND substr(comment_end_date, 1, 4) BETWEEN '2000' AND '2100'
            GROUP BY 1""").fetchall():
        info[docket]["closes"] = closes
    return info


def collect(today: date, src: str = SOURCE) -> dict:
    con = duckdb.connect()
    ws, we = week_bounds(today)
    counts = weekly_counts(con, src, ws, we)
    cands = [c for c in counts if c["this_week"] >= MIN_CANDIDATE]
    ids = [c["docket_id"] for c in cands]
    extra = ({"busiest": busiest_day(con, src, ids, ws, we), "history": history(con, src, ids),
              "info": docket_info(con, src, ids)} if ids else {"busiest": {}, "history": {}, "info": {}})
    return {"week_start": ws, "week_end": we, "today": today, "counts": counts, "candidates": cands,
            "totals": week_totals(con, src, ws, we), "days": day_counts(con, src, ws, we), "data_through": freshness(con, src, today), **extra}
