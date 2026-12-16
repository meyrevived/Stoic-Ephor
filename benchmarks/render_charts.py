"""Rewrites the README benchmark blocks and the SVG charts from the published summaries. Stdlib only."""

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

from bench_common import EMPTY_BLOCK_TEXT, EXIT_DIFF, EXIT_ERROR, EXIT_OK, BenchError
from bench_publish import (
    RunSummary,
    check_publish_gate,
    load_published_summaries,
    read_published_runs,
)
from bench_readme import (
    CHART_END,
    CHART_START,
    TABLE_END,
    TABLE_START,
    detect_newline,
    block_span,
    extract_block,
    replace_block,
    unified_block_diff,
)
from bench_svg import DARK_PALETTE, LIGHT_PALETTE, chart_data, render_chart_svg
from bench_table import build_chart_block, build_table_block

# Repo-relative POSIX destinations for the rendered SVG charts; kept as plain
# strings so RenderPlan.svgs keys stay platform-independent.
LIGHT_SVG_PATH: str = "benchmarks/assets/savings-light.svg"
DARK_SVG_PATH: str = "benchmarks/assets/savings-dark.svg"

# Escape backslashes and all str.splitlines() line-break characters so two
# distinct raw marker spans can never collapse to identical line lists.
_RAW_DIFF_ESCAPES: dict[int, str] = str.maketrans({
    "\\": "\\\\",
    "\r": "\\r",
    "\n": "\\n\n",
    "\x0b": "\\x0b",
    "\x0c": "\\x0c",
    "\x1c": "\\x1c",
    "\x1d": "\\x1d",
    "\x1e": "\\x1e",
    "\x85": "\\x85",
    "\u2028": "\\u2028",
    "\u2029": "\\u2029",
})

@dataclass(frozen=True, slots=True)

class RenderPlan:
    """Everything a render pass computes, before anything is written.

    Attributes:
        runs: published run summaries in first-appearance published-runs.txt
            order; empty when nothing is published.
        latest_run_id: run id of the last non-comment listed line in
            published-runs.txt (may equal an earlier entry in runs); None in
            the empty state.
        table_block: LF-joined markdown table block, or EMPTY_BLOCK_TEXT in
            the empty state, no trailing newline.
        chart_block: LF-joined <picture> block, or EMPTY_BLOCK_TEXT in the
            empty state, no trailing newline.
        readme_bytes: full updated README.md bytes, blocks replaced in place.
        svgs: repo-relative POSIX path -> SVG bytes; empty dict in the empty state.
    """

    runs: list[RunSummary]
    latest_run_id: str | None
    table_block: str
    chart_block: str
    readme_bytes: bytes
    svgs: dict[str, bytes]

def build_render_plan(repo_root: Path) -> RenderPlan:
    """Compute the full render plan for README and charts; write and create nothing.

    Parameters:
        repo_root: Repository root directory holding README.md and benchmarks/.

    Returns:
        RenderPlan containing the computed README bytes and SVG payloads.

    Raises:
        BenchError: When published-runs.txt is unreadable/non-UTF-8; when a
            published summary.json is missing, unreadable, malformed, or has
            an unsupported schema_version; when README.md is unreadable or
            non-UTF-8; or when any required benchmark marker pair is missing
            or reversed.
    """
    benchmarks_dir = repo_root / "benchmarks"
    run_ids, latest_run_id = read_published_runs(benchmarks_dir / "published-runs.txt")
    runs = load_published_summaries(benchmarks_dir, run_ids)

    if not runs:
        # Empty state : no runs published, so both README
        # blocks carry the placeholder text and no SVG bytes are produced.
        table_block = EMPTY_BLOCK_TEXT
        chart_block = EMPTY_BLOCK_TEXT
        svgs: dict[str, bytes] = {}
    else:
        # The chart renders only the last-listed run; the table covers all runs.
        latest = next(run for run in runs if run.run_id == latest_run_id)
        data = chart_data(latest)
        table_block = build_table_block(runs)
        chart_block = build_chart_block(latest.run_id)
        svgs = {
            LIGHT_SVG_PATH: render_chart_svg(data, LIGHT_PALETTE),
            DARK_SVG_PATH: render_chart_svg(data, DARK_PALETTE),
        }

    readme_path = repo_root / "README.md"
    try:
        text = readme_path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise BenchError(f"cannot read {readme_path}: {exc}") from exc

    # Replace both blocks using the README's own newline style; bytes outside
    # the markers are preserved verbatim.
    newline = detect_newline(text)
    text = replace_block(text, TABLE_START, TABLE_END, table_block, newline)
    text = replace_block(text, CHART_START, CHART_END, chart_block, newline)

    return RenderPlan(
        runs=runs,
        latest_run_id=latest_run_id,
        table_block=table_block,
        chart_block=chart_block,
        readme_bytes=text.encode("utf-8"),
        svgs=svgs,
    )

