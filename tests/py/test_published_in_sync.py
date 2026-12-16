"""Repository-level published-runs sync check.

Pins that the real repository state stays in sync with what
``render_charts.main(["--check"])`` accepts: the published run list
(``benchmarks/published-runs.txt``), the README benchmark blocks, and
(when runs are published) the SVG charts must agree, and check mode
must emit no errors. Read-only: check mode
writes nothing, and these tests only read real repo files.
"""

import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
BENCHMARKS_DIR = REPO_ROOT / "benchmarks"
if str(BENCHMARKS_DIR) not in sys.path:
    sys.path.insert(0, str(BENCHMARKS_DIR))

import bench_common  # noqa: E402
import bench_publish  # noqa: E402
import render_charts  # noqa: E402

class TestPublishedInSync(unittest.TestCase):
    """Read-only repository sync checks against render_charts --check."""

    def test_published_runs_in_sync(self):
        """Published run list and rendered charts agree (check mode exits OK)."""
        run_ids, _ = bench_publish.read_published_runs(
            REPO_ROOT / "benchmarks" / "published-runs.txt"
        )
        # Skip when no runs published yet (missing or comment-only file).
        if not run_ids:
            self.skipTest(
                "no published benchmark runs in benchmarks/published-runs.txt yet"
            )
        # Capture both streams so failures can show the checker's report.
        out = StringIO()
        err = StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = render_charts.main(["--check"], repo_root=REPO_ROOT)
        self.assertEqual(
            (code, err.getvalue()),
            (bench_common.EXIT_OK, ""),
            f"stdout:\n{out.getvalue()}\nstderr:\n{err.getvalue()}",
        )

    def test_repo_readme_passes_render_check_in_current_state(self):
        """Real repository satisfies render_charts --check in its current state: prints 0, exit 0."""
        out = StringIO()
        err = StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = render_charts.main(["--check"], repo_root=REPO_ROOT)
        self.assertEqual(code, bench_common.EXIT_OK)
        self.assertEqual(out.getvalue().strip(), "0")
        self.assertEqual(err.getvalue(), "")

if __name__ == "__main__":
    unittest.main()