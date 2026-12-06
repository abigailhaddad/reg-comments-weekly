import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
import collect  # noqa: E402
import newsletter  # noqa: E402


class AgreeingApi:
    """regulations.gov as a mirror that agrees with it on every day: day_total is the mirror's own count. A test that
    builds a week from a local mirror without passing an `api` gets this one, so it never needs a key or the network
    (collect.collect compares every day with the API)."""

    def __init__(self, src):
        self.src, self.requests = src, 0

    def day_total(self, day):
        import duckdb
        self.requests += 1
        return duckdb.connect().sql(f"""SELECT count(*) FROM read_parquet('{self.src}/comments.parquet')
            WHERE substr(posted_date, 1, 10) = '{day}'""").fetchall()[0][0]


@pytest.fixture(autouse=True)
def api_agrees_with_the_mirror(monkeypatch):
    real = collect.collect

    def collect_with_api(today, src=collect.SOURCE, api=None, **kw):
        return real(today, src, api=api or AgreeingApi(src), **kw)
    monkeypatch.setattr(collect, "collect", collect_with_api)


@pytest.fixture(autouse=True)
def held_markers_off_the_repo(monkeypatch, tmp_path):
    """A test that runs newsletter.main on a digest in this repo (digests/, tests/fixtures/) must not write a held
    marker into the repo, which the site would then obey: those markers go to tmp_path."""
    real = newsletter.held_marker

    def marker(md_path):
        p = Path(md_path).resolve()
        return tmp_path / "held" / f"{p.stem}.txt" if p.is_relative_to(ROOT) else real(md_path)
    monkeypatch.setattr(newsletter, "held_marker", marker)
