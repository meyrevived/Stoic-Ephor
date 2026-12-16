"""Unit and CLI integration tests for bench_common, bench_records, bench_metrics, bench_summary, and aggregate.py."""

import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

# Make the benchmarks modules importable as top-level modules.
REPO_ROOT = Path(__file__).resolve().parents[2]
BENCHMARKS_DIR = REPO_ROOT / "benchmarks"
if str(BENCHMARKS_DIR) not in sys.path:
    sys.path.insert(0, str(BENCHMARKS_DIR))

import bench_common  # noqa: E402
import bench_records  # noqa: E402
import bench_metrics  # noqa: E402
import aggregate  # noqa: E402
import bench_summary  # noqa: E402

def make_record(model="m-a", cycle=1, prompt_id="p1", arm="ephor", status="ok",
                visible_tokens=50, reasoning_tokens=0, visible_chars=200):
    """Build a bench_records.Record with sensible defaults."""
    return bench_records.Record(model, cycle, prompt_id, arm, status,
                                visible_tokens, reasoning_tokens, visible_chars)

def make_record_json(**overrides):
    """Build one records.jsonl line matching the real 13-key schema."""
    obj = {
        "model": "m-a",
        "cycle": 1,
        "prompt_id": "p1",
        "category": "code",
        "arm": "ephor",
        "status": "ok",
        "error": None,
        "visible_tokens": 50,
        "reasoning_tokens": 0,
        "prompt_tokens": 100,
        "visible_chars": 200,
        "finish_reason": "stop",
        "text": "ok",
    }
    obj.update(overrides)
    return json.dumps(obj)

