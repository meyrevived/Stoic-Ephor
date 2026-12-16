"""Unit and CLI integration tests for chart, table, and README rendering.

Covers bench_summary, bench_publish, bench_readme, bench_table,
bench_svg, and render_charts (write mode and --check). Fixtures are
hand-built and written into temp directories; the real repo README.md,
published-runs.txt, and benchmarks/assets/ are never touched.
"""

import json
import re
import shutil
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

# Insert the benchmarks directory before importing its modules (no package).
REPO_ROOT = Path(__file__).resolve().parents[2]
BENCHMARKS_DIR = REPO_ROOT / "benchmarks"
if str(BENCHMARKS_DIR) not in sys.path:
    sys.path.insert(0, str(BENCHMARKS_DIR))

import bench_common  # noqa: E402
import bench_publish  # noqa: E402
import bench_readme  # noqa: E402
import bench_summary  # noqa: E402
import bench_svg  # noqa: E402
import bench_table  # noqa: E402
import render_charts  # noqa: E402

def make_metrics(pairs_used=10, excluded=None, pooled_token=0.4, pooled_char=0.38,
                 mean_token=0.4, cycles=None, cycle_min=0.4, cycle_max=0.4,
                 cycle_pstdev=0.0, reasoning_share=0.1, divergence=2.0,
                 suspect=False, vs_terse=None, vs_terse_excluded=None) -> dict:
    """Build the exact 11-key metrics dict build_summary_block produces."""
    return {
        "pairs_used": pairs_used,
        "excluded": excluded if excluded is not None else {
            "error": 0, "truncated": 0, "missing_pair": 0, "zero_baseline": 0,
        },
        "pooled_token_savings": pooled_token,
        "pooled_char_savings": pooled_char,
        "mean_token_savings": mean_token,
        "per_cycle_token_savings": {
            "cycles": cycles if cycles is not None else [1],
            "min": cycle_min,
            "max": cycle_max,
            "pstdev": cycle_pstdev,
        },
        "reasoning_share_of_completion": reasoning_share,
        "token_char_divergence_pp": divergence,
        "suspect_usage": suspect,
        "savings_vs_terse": vs_terse,
        "vs_terse_excluded": vs_terse_excluded if vs_terse_excluded is not None else {
            "error": 0, "truncated": 0, "missing_pair": 0, "zero_baseline": 0,
        },
    }

def make_summary(run_id="run-1", git_sha="abc1234", summary_block=None,
                 schema_version="ephor-bench-summary/1", cycles=1,
                 date="20261215") -> dict:
    """Build the exact 10-key ephor-bench-summary/1 document."""
    if summary_block is None:
        summary_block = {"m1": {"ephor": make_metrics()}}
    # pairs_total is the sum of pairs_used across every model/arm entry.
    pairs_total = sum(
        metrics["pairs_used"]
        for arms in summary_block.values()
        for metrics in arms.values()
    )
    return {
        "schema_version": schema_version,
        "run_id": run_id,
        "git_sha": git_sha,
        "arm_hashes": {},
        "models": sorted(summary_block),
        "cycles": cycles,
        "date": date,
        "summary": summary_block,
        "warnings": {key: 0 for key in bench_common.WARNING_KEYS},
        "pairs_total": pairs_total,
    }

MINIMAL_README_LF: bytes = (
    "# Title\n\nPrefix text outside markers.\n\n"
    "<!-- BENCHMARK-TABLE-START -->\nNo benchmark has been published yet.\n<!-- BENCHMARK-TABLE-END -->\n\n"
    "Middle text between markers.\n\n"
    "<!-- BENCHMARK-CHART-START -->\nNo benchmark has been published yet.\n<!-- BENCHMARK-CHART-END -->\n\n"
    "Suffix text outside markers.\n"
).encode("utf-8")

def write_temp_repo(tmp: Path, readme_bytes: bytes, published_text,
                    summaries: dict) -> Path:
    """Write a throwaway repo layout: README.md, optional publish list, summaries."""
    (tmp / "README.md").write_bytes(readme_bytes)
    if published_text is not None:
        runs_path = tmp / "benchmarks" / "published-runs.txt"
        runs_path.parent.mkdir(parents=True, exist_ok=True)
        runs_path.write_text(published_text, encoding="utf-8")
    for run_id, doc in summaries.items():
        run_dir = tmp / "benchmarks" / "results" / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "summary.json").write_bytes(bench_summary.dump_summary_bytes(doc))
    return tmp

