# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""MkDocs hook: give the figures of the built site the site's own colours.

Listed under `hooks:` in mkdocs.yml. tools/figures/build.mjs writes every SVG with fixed colours, and
an SVG in an image cannot read the variables of the page around it. After a build this hook puts the
colours of docs/stylesheets/site.css into the copies under site/assets/figures; the committed files
stay as the figure checks expect them. Each SVG keeps its light and its dark set. A browser picks
one by the colour scheme of the page, so the theme switch in the header changes the figure too.

A colour the stylesheet lacks, or an SVG without the expected colour lines, stops the build.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

STYLESHEET = "stylesheets/site.css"
FIGURES = "assets/figures"
# Variable in the SVG, and the site colour it takes.
COLOURS = {
    "accent": "link",
    "fg": "fg",
    "muted": "fg-2",
    "bg": "bg",
    "surface": "surface",
    "border": "border",
    "card-on": "surface-2",
}
LIGHT_LINE = re.compile(r"^svg \{ --accent:[^{}]*\}$", re.MULTILINE)
DARK_LINE = re.compile(r"^@media \(prefers-color-scheme: dark\) \{ svg \{ --accent:[^{}]*\} \}$", re.MULTILINE)
# Text on the accent colour is white upstream, which is hard to read on the light cyan of the dark scheme.
CHIP_LINE = re.compile(r"^\.chip \{ fill: #fff;", re.MULTILINE)


def scheme_colours(css: str, scheme: str) -> str:
    """Return the SVG variables of one colour scheme, read from the block that defines the site colours."""
    block = re.search(rf'^\[data-md-color-scheme="{scheme}"\] \{{\n([^}}]*--vx-bg:[^}}]*)\}}', css, re.MULTILINE)
    if block is None:
        raise ValueError(f"{STYLESHEET} has no colours for the scheme {scheme}")
    values = dict(re.findall(r"^\s*--vx-([a-z0-9-]+):\s*(#[0-9a-f]{6});", block[1], re.MULTILINE))
    missing = [name for name in COLOURS.values() if name not in values]
    if missing:
        raise ValueError(f"{STYLESHEET}, scheme {scheme}: no colour value for {', '.join(missing)}")
    return " ".join(f"--{name}:{values[site]};" for name, site in COLOURS.items())


def recolour(svg: str, light: str, dark: str) -> str:
    """Replace the three colour lines of one SVG; each must be there exactly once."""
    lines = (
        (LIGHT_LINE, f"svg {{ {light} }}"),
        (DARK_LINE, f"@media (prefers-color-scheme: dark) {{ svg {{ {dark} }} }}"),
        (CHIP_LINE, ".chip { fill: var(--bg);"),
    )
    for pattern, text in lines:
        svg, count = pattern.subn(text, svg)
        if count != 1:
            raise ValueError(f"expected one line like {pattern.pattern!r}, found {count}")
    return svg


def recolour_site(docs: Path, site: Path) -> int:
    """Recolour every figure of a built site and return how many files that were."""
    css = (docs / STYLESHEET).read_text(encoding="utf-8")
    light, dark = scheme_colours(css, "default"), scheme_colours(css, "slate")
    figures = sorted((site / FIGURES).glob("*.svg"))
    for path in figures:
        try:
            text = recolour(path.read_text(encoding="utf-8"), light, dark)
        except ValueError as error:
            raise ValueError(f"{path.name}: {error}") from error
        path.write_text(text, encoding="utf-8")
    return len(figures)


def on_post_build(config: Any, **_: Any) -> None:
    """MkDocs event: called once the site is written."""
    recolour_site(Path(config["docs_dir"]), Path(config["site_dir"]))
