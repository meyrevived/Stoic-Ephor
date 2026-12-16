"""Reads benchmarks/published-runs.txt, loads the published summaries and enforces the publish gate."""

from dataclasses import dataclass
from pathlib import Path

from bench_common import BUCKET_KEYS, BenchError, validate_run_id
from bench_summary import load_summary, summary_arms, summary_models

def read_published_runs(path: Path) -> tuple[list[str], str | None]:
    """Read the publish list at ``path``.

    Parses one run id per line; ``'#'`` starts a comment (full-line and
    trailing inline), blank lines are skipped, duplicate ids are deduplicated
    keeping first appearance. The last non-comment line is the "latest" run,
    even if it duplicates an earlier line.

    Args:
        path: Path to the published-runs.txt file.

    Returns:
        A tuple ``(unique, latest)`` where ``unique`` is the list of unique
        run ids in first-appearance order and ``latest`` is the last listed
        run id, or ``None`` if no run id is listed.

    Raises:
        BenchError: If ``path`` exists but cannot be read or decoded.
        A missing file is not an error: it yields ``([], None)``.
    """
    # Missing file means an empty publish list, not an error.
    if not path.is_file():
        return [], None
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise BenchError(f"cannot read {path}: {exc}")

    # Strip full-line and trailing inline '#' comments; skip blank lines.
    listed = [stripped for line in text.splitlines()
              if (stripped := line.split("#", 1)[0].strip()) != ""]
    # Every listed id must be a safe path component; line numbers aid the fix.
    for index, run_id in enumerate(listed, start=1):
        try:
            validate_run_id(run_id)
        except BenchError as exc:
            raise BenchError(f"{path}: line {index}: {exc}") from exc

    # Deduplicate, preserving first-appearance order.
    unique: list[str] = []
    for run_id in listed:
        if run_id not in unique:
            unique.append(run_id)

    # Last non-comment line wins for "latest", even if it duplicates an earlier line.
    return unique, (listed[-1] if listed else None)

@dataclass(frozen=True, slots=True)

class RunSummary:
    """One published run's validated summary document.

    Pairs a run id with its loaded ephor-bench-summary/1 document so
    downstream chart rendering keeps both together immutably.

    Attributes:
        run_id: The run identifier as listed in published-runs.txt.
        summary: The validated summary dict for that run.
    """

    run_id: str
    summary: dict

def load_published_summaries(benchmarks_dir: Path, run_ids: list[str]) -> list[RunSummary]:
    """Load the summary document for every run id in ``run_ids``.

    Args:
        benchmarks_dir: Repository benchmarks directory containing
            ``results/<run_id>/summary.json`` files.
        run_ids: Run ids to load, in publish-list order.

    Returns:
        A list of :class:`RunSummary`, one per input run id, in the same
        order as ``run_ids``.

    Raises:
        BenchError: If any summary is missing, unreadable, or fails schema
            validation; the error names the offending run.
    """
    # Order-preserving comprehension: load_summary either returns a validated
    # document or raises BenchError, which propagates unchanged.
    return [RunSummary(run_id=run_id, summary=load_summary(benchmarks_dir, run_id))
            for run_id in run_ids]

def check_publish_gate(runs: list[RunSummary]) -> None:
    """Refuse to render published runs containing excluded samples.

    Args:
        runs: Loaded published run summaries to gate.

    Returns:
        None when every model/arm metrics block across all runs has a
        zero total across the excluded buckets.

    Raises:
        BenchError: When any run has an excluded sample; the message lists
            every offending run/model/arm with all four bucket counts.
    """
    offenders: list[str] = []

    # Offender collection: sweep every run, model, arm; skip model/arm
    # combinations absent from the summary (asymmetric arms are not errors).
    for run in runs:
        for model in summary_models(run.summary):
            for arm in summary_arms(run.summary):
                metrics = run.summary["summary"][model].get(arm)
                if metrics is None:
                    continue
                buckets = metrics["excluded"]
                if sum(buckets[key] for key in BUCKET_KEYS) > 0:
                    offenders.append(
                        f"  run '{run.run_id}' model '{model}' arm '{arm}': "
                        + " ".join(f"{key}={buckets[key]}" for key in BUCKET_KEYS)
                    )

    # Gate decision: clean means renderable; any offender aborts render.
    if not offenders:
        return None
    # Render path only — run_check() never calls this.
    raise BenchError(
        "refusing to render: published runs contain excluded samples; "
        "re-run the failed calls, re-aggregate, or unpublish the run:\n"
        + "\n".join(offenders)
    )