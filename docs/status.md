# Status and roadmap

Peritia is in use and still early: one release is out, and the library has grown
well past it.

## What works today

- [Release v0.1.0](https://github.com/plurano/peritia/releases/tag/v0.1.0)
  installs 18 skills for five coding clients. The installer is tested on Linux,
  macOS and Windows.
- `main` holds <!-- skills:count --> skills. For each adapted skill, the
  checker requires a 40-digit hexadecimal commit ID and checks the licence
  text. Skills written here, such as
  [front-page](https://github.com/plurano/peritia/tree/main/skills/front-page),
  record their origin as `own` and use the repository licence.
- The [adoption pipeline](reference/adoption-pipeline.md) finds, classifies and
  adopts skills from upstream repositories.

## What does not work yet

- The skills outside the install set are not in a release. Copy them from
  `main` until the next one.
- Upstream moves on after a skill is adopted. A skill here can be older than its
  source; `ORIGIN.md` names the exact commit.
- No published measurement shows how much a skill improves an agent's results.

## What comes next

The next release is 0.2.0. Its
[milestone](https://github.com/plurano/peritia/milestone/3) lists all open work.
The larger items are:

- [Survey and adopt external skill sources](https://github.com/plurano/peritia/issues/35)
- [Skills for CAD, finite-element work and technical drawings](https://github.com/plurano/peritia/issues/70)
- [Check installed skills for drift against the library](https://github.com/plurano/peritia/issues/33)
- [Cut the 0.2.0 release](https://github.com/plurano/peritia/issues/41)

There is no date for it. To propose a skill or report a problem,
[open an issue](https://github.com/plurano/peritia/issues/new).
