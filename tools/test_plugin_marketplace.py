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
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for name in ("one", "two", "left-out"):
            (self.root / "skills" / name).mkdir(parents=True)
            (self.root / "skills" / name / "SKILL.md").write_text("x\n", encoding="utf-8")
        self.select("one\ntwo\n")

    def select(self, text):
        (self.root / "install-set.txt").write_text(text, encoding="utf-8")

    def run_tool(self, command):
        errors = io.StringIO()
        with redirect_stderr(errors):
            status = plugin_marketplace.main([command, str(self.root)])
        return status, errors.getvalue()

    def test_written_file_names_the_install_set_and_passes(self):
        self.assertEqual(self.run_tool("write"), (0, ""))
        document = json.loads((self.root / plugin_marketplace.MARKETPLACE).read_text(encoding="utf-8"))
        self.assertEqual(document["plugins"][0]["skills"], ["./skills/one", "./skills/two"])
        self.assertEqual(self.run_tool("check"), (0, ""))

    def test_check_refuses_a_file_that_drifted(self):
        self.run_tool("write")
        self.select("one\n")
        status, errors = self.run_tool("check")
        self.assertEqual(status, 1)
        self.assertIn("differs from install-set.txt", errors)

    def test_check_refuses_a_missing_file(self):
        self.assertEqual(self.run_tool("check")[0], 1)

    def test_an_empty_or_unknown_set_is_refused(self):
        for text, reason in (("# none\n", "names no skill"), ("absent\n", "unknown skill")):
            with self.subTest(text=text):
                self.select(text)
                status, errors = self.run_tool("write")
                self.assertEqual(status, 1)
                self.assertIn(reason, errors)

    def test_an_unknown_command_is_a_usage_error(self):
        self.assertEqual(self.run_tool("other")[0], 2)


if __name__ == "__main__":
    unittest.main()
