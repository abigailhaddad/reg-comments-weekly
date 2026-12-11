# reg-comments-weekly

A weekly look at which regulations.gov dockets are drawing public comments: the busiest ones, new ones, sudden jumps, and comment periods about to close. Unofficial; not affiliated with regulations.gov.

## Links

- Website and RSS feed: [reg-comments-weekly.abigailhaddad.com](https://reg-comments-weekly.abigailhaddad.com)
- How this is made: [reg-comments-weekly.abigailhaddad.com/about](https://reg-comments-weekly.abigailhaddad.com/about)
- Sign up (Federal Data Stories, topic "Regulations.gov weekly"): [data-stories.abigailhaddad.com](https://data-stories.abigailhaddad.com/#subscribe)
- Data source: [reg-comments-mirror](https://github.com/abigailhaddad/reg-comments-mirror), a mirror of regulations.gov's comment data, kept up to date from the regulations.gov API

## How it works

- Weekly run: [run.py](src/run.py), scheduled by [weekly.yml](.github/workflows/weekly.yml), which commits [digests/](digests) and opens the digest as a GitHub issue
- Counts: [collect.py](src/collect.py); every day is compared with regulations.gov's own total, and a day the mirror is missing or is short on is counted from the API ([fill.py](src/fill.py), needs `REGULATIONS_GOV_API_KEY`; the run holds if the API can't be asked or the day can't be filled; `digests/data/<week>.meta.json` lists the days corrected); digest rules: [report.py](src/report.py)
- Rules, prompts and model settings, and every word of the digest, website and feed (`text:`): [config/reg-comments-weekly.yaml](config/reg-comments-weekly.yaml)
- Claude text, checked in code: [opening.py](src/opening.py) (opening paragraph), [sample.py](src/sample.py) (sampled comment summaries; each summary sentence links the sampled comments it draws on, and a second model confirms each link or it is dropped), [subject.py](src/subject.py) (email subject). The sample instructions not to quote or name commenters are not enforced by code, so skim a digest before publishing it.
- Held sends: if any of those model calls fails after its retries (the subject's included), a samples or opening file is missing, or `ANTHROPIC_API_KEY` is missing, the email is saved as a draft and not sent, and the run fails. One sampled docket whose mirror read failed does not hold: it goes out as a plain line and is logged, and the send holds only if more than half the sampled dockets fail that way ([calls.py](src/calls.py), [newsletter.py](src/newsletter.py)). The Friday retry rebuilds that week's digest unless its email has gone out. An opening that fails the code checks is left out; that does not hold the email.
- Mirror vs. regulations.gov API check: [scripts/validate_against_api.py](scripts/validate_against_api.py), results in [proof/](proof)
- Website: [build_site.py](src/build_site.py), deployed by [site.yml](.github/workflows/site.yml)

## Running locally

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python src/run.py --help
.venv/bin/pip install pytest && .venv/bin/python -m pytest tests
```

## License

MIT (see [LICENSE](LICENSE)).
