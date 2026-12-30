<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->
<!-- markdownlint-disable MD013 -->
<!-- The badge, diagram and table lines run past 80 columns. The prose wraps at 80. -->

# Peritia

Peritia is a library of written instructions, called skills, that teach coding
agents how to do specific jobs well: find the cause of a bug, review a pull
request, plan a change or write a postmortem.

[![Release](https://img.shields.io/static/v1?label=release&message=v0.1.0&color=3b82f6)](https://github.com/plurano/peritia/releases/tag/v0.1.0)
[![Installer tests](https://img.shields.io/github/actions/workflow/status/plurano/peritia/installer.yml?branch=main&label=installer%20tests)](https://github.com/plurano/peritia/actions/workflows/installer.yml)
[![Licence](https://img.shields.io/badge/licence-EUPL--1.2-3b82f6)](LICENSES/EUPL-1.2.txt)

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/readme-phone.png">
  <img src="docs/assets/readme.png" width="100%" alt="peritia — expert skills, credit kept. A ladder leans against a cabinet of labelled drawers.">
</picture>

[Browse the library](https://plurano.github.io/peritia/skills/library/) ·
[Install the skills](https://plurano.github.io/peritia/install/) ·
[Try one skill](docs/guide/use-a-skill.md)

The installer supports Antigravity, Claude Code, Codex, Gemini CLI and
opencode. Release v0.1.0 includes 18 skills. You can also copy a single
folder from the library of more than 250 skills. Each one records its
source and licence.

## Get started

You need Git and Python 3.10 or later, on Windows Python 3.12 or later. Get the
repository and preview the install:

```bash
git clone https://github.com/plurano/peritia.git
cd peritia
python3 tools/install_user_skills.py plan --tag v0.1.0
```

This only prints what would happen: for each coding client on your machine, how
many skills it would get and in which folder. A client that is not installed is
skipped.

Then install them and check the result. If you already have a skill of the same
name, the installer keeps yours and skips its own:

```bash
python3 tools/install_user_skills.py install --tag v0.1.0 --apply
python3 tools/install_user_skills.py verify
```

Start a new session in your client and ask for a skill by name, or describe a
task from this table:

| Task | Skill |
| --- | --- |
| Find the cause of a bug | [`systematic-debugging`](skills/systematic-debugging/SKILL.md) |
| Review a pull request | [`brooks-review`](skills/brooks-review/SKILL.md) |
| Understand a new codebase | [`codebase-recon`](skills/codebase-recon/SKILL.md) |
| Plan a multi-step change | [`writing-plans`](skills/writing-plans/SKILL.md) |
| Prove that work is done | [`verification-before-completion`](skills/verification-before-completion/SKILL.md) |
| Write a postmortem | [`postmortem-writing`](skills/postmortem-writing/SKILL.md) |

If you only use Claude Code, version 2.1.275 or later, you can install a plugin
instead, without cloning the repository. It follows the `main` branch, so it can
hold a skill that is not in the release yet. Type this in a session:

```text
/plugin install peritia --marketplace plurano/peritia
```

[Install](docs/install.md) covers the folders it uses, a single skill for one
project, updates and removal.

## Why these skills

Skills are easy to find and hard to trust: copies lose their author, their
licence and the version they came from. Peritia keeps all three for each
skill it imports.

- **Imported skills.** `ORIGIN.md` names the source, pinned commit and changes.
  The checks compare the licence file in each folder with the declared licence.
- **Skills written here.** [front-page](skills/front-page/SKILL.md) records
  `upstream: own`. Its [EUPL licence](LICENSES/EUPL-1.2.txt) covers the whole folder,
  as [recorded in REUSE.toml](REUSE.toml) and
  explained in [Skill folder and licences](docs/reference/skill-folder.md).
- **A small default.** You get fewer than 20 skills, not the whole library,
  because every installed skill takes up space in your agent's working memory.

## How a skill reaches your agent

```mermaid
%%{init: {'theme': 'base', 'themeVariables': {'fontFamily': 'ui-sans-serif, Segoe UI, Helvetica, Arial, sans-serif', 'fontSize': '15px', 'primaryColor': '#111a35', 'primaryTextColor': '#e2e8f0', 'primaryBorderColor': '#3b82f6', 'lineColor': '#3b82f6', 'edgeLabelBackground': '#111a35', 'tertiaryColor': '#0b1020'}}}%%
flowchart TD
    up["Upstream skill<br/>one pinned commit"]:::input
    check{"Checks pass?<br/>licence, origin, text"}:::decide
    out["Not taken in"]:::input
    lib["Library<br/>one folder per skill"]:::step
    rel["Tagged release"]:::step
    inst["Installer<br/>links it into each client"]:::step
    agent["Your agent<br/>loads it for the task"]:::input

    up --> check
    check -- no --> out
    check -- yes --> lib
    lib --> rel
    rel --> inst
    inst --> agent

    classDef input fill:#0b1020,stroke:#06b6d4,stroke-width:2px,color:#e2e8f0
    classDef step fill:#111a35,stroke:#3b82f6,stroke-width:2px,color:#e2e8f0
    classDef decide fill:#111a35,stroke:#8b5cf6,stroke-width:2px,color:#e2e8f0
```

## Guides and reference

The [documentation site](https://plurano.github.io/peritia/) holds all of this,
with a [list of every skill](https://plurano.github.io/peritia/skills/library/).

| Page | Covers |
| --- | --- |
| [Use a skill](docs/guide/use-a-skill.md) | what makes an agent load one, and how to ask for it |
| [Install set](https://plurano.github.io/peritia/skills/) | the installed skills and what each does |
| [Skill folder and licences](docs/reference/skill-folder.md) | the files of a skill and the licence rules |
| [Installer](docs/reference/installer.md) | every command and what it writes |
| [Adoption pipeline](docs/reference/adoption-pipeline.md) | how skills are found, judged and taken in |

## Contribute

To change a skill or propose one, follow
[Add or change a skill](docs/guide/add-a-skill.md).
[CONTRIBUTING.md](CONTRIBUTING.md) holds the rules for the tools. Report a
security problem as [SECURITY.md](SECURITY.md) describes, not in an issue.

## Support

Ask on [Discord](https://discord.gg/xrNmh56vb7) or
[open an issue](https://github.com/plurano/peritia/issues/new). You can support the work through
[GitHub Sponsors](https://github.com/sponsors/lusoris) or
[Ko-fi](https://ko-fi.com/lusoris).

## Status and roadmap

Peritia is in use and still early. Release v0.1.0 holds 18 skills. The `main`
branch holds more than 250; the others are not in a release yet, so copy them
from `main`. No measurement published here shows how much a
skill improves an agent's results.

The next release is 0.2.0, without a date. Its
[milestone](https://github.com/plurano/peritia/milestone/3) lists the open work, and
[Status and roadmap](https://plurano.github.io/peritia/status/) says what works today.

## The name

*Peritia* is Latin for expertise: practical skill that comes from experience
(from *peritus*, experienced). It is pronounced PEH-ree-tee-ah.

## Credits and licence

Every skill taken from elsewhere credits its upstream author and repository in
its own `ORIGIN.md`; [CREDITS.md](CREDITS.md) lists all of them. Upstream text
keeps its own licence, shipped beside the skill and recorded in `REUSE.toml`.

Text and code written here are licensed under the European Union Public Licence
1.2 ([LICENSES/EUPL-1.2.txt](LICENSES/EUPL-1.2.txt)). The repository follows the
[REUSE](https://reuse.software) specification.

## Standards and governance

<!-- praetor:readme-governance:start -->
[![HISS Adopted][praetor-hiss-badge]][praetor-hiss-agents]
[![Documentation Governance][praetor-docs-badge]][praetor-docs-runs]

Praetor manages this repository's declared governance policy. This managed
block records adoption state; it is not a verification certificate.

**Verification**: `make verify-all` runs the repository's configured
verification cascade.

**HISS Audit**: `praetorctl audit` enforces policy, generated-surface
integrity, and the debt ratchet.

**Context Sync**: `praetorctl compile-context --verify` verifies every
generated agent context against `AGENTS.md`.

**Documentation**: `make docs-lint` enforces locked Markdown style and the
private scratch-link policy.

**Debt Baseline**: `.standards-baseline.json` anchors the debt ratchet at
0 recorded infractions; audit forbids growth.

[praetor-hiss-badge]: https://img.shields.io/badge/Standards-HISS%20Adopted-blue
[praetor-hiss-agents]: https://github.com/plurano/peritia/blob/HEAD/AGENTS.md
[praetor-docs-badge]: https://github.com/plurano/peritia/actions/workflows/praetor-docs.yml/badge.svg
[praetor-docs-runs]: https://github.com/plurano/peritia/actions/workflows/praetor-docs.yml
<!-- praetor:readme-governance:end -->
