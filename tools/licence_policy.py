# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Share SPDX declarations, licence classes and upstream file names."""

import re
from pathlib import Path

PERMISSIVE_LICENCES = frozenset({
    "MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC", "0BSD",
    "Zlib", "Unlicense", "CC0-1.0", "MIT-0",
})
# IDs and GNU suffixes verified against SPDX license-list-data v3.29.0 (json/licenses.json).
GNU_WEAK_LICENCES = frozenset({"LGPL-2.0", "LGPL-2.1", "LGPL-3.0"})
WEAK_LICENCES = GNU_WEAK_LICENCES | {"MPL-2.0", "EUPL-1.2"}
STRONG_LICENCES = frozenset({"AGPL-1.0", "AGPL-3.0", "GPL-1.0", "GPL-2.0", "GPL-3.0"})
SPDX_TABLE = tuple(sorted(PERMISSIVE_LICENCES | WEAK_LICENCES | STRONG_LICENCES | {"CC-BY-4.0"}))
SPDX_LOOKUP = {spdx.upper(): spdx for spdx in SPDX_TABLE}
_GNU_SPDX_VARIANTS = {
    f"{base}-{suffix}".upper(): (f"{base}-{suffix}", base)
    for base in GNU_WEAK_LICENCES | STRONG_LICENCES for suffix in ("only", "or-later")
} | {base.upper(): (f"{base}-only", base) for base in GNU_WEAK_LICENCES}

SPDX_IDS = frozenset(SPDX_TABLE) | {name for name, _ in _GNU_SPDX_VARIANTS.values()}

LICENSE_FILENAMES = (
    "LICENSE", "LICENCE", "COPYING",
    "LICENSE.md", "LICENSE.txt", "LICENCE.md", "LICENCE.txt", "COPYING.txt",
)
_LICENCE_BASENAME = r"(LICEN[SC]E|COPYING)(?:\.[A-Za-z0-9_-]+)?"
LICENSE_FILE_PATTERN = re.compile(rf"\b{_LICENCE_BASENAME}\b", re.IGNORECASE)
LICENSE_BASENAME_PATTERN = re.compile(rf"^{_LICENCE_BASENAME}$", re.IGNORECASE)

CANDIDATE_LICENCE_CLASSES = ("permissive", "weak")
# Attribution licences are read source by source: a repository joins ATTRIBUTION_SOURCES after a person
# has read which of its files the licence covers. Skills under them carry text only, never code files. The
# value is the copyright line of the MIT licence that covers the code examples inside that text.
ATTRIBUTION_LICENCES = frozenset({"CC-BY-4.0"})
ATTRIBUTION_SOURCES = {"sickn33/agentic-awesome-skills": "Copyright (c) 2026 Antigravity User"}
EXAMPLES_LICENCE = "MIT"
ATTRIBUTION_TEXT_SUFFIXES = (".md", ".txt")
ATTRIBUTION_TEXT_FILES = ("agents/openai.yaml",)  # display name, description and prompt of the skill
# Candidate discovery also searches free-form prose for filenames. Validation
# permits only complete pointers, using the same filename grammar as discovery.
LICENCE_POINTERS = re.compile(
    rf"(?:see license in |see |complete terms in )?(?P<name>{_LICENCE_BASENAME})", re.IGNORECASE,
)


def examples_notice(source: str) -> str:
    """Return the licence of the code examples in the text of an attribution source, as Markdown for ORIGIN.md."""
    template = Path(__file__).resolve().parent.parent / "LICENSES" / f"{EXAMPLES_LICENCE}.txt"
    text = template.read_text(encoding="utf-8").strip()
    text = text.replace("Copyright (c) <year> <copyright holders>", ATTRIBUTION_SOURCES[source.lower()])
    quoted = "\n".join(f"> {line}".rstrip() for line in text.splitlines())
    return f"\n# Licence of the code examples\n\nCode examples in the text of this skill keep the {EXAMPLES_LICENCE} licence of the source:\n\n{quoted}\n"


def reuse_terms(spdx: str, holder: str, source: str) -> tuple[str, str | list[str]]:
    """Return the licence expression and the copyright lines REUSE.toml states for a skill folder."""
    if spdx not in ATTRIBUTION_LICENCES:
        return spdx, holder
    return f"{spdx} AND {EXAMPLES_LICENCE}", [holder, ATTRIBUTION_SOURCES[source.lower()].removeprefix("Copyright (c) ")]


def licence_pointer_name(raw: str) -> str | None:
    """Return the filename in a complete front matter licence pointer."""
    match = LICENCE_POINTERS.fullmatch(" ".join(raw.split()))
    return match["name"] if match else None


def normalise_licence(raw: str) -> tuple[str, str, bool]:
    """Normalise a raw licence declaration.

    Returns (output_id, base_id, is_known).
    Keep unrecognised text for diagnostics and use "unknown" for empty declarations.
    """
    if not raw:
        return ("unknown", "unknown", False)
    val = raw.strip().strip("'\"").strip()
    val = re.sub(r"\s+licen[sc]e$", "", val, flags=re.IGNORECASE).strip()
    val = val.strip("'\"").strip()
    if not val or val.lower() == "unknown":
        return ("unknown", "unknown", False)

    if variant := _GNU_SPDX_VARIANTS.get(val.upper()):
        return (*variant, True)
    if base := SPDX_LOOKUP.get(val.upper()):
        return base, base, True
    return val, val, False


def licence_class(spdx: str) -> str:
    """Classify an SPDX identifier using the candidate policy."""
    identifier = spdx.strip()
    variant = _GNU_SPDX_VARIANTS.get(identifier.upper())
    base = variant[1] if variant else SPDX_LOOKUP.get(identifier.upper(), identifier)
    if base in PERMISSIVE_LICENCES:
        return "permissive"
    if base in WEAK_LICENCES:
        return "weak"
    if base in STRONG_LICENCES:
        return "strong"
    return "other"


def candidate_licence_id(raw: str, source: str = "") -> str | None:
    """Return a candidate SPDX ID safe to use as a canonical template filename.

    An attribution licence is a candidate only for a source whose terms were read.
    """
    spdx, _, known = normalise_licence(raw)
    if known and licence_class(spdx) in CANDIDATE_LICENCE_CLASSES:
        return spdx
    if known and spdx in ATTRIBUTION_LICENCES and source.lower() in ATTRIBUTION_SOURCES:
        return spdx
    return None


def is_attribution_text(path: str) -> bool:
    """Tell whether a file of a skill folder is text that an attribution licence may cover."""
    return path == "LICENSE" or path in ATTRIBUTION_TEXT_FILES or path.lower().endswith(ATTRIBUTION_TEXT_SUFFIXES)


def find_folder_licence_file(folder: Path) -> Path | None:
    """Find the first recognised upstream licence filename in priority order."""
    for name in LICENSE_FILENAMES:
        cand = folder / name
        if cand.is_file():
            return cand
    if folder.is_dir():
        for child in sorted(folder.iterdir()):
            if child.is_file() and LICENSE_BASENAME_PATTERN.match(child.name):
                return child
    return None
