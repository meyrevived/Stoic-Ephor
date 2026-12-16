"""Deterministic grouped-horizontal-bar SVG charts. No timestamps, no random ids, stdlib only."""

import math
from dataclasses import dataclass
from xml.sax.saxutils import escape

from bench_common import chart_title_text
from bench_publish import RunSummary
from bench_summary import summary_arms, summary_models

# Geometry: shared by light and dark charts so SVGs differ only in colour strings.
SVG_WIDTH: int = 920
MARGIN_LEFT_MIN: int = 180
MARGIN_RIGHT: int = 90
MARGIN_TOP: int = 72
MARGIN_BOTTOM: int = 56
# Bar layout.
BAR_HEIGHT: int = 18
BAR_GAP: int = 4
GROUP_GAP: int = 26
GROUP_LABEL_H: int = 18

# X axis: percent scale, ticks every 10%.
TICK_STEP_PCT: int = 10
AXIS_MAX_PCT: float = 100.0
LABEL_PAD: int = 6
# Rough text extents: ui-sans-serif at FONT_SIZE 12 averages ~7px per glyph.

def dynamic_margin_left(arms: list[str]) -> int:
    """Left margin sized to the widest arm label plus room for a negative-bar value label."""
    arm_width = max((len(arm) * LABEL_CHAR_WIDTH for arm in arms), default=0.0)
    value_headroom = VALUE_LABEL_CHARS * LABEL_CHAR_WIDTH
    return max(MARGIN_LEFT_MIN, int(arm_width + ARM_LABEL_GAP + value_headroom))

LABEL_CHAR_WIDTH: float = 7.0
ARM_LABEL_GAP: int = 10
VALUE_LABEL_CHARS: int = 6  # e.g. "-100.0%"

# Typography.
FONT_FAMILY: str = "ui-sans-serif, system-ui, sans-serif"
FONT_SIZE: int = 12

# Palettes: identical key sets and 6-colour series tuples so light and dark
# SVGs differ only in colour strings.
LIGHT_PALETTE: dict[str, object] = {
    "background": "#ffffff",
    "text": "#1b1b1b",
    "muted": "#5a5a5a",
    "grid": "#d8d8d8",
    "zero": "#1b1b1b",
    "series": ("#2f6f4f", "#7a4fa3", "#b5651d", "#2a6f97", "#8c2f39", "#4b5563"),
}
DARK_PALETTE: dict[str, object] = {
    "background": "#0d1117",
    "text": "#e6edf3",
    "muted": "#9da7b3",
    "grid": "#30363d",
    "zero": "#e6edf3",
    "series": ("#5fb08a", "#b084e0", "#e0914f", "#58a6ff", "#f08c99", "#9aa4b2"),
}

@dataclass(frozen=True, slots=True)

class ChartData:
    """Extracted chart inputs for one run: axes ordering plus per-(model, arm) percentages."""

    run_id: str
    git_sha: str | None
    models: list[str]
    arms: list[str]
    # (model, arm) -> percent rounded to 1 decimal, or None == no data.
    values: dict[tuple[str, str], float | None]

def chart_data(run: RunSummary) -> ChartData:
    """Build ChartData from a published run summary; None marks cells with no usable data."""
    models = summary_models(run.summary)
    arms = summary_arms(run.summary)
    values: dict[tuple[str, str], float | None] = {}
    for model in models:
        for arm in arms:
            metrics = run.summary["summary"][model].get(arm)
            # No arm block, zero pairs, or missing pooled value all mean "no data" -> no bar.
            if metrics is None or metrics["pairs_used"] == 0 or metrics["pooled_token_savings"] is None:
                values[(model, arm)] = None
            else:
                # Percent, rounded to 1 decimal for stable rendering.
                values[(model, arm)] = round(metrics["pooled_token_savings"] * 100.0, 1)
    git_sha = run.summary.get("git_sha")
    # Only a str counts as a sha; anything else (missing, int, ...) is treated as absent.
    if not isinstance(git_sha, str):
        git_sha = None
    return ChartData(run_id=run.run_id, git_sha=git_sha, models=models, arms=arms, values=values)

@dataclass(frozen=True, slots=True)

class Layout:
    """Computed chart geometry: canvas size, axis floor, and per-group bar block height.

    Attributes:
        width: canvas width in px (SVG_WIDTH).
        height: total canvas height in px, derived from model/arm counts.
        axis_min: x-axis lower bound; always <= 0.0 and a multiple of TICK_STEP_PCT.
        group_height: height of one model's bar block (arms + gaps), 0 when no arms.
    """

    width: int
    height: int
    axis_min: float  # always <= 0.0 and a multiple of TICK_STEP_PCT
    group_height: int
    margin_left: int

