"""Fill a day the mirror never loaded from regulations.gov's own API.

The spicy-regs mirror sometimes moves past a day without loading it (on 2026-12-01 it had none of the 62 comments the
API listed for Sun Nov 29). For each day of the week with 0 posts in the mirror, collect.collect asks the API how
many comments were posted that day; if any, it lists every one of them here and counts them per docket.

The API's comment list has no docket id. A comment id is its docket id plus a final "-NNNN" segment
(FS-2026-0199-0803 is a comment on FS-2026-0199), so the docket is the id with its last segment cut (and a "-DRAFT"
before it: ED-2025-OPE-0016-DRAFT-7212). Checked against the mirror on 2026-12-01 (proof/fill-id-check.md): it gives
the mirror's docket for every comment posted since 2008 but 3 (two in a docket the mirror has no docket id for, and
CMS-2026-1321-0106, which the API also files under CMS-2026-1024).

Limits, checked 2026-12-01: 250 results a page, and page[number] above 40 is refused, so one query reaches at most
10,000 comments. A day with more (Nov 25, 2026 had 14,499) is split by lastModifiedDate into windows of at most
10,000 each, halving a window until it fits. The rate limit is 1,000 requests an hour per key; a run stops at
MAX_REQUESTS.

A day the mirror loaded only in part is caught the same way (2026-12-05): every day of the week up to the mirror's
last day is compared with the API's total, and a day the mirror is short on by more than the tolerance is replaced by
the API's full list. The repo's own check of the week of Oct 26 found the mirror -1.1% over the week and up to -2.7% on
a day (proof/api-check-2026-10-26.md), on days that were not empty, which only the empty-day fill missed.

Any failure raises FillError, and the run holds: a list that doesn't add up to the API's own total for the day, a
duplicate, an id that doesn't end in a numeric segment, or a request that fails.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta

API_ROOT = "https://api.regulations.gov/v4/"
PAGE_SIZE = 250
MAX_PAGES = 40                     # the API refuses page[number] > 40
MAX_PER_QUERY = PAGE_SIZE * MAX_PAGES
MAX_REQUESTS = 700                 # per run; the key allows 1,000 an hour (a 70,000-comment week listed whole is ~300)
TOLERANCE_SHARE = 0.001            # a mirror day this far under the API's total (or by TOLERANCE_MIN) is within noise
TOLERANCE_MIN = 2
SORT = "lastModifiedDate,documentId"   # a fixed order, so pages don't overlap
COMMENT_ID = re.compile(r"^(.+?)(?:-DRAFT)?-(\d+)$")
STAMP = "%Y-%m-%d %H:%M:%S"


class FillError(Exception):
    """A day couldn't be filled; the week is held."""


def docket_of(comment_id: str) -> str:
    """FS-2026-0199-0803 -> FS-2026-0199; ED-2025-OPE-0016-DRAFT-7212 -> ED-2025-OPE-0016. Raises FillError for an id
    without a final numeric segment."""
    m = COMMENT_ID.match(comment_id or "")
    if not m or "-" not in m.group(1):
        raise FillError(f"comment id {comment_id!r} has no final numeric segment to cut off for its docket")
    return m.group(1)


class Api:
    """regulations.gov v4 with $REGULATIONS_GOV_API_KEY. Counts its requests; every failure raises FillError."""

    def __init__(self, key: str | None = None, max_requests: int = MAX_REQUESTS, pause: float = 0.0):
        self.key = key or os.environ.get("REGULATIONS_GOV_API_KEY") or ""
        self.max_requests, self.pause, self.requests = max_requests, pause, 0

    def get(self, path: str, query: dict) -> dict:
        if not self.key:
            raise FillError("REGULATIONS_GOV_API_KEY is not set")
        url = API_ROOT + path + "?" + urllib.parse.urlencode(query)
        last = None
        for attempt in range(3):
            if self.requests >= self.max_requests:
                raise FillError(f"stopped at {self.requests} regulations.gov requests (limit {self.max_requests})")
            self.requests += 1
            req = urllib.request.Request(url, headers={"X-Api-Key": self.key, "User-Agent": "reg-comments-weekly"})
            try:
                with urllib.request.urlopen(req, timeout=90) as r:
                    out = json.load(r)
                if self.pause:
                    time.sleep(self.pause)
                return out
            except urllib.error.HTTPError as e:
                last = f"HTTP {e.code} {e.read()[:200].decode('utf-8', 'replace')}"
                if e.code not in (429, 500, 502, 503, 504):
                    break
            except Exception as e:  # noqa: BLE001 - network trouble: retried, then raised
                last = f"{type(e).__name__}: {e}"
            time.sleep(5 * (attempt + 1))
        raise FillError(f"regulations.gov {path} failed: {str(last)[:300]}")

    def day_total(self, day: str) -> int:
        """Comments the API lists as posted on `day`."""
        return int(self.get("comments", {"filter[postedDate]": day, "page[size]": 5})["meta"]["totalElements"])

    def docket(self, docket_id: str) -> dict:
        return self.get(f"dockets/{urllib.parse.quote(docket_id)}", {})["data"]["attributes"]

    def documents(self, docket_id: str) -> list[dict]:
        """Up to 250 documents in the docket (enough for the latest comment-period end date)."""
        return [d["attributes"] for d in self.get("documents", {"filter[docketId]": docket_id,
                                                               "page[size]": PAGE_SIZE})["data"]]


