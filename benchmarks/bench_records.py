"""Reads benchmark run records and discovers the run's models and arms."""

import json
from dataclasses import dataclass
from pathlib import Path

from bench_common import BASELINE_ARM, WARNING_KEYS, BenchError, new_counts, validate_run_id

REQUIRED_RECORD_KEYS: frozenset[str] = frozenset(
    {"model", "cycle", "prompt_id", "arm", "status"}
)

@dataclass(frozen=True, slots=True)
class Record:
    """One benchmark run record parsed from a JSONL file.

    Attributes:
        model: Model name that produced the record.
        cycle: Run cycle number.
        prompt_id: Identifier of the prompt executed.
        arm: Experiment arm label.
        status: Completion status of the run.
        visible_tokens: Count of visible output tokens (0 when absent).
        reasoning_tokens: Count of reasoning tokens (0 when absent).
        visible_chars: Count of visible output characters (0 when absent).
    """

    model: str
    cycle: int
    prompt_id: str
    arm: str
    status: str
    visible_tokens: int
    reasoning_tokens: int
    visible_chars: int

def as_int(value: object) -> int:
    """Coerce a JSON value to an int.

    Parameters:
        value: Value from a decoded JSON record; may be None.

    Returns:
        0 when value is None, otherwise int(value).

    Raises:
        TypeError: When value is not numeric-convertible.
        ValueError: When value is a string invalid as an int or NaN.
        OverflowError: When value is an infinite float (e.g. JSON Infinity, -Infinity, or 1e999).
    """
    # Absent optional fields count as zero.
    if value is None:
        return 0
    return int(value)

def record_from_obj(obj: object) -> Record | None:
    """Build a Record from a decoded JSON value.

    Parameters:
        obj: Decoded JSON value from one records-file line.

    Returns:
        The Record, or None when obj is not a dict, is missing any
        required key, or has a numeric field (cycle, visible_tokens,
        reasoning_tokens, visible_chars) that cannot be coerced to a
        finite int.
    """
    # Only JSON objects can be records.
    if not isinstance(obj, dict):
        return None
    # Every required key must be present.
    if not REQUIRED_RECORD_KEYS.issubset(obj):
        return None
    # Type coercion failures make the line bad, not fatal.
    try:
        return Record(
            model=str(obj["model"]),
            cycle=int(obj["cycle"]),
            prompt_id=str(obj["prompt_id"]),
            arm=str(obj["arm"]),
            status=str(obj["status"]),
            visible_tokens=as_int(obj.get("visible_tokens")),
            reasoning_tokens=as_int(obj.get("reasoning_tokens")),
            visible_chars=as_int(obj.get("visible_chars")),
        )
    except (TypeError, ValueError, OverflowError):
        return None

def read_records_file(path: Path) -> tuple[list[Record], int]:
    """Read a JSONL records file.

    Parameters:
        path: Path to the records file, one JSON object per line.

    Returns:
        Tuple of the parsed records and the count of skipped bad lines
        (invalid UTF-8, invalid JSON, non-record objects).

    Raises:
        BenchError: When the file cannot be opened or read.
    """
    records: list[Record] = []
    bad_lines = 0
    try:
        with open(path, "rb") as handle:
            for raw in handle:
                # Undecodable bytes count as bad lines.
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    bad_lines += 1
                    continue
                text = text.strip()
                if text == "":
                    continue
                # Unparseable JSON counts as a bad line.
                try:
                    obj = json.loads(text)
                except json.JSONDecodeError:
                    bad_lines += 1
                    continue
                record = record_from_obj(obj)
                if record is None:
                    bad_lines += 1
                    continue
                records.append(record)
    except OSError as exc:
        raise BenchError(f"cannot read records file {path}: {exc}") from exc
    return records, bad_lines

