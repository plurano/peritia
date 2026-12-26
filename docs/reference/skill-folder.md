# Skill folder and licences

Each skill is one directory under `skills/`:

| File | Holds |
| --- | --- |
| `SKILL.md` | the skill, in the form agent clients read |
| `ORIGIN.md` | upstream repository, path, pinned commit, licence, and what this library changed |
| Licence file | the upstream licence text under its own filename, such as `LICENSE`, `LICENSE.md` or `COPYING` |

Some skills ship more files, such as `references/`, which `SKILL.md` links to.

## ORIGIN.md

One `key: value` per line:

```text
upstream: <https://github.com/obra/superpowers>
path: skills/systematic-debugging
commit: bb92a77741419a4ab5f06e711a283343f1ada0c3
licence: MIT
changes: dropped two executable scripts; Markdown formatting normalised
```

A skill written in this repository says so there.

## Licence check

[`tools/check_skills.py`](https://github.com/plurano/peritia/blob/main/tools/check_skills.py)
compares the body of the licence file with the canonical SPDX text in
`LICENSES/` for the ID that `ORIGIN.md` declares. A `license` entry in the front
matter of `SKILL.md` must name the same licence or point to the licence file.
Keep vendored licence files unchanged.

### Copyright notices

A notice line starts with the word `Copyright` and a space, or with `©`. The
checker accepts exact notices from the SPDX template or from the reviewed
register
[`skills/licence-notices.yaml`](https://github.com/plurano/peritia/blob/main/skills/licence-notices.yaml).
It collapses whitespace before it matches a line and keeps case and
punctuation. Lettered clauses and wrapped template terms such as `Copyright and
Related Rights` stay in the body comparison.

Adoption lists each proposed notice in its report and writes a sorted register
without duplicates. Review each new line in the diff.

### Reviewed variants

A licence body that differs from the SPDX text needs an entry in
[`skills/licence-exceptions.yaml`](https://github.com/plurano/peritia/blob/main/skills/licence-exceptions.yaml).
The entry pins the SHA-256 of the original bytes and expires; category D expires
120 days after entry. It applies to `skills/<name>/LICENSE` only.

```yaml
exceptions:
  - rule: skill-licence-text
    path: skills/example/LICENSE
    spdx: MIT
    sha256: b05785f9f18e6716bab63424b11454513b9943a222595b70411009202fc592b5
    reason: Reviewed variant with an upstream attribution note.
    category: D
    entered: '2026-11-25'
    expires: '2027-03-25'
```

## Terms of the library

Text written or adapted in this repository is licensed under the European Union
Public Licence 1.2. Upstream text keeps its own licence, recorded per file in
`REUSE.toml` and shipped beside the skill.
[CREDITS.md](https://github.com/plurano/peritia/blob/main/CREDITS.md) lists every
upstream. The repository follows the [REUSE](https://reuse.software)
specification.

The upstream folder of `carrier-relationship-management` ships no licence file:
its `SKILL.md` declares Apache-2.0, and the upstream repository root carries
MIT. Peritia supplies the canonical Apache-2.0 text beside the skill, and
`CREDITS.md` records both licences.