def write_outputs(plan: RenderPlan, repo_root: Path) -> list[str]:
    """Write the rendered README and chart assets to the repo; return what was written.

    Rewrites README.md from ``plan.readme_bytes`` and every SVG in
    ``plan.svgs`` under ``benchmarks/assets/``, returning the repo-relative
    paths actually written, in write order (README first, then SVGs in
    sorted-path order).

    Parameters:
        plan: RenderPlan holding the README bytes and SVG payloads to write.
        repo_root: Repository root directory to write into.

    Returns:
        Repo-relative paths written, in write order, starting with "README.md".

    Raises:
        BenchError: from ``check_publish_gate`` when any run carries excluded
            samples — raised BEFORE any file or directory write, so a gated
            repo never receives a partial README/SVG update. Also raised when
            writing README.md or the SVGs fails.
    """
    # Gate first: excluded samples abort the write path before the
    # README or any asset directory is touched.
    check_publish_gate(plan.runs)

    try:
        (repo_root / "README.md").write_bytes(plan.readme_bytes)
    except OSError as exc:
        raise BenchError(f"cannot write {repo_root / 'README.md'}: {exc}") from exc
    written = ["README.md"]

    if plan.svgs:
        # Empty state: with no published runs there are no SVGs, so
        # the assets directory is neither created nor touched.
        try:
            (repo_root / "benchmarks" / "assets").mkdir(parents=True, exist_ok=True)
            # Deterministic order: SVGs are written in sorted-path order.
            for rel_path in sorted(plan.svgs):
                (repo_root / rel_path).write_bytes(plan.svgs[rel_path])
        except OSError as exc:
            raise BenchError(
                f"cannot write benchmark assets under {repo_root / 'benchmarks' / 'assets'}: {exc}"
            ) from exc
        written += sorted(plan.svgs)

    return written

