"""Renders the README benchmark table, its footnotes and the chart <picture> block."""

from xml.sax.saxutils import escape

from bench_common import BUCKET_KEYS, EMPTY_BLOCK_TEXT, chart_title_text

def md_cell(text: str) -> str:
    """Escape a value for a markdown table cell: backslash, pipe, and newlines."""
    return (
        text.replace("\\", "\\\\")
        .replace("|", "\\|")
        .replace("\r\n", " ")
        .replace("\n", " ")
        .replace("\r", " ")
    )

def attr_text(text: str) -> str:
    """Escape a value for a double-quoted HTML attribute."""
    return escape(text, {'"': "&quot;"})
from bench_publish import RunSummary
from bench_summary import summary_arms, summary_models

def fmt_pct(value: float | None) -> str:
    """Format one savings percentage for the README table.

    value: a savings ratio (0.423 means 42.3%), or None when unavailable.
    Returns "n/a" for None, else the ratio scaled to percent with one
    decimal place and a "%" suffix (e.g. "42.3%", "-12.0%", "0.0%").
    Raises nothing.
    """
    # None guard: missing measurements render as "n/a", never as a number.
    if value is None:
        return "n/a"
    return f"{value * 100:.1f}%"

def fmt_spread(per_cycle: dict) -> str:
    """Format the per-cycle savings spread for one arm.

    per_cycle: the per_cycle_token_savings dict holding "cycles", "min"
    and "max".
    Returns "n/a" when no cycles were measured, "n=1" when exactly one
    cycle exists (a min-max range of one value is meaningless), else
    "min-max%" with an en dash (U+2013) between the two percentages,
    each with one decimal place (e.g. "10.1–14.2%").
    Raises nothing.
    """
    cycles = per_cycle["cycles"]
    # Empty-cycle guard: nothing measured, so no spread exists.
    if not cycles:
        return "n/a"
    # Single-cycle case: min and max coincide; "n=1" is more honest than "x–x%".
    if len(cycles) == 1:
        return "n=1"
    # En-dash range: min and max scaled to percent, one decimal place each.
    return f"{per_cycle['min'] * 100:.1f}\u2013{per_cycle['max'] * 100:.1f}%"

def fmt_model(model: str, suspect: bool) -> str:
    """Format a model name, starring it when its usage is suspect.

    model: the model identifier.
    suspect: whether the model's token/char divergence exceeded the
    suspect threshold for this arm.
    Returns model with a "*" suffix when suspect, else model unchanged.
    Raises nothing.
    """
    # Suspect star: footnote marker flagging divergent usage.
    return f"{model}*" if suspect else model

def table_rows(runs: list[RunSummary], with_run_column: bool) -> list[list[str]]:
    """Build the README table body, one row per (run, model, arm).

    runs: published runs in publish-list order.
    with_run_column: when True, prepend each row with the run id so a
    multi-run table stays unambiguous.
    Returns a list of row cell lists. Models and arms iterate in sorted
    order (per summary_models/summary_arms); rows are grouped by run.
    Each row: [run_id,] model, arm, pooled token %, pooled char %,
    per-cycle spread, savings vs terse %, pairs used, excluded count.
    Raises nothing.
    """
    rows: list[list[str]] = []
    # Triple loop and missing-arm skip: visit every (run, model, arm);
    # a model lacking an arm's metrics contributes no row.
    for run in runs:
        for model in summary_models(run.summary):
            for arm in summary_arms(run.summary):
                metrics = run.summary["summary"][model].get(arm)
                if metrics is None:
                    continue
                # Suspect star on the model cell: suspect models are starred
                # so the footnote marker points at the model whose accounting
                # diverges for this arm's row.
                cells = [
                    md_cell(fmt_model(model, metrics["suspect_usage"])),
                    md_cell(arm),
                    fmt_pct(metrics["pooled_token_savings"]),
                    fmt_pct(metrics["pooled_char_savings"]),
                    fmt_spread(metrics["per_cycle_token_savings"]),
                    fmt_pct(metrics["savings_vs_terse"]),
                    str(metrics["pairs_used"]),
                    # Excluded column: total across all blockage buckets.
                    str(sum(metrics["excluded"][key] for key in BUCKET_KEYS)),
                ]
                # Run-column insert: only when multiple runs share one table.
                if with_run_column:
                    cells.insert(0, md_cell(run.run_id))
                rows.append(cells)
    return rows

