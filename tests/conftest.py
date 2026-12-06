import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
import newsletter  # noqa: E402


@pytest.fixture(autouse=True)
def held_markers_off_the_repo(monkeypatch, tmp_path):
    """A test that runs newsletter.main on a digest in this repo (digests/, tests/fixtures/) must not write a held
    marker into the repo, which the site would then obey: those markers go to tmp_path."""
    real = newsletter.held_marker

    def marker(md_path):
        p = Path(md_path).resolve()
        return tmp_path / "held" / f"{p.stem}.txt" if p.is_relative_to(ROOT) else real(md_path)
    monkeypatch.setattr(newsletter, "held_marker", marker)
