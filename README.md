<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->
<!-- markdownlint-disable MD013 MD023 MD033 MD036 MD041 -->
<!-- A centred header needs inline HTML, a banner image, indented lines and badge
     lines past 80 columns, so those five rules are off for this file. The prose
     below still wraps at 80. -->
<div align="center">

  <img src="docs/assets/peritia-readme-banner.svg" alt="Peritia: expert skills for coding agents" height="120" />

  <!-- 1 release/version -->
  [![Release](https://img.shields.io/static/v1?label=release&message=v0.1.0&color=3b82f6&style=for-the-badge&labelColor=111a35)](https://github.com/plurano/peritia/releases/tag/v0.1.0)
  <!-- 2 CI/build -->
  [![Installer tests](https://img.shields.io/github/actions/workflow/status/plurano/peritia/installer.yml?branch=main&label=installer&style=for-the-badge&labelColor=111a35)](https://github.com/plurano/peritia/actions/workflows/installer.yml)
  [![Documentation](https://img.shields.io/github/actions/workflow/status/plurano/peritia/praetor-docs.yml?branch=main&label=docs&style=for-the-badge&labelColor=111a35)](https://github.com/plurano/peritia/actions/workflows/praetor-docs.yml)
  <!-- 3 standards -->
  [![REUSE](https://img.shields.io/github/actions/workflow/status/plurano/peritia/reuse.yml?branch=main&label=REUSE&style=for-the-badge&labelColor=111a35)](https://github.com/plurano/peritia/actions/workflows/reuse.yml)
  [![HISS-21](https://img.shields.io/badge/Standards-HISS--21-06b6d4?style=for-the-badge&labelColor=111a35)](AGENTS.md)
  <!-- 4 licence -->
  [![Licence](https://img.shields.io/badge/Licence-EUPL--1.2-3b82f6?style=for-the-badge&labelColor=111a35)](LICENSES/EUPL-1.2.txt)
  <!-- 5 support -->
  [![GitHub Sponsors](https://img.shields.io/badge/Sponsor-GitHub-8b5cf6?style=for-the-badge&labelColor=111a35&logo=githubsponsors&logoColor=white)](https://github.com/sponsors/lusoris)
  [![Ko-fi](https://img.shields.io/badge/Support-Ko--fi-8b5cf6?style=for-the-badge&labelColor=111a35&logo=kofi&logoColor=white)](https://ko-fi.com/lusoris)
  [![Discord](https://img.shields.io/badge/Discord-join-8b5cf6?style=for-the-badge&labelColor=111a35&logo=discord&logoColor=white)](https://discord.gg/xrNmh56vb7)

  **Expert skills for coding agents, each with its source, pinned commit and licence**

</div>

# Peritia

Peritia is a library of skills for people who work with coding agents. A skill is
a folder of instructions that the agent loads when a task calls for it: how to
find the cause of a bug, review a pull request, plan a change or write a
postmortem.

**[Documentation](https://plurano.github.io/peritia/)** ·
[Browse all skills](https://plurano.github.io/peritia/skills/library/) ·
[Documentation source](docs/index.md)

*Peritia* is Latin for expertise: practical skill that comes from experience
(from *peritus*, experienced). It is pronounced PEH-ree-tee-ah.

## Why Peritia

Skills are easy to find and hard to trust: copies lose their author, their
licence and the version they came from. Every skill here keeps all three.

- **Known origin.** `ORIGIN.md` names the upstream repository, the exact commit
  and what this library changed.
- **Checked licence.** The licence text ships in the skill's folder, and the
  repository's checks compare it with the declared licence.
- **A small install set.** The installer adds 18 skills, not the whole library,
  because every installed skill takes up context in every session.

## Get started

You need Git and Python 3. Get the repository and preview the install; `plan`
writes nothing:

```bash
git clone https://github.com/plurano/peritia.git
cd peritia
python3 tools/install_user_skills.py plan --tag v0.1.0
```

Then install for every coding client found on your machine, and check the result:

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

The installer supports Antigravity, Claude Code, Codex, Gemini CLI and opencode.
[Install](docs/install.md) covers the folders it uses, a single skill for one
project, updates and removal.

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

| Page | Covers |
| --- | --- |
| [Use a skill](docs/guide/use-a-skill.md) | what makes an agent load one, and how to ask for it |
| [Install set](https://plurano.github.io/peritia/skills/) | the installed skills and what each does |
| [Skill folder and licences](docs/reference/skill-folder.md) | the files of a skill and the licence rules |
| [Installer](docs/reference/installer.md) | every command and what it writes |
| [Adoption pipeline](docs/reference/adoption-pipeline.md) | how skills are found, judged and taken in |
| [Decision records](docs/adr/README.md) | why the repository works the way it does |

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

Peritia is in use and still early. Release v0.1.0 holds the 18 skills of the
install set. The `main` branch holds more than 250; those are not in a release
yet, so copy them from `main`. No measurement published here shows how much a
skill improves an agent's results.

The next release is 0.2.0, without a date. Its
[milestone](https://github.com/plurano/peritia/milestone/3) lists the open work, and
[Status and roadmap](docs/status.md) says what works today.

## Credits and licence

Every skill credits its upstream author and repository in its own `ORIGIN.md`;
[CREDITS.md](CREDITS.md) lists all of them. Upstream text keeps its own licence,
shipped beside the skill and recorded in `REUSE.toml`.

Text and code written here are licensed under the European Union Public Licence
1.2 ([LICENSES/EUPL-1.2.txt](LICENSES/EUPL-1.2.txt)). The repository follows the
[REUSE](https://reuse.software) specification.

## Standards and governance

<!-- praetor:readme-governance:start -->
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

[praetor-docs-badge]: https://github.com/plurano/peritia/actions/workflows/praetor-docs.yml/badge.svg
[praetor-docs-runs]: https://github.com/plurano/peritia/actions/workflows/praetor-docs.yml
<!-- praetor:readme-governance:end -->
