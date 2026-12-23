<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# Peritia

Peritia is one library of expert skills for coding agents: methodology
(premise checks, verification before completion, root-cause analysis,
estimation, decision records, postmortems, peer review), multi-agent role
patterns, and domain experts. Each skill is adapted from an upstream source
and keeps that source's credit, licence and pinned commit.

**Community:** [Discord](https://discord.gg/xrNmh56vb7)

## The name

*Peritia* is Latin for expertise: practical skill that comes from experience
(from *peritus*, experienced). It is pronounced PEH-ree-tee-ah.

## Layout

One directory per skill under `skills/`:

| File | Holds |
| --- | --- |
| `SKILL.md` | the skill, in the form agent clients read |
| `ORIGIN.md` | upstream repository, path, pinned commit, licence, and what this library changed |
| Licence file | the upstream licence text under its selected filename, such as `LICENSE`, `LICENSE.md`, or `COPYING` |

A skill adapted from upstream lists its changes against the pinned upstream text
in `ORIGIN.md`. A skill written here says so there.
For adapted skills, the checker compares the complete licence file body with the
canonical SPDX text in `LICENSES/` for the ID declared in `ORIGIN.md`.
A front matter `license` declaration must identify the same licence or point
to the licence file.

Keep vendored licence files unchanged. Copyright notice lines start with the
word `Copyright` and a space, or with `©`, including `©2026` without a space.
Lettered clauses and wrapped template terms such as `Copyright and Related
Rights` stay in the body comparison.
The checker accepts exact notices from the selected SPDX template or the
reviewed [`skills/licence-notices.yaml`](skills/licence-notices.yaml) register.
It collapses whitespace before matching the line, preserving case and
punctuation. Adoption lists each proposed addition in its report and writes a
sorted, deduplicated register with the adopted skills. Review each new line in
the diff.

Pin a reviewed licence body variant at `skills/<name>/LICENSE` in
[`skills/licence-exceptions.yaml`](skills/licence-exceptions.yaml). Use the
SHA-256 of the original bytes and review the pin again when it expires.
Category D expires 120 days after entry. Other filenames still require a
matching body.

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

## Using it

Pin a release tag of this repository, the way you pin any upstream dependency,
and point your agent client's skill directory at the skills you want. A release
never changes after it is tagged; updates arrive as new tags.

To install one release for every coding client on a machine at once,
`tools/install_user_skills.py` clones the release at its tag, keeps its skills
in a store named after the tagged commit, and links each skill into the user
skill folder of every client it finds: Claude Code (`~/.claude/skills`), Codex
(`$CODEX_HOME/skills`), Antigravity (`~/.gemini/config/skills`), Gemini CLI
(`~/.gemini/skills`) and opencode (`~/.agents/skills`, which opencode reads
beside `~/.claude/skills`).

Coding clients enforce limits on user-scope skills (e.g. Codex lists at most 129
skills, measured 2026-10-15), so installing an entire library of ~200 skills
would cause clients to hide skills. Per operator decision
`peritia-client-distribution-20261016 = a`, the library keeps every skill, while
the user-scope installer installs only the curated skills named in
`install-set.txt` at the root of the release (never more than `INSTALL_LIMIT = 129`).
Release v0.1.0 pins the 18 curated skills (default small). Releases without
`install-set.txt` fall back to installing every skill in the release. The
`plan`, `install` and `verify` commands report which source decided
(`install set: 18 of 197 skills` or `no install set: all N skills`).

It never replaces an existing entry of the same name, and it prints a plan
unless you pass `--apply`. On Windows, where a symbolic link needs developer
mode or administrator rights, a refused link becomes a directory junction, and
the output names the mode it used:

```sh
python3 tools/install_user_skills.py plan --tag v0.1.0
python3 tools/install_user_skills.py install --tag v0.1.0 --apply
python3 tools/install_user_skills.py verify
python3 tools/install_user_skills.py uninstall --apply
```

`verify` compares every stored file with the sha256 recorded at install and
every link with its target, reports the install source, and fails on any change.
`uninstall` removes the links and the store and reports how many Peritia paths
remain (zero).

`python3 tools/install_user_skills.py drift` compares same-name skills across
installed client folders without changing any files. Each drifting name lists
its locations and short SHA-256 digests, followed by the first path that differs
between the two most common contents. The summary counts drifting names out of
all shared names in completed folders. Dangling links and links that leave a
skill's root are excluded from its digest. The text report gives the count and
first skipped path for each affected copy, even when there is no drift.
With `--json`, every reported copy includes a sorted `skipped_links` list, and
the `skipped` list shows affected copies for names without drift. The scan
continues after a folder error while time remains and lists each error on
stderr or in the JSON `errors` list. Each diagnostic starts with the configured
or discovered folder path as given. When a call fails, the detail names the
listed entry path before resolution or the canonical path inside a resolved
skill tree.

`DRIFT_SCAN_SECONDS` sets a 30-second scan budget for the whole drift run,
including all client folders and synced sets. One blocking call can still
overrun the deadline. The `drift_scan` docstring lists the deadline checks
in [`tools/install_user_skills.py`](tools/install_user_skills.py).

A failed synced-entry type query gets one diagnostic per folder, even if the
folder was already scanned or discovery stops. Discovery continues with its
siblings while time remains. When a scan or discovery hits the deadline, the
current folder's error gives the limit and elapsed time. If expiry is first
detected while reporting a queued type-query failure, that diagnostic keeps its
recorded detail. Any subsequent `not scanned` diagnostics give the limit and
elapsed time. If expiry stops synced-set discovery, the synced root reports
that discovery stopped. Confirmed children still awaiting a scan each get one
`not scanned` row and one error. Unlisted entries are unknown. The JSON
`folders` list gives each folder's `path` and `status` (`scanned`, `absent`,
`error`, or `not scanned`). The exit status is 2 on expiry or any folder error,
1 for drift without errors, or 0 otherwise.

