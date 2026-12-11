# Filling a missing day: is a comment's docket its id minus the last segment?

Checked 2026-12-01 against the mirror the digest was reading as of that day and regulations.gov's v4 comments API. src/fill.py
counts a day the mirror never loaded from the API's comment list, which has no docket id; it takes the docket from the
comment id (`FS-2026-0199-0803` -> `FS-2026-0199`; `ED-2025-OPE-0016-DRAFT-7212` -> `ED-2025-OPE-0016`).

## Days both have, comment by comment

Every comment the API lists as posted that day (paged in full by fill.comments_on), joined to the mirror on comment id.

| Day | API | Mirror | In both | Docket from id = mirror's docket | Agency = mirror's | Per-docket counts identical |
|---|---:|---:|---:|---:|---:|---|
| 2026-11-28 (Sat) | 49 | 49 | 49 | 49 of 49 | 49 of 49 | 1 of 1 dockets |
| 2026-11-27 (Fri) | 15,707 | 15,701 | 15,701 | 15,701 of 15,701 | 15,701 of 15,701 | 57 of 61 dockets |

The 4 Nov 27 dockets that differ are the 6 comments the API has and the mirror doesn't: VA-2026-VBA-0397 (0 vs 2),
VA-2026-VBA-0430 (0 vs 2), VA-2026-VBA-0463 (0 vs 1), FMCSA-2026-3268 (740 vs 741). The mirror has no comment the API
lacks. Nov 27 needed the lastModifiedDate split (over 10,000 comments in one query): 15,707 listed, 15,707 distinct.

Id shapes on Nov 27 (letters A, digit runs 9): `A-9-9-9` 12,731; `A-A-9-9-9` 2,419; `A-A-A-9-9-9` 429; `A-9-A-9-9` 128.

## The whole mirror

The same rule applied to every comment in the mirror's comments.parquet with a posted date from 2008 through 2026:
26,229,191 comments, 3 where the rule doesn't give the mirror's docket id:

- CFTC-2026-0595-0003 and CFTC-2026-0595-0005: the mirror has no docket id for them; the API returned no docket for
  CFTC-2026-0595-0005 either.
- CMS-2026-1321-0106: the mirror and the API (`/v4/comments/CMS-2026-1321-0106`, docketId) both file it under
  CMS-2026-1024. The rule would count it under CMS-2026-1321.

Before 2008 (and on junk dates) ids use older formats: 149,005 more comments where the rule fails. Filling only ever
applies to a day of the week being counted.

## The day that was filled: Sun Nov 29, 2026

The mirror had 0 posts; the API listed 62. By the id rule: FS-2026-0199 55, ICEB-2026-0100 2, FTC-2026-1552 2,
HUD-2021-0005 1, ICEB-2026-0166 1, HUD-2026-1750 1. By agency that is FS 55, ICEB 3, FTC 2, HUD 2, the same as the
API's own agency aggregation for the day.

## The week of Nov 23-29, 2026, built with the fill (run.py --today 2026-12-01)

| Day | Mirror | Filled | Digest | API (2026-12-01) | Digest minus API |
|---|---:|---:|---:|---:|---:|
| Mon Nov 23 | 13,050 | | 13,050 | 13,133 | -83 |
| Tue Nov 24 | 6,796 | | 6,796 | 6,873 | -77 |
| Wed Nov 25 | 14,324 | | 14,324 | 14,499 | -175 |
| Thu Nov 26 | 23 | | 23 | 23 | 0 |
| Fri Nov 27 | 15,701 | | 15,701 | 15,707 | -6 |
| Sat Nov 28 | 49 | | 49 | 49 | 0 |
| Sun Nov 29 | 0 | 62 | 62 | 62 | 0 |
| Week | 49,943 | 62 | 50,005 | 50,346 | -341 |

The API's week total (one query, postedDate Nov 23 to Nov 29) is 50,346, the sum of its day totals. The 341 short are
on days the mirror has posts for, which the fill doesn't touch (the mirror routinely runs slightly below the API).
Dockets with Nov 29 comments, digest vs API for the week: FS-2026-0199 426 vs 426, FTC-2026-1552 35 vs 35,
ICEB-2026-0100 6 vs 6, HUD-2026-1750 6 vs 6.
