"""Weekly comment counts per docket, from the reg-comments-mirror dataset of regulations.gov data.

Reads three parquet files over HTTP range requests (no download; the API key is needed only to fill a missing day):
  comments.parquet   one row per comment: docket_id, agency_code, posted_date, receive_date, ...
  dockets.parquet    docket_id, title, docket_type, abstract, ...
  documents.parquet  docket_id, comment_start_date, comment_end_date, ...

Counts are by POSTED date (the day the agency made the comment public), not the day it was
submitted. Submitted dates are incomplete for recent days because agencies post late, and
agencies often post in bulk, so a jump here can mean a backlog was released, not a surge of
public interest. The report flags weeks where most of a docket's posts came on one day.

A week is Monday to Sunday, by the date part of posted_date.

Every day of the week the mirror has reached is compared with the API's total for it (2026-12-05: the mirror also
loads days only in part, -1.1% over the week of Oct 26, up to -2.7% a day). A day the mirror is short on by more than
fill.TOLERANCE is replaced by the API's full list, and the run's data says which (`corrected`).

A week is complete only when the mirror has posts dated after its Sunday (covers). The mirror can also move past a
day without ever loading it: on 2026-12-01 it had 1,047 posts for Mon Nov 30 and none of the 62 the API listed for Sun
Nov 29. So each day of the week with 0 posts in the mirror is asked about at regulations.gov's own API, and a day the
API has comments for is filled from the API (src/fill.py): its comments are added to every count below (the week's
totals, each docket's week, busiest day and all-time total). A day that can't be filled raises fill.FillError, and the
run holds.
"""
from __future__ import annotations

from datetime import date, timedelta

import os

import duckdb

import fill
from settings import CONFIG

# Where the three parquet files live: a base URL or a folder. MIRROR_SRC overrides it (a test run, a local copy).
SOURCE = os.environ.get("MIRROR_SRC") or "https://huggingface.co/datasets/abigailhaddad/reg-comments-mirror/resolve/main"
N_PRIOR = CONFIG["selection"]["n_prior"]                # prior weeks averaged to judge a jump
MIN_CANDIDATE = CONFIG["selection"]["min_candidate"]    # comments in the week before a docket is considered


def connect():
    """A DuckDB connection. With HF_TOKEN set, requests to huggingface.co carry it as a bearer token, so a private
    Hugging Face dataset can be read; the token is never printed and goes only to that host."""
    con = duckdb.connect()
    token = os.environ.get("HF_TOKEN", "").strip()
    if token:
        con.execute("CREATE SECRET hf_mirror (TYPE http, BEARER_TOKEN ?, SCOPE 'https://huggingface.co/')", [token])
    return con


def covers(data_through: str | None, we: date) -> bool:
    """True when the mirror has posts dated after the week's last day, so it has the whole week. Posted dates are
    whole days, and posts for the week's Sunday can still be arriving until the mirror has moved past it."""
    return bool(data_through) and data_through > we.isoformat()


def day_counts(con, src: str, ws: date, we: date) -> dict[str, int]:
    """Posts in the mirror for each day of the week, every day present (0 when the mirror has none)."""
    got = dict(con.sql(f"""SELECT substr(posted_date, 1, 10), count(*)
        FROM read_parquet('{src}/comments.parquet')
        WHERE substr(posted_date, 1, 10) BETWEEN '{ws}' AND '{we}' GROUP BY 1""").fetchall())
    days = [(ws + timedelta(days=i)).isoformat() for i in range((we - ws).days + 1)]
    return {d: int(got.get(d, 0)) for d in days}


def week_bounds(today: date) -> tuple[date, date]:
    """The most recent complete Monday-to-Sunday week strictly before `today`."""
    end = today - timedelta(days=today.weekday() + 1)
    return end - timedelta(days=6), end


def comments_rel(src: str, filled: bool = False, replaced: tuple | list = ()) -> str:
    """The comments the week is counted from: the mirror's, plus the rows filled from regulations.gov (the `filled`
    table, collect.collect) for days the mirror never loaded or loaded only in part. The mirror's own rows for a day in
    `replaced` are left out: the filled table holds that day whole."""
    mirror = f"SELECT docket_id, agency_code, posted_date FROM read_parquet('{src}/comments.parquet')"
    if replaced:
        mirror += f" WHERE substr(posted_date, 1, 10) NOT IN ({quote_list(list(replaced))})"
    return f"({mirror} UNION ALL SELECT docket_id, agency_code, posted_date FROM filled)" if filled else f"({mirror})"


def quote_list(ids: list[str]) -> str:
    return ",".join("'" + i.replace("'", "''") + "'" for i in ids)


def freshness(con, src: str, today: date) -> str:
    """Latest posted date in the mirror (ignoring junk future dates)."""
    return con.sql(f"""select max(substr(posted_date, 1, 10))
        from read_parquet('{src}/comments.parquet')
        where substr(posted_date, 1, 10) <= '{today.isoformat()}'""").fetchall()[0][0]


