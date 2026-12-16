"""The ephor-bench-summary/1 document: build it, write it, read it back."""

import json
from pathlib import Path

from bench_common import SCHEMA_VERSION, BenchError, round_floats
from bench_metrics import build_summary_block
from bench_records import RunData

def build_summary(run: RunData) -> dict:
    """Assemble the complete summary document for one run.

    run: a loaded RunData carrying meta, models, records, and warnings.
    Returns a dict with exactly eleven top-level keys: schema_version,
    run_id, git_sha, arm_hashes, models, cycles, date, summary,
    warnings, pairs_total, arm_order. arm_order carries the non-baseline
    arms in discovery order so renderers honour it without arms.json.
    Missing cycles/date default to None and otherwise pass through
    verbatim; non-string git_sha falls back to None; non-dict arms
    falls back to {} and arm entries lacking a string sha256 are dropped.
    Raises KeyError (from build_summary_block) if run.records is missing
    a declared model or arm.
    """
    # Summary metrics block plus the total number of paired samples.
    block, pairs_total = build_summary_block(run)

    # Extract arm hashes only from dict-shaped meta arm entries carrying
    # a string sha256; skip any malformed entries entirely.
    meta_arms = run.meta.get("arms")
    arm_hashes = (
        {
            name: info["sha256"]
            for name, info in meta_arms.items()
            if isinstance(info, dict) and isinstance(info.get("sha256"), str)
        }
        if isinstance(meta_arms, dict)
        else {}
    )

    # git_sha passes through only when a string; otherwise None.
    git_sha_value = run.meta.get("git_sha")
    git_sha = git_sha_value if isinstance(git_sha_value, str) else None

    # Non-baseline arms in discovery order carry through to the summary.
    arm_order = [arm for arm in run.arms if arm != "vanilla"]

    # Exact eleven-key assembly: no additional top-level keys may exist.
    return {
        "arm_order": arm_order,
        "schema_version": SCHEMA_VERSION,
        "run_id": run.run_id,
        "git_sha": git_sha,
        "arm_hashes": arm_hashes,
        "models": list(run.models),
        "cycles": run.meta.get("cycles", None),
        "date": run.meta.get("date", None),
        "summary": block,
        "warnings": dict(run.warnings),
        "pairs_total": pairs_total,
    }

def dump_summary_bytes(summary: dict) -> bytes:
    """Serialize a summary document to deterministic UTF-8 bytes.

    summary: the dict produced by build_summary.
    Returns bytes of the JSON text: sorted keys, 2-space indent, ASCII
    escapes, floats pre-rounded via round_floats, one trailing newline.
    Byte-identical across repeat runs for identical input.
    Raises TypeError (from json.dumps) on non-JSON-serializable values or
    incomparable dict keys under sort_keys=True, RecursionError (from
    round_floats) on circular references in dicts/lists, or ValueError
    (from json.dumps) on circular references routed through a non-dict/list
    container such as a tuple.
    """
    # Deterministic serialization: sorted keys fix ordering, indent=2 fixes
    # layout, ensure_ascii=True avoids encoding variance, round_floats
    # removes float-representation drift.
    text = json.dumps(
        round_floats(summary),
        sort_keys=True,
        indent=2,
        ensure_ascii=True,
        separators=(",", ": "),
    )
    # Exactly one trailing newline, UTF-8 encoded.
    return (text + "\n").encode("utf-8")

def load_summary(benchmarks_dir: Path, run_id: str) -> dict:
    """Load and validate a published summary.json for one run.

    benchmarks_dir: the benchmarks directory containing results/<run_id>/.
    run_id: the published run identifier.
    Returns the parsed summary dict, already validated for schema_version.
    Raises BenchError when the file is missing ("published run '<run_id>':
    summary.json not found at <path>; run: python3 benchmarks/aggregate.py
    --run <run_id>"), unreadable or malformed JSON ("... cannot read
    <path>: <exc>"), not a JSON object ("... is not a JSON object"),
    or carrying an unsupported schema_version ("... summary schema_version
    is '<found>', supported is '<SCHEMA_VERSION>'").
    """
    path = benchmarks_dir / "results" / run_id / "summary.json"

    # Missing artifact: point the operator at the publishing command.
    if not path.is_file():
        raise BenchError(
            f"published run '{run_id}': summary.json not found at {path};"
            f" run: python3 benchmarks/aggregate.py --run {run_id}"
        )

    # Read + parse errors (I/O, encoding, JSON syntax) collapse into one
    # BenchError carrying the underlying exception text.
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BenchError(
            f"published run '{run_id}': cannot read {path}: {exc}"
        ) from exc

    # Top level must be a JSON object; arrays/scalars are rejected.
    if not isinstance(data, dict):
        raise BenchError(
            f"published run '{run_id}': {path} is not a JSON object"
        )

    # Schema check: refuse documents written under a different contract.
    found = data.get("schema_version")
    if found != SCHEMA_VERSION:
        raise BenchError(
            f"published run '{run_id}': summary schema_version is '{found}',"
            f" supported is '{SCHEMA_VERSION}'"
        )

    return data

def summary_models(summary: dict) -> list[str]:
    """List the model names present in a summary's metrics block.

    summary: a loaded summary document (as returned by load_summary).
    Returns the model keys of summary["summary"], sorted alphabetically —
    the deterministic rendered order. Returns [] when "summary" is absent
    or empty; raises TypeError if summary["summary"] is not iterable
    (e.g. None).
    """
    return sorted(summary.get("summary", {}))

def summary_arms(summary: dict) -> list[str]:
    """List the distinct arm names present in a summary's metrics block.

    summary: a loaded summary document (as returned by load_summary).
    Returns the arm order recorded by the aggregator when present,
    filtered to arms that appear in at least one per-model metrics block;
    any arms present in the block but absent from the recorded order are
    appended sorted. Falls back to the alphabetical union when the summary
    carries no arm_order (hand-built fixtures). Returns [] when "summary"
    is absent or empty.
    """
    present = {arm for arms in summary.get("summary", {}).values() for arm in arms}
    recorded = summary.get("arm_order")
    if isinstance(recorded, list):
        ordered = [arm for arm in recorded if isinstance(arm, str) and arm in present]
        return ordered + sorted(present - set(ordered))
    return sorted(present)