import sys
from pathlib import Path

# ws_tap.py imports its sibling modules by bare name (it runs standalone on the box), so tests need that dir too.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "specmon" / "tap"))


import pytest  # noqa: E402

_ROOT = Path(__file__).resolve().parents[1]


def _listing(name: str) -> list[str]:
    path = _ROOT / name
    return sorted(p.name for p in path.iterdir()) if path.is_dir() else []


@pytest.fixture(scope="session", autouse=True)
def _real_dirs_untouched():
    """Fail the session if any test wrote into the project's real saves/ or out/ (tests must use tmp_path)."""
    before = {n: _listing(n) for n in ("saves", "out")}
    yield
    after = {n: _listing(n) for n in ("saves", "out")}
    assert before == after, "tests polluted real dirs: %s" % {
        n: sorted(set(after[n]) ^ set(before[n])) for n in before if before[n] != after[n]}