## Census

`python3 tools/census.py run --out census.tsv` creates a deterministic TSV
inventory of public `SKILL.md` files from the repositories in
`tools/census-sources.json`. It pins each source head, records only tree
metadata (never skill contents), and fails closed after writing any rows it
could read. This is census data only; it does not classify or adopt skills.

Model stages query any server that speaks the OpenAI-compatible chat
completions and embeddings API, configured via command-line flags or
environment variables:

| Variable | Description |
| --- | --- |
| `PERITIA_LLM_BASE_URL` | base URL ending in `/v1` |
| `PERITIA_LLM_API_KEY` | bearer token for authorization (optional) |
| `PERITIA_LLM_MODEL` | model name for classification and task execution |
| `PERITIA_LLM_JUDGE_MODEL` | model name for overlap and rubric judging |
| `PERITIA_LLM_EMBED_MODEL` | model name for embeddings |

`python3 tools/classify.py run --census census.tsv --checkouts <folder> --out
classified.tsv --model <name>` labels each unique skill of a census on two axes,
what it does and which domain it serves, with a model served by any server that
speaks the OpenAI-compatible chat completions and embeddings API.
`<folder>` holds one checkout per source, named `<owner>__<name>`, at the census
pin. The answer is constrained to the label lists by a JSON schema and checked
again; a skill whose answer fails twice is written with status `error`, never
guessed. Classification resume checks the latest row for each blob against
the model, serving endpoint, classifier prompt, exact text sent, and effective
structured request settings. A changed fingerprint appends a revision.
Classification summaries and candidate selection use the same latest row for
each blob. Oversized histories fail with the file name and row cap.
[Classification tests](tools/test_classify.py)
`python3 tools/classify.py summary --out classified.tsv` counts the labels and
names the domains no skill serves.

`python3 tools/candidates.py run --census census.tsv --classified classified.tsv
--checkouts <folder> --out candidates.tsv` decides, for every unique skill the
census classified, whether it is an adoption candidate and under which licence,
with the evidence for that licence. A skill matches when functions are not only
`none` and either domains are not only `other` or functions include a core
engineering class; `match_clause` records whether each candidate was admitted
by `domain` or `core-function` (empty for refused rows). It resolves licences
beside the skill, in front matter, through upstream GitHub repositories for
sources marked with `--aggregator`, or from the repository licence, and groups
them into permissive, weak, strong, and other classes. Permissive and weak
licences become candidates, strong copyleft or conflicting aggregator licences
are reported for review, and non-engineering functions (`none`), other domains
when no core function applies, unresolvable licences, or untraced aggregator
sources are refused with the rule recorded. It collapses extra copies of a
skill inside the same source repository (client mirrors, translations under
locale folders) to one canonical candidate, refusing every other copy with
reason `copy-of:<canonical path>`. `python3 tools/candidates.py summary
--candidates candidates.tsv` reports counts per verdict, per clause, refused
copies, per licence class, and per domain among candidates.

