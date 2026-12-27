#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Write .claude-plugin/marketplace.json from install-set.txt, or check that it matches.

The plugin's source is the repository root and it names its skill folders, so only those load:
https://code.claude.com/docs/en/plugins/manifest-reference
Usage: plugin_marketplace.py write|check [ROOT]
"""
import json
import sys
from pathlib import Path

from install_user_skills import read_install_set

MARKETPLACE = Path(".claude-plugin/marketplace.json")
REPOSITORY = "https://github.com/plurano/peritia"
SUMMARY = "General skills for coding agents: debugging, reviews, planning, estimates, postmortems and front pages."


def render(root: Path) -> str:
    """Return the marketplace file for the skills that install-set.txt lists."""
    skills = [f"./skills/{name}" for name in read_install_set(root)]
    if not skills:
        raise ValueError("install-set.txt names no skill")
    document = {
        "name": "peritia",
        "description": SUMMARY,
        "owner": {"name": "Lusoris", "url": "https://github.com/plurano"},
        "plugins": [{
            "name": "peritia",
            "source": "./",
            "description": SUMMARY,
            "homepage": "https://plurano.github.io/peritia/",
            "repository": REPOSITORY,
            "skills": skills,
        }],
    }
    return json.dumps(document, indent=2) + "\n"


def main(argv: list[str]) -> int:
    """Write or check the file; return the exit status."""
    if len(argv) not in (1, 2) or argv[0] not in ("write", "check"):
        print(__doc__, file=sys.stderr)
        return 2
    root = Path(argv[1]) if len(argv) == 2 else Path(__file__).resolve().parent.parent
    path = root / MARKETPLACE
    try:
        wanted = render(root)
        if argv[0] == "write":
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(wanted.encode("utf-8"))
            return 0
        found = path.read_bytes()
    except (OSError, ValueError) as exc:
        print(f"plugin marketplace: {exc}", file=sys.stderr)
        return 1
    if found != wanted.encode("utf-8"):
        print(f"{MARKETPLACE} differs from install-set.txt; run: python3 tools/plugin_marketplace.py write",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