def build_footnotes(runs: list[RunSummary]) -> list[str]:
    """Build the footnote lines rendered below the README table.

    runs: published runs in publish-list order.
    Returns a list of footnote strings: the token-accounting caveat, the
    suspect-star explanation, the samples-excluded line ("none." when no
    bucket has any excluded samples), and the published-runs line naming
    each run id with its git sha ("unknown" when absent).
    Raises nothing.
    """
    notes = [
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
    ]
    # Offender-entry loop: any (run, model, arm) with excluded samples gets
    # one "run model/arm key=count ..." entry, bucket keys in fixed order.
    entries: list[str] = []
    for run in runs:
        for model in summary_models(run.summary):
            for arm in summary_arms(run.summary):
                metrics = run.summary["summary"][model].get(arm)
                # Sparse-model guard: a model missing this arm contributes nothing.
                if metrics is None:
                    continue
                buckets = metrics["excluded"]
                if sum(buckets[key] for key in BUCKET_KEYS) > 0:
                    entries.append(
                        f"{md_cell(run.run_id)} {md_cell(model)}/{md_cell(arm)} "
                        + " ".join(f"{key}={buckets[key]}" for key in BUCKET_KEYS)
                    )
    # None-entries case: an empty list still renders the footnote line,
    # stating "none." rather than omitting the line.
    notes.append(
        "- Samples excluded from savings: " + ("; ".join(entries) + "." if entries else "none.")
    )
    notes.append(
        "- Published runs: "
        + ", ".join(
            f"{md_cell(run.run_id)} (git_sha {md_cell(str(run.summary.get('git_sha') or 'unknown'))})" for run in runs
        )
        + "."
    )
    return notes

def build_table_block(runs: list[RunSummary]) -> str:
    """Build the full README benchmark table block.

    runs: published runs in publish-list order.
    Returns the table header, separator, body rows and footnote lines as
    LF-joined text with no trailing newline; EMPTY_BLOCK_TEXT when runs
    is empty.
    Raises nothing.
    """
    # Empty-runs early return: unpublished state shows the placeholder text
    # instead of an empty table.
    if not runs:
        return EMPTY_BLOCK_TEXT
    # Run-column decision: only distinguish runs when more than one is shown.
    with_run_column = len(runs) > 1
    header = (["Run"] if with_run_column else []) + [
        "Model", "Arm", "Token savings", "Char savings", "Cycle spread", "vs terse", "Pairs", "Excluded"
    ]
    # Header and separator: markdown table framing, one "---" per column.
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join("---" for _ in header) + " |",
    ]
    lines += ["| " + " | ".join(cells) + " |" for cells in table_rows(runs, with_run_column)]
    return "\n".join(lines + [""] + build_footnotes(runs))

def build_chart_block(run_id: str) -> str:
    """Build the README <picture> block embedding both savings charts.

    run_id: the published run id the chart title names.
    Returns a <picture> element with a dark-scheme <source> and a light
    <img>, LF-joined with no trailing newline; the <img alt> is the
    chart title text naming the run.
    Raises nothing.
    """
    # Chart alt text: names the run the chart pictures.
    alt = attr_text(chart_title_text(run_id))
    return (
        "<picture>\n"
        "  <source media=\"(prefers-color-scheme: dark)\" srcset=\"benchmarks/assets/savings-dark.svg\">\n"
        f"  <img alt=\"{alt}\" src=\"benchmarks/assets/savings-light.svg\">\n"
        "</picture>"
    )