def run_check(plan: RenderPlan, repo_root: Path) -> int:
    """Compare the repo's published artifacts against the render plan; report drift.

    Read-only check mode: compares the README's table/chart blocks and
    every SVG in ``plan.svgs`` against what ``build_render_plan`` would write.
    Prints "0" and returns ``EXIT_OK`` when everything is in sync; otherwise
    prints each unified diff line (and any differing SVG paths) and returns
    ``EXIT_DIFF``. Writes and creates nothing. Never calls
    ``check_publish_gate`` — the gate is render-path only, so check
    mode reports drift (exit 1) even on a gated repo. Both the raw
    marker-span bytes (including framing newlines and intra-block EOLs)
    and the SVG bytes are compared read-only against the plan.

    Parameters:
        plan: RenderPlan holding the expected blocks and SVG payloads.
        repo_root: Repository root directory to read from.

    Returns:
        ``EXIT_OK`` when in sync, ``EXIT_DIFF`` when drifted.

    Raises:
        BenchError: If README.md or an existing SVG file cannot be read, or
            README.md is not valid UTF-8; from ``block_span`` /
            ``extract_block`` if called directly on a README missing or
            reversing a marker pair.
    """
    try:
        text = (repo_root / "README.md").read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise BenchError(f"cannot read {repo_root / 'README.md'}: {exc}") from exc
    newline = detect_newline(text)
    lines: list[str] = []

    # Read-only comparison loop: diff each README block against its generated
    # counterpart; drift accumulates diff lines without touching the file.
    # Raw spans are compared first so framing-newline and intra-block EOL
    # drift is caught even when the normalized bodies match.
    for label, start, end, generated in (
        ("BENCHMARK-TABLE", TABLE_START, TABLE_END, plan.table_block),
        ("BENCHMARK-CHART", CHART_START, CHART_END, plan.chart_block),
    ):
        open_at, close_at = block_span(text, start, end)
        raw_on_disk = text[open_at:close_at]
        raw_generated = newline + generated.replace("\n", newline) + newline
        if raw_on_disk != raw_generated:
            on_disk = extract_block(text, start, end)
            diff = unified_block_diff(label, on_disk, generated) if on_disk != generated else []
            if not diff:
                # Normalized body matches or differs only by non-LF line breaks that
                # str.splitlines() treats like \n; escape all line breaks so the diff
                # is always non-empty.
                diff = unified_block_diff(
                    label,
                    raw_on_disk.translate(_RAW_DIFF_ESCAPES),
                    raw_generated.translate(_RAW_DIFF_ESCAPES),
                )
            lines += diff

    # Empty state: plan.svgs is {} with no published runs, so any
    # pre-existing SVG on disk is ignored completely — only files the plan
    # would produce participate in the comparison.
    differing = []
    for rel_path in sorted(plan.svgs):
        path = repo_root / rel_path
        try:
            current = path.read_bytes() if path.is_file() else None
        except OSError as exc:
            raise BenchError(f"cannot read {path}: {exc}") from exc
        if current != plan.svgs[rel_path]:
            differing.append(rel_path)
    if differing:
        lines.append("differing SVGs: " + ", ".join(differing))

    # In-sync contract: exact "0" output paired with EXIT_OK.
    if not lines:
        print("0")
        return EXIT_OK
    for line in lines:
        print(line)
    return EXIT_DIFF

def main(argv: list[str] | None = None, repo_root: Path | None = None) -> int:
    """Command-line entry point: render or check the README blocks and SVG charts.

    Parses ``--check`` and runs the render pipeline against the published run
    summaries. Parameters: ``argv`` defaults to ``sys.argv[1:]``; ``repo_root``
    defaults to the repo root derived from this module's path (parent of the
    ``benchmarks`` directory), so the script works from anywhere in the repo.
    Returns ``EXIT_OK`` (0) on a successful write or an in-sync check,
    ``EXIT_DIFF`` (1) when ``--check`` finds drift, ``EXIT_ERROR`` (2) on any
    ``BenchError``. This is the ONLY place ``BenchError`` is caught: it prints
    ``error: <message>`` to stderr and returns ``EXIT_ERROR``; nothing else
    swallows exceptions.

    Raises:
        SystemExit: From ``argparse`` on ``--help`` (code 0) or invalid CLI
            arguments (code 2).
    """
    parser = argparse.ArgumentParser(
        prog="render_charts.py",
        description="Rewrite the README benchmark blocks and the SVG charts from the published run summaries.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="write nothing; exit 1 and print what differs from the generated output",
    )
    args = parser.parse_args(argv)

    # Default: repo root is the parent of the benchmarks directory holding
    # this module, so `python3 benchmarks/render_charts.py` works from
    # anywhere regardless of the caller's cwd.
    if repo_root is None:
        repo_root = Path(__file__).resolve().parent.parent

    try:
        plan = build_render_plan(repo_root)
        # --check: write nothing; run_check prints "0" or the drift lines
        # and returns the matching exit code.
        if args.check:
            return run_check(plan, repo_root)
        for rel_path in write_outputs(plan, repo_root):
            # Report each file written as a repo-relative POSIX path.
            print(f"wrote {rel_path}")
        # Empty state: with no published runs the README blocks
        # hold the placeholder line and no SVG is written.
        if not plan.runs:
            # Empty-state notice: no SVGs were written, only the placeholder
            # blocks — say so plainly for the operator running the CLI.
            print("no published runs: README blocks hold the placeholder line, no SVG written")
        return EXIT_OK
    except BenchError as exc:
        # The single BenchError handler: surfaced as `error: <message>`
        # on stderr with exit code 2.
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR

if __name__ == "__main__":
    raise SystemExit(main())