import ast
import subprocess
import sys
from pathlib import Path

from specmon.device.tap_stream import SIBLINGS, build_bundle

TAP_DIR = Path(__file__).resolve().parents[1] / "specmon" / "tap"
STANDALONE = ("ws_tap", *SIBLINGS)


def imported_modules(path: Path) -> set:
    mods = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            mods |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "relative import in standalone tap"
            mods.add((node.module or "").split(".")[0])
    return mods


def test_tap_modules_import_only_stdlib_or_siblings():
    for name in STANDALONE:
        mods = imported_modules(TAP_DIR / (name + ".py"))
        assert mods, name
        extra = mods - set(sys.stdlib_module_names) - set(SIBLINGS)
        assert not extra, (name, extra)
    for name in SIBLINGS:
        assert "ws_tap" not in imported_modules(TAP_DIR / (name + ".py"))


def test_stdin_bundle_runs_standalone():
    proc = subprocess.run([sys.executable, "-", "--help"], input=build_bundle(), capture_output=True, timeout=20)
    assert proc.returncode == 0 and b"--duration-s" in proc.stdout, proc.stderr


def test_bundle_imports_siblings_in_isolated_stdlib_only_process(tmp_path):
    """Regression: `No module named 'wsdeflate'` when the stdin script ran without sibling files.
    Isolated mode (-I) and an empty cwd leave only the stdlib and the bundle itself."""
    proc = subprocess.run([sys.executable, "-I", "-B", "-", "--help"], input=build_bundle(), capture_output=True,
                          timeout=20, cwd=tmp_path)
    assert proc.returncode == 0 and b"--duration-s" in proc.stdout, proc.stderr
    assert b"No module named" not in proc.stderr
