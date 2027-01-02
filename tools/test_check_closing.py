#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Offline self-tests for the closing-scope check; gh is stubbed, no test makes a network call."""
import io
import json
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import check_closing

REPO = "octo/repo"
ISSUE = "## Done when\n\n- The parser reads tabs.\n- The docs name the flag; and\n\n## Notes\n\n- not a requirement\n"
ONE = "## Covers #33\n\n- The parser reads tabs -> `test_tabs`\n"
BOTH = ONE + "- the docs name the flag → https://example.test/docs\n"


class FakeGh:
    """Stands in for subprocess.run: answers `gh api` from a table and records each call."""

    def __init__(self, issues=None, error=None, returncode=0, stdout=None):
        """Keep the table of issues, or the failure to produce."""
        self.issues = issues or {}
        self.error, self.returncode, self.stdout = error, returncode, stdout
        self.calls = []

    def __call__(self, args, **options):
        """Record the call and answer it."""
        self.calls.append((args, options))
        if self.error:
            raise self.error
        number = int(args[-1].rsplit("/", 1)[1])
        out = self.stdout if self.stdout is not None else json.dumps(self.issues.get(number, {"body": ISSUE}))
        return SimpleNamespace(returncode=self.returncode, stdout=out, stderr="HTTP 404: Not Found")


