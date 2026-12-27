# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Exercise the plugin marketplace file: written from the install set, refused when it drifts."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

import plugin_marketplace


class PluginMarketplaceTests(unittest.TestCase):
    def setUp(self):
        """Build a library of three skills with two of them in the install set."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for name in ("one", "two", "left-out"):
            (self.root / "skills" / name).mkdir(parents=True)
            (self.root / "skills" / name / "SKILL.md").write_text("x\n", encoding="utf-8")
        (self.root / ".standards.yaml").write_text(
            "repository:\n  owner: team\n  name: skills\n  homepage: https://example.org/\n"
            "  description: Test library\n", encoding="utf-8")
        self.select("one\ntwo\n")

    def test_committed_manifest(self):
        """Check the real install set, repository metadata and committed bytes."""
        self.assertEqual(plugin_marketplace.main(["check"]), 0)

    def test_repository_identity(self):
        """The plugin definition comes from the repository that publishes it."""
        self.assertEqual(self.run_tool("write"), (0, ""))
        path = self.root / plugin_marketplace.MARKETPLACE
        plugin = json.loads(path.read_text(encoding="utf-8"))["plugins"][0]
        self.assertIs(plugin.get("strict"), False)
        self.assertEqual(plugin["repository"], "https://github.com/team/skills")
        self.assertEqual(plugin["homepage"], "https://example.org/")
        self.assertEqual(plugin["description"], "Test library")
        metadata = self.root / ".standards.yaml"
        metadata.write_text(metadata.read_text(encoding="utf-8").replace("team", "other"), encoding="utf-8")
        self.assertEqual(self.run_tool("check")[0], 1)
        metadata.write_text("repository: {}\n", encoding="utf-8")
        self.assertEqual(self.run_tool("write")[0], 1)

    def select(self, text):
        """Write the install set."""
        (self.root / "install-set.txt").write_text(text, encoding="utf-8")

    def run_tool(self, command):
        """Run one command and return its exit status and error text."""
        errors = io.StringIO()
        with redirect_stderr(errors):
            status = plugin_marketplace.main([command, str(self.root)])
        return status, errors.getvalue()

    def test_written_file_names_the_install_set_and_passes(self):
        """The written file lists the install set in order, and the check accepts it."""
        self.assertEqual(self.run_tool("write"), (0, ""))
        document = json.loads((self.root / plugin_marketplace.MARKETPLACE).read_text(encoding="utf-8"))
        self.assertEqual(document["plugins"][0]["skills"], ["./skills/one", "./skills/two"])
        self.assertEqual(self.run_tool("check"), (0, ""))

    def test_check_refuses_a_file_that_drifted(self):
        """A changed install set makes the old file fail the check."""
        self.run_tool("write")
        self.select("one\n")
        status, errors = self.run_tool("check")
        self.assertEqual(status, 1)
        self.assertIn("differs from install-set.txt", errors)

    def test_line_endings_are_written_and_checked_exactly(self):
        """The file has plain line feeds on every platform, and other endings fail the check."""
        self.run_tool("write")
        path = self.root / plugin_marketplace.MARKETPLACE
        written = path.read_bytes()
        self.assertNotIn(b"\r", written)
        path.write_bytes(written.replace(b"\n", b"\r\n"))
        self.assertEqual(self.run_tool("check")[0], 1)

    def test_check_refuses_a_missing_file(self):
        """No file at all fails the check."""
        self.assertEqual(self.run_tool("check")[0], 1)

    def test_an_empty_or_unknown_set_is_refused(self):
        """A set without skills, or with a name that has no folder, writes nothing."""
        for text, reason in (("# none\n", "names no skill"), ("absent\n", "unknown skill")):
            with self.subTest(text=text):
                self.select(text)
                status, errors = self.run_tool("write")
                self.assertEqual(status, 1)
                self.assertIn(reason, errors)

    def test_a_second_manifest_is_refused(self):
        """A second definition could override or expand the explicit skill list."""
        self.assertEqual(self.run_tool("write"), (0, ""))
        path = self.root / plugin_marketplace.MARKETPLACE
        path.with_name("plugin.json").write_text("{}", encoding="utf-8")
        self.assertEqual(self.run_tool("check")[0], 1)

    def test_an_unknown_command_is_a_usage_error(self):
        """A command other than write and check returns status 2."""
        self.assertEqual(self.run_tool("other")[0], 2)


if __name__ == "__main__":
    unittest.main()