def write_run_fixture(root, run_id, meta, model_lines):
    """Create root/results/<run_id>/meta.json plus per-model records.jsonl files.

    model_lines maps model dir name to a list of bytes (written raw) or
    strings (UTF-8 encoded, newline-terminated). Returns the run_dir.
    """
    run_dir = root / "results" / run_id
    run_dir.mkdir(parents=True)
    (run_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    for model, lines in model_lines.items():
        model_dir = run_dir / model
        model_dir.mkdir()
        with (model_dir / "records.jsonl").open("wb") as fh:
            for line in lines:
                # Bytes are written raw so tests can inject invalid UTF-8.
                fh.write(line if isinstance(line, bytes) else line.encode("utf-8") + b"\n")
    return run_dir

class TestAggregate(unittest.TestCase):
    """Tests covering bench_common, bench_records, bench_metrics, bench_summary, and aggregate.py CLI integration."""

    def test_round_floats_rounds_nested_floats_and_preserves_non_floats(self):
        """round_floats rounds nested floats to FLOAT_PLACES and leaves other types untouched."""
        orig = {"a": 1.1234567, "nested": [0.3333334, {"b": True, "c": 5, "d": "txt", "e": None}]}
        result = bench_common.round_floats(orig)
        self.assertEqual(result, {"a": 1.123457,
                                  "nested": [0.333333, {"b": True, "c": 5, "d": "txt", "e": None}]})
        # bool/int must survive as their exact types, not become floats.
        self.assertIs(type(result["nested"][1]["b"]), bool)
        self.assertIs(type(result["nested"][1]["c"]), int)
        # The input structure must not be mutated.
        self.assertEqual(orig["a"], 1.1234567)

    def test_round_floats_normalizes_negative_zero_and_tiny_negatives(self):
        """round_floats maps -0.0 and tiny negatives to positive zero."""
        result = bench_common.round_floats([-0.0, -1e-9])
        for item in result:
            self.assertEqual(item, 0.0)
            self.assertEqual(math.copysign(1.0, item), 1.0)

    def test_read_records_file_parses_valid_lines_blank_lines_and_null_optional_tokens(self):
        """read_records_file skips blank lines and treats null/missing optional token fields as 0."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "records.jsonl"
            # Line (c) uses raw JSON so reasoning_tokens can be omitted entirely.
            lines = [
                make_record_json(model="m-a", cycle=1, prompt_id="p1", arm="vanilla",
                                 status="ok", visible_tokens=100, reasoning_tokens=20,
                                 visible_chars=400),
                "",
                "   ",
                json.dumps({"model": "m-a", "cycle": 1, "prompt_id": "p2", "arm": "ephor",
                            "status": "error", "visible_tokens": None, "visible_chars": None}),
            ]
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            records, bad_lines = bench_records.read_records_file(path)
            self.assertEqual(bad_lines, 0)
            self.assertEqual(len(records), 2)
            self.assertEqual(records[0],
                             bench_records.Record("m-a", 1, "p1", "vanilla", "ok", 100, 20, 400))
            self.assertEqual(records[1],
                             bench_records.Record("m-a", 1, "p2", "ephor", "error", 0, 0, 0))

    def test_read_records_file_skips_and_counts_all_bad_line_kinds(self):
        """read_records_file counts each malformed-line flavor as a bad line."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "records.jsonl"
            payload = b"\n".join([
                make_record_json().encode("utf-8"),
                b"\xff\xfe\n",  # invalid UTF-8
                b'{"model":"m-a","cycle":1\n',  # truncated JSON
                b"[1, 2, 3]\n",  # JSON array
                b'"hello"\n',  # JSON string
                b'{"model":"m-a","cycle":1,"arm":"ephor","status":"ok"}\n',  # missing prompt_id
                b'{"model":"m-a","cycle":"one","prompt_id":"p1","arm":"ephor","status":"ok"}\n',  # non-int cycle
                b'{"model":"m-a","cycle":1,"prompt_id":"p1","arm":"ephor","status":"ok","visible_tokens":"bad"}\n',
                b'{"model":"m-a","cycle":1,"prompt_id":"p1","arm":"ephor","status":"ok","visible_tokens":1e999}\n',  # json.loads decodes to inf
                b'{"model":"m-a","cycle":1,"prompt_id":"p1","arm":"ephor","status":"ok","reasoning_tokens":Infinity}\n',  # Python/JSON extension constant decodes to inf
            ])
            path.write_bytes(payload)
            records, bad_lines = bench_records.read_records_file(path)
            self.assertEqual(len(records), 1)
            self.assertEqual(bad_lines, 9)

    def test_read_records_file_empty_file_returns_empty_and_zero_bad(self):
        """An empty records.jsonl yields no records and zero bad lines."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "records.jsonl"
            path.write_bytes(b"")
            self.assertEqual(bench_records.read_records_file(path), ([], 0))

    def test_read_records_file_unreadable_raises_bench_error_naming_path(self):
        """A missing records file raises BenchError whose message includes the path."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "missing" / "records.jsonl"
            with self.assertRaises(bench_common.BenchError) as ctx:
                bench_records.read_records_file(path)
            self.assertIn(str(path), str(ctx.exception))

    def test_model_record_files_discovers_only_direct_model_dirs_sorted(self):
        """model_record_files returns only direct child dirs holding records.jsonl, sorted by name."""
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            for name in ("z-model", "a-model", "empty-dir", "nested/sub"):
                (run_dir / name).mkdir(parents=True)
            for name in ("z-model", "a-model", "nested/sub"):
                (run_dir / name / "records.jsonl").write_bytes(b"")
            (run_dir / "notes.txt").write_text("x", encoding="utf-8")
            self.assertEqual(
                bench_records.model_record_files(run_dir),
                [("a-model", run_dir / "a-model" / "records.jsonl"),
                 ("z-model", run_dir / "z-model" / "records.jsonl")])

    def test_known_models_fallback_and_meta_allowlist(self):
        """known_models falls back to sorted dir names when meta has no usable models list."""
        dir_names = ["m-c", "m-a", "m-b"]
        # No models key: fallback.
        self.assertEqual(bench_records.known_models(dir_names, {}), ["m-a", "m-b", "m-c"])
        # Empty models list: still fallback.
        self.assertEqual(bench_records.known_models(dir_names, {"models": []}),
                         ["m-a", "m-b", "m-c"])
        # Allowlist entries may be plain strings or {"key": ...} objects.
        self.assertEqual(bench_records.known_models(dir_names, {"models": ["m-b", {"key": "m-a"}]}),
                         ["m-a", "m-b"])

    def test_known_arms_prefers_arms_json_allowlist_and_order(self):
        """known_arms uses arms.json ordering and ignores meta/observed arms when it exists."""
        with tempfile.TemporaryDirectory() as tmp:
            benchmarks_dir = Path(tmp)
            arms = {"arms": [{"name": "vanilla", "kind": "text"},
                             {"name": "spartan", "kind": "text"},
                             {"name": "counsel", "kind": "text"}]}
            (benchmarks_dir / "arms.json").write_text(json.dumps(arms), encoding="utf-8")
            self.assertEqual(
                bench_records.known_arms(benchmarks_dir,
                                         {"arms": {"ephor": {"sha256": "aaa"}}},
                                         {"rogue", "vanilla"}),
                ["vanilla", "spartan", "counsel"])

    def test_known_arms_malformed_arms_json_raises_bench_error(self):
        """Malformed arms.json (bad JSON or non-list arms) raises BenchError naming the file."""
        for content in ("{bad", '{"arms": "not-a-list"}'):
            with self.subTest(content=content):
                with tempfile.TemporaryDirectory() as tmp:
                    benchmarks_dir = Path(tmp)
                    (benchmarks_dir / "arms.json").write_text(content, encoding="utf-8")
                    with self.assertRaises(bench_common.BenchError) as ctx:
                        bench_records.known_arms(benchmarks_dir, {}, set())
                    self.assertIn("arms.json", str(ctx.exception))

    def test_known_arms_fallback_unions_meta_and_observed_with_vanilla_first(self):
        """Without arms.json, known_arms unions meta and observed arms, vanilla first, then sorted."""
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(
                bench_records.known_arms(Path(tmp),
                                         {"arms": {"ephor": {"sha256": "x"},
                                                   "counsel": {"sha256": "y"}}},
                                         {"terse", "vanilla"}),
                ["vanilla", "counsel", "ephor", "terse"])
            self.assertEqual(
                bench_records.known_arms(Path(tmp), {"arms": {"ephor": {"sha256": "x"}}},
                                         {"counsel"}),
                ["counsel", "ephor"])

    def test_load_meta_fatal_errors_name_run_id(self):
        """All load_meta failure modes raise BenchError naming the run id."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = []
            # (a) missing run_dir entirely.
            cases.append(root / "nope")
            # (b) run_dir exists but has no meta.json.
            no_meta = root / "no-meta"
            no_meta.mkdir()
            cases.append(no_meta)
            # (c) meta.json is broken JSON.
            broken = root / "broken"
            broken.mkdir()
            (broken / "meta.json").write_text("{broken", encoding="utf-8")
            cases.append(broken)
            # (d) meta.json is valid JSON but not an object.
            arr = root / "arr"
            arr.mkdir()
            (arr / "meta.json").write_text("[1, 2]", encoding="utf-8")
            cases.append(arr)
            for run_dir in cases:
                with self.subTest(run_dir=run_dir.name):
                    with self.assertRaises(bench_common.BenchError) as ctx:
                        bench_records.load_meta(run_dir, "bad-run-42")
                    self.assertIn("bad-run-42", str(ctx.exception))

    def test_group_records_counts_unknowns_and_deduplicates_last_wins(self):
        """group_records warns on unknown model/arm and keeps the last record per (model, cycle, prompt, arm)."""
        models = ["m-a", "m-empty"]
        arms = ["vanilla", "ephor"]
        warnings = bench_common.new_counts(bench_common.WARNING_KEYS)
        records = [
            make_record(model="ghost", arm="ephor"),
            make_record(model="m-a", arm="rogue"),
            make_record(model="m-a", cycle=1, prompt_id="p1", arm="ephor", visible_tokens=99),
            make_record(model="m-a", cycle=1, prompt_id="p1", arm="ephor", visible_tokens=42),
        ]
        grouped = bench_records.group_records(records, models, arms, warnings)
        self.assertEqual(warnings, {"bad_lines": 0, "duplicates": 1,
                                    "unknown_arm": 1, "unknown_model": 1})
        self.assertEqual(grouped["m-a"]["ephor"],
                         [bench_records.Record("m-a", 1, "p1", "ephor", "ok", 42, 0, 200)])
        self.assertEqual(grouped["m-a"]["vanilla"], [])
        self.assertEqual(grouped["m-empty"], {"vanilla": [], "ephor": []})

    def test_load_run_sums_bad_lines_across_models_and_keeps_empty_model_dir(self):
        """load_run aggregates warnings across model dirs and emits empty arm buckets for empty models."""
        with tempfile.TemporaryDirectory() as tmp:
            write_run_fixture(
                Path(tmp), "run-x",
                {"arms": {"vanilla": {"sha256": "v"}, "ephor": {"sha256": "e"}}},
                {
                    "m-alpha": [
                        make_record_json(model="m-alpha", arm="vanilla"),
                        make_record_json(model="m-alpha", arm="ephor"),
                        make_record_json(model="m-alpha", arm="ephor"),  # duplicate of the line above
                        make_record_json(model="ghost"),  # unknown model
                        b"bad1\n",
                        b"bad2\n",
                    ],
                    "m-beta": [b"bad3\n"],
                    "m-empty": [],
                })
            run = bench_records.load_run(Path(tmp), "run-x")
            self.assertEqual(run.models, ["m-alpha", "m-beta", "m-empty"])
            self.assertEqual(run.arms, ["vanilla", "ephor"])
            self.assertEqual(run.warnings, {"bad_lines": 3, "duplicates": 1,
                                            "unknown_arm": 0, "unknown_model": 1})
            self.assertEqual(len(run.records["m-alpha"]["ephor"]), 1)
            self.assertEqual(run.records["m-empty"], {"vanilla": [], "ephor": []})

    def test_pair_records_basic_usable_and_every_exclusion_bucket(self):
        """pair_records pairs usable samples and routes every other case to the right exclusion bucket."""
        # (cycle, prompt_id) -> Record maps; each key exercises one exclusion rule.
        arm_by_key = {
            (1, "p-ok"): make_record(prompt_id="p-ok", visible_tokens=50),
            (1, "p-no-base"): make_record(prompt_id="p-no-base", visible_tokens=50),
            (1, "p-base-trunc"): make_record(prompt_id="p-base-trunc", visible_tokens=50),
            (1, "p-zero-base"): make_record(prompt_id="p-zero-base", visible_tokens=50),
            (1, "p-arm-err"): make_record(prompt_id="p-arm-err", status="error"),
            (1, "p-arm-trunc"): make_record(prompt_id="p-arm-trunc", status="truncated"),
            (1, "p-arm-other"): make_record(prompt_id="p-arm-other", status="timeout"),
        }
        base_by_key = {
            (1, "p-ok"): make_record(prompt_id="p-ok", arm="vanilla", visible_tokens=100),
            (1, "p-no-arm"): make_record(prompt_id="p-no-arm", arm="vanilla", visible_tokens=100),
            (1, "p-arm-err"): make_record(prompt_id="p-arm-err", arm="vanilla", visible_tokens=100),
            (1, "p-arm-trunc"): make_record(prompt_id="p-arm-trunc", arm="vanilla", visible_tokens=100),
            (1, "p-arm-other"): make_record(prompt_id="p-arm-other", arm="vanilla", visible_tokens=100),
            (1, "p-base-trunc"): make_record(prompt_id="p-base-trunc", arm="vanilla", status="truncated"),
            (1, "p-zero-base"): make_record(prompt_id="p-zero-base", arm="vanilla", visible_tokens=0),
        }
        pairs, buckets = bench_metrics.pair_records(arm_by_key, base_by_key)
        # Only the fully usable key survives.
        self.assertEqual(len(pairs), 1)
        self.assertEqual(pairs[0].arm.prompt_id, "p-ok")
        # One bucket per failed key; unrecognised arm status counts as error.
        self.assertEqual(buckets, {"error": 2, "truncated": 1,
                                   "missing_pair": 3, "zero_baseline": 1})
        # Every key is either paired or excluded exactly once.
        self.assertEqual(len(pairs) + sum(buckets.values()), 8)

    def test_pair_records_precedence_arm_non_ok_beats_missing_non_ok_and_zero_base(self):
        """pair_records applies the exclusion rules in order: arm status is checked before base problems."""
        arm_by_key = {
            (1, "p1"): make_record(prompt_id="p1", status="truncated"),
            (2, "p2"): make_record(cycle=2, prompt_id="p2", status="truncated"),
            (3, "p3"): make_record(cycle=3, prompt_id="p3", status="error"),
        }
        # p1 has no base at all; p2's base is non-ok; p3's base has zero tokens.
        base_by_key = {
            (2, "p2"): make_record(cycle=2, prompt_id="p2", arm="vanilla", status="truncated"),
            (3, "p3"): make_record(cycle=3, prompt_id="p3", arm="vanilla", visible_tokens=0),
        }
        pairs, buckets = bench_metrics.pair_records(arm_by_key, base_by_key)
        self.assertEqual(pairs, [])
        self.assertEqual(buckets, {"error": 1, "truncated": 2,
                                   "missing_pair": 0, "zero_baseline": 0})

    def test_pooled_vs_mean_token_savings_diverge_and_char_field_distinct(self):
        """Pooled savings sums then divides; mean averages ratios; char savings are computed independently."""
        pair1 = bench_metrics.Pair(
            1, make_record(visible_tokens=50, visible_chars=200),
            make_record(arm="vanilla", visible_tokens=100, visible_chars=400))
        pair2 = bench_metrics.Pair(
            1, make_record(prompt_id="p2", visible_tokens=270, visible_chars=600),
            make_record(prompt_id="p2", arm="vanilla", visible_tokens=300, visible_chars=1200))
        # Pooled: 1 - 320/400; mean of ratios: (0.5 + 0.1)/2; chars: 1 - 800/1600.
        self.assertAlmostEqual(bench_metrics.pooled_savings([pair1, pair2], "visible_tokens"),
                               0.2, places=6)
        self.assertAlmostEqual(bench_metrics.mean_token_savings([pair1, pair2]), 0.3, places=6)
        self.assertAlmostEqual(bench_metrics.pooled_savings([pair1, pair2], "visible_chars"),
                               0.5, places=6)

    def test_pooled_mean_and_divergence_handle_negative_empty_and_zero_base_chars(self):
        """Savings can be negative, empty inputs yield None, and divergence guards None inputs."""
        # Arm used MORE tokens than baseline: savings go negative.
        neg_pair = bench_metrics.Pair(
            1, make_record(visible_tokens=125, visible_chars=0),
            make_record(arm="vanilla", visible_tokens=100, visible_chars=0))
        self.assertAlmostEqual(bench_metrics.pooled_savings([neg_pair], "visible_tokens"),
                               -0.25, places=6)
        self.assertAlmostEqual(bench_metrics.mean_token_savings([neg_pair]), -0.25, places=6)
        # Zero baseline char sum: ratio undefined.
        self.assertIsNone(bench_metrics.pooled_savings([neg_pair], "visible_chars"))
        # Empty pair lists yield None, not zero.
        self.assertIsNone(bench_metrics.pooled_savings([], "visible_tokens"))
        self.assertIsNone(bench_metrics.mean_token_savings([]))
        # Either side None: no measurable divergence.
        self.assertEqual(bench_metrics.divergence_pp(0.5, None), 0.0)
        self.assertEqual(bench_metrics.divergence_pp(None, 0.5), 0.0)
        self.assertAlmostEqual(bench_metrics.divergence_pp(0.2, 0.5), 30.0, places=6)

    def test_per_cycle_token_savings_pools_within_cycle_and_uses_ddof_zero_pstdev(self):
        """per_cycle_token_savings pools within each cycle and uses population stdev (ddof=0)."""
        # (a) Empty: all spread fields None.
        self.assertEqual(bench_metrics.per_cycle_token_savings([]),
                         {"cycles": [], "min": None, "max": None, "pstdev": None})
        # (b) Single pair: single cycle, zero spread.
        single = [bench_metrics.Pair(
            1, make_record(visible_tokens=60),
            make_record(arm="vanilla", visible_tokens=100))]
        result = bench_metrics.per_cycle_token_savings(single)
        self.assertEqual(result["cycles"], [1])
        self.assertAlmostEqual(result["min"], 0.4, places=6)
        self.assertAlmostEqual(result["max"], 0.4, places=6)
        self.assertAlmostEqual(result["pstdev"], 0.0, places=6)
        # (c) Cycle 1 pools two pairs (1 - 320/400 = 0.2); cycle 2 has one (0.6).
        multi = [
            bench_metrics.Pair(1, make_record(visible_tokens=50),
                               make_record(arm="vanilla", visible_tokens=100)),
            bench_metrics.Pair(1, make_record(prompt_id="p2", visible_tokens=270),
                               make_record(prompt_id="p2", arm="vanilla", visible_tokens=300)),
            bench_metrics.Pair(2, make_record(cycle=2, prompt_id="p3", visible_tokens=80),
                               make_record(cycle=2, prompt_id="p3", arm="vanilla",
                                           visible_tokens=200)),
        ]
        result = bench_metrics.per_cycle_token_savings(multi)
        self.assertEqual(result["cycles"], [1, 2])
        self.assertAlmostEqual(result["min"], 0.2, places=6)
        self.assertAlmostEqual(result["max"], 0.6, places=6)
        # pstdev of [0.2, 0.6] is 0.2 with ddof=0 (ddof=1 would give 0.282843).
        self.assertAlmostEqual(result["pstdev"], 0.2, places=6)

    def test_reasoning_share_uses_all_ok_records_ignores_non_ok_and_guards_zero_denom(self):
        """reasoning_share sums over all ok records of the arm and returns 0.0 on a zero denominator."""
        # (a) Non-ok records' tokens must not leak into the share.
        ok_mixed = [
            make_record(visible_tokens=100, reasoning_tokens=100),
            make_record(prompt_id="p2", visible_tokens=200, reasoning_tokens=600),
            make_record(prompt_id="p3", status="truncated", visible_tokens=0, reasoning_tokens=8192),
            make_record(prompt_id="p4", status="error", visible_tokens=0, reasoning_tokens=500),
        ]
        self.assertAlmostEqual(bench_metrics.reasoning_share(ok_mixed), 0.7, places=6)
        # (b) No ok records with tokens: denominator zero -> 0.0.
        zero_denom = [
            make_record(status="ok", visible_tokens=0, reasoning_tokens=0),
            make_record(prompt_id="p2", status="truncated", visible_tokens=0, reasoning_tokens=8192),
        ]
        self.assertEqual(bench_metrics.reasoning_share(zero_denom), 0.0)

    def test_arm_metrics_exact_keys_and_suspect_usage_strict_10_pp_boundary(self):
        """arm_metrics returns exactly 11 keys; suspect_usage is strict >10pp after rounding."""
        expected_keys = {"pairs_used", "excluded", "pooled_token_savings",
                         "pooled_char_savings", "mean_token_savings",
                         "per_cycle_token_savings", "reasoning_share_of_completion",
                         "token_char_divergence_pp", "suspect_usage",
                         "savings_vs_terse", "vs_terse_excluded"}

        def metrics(base_kw, arm_kw):
            pair = bench_metrics.Pair(
                1, make_record(**arm_kw), make_record(arm="vanilla", **base_kw))
            buckets = bench_common.new_counts(bench_common.BUCKET_KEYS)
            return bench_metrics.arm_metrics([pair], buckets, [pair.arm])

        # (a) 9.99 pp divergence: below the suspect threshold.
        m = metrics({"visible_tokens": 10000, "visible_chars": 10000},
                    {"visible_tokens": 5000, "visible_chars": 5999})
        self.assertEqual(set(m.keys()), expected_keys)
        self.assertFalse(m["suspect_usage"])
        # (b) Mathematically exact 10.0 pp (0.8 vs 0.7): must round to False,
        # catching binary64 drift and a non-strict >= comparison.
        m = metrics({"visible_tokens": 100, "visible_chars": 100},
                    {"visible_tokens": 20, "visible_chars": 30})
        self.assertEqual(set(m.keys()), expected_keys)
        self.assertFalse(m["suspect_usage"])
        # (c) 10.01 pp divergence: strictly above the threshold.
        m = metrics({"visible_tokens": 10000, "visible_chars": 10000},
                    {"visible_tokens": 5000, "visible_chars": 6001})
        self.assertEqual(set(m.keys()), expected_keys)
        self.assertTrue(m["suspect_usage"])
        # (d) No pairs at all: savings None, terse fields neutral.
        buckets = {"error": 1, "truncated": 0, "missing_pair": 0, "zero_baseline": 0}
        m = bench_metrics.arm_metrics([], buckets, [])
        self.assertEqual(set(m.keys()), expected_keys)
        self.assertFalse(m["suspect_usage"])
        self.assertEqual(m["pairs_used"], 0)
        self.assertEqual(m["token_char_divergence_pp"], 0.0)
        self.assertIsNone(m["pooled_token_savings"])
        self.assertIsNone(m["savings_vs_terse"])
        self.assertEqual(m["vs_terse_excluded"],
                         {"error": 0, "truncated": 0, "missing_pair": 0, "zero_baseline": 0})

    def test_build_summary_block_without_terse_and_pairs_total(self):
        """build_summary_block omits vanilla rows, leaves terse fields neutral, and totals pairs."""
        models = ["m-a", "m-b"]
        arms = ["vanilla", "counsel", "ephor"]
        records = {
            "m-a": {
                "vanilla": [
                    make_record(arm="vanilla", cycle=1, prompt_id="p1", visible_tokens=100),
                    make_record(arm="vanilla", cycle=1, prompt_id="p2", visible_tokens=100),
                    make_record(arm="vanilla", cycle=2, prompt_id="p3", visible_tokens=100),
                    make_record(arm="vanilla", cycle=2, prompt_id="p4", visible_tokens=100),
                ],
                # 2 usable pairs against m-a vanilla.
                "counsel": [
                    make_record(arm="counsel", cycle=1, prompt_id="p1"),
                    make_record(arm="counsel", cycle=1, prompt_id="p2"),
                ],
                # 1 usable pair.
                "ephor": [make_record(arm="ephor", cycle=2, prompt_id="p3")],
            },
            "m-b": {
                "vanilla": [
                    make_record(model="m-b", arm="vanilla", cycle=1, prompt_id="p1",
                                visible_tokens=100),
                ],
                # 1 usable pair.
                "counsel": [make_record(model="m-b", arm="counsel", cycle=1, prompt_id="p1")],
                # 1 usable pair.
                "ephor": [make_record(model="m-b", arm="ephor", cycle=1, prompt_id="p1")],
            },
        }
        run = bench_records.RunData("run-t22", Path("."), {}, models, arms, records,
                                    bench_common.new_counts(bench_common.WARNING_KEYS))
        block, pairs_total = bench_metrics.build_summary_block(run)
        # The baseline arm never appears as a row.
        self.assertNotIn("vanilla", block["m-a"])
        self.assertNotIn("vanilla", block["m-b"])
        # No terse arm in the run: terse fields stay neutral on every row.
        for model in models:
            for arm in ("counsel", "ephor"):
                row = block[model][arm]
                self.assertIsNone(row["savings_vs_terse"])
                self.assertEqual(row["vs_terse_excluded"],
                                 {"error": 0, "truncated": 0, "missing_pair": 0,
                                  "zero_baseline": 0})
        # 2 + 1 + 1 + 1 usable pairs across all rows.
        self.assertEqual(pairs_total, 5)

    def test_build_summary_block_with_terse_computes_vs_terse_and_excludes_terse_self(self):
        """With a terse arm, non-terse rows get savings_vs_terse; the terse row stays neutral."""
        arms = ["vanilla", "ephor", "terse"]
        # All records share model m-a; token counts per prompt set up
        # 2 usable terse pairs (p1, p2) and 2 excluded ones (p3 truncated, p4 zero tokens).
        def rec(arm, prompt_id, visible_tokens=50, status="ok"):
            return make_record(arm=arm, prompt_id=prompt_id, visible_tokens=visible_tokens,
                               status=status)
        records = {
            "m-a": {
                "vanilla": [
                    rec("vanilla", "p1", visible_tokens=400),
                    rec("vanilla", "p2", visible_tokens=600),
                    rec("vanilla", "p3", visible_tokens=400),
                    rec("vanilla", "p4", visible_tokens=400),
                ],
                "terse": [
                    rec("terse", "p1", visible_tokens=200),
                    rec("terse", "p2", visible_tokens=300),
                    # p3 non-ok: excluded from the terse pairing.
                    rec("terse", "p3", status="truncated"),
                    # p4 zero tokens: zero_baseline in the terse pairing.
                    rec("terse", "p4", visible_tokens=0),
                ],
                "ephor": [
                    rec("ephor", "p1", visible_tokens=120),
                    rec("ephor", "p2", visible_tokens=180),
                    rec("ephor", "p3", visible_tokens=100),
                    rec("ephor", "p4", visible_tokens=100),
                ],
            },
        }
        run = bench_records.RunData("run-t23", Path("."), {}, ["m-a"], arms, records,
                                    bench_common.new_counts(bench_common.WARNING_KEYS))
        block, _ = bench_metrics.build_summary_block(run)
        # ephor vs terse: pooled 1 - (120+180)/(200+300) = 0.4 over p1/p2 only.
        self.assertAlmostEqual(block["m-a"]["ephor"]["savings_vs_terse"], 0.4, places=6)
        # Exclusions from pairing ephor against terse: p3 missing, p4 zero baseline.
        self.assertEqual(block["m-a"]["ephor"]["vs_terse_excluded"],
                         {"error": 0, "truncated": 0, "missing_pair": 1, "zero_baseline": 1})
        # The terse arm never compares against itself.
        self.assertIsNone(block["m-a"]["terse"]["savings_vs_terse"])
        self.assertEqual(block["m-a"]["terse"]["vs_terse_excluded"],
                         {"error": 0, "truncated": 0, "missing_pair": 0, "zero_baseline": 0})

    def test_build_summary_block_model_with_no_vanilla_records(self):
        """A model with no usable vanilla baseline still gets a row with missing_pair exclusions."""
        ephor_records = [
            make_record(model="m-no-base", prompt_id="p1"),
            make_record(model="m-no-base", prompt_id="p2"),
        ]

        def build_run(models, arms, records):
            return bench_records.RunData("run-t24", Path("."), {}, models, arms, records,
                                         bench_common.new_counts(bench_common.WARNING_KEYS))

        # (a) No vanilla arm at all in the run.
        run = build_run(["m-no-base"], ["ephor"], {"m-no-base": {"ephor": ephor_records}})
        block, pairs_total = bench_metrics.build_summary_block(run)
        self.assertIn("m-no-base", block)
        row = block["m-no-base"]["ephor"]
        self.assertEqual(row["pairs_used"], 0)
        self.assertEqual(row["excluded"],
                         {"error": 0, "truncated": 0, "missing_pair": 2, "zero_baseline": 0})
        self.assertIsNone(row["pooled_token_savings"])
        self.assertIsNone(row["pooled_char_savings"])
        self.assertIsNone(row["mean_token_savings"])
        self.assertFalse(row["suspect_usage"])
        self.assertEqual(pairs_total, 0)
        # (b) Vanilla arm exists but holds no records.
        run = build_run(["m-no-base"], ["vanilla", "ephor"],
                        {"m-no-base": {"vanilla": [], "ephor": ephor_records}})
        block, pairs_total = bench_metrics.build_summary_block(run)
        self.assertIn("m-no-base", block)
        row = block["m-no-base"]["ephor"]
        self.assertEqual(row["pairs_used"], 0)
        self.assertEqual(row["excluded"],
                         {"error": 0, "truncated": 0, "missing_pair": 2, "zero_baseline": 0})
        self.assertIsNone(row["pooled_token_savings"])
        self.assertIsNone(row["pooled_char_savings"])
        self.assertIsNone(row["mean_token_savings"])
        self.assertFalse(row["suspect_usage"])
        self.assertEqual(pairs_total, 0)

    def test_build_summary_exact_ten_keys_arm_hashes_and_missing_meta_defaults(self):
        """build_summary emits exactly eleven top-level keys; meta fields default to None/{}. arm_order records non-baseline arms in discovery order."""
        def build_run(run_id, meta, models, arms, records):
            return bench_records.RunData(run_id, Path("."), meta, models, arms, records,
                                         bench_common.new_counts(bench_common.WARNING_KEYS))

        # (a) Full meta: arm entries with a string sha256 pass through; the
        # entry lacking sha256 ("bad") must be dropped entirely.
        run = build_run("run-a",
                        {"git_sha": "abc123", "cycles": 5, "date": "20261214", "max_tokens": 8192,
                         "arms": {"vanilla": {"sha256": "h1", "bytes": 28},
                                  "ephor": {"sha256": "h2"},
                                  "bad": {"bytes": 10}}},
                        ["m-a"], [], {"m-a": {}})
        summary = bench_summary.build_summary(run)
        # Exact eleven-key contract: no more, no fewer.
        self.assertEqual(set(summary),
                         {"schema_version", "run_id", "git_sha", "arm_hashes", "models",
                          "cycles", "date", "summary", "warnings", "pairs_total", "arm_order"})
        self.assertEqual(summary["schema_version"], "ephor-bench-summary/1")
        self.assertEqual(summary["run_id"], "run-a")
        self.assertEqual(summary["arm_hashes"], {"vanilla": "h1", "ephor": "h2"})
        self.assertEqual(summary["git_sha"], "abc123")
        self.assertEqual(summary["cycles"], 5)
        self.assertEqual(summary["date"], "20261214")
        self.assertEqual(summary["models"], ["m-a"])
        # arms=[] in the fixture run, so no non-baseline arms are recorded.
        self.assertEqual(summary["arm_order"], [])
        # (b) Empty meta: every meta-derived field falls back to None or {}.
        run = build_run("run-b", {}, ["m-a"], [], {"m-a": {}})
        summary = bench_summary.build_summary(run)
        self.assertIsNone(summary["git_sha"])
        self.assertIsNone(summary["cycles"])
        self.assertIsNone(summary["date"])
        self.assertEqual(summary["arm_hashes"], {})

    def test_dump_summary_bytes_sorted_rounded_lf_ascii_and_deterministic(self):
        """dump_summary_bytes: key order and bytes are input-order independent; rounding, LF-only, ASCII escapes."""
        # Same content in different insertion orders must serialize identically.
        d1 = {"z": 1 / 3, "a": -1e-9, "label": "café"}
        d2 = {"label": "café", "a": -1e-9, "z": 1 / 3}
        b1 = bench_summary.dump_summary_bytes(d1)
        b2 = bench_summary.dump_summary_bytes(d2)
        self.assertEqual(b1, b2)
        # LF line endings only; trailing newline present.
        self.assertNotIn(b"\r\n", b1)
        self.assertTrue(b1.endswith(b"\n"))
        # round_floats clamps the tiny negative to 0.0 and trims 1/3 to 6 places.
        self.assertIn(b'"a": 0.0', b1)
        self.assertIn(b'"z": 0.333333', b1)
        # ensure_ascii=True escapes the non-ASCII label.
        self.assertIn(b'caf\\u00e9', b1)
        # sort_keys=True fixes ordering: a < label < z.
        self.assertLess(b1.index(b'"a"'), b1.index(b'"label"'))
        self.assertLess(b1.index(b'"label"'), b1.index(b'"z"'))

    def test_aggregate_main_writes_only_summary_preserves_inputs_and_is_deterministic(self):
        """aggregate.main writes only summary.json, leaves inputs untouched, and is byte-deterministic."""
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            meta = {"git_sha": "deadbeef", "cycles": 1, "date": "20261215",
                    "arms": {"vanilla": {"sha256": "v1"}, "ephor": {"sha256": "e1"}}}
            # Two models, each with paired vanilla/ephor samples.
            model_lines = {
                "m-alpha": [
                    make_record_json(model="m-alpha", arm="vanilla", visible_tokens=100, visible_chars=400),
                    make_record_json(model="m-alpha", arm="ephor", visible_tokens=50, visible_chars=200,
                                     reasoning_tokens=50),
                    make_record_json(model="m-alpha", prompt_id="p2", arm="vanilla",
                                     visible_tokens=300, visible_chars=1200),
                    make_record_json(model="m-alpha", prompt_id="p2", arm="ephor",
                                     visible_tokens=270, visible_chars=600, reasoning_tokens=30),
                ],
                "m-beta": [
                    make_record_json(model="m-beta", arm="vanilla", visible_tokens=200, visible_chars=800),
                    make_record_json(model="m-beta", arm="ephor", visible_tokens=120, visible_chars=480),
                ],
            }
            run_dir = write_run_fixture(tmp, "run-1", meta, model_lines)
            # Stale summary from a previous aggregation must be overwritten.
            (run_dir / "summary.json").write_bytes(b'{"stale": true}\n')
            meta_bytes = (run_dir / "meta.json").read_bytes()
            alpha_bytes = (run_dir / "m-alpha" / "records.jsonl").read_bytes()
            beta_bytes = (run_dir / "m-beta" / "records.jsonl").read_bytes()

            def run_main():
                out = StringIO()
                with redirect_stdout(out):
                    code = aggregate.main(["--run", "run-1"], benchmarks_dir=tmp)
                return code, out.getvalue()

            code1, out1 = run_main()
            code2, out2 = run_main()
            self.assertEqual(code1, 0)
            self.assertEqual(code2, 0)
            self.assertIn("wrote", out1)
            self.assertIn("usable pairs", out1)
            summary_doc = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
            # Non-baseline arms in discovery order: vanilla first is dropped,
            # ephor is the only arm present.
            self.assertEqual(summary_doc["arm_order"], ["ephor"])
            # Exactly these files exist: inputs plus the one written summary.json.
            files = sorted(str(p.relative_to(run_dir)) for p in run_dir.rglob("*") if p.is_file())
            self.assertEqual(files, ["m-alpha/records.jsonl", "m-beta/records.jsonl",
                                     "meta.json", "summary.json"])
            # Input files are byte-identical to their pre-run snapshots.
            self.assertEqual((run_dir / "meta.json").read_bytes(), meta_bytes)
            self.assertEqual((run_dir / "m-alpha" / "records.jsonl").read_bytes(), alpha_bytes)
            self.assertEqual((run_dir / "m-beta" / "records.jsonl").read_bytes(), beta_bytes)
            # Repeat runs are byte-identical and replace the stale content.
            bytes_run1 = (run_dir / "summary.json").read_bytes()
            self.assertNotEqual(bytes_run1, b'{"stale": true}\n')
            _ = run_main()
            self.assertEqual(bytes_run1, (run_dir / "summary.json").read_bytes())

            parsed = json.loads(bytes_run1)
            self.assertEqual(parsed["pairs_total"], 3)
            alpha_ephor = parsed["summary"]["m-alpha"]["ephor"]
            self.assertEqual(alpha_ephor["pooled_token_savings"], 0.2)
            self.assertEqual(alpha_ephor["mean_token_savings"], 0.3)
            self.assertEqual(alpha_ephor["pooled_char_savings"], 0.5)
            self.assertEqual(alpha_ephor["token_char_divergence_pp"], 30.0)
            self.assertIs(alpha_ephor["suspect_usage"], True)
            self.assertEqual(alpha_ephor["reasoning_share_of_completion"], 0.2)
            beta_ephor = parsed["summary"]["m-beta"]["ephor"]
            self.assertEqual(beta_ephor["pooled_token_savings"], 0.4)
            self.assertIs(beta_ephor["suspect_usage"], False)

    def test_aggregate_main_fatal_errors_exit_2_without_writing_summary(self):
        """aggregate.main: missing-run, missing-meta, and corrupt-meta BenchError paths exit 2 with 'error:' + run id and write nothing; missing --run exits 2."""
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            # (b) Run with records but no meta.json -> meta load failure.
            no_meta = write_run_fixture(tmp, "no-meta", {}, {"m-a": [make_record_json(model="m-a")]})
            (no_meta / "meta.json").unlink()
            # (c) Run with undecodable meta.json.
            bad_meta = write_run_fixture(tmp, "bad-meta", {}, {})
            (bad_meta / "meta.json").write_bytes(b"{bad")
            # (a) nonexistent, (b) no-meta, (c) bad-meta: same failure contract.
            for name in ("missing-run", "no-meta", "bad-meta"):
                out, err = StringIO(), StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = aggregate.main(["--run", name], benchmarks_dir=tmp)
                self.assertEqual(code, 2, name)
                self.assertEqual(out.getvalue(), "", name)
                self.assertTrue(err.getvalue().startswith("error:"), name)
                self.assertIn(name, err.getvalue())
                self.assertFalse((tmp / "results" / name / "summary.json").is_file(), name)
            # (d) Missing required --run: argparse exits 2 via SystemExit.
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    aggregate.main([], benchmarks_dir=tmp)
            self.assertEqual(ctx.exception.code, 2)

    def test_aggregate_subprocess_runs_from_external_cwd(self):
        """aggregate.py as a subprocess resolves results/ next to the script, independent of cwd/PYTHONPATH."""
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            # Regular file copies (never symlinks) of every benchmarks/*.py module.
            bench = tmp / "bench"
            bench.mkdir()
            for src in (BENCHMARKS_DIR).glob("*.py"):
                shutil.copy2(src, bench / src.name)
            meta = {"cycles": 1, "arms": {"vanilla": {"sha256": "v1"}, "ephor": {"sha256": "e1"}}}
            write_run_fixture(bench, "sub-run", meta, {
                "m-s": [
                    make_record_json(model="m-s", arm="vanilla", visible_tokens=100, visible_chars=400),
                    make_record_json(model="m-s", arm="ephor", visible_tokens=50, visible_chars=200),
                ],
            })
            # External cwd: proves the script root comes from its own location.
            elsewhere = tmp / "elsewhere"
            elsewhere.mkdir()
            # Strip PYTHONPATH so imports resolve only via the script's own directory.
            clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
            proc = subprocess.run(
                [sys.executable, str(bench / "aggregate.py"), "--run", "sub-run"],
                cwd=elsewhere, env=clean_env, capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(proc.stderr, "")
            summary_path = bench / "results" / "sub-run" / "summary.json"
            self.assertTrue(summary_path.is_file())
            self.assertEqual(json.loads(summary_path.read_text(encoding="utf-8"))["run_id"], "sub-run")

if __name__ == "__main__":
    unittest.main()