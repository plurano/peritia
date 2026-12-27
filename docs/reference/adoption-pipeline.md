# Adoption pipeline

The pipeline takes skills from many upstream repositories into the library. You
need it only to survey or adopt skills in bulk; to add one skill by hand, see
[Add or change a skill](../guide/add-a-skill.md).

| Step | Tool | Result |
| --- | --- | --- |
| 1. Take the census | `tools/census.py` | every public `SKILL.md` of the listed repositories |
| 2. Classify | `tools/classify.py` | what each skill does and which domain it serves |
| 3. Pick candidates | `tools/candidates.py` | which skills qualify, and under which licence |
| 4. Find overlap | `tools/overlap.py` | groups of skills that serve the same use |
| 5. Judge groups | `tools/judge_groups.py` | which member of a group to keep |
| 6. Adopt | `tools/adopt_skills.py` | the skill folders with origin, credit and licence |
| 7. Refresh | `tools/refresh_skills.py` | adopted skills at a newer upstream commit |

Steps 2, 4 and 5 call a model. Every step pins its input, and an answer that
cannot be checked is recorded as an error, never guessed.

`<folder>` in the commands holds one checkout per source, named
`<owner>__<name>`, at the commit the census recorded.

The tools need the packages that `make tools` installs into `.venv`, so run it
once before the first step.