def axis_min_pct(values: list[float | None]) -> float:
    """Compute the x-axis floor from value percentages.

    Parameters:
        values: percent values; None means no data for that cell.

    Returns:
        0.0 when no values are present or none are negative; otherwise the
        greatest TICK_STEP_PCT multiple less than or equal to the most
        negative value (e.g. -20.0 -> -20.0, -45.1 -> -50.0).
    """
    present = [value for value in values if value is not None]
    # All non-negative or nothing present: axis starts at zero.
    if not present or min(present) >= 0.0:
        return 0.0
    # Floor to a 10% tick so negative bars are never clipped (e.g. -45.1 -> -50.0).
    return float(math.floor(min(present) / TICK_STEP_PCT) * TICK_STEP_PCT)

def layout_for(data: ChartData) -> Layout:
    """Compute the full chart layout for one run's chart data.

    Parameters:
        data: extracted chart inputs (models, arms, per-cell percentages).

    Returns:
        Layout with canvas dimensions, axis floor, and per-group height.
    """
    arm_count = len(data.arms)
    # Each arm contributes one bar plus a gap after all but the last.
    group_height = (arm_count * BAR_HEIGHT + (arm_count - 1) * BAR_GAP) if arm_count > 0 else 0
    model_count = len(data.models)
    # Each model block: label row above its bars, groups separated by GROUP_GAP.
    plot_height = model_count * (GROUP_LABEL_H + group_height) + max(0, model_count - 1) * GROUP_GAP
    # Canvas height = top margin + stacked model blocks + bottom margin.
    height = MARGIN_TOP + plot_height + MARGIN_BOTTOM
    margin_left = dynamic_margin_left(data.arms)
    return Layout(width=SVG_WIDTH, height=height,
                  axis_min=axis_min_pct(list(data.values.values())), group_height=group_height,
                  margin_left=margin_left)

def x_for(pct: float, axis_min: float, margin_left: int = MARGIN_LEFT_MIN) -> float:
    """Map a percentage to an x coordinate on the plot.

    Parameters:
        pct: percentage value, may be negative.
        axis_min: axis lower bound (<= 0.0), from axis_min_pct.
        margin_left: left margin in px (layout.margin_left); axis_min maps here.

    Returns:
        x in px; axis_min maps to margin_left, AXIS_MAX_PCT to SVG_WIDTH - MARGIN_RIGHT.
    """
    plot_width = SVG_WIDTH - margin_left - MARGIN_RIGHT
    return margin_left + (pct - axis_min) / (AXIS_MAX_PCT - axis_min) * plot_width

def group_top(layout: Layout, model_index: int) -> float:
    """Y coordinate of a model group's top edge (its label row).

    Parameters:
        layout: computed chart layout.
        model_index: zero-based model position.

    Returns:
        y in px of the group's top.
    """
    return MARGIN_TOP + model_index * (GROUP_LABEL_H + layout.group_height + GROUP_GAP)

def bar_y(layout: Layout, model_index: int, arm_index: int) -> float:
    """Y coordinate of a bar's top edge within a model group.

    Parameters:
        layout: computed chart layout.
        model_index: zero-based model position.
        arm_index: zero-based arm position within the group.

    Returns:
        y in px of the bar's top.
    """
    return group_top(layout, model_index) + GROUP_LABEL_H + arm_index * (BAR_HEIGHT + BAR_GAP)

def svg_num(value: float) -> str:
    """Format a coordinate for SVG output.

    Parameters:
        value: a coordinate or dimension in px.

    Returns:
        Fixed 2-decimal string, e.g. "180.00".
    """
    # Fixed 2 decimals everywhere: deterministic output, no locale drift.
    return f"{value:.2f}"

def grid_elements(layout: Layout, palette: dict[str, object]) -> list[str]:
    """Emit grid lines, tick labels, and (when the axis is negative) a zero line.

    Parameters:
        layout: computed chart layout (supplies height and axis floor).
        palette: colour palette for grid lines, labels, and the zero line.

    Returns:
        List of SVG element strings.
    """
    parts: list[str] = []
    top = MARGIN_TOP - GROUP_LABEL_H
    bottom = layout.height - MARGIN_BOTTOM
    # Ticks run from the axis floor up to 100 inclusive, every 10%.
    for tick in range(int(layout.axis_min), int(AXIS_MAX_PCT) + 1, TICK_STEP_PCT):
        x = x_for(float(tick), layout.axis_min, layout.margin_left)
        parts.append(
            f'<line x1="{svg_num(x)}" y1="{svg_num(top)}" x2="{svg_num(x)}" y2="{svg_num(bottom)}" '
            f'stroke="{palette["grid"]}" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{svg_num(x)}" y="{svg_num(top - 6)}" text-anchor="middle" '
            f'fill="{palette["muted"]}">{tick}%</text>'
        )
    if layout.axis_min < 0.0:
        # Negative axis: draw a distinct zero line so negative bars read clearly.
        zero_x = x_for(0.0, layout.axis_min, layout.margin_left)
        parts.append(
            f'<line x1="{svg_num(zero_x)}" y1="{svg_num(top)}" x2="{svg_num(zero_x)}" y2="{svg_num(bottom)}" '
            f'stroke="{palette["zero"]}" stroke-width="1.5"/>'
        )
    return parts

