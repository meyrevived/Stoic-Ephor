"""Finds and rewrites the README marker blocks without touching a byte outside them."""

import difflib

from bench_common import BenchError

# Exact marker literals delimiting the README benchmark table block.
TABLE_START: str = "<!-- BENCHMARK-TABLE-START -->"
TABLE_END: str = "<!-- BENCHMARK-TABLE-END -->"

# Exact marker literals delimiting the README chart block.
CHART_START: str = "<!-- BENCHMARK-CHART-START -->"
CHART_END: str = "<!-- BENCHMARK-CHART-END -->"

def detect_newline(text: str) -> str:
    """Return the dominant newline style of ``text``.

    Counts CRLF (``"\\r\\n"``) occurrences and bare LF occurrences
    (total ``"\\n"`` minus CRLF). Returns ``"\\r\\n"`` only when CRLF
    outnumbers LF; ties and empty text return ``"\\n"``.

    Parameters:
        text: The full README text to inspect.

    Returns:
        ``"\\r\\n"`` if CRLF count > LF count, else ``"\\n"``.
    """
    # CRLF/LF counting: CRLF first so bare LF is total minus CRLF.
    crlf = text.count("\r\n")
    lf = text.count("\n") - crlf
    # Dominant-style decision: CRLF wins only on a strict majority.
    if crlf > lf:
        return "\r\n"
    return "\n"

def block_span(text: str, start: str, end: str) -> tuple[int, int]:
    """Locate the half-open span strictly between the ``start`` and ``end`` markers.

    Parameters:
        text: The full README text to search.
        start: The opening marker literal (e.g. ``TABLE_START``).
        end: The closing marker literal (e.g. ``TABLE_END``).

    Returns:
        ``(open_at + len(start), close_at)`` — a half-open slice
        ``text[a:b]`` covering the bytes between the markers.

    Raises:
        BenchError: "README.md: marker {start} not found; add the marker
            pair {start} / {end} to README.md (render_charts.py never
            creates markers)" — when ``start`` is absent.
        BenchError: "README.md: marker {end} not found after {start}; add
            the marker pair {start} / {end} to README.md (render_charts.py
            never creates markers)" — when ``end`` is absent after it.
    """
    # Find the opening marker; missing pair is fatal — markers are never created.
    open_at = text.find(start)
    if open_at < 0:
        raise BenchError(
            f"README.md: marker {start} not found; add the marker pair {start} / {end} to README.md "
            "(render_charts.py never creates markers)"
        )
    # Find the closing marker after the opening one; missing pair is fatal.
    close_at = text.find(end, open_at + len(start))
    if close_at < 0:
        raise BenchError(
            f"README.md: marker {end} not found after {start}; add the marker pair {start} / {end} to README.md "
            "(render_charts.py never creates markers)"
        )
    # Half-open slice: starts past the start marker, ends before the end marker,
    # so both markers stay verbatim in the rewritten output.
    return open_at + len(start), close_at

def extract_block(text: str, start: str, end: str) -> str:
    """Return the block body strictly between the ``start`` and ``end`` markers.

    The body is normalised to LF and stripped of only its framing newlines;
    spaces, tabs, and every other character are kept verbatim.

    Parameters:
        text: The full README text to search.
        start: The opening marker literal (e.g. ``TABLE_START``).
        end: The closing marker literal (e.g. ``TABLE_END``).

    Returns:
        The block body with CRLF normalised to LF and only leading/trailing
        newline characters stripped.

    Raises:
        BenchError: Propagated from ``block_span`` when a marker is missing.
    """
    open_at, close_at = block_span(text, start, end)
    # Normalisation strip: CRLF -> LF so comparison and diffing see one style;
    # strip("\n") removes only framing newlines, never spaces or tabs.
    return text[open_at:close_at].replace("\r\n", "\n").strip("\n")

def replace_block(text: str, start: str, end: str, body: str, newline: str) -> str:
    """Return ``text`` with the block body between the markers replaced by ``body``.

    Parameters:
        text: The full README text to rewrite.
        start: The opening marker literal (e.g. ``TABLE_START``).
        end: The closing marker literal (e.g. ``TABLE_END``).
        body: The new block body using LF internally, with no trailing newline.
        newline: The newline style to render around and inside the body
            (result of ``detect_newline``, e.g. ``"\\r\\n"`` or ``"\\n"``).

    Returns:
        The full text with the body swapped in; every byte outside the
        markers is preserved verbatim, including both marker lines.

    Raises:
        BenchError: Propagated from ``block_span`` when a marker is missing.
    """
    open_at, close_at = block_span(text, start, end)
    # Framing-newline rendering: body uses LF internally with no trailing
    # newline, so re-render its internal LFs as the README's newline style
    # and wrap the body with one newline on each side of the markers.
    rendered = newline + body.replace("\n", newline) + newline
    # Byte-preservation slicing: splice only the span between the markers;
    # everything before open_at and after close_at stays byte-identical.
    return text[:open_at] + rendered + text[close_at:]

def unified_block_diff(label: str, old: str, new: str) -> list[str]:
    """Return a unified diff between the on-disk and generated block bodies.

    Parameters:
        label: Human-readable name of the block (e.g. ``"benchmark table"``).
        old: The block body currently in README.md (LF-normalised).
        new: The generated block body (LF internally, no trailing newline).

    Returns:
        A list of diff lines without trailing newlines (``lineterm=""``);
        empty list when ``old`` and ``new`` are identical.
    """
    # Diff parameters: lineterm="" yields bare lines for line-by-line printing;
    # fromfile/tofile encode the on-disk vs generated distinction.
    return list(difflib.unified_diff(
        old.splitlines(),
        new.splitlines(),
        fromfile=f"{label} (README.md on disk)",
        tofile=f"{label} (generated)",
        lineterm="",
    ))