Adoption also runs the [`reuse`](https://reuse.software/) command when it needs a
licence text that `LICENSES/` does not hold yet. `make tools` does not install
it. Put it on your `PATH`, for example with `pipx install reuse`.

## Model server

The model steps query any server that speaks the OpenAI-compatible chat
completions and embeddings API. Set it with flags or environment variables:

| Variable | Holds |
| --- | --- |
| `PERITIA_LLM_BASE_URL` | base URL ending in `/v1` |
| `PERITIA_LLM_API_KEY` | bearer token (optional) |
| `PERITIA_LLM_MODEL` | model for classification and task execution |
| `PERITIA_LLM_JUDGE_MODEL` | model for overlap and rubric judging |
| `PERITIA_LLM_EMBED_MODEL` | model for embeddings |

A base URL needs a scheme and a host; one with a query or a fragment is refused.

## 1. Census

```bash
.venv/bin/python -B tools/census.py run --out census.tsv
```

The census lists the public `SKILL.md` files of the repositories in
`tools/census-sources.json`. It pins the head of each source and records tree
metadata only, never the content of a skill. When a source cannot be read, it
writes the rows it has and fails.

## 2. Classification

```bash
.venv/bin/python -B tools/classify.py run --census census.tsv --checkouts <folder> \
  --out classified.tsv --model <name>
.venv/bin/python -B tools/classify.py summary --out classified.tsv
```

Each unique skill gets labels on two axes: what it does, and which domain it
serves. A JSON schema limits the answer to the label lists, and the tool checks
it again. A skill whose answer fails twice gets the status `error`.

A resumed run compares the latest row of each skill with the model, the
endpoint, the prompt, the exact text sent and the request settings, and appends
a revision when one of them changed. The summary and the next step read the same
latest rows. A table with more rows than the tool's limit is refused by name
instead of being read in part. `summary` also names the domains no skill serves.

## 3. Candidates

```bash
.venv/bin/python -B tools/candidates.py run --census census.tsv --classified classified.tsv \
  --checkouts <folder> --out candidates.tsv
.venv/bin/python -B tools/candidates.py summary --candidates candidates.tsv
```

A skill qualifies when it has a function other than `none` and either serves a
listed domain or has a core engineering function. The column `match_clause`
says which of the two admitted it.

The licence is looked up beside the skill, in its front matter, in the upstream
repository for sources marked with `--aggregator`, and in the repository
licence:

| Licence | Verdict |
| --- | --- |
| permissive or weak copyleft | candidate |
| strong copyleft, or conflicting statements in an aggregator | reported for review |
| not resolvable, or an aggregator source that cannot be traced | refused, with the rule recorded |

Further copies inside one source repository, such as client mirrors and
translations, are refused as `copy-of:<canonical path>`.

## 4. Overlap

```bash
.venv/bin/python -B tools/overlap.py run --candidates candidates.tsv --checkouts <folder> \
  --out overlap.tsv --groups groups.tsv --judge-model <name> \
  --cache <overlap-cache.json> --embed-model <name>
.venv/bin/python -B tools/overlap.py summary --overlap overlap.tsv --groups groups.tsv \
  --candidates candidates.tsv
```

For every candidate the tool shortlists the nearest neighbours by embedding and
every skill with the same normalised name, among the other candidates and the
library. A chat model then judges whether each pair serves the same use. A
resumed run judges pairs again when their text, the model, the endpoint, the
prompts or the settings changed. A judgment that fails is recorded as unjudged,
and `summary` counts those pairs.

Keep the cache file: group judging and grouped adoption read the same vectors
when they decide which skills are copies.

### Files that belong together

Each run writes three files. Copy them together; readers check their hashes.

| File | Holds |
| --- | --- |
| `groups.tsv` | the groups |
| `groups.tsv.pairs.tsv` | the current pairs with cosine and rank |
| `groups.tsv.generation.json` | `judge_endpoint` and `embed_endpoint` without credentials, `groups_sha256` and `pairs_sha256` for the other two files, and `candidates_sha256` for the set of candidates compared |

Adoption stops when its candidate table holds a different set, for example after
an overlap run with `--limit` or with a checkout missing. Give both commands the
same table. Version 1 manifests do not record the set, and tools from before
version 2 cannot read the current one; keep a version 1 copy of all three files
before you go back to older tools. The older name `<stem>.generation.json` is
accepted only when the current one is absent.

A change to `--k` or to the embeddings can drop an edge while its judgment stays
in `overlap.tsv`.

### Embeddings from another endpoint

`--embed-base-url` names a separate embedding endpoint; it defaults to the chat
endpoint. The embedding endpoint receives skill names and the first 600
characters of each description. `PERITIA_LLM_API_KEY` goes to the judge endpoint
only, unless both are the same.

When the endpoints differ, the tool prints a warning and also picks neighbours
locally by weighted words. A separate endpoint can then add pairs and influence
their order, but it cannot remove local matches or decide copies. A pair that is
alike only in meaning still depends on it.

If the shortlist exceeds the pair limit, the run stops before judging and keeps
the previous results. Lower `--k`, pass fewer candidates, or let the judge's
endpoint embed as well.

The manifest shows that the files belong together. It cannot verify the vectors,
so review `groups.tsv.pairs.tsv` and the `copies` column before you adopt.

### Embedding cache

The optional cache is JSON with `version: 2` and `namespaces`, one per model,
endpoint, preprocessing and vector length. Vectors are stored by the hash of the
exact input text. `--embed-dims` asserts the length or selects between cached
lengths. Older vectors without an input hash are kept under `legacy_unbound` and
not used. An invalid namespace is skipped with a warning; a malformed vector in
the selected one is an error that names the file and the entry.

## 5. Group judging

```bash
.venv/bin/python -B tools/judge_groups.py run --groups groups.tsv \
  --candidates candidates.tsv --checkouts <folder> \
  --cache <overlap-cache.json> --embed-model <name> \
  --eval-tasks tools/eval-tasks.json --out verdicts.tsv \
  --trials-out trials.jsonl --model <name> --judge-model <name>
.venv/bin/python -B tools/judge_groups.py summary --verdicts verdicts.tsv
```

### Copies

Near-copies from different sources collapse before any model call. The original
is the one another skill's front matter names as its source. Otherwise both
sources must be ranked and the normalised names must match; the lower `rank` in
`tools/census-sources.json` wins, and source order breaks a tie. In addition:

- When overlap recorded one endpoint for judging and embedding, and the selected
  embedding endpoint is the same, the cached cosine must be at least 0.97.
- In every other case the full descriptions must be equal after Unicode NFKC
  normalisation, case folding and whitespace collapse. This reads no cache, and
  the run says so on stderr.

`--base-url` also sets the embedding endpoint unless you pass `--embed-base-url`.

### Trials

The remaining members vote for one primary function; a tie goes to the function
listed first in `FUNCTIONS` in `tools/classify.py`. The three tasks of that
function run `--k` times each. Regular expressions decide pass or fail. The
scores give the share of tasks passed at least once (pass@k) and the share
passed every time (pass^k).

| Verdict | Condition |
| --- | --- |
| `keep-better` | its rule score leads every other member by at least 0.34 |
| `keep-both` | every pair passes opposite tasks, three of three against none |
| `person-decides` | everything else, with the scores |

Rubric scores by a judge model are advice and never decide. A skill that is
already in the library is never listed as dropped. When it loses to another
member, or is a copy of the one to keep, the verdict is `replace-proposed`, for a
person to review. When it wins, or nothing decides, the group gets one of the
other verdicts.

`verdicts.tsv` has one row per group: `verdict`, `decided_by`, `kept`,
`dropped`, `scores`, `primary_class`, the two models, and `copies`, a JSON
object that maps each copy to `copy-of:<original>`.

Each member is tried in the version the candidate table records. If the checkout
changed since, the tool reads that version from its Git history and stops when
it is missing. A resumed run reuses an answer when the skill text, prompt,
message layout, model, endpoint, temperature and seed match. A changed rule or
grader version grades the stored answer again without a model call; a changed
rubric or judge request asks the judge again.

Manifests of version 1 lack the endpoints: group judging warns and compares
descriptions, and adoption with `--include-grouped` stops. Run overlap again
with the original endpoints to record them. The command that grouped adoption
prints for missing vectors leaves `<judge-url>` open. The judge receives your
API key, so fill it in only if you trust that endpoint, above all when the
groups came from someone else.

## 6. Adoption

```bash
.venv/bin/python -B tools/adopt_skills.py --candidates candidates.tsv \
  --groups groups.tsv --census census.tsv --checkouts <folder> --root .
```

This previews the adoption and leaves the repository unchanged. With `--apply`
it writes the accepted skills, credits them in `REUSE.toml` and `CREDITS.md`,
rebuilds `skills/INDEX.tsv` and fetches missing licence texts with `reuse`.
A preview may fetch missing files at the census pin, but it does not change
which paths a sparse checkout shows.

`--report <path>` saves the report; if the path is a folder, the file is named
`adopt-report.tsv`. The root of the repository and the files the tool itself
writes there are refused as a location.

### Checks

Each skill comes from its census pin, with its licence text and an `ORIGIN.md`.
These cases are refused one by one, with the rule and the file:

- a folder over 200 files or 2 MiB
- a symbolic link or an unsafe path
- a missing licence text
- a failure of the skill checker, the Markdown gate or the policy gate, which
  runs `praetorctl baseline --verify --all-violations` on the skill alone in a
  temporary folder

A name that is taken gets the owner as a suffix. An opening code fence without a
language becomes `text`, which `ORIGIN.md` records. A missing `praetorctl` fails
the run.

### Grouped skills

Without `--include-grouped`, every skill in an overlap group is reported as
`skipped-grouped`, also after group judging: adoption does not read
`verdicts.tsv`. The verdicts are advice for you.

To adopt only the members you decided to keep, change the `verdict` of the
others in `candidates.tsv` from `candidate` to `refused`. Run overlap again with
that table, because adoption accepts only the set of candidates that overlap
compared. Pairs already judged are not judged again. Then adopt with
`--include-grouped`.

With `--include-grouped`, adoption applies the copy rules above to the skill texts at the
census pins and refuses copies as `copy-of:<original candidate>`. The survivors
run the same checks. An original that a check refuses does not promote its copy.

When vectors decide copies, pass `--cache` and `--embed-model`, and
`--embed-base-url` and `--embed-dims` as in group judging. A group with missing
vectors is deferred as `missing-embedding-vector`, and one with an unreadable
member as `missing-skill-text`. An original that a copy names in its front matter
is not deferred.

To fill the cache, repeat the overlap command of [step 4](#4-overlap) with the
same candidate table, checkout folder, output files, model and server, and with
`--cache` and `--embed-model`. Other inputs give another set of candidates, which
adoption refuses.

### Index

`skills/INDEX.tsv` lists every skill with its `source`, its `functions` and
`domains` from the candidate table and its `overlap_group`. Skills that did not
come through the census have empty label columns. Rows of skills that the
current tables do not name keep their values.

### Interrupted runs

`--apply` stages every output before it moves files into place and rolls back on
failure. Two runs in one repository wait for each other through
`.adopt-skills.lock`, for up to 30 seconds.
After a crash, `.adopt-publish.journal.json` stays behind: previews refuse to
run, and the next `--apply` first rolls the interrupted run back. If a recovery
step fails, the journal and the backups stay in place and the message names
them.

## 7. Refresh

`tools/refresh_skills.py` moves adopted skills to the commit that is checked out
in `<folder>`:

```bash
python3 -B tools/refresh_skills.py --checkouts <folder> \
  --source obra/superpowers
```

Without `--apply` it only reports. Every skill runs through the same staging and
the same checks as an adoption, and it keeps its present copy when one of them
fails. The report gives each skill a verdict:

| Verdict | Meaning |
| --- | --- |
| `current` | the pin already names the checked-out commit |
| `repinned` | the text is unchanged upstream, only the pin moves |
| `refreshed` | new text, all checks passed |
| `manual` | the skill holds an edit the tool cannot repeat; rebuild it by hand |
| `licence` | upstream declares another licence, its licence file changed, or the skill names another source repository; read it, then name a declared licence with `--relicense` |
| `refused` | the folder is gone upstream, or a check refuses the new text |

The command exits with 1 when a skill was refused.

An edit by hand is found in two ways. Either `ORIGIN.md` has a note the pipeline
does not write itself, or the skill differs from upstream at the recorded commit.
That comparison ignores only layout in Markdown files, such as list numbers and
table rules, and takes the bytes of all others. A patched file must equal upstream
plus its patch, and an upstream file that is gone here needs a note.

With `--apply`, all accepted skills, `REUSE.toml`, `CREDITS.md` and the index move
into place together. A failure puts the old copies back. After a hard kill the next
`--apply` does so, and a run without it stops and says that this is pending.
Commit before you refresh.

### Changes of our own

A change this library makes to an adopted skill lives in
`tools/skill-patches/<skill>/<file>.patch`, so a refresh applies it again and
stops when it no longer fits. The header of the patch names the reason and, for
an idea taken from another project, that project with its commit and licence.

## Moving from older versions

- Pass `--embed-model` with `--cache` when vectors decide copies, and
  `--embed-base-url` when embeddings come from another endpoint.
- Classification and overlap archive old tables as `*.legacy-N.tsv`. Run overlap
  again to write the current pair table and manifest.
- `trials.jsonl` keeps older lines and skips them.

For callers of the Python modules:

| Before | Now |
| --- | --- |
| `load_cache` | `load_embeddings` |
| `done_blobs` | `latest_classifications` |
| `get_embeddings` | takes a cache path and an embedding identity, and returns vectors by item ID |
| `resolve_copies` | takes `CopyEmbeddingInputs` and the `endpoints` from `open_overlap_generation` |
| `collapse_copies` | requires the keyword `use_vectors` |
| `load_done_trials` | returns a `TrialHistory` |

## Tests

The behaviour on this page is covered by `test_classify.py`, `test_overlap.py`,
`test_judge_groups.py`, `test_adopt_skills.py` and `test_refresh_skills.py` in
[`tools/`](https://github.com/plurano/peritia/tree/main/tools).
