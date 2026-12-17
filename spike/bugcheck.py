# /// script
# requires-python = ">=3.14"
# dependencies = ["pytest>=8"]
# ///
"""For a task with bugs.py: the solution passes all tests, and each bug alone is caught,
by the visible tests iff its label says "visible". Usage: uv run spike/bugcheck.py spike/tasks/TASK"""

import importlib.util
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

tdir = Path(sys.argv[1]).resolve()
spec = importlib.util.spec_from_file_location("bugs", tdir / "bugs.py")
bugs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bugs)
PKG = bugs.PKG if hasattr(bugs, "PKG") else tdir.name


def run(ws: Path, targets: list[str]) -> tuple[bool, str]:
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *targets],
                       cwd=ws, capture_output=True, text=True, timeout=120)
    return p.returncode == 0, p.stdout[-1500:]


def workspace(tmp: Path, bug: str | None) -> Path:
    ws = tmp / (bug or "solution")
    shutil.copytree(tdir / "repo", ws, ignore=shutil.ignore_patterns("__pycache__", PKG))
    shutil.copytree(tdir / "solution" / PKG, ws / PKG, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(tdir / "hidden", ws / "tests_hidden")
    if bug:
        fname, old, new, _ = bugs.BUGS[bug]
        f = ws / PKG / fname
        text = f.read_text()
        assert text.count(old) == 1, f"{bug}: anchor not unique"
        f.write_text(text.replace(old, new))
    return ws


ok = True
with tempfile.TemporaryDirectory() as t:
    tmp = Path(t)
    good, out = run(workspace(tmp, None), ["tests", "tests_hidden"])
    print(f"solution passes all tests: {good}")
    if not good:
        print(out)
        ok = False
    for bug, (_, _, _, label) in bugs.BUGS.items():
        ws = workspace(tmp, bug)
        vis_pass, _ = run(ws, ["tests"])
        all_pass, _ = run(ws, ["tests", "tests_hidden"])
        want_visible = label.startswith("visible")
        good = (not all_pass) and (vis_pass != want_visible)
        ok &= good
        print(f"{bug:5} caught={not all_pass!s:5} by_visible={not vis_pass!s:5} {'' if good else 'PROBLEM'}  {label}")
sys.exit(0 if ok else 1)
