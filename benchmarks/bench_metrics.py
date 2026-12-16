"""Pairs benchmark samples and computes the per-(model, arm) savings metrics."""

import statistics
from dataclasses import dataclass

from bench_common import (
    BASELINE_ARM,
    BUCKET_KEYS,
    FLOAT_PLACES,
    SUSPECT_DIVERGENCE_PP,
    TERSE_ARM,
    new_counts,
)
from bench_records import Record, RunData

@dataclass(frozen=True, slots=True)

class Pair:
    """A matched arm/baseline sample for one (cycle, prompt_id) key.

    Parameters:
        cycle: Benchmark cycle number the pair belongs to.
        arm: Record from the treatment arm.
        base: Record from the baseline arm.
    """

    cycle: int
    arm: Record
    base: Record

def index_by_key(records: list[Record]) -> dict[tuple[int, str], Record]:
    """Index records by their (cycle, prompt_id) key.

    Parameters:
        records: Deduplicated records; no key validation is performed.

    Returns:
        Mapping of (cycle, prompt_id) to Record. Input order is assumed
        deduplicated upstream; the last record wins on duplicate keys.
    """

    # Input already deduplicated; last wins.
    return {(record.cycle, record.prompt_id): record for record in records}

def pair_records(
    arm_by_key: dict[tuple[int, str], Record],
    base_by_key: dict[tuple[int, str], Record],
) -> tuple[list[Pair], dict[str, int]]:
    """Pair arm records with baseline records and tally exclusion buckets.

    Applies the exclusion rules in order: arm missing -> missing_pair; arm not ok ->
    truncated or error; base missing or not ok -> missing_pair; base
    visible_tokens <= 0 -> zero_baseline; otherwise pair.

    Parameters:
        arm_by_key: Arm records keyed by (cycle, prompt_id).
        base_by_key: Baseline records keyed by (cycle, prompt_id).

    Returns:
        Tuple of (pairs, buckets): the matched pairs in sorted key order,
        and per-bucket exclusion counts keyed by BUCKET_KEYS.
    """

    pairs: list[Pair] = []
    buckets = new_counts(BUCKET_KEYS)
    # Deterministic (cycle, prompt_id) order; first match wins.
    for key in sorted(set(arm_by_key) | set(base_by_key)):
        arm_record = arm_by_key.get(key)
        base_record = base_by_key.get(key)
        # Rule 1: arm record absent.
        if arm_record is None:
            buckets["missing_pair"] += 1
            continue
        # Rule 2: arm not ok; unrecognised status counts as "error".
        if arm_record.status != "ok":
            buckets["truncated" if arm_record.status == "truncated" else "error"] += 1
            continue
        # Rules 3 and 4: base absent or not ok.
        if base_record is None or base_record.status != "ok":
            buckets["missing_pair"] += 1
            continue
        # Rule 5: baseline has no visible tokens; savings undefined.
        if base_record.visible_tokens <= 0:
            buckets["zero_baseline"] += 1
            continue
        # Rule 6: usable pair.
        pairs.append(Pair(cycle=key[0], arm=arm_record, base=base_record))
    return pairs, buckets

def pooled_savings(pairs: list[Pair], field: str) -> float | None:
    """Compute pooled savings over all pairs for one token/char field.

    Pooled, not a mean of ratios: sums the field across arm and base
    records, then returns 1 - arm_sum / base_sum.

    Parameters:
        pairs: Usable pairs from pair_records.
        field: Record attribute name, "visible_tokens" for
            pooled_token_savings or "visible_chars" for
            pooled_char_savings.

    Returns:
        The pooled savings fraction, or None when pairs is empty or the
        baseline sum is not positive.

    Raises:
        AttributeError: If field is not an attribute of Record.
    """

    # No pairs: savings undefined.
    if not pairs:
        return None
    # Sum baseline field across pairs.
    base_sum = sum(getattr(pair.base, field) for pair in pairs)
    # Zero or negative baseline: ratio undefined.
    if base_sum <= 0:
        return None
    # Sum arm field across pairs.
    arm_sum = sum(getattr(pair.arm, field) for pair in pairs)
    # Pooled savings formula.
    return 1.0 - arm_sum / base_sum

