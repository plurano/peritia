#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Tests for refresh_skills."""
import contextlib
import difflib
import io
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import adopt_skills
import candidates
import check_skills
import refresh_skills
import test_adopt_skills as fixtures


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

    def test_a_note_that_only_starts_like_the_pipeline(self):
        """An edit added to the end of a pipeline note is still a hand edit."""
        for note in ('added provenance and licence attribution and rewrote the intro',
                     'markdown formatting normalized by hand',
                     'code fences without a language marked text, one example removed'):
            with self.subTest(note=note):
                self.assertEqual(refresh_skills.hand_edits(note), [note])

    def test_wording_ignores_what_the_pipeline_changes(self):
        """The added fence language, the name and the layout do not count; a changed word does."""
        before = '---\nname: a\n---\n* Read it\n```\nx one\n```\n'
        after = '---\nname: a-owner\n---\n\n- Read it\n\n```text\nx one\n```\n'
        self.assertEqual(refresh_skills.wording(before), refresh_skills.wording(after))
        self.assertNotEqual(refresh_skills.wording(before), refresh_skills.wording(after.replace('Read', 'Skip')))

    def test_wording_keeps_numbers_and_operators(self):
        """A changed mode, address, limit, operator or flag is not layout."""
        pairs = (('chmod 777 x', 'chmod 600 x'), ('0.0.0.0/0', '127.0.0.1/32'), ('--max-time 60', '--max-time 10'),
                 ('a != b', 'a == b'), ('rm -r x', 'rm -f x'), ('A_KEY', 'AKEY'))
        for before, after in pairs:
            with self.subTest(before=before):
                self.assertNotEqual(refresh_skills.wording(f'Run `{before}`.\n'), refresh_skills.wording(f'Run `{after}`.\n'))

    def test_wording_ignores_gate_layout(self):
        """List numbers, table rules and an emphasis line made a heading are layout."""
        before = '**Setup**\n1. a\n1. b\n\n|x|y|\n|--|:-:|\n|1|2|\n'
        after = '### Setup\n\n1. a\n2. b\n\n| x | y |\n| --- | :---: |\n| 1 | 2 |\n'
        self.assertEqual(refresh_skills.wording(before), refresh_skills.wording(after))

    def test_only_the_patch_note_names_patches(self):
        """Files another note lists in brackets are not taken for patched ones."""
        note = 'applied review patches (SKILL.md (t1)); omitted files refused by markdown gate (extra.md (MD013))'
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / 'SKILL.md.patch').touch()
            self.assertEqual(refresh_skills.missing_patches(note, Path(folder)), [])

    def test_a_repository_that_left_the_recorded_licence_needs_a_reader(self):
        """The declaration of the skill does not cover a repository that changed its licence."""
        row = {'licence': 'MIT', 'changes': ''}
        apache = (fixtures.REPO / 'LICENSES/Apache-2.0.txt').read_text(encoding='utf-8')
        for now in (apache, 'All rights reserved.\n', ''):
            with self.subTest(now=now[:20]), self.assertRaises(refresh_skills.LicenceChanged):
                refresh_skills.licence_evidence(row, [], now, 'MIT', fixtures.LICENCE)
        self.assertEqual(refresh_skills.licence_evidence(row, [], apache, 'MIT', apache), 'spdx:MIT')

    def test_a_moved_source_is_named(self):
        """Another source repository in the front matter is returned; the same one is not."""
        text = '---\nname: a\ndescription: Use when testing.\nsource_repo: o/a\n---\n'
        self.assertEqual(refresh_skills.moved_source(text, text), '')
        self.assertIn('o/b', refresh_skills.moved_source(text, text.replace('o/a', 'o/b')))

    def test_explicit_weak_licence_id_is_accepted(self):
        """The command accepts the exact GNU SPDX id returned by the parser."""
        name = 'LGPL-3.0-only'
        with patch.object(refresh_skills, 'refresh', return_value=[]) as refresh, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(refresh_skills.main(['--checkouts', '.', '--source', 'owner/repo', '--relicense', name]), 0)
            self.assertEqual(refresh.call_args.args[4], frozenset({name}))

    def test_a_missing_patch_is_named(self):
        """A patched file without its patch is returned; one with its patch is not."""
        note = 'applied review patches (SKILL.md (a, b), docs/x.md (c)); added provenance and licence attribution'
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / 'SKILL.md.patch').touch()
            self.assertEqual(refresh_skills.missing_patches(note, Path(folder)), ['docs/x.md'])

    def test_licence_evidence(self):
        """The SPDX text stands in only for a licence the skill itself declares."""
        row = {'licence': 'MIT', 'changes': ''}
        apache = (fixtures.REPO / 'LICENSES/Apache-2.0.txt').read_text(encoding='utf-8')
        evidence = refresh_skills.licence_evidence
        self.assertEqual(evidence(row, ['LICENSE'], apache, ''), 'folder')
        self.assertEqual(evidence(row, [], fixtures.LICENCE, ''), 'repository')
        self.assertEqual(evidence(row, [], apache, 'MIT'), 'spdx:MIT')
        for text in (apache, 'All rights reserved.\n', ''):
            with self.subTest(text=text[:20]), self.assertRaises(refresh_skills.LicenceChanged):
                evidence(row, [], text, '')

    def test_declared_licence_in_either_spelling(self):
        """Both spellings of the front matter key are read."""
        for key in ('license', 'licence'):
            text = f'---\nname: a\ndescription: Use when testing.\n{key}: Apache-2.0\n---\n'
            self.assertEqual(refresh_skills.declared_licence(text), 'Apache-2.0')
        self.assertEqual(refresh_skills.declared_licence('---\nname: a\ndescription: Use when testing.\n---\n'), '')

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
        changed = refresh_skills.reuse_licence(text, 'b', 'CC-BY-4.0', 'Ada', 'sickn33/agentic-awesome-skills')
        self.assertEqual(changed, block.format('a') + block.format('b').replace('MIT', 'CC-BY-4.0 AND MIT').replace(
            '"2026 o and contributors"', '["2026 Ada", "2026 Antigravity User"]'))
        self.assertEqual(refresh_skills.reuse_licence(changed, 'b', 'CC-BY-4.0', 'Ada', 'sickn33/agentic-awesome-skills'), changed)