`python3 tools/overlap.py run --candidates candidates.tsv --checkouts <folder>
--out overlap.tsv --groups groups.tsv --judge-model <name>` finds, for every
adoption candidate, skills it may overlap among other candidates and skills
already in `skills/`. A chat model judges whether each pair serves the same
use. The shortlist includes the k nearest neighbours by embedding cosine and
every item with the same normalised name.
Overlap resume checks the current skill blobs, judge model, serving endpoint,
prompts, and effective structured request settings. It appends judgments for
changed inputs and records failed judgments as unjudged. Each run builds
`groups.tsv`, writes the current candidate pairs with their current cosine and
rank to `groups.tsv.pairs.tsv`, then publishes `groups.tsv.generation.json`.
This version 2 manifest records `judge_endpoint` and `embed_endpoint` without
credentials, and `candidates_sha256` for the set of candidates it compared.
`groups_sha256` binds these to the groups file digest, and
`pairs_sha256` covers the pair snapshot. Copy all three files together.
Adoption stops if its candidate table holds a different set, for example after
an overlap run with `--limit` or with a checkout missing. Give both commands
the same table. Version 1 manifests do not record the set, so adoption cannot
check it. Rerun overlap to add it.
Tools from before version 2 cannot read this manifest. Before you go back to
them, keep a version 1 copy of all three files or rerun overlap with the older
tools.
Readers check the hashes and accept the older `<stem>.generation.json` name
only when `<groups>.generation.json` is absent.
A change to k or to the embedding space can drop an edge while its judgment
stays in `overlap.tsv`.
`python3 tools/overlap.py summary --overlap overlap.tsv --groups groups.tsv
--candidates candidates.tsv` uses the current pair snapshot to count unjudged
pairs alongside candidate and group totals. [Overlap tests](tools/test_overlap.py)

The optional embedding cache is JSON with `version: 2` and `namespaces`. Each
namespace is keyed by model, endpoint, preprocessing, and dimensions. Its
`vectors` map keys each embedding by the hash of the exact input text. Existing
version 2 entries can be reused by their stored text hash. Legacy vectors with
no input hash are preserved under `legacy_unbound` when saved. Select the model
with `--embed-model` or `PERITIA_LLM_EMBED_MODEL` and
the embedding endpoint with `--embed-base-url`, which defaults to `--base-url`
or `PERITIA_LLM_BASE_URL`. Overlap sends `PERITIA_LLM_API_KEY` to the judge
endpoint only, unless both endpoints are the same.

The embedding endpoint receives skill names and the first 600 characters of
each description. When the endpoints differ, overlap prints a warning and
also selects each candidate's top k neighbours locally by IDF-weighted token
cosine on the same text. Ties follow item ID. The reported rank is the best
from either list, and the cosine always comes from the embeddings. A separate
endpoint can add pairs and influence the order of semantic-only neighbours.
It cannot remove local matches or decide copies. A pair that is alike only in
meaning, with different wording, still depends on that endpoint to reach the
judge. If the combined shortlist
exceeds the pair limit, the run stops before judging and keeps the previous
results. Lower `--k`, pass fewer candidates, or let the judge's endpoint embed
as well. The generation manifest
checks that the files belong together. It cannot verify the vectors. Review
`groups.tsv.pairs.tsv` and the `copies` column before you adopt.

Base URLs require a scheme and host and reject queries and fragments.
Use `--embed-dims` to assert vector length or select between cached lengths.
Invalid namespace keys or dimensions are skipped with a warning. Malformed
vectors in a selected namespace fail with the cache path and entry key.
[Embedding cache tests](tools/test_overlap.py) cover reuse and migration.

