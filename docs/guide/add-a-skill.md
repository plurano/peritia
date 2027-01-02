# Add or change a skill

## Before you start

You need Git, Python 3.12 or later, Node.js, the
[REUSE tool](https://reuse.software) and
[`praetorctl`](https://github.com/tekmora/praetor), which runs the
repository's policy checks. Fork the repository, clone your fork and create a
branch.

```bash
make tools       # creates .venv with the pinned Python tools
make verify-all  # the full gate; run it before you open a pull request
```

[CONTRIBUTING.md](https://github.com/plurano/peritia/blob/main/CONTRIBUTING.md)
holds the coding rules for the tools.

## Change a skill

1. Edit `skills/<name>/SKILL.md`.
2. Say what you changed in the `changes:` line of `ORIGIN.md`. Readers use it to
   tell upstream text from ours.
3. Leave the licence file as it is.

If the change would help everyone who uses the upstream skill, propose it there
as well.

## Add a skill

1. Look for a skill in the [library](../skills/library.md) that already does the
   job. Improving it is better than adding a second one.
2. Check that the licence allows redistribution. The checks refuse a skill
   without a licence they can verify.
3. Create `skills/<name>/` with the files described in
   [Skill folder and licences](../reference/skill-folder.md).
4. Write the description for the agent that will read it: what the skill does,
   and "Use when" followed by the situations that should trigger it.

To take in many skills from upstream repositories, use the
[adoption pipeline](../reference/adoption-pipeline.md). It writes the origin,
credit and licence records for you.

## Preview the site

The skill lists on this site are written from `skills/` when it is built.

```bash
make docs-site
python3 -m http.server --directory site
```

## Open a pull request

Say `Closes #N` (or `Fixes`, `Resolves`) only when the pull request covers every
requirement the issue lists: the list items under "Done when", "Acceptance
criteria" or "Acceptance", and every task-list item. Otherwise write `Refs #N`.
Cover the requirements under a heading `Covers #N`, one item each. An item repeats
the wording of the requirement, then gives a code span or a URL as evidence:

```markdown
## Covers #12

- The parser reads tabs -> `tools/test_parser.py`
```

The check accepts this one form and refuses everything else:

- The heading says `Covers #N` and nothing else, and the list stands right below
  it. Any other block, such as a line of text or a sub-heading, ends the section.
- The section stands above any raw HTML in the body, such as `<details>`, which
  may hide it. A closed comment on a line of its own is fine.
- Each item is one plain line with an arrow. Text, code, bold, italics and links
  are fine; a nested list, an image, raw HTML, an open box `[ ]` or an arrow
  inside a link is not. A link also needs a word in its text.
- Repeat a link in a requirement as the same link, and code as code. If a finding
  quotes a requirement with HTML tags, repeat the quoted text and put a backslash
  before each `<`.
- Repeat an image such as `![mock](m.png)` as escaped text `\!\[mock\](m.png)`.
- Every item under the heading needs this form. Put work that is not done, and
  notes, under a heading of their own.

In the pull request text, a closing keyword counts anywhere inside raw HTML, also
in an attribute, and one right before a tag closes every issue named after that tag
in the same block. Write such text in Markdown if it should close nothing. Raw
HTML that can be read in more than one way fails the check: close every tag, quote
and comment, and write `&lt;` and `&gt;` for the signs in text and attribute
values. Do not write `--` in a comment, or a tab or line break in an attribute
value.

The check reads the form, not the meaning: whether the evidence is true is for
the reviewer to judge.

The workflow "Closing scope" checks this with
[`tools/check_closing.py`](https://github.com/plurano/peritia/blob/main/tools/check_closing.py),
which also reads closing keywords in the title and in commit messages. To run it
first, save the body as `body.md`; the script reads the issues through `gh`:

```bash
git log --format=%B origin/main..HEAD > commits.txt
.venv/bin/python tools/check_closing.py --repo plurano/peritia \
  --title "feat: my title" --body body.md --commits commits.txt
```