class RefreshTests(unittest.TestCase):
    """Refresh adopted fixture skills from a changed upstream."""

    source = fixtures.AdoptionTests.source
    candidate = fixtures.AdoptionTests.candidate
    reader = fixtures.AdoptionTests.reader
    invoke = fixtures.AdoptionTests.invoke

    def setUp(self):
        """Adopt the skills one and two, then let upstream change both."""
        fixtures.AdoptionTests.setUp(self)
        names = ('one', 'two')
        pin = self.source({'LICENSE': fixtures.LICENCE} | {f'pack/{name}/SKILL.md': fixtures.MD.format(name=name) for name in names})
        for name in names:
            self.candidate(name=name, folder=f'pack/{name}', pin=pin, evidence='repository', domains='core')
        rows, _ = self.invoke()
        self.assertEqual([row['verdict'] for row in rows], ['adopted'] * 2, rows)
        self.checkout = self.checkouts / 'owner__repo'
        self.upstream({f'pack/{name}/SKILL.md': fixtures.MD.format(name=name) + '\nNew advice.\n' for name in names})
        for gate in ('markdown_gate', 'hiss_gate'):
            self.enterContext(patch.object(adopt_skills, gate, fixtures.passing_gate))
        self.before = fixtures.snapshot(self.root)

    def upstream(self, files):
        """Commit changed files upstream and check the commit out."""
        adopt_skills.git(self.checkout, 'sparse-checkout', 'disable')
        for name, text in files.items():
            (self.checkout / name).write_text(text, encoding='utf-8')
        adopt_skills.git(self.checkout, 'add', '--all')
        tree = adopt_skills.git(self.checkout, 'write-tree').decode().strip()
        pin = adopt_skills.git(self.checkout, 'commit-tree', tree, '-p', 'HEAD', data=b'Change\n').decode().strip()
        adopt_skills.git(self.checkout, 'update-ref', 'HEAD', pin)

    def refresh(self, apply=True, relicense=()):
        """Refresh the fixture source and return the rows by skill."""
        rows = refresh_skills.refresh(self.root, self.checkouts, ['owner/repo'], [], frozenset(relicense), apply)
        return {row['skill']: row for row in rows}

    def verdicts(self, **options):
        """Return the verdict of each skill."""
        return {name: row['verdict'] for name, row in self.refresh(**options).items()}

    def changed(self):
        """Return the paths that differ from the root before the refresh."""
        after = fixtures.snapshot(self.root)
        return {name for name in after.keys() | self.before.keys() if after.get(name) != self.before.get(name)}

    def test_apply_replaces_and_preview_does_not(self):
        """A preview reports the same verdicts and writes nothing."""
        self.assertEqual(self.verdicts(apply=False), {'one': 'refreshed', 'two': 'refreshed'})
        self.assertEqual(self.changed(), set())
        self.assertEqual(self.verdicts(), {'one': 'refreshed', 'two': 'refreshed'})
        self.assertIn('New advice.', (self.root / 'skills/two/SKILL.md').read_text(encoding='utf-8'))
        self.assertEqual(check_skills.check(self.root), 0)
        self.assertEqual([path.name for path in self.root.glob('.adopt-publish*')], [])
        self.assertEqual(self.verdicts(), {'one': 'current', 'two': 'current'})

    def test_a_failure_at_any_move_restores_everything(self):
        """Stop at each move in turn; the root is as before every time."""
        real, stopped = os.replace, 0
        for limit in range(40):
            left = [limit]

            def failing(source, target, left=left):
                """Fail once, at the move the counter names."""
                left[0] -= 1
                if left[0] == -1:
                    raise OSError('disk full')
                real(source, target)

            with patch.object(os, 'replace', failing):
                try:
                    self.refresh()
                except OSError as error:
                    self.assertIn('disk full', str(error))
                    stopped += 1
                else:
                    break
            self.assertEqual(self.changed() - {'.adopt-skills.lock'}, set(), f'move {limit}')
        self.assertGreater(stopped, 4)
        self.assertEqual(check_skills.check(self.root), 0)

    def kill_at_second_skill(self):
        """Refresh in a process that ends without cleanup while the new skills move in."""
        real = os.replace

        def killing(source, target):
            """End the process without any cleanup before the second new skill arrives."""
            if Path(target) == self.root / 'skills/two' and Path(source).parent.name == 'skills':
                os._exit(9)
            real(source, target)

        pid = os.fork()
        if pid == 0:
            with patch.object(os, 'replace', killing):
                self.refresh()
            os._exit(0)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 9)
        self.assertFalse((self.root / 'skills/two').exists())

    def test_next_apply_recovers_after_a_hard_kill(self):
        """A process killed while the new skills move in leaves a journal the next run rolls back."""
        self.kill_at_second_skill()
        adopt_skills._reconcile_publish_journal(self.root, apply=True)
        self.assertEqual(self.changed() - {'.adopt-skills.lock'}, set())

    def kill_at(self, function):
        """Refresh in a process that ends without cleanup when it calls the named function of the pipeline."""
        pid = os.fork()
        if pid == 0:
            with patch.object(adopt_skills, function, lambda *_, **__: os._exit(9)):
                self.refresh()
            os._exit(0)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 9)

    def test_next_apply_recovers_from_a_kill_before_the_journal(self):
        """Skills moved aside before the journal existed come back; a preview says so instead of reading half a tree."""
        self.kill_at('_write_publish_journal')
        self.assertFalse((self.root / 'skills/one').exists())
        with self.assertRaisesRegex(ValueError, 'interrupted refresh pending'):
            self.refresh(apply=False)
        adopt_skills._reconcile_publish_journal(self.root, apply=True)
        self.assertEqual(self.changed() - {'.adopt-skills.lock'}, set())

    def test_a_recovery_that_stops_can_run_again(self):
        """A recovery that fails half way does not delete a skill it had already put back."""
        self.kill_at_second_skill()
        real, moves = os.replace, []

        def failing(source, target):
            """Fail at the second skill that returns."""
            if Path(source).parent.name == adopt_skills.REPLACED_DIR:
                moves.append(source)
                if len(moves) == 2:
                    raise OSError('disk full')
            real(source, target)

        with patch.object(os, 'replace', failing), self.assertRaisesRegex(OSError, 'disk full'):
            adopt_skills._reconcile_publish_journal(self.root, apply=True)
        with self.assertRaisesRegex(ValueError, 'interrupted publication pending'):
            self.refresh(apply=False)
        adopt_skills._reconcile_publish_journal(self.root, apply=True)
        self.assertEqual(self.changed() - {'.adopt-skills.lock'}, set())

    def test_a_deleted_file_is_an_edit(self):
        """A file of upstream removed by hand stops the refresh; one a note calls omitted does not."""
        checkout, skill = self.checkout, self.root / 'skills/one'
        self.upstream({'pack/one/run.sh': 'true\n'})
        row = refresh_skills.origin_row(skill)
        row['commit'] = adopt_skills.git(checkout, 'rev-parse', 'HEAD').decode().strip()
        self.assertEqual(refresh_skills.missing_files(row, checkout, skill), ['run.sh'])
        row['changes'] = 'omitted files refused by HISS gate (run.sh (HISS-07))'
        self.assertEqual(refresh_skills.missing_files(row, checkout, skill), [])

    def test_source_change_needs_a_reader_even_without_an_upstream_note(self):
        """Reject a new external source before reusing a repository licence."""
        before = fixtures.MD.format(name='one')
        for key in (*candidates.AGGREGATOR_UPSTREAM_KEYS, 'source_type'):
            with self.subTest(key=key):
                text = before.replace('---\n\n', f'{key}: other/project\n---\n\n')
                self.assertIn(key, refresh_skills.moved_source(before, text))
        self.upstream({'pack/one/SKILL.md': before.replace('---\n\n', 'source_type: third-party\n---\n\n')})
        self.assertEqual(self.verdicts(apply=False)['one'], 'licence')

    def test_keep_the_licence_named_in_the_skill(self):
        """Do not rename the file a complete front matter pointer names."""
        (self.checkout / 'LICENSE').rename(self.checkout / 'LICENSE.md')
        text = fixtures.MD.format(name='one').replace('---\n\n', 'license: See LICENSE.md\n---\n\n')
        self.upstream({'pack/one/SKILL.md': text})
        result = self.refresh()['one']
        self.assertEqual(result['verdict'], 'refreshed', result)
        self.assertTrue((self.root / 'skills/one/LICENSE.md').is_file())

    def test_only_the_recorded_code_patch_is_explained(self):
        """Unlike Markdown formatting, indentation and line endings in code are significant."""
        before = 'if ready:\n    run()\n    finish()\n'
        after = before.replace('ready', 'safe')
        self.upstream({'pack/one/run.py': before})
        skill = self.root / 'skills/one'
        row = refresh_skills.origin_row(skill)
        row['commit'] = adopt_skills.git(self.checkout, 'rev-parse', 'HEAD').decode().strip()
        folder = self.root / adopt_skills.PATCHES_DIR / 'one'
        folder.mkdir(parents=True)
        lines = difflib.unified_diff(before.splitlines(True), after.splitlines(True), 'a/run.py', 'b/run.py', n=1)
        (folder / 'run.py.patch').write_text('# threads: t1\n' + ''.join(lines), encoding='utf-8')
        for data, changed in ((after.encode(), False), (after.replace('    finish', 'finish').encode(), True),
                              (b'\xff', True)):
            with self.subTest(data=data):
                (skill / 'run.py').write_bytes(data)
                edited = refresh_skills.unrecorded_edits(row, self.checkout, skill, self.root)
                self.assertEqual('run.py' in edited, changed)

    def test_recovery_refuses_unsafe_replacements(self):
        """Check interrupted replacement paths before restoring even one skill."""
        staging = self.root / '.adopt-publish-test'
        replaced = staging / adopt_skills.REPLACED_DIR
        replaced.mkdir(parents=True)
        (replaced / 'link').symlink_to(self.root / 'skills/one')
        with self.assertRaisesRegex(ValueError, 'symlink'):
            adopt_skills._moved_aside(self.root, staging)
        (replaced / 'link').unlink()
        (replaced / 'bad.name').mkdir()
        with self.assertRaisesRegex(ValueError, 'invalid'):
            adopt_skills._moved_aside(self.root, staging)
        (replaced / 'bad.name').rmdir()
        sandbox = self.root / 'sandbox'
        sandbox.mkdir()
        (sandbox / 'skills').symlink_to(self.root / 'skills')
        with self.assertRaisesRegex(ValueError, 'symlink'):
            adopt_skills._reconcile_publish_journal(sandbox, apply=False)

    def test_an_edit_beside_a_patch_is_kept(self):
        """A patched file counts as unchanged only as far as its patch goes."""
        markdown = self.root / 'skills/one/SKILL.md'
        text = markdown.read_text(encoding='utf-8')
        folder = self.root / adopt_skills.PATCHES_DIR / 'one'
        folder.mkdir(parents=True)
        new = text.replace('Use when testing', 'Use when checking')
        lines = difflib.unified_diff(text.splitlines(True), new.splitlines(True), 'a/SKILL.md', 'b/SKILL.md')
        (folder / 'SKILL.md.patch').write_text('# threads: t1\n' + ''.join(lines), encoding='utf-8')
        for now, verdict in ((new, 'refreshed'), (text, 'refreshed'), (new + '\nOurs.\n', 'manual')):
            with self.subTest(verdict=verdict):
                markdown.write_text(now, encoding='utf-8')
                self.assertEqual(self.verdicts(apply=False)['one'], verdict)

    def test_an_edit_without_a_note_is_kept(self):
        """A word changed by hand, or a file added by hand, stops the refresh of that skill only."""
        markdown = self.root / 'skills/one/SKILL.md'
        text = markdown.read_text(encoding='utf-8')
        markdown.write_text(text.replace('Check the result', 'Check the output'), encoding='utf-8')
        rows = self.refresh()
        self.assertEqual({name: row['verdict'] for name, row in rows.items()}, {'one': 'manual', 'two': 'refreshed'})
        self.assertIn('SKILL.md', rows['one']['reason'])
        markdown.write_text(text, encoding='utf-8')
        (self.root / 'skills/one/notes.txt').write_text('ours\n', encoding='utf-8')
        self.assertEqual(self.refresh()['one']['verdict'], 'manual')

    def test_a_changed_repository_licence_is_reported(self):
        """A new licence file upstream stops the refresh although no skill declares a licence."""
        apache = (fixtures.REPO / 'LICENSES/Apache-2.0.txt').read_text(encoding='utf-8')
        self.upstream({'LICENSE': apache})
        self.assertEqual(self.verdicts(), {'one': 'licence', 'two': 'licence'})
        self.assertEqual(self.changed() - {'.adopt-skills.lock'}, set())

    def test_a_declared_licence_needs_a_reader(self):
        """A licence upstream now declares is taken only when it is named."""
        shutil.copyfile(fixtures.REPO / 'LICENSES/Apache-2.0.txt', self.root / 'LICENSES/Apache-2.0.txt')
        text = fixtures.MD.format(name='one').replace('---\n\n', 'licence: Apache-2.0\n---\n\n', 1)
        self.upstream({'pack/one/SKILL.md': text})
        self.assertEqual(self.verdicts(apply=False)['one'], 'licence')
        self.assertEqual(self.verdicts(relicense=['Apache-2.0'])['one'], 'refreshed')
        self.assertIn('Apache-2.0', (self.root / 'REUSE.toml').read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