def model_record_files(run_dir: Path) -> list[tuple[str, Path]]:
    """Discover model directories holding a records file under a run directory.

    Parameters:
        run_dir: Directory containing one subdirectory per model.

    Returns:
        Sorted list of (model_name, records_path) pairs for every
        subdirectory that contains a records.jsonl file.
    """
    found: list[tuple[str, Path]] = []
    # Deterministic order: iterate children sorted by name.
    for child in sorted(run_dir.iterdir(), key=lambda p: p.name):
        # Only subdirectories with a records.jsonl are models.
        if child.is_dir() and (child / "records.jsonl").is_file():
            found.append((child.name, child / "records.jsonl"))
    return found

def meta_model_keys(meta: dict) -> list[str] | None:
    """Extract the model key allowlist from run metadata.

    Parameters:
        meta: Decoded run metadata object.

    Returns:
        List of model keys when metadata declares models, else None.
        Accepts a list of strings or a list of objects with a "key" field;
        entries of any other shape are skipped.
    """
    raw = meta.get("models")
    # Missing, non-list, or empty declarations mean no allowlist.
    if not isinstance(raw, list) or raw == []:
        return None
    keys: list[str] = []
    for item in raw:
        # Strings pass through; objects contribute their "key" field.
        if isinstance(item, str):
            keys.append(item)
        elif isinstance(item, dict) and isinstance(item.get("key"), str):
            keys.append(item["key"])
    return keys if keys != [] else None

def known_models(dir_names: list[str], meta: dict) -> list[str]:
    """Return the models to report, sorted by name.

    Parameters:
        dir_names: Model directory names found on disk.
        meta: Decoded run metadata object.

    Returns:
        All directory names when no allowlist is declared, otherwise the
        sorted intersection of directory names and allowed keys.
    """
    allowed = meta_model_keys(meta)
    # Without an allowlist, every discovered model counts.
    if allowed is None:
        return sorted(dir_names)
    return sorted(name for name in dir_names if name in set(allowed))

