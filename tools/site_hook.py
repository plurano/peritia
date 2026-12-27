# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""MkDocs hook: write the skill lists of the documentation site from skills/.

Listed under `hooks:` in mkdocs.yml. Three markers in a page are replaced when the site is built:

  <!-- skills:count -->        the number of skills in the library
  <!-- skills:install-set -->  one table with the skills named in install-set.txt
  <!-- skills:library -->      one heading and table per upstream repository, largest first,
                               and one for the skills written here

Nothing is committed, so a list cannot fall behind the library. Names and descriptions come from
the front matter of SKILL.md, source and licence from ORIGIN.md. Both hold upstream text, so every
value is escaped and written as HTML. A skill that lacks one of the four values stops the build.
"""

from __future__ import annotations

import html
import re
from pathlib import Path
from typing import Any, NamedTuple

import yaml

ROOT = Path(__file__).resolve().parent.parent
# Text between a marker and its end marker is what a reader of the plain file sees; the site replaces it.
MARKER = re.compile(r"<!-- skills:([a-z-]+) -->(?:(?:(?!<!-- skills:).)*?<!-- /skills -->)?", re.DOTALL)
FRONT_MATTER = re.compile(r"\A---\n(.*?)\n---(?:\n|\Z)", re.DOTALL)
UPSTREAM = re.compile(r"^upstream:[^\S\n]*<?https://github\.com/([\w.-]+/[\w.-]+?)/?>?[^\S\n]*$", re.MULTILINE)
LICENCE = re.compile(r"^licence:[^\S\n]*(\S.*?)[^\S\n]*$", re.MULTILINE)
# A skill written in this repository has no upstream and carries the repository's own licence.
OWN = re.compile(r"^upstream:[^\S\n]*own[^\S\n]*$", re.MULTILINE)
OWN_LICENCE = "EUPL-1.2"


class Skill(NamedTuple):
    """What the site shows about one skill."""

    name: str
    description: str
    source: str
    licence: str


def read_skill(folder: Path) -> Skill:
    """Read one skill folder; a missing value is an error that names the folder."""
    front = FRONT_MATTER.match((folder / "SKILL.md").read_text(encoding="utf-8-sig"))
    if front is None:
        raise ValueError(f"{folder.name}: SKILL.md has no front matter")
    fields = yaml.safe_load(front[1])
    if not isinstance(fields, dict):
        raise ValueError(f"{folder.name}: the front matter of SKILL.md is not a mapping")
    description = fields.get("description")
    origin = (folder / "ORIGIN.md").read_text(encoding="utf-8-sig")
    source, licence = UPSTREAM.search(origin), LICENCE.search(origin)
    if not isinstance(description, str) or not description.strip():
        raise ValueError(f"{folder.name}: SKILL.md has no description")
    if OWN.search(origin):
        return Skill(folder.name, " ".join(description.split()), "", OWN_LICENCE)
    if source is None or licence is None:
        raise ValueError(f"{folder.name}: ORIGIN.md names no GitHub upstream or no licence")
    return Skill(folder.name, " ".join(description.split()), source[1], licence[1])


def read_library(root: Path) -> list[Skill]:
    """Read every skill folder under skills/, sorted by name."""
    folders = sorted(path.parent for path in (root / "skills").glob("*/SKILL.md"))
    if not folders:
        raise ValueError(f"no skills under {root / 'skills'}")
    return [read_skill(folder) for folder in folders]


def read_install_set(root: Path, library: list[Skill]) -> list[Skill]:
    """Return the skills install-set.txt names; a name the library lacks is an error.

    A comment starts at `#`, also behind a name, as the installer reads the file.
    """
    by_name = {skill.name: skill for skill in library}
    lines = (root / "install-set.txt").read_text(encoding="utf-8").splitlines()
    names = [name for name in (line.split("#", 1)[0].strip() for line in lines) if name]
    unknown = [name for name in names if name not in by_name]
    if unknown:
        raise ValueError(f"install-set.txt names skills the library lacks: {', '.join(unknown)}")
    return [by_name[name] for name in names]


def table(skills: list[Skill], repo_url: str) -> str:
    """Write one HTML table without blank lines, which Markdown passes through untouched."""
    base = html.escape(repo_url.rstrip("/"))
    rows = [
        f'<tr><td><a href="{base}/tree/main/skills/{html.escape(skill.name)}">{html.escape(skill.name)}</a></td>'
        f"<td>{html.escape(skill.description)}</td><td>{html.escape(skill.licence)}</td></tr>"
        for skill in skills
    ]
    head = "<thead><tr><th>Skill</th><th>What it does and when it loads</th><th>Licence</th></tr></thead>"
    return "\n".join([f'<table class="skill-list">{head}<tbody>', *rows, "</tbody></table>"])


def library_sections(library: list[Skill], repo_url: str) -> str:
    """Write one section per upstream repository, the one with most skills first."""
    groups: dict[str, list[Skill]] = {}
    for skill in library:
        groups.setdefault(skill.source, []).append(skill)
    ordered = sorted(groups.items(), key=lambda item: (-len(item[1]), item[0].lower()))
    sections = []
    for source, skills in ordered:
        if not source:
            sections.append(f"## Written for this library\n\n{table(skills, repo_url)}")
            continue
        shown = source.replace("_", r"\_")  # an underscore at an edge would start emphasis
        noun = "skill" if len(skills) == 1 else "skills"
        intro = f"{len(skills)} {noun} from [github.com/{shown}](https://github.com/{source})."
        sections.append(f"## {shown}\n\n{intro}\n\n{table(skills, repo_url)}")
    return "\n\n".join(sections)


def render(markdown: str, root: Path, repo_url: str) -> str:
    """Replace the markers of one page; an unknown marker is an error."""
    if MARKER.search(markdown) is None:
        return markdown
    library = read_library(root)
    values = {
        "count": lambda: str(len(library)),
        "install-set": lambda: table(read_install_set(root, library), repo_url),
        "library": lambda: library_sections(library, repo_url),
    }

    def replace(match: re.Match[str]) -> str:
        """Return the text for one marker; an unknown name stops the build."""
        if match[1] not in values:
            raise ValueError(f"unknown marker {match[1]}")
        return values[match[1]]()

    return MARKER.sub(replace, markdown)


def on_page_markdown(markdown: str, config: Any, **_: Any) -> str:
    """MkDocs event: called with the Markdown of each page."""
    return render(markdown, ROOT, config["repo_url"])