`python3 -B tools/judge_groups.py run --groups groups.tsv --candidates candidates.tsv
--checkouts <folder> --cache <overlap-cache.json> --embed-model <name>
--eval-tasks tools/eval-tasks.json --out verdicts.tsv --trials-out trials.jsonl
--model <name> --judge-model <name>`
collapses cross-source near-copies before any model call. A front-matter source
field naming the other repository takes precedence. Otherwise, both sources
must be ranked and the normalised names must match. Group judging and grouped
adoption use cached cosine >= 0.97 only when overlap recorded the same
nonempty endpoint for judging and embedding and the selected embedding
endpoint matches it. Without `--embed-base-url`, the embedding endpoint is the
one `--base-url` names, so changing the judge's endpoint changes both; pass
`--embed-base-url` to keep this rule.
Otherwise, the full parsed descriptions must be nonempty and equal after
Unicode NFKC normalisation, case folding and whitespace collapse. This
comparison reads no cache, and a run that uses it says so on stderr.
Group judging compares and tries each candidate in the version whose blob ID
`candidates.tsv` records. If the checkout was edited since, it reads that
version from the Git history of the checkout, and stops if it is not there.
Version 1 manifests and older inputs lack endpoint IDs. Group judging then
warns and compares descriptions, and `--include-grouped` stops. Rerun overlap
with the original endpoints to record them. The overlap command that grouped
adoption prints for missing vectors leaves `<judge-url>` open and names the
recorded judge beside it. The judge receives `PERITIA_LLM_API_KEY`, so fill it
in only if you trust that endpoint, above all when the groups came from
someone else.
The lower `rank` in `tools/census-sources.json` wins,
with lexical source order breaking ties. The remaining members vote for one
primary function class. Ties follow `classify.FUNCTIONS` order. Only the three
tasks for that class run. Deterministic
regular expression assertions decide pass/fail across k trials per task, reporting
pass@k and pass^k. `keep-better` requires a rule-score gap >= 0.34 over every other
member. `keep-both` requires opposite tasks with 3/3 versus 0/3 passes for every
pair; incomplete or inconclusive evidence yields `person-decides` with scores.
Rubric scores remain advisory and never select a verdict. `verdicts.tsv` records
`copies` as a JSON mapping of member to `copy-of:<original>`, `primary_class`,
`decided_by`, kept and dropped skills, and scores. Existing skills under `skills/`
are never dropped; losing or being identified as a copy yields `replace-proposed`
for human review. Trial resume reuses an answer when the skill text, task
prompt, chat message layout, model, endpoint, temperature, and seed match.
Changed assertions or grader versions trigger local grading. Changed rubrics
or judge requests trigger model judging. Each group, member, task ID, and
trial has its own record, including slots that reuse the same answer. A
current slot is reused without another model call or append.
Legacy and unsupported records stay in `trials.jsonl` and are skipped.
The embedding endpoint defaults to the chat endpoint, including its
`PERITIA_LLM_BASE_URL` fallback. Pass `--embed-base-url` when the cache was
produced at a different endpoint and `--embed-dims` when multiple lengths match.
`python3 -B tools/judge_groups.py summary --verdicts verdicts.tsv` reports counts
per verdict, kept and dropped skills, and models used.
[Trial resume tests](tools/test_judge_groups.py)

Migration: When vectors decide copies, callers that pass `--cache` need
`--embed-model` or its environment equivalent. Group judging and grouped adoption need `--embed-base-url` when
embeddings come from a different endpoint. Cache v2 quarantines legacy vectors
under `legacy_unbound`. Classification and overlap archive legacy TSVs as
`*.legacy-N.tsv` and append revisions to the fingerprinted TSVs. Rerun overlap
to produce the current pair snapshot and generation manifest. Trial JSONL appends v2 records and
preserves older lines. In Python, use `load_embeddings` in place of
`load_cache` and `latest_classifications` in place of `done_blobs`.
`get_embeddings` and `load_embeddings` return vectors keyed by item ID.
`get_embeddings` takes a cache path and embedding identity.
`resolve_copies` takes `CopyEmbeddingInputs` for cache identity and the
verified `endpoints` from `open_overlap_generation` for vector matching.
`collapse_copies` requires an explicit `use_vectors` keyword.
`load_done_trials` returns a `TrialHistory` with separate reuse and slot indexes.

`python3 -B tools/adopt_skills.py --candidates candidates.tsv --groups groups.tsv --census census.tsv --checkouts <folder> --root .` previews adoption in census order. Add `--apply` to write accepted skills, upstream attribution in `REUSE.toml` and `CREDITS.md`, and rebuild `skills/INDEX.tsv`, downloading missing licence texts into `LICENSES/` with `reuse`.

