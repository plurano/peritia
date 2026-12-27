# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Tests for tools/figure_palette_hook.py, the site colours of the figures."""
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
            text = (self.site / hook.FIGURES / name).read_text(encoding="utf-8")
            for scheme in ("default", "slate"):
                self.assertIn(hook.scheme_colours(self.css, scheme), text)
            for upstream in ("#0074d9", "#3396e8", "#1b1b1d", "#242526", "#1d2733"):
                self.assertNotIn(upstream, text)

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
