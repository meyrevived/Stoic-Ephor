"""Repository-level README structure and prose-claim invariant tests.

Pins the README restructure:
- exact H1/H2 heading order (ignoring fenced code blocks),
- Statusline subsections,
- Contents anchor links resolving to GitHub slugs in order,
- Benchmarks section holding exactly one table marker pair and one chart
  marker pair with no extra prose,
- no percentage claims in the intro or the Tiers table,
- no savings figures in prose outside the allowed sections
  (Context Window Impact body).
"""

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
README_PATH = REPO_ROOT / "README.md"

# Benchmark marker constants (Case 4 / Case 6 span stripping).
TABLE_START = "<!-- BENCHMARK-TABLE-START -->"
TABLE_END = "<!-- BENCHMARK-TABLE-END -->"
CHART_START = "<!-- BENCHMARK-CHART-START -->"
CHART_END = "<!-- BENCHMARK-CHART-END -->"

def strip_fenced_code_blocks(text: str) -> str:
    """Remove CommonMark fenced code blocks from text.

    Handles column-0 bash fences in ## Statusline and the 3-space-indented
    json fence in ## Configuration: an opening fence line matches
    r"^[ ]{0,3}(`{3,}|~{3,})"; the fence closes on a line of at least the
    opening length of the same char (indented up to 3 spaces, nothing else).
    """
    kept = []
    fence_char = ""
    fence_len = 0
    in_fence = False
    closer = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})[ \t]*$")
    opener = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})")
    for line in text.split("\n"):
        if in_fence:
            m = closer.match(line)
            if m and m.group(1)[0] == fence_char and len(m.group(1)) >= fence_len:
                in_fence = False
            continue
        m = opener.match(line)
        if m:
            in_fence = True
            fence_char = m.group(1)[0]
            fence_len = len(m.group(1))
            continue
        kept.append(line)
    return "\n".join(kept)

def github_slug(heading_text: str) -> str:
    """GitHub-style anchor slug: lowercase, drop punctuation, spaces to dashes."""
    return re.sub(r"[^a-z0-9 -]", "", heading_text.strip().lower()).replace(" ", "-")

def split_h2_sections(text: str) -> dict:
    """Split text into {H2 title: section body} on lines starting with '## '."""
    sections = {}
    title = None
    body = []
    for line in text.split("\n"):
        if line.startswith("## "):
            if title is not None:
                sections[title] = "\n".join(body)
            title = line.rstrip()[3:]
            body = []
        elif title is not None:
            body.append(line)
    if title is not None:
        sections[title] = "\n".join(body)
    return sections

class TestReadmeStructure(unittest.TestCase):
    """Structural invariants of the read-only README.md."""

    def _readme(self) -> str:
        """Read the real README strictly read-only."""
        return README_PATH.read_text(encoding="utf-8")

    def _stripped_sections(self) -> dict:
        """README with fenced code stripped, split into H2 sections."""
        return split_h2_sections(strip_fenced_code_blocks(self._readme()))

    def test_readme_section_order_matches_r16_ignoring_fenced_code(self):
        """H1/H2 headings appear in the exact r16 order; fenced '#' lines ignored."""
        stripped = strip_fenced_code_blocks(self._readme())
        headings = [line for line in stripped.splitlines() if re.match(r"^#{1,2} ", line)]
        self.assertEqual(headings, [
            "# Stoic Ephor", "## Contents", "## Philosophy", "## Tiers", "## Benchmarks",
            "## Context Window Impact", "## Examples", "## Install", "## Usage",
            "## Configuration", "## Statusline", "## OMP (oh-my-pi)", "## Uninstall",
            "## License",
        ])

    def test_readme_statusline_subsections_preserved(self):
        """## Statusline keeps its two H3 subsections in order."""
        sections = self._stripped_sections()
        subs = [line for line in sections["Statusline"].splitlines() if line.startswith("### ")]
        self.assertEqual(subs, ["### Adding to an Existing Status Line", "### Manual Setup"])

    def test_readme_contents_anchors_resolve_all_sections_in_order(self):
        """Contents holds 12 links; each title names a real section with a matching slug."""
        sections = self._stripped_sections()
        links = re.findall(r"- \[([^\]]+)\]\(#([^)]+)\)", sections["Contents"])
        self.assertEqual(links, [
            ("Philosophy", "philosophy"), ("Tiers", "tiers"), ("Benchmarks", "benchmarks"),
            ("Context Window Impact", "context-window-impact"), ("Examples", "examples"),
            ("Install", "install"), ("Usage", "usage"), ("Configuration", "configuration"),
            ("Statusline", "statusline"), ("OMP (oh-my-pi)", "omp-oh-my-pi"),
            ("Uninstall", "uninstall"), ("License", "license"),
        ])
        for title, slug in links:
            self.assertIn(title, sections)
            self.assertEqual(github_slug(title), slug)

    def test_readme_benchmarks_section_has_both_marker_pairs_and_no_extra_prose(self):
        """Each benchmark marker appears exactly once; nothing but the spans in Benchmarks."""
        raw = self._readme()
        bench_body = split_h2_sections(raw)["Benchmarks"]
        for marker in (TABLE_START, TABLE_END, CHART_START, CHART_END):
            self.assertEqual(raw.count(marker), 1)
            self.assertIn(marker, bench_body)
        table_start = bench_body.index(TABLE_START)
        table_end = bench_body.index(TABLE_END)
        chart_start = bench_body.index(CHART_START)
        chart_end = bench_body.index(CHART_END)
        self.assertLess(table_start, table_end)
        self.assertLess(table_end, chart_start)
        self.assertLess(chart_start, chart_end)
        remainder = (
            bench_body[:table_start]
            + bench_body[table_end + len(TABLE_END):chart_start]
            + bench_body[chart_end + len(CHART_END):]
        )
        self.assertEqual(remainder.strip(), "")

    def test_readme_intro_carries_no_percentage_claim(self):
        """Text before ## Contents carries no digit-percent claim."""
        intro = self._readme().split("\n## Contents\n", 1)[0]
        self.assertEqual(re.findall(r"\d\s*%", intro), [])

    def test_readme_no_savings_figures_in_prose_outside_allowed_sections(self):
        """No percentage figures in prose outside benchmark blocks, code fences, and the Context Window Impact body. The Tiers table carries no savings figures."""
        raw = self._readme()
        # Strip both benchmark marker spans first: published runs may hold figures.
        for start, end in ((TABLE_START, TABLE_END), (CHART_START, CHART_END)):
            s = raw.index(start)
            e = raw.index(end) + len(end)
            raw = raw[:s] + raw[e:]
        stripped = strip_fenced_code_blocks(raw)
        sections = split_h2_sections(stripped)
        intro = stripped.split("\n## Contents\n", 1)[0]
        parts = [intro]
        for title, body in sections.items():
            if title == "Context Window Impact":
                # Allowed: verbatim context-window shares ~0.5-0.6% / ~0.02%.
                continue
            parts.append(body)
        remaining_prose = "\n".join(parts)
        self.assertEqual(re.findall(r"\d+(?:\.\d+)?\s*%", remaining_prose), [])

if __name__ == "__main__":
    unittest.main()