class TestRenderCharts(unittest.TestCase):
    """Unit and CLI integration tests for summary loading, table/SVG rendering, README splicing, publish gate, and --check."""

    def test_load_summary_errors_on_missing_corrupt_and_schema_mismatch(self):
        """load_summary raises BenchError naming the run for every failure mode."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            results = tmp / "results"

            # (a) missing summary.json
            (results / "run-missing").mkdir(parents=True)
            # (b) corrupt JSON
            bad = results / "run-bad-json"
            bad.mkdir(parents=True)
            (bad / "summary.json").write_bytes(b"{bad")
            # (c) valid JSON that is not an object
            lst = results / "run-list"
            lst.mkdir(parents=True)
            (lst / "summary.json").write_bytes(b"[1]")
            # (d) schema_version under a future contract
            v2 = results / "run-v2"
            v2.mkdir(parents=True)
            doc = make_summary(run_id="run-v2", schema_version="ephor-bench-summary/2")
            (v2 / "summary.json").write_bytes(bench_summary.dump_summary_bytes(doc))
            # (e) schema_version key absent entirely
            no_ver = results / "run-no-ver"
            no_ver.mkdir(parents=True)
            doc = make_summary(run_id="run-no-ver")
            del doc["schema_version"]
            (no_ver / "summary.json").write_bytes(bench_summary.dump_summary_bytes(doc))

            for sub, expect in [
                ("run-missing", None),
                ("run-bad-json", None),
                ("run-list", None),
                ("run-v2", ("ephor-bench-summary/2", "ephor-bench-summary/1")),
                ("run-no-ver", ("None", "ephor-bench-summary/1")),
            ]:
                with self.subTest(run_id=sub):
                    with self.assertRaises(bench_common.BenchError) as ctx:
                        bench_summary.load_summary(tmp, sub)
                    self.assertIn(sub, str(ctx.exception))
                    for needle in (expect or ()):
                        self.assertIn(needle, str(ctx.exception))

    def test_summary_models_and_arms_strictly_sorted_pins_review_focus_3(self):
        """Model and arm listings are strictly alphabetical, not discovery order."""
        # Review Focus #3: discovery order interleaves; sorted output must not.
        summary = make_summary(summary_block={
            "m-z": {"spartan": make_metrics(), "ephor": make_metrics()},
            "m-a": {"leonidas": make_metrics(), "counsel": make_metrics()},
        })
        self.assertEqual(bench_summary.summary_models(summary), ["m-a", "m-z"])
        self.assertEqual(bench_summary.summary_arms(summary),
                         ["counsel", "ephor", "leonidas", "spartan"])

    def test_read_published_runs_missing_and_comment_only_return_empty(self):
        """A missing publish list and a comment-only list both yield ([], None)."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            # (a) nonexistent file
            self.assertEqual(
                bench_publish.read_published_runs(tmp / "published-runs.txt"),
                ([], None),
            )
            # (b) comments and blanks only — no run ids listed
            comments = tmp / "comments.txt"
            comments.write_text("# comment\n\n   # indented\n\n", encoding="utf-8")
            self.assertEqual(
                bench_publish.read_published_runs(comments),
                ([], None),
            )

    def test_read_published_runs_inline_comments_duplicates_and_non_utf8(self):
        """Inline comments are stripped; dupes keep first appearance; latest is last line."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            # Review Focus #5: inline comments, a commented-out line, a duplicate
            # that re-promotes an earlier run back to "latest".
            runs = tmp / "runs.txt"
            runs.write_text(
                "run-b  # first good run\nrun-a\n# ignored\nrun-b  # promoted back to latest\n",
                encoding="utf-8",
            )
            self.assertEqual(
                bench_publish.read_published_runs(runs),
                (["run-b", "run-a"], "run-b"),
            )
            # Non-UTF-8 bytes are a hard read error.
            bad = tmp / "bad.txt"
            bad.write_bytes(b"\xff\xfe\n")
            with self.assertRaises(bench_common.BenchError):
                bench_publish.read_published_runs(bad)

    def test_load_published_summaries_preserves_order_and_propagates_missing_error(self):
        """Loaded summaries keep publish-list order; missing runs raise BenchError."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            write_temp_repo(
                tmp,
                readme_bytes=MINIMAL_README_LF,
                published_text=None,
                summaries={
                    "run-a": make_summary(run_id="run-a"),
                    "run-b": make_summary(run_id="run-b"),
                },
            )
            benchmarks_dir = tmp / "benchmarks"
            # (a) input order is preserved exactly.
            loaded = bench_publish.load_published_summaries(
                benchmarks_dir, ["run-b", "run-a"])
            self.assertEqual([r.run_id for r in loaded], ["run-b", "run-a"])
            # (b) a missing run propagates load_summary's error naming it.
            with self.assertRaises(bench_common.BenchError) as ctx:
                bench_publish.load_published_summaries(
                    benchmarks_dir, ["run-b", "run-missing"])
            self.assertIn("run-missing", str(ctx.exception))

    def test_check_publish_gate_passes_empty_clean_and_sparse_runs(self):
        """The gate returns None for no runs, clean runs, and sparse arms."""
        # (a) empty publish list — nothing to gate.
        self.assertIsNone(bench_publish.check_publish_gate([]))
        # (b) clean runs; m2 omits arm "spartan" entirely (asymmetric arms pass).
        clean = [
            bench_publish.RunSummary(run_id="run-a", summary=make_summary(
                run_id="run-a",
                summary_block={
                    "m1": {"ephor": make_metrics(), "spartan": make_metrics()},
                    "m2": {"ephor": make_metrics()},
                })),
            bench_publish.RunSummary(run_id="run-b", summary=make_summary(
                run_id="run-b",
                summary_block={"m1": {"ephor": make_metrics()}})),
        ]
        self.assertIsNone(bench_publish.check_publish_gate(clean))

    def test_check_publish_gate_rejects_every_bucket_and_lists_all_offenders(self):
        """Any nonzero excluded bucket aborts; the message lists every offender."""
        # (a) each bucket alone trips the gate with all four counts reported.
        for bucket in ("error", "truncated", "missing_pair", "zero_baseline"):
            with self.subTest(bucket=bucket):
                excluded = {"error": 0, "truncated": 0, "missing_pair": 0,
                            "zero_baseline": 0}
                excluded[bucket] = 1
                dirty = [bench_publish.RunSummary(
                    run_id="run-dirty",
                    summary=make_summary(summary_block={
                        "m1": {"ephor": make_metrics(excluded=excluded)}}))]
                with self.assertRaises(bench_common.BenchError) as ctx:
                    bench_publish.check_publish_gate(dirty)
                msg = str(ctx.exception)
                self.assertIn("run-dirty", msg)
                self.assertIn("m1", msg)
                self.assertIn("ephor", msg)
                for key in ("error", "truncated", "missing_pair", "zero_baseline"):
                    self.assertIn(f"{key}={excluded[key]}", msg)

        # (b) multiple offenders in an older run are all listed even when the latest run is clean.
        truncated = {"error": 0, "truncated": 2, "missing_pair": 0, "zero_baseline": 0}
        zero_base = {"error": 0, "truncated": 0, "missing_pair": 0, "zero_baseline": 1}
        runs = [
            bench_publish.RunSummary(run_id="run-old", summary=make_summary(summary_block={
                "m1": {"counsel": make_metrics(excluded=truncated)},
                "m2": {"ephor": make_metrics(excluded=zero_base)},
            })),
            bench_publish.RunSummary(run_id="run-new", summary=make_summary()),
        ]
        with self.assertRaises(bench_common.BenchError) as ctx:
            bench_publish.check_publish_gate(runs)
        msg = str(ctx.exception)
        # Both run-old offenders appear with their counts.
        self.assertRegex(
            msg, re.compile(
                r"run 'run-old' model 'm1' arm 'counsel'.*truncated=2", re.DOTALL))
        self.assertRegex(
            msg, re.compile(
                r"run 'run-old' model 'm2' arm 'ephor'.*zero_baseline=1", re.DOTALL))

    def test_detect_newline_lf_crlf_mixed_and_empty(self):
        """Dominant newline style wins; ties and empty text fall back to LF."""
        self.assertEqual(bench_readme.detect_newline("a\nb\n"), "\n")
        self.assertEqual(bench_readme.detect_newline("a\r\nb\r\n"), "\r\n")
        # 3 CRLF vs 1 LF -> CRLF.
        self.assertEqual(bench_readme.detect_newline("a\r\nb\r\nc\r\nd\n"), "\r\n")
        # 3 LF vs 1 CRLF -> LF.
        self.assertEqual(bench_readme.detect_newline("a\nb\nc\nd\r\n"), "\n")
        self.assertEqual(bench_readme.detect_newline(""), "\n")
        # 1 CRLF vs 1 LF tie -> LF.
        self.assertEqual(bench_readme.detect_newline("a\r\nb\n"), "\n")

    def test_block_span_raises_bench_error_on_missing_or_reversed_markers(self):
        """Missing start, missing end, and reversed pairs all raise BenchError."""
        cases = [
            # (a) no markers at all
            "plain text",
            # (b) start without end
            bench_readme.TABLE_START + "\nno end",
            # (c) end before start (reversed) and no second end
            bench_readme.TABLE_END + "\n" + bench_readme.TABLE_START + "\nno second end",
        ]
        for text in cases:
            with self.subTest(text=text[:40]):
                with self.assertRaises(bench_common.BenchError) as ctx:
                    bench_readme.block_span(
                        text, bench_readme.TABLE_START, bench_readme.TABLE_END)
                msg = str(ctx.exception)
                # The error names the missing marker and tells the maintainer
                # to add the marker pair.
                self.assertIn("add the marker pair", msg)
                self.assertIn("README.md", msg)
                self.assertTrue(
                    bench_readme.TABLE_START in msg or bench_readme.TABLE_END in msg)

    def test_extract_replace_and_diff_block_preserve_outside_bytes_and_eol(self):
        """Extract normalises to LF; replace preserves outside bytes; diff is unified."""
        readme = ("head\r\n" + bench_readme.TABLE_START + "\r\n  indented\r\nline2\r\n"
                  + bench_readme.TABLE_END + "\ntail-lf\n")
        # (a) extraction keeps leading spaces and normalises CRLF to LF.
        self.assertEqual(
            bench_readme.extract_block(
                readme, bench_readme.TABLE_START, bench_readme.TABLE_END),
            "  indented\nline2",
        )
        # (b) replacement splices only between the markers: outside bytes
        # (including the CRLF head and LF tail) stay byte-identical.
        self.assertEqual(
            bench_readme.replace_block(
                readme, bench_readme.TABLE_START, bench_readme.TABLE_END,
                "new1\nnew2", "\r\n"),
            "head\r\n" + bench_readme.TABLE_START + "\r\nnew1\r\nnew2\r\n"
            + bench_readme.TABLE_END + "\ntail-lf\n",
        )
        # (c) identical bodies produce an empty diff.
        self.assertEqual(
            bench_readme.unified_block_diff("BENCHMARK-TABLE", "a\nb", "a\nb"), [])
        # (d) changed bodies produce a unified diff with on-disk vs generated
        # file headers and the changed lines.
        diff = bench_readme.unified_block_diff("BENCHMARK-TABLE", "a\nold", "a\nnew")
        self.assertIn("--- BENCHMARK-TABLE (README.md on disk)", diff)
        self.assertIn("+++ BENCHMARK-TABLE (generated)", diff)
        self.assertIn("-old", diff)
        self.assertIn("+new", diff)

    def test_table_cell_formatters_pct_spread_and_suspect_model(self):
        """Cell formatters: percent, cycle spread, and the suspect-model star."""
        # fmt_pct: one-decimal percent; None renders as "n/a", negatives keep sign.
        self.assertEqual(bench_table.fmt_pct(0.4234), "42.3%")
        self.assertEqual(bench_table.fmt_pct(-0.12), "-12.0%")
        self.assertEqual(bench_table.fmt_pct(None), "n/a")
        # fmt_spread: empty cycles -> "n/a"; one cycle -> "n=1"; else en-dash range.
        self.assertEqual(
            bench_table.fmt_spread({"cycles": [], "min": None, "max": None, "pstdev": None}),
            "n/a",
        )
        self.assertEqual(
            bench_table.fmt_spread({"cycles": [1], "min": 0.4, "max": 0.4, "pstdev": 0.0}),
            "n=1",
        )
        self.assertEqual(
            bench_table.fmt_spread({"cycles": [1, 2], "min": 0.101, "max": 0.142, "pstdev": 0.0205}),
            "10.1\u201314.2%",
        )
        # fmt_model: suspect flag appends the footnote star to the model name.
        self.assertEqual(bench_table.fmt_model("m1", True), "m1*")
        self.assertEqual(bench_table.fmt_model("m1", False), "m1")

    def test_build_table_block_empty_single_and_multi_run_exact_strings(self):
        """build_table_block: placeholder when empty; exact single-run string; multi-run Run column."""
        # (a) No published runs: the placeholder text, nothing else.
        self.assertEqual(bench_table.build_table_block([]), "No benchmark has been published yet.")

        # (b) Single run: no Run column; suspect star lands on the MODEL cell;
        # zero-pairs arm renders "n/a" everywhere except the raw counts.
        run_single = bench_publish.RunSummary("run-1", make_summary(
            run_id="run-1", git_sha=None,
            summary_block={
                "m-ok": {"ephor": make_metrics(
                    pooled_token=0.4, pooled_char=0.38, cycles=[1],
                    vs_terse=0.15, suspect=True)},
                "m-zero": {"ephor": make_metrics(
                    pairs_used=0, pooled_token=None, pooled_char=None,
                    cycles=[], vs_terse=None)},
            },
        ))
        expected_single = "\n".join([
            "| Model | Arm | Token savings | Char savings | Cycle spread | vs terse | Pairs | Excluded |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
            "| m-ok* | ephor | 40.0% | 38.0% | n=1 | 15.0% | 10 | 0 |",
            "| m-zero | ephor | n/a | n/a | n/a | n/a | 0 | 0 |",
            "",
            "- Savings are the share of output tokens removed by the arm versus the vanilla arm, "
            "pooled over all usable samples; comparable only within a model, never across models. "
            "Reasoning tokens are excluded. `Char savings` is the same figure measured in characters "
            "(tokenizer-independent).",
            "- Columns: Token savings = pooled visible-token reduction; Char savings = pooled "
            "visible-character reduction; Cycle spread = min-max pooled token savings across cycles "
            "(`n=1` when a single cycle ran); vs terse = token savings against the `terse` arm "
            "(`n/a` when absent); Pairs = usable vanilla/arm sample pairs; Excluded = samples dropped "
            "for not being usable (`error`, `truncated`, `missing_pair`, `zero_baseline`).",
            "- `*` after a model name means token and character savings disagree by more than 10 percentage "
            "points for that row, so the token counts for that model are not trusted.",
            "- Samples excluded from savings: none.",
            "- Published runs: run-1 (git_sha unknown).",
        ])
        self.assertEqual(bench_table.build_table_block([run_single]), expected_single)

        # (c) Two runs: Run column appears, run-b rows precede run-a rows,
        # arms sort leonidas before spartan, excluded buckets total into one cell.
        clean = make_metrics()
        spartan_err = make_metrics(
            excluded={"error": 1, "truncated": 0, "missing_pair": 0, "zero_baseline": 0})
        run_b = bench_publish.RunSummary("run-b", make_summary(
            run_id="run-b", git_sha="sha-b",
            summary_block={"m1": {"spartan": spartan_err, "leonidas": clean}}))
        run_a = bench_publish.RunSummary("run-a", make_summary(
            run_id="run-a", git_sha="sha-a",
            summary_block={"m1": {"leonidas": make_metrics()}}))
        block = bench_table.build_table_block([run_b, run_a])
        # 9-column header now leads with the Run column.
        self.assertTrue(block.startswith(
            "| Run | Model | Arm | Token savings | Char savings | Cycle spread | vs terse | Pairs | Excluded |\n"
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"))
        # Row order: run-b before run-a; within run-b, leonidas before spartan.
        lines = block.split("\n")
        self.assertEqual(lines[2], "| run-b | m1 | leonidas | 40.0% | 38.0% | n=1 | n/a | 10 | 0 |")
        self.assertEqual(lines[3], "| run-b | m1 | spartan | 40.0% | 38.0% | n=1 | n/a | 10 | 1 |")
        self.assertEqual(lines[4], "| run-a | m1 | leonidas | 40.0% | 38.0% | n=1 | n/a | 10 | 0 |")
        # Footnotes: offender entry with fixed bucket order; shas per run.
        self.assertIn(
            "- Samples excluded from savings: run-b m1/spartan "
            "error=1 truncated=0 missing_pair=0 zero_baseline=0.",
            lines,
        )
        self.assertIn("- Published runs: run-b (git_sha sha-b), run-a (git_sha sha-a).", lines)

    def test_build_chart_block_emits_picture_dark_light_markup(self):
        """build_chart_block: exact <picture> markup with the chart-title alt text."""
        self.assertEqual(
            bench_table.build_chart_block("run-42"),
            '<picture>\n'
            '  <source media="(prefers-color-scheme: dark)" srcset="benchmarks/assets/savings-dark.svg">\n'
            '  <img alt="Pooled visible-output-token savings vs vanilla by model and arm, run run-42" '
            'src="benchmarks/assets/savings-light.svg">\n'
            '</picture>',
        )

    def test_chart_data_rounding_zero_pairs_no_vanilla_and_sorted_order(self):
        """chart_data: sorted axes, rounding to one decimal, None for unusable cells."""
        # git_sha is an int (not a str): must be treated as absent.
        run = bench_publish.RunSummary("run-1", make_summary(
            run_id="run-1", git_sha=12345,
            summary_block={
                "m-z": {"spartan": make_metrics(pairs_used=5, pooled_token=0.0),
                        "leonidas": make_metrics(pairs_used=5, pooled_token=0.4236)},
                "m-a": {"spartan": make_metrics(pairs_used=0, pooled_token=None),
                        "leonidas": make_metrics(pairs_used=0, pooled_token=0.5)},
            },
        ))
        data = bench_svg.chart_data(run)
        # Axes sorted; values rounded to one decimal; zero pairs or missing
        # pooled value -> None even when a number is present.
        self.assertEqual(data.models, ["m-a", "m-z"])
        self.assertEqual(data.arms, ["leonidas", "spartan"])
        self.assertIsNone(data.git_sha)
        self.assertEqual(
            data.values,
            {("m-a", "leonidas"): None, ("m-a", "spartan"): None,
             ("m-z", "leonidas"): 42.4, ("m-z", "spartan"): 0.0},
        )

    def test_svg_geometry_axis_min_x_for_and_layout_height(self):
        """Geometry helpers: axis floor, x mapping, and full layout dimensions."""
        # axis_min_pct: 0.0 without negative values, else floored to a 10% tick.
        self.assertEqual(bench_svg.axis_min_pct([]), 0.0)
        self.assertEqual(bench_svg.axis_min_pct([None]), 0.0)
        self.assertEqual(bench_svg.axis_min_pct([0.0, 42.5]), 0.0)
        self.assertEqual(bench_svg.axis_min_pct([10.0, -3.2]), -10.0)
        self.assertEqual(bench_svg.axis_min_pct([-20.0]), -20.0)
        self.assertEqual(bench_svg.axis_min_pct([-12.5, -45.1]), -50.0)
        # x_for: axis_min maps to MARGIN_LEFT, 100% to MARGIN_LEFT + PLOT_WIDTH.
        self.assertEqual(bench_svg.x_for(0.0, 0.0), 180.0)
        self.assertEqual(bench_svg.x_for(100.0, 0.0), 830.0)
        self.assertEqual(bench_svg.x_for(-20.0, -20.0), 180.0)
        self.assertAlmostEqual(bench_svg.x_for(0.0, -20.0), 288.333333, places=6)
        self.assertEqual(bench_svg.x_for(100.0, -20.0), 830.0)
        # layout_for: 2 models x 2 arms -> group height 40, canvas height 270.
        layout = bench_svg.layout_for(bench_svg.ChartData(
            "r", "s", ["m1", "m2"], ["a1", "a2"],
            {("m1", "a1"): 10.0, ("m1", "a2"): 20.0,
             ("m2", "a1"): 30.0, ("m2", "a2"): 40.0}))
        self.assertEqual(layout.width, 920)
        self.assertEqual(layout.group_height, 40)
        self.assertEqual(layout.height, 270)
        self.assertEqual(layout.axis_min, 0.0)
        # Short arm names keep the 180px floor margin.
        self.assertEqual(layout.margin_left, 180)
        # Long arm names widen the margin so labels and negative-bar value
        # labels have headroom (7px per glyph + gap + 6-char value headroom).
        wide = bench_svg.layout_for(bench_svg.ChartData(
            "r", "s", ["m1"], ["an-extremely-long-arm-name-that-overflows"],
            {("m1", "an-extremely-long-arm-name-that-overflows"): -5.0}))
        self.assertGreater(wide.margin_left, 180)
        self.assertEqual(bench_svg.dynamic_margin_left(["a1"]), 180)
        self.assertEqual(bench_svg.dynamic_margin_left([]), 180)

    def test_render_chart_svg_xml_accessibility_rects_labels_escaping_and_determinism(self):
        """render_chart_svg: deterministic, accessible XML with escaped labels, no time strings."""
        # 2 models x 7 arms = 14 cells; 13 usable values plus one None at
        # ("m2", "a&7"). Model/arm names exercise XML escaping.
        arms = ["a1", "a2", "a3", "a4", "a5", "a6", "a&7"]
        values = {}
        n = 0.0
        for model in ["m<1>", "m2"]:
            for arm in arms:
                if (model, arm) == ("m2", "a&7"):
                    values[(model, arm)] = None
                else:
                    values[(model, arm)] = round(n, 1)
                    n += 3.5
        # Pin one exact value so the rendered label "42.3%" is guaranteed.
        values[("m<1>", "a1")] = 42.3
        data = bench_svg.ChartData("run-1", None, ["m<1>", "m2"], arms, values)

        svg1 = bench_svg.render_chart_svg(data, bench_svg.LIGHT_PALETTE)
        svg2 = bench_svg.render_chart_svg(data, bench_svg.LIGHT_PALETTE)
        # Determinism: identical bytes, LF-only, single trailing newline.
        self.assertEqual(svg1, svg2)
        self.assertNotIn(b"\r\n", svg1)
        self.assertTrue(svg1.endswith(b"\n"))

        ns = "{http://www.w3.org/2000/svg}"
        root = ET.fromstring(svg1)
        # Accessibility: title/desc name the run; desc carries sha provenance.
        title = root.find(f"{ns}title")
        desc = root.find(f"{ns}desc")
        self.assertIn("run-1", title.text)
        self.assertIn("run-1", desc.text)
        self.assertIn("git sha unknown", desc.text)
        # Exactly one <rect> per usable value; None renders no rect.
        self.assertEqual(len(root.findall(f".//{ns}rect")), 13)
        # Labels: the pinned value, the empty-slot marker, and escaped names.
        texts = [elem.text for elem in root.iter() if elem.tag == f"{ns}text"]
        self.assertIn("42.3%", texts)
        self.assertIn("no data", texts)
        self.assertIn("m<1>", texts)
        self.assertIn("a&7", texts)
        # Only the two accessibility ids appear anywhere in the tree.
        ids = {elem.get("id") for elem in root.iter() if elem.get("id") is not None}
        self.assertLessEqual(ids, {"chart-title", "chart-desc"})
        # No timestamps or clock times anywhere in the output.
        decoded = svg1.decode("utf-8")
        self.assertIsNone(re.search(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", decoded))
        self.assertIsNone(re.search(r"\d{2}:\d{2}:\d{2}", decoded))

    def test_render_chart_svg_all_negative_bars_extend_left_unclipped_with_zero_line(self):
        """Negative bars: axis floors to a tick, bars span left of the zero line, labels anchor end."""
        ns = "{http://www.w3.org/2000/svg}"
        neg = bench_svg.ChartData(
            "run-neg", "abc", ["m1"], ["ephor", "spartan"],
            {("m1", "ephor"): -12.5, ("m1", "spartan"): -45.1})
        root = ET.fromstring(bench_svg.render_chart_svg(neg, bench_svg.LIGHT_PALETTE))
        # Exactly one zero line (stroke-width 1.5) at x = 396.67.
        zero_lines = [e for e in root.iter(f"{ns}line")
                      if e.get("stroke-width") == "1.5"]
        self.assertEqual(len(zero_lines), 1)
        self.assertEqual(zero_lines[0].get("x1"), "396.67")
        # Tick labels run the full floored axis, in document order:
        # "-50%" first, "100%" last.
        ticks = [e.text for e in root.iter(f"{ns}text")
                 if re.fullmatch(r"-?\d+%", e.text or "")]
        self.assertEqual(ticks[0], "-50%")
        self.assertEqual(ticks[-1], "100%")
        # Both bars sit entirely within the plot, ending at the zero line.
        rects = {e.get("x"): e.get("width") for e in root.findall(f".//{ns}rect")}
        self.assertEqual(rects, {"342.50": "54.17", "201.23": "195.43"})
        for x, width in rects.items():
            self.assertGreaterEqual(float(x), 180.0)
            self.assertEqual(round(float(x) + float(width), 1), 396.7)
        # Negative value labels anchor "end" (text sits left of the bar tip).
        for value in ("-12.5%", "-45.1%"):
            labels = [e for e in root.iter(f"{ns}text") if e.text == value]
            self.assertEqual(len(labels), 1)
            self.assertEqual(labels[0].get("text-anchor"), "end")

        # All-positive data: no zero line is drawn.
        pos = bench_svg.ChartData("run-pos", "abc", ["m1"], ["ephor"],
                                  {("m1", "ephor"): 25.0})
        pos_root = ET.fromstring(bench_svg.render_chart_svg(pos, bench_svg.LIGHT_PALETTE))
        self.assertEqual(
            [e for e in pos_root.iter(f"{ns}line") if e.get("stroke-width") == "1.5"], [])

    def test_render_chart_svg_light_and_dark_differ_only_in_palette_values(self):
        """Light and dark SVGs: identical except a consistent light->dark hex mapping."""
        data = bench_svg.ChartData("run-1", "abc", ["m1"], ["a1", "a2", "a3"],
                                   {("m1", "a1"): -10.0, ("m1", "a2"): 40.0,
                                    ("m1", "a3"): None})
        light = bench_svg.render_chart_svg(data, bench_svg.LIGHT_PALETTE)
        dark = bench_svg.render_chart_svg(data, bench_svg.DARK_PALETTE)
        # Palettes share key sets and series length; charts differ only in colour.
        self.assertEqual(set(bench_svg.LIGHT_PALETTE), set(bench_svg.DARK_PALETTE))
        self.assertEqual(len(bench_svg.LIGHT_PALETTE["series"]), len(bench_svg.DARK_PALETTE["series"]))
        self.assertNotEqual(light, dark)

        # Build the light->dark colour map across scalar keys and zipped series.
        mapping = {}
        for key in bench_svg.LIGHT_PALETTE:
            lv, dv = bench_svg.LIGHT_PALETTE[key], bench_svg.DARK_PALETTE[key]
            if isinstance(lv, tuple):
                for lhex, dhex in zip(lv, dv):
                    mapping[lhex] = dhex
            else:
                mapping[lv] = dv
        # Single-pass substitution of every mapped hex must reproduce dark exactly.
        pattern = re.compile("|".join(re.escape(hex) for hex in mapping))
        recoloured = re.sub(pattern, lambda m: mapping[m.group(0)],
                            light.decode("utf-8")).encode("utf-8")
        self.assertEqual(recoloured, dark)

    def test_render_round_trip_single_run_preserves_outside_bytes_and_is_deterministic(self):
        """Write mode round-trips one run; outside bytes survive, SVGs are deterministic, --check is clean."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            # Single published run: m1/ephor at 40.0% token / 38.0% char savings.
            doc = make_summary("run-1", summary_block={
                "m1": {"ephor": make_metrics(pooled_token=0.4, pooled_char=0.38, pairs_used=10)}})
            write_temp_repo(tmp, MINIMAL_README_LF, "run-1\n", {"run-1": doc})

            def run_main(argv):
                # Capture CLI streams; main returns the exit code directly.
                out, err = StringIO(), StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = render_charts.main(argv, repo_root=tmp)
                return code, out.getvalue(), err.getvalue()

            # Pass 1: render, then snapshot every output for determinism comparison.
            code1, _, err1 = run_main([])
            self.assertEqual((code1, err1), (0, ""))
            readme1 = (tmp / "README.md").read_bytes()
            light1 = (tmp / "benchmarks" / "assets" / "savings-light.svg").read_bytes()
            dark1 = (tmp / "benchmarks" / "assets" / "savings-dark.svg").read_bytes()

            # Pass 2 must reproduce pass 1 byte-for-byte; --check is then clean.
            code2, _, err2 = run_main([])
            codec, out_c, err_c = run_main(["--check"])
            self.assertEqual((code2, err2), (0, ""))
            self.assertEqual((codec, out_c, err_c), (0, "0\n", ""))

            # Pass-2 bytes equal pass-1 bytes (determinism).
            readme_bytes = (tmp / "README.md").read_bytes()
            self.assertEqual(readme_bytes, readme1)
            light2 = (tmp / "benchmarks" / "assets" / "savings-light.svg").read_bytes()
            dark2 = (tmp / "benchmarks" / "assets" / "savings-dark.svg").read_bytes()
            self.assertEqual(light2, light1)
            self.assertEqual(dark2, dark1)

            # The rendered README keeps prefix/middle/suffix bytes verbatim.
            ts, te = bench_readme.TABLE_START.encode(), bench_readme.TABLE_END.encode()
            cs, ce = bench_readme.CHART_START.encode(), bench_readme.CHART_END.encode()
            self.assertEqual(readme_bytes[:readme_bytes.index(ts)],
                             MINIMAL_README_LF[:MINIMAL_README_LF.index(ts)])
            middle = readme_bytes[readme_bytes.index(te) + len(te):readme_bytes.index(cs)]
            self.assertEqual(middle, MINIMAL_README_LF[
                MINIMAL_README_LF.index(te) + len(te):MINIMAL_README_LF.index(cs)])
            self.assertEqual(readme_bytes[readme_bytes.index(ce) + len(ce):],
                             MINIMAL_README_LF[MINIMAL_README_LF.index(ce) + len(ce):])

            # Extracted blocks equal hand-derived expected blocks for run-1
            # (m1/ephor, 40.0% token / 38.0% char savings, one cycle, no exclusions).
            text = readme_bytes.decode("utf-8")
            expected_table = "\n".join([
                "| Model | Arm | Token savings | Char savings | Cycle spread | vs terse | Pairs | Excluded |",
                "| --- | --- | --- | --- | --- | --- | --- | --- |",
                "| m1 | ephor | 40.0% | 38.0% | n=1 | n/a | 10 | 0 |",
                "",
                "- Savings are the share of output tokens removed by the arm versus the vanilla arm, "
                "pooled over all usable samples; comparable only within a model, never across models. "
                "Reasoning tokens are excluded. `Char savings` is the same figure measured in characters "
                "(tokenizer-independent).",
                "- Columns: Token savings = pooled visible-token reduction; Char savings = pooled "
                "visible-character reduction; Cycle spread = min-max pooled token savings across cycles "
                "(`n=1` when a single cycle ran); vs terse = token savings against the `terse` arm "
                "(`n/a` when absent); Pairs = usable vanilla/arm sample pairs; Excluded = samples dropped "
                "for not being usable (`error`, `truncated`, `missing_pair`, `zero_baseline`).",
                "- `*` after a model name means token and character savings disagree by more than 10 "
                "percentage points for that row, so the token counts for that model are not trusted.",
                "- Samples excluded from savings: none.",
                "- Published runs: run-1 (git_sha abc1234).",
            ])
            expected_chart = (
                "<picture>\n"
                '  <source media="(prefers-color-scheme: dark)" srcset="benchmarks/assets/savings-dark.svg">\n'
                '  <img alt="Pooled visible-output-token savings vs vanilla by model and arm, run run-1" '
                'src="benchmarks/assets/savings-light.svg">\n'
                "</picture>"
            )
            self.assertEqual(bench_readme.extract_block(
                text, bench_readme.TABLE_START, bench_readme.TABLE_END), expected_table)
            self.assertEqual(bench_readme.extract_block(
                text, bench_readme.CHART_START, bench_readme.CHART_END), expected_chart)

    def test_render_crlf_readme_preserves_crlf_and_svgs_stay_lf(self):
        """A CRLF README stays CRLF after rendering; written SVGs keep LF newlines."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            crlf_readme = MINIMAL_README_LF.replace(b"\n", b"\r\n")
            write_temp_repo(tmp, crlf_readme, "run-1\n", {"run-1": make_summary("run-1")})

            def run_main(argv):
                out, err = StringIO(), StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = render_charts.main(argv, repo_root=tmp)
                return code, out.getvalue(), err.getvalue()

            self.assertEqual(run_main([])[0], 0)
            self.assertEqual(run_main(["--check"])[0], 0)

            # No bare LF may survive: stripping every CRLF leaves no newline at all.
            readme_bytes = (tmp / "README.md").read_bytes()
            self.assertNotIn(b"\n", readme_bytes.replace(b"\r\n", b""))

            # Outside prefix/middle/suffix bytes match the CRLF original verbatim.
            ts, te = bench_readme.TABLE_START.encode(), bench_readme.TABLE_END.encode()
            cs, ce = bench_readme.CHART_START.encode(), bench_readme.CHART_END.encode()
            self.assertEqual(readme_bytes[:readme_bytes.index(ts)],
                             crlf_readme[:crlf_readme.index(ts)])
            middle = readme_bytes[readme_bytes.index(te) + len(te):readme_bytes.index(cs)]
            self.assertEqual(middle, crlf_readme[
                crlf_readme.index(te) + len(te):crlf_readme.index(cs)])
            self.assertEqual(readme_bytes[readme_bytes.index(ce) + len(ce):],
                             crlf_readme[crlf_readme.index(ce) + len(ce):])

            # SVGs are standalone files: always LF, never CRLF.
            for name in ("savings-light.svg", "savings-dark.svg"):
                svg = (tmp / "benchmarks" / "assets" / name).read_bytes()
                self.assertIn(b"\n", svg)
                self.assertNotIn(b"\r\n", svg)

    def test_render_multi_run_adds_run_column_and_charts_only_latest_run(self):
        """Two runs add a Run column; the chart pictures only the latest (last listed) run."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            # Publish list: inline comments stripped; latest is the LAST listed id (run-1).
            write_temp_repo(tmp, MINIMAL_README_LF,
                            "run-1  # first\nrun-2\nrun-1  # latest\n",
                            {"run-1": make_summary("run-1", summary_block={
                                 "m1": {"ephor": make_metrics(pooled_token=0.25)}}),
                             "run-2": make_summary("run-2", summary_block={
                                 "m1": {"ephor": make_metrics(pooled_token=0.60)}})})
            out, err = StringIO(), StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = render_charts.main([], repo_root=tmp)
            self.assertEqual(code, 0)

            text = (tmp / "README.md").read_bytes().decode("utf-8")
            table = bench_readme.extract_block(
                text, bench_readme.TABLE_START, bench_readme.TABLE_END)
            # Multi-run table gains a leading Run column.
            self.assertTrue(table.startswith("| Run | Model |"))
            # Both runs appear, publish-list order, run-1 only once (dedup).
            self.assertLess(table.index("25.0%"), table.index("60.0%"))
            self.assertEqual(table.count("25.0%"), 1)
            self.assertEqual(table.count("60.0%"), 1)

            # The chart names only the latest run, not run-2.
            chart = bench_readme.extract_block(
                text, bench_readme.CHART_START, bench_readme.CHART_END)
            self.assertIn("run-1", chart)
            self.assertNotIn("run-2", chart)

            # The rendered SVG carries a <title> naming the latest run and only the latest run's value labels.
            light = (tmp / "benchmarks" / "assets" / "savings-light.svg").read_bytes()
            self.assertIn(b"<title", light)
            self.assertIn(b"run run-1", light)
            self.assertIn(b"25.0%", light)
            self.assertNotIn(b"60.0%", light)

    def test_render_empty_state_writes_no_svgs_and_check_ignores_preexisting_svgs(self):
        """No published runs: placeholder blocks, no assets dir; --check ignores stray pre-existing SVGs."""
        def run_main(argv, repo):
            out, err = StringIO(), StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = render_charts.main(argv, repo_root=repo)
            return code, out.getvalue(), err.getvalue()

        # (a) pristine repo: comments-only publish list, no assets directory.
        with tempfile.TemporaryDirectory() as td:
            tmp_a = write_temp_repo(Path(td), MINIMAL_README_LF, "# comments only\n\n", {})
            code_w, out_w, _ = run_main([], tmp_a)
            self.assertEqual(code_w, 0)
            # Empty-state notice goes to stdout after the wrote-lines.
            self.assertIn("no published runs: README blocks hold the placeholder line, "
                          "no SVG written", out_w)
            code_c, out_c, _ = run_main(["--check"], tmp_a)
            self.assertEqual((code_c, out_c), (0, "0\n"))

            text = (tmp_a / "README.md").read_bytes().decode("utf-8")
            self.assertEqual(bench_readme.extract_block(
                text, bench_readme.TABLE_START, bench_readme.TABLE_END),
                bench_common.EMPTY_BLOCK_TEXT)
            self.assertEqual(bench_readme.extract_block(
                text, bench_readme.CHART_START, bench_readme.CHART_END),
                bench_common.EMPTY_BLOCK_TEXT)
            self.assertNotIn("<picture>", text)
            # No SVG was written and no assets directory was created.
            self.assertFalse((tmp_a / "benchmarks" / "assets").exists())

        # (b) stray pre-existing SVGs: render leaves them untouched, --check stays clean.
        with tempfile.TemporaryDirectory() as td:
            tmp_b = write_temp_repo(Path(td), MINIMAL_README_LF, "# comments only\n\n", {})
            assets = tmp_b / "benchmarks" / "assets"
            assets.mkdir(parents=True)
            (assets / "savings-light.svg").write_bytes(b"<svg>keep-me</svg>")
            (assets / "savings-dark.svg").write_bytes(b"<svg>keep-dark</svg>")

            self.assertEqual(run_main([], tmp_b)[0], 0)
            self.assertEqual((assets / "savings-light.svg").read_bytes(), b"<svg>keep-me</svg>")
            self.assertEqual((assets / "savings-dark.svg").read_bytes(), b"<svg>keep-dark</svg>")
            code_c, out_c, _ = run_main(["--check"], tmp_b)
            self.assertEqual((code_c, out_c), (0, "0\n"))

    def test_render_publish_gate_aborts_before_writing_readme_or_creating_assets(self):
        """A run failing the publish gate aborts with exit 2 before any file is written."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            # run-dirty carries excluded samples in two buckets.
            write_temp_repo(tmp, MINIMAL_README_LF, "run-dirty\n",
                            {"run-dirty": make_summary("run-dirty", summary_block={
                                "m1": {"ephor": make_metrics(excluded={
                                    "error": 0, "truncated": 2, "missing_pair": 1,
                                    "zero_baseline": 0})}})})
            out, err = StringIO(), StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = render_charts.main([], repo_root=tmp)

            # Gate failure: error on stderr, exit 2, offenders named.
            self.assertEqual(code, 2)
            self.assertTrue(err.getvalue().startswith("error:"))
            for token in ("run-dirty", "m1", "ephor", "truncated=2", "missing_pair=1"):
                self.assertIn(token, err.getvalue())
            # Nothing was written: README untouched, no assets directory created.
            self.assertEqual((tmp / "README.md").read_bytes(), MINIMAL_README_LF)
            self.assertFalse((tmp / "benchmarks" / "assets").exists())

    def test_render_errors_on_missing_markers_missing_summary_and_bad_schema_exit_2(self):
        """Missing chart markers, missing summary, and bad schema all exit 2 writing nothing."""
        # (a) README lacking the CHART markers: block replacement cannot proceed.
        with tempfile.TemporaryDirectory() as td:
            readme_no_chart = (
                "# Title\n\n"
                "<!-- BENCHMARK-TABLE-START -->\n"
                "No benchmark has been published yet.\n"
                "<!-- BENCHMARK-TABLE-END -->\n"
            ).encode("utf-8")
            tmp = write_temp_repo(Path(td), readme_no_chart, "run-1\n",
                                  {"run-1": make_summary("run-1")})
            readme_before = (tmp / "README.md").read_bytes()
            for argv in ([], ["--check"]):
                out, err = StringIO(), StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = render_charts.main(argv, repo_root=tmp)
                self.assertEqual(code, 2)
                self.assertTrue(err.getvalue().startswith("error:"))
                self.assertIn(bench_readme.CHART_START, err.getvalue())
            self.assertEqual((tmp / "README.md").read_bytes(), readme_before)
            self.assertFalse((tmp / "benchmarks" / "assets").exists())

        # (b) published run whose summary.json does not exist.
        with tempfile.TemporaryDirectory() as td:
            tmp = write_temp_repo(Path(td), MINIMAL_README_LF, "run-absent\n", {})
            readme_before = (tmp / "README.md").read_bytes()
            out, err = StringIO(), StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = render_charts.main([], repo_root=tmp)
            self.assertEqual(code, 2)
            self.assertTrue(err.getvalue().startswith("error:"))
            self.assertEqual((tmp / "README.md").read_bytes(), readme_before)
            self.assertFalse((tmp / "benchmarks" / "assets").exists())

        # (c) summary with an unknown schema version: error names both versions.
        with tempfile.TemporaryDirectory() as td:
            tmp = write_temp_repo(
                Path(td), MINIMAL_README_LF, "run-bad-schema\n",
                {"run-bad-schema": make_summary(
                    "run-bad-schema", schema_version="ephor-bench-summary/99")})
            readme_before = (tmp / "README.md").read_bytes()
            for argv in ([], ["--check"]):
                out, err = StringIO(), StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = render_charts.main(argv, repo_root=tmp)
                self.assertEqual(code, 2)
                self.assertTrue(err.getvalue().startswith("error:"))
                self.assertIn("ephor-bench-summary/99", err.getvalue())
                self.assertIn("ephor-bench-summary/1", err.getvalue())
            self.assertEqual((tmp / "README.md").read_bytes(), readme_before)
            self.assertFalse((tmp / "benchmarks" / "assets").exists())

    def _rendered_clean_repo(self, tmp):
        """Helper: a freshly rendered clean run-1 repo (m1/ephor at pooled_token=0.4)."""
        write_temp_repo(tmp, MINIMAL_README_LF, "run-1\n", {"run-1": make_summary(
            "run-1", summary_block={"m1": {"ephor": make_metrics(pooled_token=0.4)}})})
        self.assertEqual(render_charts.main([], repo_root=tmp), 0)

    @staticmethod
    def _run_check(tmp):
        """Run --check capturing all streams; return (code, stdout, stderr)."""
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = render_charts.main(["--check"], repo_root=tmp)
        return code, out.getvalue(), err.getvalue()

    def test_check_edited_table_cell_prints_unified_diff_exits_1_and_writes_nothing(self):
        """--check on a hand-edited table cell prints the BENCHMARK-TABLE diff and writes nothing."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self._rendered_clean_repo(tmp)
            # Corrupt one table cell: 40.0% -> 99.9%.
            readme = tmp / "README.md"
            readme.write_bytes(readme.read_bytes().replace(b"40.0%", b"99.9%"))

            code, out, err = self._run_check(tmp)
            self.assertEqual(code, 1)
            self.assertEqual(err, "")
            # Unified diff headers name the block and both sides.
            self.assertIn("--- BENCHMARK-TABLE (README.md on disk)", out)
            self.assertIn("+++ BENCHMARK-TABLE (generated)", out)
            self.assertIn("-| m1 | ephor | 99.9%", out)
            self.assertIn("+| m1 | ephor | 40.0%", out)
            # Only the table drifted: no chart-block diff, no SVG mismatch listed.
            self.assertNotIn("BENCHMARK-CHART", out)
            self.assertNotIn("differing SVGs:", out)
            # Check mode never repairs the file: the corruption stays on disk.
            self.assertIn(b"99.9%", readme.read_bytes())

    def test_check_framing_newline_drift_inside_markers_is_detected(self):
        """--check catches added blank lines inside the table block (framing drift)."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self._rendered_clean_repo(tmp)
            # Insert a stray blank line between the TABLE marker and its body:
            # normalized block bodies no longer match the plan's raw span.
            readme = tmp / "README.md"
            original = readme.read_bytes()
            marker = b"<!-- BENCHMARK-TABLE-START -->\n"
            readme.write_bytes(original.replace(marker, marker + b"\n", 1))

            code, out, err = self._run_check(tmp)
            self.assertEqual(code, 1)
            self.assertEqual(err, "")
            self.assertIn("BENCHMARK-TABLE", out)
            # Check mode never repairs the file.
            self.assertIn(marker + b"\n", readme.read_bytes())

    def test_check_bare_cr_inside_table_block_is_detected(self):
        """--check catches a bare CR injected into the table block body."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self._rendered_clean_repo(tmp)
            readme = tmp / "README.md"
            original = readme.read_bytes()
            # Replace one LF inside the table body with a bare CR: the
            # normalized LF-stripped body would match, the raw span must not.
            table_body = b"| m1 | ephor |"
            self.assertIn(table_body, original)
            readme.write_bytes(original.replace(table_body, b"| m1 \\r| ephor |", 1))

            code, out, err = self._run_check(tmp)
            self.assertEqual(code, 1)
            self.assertEqual(err, "")
            self.assertIn("BENCHMARK-TABLE", out)

    def test_check_non_lf_unicode_line_separator_inside_table_block_is_detected(self):
        """--check catches a U+2028 injected into the table block body."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self._rendered_clean_repo(tmp)
            readme = tmp / "README.md"
            original = readme.read_bytes()
            # U+2028 is a line break for str.splitlines() but not a raw-span LF.
            needle = b"40.0%"
            self.assertIn(needle, original)
            readme.write_bytes(original.replace(needle, "40.0%\u2028".encode("utf-8") + b"x", 1))

            code, out, err = self._run_check(tmp)
            self.assertEqual(code, 1)
            self.assertEqual(err, "")
            self.assertIn("BENCHMARK-TABLE", out)

    def test_check_intra_block_eol_drift_crlf_inside_lf_block_is_detected(self):
        """--check catches one CRLF line ending inside an otherwise LF block body."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self._rendered_clean_repo(tmp)
            readme = tmp / "README.md"
            original = readme.read_bytes()
            # The generated block is LF; flip the first LF inside the table body to CRLF.
            start = original.index(b"<!-- BENCHMARK-TABLE-START -->\n") + len(b"<!-- BENCHMARK-TABLE-START -->\n")
            end = original.index(b"<!-- BENCHMARK-TABLE-END -->", start)
            body = original[start:end]
            flipped = body.replace(b"\n", b"\r\n", 1)
            readme.write_bytes(original[:start] + flipped + original[end:])

            code, out, err = self._run_check(tmp)
            self.assertEqual(code, 1)
            self.assertEqual(err, "")
            self.assertIn("BENCHMARK-TABLE", out)

    def test_check_edited_chart_block_prints_unified_diff_and_exits_1(self):
        """--check on a hand-edited chart block prints the BENCHMARK-CHART diff and exits 1."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self._rendered_clean_repo(tmp)
            # Corrupt the picture markup: point at a nonexistent SVG.
            readme = tmp / "README.md"
            readme.write_bytes(readme.read_bytes().replace(
                b"savings-light.svg", b"wrong.svg"))

            code, out, err = self._run_check(tmp)
            self.assertEqual(code, 1)
            self.assertEqual(err, "")
            self.assertIn("--- BENCHMARK-CHART (README.md on disk)", out)
            self.assertIn("-  <img", out)
            self.assertIn("wrong.svg", out)
            self.assertIn("+  <img", out)
            self.assertIn("savings-light.svg", out)
            # Only the chart drifted: no table diff, no SVG mismatch listed.
            self.assertNotIn("BENCHMARK-TABLE", out)
            self.assertNotIn("differing SVGs:", out)
            # Check mode never repairs the file.
            self.assertIn(b"wrong.svg", readme.read_bytes())

    def test_check_modified_svg_byte_prints_svg_name_only_and_exits_1(self):
        """--check on a one-byte-mutated SVG names the file only: no raw SVG diff."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self._rendered_clean_repo(tmp)
            # Mutate one byte (same length) in the light SVG only.
            svg = tmp / "benchmarks" / "assets" / "savings-light.svg"
            data = svg.read_bytes()
            svg.write_bytes(data.replace(b"ephor", b"ephoz", 1))

            code, out, err = self._run_check(tmp)
            self.assertEqual(code, 1)
            self.assertEqual(err, "")
            # Exact output: sorted names, no unified SVG diff, dark SVG omitted.
            self.assertEqual(out, "differing SVGs: benchmarks/assets/savings-light.svg\n")
            # Check mode never repairs the file: the mutation stays.
            self.assertEqual(svg.read_bytes(), data.replace(b"ephor", b"ephoz", 1))

    def test_check_missing_svgs_prints_sorted_names_and_creates_nothing(self):
        """--check with the whole assets dir deleted lists both SVGs sorted, creates nothing."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self._rendered_clean_repo(tmp)
            shutil.rmtree(tmp / "benchmarks" / "assets")

            code, out, err = self._run_check(tmp)
            self.assertEqual(code, 1)
            self.assertEqual(err, "")
            self.assertEqual(out, "differing SVGs: "
                             "benchmarks/assets/savings-dark.svg, "
                             "benchmarks/assets/savings-light.svg\n")
            # Check mode never creates the missing directory or files.
            self.assertFalse((tmp / "benchmarks" / "assets").exists())

    def test_check_summary_changed_on_disk_reports_table_and_svg_drift(self):
        """--check after a summary.json edit reports table drift AND both SVGs differing."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self._rendered_clean_repo(tmp)
            # Snapshot on-disk state before corrupting the summary.
            readme_before = (tmp / "README.md").read_bytes()
            light_before = (tmp / "benchmarks" / "assets" / "savings-light.svg").read_bytes()
            dark_before = (tmp / "benchmarks" / "assets" / "savings-dark.svg").read_bytes()
            # Overwrite the summary: 40.0% becomes 50.0% everywhere.
            summary_path = tmp / "benchmarks" / "results" / "run-1" / "summary.json"
            summary_path.write_bytes(bench_summary.dump_summary_bytes(
                make_summary("run-1", summary_block={
                    "m1": {"ephor": make_metrics(
                        pooled_token=0.5, pooled_char=0.5, cycle_min=0.5, cycle_max=0.5)}})))

            code, out, err = self._run_check(tmp)
            self.assertEqual(code, 1)
            self.assertEqual(err, "")
            self.assertIn("--- BENCHMARK-TABLE (README.md on disk)", out)
            self.assertIn("-| m1 | ephor | 40.0%", out)
            self.assertIn("+| m1 | ephor | 50.0%", out)
            self.assertIn("differing SVGs: benchmarks/assets/savings-dark.svg, "
                          "benchmarks/assets/savings-light.svg", out)
            # Check mode writes nothing: README and SVGs remain as rendered.
            self.assertEqual((tmp / "README.md").read_bytes(), readme_before)
            self.assertEqual((tmp / "benchmarks" / "assets" / "savings-light.svg").read_bytes(),
                             light_before)
            self.assertEqual((tmp / "benchmarks" / "assets" / "savings-dark.svg").read_bytes(),
                             dark_before)

    def test_check_skips_publish_gate_for_excluded_samples(self):
        """--check never runs the publish gate: excluded-sample drift is reported as diff, exit 1."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self._rendered_clean_repo(tmp)
            # Overwrite the summary with 3 excluded samples (two buckets).
            summary_path = tmp / "benchmarks" / "results" / "run-1" / "summary.json"
            summary_path.write_bytes(bench_summary.dump_summary_bytes(
                make_summary("run-1", summary_block={
                    "m1": {"ephor": make_metrics(pooled_token=0.4, excluded={
                        "error": 1, "truncated": 2, "missing_pair": 0,
                        "zero_baseline": 0})}})))

            # (a) README still shows the clean render: drift (exit 1), NOT a gate error (exit 2).
            code_a, out_a, err_a = self._run_check(tmp)
            self.assertEqual(code_a, 1)
            self.assertEqual(err_a, "")
            self.assertIn("--- BENCHMARK-TABLE (README.md on disk)", out_a)

            # (b) Hand-sync the README to what the new summary generates: check is clean.
            readme = tmp / "README.md"
            text = readme.read_text(encoding="utf-8")
            text = text.replace("| 0 |", "| 3 |")
            text = text.replace(
                "- Samples excluded from savings: none.",
                "- Samples excluded from savings: "
                "run-1 m1/ephor error=1 truncated=2 missing_pair=0 zero_baseline=0.")
            readme.write_text(text, encoding="utf-8")
            code_b, out_b, err_b = self._run_check(tmp)
            self.assertEqual((code_b, out_b, err_b), (0, "0\n", ""))

if __name__ == "__main__":
    unittest.main()