def mean_token_savings(pairs: list[Pair]) -> float | None:
    """Compute the arithmetic mean of per-pair token savings.

    Each pair contributes 1 - arm.visible_tokens / base.visible_tokens;
    base.visible_tokens > 0 is guaranteed by pair_records rule 5.

    Parameters:
        pairs: Usable pairs from pair_records.

    Returns:
        The mean per-pair savings fraction, or None when pairs is empty.
    """

    # No pairs: mean undefined.
    if not pairs:
        return None
    # Mean of per-pair ratios.
    return statistics.fmean(
        1.0 - pair.arm.visible_tokens / pair.base.visible_tokens
        for pair in pairs
    )

def divergence_pp(pooled_token: float | None, pooled_char: float | None) -> float:
    """Compute the absolute token-vs-char pooled savings gap in points.

    Parameters:
        pooled_token: Pooled token savings, or None if undefined.
        pooled_char: Pooled char savings, or None if undefined.

    Returns:
        |pooled_token - pooled_char| * 100, or 0.0 when either input
        is None.
    """

    # Either side undefined: no measurable divergence.
    if pooled_token is None or pooled_char is None:
        return 0.0
    # Gap in percentage points.
    return abs(pooled_token - pooled_char) * 100.0

def per_cycle_token_savings(pairs: list[Pair]) -> dict:
    """Compute pooled token savings per cycle with min/max/pstdev spread.

    Groups usable pairs by cycle number, computes the pooled token
    savings within each cycle, and reports the min, max, and
    population standard deviation (ddof=0) of those per-cycle values.
    Cycles present are all cycles of the usable pairs.

    Parameters:
        pairs: Usable pairs from pair_records.

    Returns:
        Dict with keys "cycles" (sorted list of cycle numbers), "min",
        "max", and "pstdev". All values except "cycles" are None when
        pairs is empty; "pstdev" is 0.0 for a single cycle.
    """

    # No pairs: no cycles, spread undefined.
    if not pairs:
        return {"cycles": [], "min": None, "max": None, "pstdev": None}
    # Group pairs by cycle number.
    by_cycle: dict[int, list[Pair]] = {}
    for pair in pairs:
        by_cycle.setdefault(pair.cycle, []).append(pair)
    # Deterministic cycle order.
    cycles = sorted(by_cycle)
    # Pooled savings per cycle; never None because every base > 0.
    values = [pooled_savings(by_cycle[cycle], "visible_tokens") for cycle in cycles]
    # Population stdev (ddof=0); 0.0 for a single cycle.
    return {
        "cycles": cycles,
        "min": min(values),
        "max": max(values),
        "pstdev": statistics.pstdev(values),
    }

def reasoning_share(records: list[Record]) -> float:
    """Compute the reasoning-token share of completion tokens for one arm.

    Returns sum(reasoning_tokens) / (sum(reasoning_tokens) +
    sum(visible_tokens)) over ALL status == "ok" records of the arm,
    paired or not. Non-ok records are excluded. Returns 0.0
    when the denominator is 0.

    Parameters:
        records: All records of one arm.

    Returns:
        The reasoning share fraction, or 0.0 when the denominator is 0
        (e.g. no ok records, or all-zero sums).
    """

    # Only ok records count, paired or not.
    ok_records = [record for record in records if record.status == "ok"]
    # Sum reasoning and visible tokens over ok records.
    reasoning = sum(record.reasoning_tokens for record in ok_records)
    visible = sum(record.visible_tokens for record in ok_records)
    # Zero denominator: share undefined; report 0.0.
    if reasoning + visible <= 0:
        return 0.0
    # Reasoning share of completion tokens.
    return reasoning / (reasoning + visible)