def known_arms(benchmarks_dir: Path, meta: dict, observed: set[str]) -> list[str]:
    """Return the known arm names (including baseline when present) in discovery order.

    Parameters:
        benchmarks_dir: Repository benchmarks directory, may hold arms.json.
        meta: Decoded run metadata object.
        observed: Arm names seen in records.

    Returns:
        When arms.json exists, its entries' order is preserved. Otherwise the
        baseline arm leads (if known) and remaining arms follow sorted.

    Raises:
        BenchError: When arms.json is unreadable or malformed.
    """
    arms_path = benchmarks_dir / "arms.json"
    # arms.json, when present, is authoritative and fixes the order.
    if arms_path.is_file():
        try:
            data = json.loads(arms_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BenchError(f"cannot read {arms_path}: {exc}")
        entries = data.get("arms") if isinstance(data, dict) else None
        if not isinstance(entries, list):
            raise BenchError(f"{arms_path}: expected an object with an 'arms' array")
        # Entries are objects with "name" or plain strings; others drop out.
        names = [
            e["name"] if isinstance(e, dict) and isinstance(e.get("name"), str) else e
            for e in entries
            if isinstance(e, (dict, str))
        ]
        return [n for n in names if isinstance(n, str)]
    # Fallback order: arms declared in metadata plus observed ones.
    meta_arms = meta.get("arms")
    declared = set(meta_arms) if isinstance(meta_arms, dict) else set()
    everything = declared | observed
    # Baseline first, everything else sorted after it.
    rest = sorted(name for name in everything if name != BASELINE_ARM)
    return ([BASELINE_ARM] if BASELINE_ARM in everything else []) + rest

def load_meta(run_dir: Path, run_id: str) -> dict:
    """Load a run's meta.json.

    Parameters:
        run_dir: Run results directory.
        run_id: Run identifier, used in error messages.

    Returns:
        Decoded metadata object.

    Raises:
        BenchError: When the run directory or meta.json is missing,
        unreadable, or does not decode to a JSON object.
    """
    # Missing run directory is fatal.
    if not run_dir.is_dir():
        raise BenchError(f"run '{run_id}': run directory not found: {run_dir}")
    path = run_dir / "meta.json"
    # Missing metadata file is fatal.
    if not path.is_file():
        raise BenchError(f"run '{run_id}': meta.json not found at {path}")
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BenchError(f"run '{run_id}': cannot read {path}: {exc}")
    # Any top-level shape other than an object is unusable downstream.
    if not isinstance(meta, dict):
        raise BenchError(f"run '{run_id}': {path} is not a JSON object")
    return meta

def group_records(
    records: list[Record], models: list[str], arms: list[str], warnings: dict[str, int]
) -> dict[str, dict[str, list[Record]]]:
    """Group records by model and arm, resolving duplicates.

    Parameters:
        records: Records in file order.
        models: Known model names.
        arms: Known arm names, fixing inner group order.
        warnings: Mutable warning counters; unknown_model, unknown_arm,
        and duplicates are incremented as encountered.

    Returns:
        Mapping model -> arm -> records, with every known model and arm
        present (possibly an empty list). Records keep file order; for a
        duplicate (model, arm, cycle, prompt_id) key, the last record wins.
    """
    model_set = set(models)
    arm_set = set(arms)
    latest: dict[tuple[str, str, int, str], Record] = {}  # dict order == file order; last write wins
    for record in records:
        # Records for models or arms outside the known sets are ignored.
        if record.model not in model_set:
            warnings["unknown_model"] += 1
            continue
        if record.arm not in arm_set:
            warnings["unknown_arm"] += 1
            continue
        key = (record.model, record.arm, record.cycle, record.prompt_id)
        # A repeated key means the earlier record is superseded.
        if key in latest:
            warnings["duplicates"] += 1
        latest[key] = record
    # Every model x arm cell exists, possibly empty.
    grouped = {model: {arm: [] for arm in arms} for model in models}
    for (model, arm, _cycle, _prompt_id), record in latest.items():
        grouped[model][arm].append(record)
    return grouped

@dataclass(frozen=True, slots=True)
class RunData:
    """Everything loaded from one benchmark run directory.

    Attributes:
        run_id: Identifier of the run.
        run_dir: Directory holding the run's meta and record files.
        meta: Parsed contents of the run's meta.json.
        models: Sorted known model keys.
        arms: Arm names in discovery order (vanilla first in fallback mode).
        records: Mapping model -> arm -> records, deduplicated, file order.
        warnings: Warning counters keyed by WARNING_KEYS.
    """

    run_id: str
    run_dir: Path
    meta: dict
    models: list[str]
    arms: list[str]
    records: dict[str, dict[str, list[Record]]]
    warnings: dict[str, int]

def load_run(benchmarks_dir: Path, run_id: str) -> RunData:
    """Load one run's metadata, records, models, arms, and warnings.

    Parameters:
        benchmarks_dir: Root benchmarks directory containing results/.
        run_id: Identifier of the run directory under results/.

    Returns:
        A RunData with grouped records and warning counters.

    Raises:
        BenchError: When the run directory or meta.json is missing,
        unreadable, or malformed (from load_meta); when a records.jsonl
        file cannot be read (from read_records_file); or when arms.json
        is unreadable or malformed (from known_arms).
    """
    # Reject ids that could traverse out of results/ before building any path.
    run_id = validate_run_id(run_id)
    run_dir = benchmarks_dir / "results" / run_id
    meta = load_meta(run_dir, run_id)
    warnings = new_counts(WARNING_KEYS)
    files = model_record_files(run_dir)
    all_records: list[Record] = []
    # Read every model's record file, accumulating bad-line counts.
    for _dir_name, path in files:
        recs, bad = read_records_file(path)
        warnings["bad_lines"] += bad
        all_records.extend(recs)
    models = known_models([name for name, _ in files], meta)
    arms = known_arms(benchmarks_dir, meta, {r.arm for r in all_records})
    grouped = group_records(all_records, models, arms, warnings)
    return RunData(
        run_id=run_id,
        run_dir=run_dir,
        meta=meta,
        models=models,
        arms=arms,
        records=grouped,
        warnings=warnings,
    )