class ClosingTests(unittest.TestCase):
    """Run the check on planted pull request texts."""

    def setUp(self):
        """Give each test its own folder."""
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.folder = Path(holder.name)

    def write(self, name, text):
        """Write one input file and return its path."""
        path = self.folder / name
        path.write_text(text, encoding="utf-8")
        return str(path)

    def run_tool(self, body, gh=None, commits=None, extra=()):
        """Run the command line and return its exit status and stderr."""
        arguments = ["--repo", REPO, "--body", self.write("body.md", body), *extra]
        if commits is not None:
            arguments += ["--commits", self.write("commits.txt", commits)]
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            status = check_closing.main(arguments, run=gh or FakeGh())
        return status, stderr.getvalue()

    def test_partly_covered_issue_is_refused_and_names_the_rest(self):
        """The planted case: a closed issue with one of two requirements covered."""
        status, errors = self.run_tool("Closes #33\n\n" + ONE)
        self.assertEqual(status, 1)
        self.assertEqual(len(errors.splitlines()), 1)
        self.assertIn('"The docs name the flag; and"', errors)
        self.assertNotIn("reads tabs", errors)

    def test_refs_instead_of_closes_passes(self):
        """The same text passes once it only refers to the issue."""
        gh = FakeGh()
        self.assertEqual(self.run_tool("Refs #33\n\n" + ONE, gh), (0, ""))
        self.assertEqual(gh.calls, [])

    def test_fully_covered_issue_passes(self):
        """Case, spacing and a trailing separator do not matter."""
        self.assertEqual(self.run_tool("Closes #33\n\n" + BOTH), (0, ""))

    def test_issue_without_requirements_is_refused(self):
        """A list outside the known sections is no requirement."""
        status, errors = self.run_tool("Closes #4", FakeGh({4: {"body": "- just a list\n"}}))
        self.assertEqual(status, 1)
        self.assertIn("issue #4 lists no requirements", errors)

    def test_issue_with_null_body_is_refused(self):
        """GitHub returns null for an empty issue body."""
        self.assertEqual(self.run_tool("Closes #4", FakeGh({4: {"body": None}}))[0], 1)

    def test_evidence_without_code_or_url_is_refused(self):
        """A bare "done" is no evidence."""
        body = "Closes #33\n## Covers #33\n- The parser reads tabs -> done\n- The docs name the flag -> `x`\n"
        status, errors = self.run_tool(body)
        self.assertEqual((status, len(errors.splitlines())), (1, 2))
        self.assertIn('is not one plain line', errors.splitlines()[0])
        self.assertIn("issue #33 requirement not covered", errors.splitlines()[1])
        self.assertNotIn("docs name", errors)

    def test_other_repository_is_refused(self):
        """An issue elsewhere is neither fetched nor accepted."""
        gh = FakeGh()
        status, errors = self.run_tool("Fixes other/thing#7", gh)
        self.assertEqual(status, 1)
        self.assertIn("cannot check other/thing#7 from here; write Refs", errors)
        self.assertEqual(gh.calls, [])

    def test_pull_request_number_is_refused(self):
        """The issues endpoint also answers for pull requests."""
        status, errors = self.run_tool("Closes #9", FakeGh({9: {"body": ISSUE, "pull_request": {}}}))
        self.assertEqual(status, 1)
        self.assertIn("#9 is a pull request", errors)

    def test_keyword_only_in_html_comment_does_not_count(self):
        """Template hints in comments close nothing."""
        gh = FakeGh()
        self.assertEqual(self.run_tool("<!-- Closes #33 -->\n<!--\nfixes #33\n-->", gh), (0, ""))
        self.assertEqual(gh.calls, [])

    def test_keyword_in_code_counts(self):
        """Code is read on the safe side."""
        for body in ("`Closes #33`", "```\nCloses #33\n```", "`<!--` Closes #33 `-->`"):
            with self.subTest(body=body):
                self.assertEqual(self.run_tool(body)[0], 1)

    def test_coverage_hidden_in_comment_or_fence_does_not_count(self):
        """Coverage must be visible to a reviewer."""
        for hidden in (f"<!--\n{BOTH}-->", f"```\n{BOTH}```", f"<!--\n{BOTH}"):
            with self.subTest(hidden=hidden):
                self.assertEqual(self.run_tool("Closes #33\n\n" + hidden)[0], 1)

    def test_commit_message_reference_needs_coverage(self):
        """A commit message closes issues too."""
        self.assertEqual(self.run_tool("No reference.", commits="feat: x\n\nCloses #33\n")[0], 1)
        self.assertEqual(self.run_tool(BOTH, commits="feat: x\n\nCloses #33\n"), (0, ""))

    def test_coverage_in_commit_message_does_not_count(self):
        """Coverage belongs in the pull request body."""
        self.assertEqual(self.run_tool("Closes #33", commits=BOTH)[0], 1)

    def test_coverage_of_another_issue_does_not_count(self):
        """The section number must match."""
        self.assertEqual(self.run_tool("Closes #34\n\n" + BOTH)[0], 1)

    def test_covers_section_ends_at_the_next_heading(self):
        """Items below another heading cover nothing."""
        body = "Closes #33\n\n" + ONE + "\n## Other\n\n- The docs name the flag -> `x`\n"
        self.assertEqual(self.run_tool(body)[0], 1)

    def test_items_listed_as_not_done_do_not_count(self):
        """Planted cases: every requirement is named with evidence, but the author says that one is not done."""
        first, second = BOTH.partition("\n\n")[2].splitlines()
        for between in ("### Not covered yet", "Not done:", "**Still open**", "> ## Not done", "<p>Not done</p>", "```\nNot done\n```",
                        "### Done when: not yet", "Acceptance criteria: not met", "### Covers #33 later",
                        "### Covers #33 (not done)", "> ## Covers #33 (remaining)", "> ## Covers #33", "### \u274c Done when",
                        "### [ ] Done when", "### Done when", "---", '<p title="<!--">Not done</p>', "<details>",
                        '<img alt="Not done" src="x.png">', "<!-- a --!>Not done <!-- -->", "![Not done](x.png)"):
            with self.subTest(between=between):
                body = f"Closes #33\n\n## Covers #33\n\n{first}\n\n{between}\n\n{second}\n"
                status, errors = self.run_tool(body)
                open_items = [line for line in errors.splitlines() if "unclear raw HTML" not in line]
                self.assertEqual((status, len(open_items)), (1, 1))
                self.assertIn("docs name the flag", open_items[0])

    def test_item_in_another_form_is_refused(self):
        """Planted cases: only one plain line is an item; what else a reader may see is not guessed."""
        first, second = BOTH.partition("\n\n")[2].splitlines()
        text = second.removeprefix("- ")
        for item in (f"- <div>Not done:</div>\n\n  {text}", f"- <h3>Not done</h3>\n\n  {text}", f"- > {text}",
                     f"- ```\n  {text}\n  ```", f"- [ ]\n\n  [x] {text}", f"- # {text}", f"- Not done:\n\n  {text}",
                     f"- Not done:\n{second}", f"- ![Not done]()\n{second}", f"- ~~{text}~~", f"- <del>{text}</del>",
                     "- The docs name the flag -> [](https://example.test)", "- The docs name the flag -> [ ](https://example.test)",
                     "- The docs name the flag -> [<!-- hidden -->](https://example.test)", "- The docs name the flag -> \\`fake\\`",
                     "- The docs name the flag -> ` `", "- The docs name the flag -> ~~`x`~~", "- The docs name the flag -> ~`x`~",
                     "- The docs name the flag -> ~https://example.test/docs~", "- The docs name the flag -> <code>x</code>",
                     "- [-> not done https://example.test](<the docs name the flag>)", "- [\u2192 `x`](<the docs name the flag>)"):
            with self.subTest(item=item):
                status, errors = self.run_tool(f"Closes #33\n\n## Covers #33\n\n{first}\n{item}\n")
                self.assertEqual(status, 1)
                self.assertIn("is not one plain line", errors)

    def test_heading_with_anything_else_opens_no_section(self):
        """A struck-out or annotated heading does not cover."""
        first, second = BOTH.partition("\n\n")[2].splitlines()
        for heading in ("<del>Covers #33</del>", "~~Covers #33~~", "Covers #33 ![Not done]()", "Covers #33 <img alt=\"Not done\">",
                        "[Covers #33]()", "`Covers #33`", "Covers #33 <!-- x -->"):
            with self.subTest(heading=heading):
                body = f"Closes #33\n\n## Covers #33\n\n{first}\n\n## {heading}\n\n{second}\n"
                self.assertEqual(self.run_tool(body)[0], 1)

    def test_plain_item_forms(self):
        """Links, emphasis, a wrapped line and an address in the requirement are plain."""
        issue = FakeGh({4: {"body": "Done when\n- See <https://example.test/docs>\n- it is **bold**\n- `` a`b `` works\n"}})
        body = ("Closes #4\n\n## Covers #4\n\n- See https://example.test/docs -> [the page](https://example.test)\n"
                "- it is\n  bold -> *`x`*\n- `` a`b `` works -> `` ` x ``\n")
        self.assertEqual(self.run_tool(body, issue), (0, ""))

    def test_requirement_without_plain_text_is_kept(self):
        """An issue item that holds only an image or an HTML block is still a requirement."""
        issue = "Done when\n- a\n- ![Name the flag]()\n- <img alt=\"b\">\n- <div>Do c</div>\n- [ ]\n\n  [x] d\n"
        self.assertEqual(check_closing.requirements(issue), ["a", "![Name the flag]()", '<img alt="b">', "Do c", "[x] d"])

    def test_image_requirement_needs_escaped_text(self):
        """Repeat the image as text, including its alt text and address."""
        for image, literal in (("![mock](m.png)", "![mock](m.png)"), ("![](m.png)", "![](m.png)"),
                               ("![a &amp; b](m?a=1&amp;b=2)", "![a & b](m?a=1&b=2)")):
            with self.subTest(image=image):
                gh = FakeGh({4: {"body": f"## Done when\n- Match {image}\n"}})
                body = "Closes #4\n## Covers #4\n- Match {} -> `evidence`\n"
                escaped = literal.replace("![", r"\!\[").replace("]", r"\]")
                self.assertIn("is not one plain line", self.run_tool(body.format(image), gh)[1])
                status, errors = self.run_tool(body.format(image[1:]), gh)
                self.assertEqual(status, 1)
                self.assertIn("requirement not covered", errors)
                self.assertIn(f'"Match {literal}"', errors)
                self.assertEqual(self.run_tool(body.format(escaped), gh), (0, ""))
        self.assertEqual(check_closing.requirements("## ![icon](m.png) Done when\n- a\n"), ["a"])

    def test_image_without_an_address_stays_in_the_requirement(self):
        """Other words do not stand in for an image with an empty address."""
        body = "Closes #4\n## Covers #4\n- {} -> `t`\n"
        for image, escaped in (("![mock]()", r"\!\[mock\]()"), ("![]()", r"\!\[\]()")):
            issue = f"## Done when\n- Match {image}\n"
            gh = FakeGh({4: {"body": issue}})
            with self.subTest(omitted=image):
                status, errors = self.run_tool(body.format("Match"), gh)
                self.assertEqual(status, 1)
                self.assertIn(f'"Match {image}"', errors)
            with self.subTest(image=image):
                self.assertEqual(check_closing.requirements(issue), [f"Match {image}"])
                self.assertIn("is not one plain line", self.run_tool(body.format(f"Match {image}"), gh)[1])
                self.assertEqual(self.run_tool(body.format(f"Match {escaped}"), gh), (0, ""))
        issue = "## Done ![icon]() when\n- Match [mock]()\n"
        self.assertEqual(check_closing.requirements(issue), ["Match mock"])
        self.assertEqual(self.run_tool(body.format("Match mock"), FakeGh({4: {"body": issue}})), (0, ""))

    def test_section_below_raw_html_is_refused(self):
        """HTML above a section may hide it in ways this check does not work out; a comment or code changes nothing."""
        section = "## Covers #33\n\n- The parser reads tabs -> `test_tabs`\n\n"
        for before in (
            "<details>\n<summary>Not done</summary>\n\n", "<del>\n\n", "Text <s>\n\n", "<DIV/>\n\n", "- a <s>\n\n",
            "<![CDATA[><details><summary>Not done</summary>]]>\n\n", "<details\n\n<hr><summary>Not done</summary>\n\n",
            '<details\nid="x"\n\n', "<!-- a --!><details><!-- -->\n\n", "<!-- --> <!--\n\n", "<details>\n\nText\n\n</details>\n\n",
        ):
            with self.subTest(before=before):
                stated = check_closing.coverage(before + section)[33]
                self.assertEqual((stated.lines, stated.after_html), ([], True))
                findings = check_closing.uncovered(33, "## Done when\n- The parser reads tabs\n", stated)
                self.assertIn("stands below raw HTML", findings[0])
        for before in ("<!-- <del> -->\n\n", "Text <!-- a -->\n\n", "`<details>`\n\n", "```html\n<details>\n```\n\n"):
            with self.subTest(before=before):
                stated = check_closing.coverage(before + section + "<details>\n\n</details>\n")[33]
                self.assertEqual((len(stated.lines), stated.after_html), (1, False))

    def test_open_comment_inside_a_section_ends_it(self):
        """An open comment hides the items after it from a reader, so they do not cover."""
        first, second = BOTH.partition("\n\n")[2].splitlines()
        body = f"Closes #33\n\n## Covers #33\n\n{first}\n\n<!-- --> <!--\n\n{second}\n\n<!-- -->\n\nNot done yet.\n"
        self.assertEqual(self.run_tool(body)[0], 1)
        self.assertEqual(self.run_tool(body.replace("--> <!--\n", "--> <!-- -->\n"))[0], 0)

    def test_address_of_a_link_is_no_requirement_text(self):
        """Words that stand only in the address of a link are not visible, so they do not cover."""
        for issue, item in (("- lint", "[; and](lint)"), ("- Fix the parser bug", "[the](Fix) [bug](parser)"),
                            ("- lint", "[a](lint) lint")):
            with self.subTest(item=item):
                gh = FakeGh({33: {"body": f"## Done when\n\n{issue}\n"}})
                self.assertEqual(self.run_tool(f"Closes #33\n\n## Covers #33\n\n- {item} -> `x`\n", gh)[0], 1)
        gh = FakeGh({33: {"body": "## [Done when](x)\n\n- Read [the guide](docs/a.md); and\n"}})
        self.assertEqual(self.run_tool("Closes #33\n\n## Covers #33\n\n- Read [the guide](docs/a.md) -> `x`\n", gh), (0, ""))
        status, errors = self.run_tool("Closes #33\n\n## Covers #33\n\n- Read the guide -> `x`\n", gh)
        self.assertEqual((status, "\0" in errors), (1, False))
        self.assertIn("Read docs/a.md the guide", errors)

    def test_requirement_after_a_tag_shown_as_text_is_kept(self):
        """GitHub shows a tag such as style as text, also a broken one, so its item is a requirement."""
        for item in ('<style a=">Must pass', "<style Must pass", '<style title="Must pass">'):
            with self.subTest(item=item):
                self.assertEqual(check_closing.requirements(f"## Done when\n- {item}\n"), [item])

    def test_two_issues_in_one_body(self):
        """Each issue is judged by its own section."""
        issues = {33: {"body": "Done when\n- a\n"}, 34: {"body": "Done when\n- b\n"}}
        body = "Closes #33, closes #34\n\n## Covers #33\n\n- a -> `x`\n\n## Covers #34\n\n- b -> `y`\n"
        self.assertEqual(self.run_tool(body, FakeGh(issues))[0], 0)
        self.assertEqual(self.run_tool(body.replace("- b ->", "- a ->"), FakeGh(issues))[0], 1)

    def test_text_between_code_spans_is_no_evidence(self):
        """The end of one code span and the start of the next enclose plain text."""
        stated = check_closing.coverage("## Covers #33\n\n- `TODO ->` not done yet ` `\n")[33]
        self.assertEqual((stated.lines, len(stated.refused)), ([], 1))

    def test_reference_after_a_tag_github_shows_as_text(self):
        """A tag such as style does not hide the reference after it; of two addresses the first one counts."""
        address = "https://github.com/octo/repo/issues/33"
        for body in (
            "Note: <style> Closes **#33**",
            f"Note: <script> Closes [the issue]({address})",
            "<p><style>Closes <b>#33</b></p>",
            "<p><textarea>Closes <b>#33</b></p>",
            "<div><![CDATA[>Closes #33</div>",
            "<![CDATA[>\nCloses #33",
            "Closes <![CDATA[>#33]]>",
            "Done <!-- <![CDATA[ --> Closes #33",
            "<!-- <![CDATA[ --> Closes #33",
            '<div title="<![CDATA[">Closes #33</div>',
            'See <span title="<![CDATA[">Closes #33</span>',
            "<!-- --> Closes\n<!-- --> #33",
            "<style Closes #33",
            '<p><style a=">Closes <b>#33</b></p>',
            '<style title="Closes #33">',
            "<div>\n</style Closes #33\n</div>",
            'Note: <STYLE title="Closes #33">',
            "<!-- --> Closes\n<span>\n#33\n</span>",
            f'<!-- --> Closes\n<a href="{address}">\nthe issue\n</a>',
            "<!-- --> Closes #33\n<!-- --> <!--\n",
            f'<p>Closes <a href="{address}" href="https://example.test">the issue</a></p>',
        ):
            with self.subTest(body=body):
                found = check_closing.closing_references(check_closing.body_references(body), "octo/repo")
                self.assertEqual(found, [("octo/repo", 33)])

    def test_box_item_is_never_dropped(self):
        """An item with a box is a requirement even when its text is an image or the text defines a link "x"."""
        for issue, shown in (
            ("- [ ] ![Name the flag]()\n", "![Name the flag]()"),
            ('- [ ] <img alt="b">\n', '<img alt="b">'),
            ("- [x] Ship the parser\n\n[x]: https://example.test\n", "Ship the parser"),
            ("- a <!-- b --!>c <!-- -->\n- [ ] d\n", "d"),
            ("- [ ] ![Name the flag]().\n", "![Name the flag]()."),
            ("- [ ] a\n\n  <div><![CDATA[>Must pass</div>\n", "a <![CDATA[>Must pass</div>"),
            ("## Done when\n\n- <!-- <![CDATA[ --> Must pass\n", "Must pass"),
            ('## Done when\n\n- <div title="<![CDATA[">Must pass</div>\n', '<div title="<![CDATA[">Must pass</div>'),
        ):
            with self.subTest(issue=issue):
                self.assertEqual(check_closing.requirements(issue), [shown])
        self.assertEqual(
            check_closing.requirements("## Done when\n- a <!-- b --!>c <!-- -->\n"), ["a c"])

    def test_code_marks_do_not_change_a_title(self):
        """A title partly written as code is still the title."""
        self.assertEqual(check_closing.requirements("## `Done` when\n- a\n"), ["a"])

    def test_large_items_are_read_in_linear_time(self):
        """Eight times the text may not take anywhere near 64 times the time."""
        def cost(count: int) -> float:
            start = time.process_time()
            check_closing.coverage("## Covers #33\n\n- `->` " + "a" * count)
            check_closing.requirements("## Done when\n- a\n" + "\n  a\n" * (count // 40))
            for piece in ("<", "<!--", "fix ", "fix<", "a", "<b>", "<\"", "<a '", "\"<", "fix< #1 ", "clo<b>", "<b>-->",
                          "<a =\"", "<a ='\"", "<a =", "=\"", "<a =\"\" ", "= ", "<a b=\"\" ", "<a b", "<!-- ", "<!-- -->", "<a> ", " b", "<a b=\"&#0", "<!-- - "):
                check_closing.body_references("<p>" + piece * (count // 8))
                check_closing.unclear_markup("<p>3" + piece * (count // 8))
                check_closing.requirements("## Done when\n- <p>" + piece * (count // 8))
            check_closing.coverage("".join(f"<a{i}></a{i}>" for i in range(count // 40)) + "\n\n" + "# x\n" * (count // 40))
            return time.process_time() - start
        self.assertLess(cost(400_000), 30 * max(cost(50_000), 0.02))

    def test_open_box_or_nested_item_does_not_count(self):
        """An unticked box says "not done", and a nested or quoted item may stand below text that says so."""
        first, second = BOTH.partition("\n\n")[2].splitlines()
        for rest in (second.replace("- ", "- [ ] ", 1), f"- Not done:\n  {second}", f"\n> {second}"):
            with self.subTest(rest=rest):
                self.assertEqual(self.run_tool(f"Closes #33\n\n## Covers #33\n\n{first}\n{rest}\n")[0], 1)
        ticked = second.replace("- ", "- [x] ", 1)
        self.assertEqual(self.run_tool(f"Closes #33\n\n## Covers #33\n\n{first}\n{ticked}\n"), (0, ""))

    def test_only_a_box_at_the_start_of_the_source_marks_a_task(self):
        """A literal box belongs to the wording on both sides of the comparison."""
        body = "Closes #4\n## Covers #4\n- {} -> `t`\n"
        plain = FakeGh({4: {"body": "## Done when\n- e\n"}})
        for literal in ("[x] e", "[ ] e"):
            escaped, bold = "\\" + literal, f"**{literal}**"
            for item in (escaped, bold, f"```\n  {literal}\n  ```"):
                with self.subTest(item=item):
                    issue = f"## Done when\n- {item}\n"
                    gh = FakeGh({4: {"body": issue}})
                    self.assertEqual(check_closing.requirements(issue), [literal])
                    self.assertEqual(self.run_tool(body.format("e"), gh)[0], 1)
                    self.assertEqual(self.run_tool(body.format(escaped), gh), (0, ""))
                    self.assertEqual(self.run_tool(body.format(bold), gh), (0, ""))
            with self.subTest(literal=literal):
                self.assertIn("is not one plain line", self.run_tool(body.format(f"<!-- c --> {literal}"), plain)[1])
                self.assertEqual(self.run_tool(body.format(escaped), plain)[0], 1)
        self.assertIn("is not one plain line", self.run_tool(body.format("[ ] e"), plain)[1])
        self.assertEqual(self.run_tool(body.format("[x] e"), plain), (0, ""))

    def test_coverage_box_wins_over_a_link_definition(self):
        """A link named x leaves checked boxes checked and open boxes refused."""
        gh = FakeGh({4: {"body": "## Done when\n- a\n"}})
        body = "Closes #4\n## Covers #4\n- [{}] a -> `test`\n\n[x]: https://example.test\n"
        self.assertIn("is not one plain line", self.run_tool(body.format(" "), gh)[1])
        for reference in ("![mock][x]", "[->][x]"):
            with self.subTest(reference=reference):
                item = f"Closes #4\n## Covers #4\n- a -> `test` {reference}\n\n[x]: m.png\n"
                self.assertIn("is not one plain line", self.run_tool(item, gh)[1])
        self.assertEqual(self.run_tool(body.format("x"), gh), (0, ""))

    def test_hidden_comment_inside_a_covers_section_changes_nothing(self):
        """A comment is not visible, so it does not end the section."""
        first, second = BOTH.partition("\n\n")[2].splitlines()
        body = f"Closes #33\n\n## Covers #33\n\n{first}\n\n<!-- note -->\n\n{second}\n"
        self.assertEqual(self.run_tool(body), (0, ""))

    def test_comment_beside_the_same_text_in_code_is_no_evidence(self):
        """The hidden comment goes, the code span with the same text stays."""
        for item in ("- a -> done `<!-- z -->` <!-- z -->", "- a -> done ![<!-- `x` -->](img)"):
            with self.subTest(item=item):
                inline = next(token for token in check_closing.parse(item) if token.type == "inline")
                shown = check_closing.visible(inline)
                self.assertNotIn("<!-- z --> ", check_closing.quoted_text(shown))
                self.assertNotIn(f"{check_closing.CODE_START}x{check_closing.CODE_END}", shown)
        self.assertEqual(self.run_tool("Closes #4\n## Covers #4\n- a -> ![<!-- `x` -->](img)\n",
                                       FakeGh({4: {"body": "Done when\n- a\n"}}))[0], 1)
        for text, shown in (("done `<!-- z -->` <!-- z -->", "done `<!-- z -->`"),
                            ("\\<!-- z --> <!-- z -->", "<!-- z -->"), ("a<!-- z -->b", "a b")):
            with self.subTest(text=text):
                inline = next(token for token in check_closing.parse(text) if token.type == "inline")
                self.assertEqual(check_closing.quoted_text(check_closing.visible(inline)).strip(), shown)

    def test_reference_inside_a_raw_html_block_counts(self):
        """Tags between the keyword and the number hide nothing from a reader."""
        for body in ("<p>Closes <b>#33</b></p>", '<div title=">">\nFixes <a href="x">#33</a>\n</div>',
                     "<p>Closes &#35;33</p>", "<p>Done</p><p>Closes <b>#33</b></p>",
                     '<p title="<!--">Closes #33</p><!-- -->', "<div><!-- a --!>Closes #33</div>",
                     "<p>Closes<br/>#33</p>", "<p>Closes<br />#33</p>", "<p>Closes<br>\n#33</p>", "Closes<br>\n#33",
                     '<p>Closes <a href="https://github.com/octo/repo/issues/33">the issue</a></p>',
                     'Closes <a href="https://github.com/octo/repo/issues/33">the issue</a>', "<p>Closes <time>#33</time></p>"):
            with self.subTest(body=body):
                self.assertEqual(self.run_tool(body)[0], 1)

    def test_keyword_anywhere_in_raw_html_counts(self):
        """Raw HTML is not read the way a page shows it: a keyword there always counts, also where no reader sees it."""
        address = "https://github.com/octo/repo/issues/33"
        for body in ("<p>Closes</p><p>#33</p>", "<table><tr><td>Closes</td><td>#33</td></tr></table>",
                     "<p>This dis<b>closes #33</b></p>", "<p>Closes #33<b>x</b></p>", '<div title="Closes #33">Hello</div>',
                     "<div>\n<!-- Closes #33 -->\n</div>", '<p><style/a=">Closes #33</p>', '<p><style/title="Closes #33"></p>',
                     "<div>\n</style/Closes #33\n</div>", "Closes <td>#33</td>", "<p>Closes <td>#33</td></p>",
                     "Closes <form>#33</form>", "Closes <dialog>#33</dialog>", "Closes <fieldset>#33</fieldset>",
                     f'<p>Closes <a href="&#10;&#10;{address}">the issue</a></p>', "<p>Closes #<b>3</b>3</p>", "Closes #<b>3</b>3",
                     f'<p>Closes: <a title=">" href="{address}">the issue</a></p>', "Closes **<b>#33</b>**",
                     f"Closes [<b>the issue</b>]({address})", "<p>Closes <!-- > --> #33</p>",
                     "<div>\n\n<!-- x -->\n\n<p>Closes #33</p>"):
            with self.subTest(body=body):
                found = check_closing.closing_references(check_closing.body_references(body), REPO)
                self.assertEqual(found, [(REPO, 33)])

    def test_earlier_number_hides_no_reference(self):
        """A number in an attribute or a comment before the real reference does not take its place."""
        link = 'href="https://github.com/octo/repo/issues/33">the issue</a>'
        for body in (f'<p>Closes <a title="#1" {link}</p>', f'Closes <a title="#1" {link}', f"<p>Closes <!-- #1 --> <a {link}</p>",
                     f'<p>Closes <a style="color:#000" {link}</p>', '<p>Closes <span title="> #1">#33</span></p>'):
            with self.subTest(body=body):
                self.assertIn((REPO, 33), check_closing.closing_references(check_closing.body_references(body), REPO))

    def test_address_of_another_link_hides_no_reference(self):
        """A link with a number in its address, in or right after the keyword, does not part it from the real reference."""
        address = "https://github.com/octo/repo/issues/33"
        for other in ("https://example.com#1", "https://github.com/octo/repo/issues/1", "GH-1"):
            for body in (f"Clo[ses]({other}) [the issue]({address})", f"Closes[:]({other}) [the issue]({address})",
                         f"Closes []({other})[the issue]({address})",
                         f"Clo[ses]({other}) <b>[the issue]({address})</b>"):
                with self.subTest(body=body):
                    self.assertIn((REPO, 33), check_closing.closing_references(check_closing.body_references(body), REPO))

    def test_link_after_the_closed_issue_does_not_count(self):
        """Only the link next to the keyword closes; a later one in the sentence is a mention."""
        address = "https://github.com/octo/repo/issues/"
        body = f"Closes [the issue]({address}33), see [another]({address}44)"
        found = check_closing.closing_references(check_closing.body_references(body), REPO)
        self.assertEqual(found, [(REPO, 33)])

    def test_address_decides_for_a_number_in_a_link(self):
        """GitHub links no issue inside a link: the number in its words closes nothing, the address after a keyword does."""
        for address, expected in (("https://github.com/octo/repo/discussions/33", []), ("https://gitlab.com/org/proj/-/issues/33", []),
                                  ("https://github.com/upstream/other/issues/33", [("upstream/other", 33)]),
                                  ("https://github.com/octo/repo/issues/44", [(REPO, 44)])):
            for body in (f"Fixes [#33]({address})", f"Fixes: [**#33**]({address})", f"<b>x</b> Fixes [#33]({address})",
                         f"Fixes [![#33](https://example.com/badge.png)]({address})", f"Fixes [: #33]({address})"):
                with self.subTest(body=body):
                    found = check_closing.closing_references(check_closing.body_references(body), REPO)
                    self.assertEqual(found, expected)

    def test_link_closes_only_when_parted_from_the_keyword(self):
        """A link that carries on the word is a mention; the gap may stand before the link or in its words."""
        address = "https://github.com/octo/repo/issues/33"
        for body, expected in ((f"This needs a close[r look]({address})", []), (f"Already fixed[1]({address})", []),
                               (f"Closes[#33]({address})", [(REPO, 33)]), (f"Closes[ the issue]({address})", [(REPO, 33)]),
                               (f"Closes[: the issue]({address})", [(REPO, 33)]), (f"Closes:[the issue]({address})", [(REPO, 33)]),
                               (f"Closes[<br>the issue]({address})", [(REPO, 33)]), (f"Closes\n[the issue]({address})", [(REPO, 33)])):
            with self.subTest(body=body):
                self.assertEqual(check_closing.closing_references(check_closing.body_references(body), REPO), expected)

    def test_any_space_in_the_words_of_a_link_is_a_gap(self):
        """A tab, a line break or a fixed space in the words of a link, or of a picture in it, counts as a space."""
        issue, other = "https://github.com/octo/repo/issues/33", "https://github.com/octo/repo/discussions/33"
        for space in ("\t", "&#9;", "&#10;", "&nbsp;"):
            for body, expected in ((f"Closes[{space}the issue]({issue})", [(REPO, 33)]), (f"Closes[{space}#44]({issue})", [(REPO, 33)]),
                                   (f"Closes[![{space}the issue](b.png)]({issue})", [(REPO, 33)]), (f"Fixes [![{space}](b.png)#33]({other})", []),
                                   (f"Fixes [{space}#33]({other})", []), (f"Closes![{space}](b.png)[the issue]({issue})", [(REPO, 33)]),
                                   (f"Closes![{space}](b.png)#33", [(REPO, 33)]), ("![Closes &#35;33](b.png)", [(REPO, 33)])):
                with self.subTest(body=body):
                    self.assertEqual(check_closing.closing_references(check_closing.body_references(body), REPO), expected)

    def test_link_tag_in_the_words_ends_the_link(self):
        """A reader ends a link at a raw link tag, so the number after the tag is outside it; other tags change nothing."""
        address = "https://github.com/octo/repo/issues/44"
        for body, expected in (("Fixes [</a>: #33](https://example.com)", [(REPO, 33)]), ("Fixes [</A> #33](https://example.com)", [(REPO, 33)]),
                               (f'Fixes [<a href="{address}"></a>: #33](https://example.com)', [(REPO, 33), (REPO, 44)]),
                               ("Fixes [<b>#33</b>](https://example.com)", []), ("Fixes [<abbr>#33</abbr>](https://example.com)", [])):
            with self.subTest(body=body):
                found = check_closing.closing_references(check_closing.body_references(body), REPO)
                self.assertEqual(sorted(found), expected)

    def test_any_number_of_links_is_read(self):
        """A paragraph or table may hold hundreds of links; the one after the keyword still counts."""
        address = "https://github.com/octo/repo/issues/33"
        for many in ("[item](https://example.com/walkthrough-1) " * 300, "[x](https://github.com/octo/repo/issues/1) " * 300,
                     "| Item | Ref |\n|---|---|\n" + "| x | [ref](https://github.com/octo/repo/issues/1) |\n" * 300):
            for body, expected in ((many, []), (f"{many}Closes [the issue]({address})", [(REPO, 33)])):
                with self.subTest(body=body[:40], expected=expected):
                    found = check_closing.closing_references(check_closing.body_references(body), REPO)
                    self.assertEqual(found, expected)

    def test_links_do_not_multiply_the_text(self):
        """The text to search stays within a small multiple of the body, so a large body cannot fill the memory."""
        links = "[#1](#1)" * 100
        for body in (f"Closes <b></b>{links}" + " #1" * 10_000, f"Closes <b></b>{links}\n\n" * 40,
                     "<b></b>" + "[a](#1)" * 100 + " a" * 15_000, "word " * 8_000 + "[a](#1)" * 100):
            with self.subTest(body=body[:40]):
                self.assertLess(len(check_closing.body_references(body)), 12 * len(body))

    def test_reading_many_links_takes_linear_time(self):
        """Eight times the links take about eight times as long, not sixty-four times."""
        def cost(count: int) -> float:
            text = "Closes [x](#1) " * count
            start = time.process_time()
            check_closing.body_references(text)
            return time.process_time() - start
        self.assertLess(cost(40_000), 24 * max(cost(5_000), 0.02))

    def test_section_below_an_unclear_comment_is_not_read(self):
        """A comment that some readers end early may open a fold, so a section below it counts as below raw HTML."""
        section = "\n\n## Covers #33\n\n- The parser reads tabs -> `x`\n"
        self.assertTrue(check_closing.coverage("<!-- a -- <details> -->" + section)[33].after_html)
        self.assertFalse(check_closing.coverage("<!-- a - b -->" + section)[33].after_html)

    def test_comment_block_readers_may_take_apart_differently_is_unclear(self):
        """A comment on its own line is held to the same form as one in a sentence, and "@" is in no attribute name."""
        for body in ("<!-- a -- b -->", "<!-->", "> <!-- a --!>", "<p a@b>text</p>"):
            with self.subTest(body=body):
                self.assertTrue(check_closing.unclear_markup(body))
        self.assertEqual(check_closing.unclear_markup("<!-- a - b -->\n\ntext\n\n<!--\ntwo\nlines\n-->"), [])

    def test_comment_or_quoted_mark_beside_a_reference_hides_nothing(self):
        """A comment may join or part two words, and a ">" inside quotes does not end a tag."""
        address = "https://github.com/octo/repo/issues/33"
        for body in ("Closes<!-- x -->GH-33", "Closes<!-- x -->octo/repo#33", f"Closes<!-- x -->{address}",
                     f"Closes<!-- x -->[the issue]({address})", "foo<!-- x -->Closes #33", "Closes #33<!-- x -->bar",
                     "Closes #<!-- x -->33", 'x <Closes <!-- x -->#<b title="<!--">33</b>', '<p>Closes #<span title=">">33</span></p>', "![Closes #33](x.png)",
                     "<p>Closes #<!-- > -->33</p>", "<p>Clo<!-- > -->ses #33</p>", "<p>Closes #<!-- <b> --><b>33</b></p>"):
            with self.subTest(body=body):
                self.assertIn((REPO, 33), check_closing.closing_references(check_closing.body_references(body), REPO))

    def test_markup_anywhere_in_a_closing_reference_hides_nothing(self):
        """Tags and comments may split the keyword and the number, touch other words, or hold the address."""
        link = '<a href="https://github.com/octo/repo/issues/33">the issue</a>'
        for body in (f"<p>Clo<!-- x -->ses {link}</p>", f"<p>Clo<!-- > -->ses {link}</p>", f"Clo<!-- x -->ses {link}",
                     f"<p>Clo<b>ses</b> {link}</p>", '<div title="<!--">Closes #<!-- > -->33</div>',
                     '<div title="<!--">Clo<!-- > -->ses #33</div>', "See Clo<!-- a --!>ses #33 <!-- -->",
                     "See <!-- a --!>Closes #<b>33</b> <!-- -->", "foo<!-- x -->Closes #<b>33</b>",
                     "Closes<!-- x -->GH-<b>33</b>", "Closes #<b>33</b><!-- x -->bar",
                     "Closes<!-- x -->octo/repo#<b>33</b>", "<p>Done</p><p>Clo<!-- > -->ses #33</p>",
                     "<p>Done</p><p>Closes #<!-- > -->33</p>", "<p>Closes #<!-- > -->33</p><p>Done</p>",
                     "<p>Done</p><p>Closes #<b>3</b>3</p>", "<p>Closes #<b>3</b>3</p><p>Done</p>",
                     "<p>Done<br>Closes #<b>3</b>3</p>", "Text<br>Closes #<b>33</b>", "<p>Closes<i title=\"- </b>GH-33",
                     "<p>Clo<b>ses <i title=\"#33",
                     f'<p title="closes &lt;">{link}</p>', '<p>Closes #<b title="<">33</b></p>',
                     'Closes #<b title="<">33</b>', '<p>Clo<b title="<">ses</b> #33</p>',
                     '<div title="<!--">Clo<!-- > -->ses #<b title=">">33</b></div>',
                     "<p>Closes #<b a=x'><b title=\"<\">33</p>", '<p>Closes #</ x"><b title="<">33</p>',
                     f"<p>&#1; Closes {link}</p>", "Note: <!-- Closes #33 --->",
                     "Clo[ses](https://example.com) [the issue](https://github.com/octo/repo/issues/33)",
                     "Closes[:](https://example.com) [the issue](https://github.com/octo/repo/issues/33)"):
            with self.subTest(body=body):
                self.assertIn((REPO, 33), check_closing.closing_references(check_closing.body_references(body), REPO))

    def test_unclear_raw_html_is_refused(self):
        """Readers end such a tag or comment at different places, so it may hide a reference: the body fails."""
        tail = "<b title='<'>33<b title='\"'></b></p>"
        for body in (f'<p>Closes #<b a=x=">{tail}', f'<p>Closes #<b =">{tail}', f'<p>Closes #<b a="1"=">{tail}',
                     f'<p>Closes #<b=">{tail}', '<p><style a=">Closes #<b title="<">33</b></p>',
                     '<p><style a=">Clo<b title="<">ses</b> #33</p>', 'Text <b title=">">33</b>',
                     '<p><b a=x=" b="><!-- <i>">Closes #<!-- <a> -->33</b></p>',
                     "<p><b title=x<!-- ><style Closes #<!-- <a> -->33</b></p>",
                     'Text <b title=">">[the issue](https://github.com/octo/repo/issues/33)</b>',
                     "<p>3 <b", "<p>3 <!-- open", "<p>3 <!--> x -->", "<p>3 <!-- x --!>", "<p>3 <?x?>", "<p>3 </ b>",
                     *(f'<p>Closes <a href="https://github.com/octo/repo/issues/{gap}33">the issue</a></p>'
                       for gap in ("&#10;", "&#9;", "&#013;", "&#x0A;", "&Tab;", "&NewLine;", "\n", "\t")),
                     "Note: <!-- a -- Closes #33 -->", "<p>Closes <a href=https://github.com/octo/repo/issues/&#10;33>it</a></p>",
                     "Clo<!-- a -- b -->ses #33",
                     "<p>Closes <!--\n\nx <!-- -->#33</p>", '<p><b title=">">Text</b></p>',
                     '<p>Closes <b title="\n\n<i title="a">#33</i></b></p>',
                     '<p>Closes <b title="\n\n<i title="a">[it](https://github.com/octo/repo/issues/33)</i></b></p>',
                     "<p>3 <b a=x`y>", '<p>3 <b a="1"b="2">', "<p>3 <b a\u00a0b>"):
            with self.subTest(body=body):
                status, errors = self.run_tool(body)
                self.assertEqual(status, 1)
                self.assertIn("unclear raw HTML", errors)

    def test_clear_raw_html_is_not_refused(self):
        """Usual tags, quotes in text and comments that hold tags pass."""
        for body in ("<p title=\"it's 3\" class='a \"b\"'>It's \"3\" &lt; 4</p>", '<img width=3 alt="a &gt; b &#39;c&#39; &#100; & d">',
                     "<details open><!-- don't edit <b>v3</b> --><summary>v3</summary></details >",
                     "`<b title='<'>` 3 <br>", 'A < 3, "b" > 4 <br/>',
                     "<table><tr><td>x < 3, it's ok</td></tr></table>", "<a\n  href = https://example.org/3?a#b\n>3</a>"):
            with self.subTest(body=body):
                self.assertEqual(self.run_tool(body), (0, ""))

    def test_reference_before_the_keyword_is_not_closed(self):
        """Every reference after a keyword before a tag counts, one in front of it does not."""
        for body in ("<p><b>x</b> see #7, Closes <b>#33</b></p>", "See #7. Closes <b>#33</b>", "<p>#7 Clo<b>ses</b> #33</p>"):
            with self.subTest(body=body):
                found = check_closing.closing_references(check_closing.body_references(body), REPO)
                self.assertEqual(set(found), {(REPO, 33)})

    def test_text_outside_raw_html_keeps_its_rules(self):
        """Raw HTML elsewhere in the body changes nothing for Markdown text and for comments that stand alone."""
        for body in ("This dis**closes #33**", "<!-- Closes #33 -->\n\n<details>\n\nText\n\n</details>",
                     "Text <!-- Closes #33 --> <b>x</b>", "<details>\n\nRefs #33\n\n</details>",
                     "<p>Fixes the parser, see #33</p>", "<b>Closes</b>\n\n#33"):
            with self.subTest(body=body):
                self.assertEqual(self.run_tool(body), (0, ""))

    def test_requirement_with_raw_html_loses_no_word(self):
        """Bare tags and closed comments go, any other raw HTML stays in the requirement as it is written."""
        for item, shown in (('<div><style/a=">Must pass</div>', '<style/a=">Must pass</div>'),
                            ('<div><style/title="Must pass"></div>', '<style/title="Must pass"></div>'),
                            ('<div title="<!--">Must pass</div><!-- -->', '<div title="<!--">Must pass</div><!-- -->'),
                            ("Press <kbd>Ctrl</kbd> &amp; <b>C</b><!-- x -->", "Press Ctrl & C"), ("<hr>", "<hr>"),
                            ('Read <img alt="the guide">', 'Read <img alt="the guide">'), ("<!-- open", "<!-- open")):
            with self.subTest(item=item):
                self.assertEqual(check_closing.requirements(f"## Done when\n\n- {item}\n"), [shown])
        self.assertEqual(check_closing.requirements("## Done when\n\n- <!-- hint -->\n- a\n"), ["a"])

    def test_requirement_with_raw_html_can_be_covered(self):
        """The item repeats the quoted text, with a backslash before each tag."""
        gh = FakeGh({4: {"body": '## Done when\n\n- Read <a href="x">it</a>\n'}})
        body = 'Closes #4\n\n## Covers #4\n\n- Read \\<a href="x">it -> `x`\n'
        self.assertEqual(self.run_tool(body, gh), (0, ""))

    def test_raw_html_in_a_title_hides_no_list(self):
        """A tag with attributes in a heading or label does not make it another title."""
        for title in ('## <a name="done"></a>Done when', '<span id="x">Done when:</span>',
                      '<b class="x">Acceptance</b><br>\nDone when:'):
            with self.subTest(title=title):
                self.assertEqual(check_closing.requirements(f"{title}\n\n- a\n"), ["a"])

    def test_requirement_heading_with_extra_words_is_recognised(self):
        """Extra words never drop requirements without a word."""
        for title in ("## Acceptance criteria: docs", "## Done when all of this holds", "## Acceptance criteria - docs",
                      "Done when all of this holds:", "**Acceptance criteria:** docs", "__Acceptance criteria:__ docs", "_Done when_: all pass",
                      "`Done when` - docs", "Done  when: docs", "**Done** when: docs", "## Done when:docs", "## Acceptance:docs", "Done when:docs",
                      "Acceptance:docs", "## Done when:`make test`", "## Acceptance: of risk", "Acceptance (docs)", "Acceptance (docs) - all"):
            with self.subTest(title=title):
                issue = f"## Done when\n- a\n\n## Notes\n- n\n\n{title}\n\n- b\n"
                self.assertEqual(check_closing.requirements(issue), ["a", "b"])
        for title in ("## Acceptances", "Acceptance of the plan is pending.", "Acceptance of the plan requires:", "Acceptance (see below) is pending.",
                      "## Acceptance of risk"):
            with self.subTest(title=title):
                self.assertEqual(check_closing.requirements(f"{title}\n\n- b\n"), [])

    def test_issue_body_that_is_not_text_fails_closed(self):
        """A number or a list as the issue body is a malformed answer, not an empty issue."""
        for value in (5, ["- a"], {}, False):
            with self.subTest(value=value):
                status, errors = self.run_tool("Closes #33", FakeGh(stdout=json.dumps({"body": value})))
                self.assertEqual(status, 2)
                self.assertIn("returned no issue", errors)

    def test_null_event_body_passes(self):
        """An empty pull request body closes nothing."""
        event = self.write("event.json", json.dumps({"pull_request": {"title": "feat: x", "body": None}}))
        self.assertEqual(check_closing.main(["--repo", REPO, "--event", event], run=FakeGh()), 0)

    def test_event_body_is_read(self):
        """The workflow path judges the body in the event file."""
        event = self.write("event.json", json.dumps({"pull_request": {"title": "feat: x", "body": "Closes #33"}}))
        with redirect_stderr(io.StringIO()):
            self.assertEqual(check_closing.main(["--repo", REPO, "--event", event], run=FakeGh()), 1)

    def test_title_reference_needs_coverage(self):
        """A squash merge copies the title into the commit message."""
        event = self.write("event.json", json.dumps({"pull_request": {"title": "feat: closes #33", "body": "No reference."}}))
        with redirect_stderr(io.StringIO()):
            self.assertEqual(check_closing.main(["--repo", REPO, "--event", event], run=FakeGh()), 1)
        self.assertEqual(self.run_tool("No reference.", extra=("--title", "Fixes #33"))[0], 1)

    def test_text_that_only_looks_like_a_comment_is_visible(self):
        """An escaped opener, or one that a blank line cuts off from its end, hides nothing."""
        for body in ("a <!-- b\n\nCloses #33\n\n-->", "\\<!-- Closes #33 -->"):
            with self.subTest(body=body):
                self.assertEqual(self.run_tool(body)[0], 1)

    def test_formatted_references_count(self):
        """Bold words, links and automatic links read like plain text."""
        address = "https://github.com/octo/repo/issues/33"
        for body in ("**Closes:** #33", "**Closes** #33", f"Closes <{address}>", f"Closes [#33]({address})",
                     f"Closes [the issue]({address})"):
            with self.subTest(body=body):
                self.assertEqual(self.run_tool(body)[0], 1)

    def test_keyword_and_number_in_separate_paragraphs_do_not_count(self):
        """A reference may wrap once, a blank line ends it."""
        self.assertEqual(self.run_tool("We closes\n\n#33 is next."), (0, ""))

    def test_requirements_under_a_sub_heading_count(self):
        """A deeper heading stays in the section, one of the same level ends it."""
        issue = "## Done when\n- a\n### Docs\n- b\n## Notes\n- c\n### More\n- d\n"
        self.assertEqual(check_closing.requirements(issue), ["a", "b"])
        issue = "## Done when\n- a\n### Acceptance\n- b\n### Docs\n- c\n\n> ## Quoted\n\n- d\n"
        self.assertEqual(check_closing.requirements(issue), ["a", "b", "c", "d"])

    def test_requirement_shown_as_code_counts(self):
        """An item that holds only a code block is a requirement too."""
        self.assertEqual(check_closing.requirements("Done when\n- a\n- ```\n  make x\n  ```\n"), ["a", "make x"])

    def test_covers_section_forms(self):
        """A colon, a deeper level, a second section and a requirement title above keep it a "Covers" section."""
        items = BOTH.partition("\n\n")[2]
        first, second = items.splitlines()
        for section in (f"## Covers #33:\n{items}", f"## **Covers #33**\n{items}", f"## Covers: #33\n{items}", f"## What\n### Covers #33\n{items}",
                        f"## Acceptance tests\n### Covers #33\n{items}",
                        f"## Covers #33\n{first}\n\nNotes.\n\n## Covers #34\n- z -> `z`\n\n## Covers #33\n{second}\n"):
            with self.subTest(section=section):
                self.assertEqual(self.run_tool("Closes #33\n\n" + section), (0, ""))

    def test_evidence_in_a_comment_does_not_count(self):
        """Evidence must be visible to a reviewer."""
        body = "Closes #4\n## Covers #4\n- a -> done <!-- `x` -->\n"
        self.assertEqual(self.run_tool(body, FakeGh({4: {"body": "Done when\n- a\n"}}))[0], 1)

    def test_too_large_input_fails_closed(self):
        """An input above the limit is refused, not cut."""
        with patch.object(check_closing, "MAX_INPUT_BYTES", 10):
            self.assertEqual(self.run_tool("a" * 10)[0], 0)
            self.assertEqual(self.run_tool("a" * 11)[0], 2)

    def test_heading_forms(self):
        """Underlined headings end a section, and a remark in brackets does not hide one."""
        self.assertEqual(check_closing.requirements("Done when\n---------\n- a\n\nNotes\n-----\n- b\n"), ["a"])
        self.assertEqual(check_closing.requirements("## Acceptance criteria (docs)\n- a\n"), ["a"])
        self.assertEqual(check_closing.requirements("## \u2705 Done when\n- a\n"), ["a"])
        self.assertEqual(check_closing.requirements("**Done when** (all):\n- a\n"), ["a"])

    def test_indented_code_is_no_coverage(self):
        """A list shown as code covers nothing."""
        shown = "## Covers #33\n\ntext\n\n" + "".join(f"    {line}\n" for line in BOTH.splitlines()[2:])
        self.assertEqual(self.run_tool("Closes #33\n\n" + shown)[0], 1)

    def test_coverage_needs_its_own_section(self):
        """Items above the "Covers" heading, or below a plain line of that text, cover nothing."""
        items = BOTH.partition("\n\n")[2]
        for body in (f"Closes #33\n\n{items}", f"Closes #33\n\nCovers #33\n\n{items}"):
            with self.subTest(body=body):
                self.assertEqual(self.run_tool(body)[0], 1)

    def test_too_deep_nesting_fails_closed(self):
        """Text the parser cannot read is an error, never a pass."""
        self.assertEqual(self.run_tool(">" * 60_000 + " Closes #33")[0], 2)

    def test_unreadable_input_fails_closed(self):
        """Exit 2, never 0, when nothing was judged."""
        for arguments in (["--body", str(self.folder / "absent")], ["--event", self.write("bad.json", "{")],
                          ["--event", self.write("none.json", "{}")]):
            with self.subTest(arguments=arguments), redirect_stderr(io.StringIO()):
                self.assertEqual(check_closing.main(["--repo", REPO, *arguments], run=FakeGh()), 2)

    def test_lookalike_words_do_not_match(self):
        """Words that only contain a keyword are ignored."""
        for text in ("discloses #5", "Closes#5x", "prefix #5", "Closes issue 5", "Refs #5"):
            with self.subTest(text=text):
                self.assertEqual(check_closing.closing_references(text, REPO), [])

    def test_accepted_reference_forms(self):
        """Every reference form names the same issue."""
        forms = ("Closes #5", "closes: #5", "CLOSED #5", "Fix GH-5", "fixed:#5", "Resolves octo/repo#5",
                 "resolve https://github.com/octo/repo/issues/5", "RESOLVED:\n#5", "Closes#5")
        for text in forms:
            with self.subTest(text=text):
                self.assertEqual(check_closing.closing_references(text, REPO), [(REPO, 5)])

    def test_done_when_section_ends_at_the_next_heading(self):
        """Later lists are not requirements."""
        self.assertEqual(check_closing.requirements(ISSUE), ["The parser reads tabs.", "The docs name the flag; and"])

    def test_label_lines_and_numbered_items_count(self):
        """A label line works like a heading, with any list marker."""
        for label in ("Done when", "**Acceptance criteria:**", "Acceptance:", "### DONE WHEN"):
            with self.subTest(label=label):
                self.assertEqual(check_closing.requirements(f"{label}\n\n1. one\n+ two\n* three\n"),
                                 ["one", "two", "three"])

    def test_task_list_items_count_anywhere(self):
        """Task items count unless they are fenced or commented out."""
        issue = "## Notes\n- [ ] open task\n- [x] done task\n- plain\n```\n- [ ] fenced\n```\n<!-- - [ ] hidden -->\n"
        self.assertEqual(check_closing.requirements(issue), ["open task", "done task"])

    def test_task_marker_must_start_the_inline_source(self):
        """Code and formatting can show a box without starting a task."""
        notes = "## Done when\n- a\n## Notes\n"
        for item, expected in (("<!-- c --> [ ] x", []), ("<!-- c -->\n  [ ] x", ["x"]), ("[x] **done**", ["done"]),
                               ("```\n  [ ] example\n  ```", []), ("    [ ] example", []), ("**[ ] example**", []),
                               (r"\[ ] example", []), ("<div>[ ] example</div>", [])):
            with self.subTest(item=item):
                self.assertEqual(check_closing.requirements(f"{notes}- {item}\n"), ["a", *expected])
        issue = "## Done when\n- ```\n  [ ] example\n  ```\n"
        self.assertEqual(check_closing.requirements(issue), ["[ ] example"])

    def test_continuation_lines_belong_to_the_item(self):
        """Wrapped text is part of its requirement."""
        issue = "Done when\n- a long\n  requirement\n\n  second paragraph\n\nOutside.\n"
        self.assertEqual(check_closing.requirements(issue), ["a long requirement second paragraph"])

    def test_requirement_with_an_arrow_and_offline_issue_file(self):
        """The split may fall on a later arrow."""
        issue = self.write("issue.md", "Done when\n- `a -> b` is read.\n")
        gh = FakeGh()
        body = "Closes #2\n## Covers #2\n- `a -> b` is read -> `test_arrow`\n"
        self.assertEqual(self.run_tool(body, gh, extra=("--issue", f"2={issue}")), (0, ""))
        self.assertEqual(gh.calls, [])

    def test_long_requirement_is_cut_in_the_finding(self):
        """Findings quote at most 120 characters."""
        status, errors = self.run_tool("Closes #4", FakeGh({4: {"body": "Done when\n- " + "y" * 300}}))
        self.assertEqual(status, 1)
        self.assertIn('"' + "y" * 120 + '"', errors)

    def test_end_punctuation_does_not_change_a_requirement(self):
        """List punctuation at the end is dropped, the same characters inside stay."""
        for text in ("Reads tabs", "reads  tabs.", "reads tabs; and", "reads tabs;or", "reads tabs; and ; .", "reads tabs ;"):
            self.assertEqual(check_closing.normalise(text), "reads tabs")
        for text in ("this and", "a; b", "; band"):
            self.assertEqual(check_closing.normalise(text), text)
        self.assertEqual(check_closing.normalise(" ;. ; and"), "")

    def test_long_punctuation_run_is_judged_in_linear_time(self):
        """A pull request text cannot stall the check with a run of semicolons."""
        started = time.monotonic()
        self.assertEqual(check_closing.normalise(";" * 60_000 + "x"), ";" * 60_000 + "x")
        self.assertEqual(check_closing.requirements("Done when " + ":" * 60_000 + "x\n- a\n"), ["a"])
        self.assertEqual(check_closing.requirements("Acceptance of " + ": " * 60_000 + "x\n\n- a\n"), [])
        self.assertLess(time.monotonic() - started, 2)

    def test_fetch_is_an_argument_list_with_a_timeout(self):
        """No shell line and no unbounded wait."""
        gh = FakeGh()
        self.run_tool("Closes #33", gh)
        self.assertEqual(gh.calls[0][0], ["gh", "api", "repos/octo/repo/issues/33"])
        self.assertEqual(gh.calls[0][1]["timeout"], 30)

    def test_fetch_failure_fails_closed(self):
        """A failed or malformed answer is exit 2."""
        for gh in (FakeGh(returncode=1), FakeGh(stdout="not json"), FakeGh(stdout="{}"),
                   FakeGh(error=FileNotFoundError("gh"))):
            status, errors = self.run_tool("Closes #33", gh)
            self.assertEqual(status, 2)
            self.assertIn("octo/repo#33", errors)

    def test_fetch_timeout_fails_closed(self):
        """A timeout is exit 2."""
        status, errors = self.run_tool("Closes #33", FakeGh(error=check_closing.subprocess.TimeoutExpired("gh", 30)))
        self.assertEqual(status, 2)
        self.assertIn("timed out", errors)

    def test_issue_limit_is_never_checked_in_part(self):
        """Above the limit nothing is fetched."""
        gh = FakeGh()
        status, _ = self.run_tool(" ".join(f"Closes #{n}" for n in range(1, 22)), gh)
        self.assertEqual((status, gh.calls), (2, []))
        self.run_tool(" ".join(f"Closes #{n}" for n in range(1, 21)), gh)
        self.assertEqual(len(gh.calls), 20)


if __name__ == "__main__":
    unittest.main(verbosity=2)
