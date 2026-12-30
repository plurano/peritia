---
hide:
  - navigation
  - toc
---

<!-- markdownlint-disable MD013 MD033 MD041 -->

<div class="vx-hero" markdown>

<div class="vx-hero__intro" markdown>

# Peritia

Peritia is a library of written instructions, called skills, that teach coding
agents how to do specific jobs well: find the cause of a bug, review a pull
request, plan a change or write a postmortem. You install them once; your agent
loads one when a task calls for it.

[Install the skills](install.md){ .md-button .md-button--primary }
[Browse the library](skills/library.md){ .md-button }

</div>

<div class="vx-hero__command" markdown>

<picture>
  <source media="(max-width: 600px)" srcset="assets/readme-phone.png">
  <img src="assets/readme.png" width="100%" alt="peritia — expert skills, credit kept. A ladder leans against a cabinet of labelled drawers.">
</picture>

Preview the install before writing any files

```bash
git clone https://github.com/plurano/peritia.git
cd peritia
python3 tools/install_user_skills.py plan --tag v0.1.0
```

</div>

</div>

## Start here

<div class="vx-steps" markdown>

1. [Install the skills](install.md) for the coding clients on your machine, or
   copy a single one into a project.
2. [Use a skill](guide/use-a-skill.md): what makes an agent load one and how to
   ask for it by name.
3. [See what is installed](skills/index.md), then browse
   [the whole library](skills/library.md) of <!-- skills:count --> skills.
4. [Add or change a skill](guide/add-a-skill.md) and send it back.

</div>

Something wrong or missing? [Open an issue](https://github.com/plurano/peritia/issues)
or ask on [Discord](https://discord.gg/xrNmh56vb7).

## Pick a task

<div class="grid cards vx-backends" markdown>

- [Find the cause of a bug](https://github.com/plurano/peritia/tree/main/skills/systematic-debugging)

    systematic-debugging

- [Review a pull request](https://github.com/plurano/peritia/tree/main/skills/brooks-review)

    brooks-review

- [Understand a new codebase](https://github.com/plurano/peritia/tree/main/skills/codebase-recon)

    codebase-recon

- [Plan a multi-step change](https://github.com/plurano/peritia/tree/main/skills/writing-plans)

    writing-plans

- [Prove that work is done](https://github.com/plurano/peritia/tree/main/skills/verification-before-completion)

    verification-before-completion

- [Record a decision](https://github.com/plurano/peritia/tree/main/skills/architecture-decision-records)

    architecture-decision-records

- [Trace a slow system](https://github.com/plurano/peritia/tree/main/skills/brendangregg-use-tsa)

    brendangregg-use-tsa

- [Write a postmortem](https://github.com/plurano/peritia/tree/main/skills/postmortem-writing)

    postmortem-writing

</div>

## How a skill reaches your agent

```figure
skill-path
```

<div class="vx-pair" markdown>

<div markdown>

## What an adopted skill keeps

An adopted skill keeps its upstream text, licence and credit; its `ORIGIN.md`
lists what this library changed. The
[adoption pipeline](reference/adoption-pipeline.md) describes each check.

</div>

<div markdown>

## The name

*Peritia* is Latin for expertise: practical skill that comes from experience
(from *peritus*, experienced). It is pronounced PEH-ree-tee-ah.

</div>

</div>