def arm_metrics(pairs: list[Pair], buckets: dict[str, int], arm_records: list[Record]) -> dict:
    """Assemble the per-(model, arm) metrics dictionary.

    Computes pooled and mean token savings, pooled char savings,
    per-cycle savings spread, reasoning share, and the token-vs-char
    divergence in percentage points, then flags suspect usage.

    Parameters:
        pairs: Matched arm/baseline pairs for this (model, arm).
        buckets: Exclusion bucket counts from pair_records.
        arm_records: ALL records of the arm (ok and not), used for
            the reasoning share.

    Returns:
        A dict with exactly 11 keys: "pairs_used", "excluded",
        "pooled_token_savings", "pooled_char_savings",
        "mean_token_savings", "per_cycle_token_savings",
        "reasoning_share_of_completion", "token_char_divergence_pp",
        "suspect_usage", "savings_vs_terse", "vs_terse_excluded".
        "savings_vs_terse" is always None here (populated by
        build_summary_block when a terse arm exists); "vs_terse_excluded"
        is a fresh zeroed count dict. "suspect_usage" is True only when
        the rounded divergence strictly exceeds SUSPECT_DIVERGENCE_PP.
        Savings fields may be None when no valid pairs exist.

    Raises:
        ZeroDivisionError / TypeError: Only on malformed pairs with
        base.visible_tokens <= 0 (via mean_token_savings or
        per_cycle_token_savings). Empty input and well-formed pairs from
        pair_records (base.visible_tokens > 0) never raise.
    """

    # Pooled savings for token and char fields (None when no valid pairs).
    pooled_token = pooled_savings(pairs, "visible_tokens")
    pooled_char = pooled_savings(pairs, "visible_chars")
    # Divergence between token and char pooled savings, in percentage points.
    divergence = divergence_pp(pooled_token, pooled_char)
    # Round to FLOAT_PLACES before the strict `>` so a mathematically
    # exact 10.0 pp (e.g. |0.8 - 0.7| * 100.0 == 10.000000000000009 in
    # binary64) evaluates to False; only strictly greater values are suspect.
    suspect = round(divergence, FLOAT_PLACES) > SUSPECT_DIVERGENCE_PP
    return {
        "pairs_used": len(pairs),
        "excluded": buckets,
        "pooled_token_savings": pooled_token,
        "pooled_char_savings": pooled_char,
        "mean_token_savings": mean_token_savings(pairs),
        "per_cycle_token_savings": per_cycle_token_savings(pairs),
        "reasoning_share_of_completion": reasoning_share(arm_records),
        "token_char_divergence_pp": divergence,
        "suspect_usage": suspect,
        "savings_vs_terse": None,  # populated by build_summary_block when terse exists
        "vs_terse_excluded": new_counts(BUCKET_KEYS),
    }

def build_summary_block(run: RunData) -> tuple[dict[str, dict[str, dict]], int]:
    """Assemble the per-model, per-arm summary metrics block.

    Walks every model and every non-baseline arm, pairing each arm against
    the vanilla baseline, then (when a terse arm exists) against the terse
    arm for the savings-vs-terse comparison.

    Parameters:
        run: Loaded run data holding models, arms, and per-(model, arm)
            records. Every model x arm key in run.arms must exist in
            run.records.

    Returns:
        A (block, pairs_total) tuple. block is keyed by model name; each
        value is a dict keyed by arm name (never the baseline arm); each
        innermost value is the arm_metrics dict with "savings_vs_terse"
        (pooled 1 - arm.visible/terse.visible when a terse arm exists,
        the arm is not terse itself, and at least one usable terse pair
        exists; None otherwise) and
        "vs_terse_excluded" (bucket counts from pairing against terse;
        all-zero when no terse arm exists). The terse arm's own row keeps
        savings_vs_terse=None and an all-zero vs_terse_excluded.
        pairs_total is the total number of usable baseline pairs across
        all (model, arm) rows.

    Raises:
        KeyError: If run.records is missing any model from run.models or
        arm from run.arms. Well-formed RunData never raises.
    """

    # Non-baseline arms only; baseline is never a summary row.
    row_arms = [arm for arm in run.arms if arm != BASELINE_ARM]
    block: dict[str, dict[str, dict]] = {}
    pairs_total = 0
    # One block section per model; models arrive sorted from the loader.
    for model in run.models:
        # Index every arm's records for this model, including baseline.
        indexed = {arm: index_by_key(run.records[model][arm]) for arm in run.arms}
        # Baseline index; empty dict when no vanilla arm exists in the run.
        base_index = indexed.get(BASELINE_ARM, {})
        block[model] = {}
        # First pass: baseline pairing and core metrics per non-baseline arm.
        for arm in row_arms:
            pairs, buckets = pair_records(indexed[arm], base_index)
            block[model][arm] = arm_metrics(pairs, buckets, run.records[model][arm])
            pairs_total += len(pairs)
        # Second pass: terse comparison — only when a terse arm exists.
        if TERSE_ARM in run.arms:
            for arm in row_arms:
                # The terse arm is never compared against itself.
                if arm == TERSE_ARM:
                    continue
                # Pair this arm against terse (terse is the pairing base).
                terse_pairs, terse_buckets = pair_records(indexed[arm], indexed[TERSE_ARM])
                block[model][arm]["savings_vs_terse"] = pooled_savings(terse_pairs, "visible_tokens")
                block[model][arm]["vs_terse_excluded"] = terse_buckets
    return block, pairs_total