#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Tests for refresh_skills."""
import os
import tempfile
import unittest
from pathlib import Path

import refresh_skills


class ForgeReadTests(unittest.TestCase):
    def setUp(self):
        """Start with an empty answer folder and no recorded calls."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / 'reads'
        self.calls = []

    def read(self, endpoint):
        """Stand in for the forge and record each call."""
        self.calls.append(endpoint)
        return {'endpoint': endpoint}

    def test_one_call_per_endpoint_in_a_run_and_in_the_next(self):
        """A second reader on the same folder uses the kept answer."""
        for _ in range(2):
            reader = refresh_skills.CachedReader(self.read, self.folder)
            for _ in range(50):
                self.assertEqual(reader('repos/a/b'), {'endpoint': 'repos/a/b'})
        self.assertEqual(self.calls, ['repos/a/b'])

    def test_other_endpoints_are_read(self):
        """A kept answer never stands in for another endpoint."""
        reader = refresh_skills.CachedReader(self.read, self.folder)
        reader('repos/a/b')
        self.assertEqual(reader('repos/a/b/license?ref=1'), {'endpoint': 'repos/a/b/license?ref=1'})
        self.assertEqual(len(self.calls), 2)

    def test_an_old_answer_is_read_again(self):
        """An answer past its age limit is asked for again."""
        reader = refresh_skills.CachedReader(self.read, self.folder)
        reader('repos/a/b')
        for path in self.folder.iterdir():
            os.utime(path, (1, 1))
        reader('repos/a/b')
        self.assertEqual(len(self.calls), 2)

    def test_a_failed_read_is_not_kept(self):
        """A server error is not remembered, so the next call tries again."""
        def fail(endpoint):
            """Record the call and answer with a server error."""
            self.calls.append(endpoint)
            raise ValueError('HTTP 502')
        reader = refresh_skills.CachedReader(fail, self.folder)
        for _ in range(2):
            with self.assertRaises(ValueError):
                reader('repos/a/b')
        self.assertEqual(len(self.calls), 2)

    def test_a_missing_page_is_remembered_for_the_run(self):
        """A missing page is asked for once and raises the same error afterwards."""
        def missing(endpoint):
            """Record the call and answer that the page does not exist."""
            self.calls.append(endpoint)
            raise ValueError('gh: Not Found (HTTP 404)')
        reader = refresh_skills.CachedReader(missing, self.folder)
        for _ in range(3):
            with self.assertRaisesRegex(ValueError, '404'):
                reader('repos/a/b/license?ref=1')
        self.assertEqual(len(self.calls), 1)


class OriginTests(unittest.TestCase):
    def test_pipeline_notes_are_not_hand_edits(self):
        """Notes the adoption writes itself do not block a refresh."""
        notes = 'added provenance and licence attribution; name changed from a to b'
        self.assertEqual(refresh_skills.hand_edits(notes), [])

    def test_another_note_is_a_hand_edit(self):
        """A note the adoption does not write is returned."""
        self.assertEqual(refresh_skills.hand_edits('added provenance and licence attribution; removed a chapter'),
                         ['removed a chapter'])

    def test_no_notes(self):
        """A skill without notes has no hand edits."""
        self.assertEqual(refresh_skills.hand_edits(''), [])

    def test_reuse_licence_changes_one_annotation(self):
        """Only the named skill gets the new licence; an unknown skill is refused."""
        block = '[[annotations]]\npath = ["skills/{0}/**"]\nprecedence = "override"\nSPDX-License-Identifier = "MIT"\n\n'
        text = block.format('a') + block.format('b')
        changed = refresh_skills.reuse_licence(text, 'b', 'Apache-2.0')
        self.assertEqual(changed, block.format('a') + block.format('b').replace('MIT', 'Apache-2.0'))
        with self.assertRaises(ValueError):
            refresh_skills.reuse_licence(text, 'c', 'MIT')

    def test_reuse_licence_names_the_author(self):
        """An author replaces the general copyright line of the named skill only."""
        block = ('[[annotations]]\npath = ["skills/{0}/**"]\nprecedence = "override"\n'
                 'SPDX-FileCopyrightText = "2026 o and contributors"\nSPDX-License-Identifier = "MIT"\n\n')
        text = block.format('a') + block.format('b')
        changed = refresh_skills.reuse_licence(text, 'b', 'CC-BY-4.0', 'Ada')
        self.assertEqual(changed, block.format('a') + block.format('b').replace('MIT', 'CC-BY-4.0').replace('o and contributors', 'Ada'))


if __name__ == '__main__':
    unittest.main()
