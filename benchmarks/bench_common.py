"""Shared vocabulary for the Stoic Ephor benchmark aggregator and renderer."""

import re

# Canonical schema identifier stamped into every summary.json.
SCHEMA_VERSION: str = "ephor-bench-summary/1"
# Experiment arm names, fixed repository-wide.
BASELINE_ARM: str = "vanilla"
TERSE_ARM: str = "terse"
# Keys of the per-run blockage tally, in canonical order.
BUCKET_KEYS: tuple[str, ...] = ("error", "truncated", "missing_pair", "zero_baseline")
# Keys of the per-run anomaly warning tally, in canonical order.
WARNING_KEYS: tuple[str, ...] = ("bad_lines", "duplicates", "unknown_arm", "unknown_model")
# Exact body text of the empty-state README block.
EMPTY_BLOCK_TEXT: str = "No benchmark has been published yet."
# Divergence (percentage points) strictly above which usage is flagged suspect.
SUSPECT_DIVERGENCE_PP: float = 10.0
# Decimal places applied to every serialized float.
FLOAT_PLACES: int = 6
# Process exit codes, fixed repository-wide.
EXIT_OK: int = 0
EXIT_DIFF: int = 1
EXIT_ERROR: int = 2

class BenchError(Exception):
    """Fatal, user-facing benchmark tooling error; main() prints it and returns EXIT_ERROR."""

RUN_ID_RE: re.Pattern[str] = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")

def validate_run_id(run_id: object) -> str:
    """Return run_id when it is a safe single path component.

    Accepts 1-128 chars of [A-Za-z0-9._-], starting with an alphanumeric.
    Raises BenchError for anything else (path separators, dots-only, empty).
    """
    if not isinstance(run_id, str) or RUN_ID_RE.fullmatch(run_id) is None or run_id.strip(".") == "":
        raise BenchError(
            f"invalid run id {run_id!r}: expected 1-128 chars of [A-Za-z0-9._-] starting with an alphanumeric"
        )
    return run_id

def new_counts(keys: tuple[str, ...]) -> dict[str, int]:
    """Build a fresh counter mapping every key in keys to 0.

    keys: ordered key tuple (BUCKET_KEYS or WARNING_KEYS).
    Returns a dict with each key set to 0.
    Raises nothing.
    """
    return {key: 0 for key in keys}

def round_floats(value: object) -> object:
    """Recursively round all floats in a JSON-like value to FLOAT_PLACES.

    value: any JSON-serializable object (dict, list, scalar).
    Returns a copy with every float rounded to FLOAT_PLACES and -0.0
    (or values rounding to zero, e.g. -1e-9) normalized to 0.0;
    bool and int pass through untouched, as do all other scalars.
    Raises nothing.
    """
    # Float case: round, then normalize any zero result to positive 0.0.
    if isinstance(value, float):
        rounded = round(value, FLOAT_PLACES)
        return 0.0 if rounded == 0 else rounded
    # Dict case: rebuild with each item's floats rounded.
    if isinstance(value, dict):
        return {key: round_floats(item) for key, item in value.items()}
    # List case: rebuild with each element's floats rounded.
    if isinstance(value, list):
        return [round_floats(item) for item in value]
    # All other types (str, int, bool, None) pass through unchanged.
    return value

def chart_title_text(run_id: str) -> str:
    """Return the fixed title caption used by the SVG chart renderers.

    run_id: the published run identifier interpolated into the title.
    Returns the chart title string. Raises nothing.
    """
    return f"Pooled visible-output-token savings vs vanilla by model and arm, run {run_id}"