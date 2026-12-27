# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""MkDocs hook: give the figures of the built site the site's own colours.

Listed under `hooks:` in mkdocs.yml. tools/figures/build.mjs writes every SVG with fixed colours, and
an SVG in an image cannot read the variables of the page around it. After a build this hook puts the
colours of docs/stylesheets/site.css into the copies under site/assets/figures; the committed files
stay as the figure checks expect them. The source SVGs keep the digests recorded in the JSON sidecar. In the page,
CSS selects an explicit palette so a manual choice also works in a browser that caches the image.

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
# Tag fills emitted by the vendored interfig renderer (svg.ts, TONES).
TAG_TONES = {
    "#3b82f6": "blue",
    "#8b5cf6": "violet",
    "#10b981": "green",
    "#f59e0b": "amber",
    "#8b949e": "fg-2",
}
COLOURS.update({f"tag-{name}": name for name in TAG_TONES.values()})
LIGHT_LINE = re.compile(r"^svg \{ --accent:[^{}]*\}$", re.MULTILINE)
DARK_LINE = re.compile(r"^@media \(prefers-color-scheme: dark\) \{ svg \{ --accent:[^{}]*\} \}$", re.MULTILINE)
# Text on the accent colour is white upstream, which is hard to read on the light cyan of the dark scheme.
CHIP_LINE = re.compile(r"^\.chip \{ fill: #fff;", re.MULTILINE)


def resolve_colour(name: str, tokens: dict[str, str]) -> str | None:
    """Resolve local aliases before copying a colour into a standalone SVG."""
    for _ in range(len(tokens)):
        value = tokens.get(name, "")
        if re.fullmatch(r"#(?:[a-fA-F0-9]{3}){1,2}", value):
            return value
        alias = re.fullmatch(r"var\(\s*--vx-([a-z0-9-]+)\s*\)", value)
        if not alias:
            return None
        name = alias[1]
    return None


def scheme_colours(css: str, scheme: str) -> str:
    """Return the SVG variables of one colour scheme, read from the block that defines the site colours."""
    block = re.search(rf'^\[data-md-color-scheme="{scheme}"\] \{{\n([^}}]*--vx-bg:[^}}]*)\}}', css, re.MULTILINE)
    if block is None:
        raise ValueError(f"{STYLESHEET} has no colours for the scheme {scheme}")
    tokens = dict(re.findall(r"--vx-([a-z0-9-]+):\s*([^;]+?)[ \t]*;", block[1]))
    values = {name: resolve_colour(name, tokens) for name in COLOURS.values()}
    missing = [name for name, value in values.items() if not value]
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
    # The generator also puts white text on active edges inside animation keyframes.
    head, start, body = svg.partition("<style>")
    style, end, tail = body.partition("</style>")
    if not start or not end:
        raise ValueError("missing SVG stylesheet")
    style = re.sub(r"fill:\s*#fff(?=[\s;}])", "fill: var(--bg)", style)
    for colour, name in TAG_TONES.items():
        tail = tail.replace(f'fill="{colour}"', f'fill="var(--tag-{name})"')
    return head + start + style + end + tail


FIGURE_PICTURE = re.compile(r'(<figure class="praetor-figure"[^>]*>\s*)(<picture>.*?</picture>)\s*<figcaption>', re.DOTALL)
IMAGE_PATH = re.compile(r'((?:srcset|src)="[^"]*assets/figures/[-a-z0-9.]+)\.svg"')


def themed_pictures(match: re.Match[str]) -> str:
    """Keep the original source sizes, reduced-motion alternative and accessible description."""
    figure_id = re.search(r' id="([-a-z0-9]+)"', match[1])
    if not figure_id:
        raise ValueError("the scrollable diagram needs a figure id")
    caption = f"{figure_id[1]}-caption"
    pictures = [match[1], f'<div class="figure-scroll" role="region" tabindex="0" aria-labelledby="{caption}">']
    for scheme in ("default", "slate"):
        picture, count = IMAGE_PATH.subn(rf'\g<1>.{scheme}.svg"', match[2])
        if count != 2:
            raise ValueError("expected an animated figure and a reduced-motion alternative")
        pictures.append(picture.replace("<picture>", f'<picture data-palette="{scheme}">'))
    pictures.append(f'</div><figcaption id="{caption}">')
    return "".join(pictures)


def on_page_content(html: str, **_: Any) -> str:
    """Attach the variants only to the figures emitted by the figure hook."""
    return FIGURE_PICTURE.sub(themed_pictures, html)


def recolour_site(docs: Path, site: Path) -> int:
    """Recolour every figure of a built site and return how many files that were."""
    css = (docs / STYLESHEET).read_text(encoding="utf-8")
    light, dark = scheme_colours(css, "default"), scheme_colours(css, "slate")
    figures = sorted(path for path in (site / FIGURES).glob("*.svg")
                     if not path.name.endswith((".default.svg", ".slate.svg")))
    for path in figures:
        try:
            source = path.read_text(encoding="utf-8")
            for scheme, palette in (("default", light), ("slate", dark)):
                variant = path.with_suffix(f".{scheme}.svg")
                variant.write_text(recolour(source, palette, palette), encoding="utf-8")
        except ValueError as error:
            raise ValueError(f"{path.name}: {error}") from error
    return len(figures)


def on_post_build(config: Any, **_: Any) -> None:
    """MkDocs event: called once the site is written."""
    recolour_site(Path(config["docs_dir"]), Path(config["site_dir"]))