def _list(api, day: str, window: tuple[datetime, datetime] | None) -> tuple[int, list[dict]]:
    """(the API's total for the query, its comments), or (total, []) when the total is over MAX_PER_QUERY."""
    q = {"filter[postedDate]": day, "page[size]": PAGE_SIZE, "sort": SORT}
    if window:
        q["filter[lastModifiedDate][ge]"], q["filter[lastModifiedDate][le]"] = (w.strftime(STAMP) for w in window)
    first = api.get("comments", {**q, "page[number]": 1})
    total = int(first["meta"]["totalElements"])
    if total > MAX_PER_QUERY:
        return total, []
    rows = list(first["data"])
    for n in range(2, -(-total // PAGE_SIZE) + 1):
        rows += api.get("comments", {**q, "page[number]": n})["data"]
    return total, rows


def _windowed(api, day: str, lo: datetime, hi: datetime, depth: int = 0) -> list[dict]:
    total, rows = _list(api, day, (lo, hi))
    if total <= MAX_PER_QUERY:
        if len(rows) != total:
            raise FillError(f"{day}, lastModified {lo:{STAMP}} to {hi:{STAMP}}: listed {len(rows)} of {total}")
        return rows
    if hi - lo < timedelta(seconds=2) or depth > 40:
        raise FillError(f"{day}: {total:,} comments last modified {lo:{STAMP}} to {hi:{STAMP}}, too many to list")
    mid = lo + (hi - lo) / 2
    mid = mid.replace(microsecond=0)
    return _windowed(api, day, lo, mid, depth + 1) + _windowed(api, day, mid + timedelta(seconds=1), hi, depth + 1)


def comments_on(api, day: str, expected: int) -> list[tuple[str, str]]:
    """Every comment posted on `day` as (comment id, agency), checked against `expected` (the API's day total)."""
    total, rows = _list(api, day, None)
    if total != expected:
        raise FillError(f"{day}: the API's total moved from {expected:,} to {total:,} while listing")
    if total > MAX_PER_QUERY:
        d = date.fromisoformat(day)
        edges = [datetime(2000, 1, 1), datetime.combine(d, datetime.min.time()),
                 datetime.combine(d + timedelta(days=2), datetime.min.time()), datetime(2100, 1, 1)]
        rows = []
        for a, b in zip(edges, edges[1:]):
            rows += _windowed(api, day, a, b - timedelta(seconds=1))
    ids = [r["id"] for r in rows]
    if len(ids) != expected or len(set(ids)) != expected:
        raise FillError(f"{day}: listed {len(ids):,} comments ({len(set(ids)):,} distinct); the API's total is {expected:,}")
    bad = [r["id"] for r in rows if (r["attributes"].get("postedDate") or "")[:10] > day
           or (r["attributes"].get("postedDate") or "")[:10] < (date.fromisoformat(day) - timedelta(days=1)).isoformat()]
    if bad:
        raise FillError(f"{day}: {len(bad)} listed comments have another posted date, e.g. {bad[0]}")
    return [(r["id"], r["attributes"].get("agencyId") or "") for r in rows]


def is_short(mirror: int, total: int) -> bool:
    """True when the mirror has fewer posts for a day than the API, by more than the tolerance."""
    return total - mirror > max(TOLERANCE_MIN, TOLERANCE_SHARE * total)


def fill_days(days: dict[str, int], api) -> tuple[dict[str, int], list[tuple[str, str, str]], dict[str, int]]:
    """Asks the API for each day's total. A day the mirror has 0 posts for, or is short on beyond the tolerance, is
    listed whole: returns ({day: API total}, rows (posted day, docket id, agency), {every day: API total}). The caller
    drops the mirror's own rows for a day that has any. Raises FillError."""
    filled, rows, totals = {}, [], {}
    for d, n in sorted(days.items()):
        total = totals[d] = api.day_total(d)
        if not total or not (n == 0 or is_short(n, total)):
            continue   # quiet (0 in both), or the mirror has the day
        got = comments_on(api, d, total)
        rows += [(d, docket_of(cid), agency) for cid, agency in got]
        filled[d] = total
    return filled, rows, totals


def docket_details(api, docket_id: str) -> dict:
    """Title, type, abstract and latest comment-period end date from the API, for a docket the mirror's dockets and
    documents tables don't have. Raises FillError."""
    a = api.docket(docket_id)
    ends = [(x.get("commentEndDate") or "")[:10] for x in api.documents(docket_id)]
    ends = [e for e in ends if "2000" <= e[:4] <= "2100"]
    return {"title": a.get("title") or "", "type": a.get("docketType") or "",
            "abstract": " ".join((a.get("dkAbstract") or "").split()), "closes": max(ends) if ends else None}