def bar_elements(data: ChartData, layout: Layout, palette: dict[str, object],
                 model_index: int, arm_index: int) -> list[str]:
    """Emit the SVG elements for one (model, arm) cell: arm label, bar, value label.

    Parameters:
        data: extracted chart inputs (models, arms, per-cell percentages).
        layout: computed chart layout.
        palette: colour palette (text, muted, series colours).
        model_index: index into data.models.
        arm_index: index into data.arms; also selects the series colour.

    Returns:
        List of SVG element strings; empty slots get a "no data" label and no <rect>.
    """
    model = data.models[model_index]
    arm = data.arms[arm_index]
    pct = data.values[(model, arm)]
    y = bar_y(layout, model_index, arm_index)
    zero_x = x_for(0.0, layout.axis_min, layout.margin_left)
    parts = [
        f'<text x="{svg_num(layout.margin_left - ARM_LABEL_GAP)}" y="{svg_num(y + 13)}" text-anchor="end" '
        f'fill="{palette["text"]}">{escape(arm)}</text>'
    ]
    if pct is None:
        # No <rect> for an empty slot; just a muted "no data" label.
        parts.append(
            f'<text x="{svg_num(zero_x + LABEL_PAD)}" y="{svg_num(y + 13)}" '
            f'text-anchor="start" fill="{palette["muted"]}">no data</text>'
        )
        return parts
    value_x = x_for(pct, layout.axis_min, layout.margin_left)
    # Negative bars grow left of the zero line: rect always spans [min, min+width].
    left = min(zero_x, value_x)
    width = abs(value_x - zero_x)
    series = palette["series"]
    colour = series[arm_index % len(series)]
    # Exactly one <rect> per usable bar, never one for an empty slot.
    parts.append(
        f'<rect x="{svg_num(left)}" y="{svg_num(y)}" width="{svg_num(width)}" '
        f'height="{BAR_HEIGHT}" fill="{colour}"/>'
    )
    # Value label sits beyond the bar tip: right of it when positive, left when negative.
    if pct < 0.0:
        parts.append(
            f'<text x="{svg_num(value_x - LABEL_PAD)}" y="{svg_num(y + 13)}" '
            f'text-anchor="end" fill="{palette["text"]}">{pct:.1f}%</text>'
        )
    else:
        parts.append(
            f'<text x="{svg_num(value_x + LABEL_PAD)}" y="{svg_num(y + 13)}" '
            f'text-anchor="start" fill="{palette["text"]}">{pct:.1f}%</text>'
        )
    return parts

def chart_desc_text(data: ChartData) -> str:
    """Build the accessibility description for the chart.

    Parameters:
        data: the extracted chart inputs for one run.

    Returns:
        The <desc> text describing the chart's structure and provenance;
        identical in light and dark palettes.
    """
    return (
        "Grouped horizontal bar chart. One group per model, one bar per Stoic Ephor arm. Bar length is "
        "pooled visible-output-token savings versus the vanilla arm, in percent. Run "
        f"{data.run_id}, git sha {data.git_sha or 'unknown'}."
    )  # identical in light and dark palettes

def render_chart_svg(data: ChartData, palette: dict[str, object]) -> bytes:
    """Render one run's chart as a standalone SVG document.

    Parameters:
        data: the extracted chart inputs for one run.
        palette: colour mapping with background/text/muted/grid/zero/series
            entries (matching LIGHT_PALETTE / DARK_PALETTE).

    Returns:
        UTF-8 encoded SVG bytes with LF line endings and a single trailing
        newline; no timestamps, no random ids.
    """
    layout = layout_for(data)
    # SVG root: accessible (role="img" + aria-labelledby) with shared geometry;
    # palette only supplies colour strings.
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{layout.width}" height="{layout.height}" '
        f'viewBox="0 0 {layout.width} {layout.height}" role="img" '
        f'aria-labelledby="chart-title chart-desc" font-family="{FONT_FAMILY}" font-size="{FONT_SIZE}" '
        f'style="background-color:{palette["background"]}">',
        f'<title id="chart-title">{escape(chart_title_text(data.run_id))}</title>',
        f'<desc id="chart-desc">{escape(chart_desc_text(data))}</desc>',
    ]
    parts += grid_elements(layout, palette)
    # One labelled group per model; bars follow in arm order.
    for model_index, model in enumerate(data.models):
        parts.append(
            f'<text x="12.00" y="{svg_num(group_top(layout, model_index) + 13)}" text-anchor="start" '
            f'font-weight="600" fill="{palette["text"]}">{escape(model)}</text>'
        )
        for arm_index in range(len(data.arms)):
            parts += bar_elements(data, layout, palette, model_index, arm_index)
    parts.append("</svg>")
    # LF only, no timestamps, no random ids.
    return ("\n".join(parts) + "\n").encode("utf-8")