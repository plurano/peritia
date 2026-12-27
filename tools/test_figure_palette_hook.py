# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Tests for tools/figure_palette_hook.py, the site colours of the figures."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import figure_palette_hook as hook

DOCS = Path(__file__).resolve().parent.parent / "docs"


class FigurePaletteTests(unittest.TestCase):
    """The tests use the real stylesheet and the real figures, so a change to either is seen."""

    def setUp(self) -> None:
        """Copy the committed figures into a temporary site."""
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.site = Path(holder.name)
        shutil.copytree(DOCS / hook.FIGURES, self.site / hook.FIGURES)
        self.css = (DOCS / hook.STYLESHEET).read_text(encoding="utf-8")

    def test_every_figure_takes_the_site_colours(self) -> None:
        """Both schemes come from the stylesheet and no upstream colour is left."""
        names = sorted(path.name for path in (self.site / hook.FIGURES).glob("*.svg"))
        self.assertTrue(names)
        self.assertEqual(hook.recolour_site(DOCS, self.site), len(names))
        for name in names:
            source = self.site / hook.FIGURES / name
            self.assertEqual(source.read_bytes(), (DOCS / hook.FIGURES / name).read_bytes())
            for scheme in ("default", "slate"):
                text = source.with_suffix(f".{scheme}.svg").read_text(encoding="utf-8")
                self.assertIn(hook.scheme_colours(self.css, scheme), text)
                for upstream in ("#0074d9", "#3396e8", "#1b1b1d", "#242526", "#1d2733"):
                    self.assertNotIn(upstream, text)
        self.assertEqual(hook.recolour_site(DOCS, self.site), len(names))

    def test_edge_label_contrast(self) -> None:
        """Animated labels and chips share the same readable foreground."""
        svg = (DOCS / hook.FIGURES / "skill-path.svg").read_text(encoding="utf-8")
        rule = "@keyframes x { 0% { fill: #fff } 90% { fill: var(--muted) } }"
        svg = svg.replace("</style>", rule + "</style>")
        self.assertIn(rule.replace("#fff", "var(--bg)"), hook.recolour(svg, "light", "dark"))

    def test_tag_fills(self) -> None:
        """Map the renderer's inline semantic tag colours without changing user text."""
        svg = (DOCS / hook.FIGURES / "skill-path.svg").read_text(encoding="utf-8")
        svg = svg.replace("</svg>", '<text class="tag" fill="#3b82f6">#3b82f6</text></svg>')
        self.assertIn('fill="var(--tag-blue)">#3b82f6', hook.recolour(svg, "light", "dark"))

    def test_explicit_picture_schemes(self) -> None:
        """Respect a manual choice even with the opposite system preference."""
        figure = json.loads((DOCS / hook.FIGURES / "skill-path.json").read_text(encoding="utf-8"))
        html = figure["html"].replace("{{base}}", "../assets/figures")
        output = hook.on_page_content(html)
        self.assertEqual(output.count("<figcaption "), 1)
        self.assertIn('role="region" tabindex="0" aria-labelledby="fig-skill-path-caption"', output)
        self.assertIn('<figcaption id="fig-skill-path-caption">', output)
        self.assertEqual(output.count("prefers-reduced-motion"), 2)
        hook.recolour_site(DOCS, self.site)
        for scheme in ("default", "slate"):
            for name in ("skill-path", "skill-path.static"):
                asset = f"{name}.{scheme}.svg"
                self.assertIn(f"../assets/figures/{asset}", output)
                text = (self.site / hook.FIGURES / asset).read_text(encoding="utf-8")
                self.assertEqual(text.count(hook.scheme_colours(self.css, scheme)), 2)
        self.assertEqual(hook.on_page_content("<picture>other</picture>"), "<picture>other</picture>")

    def test_short_hex_and_alias(self) -> None:
        """An SVG can use page variables only after resolving them."""
        css = self.css.replace("--vx-bg: #ffffff;", "--vx-bg: var(--vx-paper);\n  --vx-paper: #FaB;")
        self.assertIn("--bg:#FaB;", hook.scheme_colours(css, "default"))
        with self.assertRaisesRegex(ValueError, "no colour value for bg"):
            hook.scheme_colours(css.replace("#FaB", "var(--vx-bg)"), "default")

    def test_the_schemes_differ(self) -> None:
        """The dark set is not the light set."""
        self.assertNotEqual(hook.scheme_colours(self.css, "default"), hook.scheme_colours(self.css, "slate"))

    def test_a_missing_colour_stops_the_build(self) -> None:
        """A renamed site colour is an error that names it."""
        with self.assertRaisesRegex(ValueError, "scheme slate: no colour value for link"):
            hook.scheme_colours('[data-md-color-scheme="slate"] {\n' + "".join(
                f"  --vx-{name}: #000000;\n" for name in hook.COLOURS.values() if name != "link") + "}\n", "slate")

    def test_a_missing_scheme_stops_the_build(self) -> None:
        """A stylesheet without the scheme is an error."""
        with self.assertRaisesRegex(ValueError, "no colours for the scheme slate"):
            hook.scheme_colours("body { color: red; }", "slate")

    def test_an_svg_of_another_shape_stops_the_build(self) -> None:
        """A figure the generator writes differently is an error that names the file."""
        (self.site / hook.FIGURES / "other.svg").write_text("<svg/>", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "other.svg: expected one line"):
            hook.recolour_site(DOCS, self.site)

    def test_a_site_without_figures_is_fine(self) -> None:
        """No figure folder means nothing to do."""
        with tempfile.TemporaryDirectory() as empty:
            self.assertEqual(hook.recolour_site(DOCS, Path(empty)), 0)


if __name__ == "__main__":
    unittest.main()
