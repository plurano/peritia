#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Write .claude-plugin/marketplace.json from install-set.txt, or check that it matches.

The plugin's source is the repository root and it names its skill folders, so only those load:
https://code.claude.com/docs/en/plugins/manifest-reference
The marketplace entry defines the plugin without a separate plugin.json:
https://code.claude.com/docs/en/plugins/marketplace-reference#strict-mode
Usage: plugin_marketplace.py write|check [ROOT]
"""
import json
import sys
from pathlib import Path

from check_skills import read_mapping
from install_user_skills import read_install_set

MARKETPLACE = Path(".claude-plugin/marketplace.json")


def repository(root: Path) -> dict:
    """Keep the plugin identity in step with the repository publishing it."""
    data = read_mapping(root / ".standards.yaml").get("repository")
    fields = ("owner", "name", "homepage", "description")
    if not isinstance(data, dict) or not all(isinstance(data.get(key), str) and data[key].strip() for key in fields):
        raise ValueError(".standards.yaml requires repository owner, name, homepage and description")
    return data


def render(root: Path) -> str:
    """Return the marketplace file for the skills that install-set.txt lists."""
    skills = [f"./skills/{name}" for name in read_install_set(root)]
    if not skills:
        raise ValueError("install-set.txt names no skill")
    if (root / MARKETPLACE.parent / "plugin.json").exists():
        raise ValueError("plugin.json conflicts with the marketplace skill list")
    repo = repository(root)
    owner = f"https://github.com/{repo['owner']}"
    document = {
        "name": repo["name"],
        "description": repo["description"],
        "owner": {"name": repo["owner"], "url": owner},
        "plugins": [{
            "name": repo["name"],
            "source": "./",
            "description": repo["description"],
            "homepage": repo["homepage"],
            "strict": False,
            "repository": f"{owner}/{repo['name']}",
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
        print(f"{MARKETPLACE} differs from install-set.txt or repository metadata; "
              "run: .venv/bin/python tools/plugin_marketplace.py write",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
