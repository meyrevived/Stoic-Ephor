"""Aggregates one benchmark run into benchmarks/results/<run-id>/summary.json. Stdlib only."""

import argparse
import sys
from pathlib import Path

from bench_common import EXIT_ERROR, EXIT_OK, BenchError
from bench_records import load_run
from bench_summary import build_summary, dump_summary_bytes

def main(argv: list[str] | None = None, benchmarks_dir: Path | None = None) -> int:
    """CLI entry point: aggregate one run's records into its summary.json.

    Parameters:
        argv: command-line arguments (defaults to sys.argv[1:] via argparse).
        benchmarks_dir: root containing ``results/``; when None it defaults to
            the directory holding this script.

    Returns:
        EXIT_OK (0) when summary.json was written, EXIT_ERROR (2) on any
        BenchError (bad/unknown run id, malformed meta.json or arms.json,
        unreadable files). Malformed JSONL record lines are skipped and
        counted in warnings.bad_lines rather than raising BenchError.

    Behavior:
        Writes exactly one file, ``benchmarks/results/<run-id>/summary.json``.
        On ``BenchError`` nothing is written and ``error: <message>`` goes to stderr.

    Raises:
        SystemExit: From ``argparse`` on ``--help`` (code 0) or invalid/missing
            CLI arguments such as omitted ``--run`` (code 2).
        OSError: If writing ``summary.json`` fails (or on unexpected filesystem
            I/O errors outside ``BenchError`` handling).
    """
    # argparse setup: single required --run option naming the run id.
    parser = argparse.ArgumentParser(
        prog="aggregate.py",
        description="Aggregate one benchmark run into its summary.json.",
    )
    parser.add_argument("--run", required=True, metavar="RUN_ID", help="run id under benchmarks/results/")
    args = parser.parse_args(argv)

    # benchmarks_dir default: the directory containing this script, so the
    # CLI resolves ``results/`` relative to the repo layout when not injected.
    root = benchmarks_dir if benchmarks_dir is not None else Path(__file__).resolve().parent

    try:
        run = load_run(root, args.run)
        summary = build_summary(run)
        # The write: the only file this script ever writes.
        out_path = run.run_dir / "summary.json"
        out_path.write_bytes(dump_summary_bytes(summary))
        print(f"wrote {out_path} ({summary['pairs_total']} usable pairs)")
        return EXIT_OK
    # Error handler: BenchError only here in main(); message to stderr, exit 2.
    except BenchError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR

if __name__ == "__main__":
    raise SystemExit(main())