def weekly_counts(con, comments: str, ws: date, we: date) -> list[dict]:
    """Every docket with posts in the week: this week, last week, and the mean of the 4 weeks before."""
    lo = ws - timedelta(days=7 * N_PRIOR)
    pws = ws - timedelta(days=7)
    rows = con.sql(f"""
        WITH c AS (
          SELECT docket_id, agency_code, CAST(substr(posted_date, 1, 10) AS DATE) AS d
          FROM {comments}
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


def week_totals(con, comments: str, ws: date, we: date) -> dict:
    """Comments posted in the week and the week before, and how many dockets had any."""
    pws = ws - timedelta(days=7)
    r = con.sql(f"""
        SELECT sum((substr(posted_date, 1, 10) BETWEEN '{ws}' AND '{we}')::INT),
               sum((substr(posted_date, 1, 10) BETWEEN '{pws}' AND '{ws - timedelta(days=1)}')::INT),
               count(DISTINCT CASE WHEN substr(posted_date, 1, 10) BETWEEN '{ws}' AND '{we}' THEN docket_id END)
        FROM {comments}
        WHERE substr(posted_date, 1, 10) BETWEEN '{pws}' AND '{we}'""").fetchall()[0]
    return {"this_week": int(r[0] or 0), "prior_week": int(r[1] or 0), "dockets": int(r[2] or 0)}


def busiest_day(con, comments: str, ids: list[str], ws: date, we: date) -> dict[str, tuple[str, int]]:
    """For each docket, the day with the most posts in the week and that day's count."""
    rows = con.sql(f"""
        SELECT docket_id, substr(posted_date, 1, 10) AS d, count(*) AS n
        FROM {comments}
        WHERE docket_id IN ({quote_list(ids)}) AND substr(posted_date, 1, 10) BETWEEN '{ws}' AND '{we}'
        GROUP BY 1, 2""").fetchall()
    best: dict[str, tuple[str, int]] = {}
    for docket, d, n in rows:
        if docket not in best or n > best[docket][1]:
            best[docket] = (d, int(n))
    return best


def history(con, comments: str, ids: list[str]) -> dict[str, dict]:
    """Total comments (the mirror's plus any filled) and the first posted date (dates before 1990 are junk)."""
    rows = con.sql(f"""
        SELECT docket_id, count(*),
               min(CASE WHEN substr(posted_date, 1, 4) >= '1990' THEN substr(posted_date, 1, 10) END)
        FROM {comments}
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


def collect(today: date, src: str = SOURCE, api=None, allow_short: bool = False) -> dict:
    """The week's counts. Each day of the week, up to the mirror's latest day, is compared with regulations.gov's total
    for it (`api`: a fill.Api; tests pass a fake), but only when the mirror covers the week or `allow_short` (a run
    that will hold anyway asks nothing). A day with 0 posts in the mirror, or short of the API beyond fill.is_short, is
    counted from the API's list instead (`filled`; `corrected` is the part of it the mirror had in part). Raises
    fill.FillError when the API can't be asked, a day can't be filled or the counts don't add up to the API's totals."""
    con = connect()
    ws, we = week_bounds(today)
    days, through = day_counts(con, src, ws, we), freshness(con, src, today)
    filled, frows, api_days = {}, [], {}
    if covers(through, we) or allow_short:
        checked = {d: n for d, n in days.items() if d <= (through or "")}
        if checked:
            api = api or fill.Api()
            filled, frows, api_days = fill.fill_days(checked, api)
    corrected = {d: {"mirror": days[d], "api": n} for d, n in filled.items() if days[d]}
    con.execute("CREATE TABLE filled(docket_id VARCHAR, agency_code VARCHAR, posted_date VARCHAR)")
    if frows:
        con.executemany("INSERT INTO filled VALUES (?, ?, ?)", [(dk, ag, d + "T05:00:00Z") for d, dk, ag in frows])
    rel = comments_rel(src, filled=True, replaced=list(corrected))
    counts = weekly_counts(con, rel, ws, we)
    totals = week_totals(con, rel, ws, we)
    if filled:   # the filled days now hold exactly the API's totals, and the week adds up
        now = dict(con.sql(f"""SELECT substr(posted_date, 1, 10), count(*) FROM {rel}
            WHERE substr(posted_date, 1, 10) IN ({quote_list(list(filled))}) GROUP BY 1""").fetchall())
        if any(now.get(d, 0) != n for d, n in filled.items()):
            raise fill.FillError(f"after filling, the days count {now}; regulations.gov lists {filled}")
        kept = sum(n for d, n in days.items() if d not in filled)
        if totals["this_week"] != kept + sum(filled.values()) or \
                sum(c["this_week"] for c in counts) != totals["this_week"]:
            raise fill.FillError(f"after filling, the week's total {totals['this_week']:,} doesn't match the mirror's "
                                 f"{kept:,} on the days it has plus the {sum(filled.values()):,} filled")
    cands = [c for c in counts if c["this_week"] >= MIN_CANDIDATE]
    ids = [c["docket_id"] for c in cands]
    extra = ({"busiest": busiest_day(con, rel, ids, ws, we), "history": history(con, rel, ids),
              "info": docket_info(con, src, ids)} if ids else {"busiest": {}, "history": {}, "info": {}})
    if filled:
        known = known_dockets(con, src, ids)
        for d in sorted({dk for _, dk, _ in frows} & set(ids) - known):
            extra["info"][d] = fill.docket_details(api, d)   # a docket the mirror's tables don't have yet
    return {"week_start": ws, "week_end": we, "today": today, "counts": counts, "candidates": cands,
            "totals": totals, "days": days, "filled": filled, "corrected": corrected, "api_days": api_days, "data_through": through,
            "api_requests": getattr(api, "requests", 0), **extra}


def known_dockets(con, src: str, ids: list[str]) -> set[str]:
    """The dockets among `ids` that the mirror's dockets table has."""
    if not ids:
        return set()
    return {r[0] for r in con.sql(f"""SELECT DISTINCT docket_id FROM read_parquet('{src}/dockets.parquet')
        WHERE docket_id IN ({quote_list(ids)})""").fetchall()}