When vectors decide copies, `--include-grouped` reads a compatible namespace
from `--cache` and requires `--embed-model` or `PERITIA_LLM_EMBED_MODEL`. When
descriptions decide, it needs neither. Use `--embed-base-url` and
`--embed-dims` as in group judging. If the namespace is missing or incompatible,
populate it with `python3 tools/overlap.py run --cache <path> --embed-model <name>`
using the embedding endpoint and dimensions. If a matching namespace lacks
current vectors, adoption reports each affected group. It refuses the copies
that the other vectors or a front-matter source field show, and defers the rest
as `missing-embedding-vector`, except an original that such a field names. If
the text of a member cannot be read at its census pin, the group is deferred in
the same way as `missing-skill-text`, also when descriptions decide.
Without `--include-grouped`, grouped candidates wait for the group judge
and adoption needs no cache or
embedding model. Grouped adoption compares the skill texts at the census pins,
so edits in a checkout do not count. It reads `tools/census-sources.json` ranks and
refuses copies as `copy-of:<original candidate>`. Surviving members run the
same checks as overlap-free candidates. An original refused by a check does
not promote its copy.

`--report <path>` writes `adopt-report.tsv` there; without it no report file is written, and the repository root and tool-owned root outputs (`.adopt-publish.journal.json`, `.adopt-skills.lock`, `REUSE.toml`, `CREDITS.md`, and `skills/INDEX.tsv`) are refused as report locations. Each skill comes from its census pin, with its licence text and an `ORIGIN.md`; collisions receive an owner suffix. Opening code fences without an info string in Markdown files get language `text` and record that in `ORIGIN.md`. Folders exceeding 200 files or 2 MiB, symlinks, unsafe paths, missing licence text, and failures of the skill checker, repository markdown gate, or HISS gate (staging the skill alone in a temporary root with `.standards.yaml` and `.standards-baseline.json` under `praetorctl baseline --verify --all-violations`) are refused individually; markdown and HISS refusals report the failing rule IDs and file. A missing `praetorctl` binary fails the run. `skills/INDEX.tsv` lists every directory under `skills/` with columns `skill`, `source` (`owner/repo` from `ORIGIN.md` or `peritia`), `functions`, `domains` (from `--candidates` for census skills, `;`-separated, empty otherwise), and `overlap_group` (the group ID from `--groups`, empty otherwise), keeping values for existing skills not named by census inputs. Both modes print the same report and counts per primary function class; previews leave the repository and supplied checkout sparse patterns unchanged, fetching missing candidate blobs at their pin to evaluate every candidate. `--apply` stages every output under the repository root before moving files into place, rolls back completed moves on failure, and keeps the publish journal and staging folder while naming each backup path if rollback or journal removal fails. Two `--apply` runs in one repository wait for each other through `.adopt-skills.lock` for up to 30 s, then stop with an error. A crash mid-publish leaves `.adopt-publish.journal.json`, which refuses previews and causes the next `--apply` to roll the interrupted publication back before proceeding, undoing only completed renames whose staged source is gone and leaving the rest alone while keeping the journal and staged backups if any recovery step fails (tested in [tools/test_adopt_skills.py](tools/test_adopt_skills.py)).

## Closing an issue from a pull request

A pull request may say `Closes #N` (or `Fixes`, `Resolves`) only when it covers
every requirement the issue lists: the list items under "Done when",
"Acceptance criteria" or "Acceptance", and every task-list item. Otherwise write
`Refs #N`. The body covers them under a heading `Covers #N`, one item per
requirement, with a code span or a URL as evidence:

```markdown
## Covers #12

- The parser reads tabs -> `tools/test_parser.py`
```

The workflow "Closing scope" runs
[`tools/check_closing.py`](tools/check_closing.py), which also reads closing
keywords in the title and in commit messages. Run it before opening a pull
request, with the body saved as `body.md` (`make tools` installs the Markdown
parser it needs, and `gh` reads the issues):

```bash
git log --format=%B origin/main..HEAD > commits.txt
make tools
.venv/bin/python tools/check_closing.py --repo plurano/peritia --title "feat: my title" --body body.md --commits commits.txt
```

## Credits

Every skill credits its upstream author and repository in its own `ORIGIN.md`.
The list of upstreams is in [CREDITS.md](CREDITS.md).

## Licence

Text written or adapted in this repository is licensed under the European
Union Public Licence 1.2 ([LICENSES/EUPL-1.2.txt](LICENSES/EUPL-1.2.txt)).
Upstream text keeps its own licence, recorded per file in `REUSE.toml` and
shipped beside the skill under the selected licence filename. The repository
follows the [REUSE](https://reuse.software) specification.

Peritia supplies the canonical Apache-2.0 text in [`skills/carrier-relationship-management/LICENSE`](skills/carrier-relationship-management/LICENSE). The pinned upstream skill folder contains only `SKILL.md`, which declares Apache-2.0, and the upstream repository root carries MIT. [CREDITS.md](CREDITS.md) records both licences for the source.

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
