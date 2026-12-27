# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Tests for tools/site_hook.py, the skill lists of the documentation site."""
import tempfile
import unittest
from pathlib import Path

import site_hook

URL = "https://github.com/example/library"


class SiteHookTests(unittest.TestCase):
    """Each test builds a small library in a temporary folder."""

    def setUp(self) -> None:
        """Build a library of three skills from two sources, with one of them in the install set."""
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name)
        self.add("beta", "Second skill", "owner/two")
        self.add("alpha", "First skill", "owner/one")
        self.add("gamma", "Third skill", "owner/two")
        (self.root / "install-set.txt").write_text("# comment\n\ngamma\n", encoding="utf-8")

    def add(self, name: str, description: str, source: str, licence: str = "licence: MIT\n") -> None:
        """Write one skill folder."""
        folder = self.root / "skills" / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\n\nBody\n", encoding="utf-8")
        (folder / "ORIGIN.md").write_text(f"upstream: <https://github.com/{source}>\n{licence}", encoding="utf-8")

    def render(self, text: str) -> str:
        """Render one page against the temporary library."""
        return site_hook.render(text, self.root, URL)

    def test_page_without_marker_is_unchanged(self) -> None:
        """A page that asks for no list passes through as it is."""
        self.assertEqual(self.render("# Page\n"), "# Page\n")

    def test_count(self) -> None:
        """The count marker becomes the number of skill folders."""
        self.assertEqual(self.render("<!-- skills:count --> skills"), "3 skills")

    def test_install_set_lists_only_named_skills(self) -> None:
        """The short list links the skills of install-set.txt and leaves out the rest."""
        page = self.render("<!-- skills:install-set -->")
        self.assertIn(f'<a href="{URL}/tree/main/skills/gamma">gamma</a>', page)
        self.assertNotIn("alpha", page)

    def test_library_groups_by_source_largest_first(self) -> None:
        """Sources with more skills come first; skills are in alphabetical order."""
        page = self.render("<!-- skills:library -->")
        self.assertLess(page.index("## owner/two"), page.index("## owner/one"))
        self.assertLess(page.index(">beta<"), page.index(">gamma<"))
        self.assertIn("1 skill from", page)
        self.assertIn("2 skills from", page)

    def test_a_skill_written_here_has_its_own_section(self) -> None:
        """A skill without an upstream is listed apart, with the licence of this repository."""
        self.add("alpha", "First skill", "owner/one")
        (self.root / "skills" / "alpha" / "ORIGIN.md").write_text("upstream: own\n", encoding="utf-8")
        page = self.render("<!-- skills:library -->")
        self.assertIn("## Written for this library", page)
        self.assertIn("<td>First skill</td><td>EUPL-1.2</td>", page)
        self.assertNotIn("github.com/)", page)

    def test_an_upstream_that_only_starts_with_own_stops_the_build(self) -> None:
        """Only the exact word "own" marks a skill written here."""
        (self.root / "skills" / "alpha" / "ORIGIN.md").write_text("upstream: owner/one\nlicence: MIT\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "no GitHub upstream"):
            self.render("<!-- skills:count -->")

    def test_upstream_text_is_escaped(self) -> None:
        """Markup in an upstream description is shown as text and never runs."""
        self.add("alpha", "'<script>alert(1)</script> & [x](y)'", "owner/one")
        page = self.render("<!-- skills:library -->")
        self.assertNotIn("<script>", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt; &amp;", page)

    def test_multi_line_description_becomes_one_line(self) -> None:
        """A YAML block description fits into one table cell."""
        self.add("alpha", "|\n  one\n\n  two", "owner/one")
        self.assertIn("<td>one two</td>", self.render("<!-- skills:library -->"))

    def assert_stops(self, message: str, page: str = "<!-- skills:count -->") -> None:
        """Rendering the page fails with this message."""
        with self.assertRaisesRegex(ValueError, message):
            self.render(page)

    def test_unknown_marker_stops_the_build(self) -> None:
        """A misspelt marker is an error, not text on the page."""
        self.assert_stops("unknown marker", "<!-- skills:other -->")

    def test_unknown_install_set_name_stops_the_build(self) -> None:
        """The install set may only name skills the library holds."""
        (self.root / "install-set.txt").write_text("nope\n", encoding="utf-8")
        self.assert_stops("lacks", "<!-- skills:install-set -->")

    def test_missing_licence_or_description_stops_the_build(self) -> None:
        """Both values are shown for every skill, so both must exist."""
        self.add("alpha", "Text", "owner/one", licence="")
        self.assert_stops("no licence")
        self.add("alpha", "", "owner/one")
        self.assert_stops("no description")

    def test_front_matter_that_is_no_mapping_stops_the_build(self) -> None:
        """Empty front matter and a bare list fail with the name of the folder."""
        for front in ("", "# only a comment", "- item"):
            with self.subTest(front):
                (self.root / "skills" / "alpha" / "SKILL.md").write_text(f"---\n{front}\n---\n", encoding="utf-8")
                self.assert_stops("alpha: the front matter of SKILL.md is not a mapping")

    def test_front_matter_the_checker_accepts_is_read(self) -> None:
        """Windows line ends and a file that ends with the closing line are valid."""
        for text in (b"---\r\ndescription: Edge\r\n---\r\n", b"---\ndescription: Edge\n---"):
            with self.subTest(text):
                (self.root / "skills" / "alpha" / "SKILL.md").write_bytes(text)
                self.assertIn("<td>Edge</td>", self.render("<!-- skills:library -->"))

    def test_byte_order_mark_is_accepted(self) -> None:
        """The checker accepts a byte order mark at the start of both files, so the site does too."""
        folder = self.root / "skills" / "alpha"
        for name in ("SKILL.md", "ORIGIN.md"):
            (folder / name).write_bytes(b"\xef\xbb\xbf" + (folder / name).read_bytes())
        self.assertIn("<td>First skill</td><td>MIT</td>", self.render("<!-- skills:library -->"))

    def test_an_empty_licence_does_not_take_the_next_line(self) -> None:
        """The line behind an empty licence field is not its value."""
        self.add("alpha", "Text", "owner/one", licence="licence:\nchanges: none\n")
        self.assert_stops("no licence")

    def test_underscores_in_a_repository_name_stay_text(self) -> None:
        """An underscore at the edge of a name does not start emphasis; the address keeps it as it is."""
        self.add("alpha", "Text", "owner/_repo_")
        page = self.render("<!-- skills:library -->")
        self.assertIn("## owner/\\_repo\\_\n", page)
        self.assertIn("(https://github.com/owner/_repo_)", page)

    def test_text_for_the_plain_file_is_replaced(self) -> None:
        """What stands between a marker and its end marker is not on the site; other text stays."""
        page = self.render("<!-- skills:count --> skills\n\n<!-- skills:library -->\nplain\n<!-- /skills -->\nend\n")
        self.assertTrue(page.startswith("3 skills\n\n## owner/two"))
        self.assertTrue(page.endswith("</table>\nend\n"))
        self.assertNotIn("plain", page)

    def test_install_set_comment_behind_a_name(self) -> None:
        """A comment may follow a name, as in the installer."""
        (self.root / "install-set.txt").write_text("gamma # why it is here\n", encoding="utf-8")
        self.assertIn(">gamma<", self.render("<!-- skills:install-set -->"))

    def test_empty_library_stops_the_build(self) -> None:
        """A folder without skills is an error, not an empty page."""
        with tempfile.TemporaryDirectory() as empty, self.assertRaisesRegex(ValueError, "no skills under"):
            site_hook.render("<!-- skills:count -->", Path(empty), URL)

    def test_this_library_renders(self) -> None:
        """The real skill folders and install set can be read without an error."""
        library = site_hook.read_library(site_hook.ROOT)
        self.assertEqual(len(library), len(list((site_hook.ROOT / "skills").glob("*/SKILL.md"))))
        self.assertTrue(site_hook.read_install_set(site_hook.ROOT, library))


if __name__ == "__main__":
    unittest.main()
