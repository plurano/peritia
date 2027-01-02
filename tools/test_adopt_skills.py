#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Temporary sparse repositories and a fake GitHub reader; no live adoption."""
import base64
import csv
import hashlib
import io
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from dataclasses import replace
from functools import partial as partial_call
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

# isort: split
# Codacy's Ruff sorts tomllib without the py311 target.
import tomllib

# isort: split

import adopt_skills as adopt
import candidates
import census
import check_skills
import input_identity
import overlap
from licence_text import (
    LICENCE_NOTICES_FILE,
    MAX_LICENCE_BYTES,
)

REPO = Path(__file__).resolve().parent.parent
MD = '---\nname: {name}\ndescription: Use when testing adoption.\n---\n\n# Example\n\nCheck the result.\n'
COPY_MD = '---\nname: {name}\ndescription: Use when testing copied adoption.\n---\n\n# Example\n\nCheck the copy.\n'
LICENCE = (REPO / 'LICENSES/MIT.txt').read_text(encoding='utf-8').replace(
    'Copyright (c) <year> <copyright holders>', 'Copyright (c) 2025 Owner',
)
MIT_ZERO_LICENCE = (REPO / 'LICENSES/MIT-0.txt').read_text(encoding='utf-8')
CANDIDATE_FIELDS = ['source', 'path', 'skill_name', 'verdict', 'licence', 'licence_evidence', 'functions']
EMBED_MODEL = 'fixture-embed'
EMBED_PROVIDER = 'https://models.example.test/v1'
REAL_RUN = subprocess.run
LONG_SCRIPT = 'scripts/x@tail/' + 'b' * 150 + '/' + 'c' * 143 + '/run.py'
MARKDOWNLINT = REPO / 'tools/markdownlint'
FIXTURE_DRIVER = b"""\
import fs from 'node:fs';
import path from 'node:path';
import { install, normalize } from './normalize.mjs';

await normalize(process.argv.slice(2), async (run) => {
  const installed = path.join(import.meta.dirname, 'installed');
  if (fs.existsSync(installed)) return run(installed);
  fs.mkdirSync(installed);
  try {
    install(installed);
    await run(installed);
  } catch (error) {
    fs.rmSync(installed, { recursive: true, force: true });
    throw error;
  }
});
"""


class _FixtureNormalizer:
    """Keep only the locked install between Node processes in this test class."""

    def __init__(self, directory):
        """Snapshot trusted inputs before any per-case tool copies are made."""
        self.directory = Path(directory).resolve()
        self.inputs = self._inputs(MARKDOWNLINT)
        for name, content in self.inputs.items():
            (self.directory / name).write_bytes(content)
        self.driver = self.directory / 'fixture.mjs'
        self.driver.write_bytes(FIXTURE_DRIVER)
        self.owner = os.getpid()
        self.state = snapshot(self.directory)
        self.lock = threading.Lock()

    @staticmethod
    def _inputs(folder):
        """Read only regular files from an unredirected tool directory."""
        if folder.resolve() != folder:
            raise ValueError('redirected normalizer directory')
        inputs = {}
        for name in ('normalize.mjs', 'package.json', 'package-lock.json'):
            path = folder / name
            if path.is_symlink() or not path.is_file():
                raise ValueError(f'invalid normalizer input: {name}')
            inputs[name] = path.read_bytes()
        return inputs

    def script(self, folder, root):
        """Refuse foreign paths and drift on either side of the private copy."""
        if folder not in (MARKDOWNLINT, root / 'tools/markdownlint'):
            raise ValueError('unexpected normalizer directory')
        if self._inputs(folder) != self.inputs:
            raise ValueError('changed normalizer inputs')
        if (self.owner != os.getpid() or self.directory.resolve() != self.directory
                or snapshot(self.directory) != self.state):
            raise ValueError('unexpected private normalizer tree')
        return self.driver

    def command(self, original, root, args, **kwargs):
        """Route only adoption's normalizer invocation through the private driver."""
        if len(args) < 2 or args[0] != 'node' or Path(args[1]).name != 'normalize.mjs':
            return original(args, **kwargs)
        if any(arg == '--root' or arg.startswith('--root=') for arg in args[2:]):
            raise ValueError('fixture normalization must stay in the skill')
        if self.owner != os.getpid():
            return original(args, **kwargs)
        with self.lock:
            script = self.script(Path(args[1]).parent, root)
            result = original(['node', str(script), *args[2:]], **kwargs)
            if 'installed' not in self.state:
                self.state = snapshot(self.directory)
            return result


def reference_same_folders(named, wanted, delimiters, name_end):
    """Keep the original suffix and prefix checks independent of the optimized matcher."""
    shared = min(len(named), len(wanted))
    if not shared:
        return True
    first, *rest = named[-shared:]
    target, *tail = wanted[-shared:]
    if rest != tail:
        return False
    if first == target:
        return True
    if len(named) > shared:
        return False
    if len(first) < len(target):
        boundary = target[-len(first) - 1]
        return target.endswith(first) and re.fullmatch(rf'[{delimiters}]', boundary) is not None
    return first.endswith(target) and not re.search(name_end, first[:-len(target)])


def reference_names_file(text, rel):
    """Rebuild the prefix at each match as the original matcher did, for short inputs only."""
    delimiters = r'\s`"\'()<>\[\]'
    name_end = r'[\w.+-]$'
    *wanted, name = Path(rel).parts
    text = text.replace('\\', '/')
    for found in re.finditer(rf'{re.escape(name)}(?![\w/+-]|\.\w)', text):
        prefix = re.split(rf'[{delimiters}]', text[:found.start()])[-1]
        *folders, joined = prefix.split('/')
        if re.search(name_end, joined):
            continue
        named = []
        for part in folders:
            if part == '..':
                del named[-1:]
            elif part not in ('', '.'):
                named.append(part)
        if joined or reference_same_folders(named, wanted, delimiters, name_end):
            return True
    return False


def run_fixture_command(args, **kwargs):
    """Run local fixtures without inheriting Git configuration or downloading licences."""
    if args[:2] == ['reuse', 'download']:
        raise AssertionError('licence download fixtures must use a fake runner')
    explicit_env = kwargs.get('env')
    original_env = os.environ if explicit_env is None else explicit_env
    env = {key: value for key, value in original_env.items() if not key.startswith('GIT_')}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')
    if explicit_env is not None:
        for key in ('GIT_OPTIONAL_LOCKS', 'GIT_NO_LAZY_FETCH'):
            if key in original_env:
                env[key] = original_env[key]
    if args[0] == 'git' and 'commit-tree' in args:
        env.update(GIT_AUTHOR_NAME='Fixture', GIT_AUTHOR_EMAIL='fixture@example.org',
                   GIT_COMMITTER_NAME='Fixture', GIT_COMMITTER_EMAIL='fixture@example.org',
                   GIT_AUTHOR_DATE='2025-01-01T00:00:00Z', GIT_COMMITTER_DATE='2025-01-01T00:00:00Z')
    kwargs.setdefault('timeout', adopt.TIMEOUT)
    return REAL_RUN(args, **{**kwargs, 'env': env})


def tsv(path, fields, rows):
    with path.open('w', encoding='utf-8', newline='') as handle:
        writer = csv.DictWriter(handle, fields, delimiter='\t', lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)


def snapshot(root):
    return {str(p.relative_to(root)): ('link', str(p.readlink())) if p.is_symlink() else
            ('file', hashlib.sha256(p.read_bytes()).hexdigest()) if p.is_file() else ('dir', '')
            for p in root.rglob('*')}


def passing_gate(root, staging, skill):
    return None


class _OsReplaceProxy:
    """Delegate os attributes to stdlib os while overriding os.replace inside adopt."""

    def __init__(self, replace_fn):
        self.replace = replace_fn

    def __getattr__(self, name):
        return getattr(os, name)


class DefaultDownloadRunnerTests(unittest.TestCase):
    def test_returns_stdout_bytes(self):
        args = ['reuse', 'download', 'MIT-0']
        cwd = Path('fixture')
        with patch.object(adopt, 'command', return_value=b'Downloaded') as command:
            self.assertEqual(adopt.default_download_runner(args, cwd=cwd), b'Downloaded')
        command.assert_called_once_with(args, cwd=cwd, timeout=adopt.TIMEOUT)

    def test_failure_names_licence_and_includes_stderr(self):
        """Report the requested licence and the downloader's failure detail."""
        error = adopt.Refused('command: reuse: network error')
        with (patch.object(adopt, 'command', side_effect=error),
              self.assertRaisesRegex(ValueError, '^licence download failed for MIT-0: network error$')):
            adopt.default_download_runner(['reuse', 'download', 'MIT-0'])

    def test_empty_args_name_unknown_licence(self):
        """Reject a download request with no licence argument."""
        with (patch.object(adopt, 'command') as command,
              self.assertRaisesRegex(ValueError, '^licence download failed for unknown$')):
            adopt.default_download_runner([])
        command.assert_not_called()


class AdoptionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """Own one private directory until unittest finishes this class."""
        cls.normalizer = _FixtureNormalizer(cls.enterClassContext(tempfile.TemporaryDirectory()))

    def copy_markdownlint(self):
        """Copy the gate tools without carrying checkout dependencies into a case."""
        return shutil.copytree(MARKDOWNLINT, self.root / 'tools/markdownlint',
                               ignore=shutil.ignore_patterns('node_modules'), symlinks=True)

    def setUp(self):
        """Prepare an isolated temporary worktree and synthetic source repositories."""
        clean_env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
        clean_env['GIT_CONFIG_GLOBAL'] = os.devnull
        clean_env['GIT_CONFIG_NOSYSTEM'] = '1'
        self.enterContext(patch.dict(os.environ, clean_env, clear=True))
        self.enterContext(patch.object(subprocess, 'run', run_fixture_command))
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.root = self.base / 'root'
        self.root.mkdir()
        # Refresh tests borrow setUp without running this class's setUpClass.
        if isinstance(self, AdoptionTests):
            self.original_command = adopt.command
            command = partial_call(self.normalizer.command, self.original_command, self.root)
            self.enterContext(patch.object(adopt, 'command', command))
        (self.root / 'LICENSES').mkdir(exist_ok=True)
        shutil.copyfile(REPO / 'LICENSES/MIT.txt', self.root / 'LICENSES/MIT.txt')
        for name in ('.standards.yaml', '.standards-baseline.json'):
            src = REPO / name
            if src.is_file():
                shutil.copyfile(src, self.root / name)
        (self.root / 'REUSE.toml').write_text('version = 1\n', encoding='utf-8')
        (self.root / 'CREDITS.md').write_text('# Credits\n\n| Upstream | Licence | Skills taken |\n'
                                             '| --- | --- | --- |\n', encoding='utf-8')
        self.checkouts = self.base / 'checkouts'
        self.checkouts.mkdir()
        self.candidates, self.census, self.groups = [], [], []
        self.reader_calls = []

    def source(self, files, source='owner/repo', symlink=None, cone=False):
        """Create a sparse synthetic checkout and return its pinned commit ID."""
        checkout = self.checkouts / source.replace('/', '__')
        checkout.mkdir()
        adopt.git(checkout, 'init', '--quiet')
        for name, content in files.items():
            target = checkout / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content if isinstance(content, bytes) else content.encode())
        if symlink:
            (checkout / symlink).symlink_to('../outside')
        adopt.git(checkout, 'add', '--force', '--all')
        tree = adopt.git(checkout, 'write-tree').decode().strip()
        # Synthetic fixture objects only: no git commit, hooks, or working branch edits.
        pin = adopt.git(checkout, 'commit-tree', tree, data=b'Fixture\n').decode().strip()
        adopt.git(checkout, 'update-ref', 'HEAD', pin)
        mode = '--cone' if cone else '--no-cone'
        patterns = b'' if cone else b'**/SKILL.md\n**/LICENSE*\n'
        adopt.git(checkout, 'sparse-checkout', 'set', mode, '--stdin', data=patterns)
        return pin

    def candidate(self, name='demo', folder='pack/demo', source='owner/repo', pin=None, evidence='folder',
                  blob_id=None, domains=None):
        row = dict(source=source, path=folder + '/SKILL.md' if folder else 'SKILL.md', skill_name=name,
                   verdict='candidate', licence='MIT', licence_evidence=evidence, functions='testing;coding')
        if blob_id is not None:
            row['blob_id'] = blob_id
        if domains is not None:
            row['domains'] = domains
        self.candidates.append(row)
        self.census.append({key: row[key] for key in ('source', 'path')} | {'pin': pin})
        return row

    def fixture(self, *, extra=None, symlink=None, evidence='folder', cone=False):
        files = {'pack/demo/SKILL.md': MD.format(name='demo'), 'pack/demo/LICENSE': LICENCE}
        files.update(extra or {})
        pin = self.source(files, symlink=symlink, cone=cone)
        return self.candidate(pin=pin, evidence=evidence)

    def reader(self, endpoint):
        self.reader_calls.append(endpoint)
        answers = {'repos/upstream/original': {'default_branch': 'main'},
                   'repos/upstream/original/commits/main': {'sha': 'b' * 40},
                   'repos/upstream/original/license?ref=' + 'b' * 40:
                   {'encoding': 'base64', 'content': base64.b64encode(LICENCE.encode()).decode()}}
        return answers[endpoint]

    def invoke(self, *, apply=True, gate=passing_gate, hiss_gate=passing_gate, reader=None,
               report=None, runner=None, include_grouped=False, cache=None, sources=None, embed_model=EMBED_MODEL):
        """Write fixture tables and invoke adoption with controlled readers and gates."""
        cand_fields = list(CANDIDATE_FIELDS)
        for key in ('blob_id', 'domains'):
            if any(key in c for c in self.candidates) and key not in cand_fields:
                cand_fields.append(key)
        tsv(self.base / 'candidates.tsv', cand_fields, self.candidates)
        tsv(self.base / 'census.tsv', ['source', 'path', 'pin'], self.census)
        if include_grouped:
            compared = [adopt.candidate_id(row) for row in self.candidates if row['verdict'] == 'candidate']
            endpoints = overlap.OverlapEndpoints(EMBED_PROVIDER, EMBED_PROVIDER, overlap.candidates_sha256(compared))
            overlap._write_overlap_generation(self.base / 'groups.tsv', self.groups, [], endpoints)
        else:
            group_fields = ['group_id', 'members'] if any('group_id' in g for g in self.groups) else ['members']
            tsv(self.base / 'groups.tsv', group_fields, self.groups)
        return adopt.run(self.base / 'candidates.tsv', self.base / 'groups.tsv', self.base / 'census.tsv',
                         self.checkouts, self.root, apply=apply,
                         reader=self.reader if reader is None else reader, gate=gate,
                         hiss_gate=hiss_gate, report=report, runner=runner,
                         include_grouped=include_grouped, cache=cache, sources=sources,
                         embed_model=embed_model, base_url=EMBED_PROVIDER)

    def embedding_cache(self, vectors):
        """Write fixture embeddings using overlap's item preprocessing and cache format."""
        items = []
        by_text = {}
        for row in self.candidates:
            if row['blob_id'] not in vectors:
                continue
            path = self.checkouts / row['source'].replace('/', '__') / row['path']
            with path.open(encoding='utf-8') as handle:
                item = overlap.item_from_skill(adopt.candidate_id(row), row['blob_id'], row['skill_name'],
                                               handle.read(overlap.MAX_SKILL_CHARS))
            items.append(item)
            embed_text = overlap.make_embed_text(item)
            vector = vectors[item.blob_id]
            if embed_text in by_text and by_text[embed_text] != vector:
                raise ValueError(f'conflicting vectors for identical embed text: {embed_text}')
            by_text[embed_text] = vector
        path = self.base / 'cache.json'
        overlap.get_embeddings(items, lambda texts: [by_text[text] for text in texts], path,
                               model=EMBED_MODEL, provider=EMBED_PROVIDER)
        return path

    def test_folder_licence_origin_reuse_and_checker(self):
        """Verify the copied licence and the generated REUSE entry."""
        self.fixture(extra={'pack/demo/scripts/helper.py': 'print("example")\n'})
        checkout = self.checkouts / 'owner__repo'
        self.assertFalse((checkout / 'pack/demo/scripts/helper.py').exists())
        rows, totals = self.invoke()
        self.assertEqual(rows[0]['verdict'], 'adopted', rows)
        skill = self.root / 'skills/demo'
        self.assertEqual((skill / 'LICENSE').read_text(), LICENCE)
        self.assertEqual((skill / 'scripts/helper.py').read_text(), 'print("example")\n')
        self.assertTrue((checkout / 'pack/demo/scripts/helper.py').is_file())
        origin = check_skills.fields((skill / 'ORIGIN.md').read_text())
        self.assertEqual(origin['commit'], self.census[0]['pin'])
        self.assertEqual(origin['path'], 'pack/demo')
        self.assertEqual(origin['upstream'], '<https://github.com/owner/repo>')
        annotation = tomllib.loads((self.root / 'REUSE.toml').read_text())['annotations'][0]
        self.assertEqual(annotation['path'], ['skills/demo/**'])
        self.assertEqual(annotation['SPDX-FileCopyrightText'], '2025 owner and contributors')
        self.assertEqual(annotation['SPDX-License-Identifier'], 'MIT')
        self.assertEqual(check_skills.check(self.root), 0)
        self.assertIn('function testing: adopted=1', totals)
        self.assertFalse((self.root / 'adopt-report.tsv').exists())

    def test_unmatched_evidence_never_selects_a_template(self):
        """Only the candidate's approved identifier may select a local file or a download."""
        row = self.fixture()
        with patch.object(adopt, '_stage_licence_template', side_effect=ValueError('unexpected')) as stage:
            for name in ('unknown', 'Apache-2.0', ' --option', '../other', 'mit'):
                with self.subTest(name=name), self.assertRaises(adopt.Refused):
                    row['licence_evidence'] = 'spdx:' + name
                    adopt.licence_text(row, self.checkouts, '', self.root, None)
            stage.assert_not_called()

    def test_attribution_author_becomes_the_holder(self):
        """REUSE.toml names the author of a CC BY skill, not the owner of its repository."""
        source = 'sickn33/agentic-awesome-skills'
        shutil.copyfile(REPO / 'LICENSES/CC-BY-4.0.txt', self.root / 'LICENSES/CC-BY-4.0.txt')
        text = MD.format(name='demo').replace('---\n\n', 'author: Ada\nlicense: CC-BY-4.0\n---\n\n', 1)
        text = text.replace('author: Ada', 'source_type: self\nauthor: Ada')
        pin = self.source({'pack/demo/SKILL.md': text, 'LICENSE': LICENCE}, source=source)
        path = 'pack/demo/SKILL.md'
        item = candidates.CensusRow(source, pin, path, 'demo', 'b', 'n', 'MIT', '', '', '')
        match = candidates.ClassifiedRow('b', source, path, 'demo', 'coding', 'core', '', 'ok')
        for aggregators in (set(), {source}):
            selected = candidates.decide_row(item, match, self.checkouts, aggregators, candidates.UpstreamTracer(None))
            self.assertEqual((selected.verdict, selected.licence_evidence), ('candidate', 'spdx:CC-BY-4.0'))
        self.candidate(source=source, pin=pin, evidence=selected.licence_evidence)['licence'] = selected.licence.lower()
        rows, _ = self.invoke()
        self.assertEqual(rows[0]['verdict'], 'adopted', rows)
        annotation = tomllib.loads((self.root / 'REUSE.toml').read_text(encoding='utf-8'))['annotations'][0]
        self.assertEqual(annotation['SPDX-FileCopyrightText'], ['2025 Ada', '2026 Antigravity User'])
        self.assertEqual(annotation['SPDX-License-Identifier'], 'CC-BY-4.0 AND MIT')
        self.assertIn('Permission is hereby granted', (self.root / 'skills/demo/ORIGIN.md').read_text(encoding='utf-8'))

    def test_collision_rewrites_frontmatter_and_records_rename(self):
        self.fixture()
        (self.root / 'skills/demo').mkdir(parents=True)
        rows, _ = self.invoke()
        self.assertEqual(rows[0]['directory'], 'skills/demo-owner')
        skill = self.root / 'skills/demo-owner'
        self.assertIn('name: demo-owner\n', (skill / 'SKILL.md').read_text())
        self.assertIn('name changed from demo to demo-owner', (skill / 'ORIGIN.md').read_text())
        self.assertEqual(check_skills.skill_problems(skill), [])

    def test_adoption_inputs_require_matching_overlap_generation(self):
        """Consume verified group rows and refuse adoption after either file changes."""
        candidates = self.base / 'candidates.tsv'
        census_path = self.base / 'census.tsv'
        groups = self.base / 'groups.tsv'
        tsv(candidates, CANDIDATE_FIELDS, [])
        tsv(census_path, ['source', 'path', 'pin'], [])
        overlap._write_overlap_generation(groups, [], [], overlap.OverlapEndpoints('', '', overlap.candidates_sha256([])))
        self.assertEqual(adopt.inputs(candidates, groups, census_path)[4], [])
        pairs = overlap._current_pairs_path(groups)
        pairs.write_bytes(pairs.read_bytes() + b'\n')
        with self.assertRaisesRegex(ValueError, r'python3 tools/overlap\.py run'):
            adopt.inputs(candidates, groups, census_path)

    def test_adoption_refuses_candidates_overlap_did_not_compare(self):
        """A reduced overlap run must not let the other candidates pass as free of overlap."""
        paths = [self.base / name for name in ('candidates.tsv', 'groups.tsv', 'census.tsv')]
        rows = [dict.fromkeys(CANDIDATE_FIELDS, '') | {'source': 'one/repo', 'path': f'{name}/SKILL.md',
                                                       'verdict': 'candidate'} for name in 'ab']
        ids = [adopt.candidate_id(row) for row in rows]
        tsv(paths[0], CANDIDATE_FIELDS, rows)
        tsv(paths[2], ['source', 'path', 'pin'], [])
        for compared, accepted in ((ids[:1], False), ([*ids, 'x/y:c'], False), (ids[::-1], True)):
            record = overlap.OverlapEndpoints(candidates_sha256=overlap.candidates_sha256(compared))
            overlap._write_overlap_generation(paths[1], [], [], record)
            with self.subTest(compared=compared):
                if accepted:
                    self.assertEqual(len(adopt.inputs(*paths)[0]), 2)
                else:
                    with self.assertRaisesRegex(ValueError, 'different set of candidates; rerun overlap'):
                        adopt.inputs(*paths)

    def test_grouped_candidate_is_skipped(self):
        row = self.fixture()
        self.groups = [{'members': f'skills/existing,{adopt.candidate_id(row)}'}]
        rows, _ = self.invoke()
        self.assertEqual(rows[0]['verdict'], 'skipped-grouped')
        self.assertFalse((self.root / 'skills').exists())
        self.assertEqual(self.reader_calls, [])

    def test_runtime_install_refused_before_markdown(self):
        self.fixture(extra={'pack/demo/SKILL.md': MD.format(name='demo') + '\npip install unsafe\n'})
        calls = []
        rows, _ = self.invoke(gate=lambda *args: calls.append(args))
        self.assertEqual(rows[0]['verdict'], 'refused')
        self.assertIn('installs or fetches code', rows[0]['reason'])
        self.assertEqual(calls, [])
        self.assertFalse((self.root / 'skills').exists())

    def test_symlink_refused(self):
        self.fixture(symlink='pack/demo/link')
        rows, _ = self.invoke()
        self.assertEqual(rows[0]['verdict'], 'refused')
        self.assertIn('symlink:', rows[0]['reason'])

    def test_missing_licence_refused(self):
        pin = self.source({'pack/demo/SKILL.md': MD.format(name='demo')})
        self.candidate(pin=pin)
        rows, _ = self.invoke()
        self.assertEqual(rows[0]['reason'], 'licence-text-missing')

    def test_dry_run_writes_nothing_and_matches_apply(self):
        self.fixture(extra={'pack/demo/data.txt': 'payload'})
        before_root, before_checkouts = snapshot(self.root), snapshot(self.checkouts)
        dry = self.invoke(apply=False)
        self.assertEqual(snapshot(self.root), before_root)
        self.assertEqual(snapshot(self.checkouts), before_checkouts)
        self.assertEqual(dry, self.invoke())

    def test_default_cli_is_dry_run(self):
        """Run the CLI with the test interpreter and verify dry-run leaves files alone."""
        self.fixture()
        self.invoke(apply=False)
        argv = [str(REPO / 'tools/adopt_skills.py'), '--candidates', str(self.base / 'candidates.tsv'),
                '--groups', str(self.base / 'groups.tsv'), '--census', str(self.base / 'census.tsv'),
                '--checkouts', str(self.checkouts), '--root', str(self.root)]
        before = snapshot(self.root)
        # The absent markdown gate refuses this fixture, but still produces a report without writes.
        output = adopt.command([sys.executable, '-B', *argv]).decode()
        self.assertIn('candidate\tverdict\tdirectory\treason', output)
        self.assertEqual(snapshot(self.root), before)

    def test_dry_run_fetches_missing_blob_and_adopts(self):
        self.fixture(extra={'pack/demo/payload.txt': 'not initially checked out'})
        checkout = self.checkouts / 'owner__repo'
        remote = self.base / 'remote.git'
        adopt.command(['git', 'clone', '--bare', str(checkout), str(remote)])
        adopt.git(checkout, 'config', 'remote.origin.url', str(remote))
        adopt.git(checkout, 'config', 'remote.origin.promisor', 'true')
        adopt.git(checkout, 'config', 'remote.origin.partialclonefilter', 'blob:none')
        oid = adopt.git(checkout, 'rev-parse', 'HEAD:pack/demo/payload.txt').decode().strip()
        (checkout / '.git/objects' / oid[:2] / oid[2:]).unlink()
        before_patterns = adopt.git(checkout, 'sparse-checkout', 'list').decode()
        rows, _ = self.invoke(apply=False)
        self.assertEqual(rows[0]['verdict'], 'adopted', rows)
        self.assertFalse((self.root / 'skills').exists())
        self.assertEqual(adopt.git(checkout, 'sparse-checkout', 'list').decode(), before_patterns)
        rows, _ = self.invoke(apply=True)
        self.assertEqual(rows[0]['verdict'], 'adopted', rows)
        self.assertEqual((self.root / 'skills/demo/payload.txt').read_text(), 'not initially checked out')

    def test_blob_missing_from_remote_refuses(self):
        self.fixture(extra={'pack/demo/payload.txt': 'not initially checked out'})
        checkout = self.checkouts / 'owner__repo'
        remote = self.base / 'remote.git'
        adopt.command(['git', 'clone', '--bare', str(checkout), str(remote)])
        adopt.git(checkout, 'config', 'remote.origin.url', str(remote))
        adopt.git(checkout, 'config', 'remote.origin.promisor', 'true')
        adopt.git(checkout, 'config', 'remote.origin.partialclonefilter', 'blob:none')
        oid = adopt.git(checkout, 'rev-parse', 'HEAD:pack/demo/payload.txt').decode().strip()
        (checkout / '.git/objects' / oid[:2] / oid[2:]).unlink()
        (remote / 'objects' / oid[:2] / oid[2:]).unlink()
        rows, _ = self.invoke(apply=False)
        self.assertEqual(rows[0]['verdict'], 'refused', rows)
        self.assertIn('missing-git-object: payload.txt', rows[0]['reason'])
        self.assertIn('(fetch failed:', rows[0]['reason'])
        self.assertFalse((self.root / 'skills').exists())

    def test_markdown_refusal_lists_rules_and_file(self):
        """Report the specific rule and file rejected by the real gate."""
        heading_md = '---\nname: demo\ndescription: Use when testing.\n---\n\n**Heading**\n\nSome body text.\n'
        self.fixture(extra={'pack/demo/SKILL.md': heading_md})
        self.copy_markdownlint()
        rows, _ = self.invoke(gate=adopt.markdown_gate)
        self.assertEqual(rows[0]['verdict'], 'refused', rows)
        self.assertIn('MD036', rows[0]['reason'])
        self.assertEqual(rows[0]['reason'], 'markdown: MD036 in SKILL.md')
        self.assertFalse((self.root / 'skills').exists())

    def test_code_fence_rewrite_to_text_and_origin_changes(self):
        """Record bare fence repairs and preserve existing languages."""
        fence_md = (
            '---\nname: demo\ndescription: Use when testing fences.\n---\n\n'
            '# Fences\n\n'
            '```\n'
            'plain text block\n'
            '```\n\n'
            '```python\n'
            'x = 42\n'
            '```\n'
        )
        tilde_md = '# Tildes\n\n~~~\ntilde block\n~~~\n'
        self.fixture(extra={'pack/demo/SKILL.md': fence_md, 'pack/demo/notes.md': tilde_md})
        self.copy_markdownlint()
        rows, _ = self.invoke(gate=adopt.markdown_gate)
        self.assertEqual(rows[0]['verdict'], 'adopted', rows)
        skill = self.root / 'skills/demo'
        staged_md = (skill / 'SKILL.md').read_text(encoding='utf-8')
        staged_notes = (skill / 'notes.md').read_text(encoding='utf-8')
        # bare fence becomes text and the skill passes
        self.assertIn('```text\nplain text block\n```\n', staged_md)
        self.assertIn('~~~text\ntilde block\n~~~\n', staged_notes)
        # a fence with python stays
        self.assertIn('```python\nx = 42\n```\n', staged_md)
        # a closing fence stays bare
        self.assertNotIn('```text\n\n', staged_md)
        self.assertNotIn('~~~text\n\n', staged_notes)
        # changes line present only when a fence changed
        origin = (skill / 'ORIGIN.md').read_text(encoding='utf-8')
        self.assertIn('code fences without a language marked text', origin)
        self.assertEqual(check_skills.check(self.root), 0)

    def test_code_fence_unchanged_has_no_fences_change_in_origin(self):
        """Omit the repair note when all fences already have a language."""
        no_bare_md = (
            '---\nname: demo\ndescription: Use when testing.\n---\n\n'
            '# Fences\n\n'
            '```python\n'
            'x = 1\n'
            '```\n'
        )
        self.fixture(extra={'pack/demo/SKILL.md': no_bare_md})
        self.copy_markdownlint()
        rows, _ = self.invoke(gate=adopt.markdown_gate)
        self.assertEqual(rows[0]['verdict'], 'adopted', rows)
        skill = self.root / 'skills/demo'
        origin = (skill / 'ORIGIN.md').read_text(encoding='utf-8')
        self.assertNotIn('code fences without a language marked text', origin)

    def test_root_licence_for_repository_and_frontmatter(self):
        """Publish the selected root filename for every repository-backed evidence type."""
        kinds = {"repo": "repository", "self": "repository:self", "front": "frontmatter"}
        files = {f"pack/{name}/SKILL.md": MD.format(name=name) for name in kinds}
        pin = self.source(files | {"LICENSE.md": LICENCE})
        for name, evidence in kinds.items():
            self.candidate(name=name, folder=f"pack/{name}", pin=pin, evidence=evidence)
        rows, _ = self.invoke()
        self.assertEqual([row["verdict"] for row in rows], ["adopted"] * len(kinds), rows)
        for name in kinds:
            with self.subTest(name=name):
                skill = self.root / "skills" / name
                self.assertTrue((skill / "LICENSE.md").is_file(), "selected licence basename LICENSE.md missing")
                self.assertEqual((skill / "LICENSE.md").read_text(encoding="utf-8"), LICENCE)
                self.assertFalse((skill / "LICENSE").exists())
        self.assertEqual(check_skills.check(self.root), 0)

    def test_repository_licence_shadowed_by_folder_refused(self):
        """Require the file discovered by the checker to be the selected licence."""
        self.fixture(extra={"LICENSE.md": LICENCE}, evidence="repository")
        rows, _ = self.invoke()
        self.assertEqual(rows[0]["verdict"], "refused")
        self.assertEqual(rows[0]["reason"], "licence-text-shadowed: LICENSE.md by LICENSE")

    def test_repository_licence_keeps_identical_and_writes_missing_file(self):
        """Adopt matching and missing destinations and refuse conflicting bytes."""
        names = ('identical', 'missing', 'different')
        files = {f'pack/{name}/SKILL.md': MD.format(name=name) for name in names}
        pin = self.source(files | {
            'LICENSE': LICENCE,
            'pack/identical/LICENSE': LICENCE,
            'pack/different/LICENSE': 'Different terms.\n',
        })
        for name in names:
            self.candidate(name=name, folder=f'pack/{name}', pin=pin, evidence='repository:self')
        rows, _ = self.invoke()
        self.assertEqual([row['verdict'] for row in rows], ['adopted', 'adopted', 'refused'], rows)
        self.assertEqual(rows[2]['reason'], 'licence-text-conflict: LICENSE')
        for name in names[:2]:
            self.assertEqual((self.root / 'skills' / name / 'LICENSE').read_bytes(), LICENCE.encode())
        self.assertFalse((self.root / 'skills/different').exists())

    def test_staged_licence_conflict_preserves_file_and_symlink_target(self):
        """Refuse replacements while preserving staged bytes and symlink targets."""
        for is_link in (False, True):
            with self.subTest(is_link=is_link):
                skill = self.base / f'staged-skill-{is_link}'
                skill.mkdir()
                destination = skill / 'LICENSE'
                target = self.base / 'target'
                original = target if is_link else destination
                original.write_bytes(b'Different terms.\n')
                if is_link:
                    destination.symlink_to(target)
                with (patch.object(adopt, '_selected_licence_text', return_value=('LICENSE', LICENCE.encode(), '')),
                      self.assertRaisesRegex(adopt.Refused, r'^licence-text-conflict: LICENSE$')):
                    adopt.licence_text({'licence_evidence': 'repository:self'}, None, None, skill, None)
                self.assertEqual(original.read_bytes(), b'Different terms.\n')
                self.assertEqual(destination.is_symlink(), is_link)

    def test_upstream_api_is_pinned_and_recorded(self):
        self.fixture(evidence='upstream:upstream/original')
        rows, _ = self.invoke()
        self.assertEqual(rows[0]['verdict'], 'adopted', rows)
        origin = (self.root / 'skills/demo/ORIGIN.md').read_text()
        self.assertIn('<https://github.com/upstream/original> at commit ' + 'b' * 40, origin)
        self.assertIn('commit: ' + self.census[0]['pin'], origin)
        self.assertEqual(self.reader_calls[-1], 'repos/upstream/original/license?ref=' + 'b' * 40)

    def test_upstream_api_failure_refused(self):
        self.fixture(evidence='upstream:missing/repo')
        rows, _ = self.invoke()
        self.assertEqual(rows[0]['reason'], 'licence-text-missing')

    def test_census_order_collision_and_credit_deduplication(self):
        files = {f'pack/{name}/{file}': text for name in ('first', 'second')
                 for file, text in [('SKILL.md', MD.format(name='DEMO_name')), ('LICENSE', LICENCE)]}
        pin = self.source(files)
        self.candidate(name='DEMO_name', folder='pack/first', pin=pin)
        self.candidate(name='DEMO_name', folder='pack/second', pin=pin)
        self.candidates.reverse()
        rows, _ = self.invoke()
        self.assertEqual([r['directory'] for r in rows], ['skills/demo-name', 'skills/demo-name-owner'])
        self.assertIn('pack/first', rows[0]['candidate'])
        credits_text = (self.root / 'CREDITS.md').read_text()
        self.assertEqual(credits_text.count('https://github.com/owner/repo'), 1)
        self.assertIn('`demo-name`, `demo-name-owner`', credits_text)
        self.assertEqual(check_skills.check(self.root), 0)

    def test_second_collision_refused_without_overwrite(self):
        self.fixture()
        for name in ('demo', 'demo-owner'):
            (self.root / 'skills' / name).mkdir(parents=True)
        rows, _ = self.invoke()
        self.assertEqual(rows[0]['reason'], 'name-collision')

    def test_pin_mismatch_and_path_escape_refused(self):
        self.fixture()
        self.census[0]['pin'] = 'a' * 40
        rows, _ = self.invoke()
        self.assertEqual(rows[0]['reason'], 'checkout-pin-mismatch')
        self.candidates[0]['path'] = self.census[0]['path'] = '../SKILL.md'
        rows, _ = self.invoke()
        self.assertEqual(rows[0]['reason'], 'path-outside-folder')

    def test_file_limit_boundary(self):
        self.fixture(extra={f'pack/demo/files/{n}.txt': 'x' for n in range(adopt.MAX_FILES - 2)})
        rows, _ = self.invoke(apply=False)
        self.assertEqual(rows[0]['verdict'], 'adopted', rows)
        with patch.object(adopt, 'MAX_FILES', 199):
            rows, _ = self.invoke()
        self.assertIn('file-limit', rows[0]['reason'])

    def test_size_limit_boundary(self):
        remaining = adopt.MAX_BYTES - len(MD.format(name='demo').encode()) - len(LICENCE.encode())
        self.fixture(extra={'pack/demo/payload': b'x' * remaining})
        rows, _ = self.invoke(apply=False)
        self.assertEqual(rows[0]['verdict'], 'adopted', rows)
        with patch.object(adopt, 'MAX_BYTES', adopt.MAX_BYTES - 1):
            rows, _ = self.invoke()
        self.assertIn('size-limit', rows[0]['reason'])

    def test_gate_failure_refuses_one_skill_and_continues(self):
        pin = self.source({f'pack/{name}/{file}': text for name in ('bad', 'good')
                           for file, text in [('SKILL.md', MD.format(name=name)), ('LICENSE', LICENCE)]})
        for name in ('bad', 'good'):
            self.candidate(name=name, folder='pack/' + name, pin=pin)
        def gate(root, staging, skill):
            if skill.name == 'bad':
                raise adopt.Refused('markdown')
        rows, _ = self.invoke(gate=gate)
        self.assertEqual([r['verdict'] for r in rows], ['refused', 'adopted'])
        self.assertEqual(rows[0]['reason'], 'markdown')
        self.assertFalse((self.root / 'skills/bad').exists())
        self.assertEqual(check_skills.check(self.root), 0)

    def test_cone_checkout_expands(self):
        self.fixture(extra={'pack/demo/data.txt': 'payload'}, cone=True)
        rows, _ = self.invoke()
        self.assertEqual(rows[0]['verdict'], 'adopted', rows)

    def test_real_repository_markdown_gate(self):
        """Accept clean supporting Markdown through the repository gate."""
        self.fixture(extra={'pack/demo/notes.md': '# Notes\n\nValid supporting documentation.\n'})
        self.copy_markdownlint()
        rows, _ = self.invoke(gate=adopt.markdown_gate)
        self.assertEqual(rows[0]['verdict'], 'adopted', rows)
        self.assertEqual(check_skills.check(self.root), 0)

    def test_real_gate_checks_supporting_markdown_even_when_ignored(self):
        """Keep ignored files in the staged Markdown inventory."""
        self.fixture(extra={'pack/demo/notes.md': '#Malformed\n', 'pack/demo/.gitignore': 'notes.md\n'})
        self.copy_markdownlint()
        rows, _ = self.invoke(gate=adopt.markdown_gate)
        self.assertEqual(rows[0]['reason'], 'markdown: MD018 in notes.md', rows)
        self.assertFalse((self.root / 'skills').exists())

    def test_source_read_error_refuses_only_that_candidate(self):
        pin = self.source({f'pack/{name}/{file}': text for name in ('broken', 'good')
                           for file, text in [('SKILL.md', MD.format(name=name)), ('LICENSE', LICENCE)]})
        self.candidate(name='broken', folder='pack/broken', pin=pin, evidence='upstream:broken/repo')
        self.candidate(name='good', folder='pack/good', pin=pin, evidence='folder')

        def reader(endpoint):
            if 'broken/repo' in endpoint:
                raise census.SourceReadError('rate limit exceeded')
            return self.reader(endpoint)

        rows, _ = self.invoke(reader=reader)
        self.assertEqual([r['verdict'] for r in rows], ['refused', 'adopted'])
        self.assertEqual(rows[0]['reason'], 'licence-text-missing: rate limit exceeded')
        self.assertTrue((self.root / 'skills/good').is_dir())
        self.assertFalse((self.root / 'skills/broken').exists())
        self.assertEqual(check_skills.check(self.root), 0)

    def test_hiss_gate_refuses_planted_long_function_and_passes_clean(self):
        if not shutil.which('praetorctl'):
            self.skipTest('praetorctl not on PATH')
        long_func = 'def f():\n' + ''.join(f'    x{i} = {i}\n' for i in range(70))
        pin = self.source({
            'pack/bad/SKILL.md': MD.format(name='bad'),
            'pack/bad/LICENSE': LICENCE,
            'pack/bad/scripts/tool.py': long_func,
            'pack/good/SKILL.md': MD.format(name='good'),
            'pack/good/LICENSE': LICENCE,
            'pack/good/scripts/tool.py': 'def f():\n    pass\n',
        })
        self.candidate(name='bad', folder='pack/bad', pin=pin)
        self.candidate(name='good', folder='pack/good', pin=pin)
        rows, _ = self.invoke(hiss_gate=adopt.hiss_gate)
        self.assertEqual([r['verdict'] for r in rows], ['refused', 'adopted'])
        self.assertEqual(rows[0]['reason'], 'hiss: HISS-04 in scripts/tool.py')
        self.assertFalse((self.root / 'skills/bad').exists())
        self.assertTrue((self.root / 'skills/good').exists())

    def test_missing_licence_text_triggers_download_through_runner(self):
        """Verify the downloaded template in staging and install the verified copy on apply."""
        files = {'pack/demo/SKILL.md': MD.format(name='demo'), 'pack/demo/LICENSE': MIT_ZERO_LICENCE}
        pin = self.source(files)
        row = {
            'source': 'owner/repo', 'path': 'pack/demo/SKILL.md', 'skill_name': 'demo',
            'verdict': 'candidate', 'licence': 'MIT-0', 'licence_evidence': 'folder', 'functions': 'testing',
        }
        self.candidates.append(row)
        self.census.append({'source': 'owner/repo', 'path': 'pack/demo/SKILL.md', 'pin': pin})

        commands = []

        def fake_runner(cmd, *, cwd=None):
            """Check the staged download target and write the licence text there."""
            commands.append((list(cmd), cwd))
            self.assertTrue(cwd.name.startswith('.adopt-publish-'))
            self.assertFalse((self.root / 'skills/demo').exists())
            self.assertFalse((self.root / 'LICENSES/MIT-0.txt').exists())
            out_path = Path(cmd[cmd.index('-o') + 1])
            self.assertEqual(out_path, cwd / 'LICENSES/MIT-0.txt')
            out_path.write_text(MIT_ZERO_LICENCE, encoding='utf-8')
            return b'Downloaded'

        preview, _ = self.invoke(apply=False, runner=fake_runner)
        self.assertEqual(preview[0]['verdict'], 'adopted', preview)
        self.assertFalse((self.root / 'LICENSES/MIT-0.txt').exists())
        rows, _ = self.invoke(apply=True, runner=fake_runner)
        self.assertEqual(rows, preview)
        self.assertEqual(rows[0]['verdict'], 'adopted')
        self.assertEqual(len(commands), 2)
        self.assertTrue(all(cwd != self.root for _, cwd in commands))
        self.assertEqual(commands[1][1].parent, self.root)
        for cmd, stage_cwd in commands:
            self.assertEqual(cmd, ['reuse', 'download', '-o', str(stage_cwd / 'LICENSES/MIT-0.txt'), 'MIT-0'])
            self.assertFalse(stage_cwd.exists())
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith('.adopt-publish')], [])
        self.assertEqual((self.root / 'LICENSES/MIT-0.txt').read_text(encoding='utf-8'), MIT_ZERO_LICENCE)
        self.assertTrue((self.root / 'skills/demo').is_dir())
        self.assertIn('demo\towner/repo\ttesting\t\t', (self.root / 'skills/INDEX.tsv').read_text(encoding='utf-8'))
        self.assertEqual(check_skills.check(self.root), 0)

    def test_bad_licence_templates_refuse_rows_and_continue(self):
        """Reject unavailable or unsupported templates and publish the eligible row."""
        licences = {'unavailable': ('MIT-0', MIT_ZERO_LICENCE), 'unsupported': ('LGPL-NONSENSE', LICENCE),
                    'good': ('MIT', LICENCE)}
        files = {f'pack/{name}/{file}': text for name, (_, body) in licences.items()
                 for file, text in [('SKILL.md', MD.format(name=name)), ('LICENSE', body)]}
        pin = self.source(files)
        for name, (spdx, _) in licences.items():
            self.candidate(name=name, folder=f'pack/{name}', pin=pin)['licence'] = spdx
        downloads = []

        def failing_runner(cmd, *, cwd=None):
            """Record the requested licence and simulate a download failure."""
            downloads.append(cmd[-1])
            raise OSError('network error')

        rows, _ = self.invoke(apply=True, runner=failing_runner)
        self.assertEqual([row['verdict'] for row in rows], ['refused', 'refused', 'adopted'], rows)
        self.assertIn('licence download failed for MIT-0: network error', rows[0]['reason'])
        self.assertIn('licence LGPL-NONSENSE not recognised', rows[1]['reason'])
        self.assertEqual(downloads, ['MIT-0'])
        self.assertEqual(sorted(path.name for path in (self.root / 'skills').iterdir()), ['INDEX.tsv', 'good', 'licence-notices.yaml'])
        self.assertFalse((self.root / 'LICENSES/MIT-0.txt').exists())

    def test_failed_template_download_is_cached_for_one_run_per_spdx(self):
        """Refuse repeated failed IDs with one download and retry on a new run."""
        licences = {'first': ('MIT-0', MIT_ZERO_LICENCE), 'second': ('MIT-0', MIT_ZERO_LICENCE),
                    'other': ('MIT', LICENCE)}
        files = {f'pack/{name}/{file}': text for name, (_, body) in licences.items()
                 for file, text in [('SKILL.md', MD.format(name=name)), ('LICENSE', body)]}
        pin = self.source(files)
        for name, (spdx, _) in licences.items():
            self.candidate(name=name, folder=f'pack/{name}', pin=pin)['licence'] = spdx
        (self.root / 'LICENSES/MIT.txt').unlink()
        downloads = []

        def runner(cmd, *, cwd=None):
            """Record downloads and simulate a timeout for MIT-0 only."""
            downloads.append(cmd[-1])
            if cmd[-1] == 'MIT-0':
                raise subprocess.TimeoutExpired(cmd, adopt.TIMEOUT)
            Path(cmd[cmd.index('-o') + 1]).write_text(LICENCE, encoding='utf-8')

        rows, _ = self.invoke(apply=False, runner=runner)
        self.assertEqual([row['verdict'] for row in rows], ['refused', 'refused', 'adopted'], rows)
        reason = f'licence download failed for MIT-0: timed out after {adopt.TIMEOUT:g} seconds'
        self.assertEqual([row['reason'] for row in rows[:2]], [reason, reason])
        self.assertEqual(downloads, ['MIT-0', 'MIT'])
        self.assertEqual(self.invoke(runner=runner)[0], rows)
        self.assertEqual(downloads, ['MIT-0', 'MIT', 'MIT-0', 'MIT'])

    def test_staged_licence_requires_exact_reviewed_pin(self):
        """Require the staged licence bytes to match the reviewed exception."""
        body = LICENCE + '\nReviewed upstream note.\n'
        self.fixture(extra={'pack/demo/LICENSE': body})
        rows, _ = self.invoke(apply=False)
        self.assertEqual(rows[0]['verdict'], 'refused', rows)
        self.assertIn('LICENSE differs from MIT', rows[0]['reason'])
        (self.root / 'skills').mkdir()
        register = self.root / 'skills/licence-exceptions.yaml'
        for exact in (False, True):
            with self.subTest(exact=exact):
                digest = hashlib.sha256(body.encode()).hexdigest() if exact else '0' * 64
                register.write_text(
                    'exceptions:\n  - rule: skill-licence-text\n    path: skills/demo/LICENSE\n'
                    f'    spdx: MIT\n    sha256: "{digest}"\n    reason: Reviewed upstream note.\n'
                    '    category: A\n    entered: "2000-01-01"\n    expires: "9999-12-31"\n', encoding='utf-8',
                )
                rows, _ = self.invoke(apply=exact)
                self.assertEqual(rows[0]['verdict'], 'adopted' if exact else 'refused', rows)
                if not exact:
                    self.assertIn('hash mismatch', rows[0]['reason'])
        self.assertEqual((self.root / 'skills/demo/LICENSE').read_bytes(), body.encode())
        self.assertEqual(check_skills.check(self.root), 0)

    def test_adoption_keeps_the_discovered_licence_named_by_front_matter(self):
        """Preserve the discovered filename referenced from front matter."""
        markdown = MD.format(name='demo').replace('\n---\n', '\nlicense: See LICENSE.rst\n---\n', 1)
        pin = self.source({'pack/demo/SKILL.md': markdown, 'pack/demo/LICENSE.rst': LICENCE})
        self.candidate(pin=pin)
        rows, _ = self.invoke()
        self.assertEqual(rows[0]['verdict'], 'adopted', rows)
        self.assertEqual((self.root / 'skills/demo/LICENSE.rst').read_text(), LICENCE)
        self.assertEqual(check_skills.check(self.root), 0)

    def test_adoption_registers_new_licence_notices(self):
        """Publish only adopted notices, once each, and disclose them on the report."""
        added = "Copyright 2026 New Holder"
        refused = "Copyright 2026 Refused Holder"
        pin = self.source({
            "pack/demo/SKILL.md": MD.format(name="demo"),
            "pack/demo/LICENSE": f"{added}\n{LICENCE}\n{added}\n",
            "pack/refused/SKILL.md": MD.format(name="refused"),
            "pack/refused/LICENSE": f"{refused}\nModified terms.\n",
        })
        self.candidate(pin=pin)
        self.candidate(name="refused", folder="pack/refused", pin=pin)
        register = self.root / "skills/licence-notices.yaml"
        register.parent.mkdir()
        register.write_text("notices:\n- Copyright Z Existing Holder\n", encoding="utf-8")
        preview, _ = self.invoke(apply=False)
        self.assertEqual(register.read_text(encoding="utf-8"), "notices:\n- Copyright Z Existing Holder\n")
        rows, _ = self.invoke()
        self.assertEqual(rows, preview)
        self.assertEqual([row["verdict"] for row in rows], ["adopted", "refused"])
        self.assertEqual(f"licence notices added: Copyright (c) 2025 Owner; {added}", rows[0]["reason"])
        self.assertIn("LICENSE differs from MIT", rows[1]["reason"])
        self.assertEqual(register.read_text(encoding="utf-8").splitlines(), [
            "notices:", "- Copyright (c) 2025 Owner", f"- {added}", "- Copyright Z Existing Holder",
        ])
        self.assertEqual(check_skills.check(self.root), 0)

    def test_adoption_does_not_propose_wrapped_cc0_terms_as_notices(self):
        """Treat wrapped CC0 terms spanning template lines as part of the body."""
        spdx = 'CC0-1.0'
        template = (REPO / f'LICENSES/{spdx}.txt').read_text(encoding='utf-8')
        body = template.replace(
            'exclusive Copyright and Related Rights (defined below) upon the creator\nand subsequent',
            'exclusive\nCopyright and Related Rights (defined below) upon the creator and subsequent\n',
        )
        self.assertIn('\nCopyright and Related Rights', body)
        (self.root / f'LICENSES/{spdx}.txt').write_text(template, encoding='utf-8')
        self.fixture(extra={'pack/demo/LICENSE': body})['licence'] = spdx
        rows, _ = self.invoke()
        self.assertEqual(rows[0]['verdict'], 'adopted', rows)
        self.assertEqual(rows[0]['reason'], '')
        self.assertFalse((self.root / LICENCE_NOTICES_FILE).exists())

    def test_adoption_reports_and_registers_only_post_gate_notices(self):
        """Publish only notices that survive a gate's licence edit."""
        dropped = 'Copyright The Example Authors.'
        self.fixture(extra={'pack/demo/LICENSE': f'{dropped}\n{LICENCE}'})

        def drop_notice(_root, _staging, skill):
            """Drop the planted notice while preserving the valid MIT text."""
            (skill / 'LICENSE').write_text(LICENCE, encoding='utf-8')

        rows, _ = self.invoke(gate=drop_notice)
        self.assertEqual(rows[0]['verdict'], 'adopted', rows)
        self.assertEqual(rows[0]['reason'], 'licence notices added: Copyright (c) 2025 Owner')
        self.assertEqual(check_skills.read_licence_notices(self.root), {'Copyright (c) 2025 Owner'})
        self.assertEqual((self.root / 'skills/demo/LICENSE').read_text(encoding='utf-8'), LICENCE)

    def test_licence_notice_register_output_symlink_refused(self):
        """Keep an ordinary file unchanged when the notice register points to it."""
        self.fixture()
        target = self.base / "register.yaml"
        target.write_text("notices: []\n", encoding="utf-8")
        register = self.root / "skills/licence-notices.yaml"
        register.parent.mkdir()
        register.symlink_to(target)
        with self.assertRaisesRegex(ValueError, "skills/licence-notices.yaml: output symlink refused"):
            self.invoke()
        self.assertEqual(target.read_text(encoding="utf-8"), "notices: []\n")

    def _register_seed(self, published_size):
        """Build a register that reaches the given byte size after adoption."""
        incoming = "Copyright (c) 2025 Owner"
        notices = [f"Copyright {i:03}" for i in range(500)]
        original = check_skills.licence_notices_yaml(frozenset([incoming, *notices]))
        overhead = len(original.encode())
        width, remainder = divmod(published_size - overhead, len(notices))
        seeded = set()
        for index, notice in enumerate(notices):
            wide, narrow = divmod(width + (index < remainder), len("界".encode()))
            seeded.add(notice + "界" * wide + "x" * narrow)
        self.assertLessEqual(
            max(map(len, seeded)), check_skills.MAX_LICENCE_NOTICE_CHARS,
        )
        rendered = check_skills.licence_notices_yaml(frozenset({incoming, *seeded}))
        self.assertEqual(len(rendered.encode()), published_size)
        return check_skills.licence_notices_yaml(frozenset(seeded))

    def test_adoption_register_serialized_byte_limit(self):
        """Refuse cap plus one before writing and publish exactly at the cap."""
        self.fixture()
        (self.root / adopt.APPLY_LOCK_NAME).touch()
        register = self.root / LICENCE_NOTICES_FILE
        register.parent.mkdir()
        overflow = MAX_LICENCE_BYTES + 1
        register.write_text(self._register_seed(overflow), encoding='utf-8')
        before = snapshot(self.root)
        detail = (
            f'{LICENCE_NOTICES_FILE}: serialized size {overflow} bytes '
            f'exceeds {MAX_LICENCE_BYTES} bytes'
        )
        for apply in (False, True):
            with self.subTest(apply=apply):
                report = self.base / f'overflow-{apply}.tsv'
                with self.assertRaisesRegex(ValueError, detail):
                    self.invoke(apply=apply, report=report)
                self.assertEqual(snapshot(self.root), before)
                self.assertFalse(report.exists())

        report = self.base / 'report.tsv'
        register.write_text(self._register_seed(MAX_LICENCE_BYTES), encoding='utf-8')
        rows, _ = self.invoke(report=report)
        self.assertEqual(rows[0]['verdict'], 'adopted', rows)
        self.assertEqual(register.stat().st_size, MAX_LICENCE_BYTES)
        self.assertIn(
            'Copyright (c) 2025 Owner', check_skills.read_licence_notices(self.root),
        )
        self.assertEqual(report.read_text(encoding='utf-8'), adopt.report_text(rows))

    def test_adoption_refuses_invalid_notice_register(self):
        """Report bad register types and aliases without changing adoption outputs."""
        self.fixture()
        (self.root / adopt.APPLY_LOCK_NAME).touch()
        register = self.root / LICENCE_NOTICES_FILE
        register.parent.mkdir()
        for body, message in (
            ('notices: [42]\n', 'notice 1: expected a string'),
            ('notices: 42\n', 'notices: expected a list'),
            (
                'notices: [&owner Copyright Owner, *owner]\n',
                'invalid YAML: YAML aliases are not allowed',
            ),
        ):
            with self.subTest(message=message):
                register.write_text(body, encoding='utf-8')
                before = snapshot(self.root)
                with self.assertRaisesRegex(
                    ValueError, f'{LICENCE_NOTICES_FILE}: {message}',
                ):
                    self.invoke()
                self.assertEqual(snapshot(self.root), before)

    def test_adoption_reports_staged_notice_type_error(self):
        """Convert a staged validation type failure into the candidate refusal."""
        self.fixture()
        message = 'notice 1: expected a string'
        with patch.object(
            check_skills, 'validate_licence_notices', side_effect=TypeError(message),
        ):
            rows, _ = self.invoke(apply=False)
        self.assertEqual(rows[0]['verdict'], 'refused')
        self.assertEqual(rows[0]['reason'], f'{LICENCE_NOTICES_FILE}: {message}')

    def test_report_output_symlink_refused(self):
        """Keep the target of an explicit report symlink unchanged."""
        self.fixture()
        target = self.base / "victim.tsv"
        target.write_text("keep me\n", encoding="utf-8")
        report = self.base / "report.tsv"
        report.symlink_to(target)
        with self.assertRaisesRegex(ValueError, "report output symlink refused"):
            self.invoke(report=report)
        self.assertEqual(target.read_text(encoding="utf-8"), "keep me\n")

    def test_derived_report_output_symlink_refused(self):
        """Refuse a symlink at the default destination within a report directory."""
        directory = self.base / 'reports'
        directory.mkdir()
        target = directory / 'missing.tsv'
        (directory / 'adopt-report.tsv').symlink_to(target)
        with self.assertRaisesRegex(ValueError, 'report output symlink refused'):
            self.invoke(apply=False, report=directory)
        self.assertFalse(target.exists())

    def test_report_path_cannot_overlap_publication_outputs(self):
        """Keep every output intact when a report would land at or under it."""
        self.fixture()
        register = self.root / LICENCE_NOTICES_FILE
        register.parent.mkdir()
        register.write_text('notices: []\n', encoding='utf-8')
        before = snapshot(self.root)
        for output, suffix in (
            (LICENCE_NOTICES_FILE, ''), ('REUSE.toml', ''), ('CREDITS.md', ''),
            ('skills/INDEX.tsv', ''), ('LICENSES', '/report.tsv'),
            ('skills/demo', '/report.tsv'),
        ):
            with (
                self.subTest(output=output, suffix=suffix),
                tempfile.TemporaryDirectory(dir=self.base) as tmp,
            ):
                root = Path(tmp) / 'root'
                shutil.copytree(self.root, root)
                expected = 'skills' if output == 'skills/demo' else output
                with patch.object(self, 'root', root), self.assertRaisesRegex(
                    ValueError, f'report path overlaps publication output: {expected}$',
                ):
                    self.invoke(report=root / 'LICENSES' / '..' / (output + suffix))
                self.assertEqual(snapshot(root), before)

    def test_report_path_cannot_land_in_publication_trees(self):
        """Refuse derived and explicit destinations before dry-run or apply writes."""
        self.fixture()
        (self.root / 'skills').mkdir()
        before = snapshot(self.root)
        for apply in (False, True):
            for output in ('skills', 'LICENSES'):
                for filename in ('', 'new-report.tsv'):
                    with (
                        self.subTest(apply=apply, output=output, filename=filename),
                        tempfile.TemporaryDirectory(dir=self.base) as tmp,
                    ):
                        root = Path(tmp) / 'root'
                        shutil.copytree(self.root, root)
                        directory = root / output
                        message = f'report path overlaps publication output: {output}$'
                        with patch.object(self, 'root', root), self.assertRaisesRegex(
                            ValueError, message,
                        ):
                            self.invoke(apply=apply, report=directory / filename)
                        self.assertEqual(snapshot(root), before)
                        self.assertFalse((directory / 'adopt-report.tsv').exists())
                        self.assertFalse((directory / 'new-report.tsv').exists())

    def test_cli_report_directory_with_trailing_slash_refused(self):
        """Refuse a directory argument with a trailing slash in both CLI modes."""
        self.invoke(apply=False)
        directory = self.root / 'skills'
        directory.mkdir()
        before = snapshot(self.root)
        argv = [
            '--candidates', str(self.base / 'candidates.tsv'),
            '--groups', str(self.base / 'groups.tsv'),
            '--census', str(self.base / 'census.tsv'),
            '--checkouts', str(self.checkouts), '--root', str(self.root),
            '--report', f'{directory}/',
        ]
        for flags in ([], ['--apply']):
            with (
                self.subTest(flags=flags),
                redirect_stderr(StringIO()) as errors,
                redirect_stdout(StringIO()),
            ):
                self.assertEqual(adopt.main([*argv, *flags]), 1)
                self.assertEqual(
                    errors.getvalue(),
                    'adopt-skills: report path overlaps publication output: skills\n',
                )
                self.assertEqual(snapshot(self.root), before)
                self.assertFalse((directory / 'adopt-report.tsv').exists())

    def test_report_path_allows_unrelated_directory_and_skills_prefix(self):
        """Accept safe destinations derived from directories or a sibling file."""
        self.fixture()
        directory = self.base / 'reports'
        directory.mkdir()
        sibling = self.root / 'skills-report.tsv'
        for report, destination in (
            (directory, directory / 'adopt-report.tsv'),
            (self.base, self.base / 'adopt-report.tsv'),
            (sibling, sibling),
        ):
            with self.subTest(report=report):
                rows, _ = self.invoke(apply=False, report=report)
                self.assertEqual(rows[0]['verdict'], 'adopted', rows)
                self.assertEqual(
                    destination.read_text(encoding='utf-8'), adopt.report_text(rows),
                )

    def test_trailing_separator_requires_report_path_to_be_a_directory(self):
        """Refuse a file before apply and accept existing and missing directories."""
        self.fixture()
        report_file = self.base / 'existing.tsv'
        report_file.write_text('existing report\n', encoding='utf-8')
        before = snapshot(self.root)
        with self.assertRaisesRegex(ValueError, 'report directory is a file:') as ctx:
            self.invoke(report=f'{report_file}/')
        self.assertEqual(str(ctx.exception), f'report directory is a file: {report_file}')
        self.assertEqual(report_file.read_text(encoding='utf-8'), 'existing report\n')
        self.assertEqual(snapshot(self.root), before)

        existing = self.base / 'existing-dir'
        existing.mkdir()
        for directory in (existing, self.base / 'missing-dir'):
            with self.subTest(directory=directory):
                rows, _ = self.invoke(apply=False, report=f'{directory}/')
                self.assertEqual(rows[0]['verdict'], 'adopted', rows)
                self.assertEqual((directory / 'adopt-report.tsv').read_text(encoding='utf-8'), adopt.report_text(rows))

    def test_failed_licence_download_refuses_row_and_keeps_root(self):
        """Refuse the failed candidate and keep the installed root byte-identical."""
        (self.root / 'LICENSES/MIT.txt').write_text(LICENCE, encoding='utf-8')
        self.fixture()
        seeded, _ = self.invoke(apply=True)
        self.assertEqual(seeded[0]['verdict'], 'adopted', seeded)
        before = snapshot(self.root)
        self.candidates, self.census = [], []
        pin = self.source({
            'pack/extra/SKILL.md': MD.format(name='extra'),
            'pack/extra/LICENSE': MIT_ZERO_LICENCE,
        }, source='other/repo')
        self.candidates.append({
            'source': 'other/repo', 'path': 'pack/extra/SKILL.md',
            'skill_name': 'extra', 'verdict': 'candidate', 'licence': 'MIT-0',
            'licence_evidence': 'folder', 'functions': 'testing',
        })
        self.census.append({'source': 'other/repo', 'path': 'pack/extra/SKILL.md', 'pin': pin})

        def failing_runner(cmd, *, cwd=None):
            """Raise a subprocess failure with diagnostic stderr."""
            self.assertIsNotNone(cwd)
            raise subprocess.CalledProcessError(1, cmd, stderr=b'network error')

        rows, _ = self.invoke(apply=True, runner=failing_runner)
        self.assertEqual(rows[0]['verdict'], 'refused', rows)
        self.assertIn('licence download failed for MIT-0', rows[0]['reason'])
        self.assertIn('network error', rows[0]['reason'])
        self.assertEqual(snapshot(self.root), before)

    def test_timed_out_licence_download_leaves_root_unchanged(self):
        """Keep root byte-identical with no staging leftovers and name the deadline on timeout."""
        (self.root / 'LICENSES').mkdir(exist_ok=True)
        (self.root / 'LICENSES/MIT.txt').write_text(LICENCE, encoding='utf-8')
        self.fixture()
        self.invoke(apply=True)
        before = snapshot(self.root)
        self.candidates, self.census = [], []
        pin = self.source({'pack/extra/SKILL.md': MD.format(name='extra'), 'pack/extra/LICENSE': MIT_ZERO_LICENCE},
                          source='other/repo')
        self.candidates.append({
            'source': 'other/repo', 'path': 'pack/extra/SKILL.md',
            'skill_name': 'extra', 'verdict': 'candidate', 'licence': 'MIT-0',
            'licence_evidence': 'folder', 'functions': 'testing',
        })
        self.census.append({'source': 'other/repo', 'path': 'pack/extra/SKILL.md', 'pin': pin})

        def timeout_runner(cmd, *, cwd=None):
            """Simulate a timed-out licence download."""
            self.assertIsNotNone(cwd)
            raise subprocess.TimeoutExpired(cmd, adopt.TIMEOUT)

        rows, _ = self.invoke(apply=True, runner=timeout_runner)
        self.assertEqual(rows[0]['verdict'], 'refused', rows)
        self.assertIn('licence download failed for MIT-0', rows[0]['reason'])
        self.assertIn(f'{adopt.TIMEOUT} seconds', rows[0]['reason'])
        self.assertEqual(snapshot(self.root), before)

    def test_present_licence_skips_download_and_writes_index(self):
        """Skip downloads when LICENSES already holds the text or no licence is missing."""
        (self.root / 'LICENSES').mkdir(exist_ok=True)
        existing_licence = LICENCE
        (self.root / 'LICENSES/MIT.txt').write_text(existing_licence, encoding='utf-8')
        self.fixture()

        def unexpected_runner(cmd, *, cwd=None):
            """Fail if a download is attempted for a licence already present."""
            self.assertIsNotNone(cwd)
            self.fail(f'unexpected download runner call: {cmd}')

        rows, _ = self.invoke(apply=True, runner=unexpected_runner)
        self.assertEqual(rows[0]['verdict'], 'adopted')
        self.assertEqual((self.root / 'LICENSES/MIT.txt').read_text(encoding='utf-8'), existing_licence)
        self.assertIn('demo\towner/repo\ttesting;coding\t\t',
                      (self.root / 'skills/INDEX.tsv').read_text(encoding='utf-8'))
        (self.root / 'skills/INDEX.tsv').unlink()
        adopt.publish(self.root, self.base, [], ('version = 1\n', '# Credits\n'), runner=unexpected_runner)
        self.assertIn('demo\towner/repo\t\t\t', (self.root / 'skills/INDEX.tsv').read_text(encoding='utf-8'))
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith('.adopt-publish')], [])

    def test_default_download_runner_enforces_deadline_and_maps_errors(self):
        """Pass TIMEOUT to the command runner and map non-zero exit or timeout to ValueError."""
        cmd = ['reuse', 'download', '-o', str(self.base / 'MIT-0.txt'), 'MIT-0']
        ok = subprocess.CompletedProcess(cmd, 0, stdout=b'ok', stderr=b'')
        with patch.object(adopt.subprocess, 'run', return_value=ok) as mocked:
            self.assertEqual(adopt.default_download_runner(cmd, cwd=self.root), b'ok')
        self.assertEqual(mocked.call_args.kwargs['timeout'], adopt.TIMEOUT)
        self.assertEqual(mocked.call_args.kwargs['cwd'], self.root)

        bad = subprocess.CompletedProcess(cmd, 1, stdout=b'', stderr=b'bad spdx identifier\n')
        with (patch.object(adopt.subprocess, 'run', return_value=bad),
              self.assertRaisesRegex(ValueError, r'licence download failed for MIT-0: bad spdx identifier')):
            adopt.default_download_runner(cmd, cwd=self.root)

        expired = subprocess.TimeoutExpired(cmd, adopt.TIMEOUT)
        timed_out = rf'licence download failed for MIT-0: timed out after {adopt.TIMEOUT} seconds'
        with (patch.object(adopt.subprocess, 'run', side_effect=expired),
              self.assertRaisesRegex(ValueError, timed_out)):
            adopt.default_download_runner(cmd, cwd=self.root)

    def test_silent_missing_licence_file_raises_and_leaves_root_unchanged(self):
        """Refuse a missing template and leave the root unchanged."""
        (self.root / 'LICENSES').mkdir(exist_ok=True)
        (self.root / 'LICENSES/MIT.txt').write_text(LICENCE, encoding='utf-8')
        self.fixture()
        self.invoke(apply=True)
        before = snapshot(self.root)

        self.candidates, self.census = [], []
        pin = self.source({'pack/extra/SKILL.md': MD.format(name='extra'), 'pack/extra/LICENSE': MIT_ZERO_LICENCE},
                          source='other/repo')
        self.candidates.append({
            'source': 'other/repo', 'path': 'pack/extra/SKILL.md',
            'skill_name': 'extra', 'verdict': 'candidate', 'licence': 'MIT-0',
            'licence_evidence': 'folder', 'functions': 'testing',
        })
        self.census.append({'source': 'other/repo', 'path': 'pack/extra/SKILL.md', 'pin': pin})

        def silent_noop_runner(_cmd, *, cwd=None):
            """Return without creating the requested output file."""
            self.assertTrue(cwd.is_dir())
            return b'ok'

        rows, _ = self.invoke(apply=True, runner=silent_noop_runner)
        self.assertEqual(rows[0]['verdict'], 'refused', rows)
        self.assertRegex(rows[0]['reason'], r'licence download failed for MIT-0: MIT-0\.txt not written')
        self.assertEqual(snapshot(self.root), before)

        direct_root = self.base / 'direct-root'
        direct_root.mkdir()
        direct_before = snapshot(direct_root)
        reuse_doc = (
            'version = 1\n\n[[annotations]]\npath = ["skills/x/**"]\n'
            'SPDX-FileCopyrightText = "2025 x"\nSPDX-License-Identifier = "MIT-0"\n'
        )
        with self.assertRaisesRegex(ValueError, r'licence download failed for MIT-0: MIT-0\.txt not written'):
            adopt.sync_licences(direct_root, reuse_doc, runner=silent_noop_runner)
        self.assertEqual(snapshot(direct_root), direct_before)

    def _two_mit0_candidates(self, *, with_notices=False):
        """Populate two MIT-0 candidates and return a deterministic download runner and call log."""
        second_licence = MIT_ZERO_LICENCE
        if with_notices:
            second_licence += '\nCopyright 2026 Second Holder\n'
        pin = self.source({
            'pack/first/SKILL.md': MD.format(name='first'), 'pack/first/LICENSE': MIT_ZERO_LICENCE,
            'pack/second/SKILL.md': MD.format(name='second'), 'pack/second/LICENSE': second_licence,
        })
        for name, dom in (('first', 'science'), ('second', 'dev')):
            self.candidates.append({
                'source': 'owner/repo', 'path': f'pack/{name}/SKILL.md',
                'skill_name': name, 'verdict': 'candidate', 'licence': 'MIT-0',
                'licence_evidence': 'folder', 'functions': 'testing', 'domains': dom,
            })
            self.census.append({'source': 'owner/repo', 'path': f'pack/{name}/SKILL.md', 'pin': pin})
        downloads = []

        def fake_runner(cmd, *, cwd=None):
            """Write a deterministic licence file into the staged output target."""
            self.assertIsNotNone(cwd)
            downloads.append(list(cmd))
            Path(cmd[cmd.index('-o') + 1]).write_text(MIT_ZERO_LICENCE, encoding='utf-8')
            return b'ok'

        return fake_runner, downloads

    def _seed_existing_skill(self):
        """Adopt one MIT skill so root starts with populated metadata, LICENSES and INDEX.tsv."""
        (self.root / 'LICENSES').mkdir(exist_ok=True)
        (self.root / 'LICENSES/MIT.txt').write_text(LICENCE, encoding='utf-8')
        pin = self.source({'pack/seed/SKILL.md': MD.format(name='seed'), 'pack/seed/LICENSE': LICENCE},
                          source='seed/repo')
        self.candidate(name='seed', folder='pack/seed', source='seed/repo', pin=pin, domains='core')
        self.invoke(apply=True)
        self.candidates, self.census = [], []

    def test_crash_between_publish_renames_and_next_apply_repairs(self):
        """Roll back root byte-identical on a mid-publish failure and retry both accepted and withdrawn."""
        fake_runner, downloads = self._two_mit0_candidates()
        (self.root / '.adopt-skills.lock').touch()
        before_empty = snapshot(self.root)
        real_replace = os.replace

        def fail_second_skill(src, dst):
            """Fail right after installing the first skill directory."""
            if Path(dst) == self.root / 'skills/second':
                err = OSError('simulated crash between skill renames')
                raise err
            real_replace(src, dst)

        with (patch.object(adopt.os, 'replace', side_effect=fail_second_skill),
              self.assertRaisesRegex(OSError, 'simulated crash between skill renames')):
            self.invoke(apply=True, runner=fake_runner)
        self.assertEqual(snapshot(self.root), before_empty)
        self.assertEqual(len(downloads), 1)

        def refuse_second(_root, _staging, skill):
            """Simulate withdrawing or refusing the second skill on retry."""
            if skill.name == 'second':
                err = adopt.Refused('markdown: withdrawn')
                raise err

        rows_withdrawn, _ = self.invoke(apply=True, runner=fake_runner, gate=refuse_second)
        self.assertEqual([r['verdict'] for r in rows_withdrawn], ['adopted', 'refused'])
        self.assertEqual(len(downloads), 2)
        self.assertEqual(check_skills.check(self.root), 0)
        for rel in ('REUSE.toml', 'CREDITS.md', 'skills/INDEX.tsv'):
            self.assertNotIn('second', (self.root / rel).read_text(encoding='utf-8'))

        rows_accepted, _ = self.invoke(apply=True, runner=fake_runner)
        self.assertEqual([r['verdict'] for r in rows_accepted], ['present', 'adopted'])
        self.assertEqual(len(downloads), 2)
        self.assertEqual(check_skills.check(self.root), 0)
        index_lines = (self.root / 'skills/INDEX.tsv').read_text(encoding='utf-8').splitlines()
        self.assertIn('first\towner/repo\ttesting\tscience\t', index_lines)
        self.assertIn('second\towner/repo\ttesting\tdev\t', index_lines)

    def test_crash_rollback_restores_populated_root_byte_identical(self):
        """Restore pre-existing metadata, index and skills byte-identical when a later batch fails mid-commit."""
        fake_runner, _ = self._two_mit0_candidates()
        self.candidates = [self.candidates[0]]
        self.census = [self.census[0]]
        self.invoke(apply=True, runner=fake_runner)
        before_populated = snapshot(self.root)

        pin_extra = self.source({
            'pack/two/SKILL.md': MD.format(name='two'), 'pack/two/LICENSE': MIT_ZERO_LICENCE,
            'pack/three/SKILL.md': MD.format(name='three'), 'pack/three/LICENSE': MIT_ZERO_LICENCE,
        }, source='other/repo')
        for name in ('two', 'three'):
            self.candidates.append({
                'source': 'other/repo', 'path': f'pack/{name}/SKILL.md',
                'skill_name': name, 'verdict': 'candidate', 'licence': 'MIT-0',
                'licence_evidence': 'folder', 'functions': 'testing', 'domains': 'ops',
            })
            self.census.append({'source': 'other/repo', 'path': f'pack/{name}/SKILL.md', 'pin': pin_extra})

        real_replace = os.replace

        def fail_three(src, dst):
            """Fail on the final rename after overwriting metadata and installing skill two."""
            if Path(dst) == self.root / 'skills/three':
                err = OSError('simulated crash on three')
                raise err
            real_replace(src, dst)

        with (patch.object(adopt.os, 'replace', side_effect=fail_three),
              self.assertRaisesRegex(OSError, 'simulated crash on three')):
            self.invoke(apply=True, runner=fake_runner)
        self.assertEqual(snapshot(self.root), before_populated)

    def test_output_symlink_refuses_index_and_licenses_targets(self):
        """Refuse symlinked skills/INDEX.tsv (in-root, outside, dangling) and LICENSES; publish regular files."""
        self._seed_existing_skill()
        fake_runner, _ = self._two_mit0_candidates()
        self.candidates = [self.candidates[0]]
        self.census = [self.census[0]]
        index_path = self.root / 'skills/INDEX.tsv'
        regular_index = index_path.read_bytes()
        outside_index = self.base / 'outside-index.tsv'
        outside_index.write_bytes(regular_index)
        outside_licenses = self.base / 'outside-licenses'
        outside_licenses.mkdir()

        for link_target in (self.root / 'CREDITS.md', outside_index, self.base / 'dangling-index.tsv'):
            index_path.unlink()
            index_path.symlink_to(link_target)
            before = snapshot(self.root)
            for apply_mode in (False, True):
                with self.assertRaisesRegex(ValueError, r'skills/INDEX\.tsv: output symlink refused'):
                    self.invoke(apply=apply_mode, runner=fake_runner)
                self.assertEqual(snapshot(self.root), before)

        index_path.unlink()
        index_path.write_bytes(regular_index)
        shutil.rmtree(self.root / 'LICENSES')
        for lic_target in (outside_licenses, self.base / 'dangling-licenses'):
            (self.root / 'LICENSES').symlink_to(lic_target)
            before = snapshot(self.root)
            for apply_mode in (False, True):
                with self.assertRaisesRegex(ValueError, r'LICENSES: output symlink refused'):
                    self.invoke(apply=apply_mode, runner=fake_runner)
                self.assertEqual(snapshot(self.root), before)
            (self.root / 'LICENSES').unlink()

        (self.root / 'LICENSES').mkdir(exist_ok=True)
        (self.root / 'LICENSES/MIT.txt').write_text(LICENCE, encoding='utf-8')
        rows, _ = self.invoke(apply=True, runner=fake_runner)
        self.assertEqual(rows[0]['verdict'], 'adopted')
        self.assertFalse(index_path.is_symlink())
        self.assertTrue((self.root / 'LICENSES/MIT-0.txt').is_file())
        self.assertEqual(list(outside_licenses.iterdir()), [])
        self.assertEqual(check_skills.check(self.root), 0)

    def test_rollback_failure_keeps_staging_names_backups_and_runs_other_undos(self):
        """Keep staging, report failed target and backup path, preserve cause, and complete remaining undos."""
        self._seed_existing_skill()
        pre_reuse = (self.root / 'REUSE.toml').read_text(encoding='utf-8')
        pre_credits = (self.root / 'CREDITS.md').read_text(encoding='utf-8')
        pre_index = (self.root / 'skills/INDEX.tsv').read_text(encoding='utf-8')
        fake_runner, _ = self._two_mit0_candidates()
        real_replace = os.replace
        reuse_writes = 0

        def fail_commit_and_reuse_restore(src, dst):
            """Fail on the second skill rename and then fail restoring REUSE.toml during rollback."""
            nonlocal reuse_writes
            dst_path = Path(dst)
            if dst_path == self.root / 'REUSE.toml':
                reuse_writes += 1
                if reuse_writes >= 2:
                    err = OSError('simulated reuse restore failure')
                    raise err
            if dst_path == self.root / 'skills/second':
                err = OSError('simulated commit failure')
                raise err
            real_replace(src, dst)

        with (patch.object(adopt.os, 'replace', side_effect=fail_commit_and_reuse_restore),
              self.assertRaises(RuntimeError) as ctx):
            self.invoke(apply=True, runner=fake_runner)

        self.assertIsInstance(ctx.exception.__cause__, OSError)
        self.assertIn('simulated commit failure', str(ctx.exception.__cause__))
        staged_dirs = [p for p in self.root.iterdir() if p.is_dir() and p.name.startswith('.adopt-publish-')]
        self.assertEqual(len(staged_dirs), 1)
        staging = staged_dirs[0]
        backup_reuse = staging / 'backup/0-REUSE.toml'
        self.assertTrue(backup_reuse.is_file())
        self.assertEqual(backup_reuse.read_text(encoding='utf-8'), pre_reuse)
        self.assertIn('REUSE.toml', str(ctx.exception))
        self.assertIn(str(backup_reuse), str(ctx.exception))
        self.assertFalse((self.root / 'skills/first').exists())
        self.assertTrue((staging / 'skills/first').is_dir())
        self.assertFalse((self.root / 'LICENSES/MIT-0.txt').exists())
        self.assertEqual((self.root / 'CREDITS.md').read_text(encoding='utf-8'), pre_credits)
        self.assertEqual((self.root / 'skills/INDEX.tsv').read_text(encoding='utf-8'), pre_index)

    def test_rollback_without_failure_and_clean_publish_remove_staging(self):
        """Remove staging both when rollback succeeds completely and when publish succeeds."""
        self._seed_existing_skill()
        fake_runner, _ = self._two_mit0_candidates()
        real_replace = os.replace

        def fail_second_only(src, dst):
            """Fail only the second skill rename so rollback succeeds completely."""
            if Path(dst) == self.root / 'skills/second':
                err = OSError('simulated commit failure')
                raise err
            real_replace(src, dst)

        with (patch.object(adopt.os, 'replace', side_effect=fail_second_only),
              self.assertRaises(OSError)):
            self.invoke(apply=True, runner=fake_runner)
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith('.adopt-publish')], [])

        rows, _ = self.invoke(apply=True, runner=fake_runner)
        self.assertEqual([r['verdict'] for r in rows], ['adopted', 'adopted'])
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith('.adopt-publish')], [])

    def _fork_kill_before_replace(self, fake_runner, stop_dest: Path, exit_code: int = 99):
        """Run --apply in a child process that exits via os._exit right before replacing stop_dest."""
        if not hasattr(os, 'fork'):
            self.skipTest('os.fork unavailable')
        real_replace = os.replace
        pid = os.fork()
        if pid == 0:
            def kill_at_dest(src, dst):
                """Exit immediately without running Python cleanup handlers."""
                if Path(dst) == stop_dest:
                    os._exit(exit_code)
                real_replace(src, dst)

            with patch.object(adopt.os, 'replace', side_effect=kill_at_dest):
                self.invoke(apply=True, runner=fake_runner)
            os._exit(0)
        _, status = os.waitpid(pid, 0)
        self.assertTrue(os.WIFEXITED(status) and os.WEXITSTATUS(status) == exit_code)

    def _fork_kill_on_second_skill(self, fake_runner):
        """Run --apply in a child process that exits via os._exit right before installing skills/second."""
        self._fork_kill_before_replace(fake_runner, self.root / 'skills/second', exit_code=99)

    def test_hard_kill_between_publish_renames_measured(self):
        """Reconcile a hard-killed publish on the next --apply so withdrawn skills leave no attribution."""
        self._seed_existing_skill()
        before_seed = snapshot(self.root)
        fake_runner, _ = self._two_mit0_candidates(with_notices=True)
        self._fork_kill_on_second_skill(fake_runner)

        self.assertTrue((self.root / adopt.JOURNAL_NAME).is_file())
        self.assertTrue((self.root / 'LICENSES/MIT-0.txt').is_file())
        self.assertTrue((self.root / 'skills/first').is_dir())
        self.assertIn('skills/second/**', (self.root / 'REUSE.toml').read_text(encoding='utf-8'))
        self.assertIn('Copyright 2026 Second Holder', check_skills.read_licence_notices(self.root))

        root_withdrawn = self.base / 'root-withdrawn'
        root_empty = self.base / 'root-empty'
        shutil.copytree(self.root, root_withdrawn)
        shutil.copytree(self.root, root_empty)

        tsv(self.base / 'cand-one.tsv', [*CANDIDATE_FIELDS, 'domains'], [self.candidates[0]])
        rows_withdraw, _ = adopt.run(self.base / 'cand-one.tsv', self.base / 'groups.tsv',
                                     self.base / 'census.tsv', self.checkouts, root_withdrawn,
                                     apply=True, gate=passing_gate, hiss_gate=passing_gate, runner=fake_runner)
        self.assertEqual([r['verdict'] for r in rows_withdraw], ['adopted'])
        self.assertEqual(check_skills.check(root_withdrawn), 0)
        reuse_text = (root_withdrawn / 'REUSE.toml').read_text(encoding='utf-8')
        credits_text = (root_withdrawn / 'CREDITS.md').read_text(encoding='utf-8')
        self.assertIn('skills/seed/**', reuse_text)
        self.assertIn('skills/first/**', reuse_text)
        self.assertNotIn('second', reuse_text)
        self.assertIn('`seed`', credits_text)
        self.assertIn('`first`', credits_text)
        self.assertNotIn('second', credits_text)
        self.assertNotIn('Copyright 2026 Second Holder', check_skills.read_licence_notices(root_withdrawn))
        self.assertEqual([p.name for p in root_withdrawn.iterdir() if p.name.startswith('.adopt-publish')], [])

        tsv(self.base / 'cand-empty.tsv', CANDIDATE_FIELDS, [])
        adopt.run(self.base / 'cand-empty.tsv', self.base / 'groups.tsv', self.base / 'census.tsv',
                  self.checkouts, root_empty, apply=True, gate=passing_gate, hiss_gate=passing_gate,
                  runner=fake_runner)
        self.assertEqual(snapshot(root_empty), before_seed)

    def test_reconcile_interrupted_mid_recovery_is_idempotent(self):
        """Complete reconciliation cleanly after a hard kill interrupts recovery past a real undo."""
        self._seed_existing_skill()
        fake_runner, _ = self._two_mit0_candidates()
        self._fork_kill_on_second_skill(fake_runner)
        self.assertTrue((self.root / 'skills/first').is_dir())

        real_undo = adopt._undo_journal_entry
        pid = os.fork()
        if pid == 0:
            def kill_after_first_skill_undo(kind, path, other=None, source=None):
                """Exit immediately once recovery removes the installed skills/first directory."""
                real_undo(kind, path, other, source)
                if path == self.root / 'skills/first' and not path.exists():
                    os._exit(98)

            with patch.object(adopt, '_undo_journal_entry', side_effect=kill_after_first_skill_undo):
                self.invoke(apply=True, runner=fake_runner)
            os._exit(0)
        _, status = os.waitpid(pid, 0)
        self.assertTrue(os.WIFEXITED(status) and os.WEXITSTATUS(status) == 98)
        self.assertFalse((self.root / 'skills/first').exists())
        self.assertTrue((self.root / adopt.JOURNAL_NAME).is_file())

        rows, _ = self.invoke(apply=True, runner=fake_runner)
        self.assertEqual([r['verdict'] for r in rows], ['adopted', 'adopted'])
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith('.adopt-publish')], [])
        self.assertEqual(check_skills.check(self.root), 0)

    def test_journal_preview_malformed_outside_root_and_symlink_refused(self):
        """Refuse previews, malformed journals, escaped paths and symlinks without modifying root."""
        self._seed_existing_skill()
        fake_runner, _ = self._two_mit0_candidates()
        preview, _ = self.invoke(apply=False, runner=fake_runner)
        self.assertEqual([r['verdict'] for r in preview], ['adopted', 'adopted'])
        self._fork_kill_on_second_skill(fake_runner)
        journal_file = self.root / adopt.JOURNAL_NAME
        valid_payload = json.loads(journal_file.read_text(encoding='utf-8'))

        before_preview = snapshot(self.root)
        with self.assertRaisesRegex(ValueError, r'\.adopt-publish\.journal\.json.*--apply'):
            self.invoke(apply=False, runner=fake_runner)
        self.assertEqual(snapshot(self.root), before_preview)

        bad_payloads = [
            '{malformed',
            json.dumps({**valid_payload, 'version': 2}),
            json.dumps({**valid_payload, 'staging': '../outside'}),
            json.dumps({**valid_payload, 'moves': [
                {'kind': 'skill', 'source': f"{valid_payload['staging']}/skills/second", 'destination': '../evil'},
            ]}),
        ]
        for raw_json in bad_payloads:
            journal_file.write_text(raw_json, encoding='utf-8')
            before_bad = snapshot(self.root)
            with self.assertRaisesRegex(ValueError, r'\.adopt-publish\.journal\.json'):
                self.invoke(apply=True, runner=fake_runner)
            self.assertEqual(snapshot(self.root), before_bad)

        journal_file.write_text(json.dumps(valid_payload), encoding='utf-8')
        outside_dir = self.base / 'outside-skill'
        outside_dir.mkdir()
        shutil.rmtree(self.root / 'skills/first')
        (self.root / 'skills/first').symlink_to(outside_dir)
        before_sym = snapshot(self.root)
        with self.assertRaisesRegex(ValueError, r'\.adopt-publish\.journal\.json'):
            self.invoke(apply=True, runner=fake_runner)
        self.assertEqual(snapshot(self.root), before_sym)

        journal_file.unlink()
        journal_file.symlink_to(outside_dir / 'missing.json')
        before_jlink = snapshot(self.root)
        with self.assertRaisesRegex(ValueError, r'\.adopt-publish\.journal\.json'):
            self.invoke(apply=True, runner=fake_runner)
        self.assertEqual(snapshot(self.root), before_jlink)

    def test_report_path_written_and_root_refused(self):
        self.fixture()
        # Default: no report at root
        rows, _ = self.invoke()
        self.assertFalse((self.root / 'adopt-report.tsv').exists())

        # Specific report path
        out_report = self.base / 'custom' / 'report.tsv'
        self.assertEqual(adopt.resolve_report_path(out_report, self.root), out_report.resolve())
        rows, _ = self.invoke(report=out_report)
        self.assertTrue(out_report.is_file())
        self.assertEqual(out_report.read_text(encoding='utf-8'), adopt.report_text(rows))
        self.assertFalse((self.root / 'adopt-report.tsv').exists())

        # Root and tool-owned root outputs refused as report locations
        for bad_root in (self.root, self.root / 'adopt-report.tsv'):
            with self.assertRaisesRegex(ValueError, 'repository root refused'):
                self.invoke(report=bad_root)
        for rel in (adopt.JOURNAL_NAME, '.adopt-skills.lock', *adopt.JOURNAL_BACKUP_TARGETS):
            with self.assertRaisesRegex(ValueError, 'refused as report location'):
                adopt.resolve_report_path(self.root / rel, self.root)
            with self.assertRaisesRegex(ValueError, 'refused as report location'):
                self.invoke(report=self.root / rel)

    @patch.dict(os.environ, {'PERITIA_LLM_BASE_URL': ''})
    def test_group_copy_rule_depends_on_known_shared_endpoint(self):
        """Only a known shared endpoint may decide copies with its vectors."""
        ranks = {'one/repo': 1, 'two/repo': 2}
        for source in ranks:
            (self.checkouts / source.replace('/', '__')).mkdir()
            self.candidate(folder='', source=source, blob_id=source)
        original, copy = [adopt.candidate_id(row) for row in self.candidates]
        groups = [{'members': f'{original},{copy}'}]
        for descriptions, vector, local_copy in (
            (('Read logs', 'Write logs'), [1, 0], False),
            (('Straße   file', '\uff33TRASSE file'), [0, 1], True),
        ):
            for source, name, desc in zip(ranks, ('demo_tool', 'DEMO-tool'), descriptions, strict=True):
                path = self.checkouts / source.replace('/', '__') / 'SKILL.md'
                path.write_text(f'---\nname: {name}\ndescription: {desc}\n---\n', encoding='utf-8')
            cache = self.embedding_cache({'one/repo': [1, 0], 'two/repo': vector})
            for judge, expected in (('', local_copy), ('https://judge.test', local_copy),
                                    (EMBED_PROVIDER, not local_copy)):
                with self.subTest(judge=judge, descriptions=descriptions):
                    inputs = adopt._copy_embedding_inputs(cache, EMBED_MODEL, None, EMBED_PROVIDER, None, True)
                    endpoints = overlap.OverlapEndpoints(judge, EMBED_PROVIDER)
                    result = adopt.resolve_copies(groups, self.checkouts, self.root, {}, self.candidates, ranks,
                                                  inputs, endpoints=endpoints)
                    self.assertEqual(result, {copy: f'copy-of:{original}'} if expected else {})

    @patch.dict(os.environ, {'PERITIA_LLM_BASE_URL': '', 'PERITIA_LLM_EMBED_MODEL': ''})
    def test_description_copies_need_no_embedding_cache(self):
        """An unusable cache stops only a run whose vectors decide copies."""
        ranks = {'one/repo': 1, 'two/repo': 2}
        for source in ranks:
            path = self.checkouts / source.replace('/', '__') / 'SKILL.md'
            path.parent.mkdir()
            text = MD.format(name='demo')
            path.write_text(text.replace('description: ', 'description: ' + ' ' * ranks[source] + 'same words ', 1)
                            if source == 'one/repo' else text.replace('description: ', 'description: Same Words ', 1),
                            encoding='utf-8')
            self.candidate(folder='', source=source, blob_id=source)
        original, copy = [adopt.candidate_id(row) for row in self.candidates]
        groups = [{'group_id': '7', 'members': f'{original},{copy}'}]
        invalid = self.base / 'invalid.json'
        invalid.write_text('{', encoding='utf-8')
        partial = self.embedding_cache({'one/repo': [1, 0]})
        for cache, model in ((None, ''), (partial, ''), (self.base / 'absent.json', EMBED_MODEL), (invalid, EMBED_MODEL),
                             (partial, EMBED_MODEL)):
            for judge in ('https://judge.test', EMBED_PROVIDER):
                with self.subTest(cache=cache, judge=judge), redirect_stderr(io.StringIO()) as stderr:
                    inputs = adopt._copy_embedding_inputs(cache, model, None, EMBED_PROVIDER, None, True)
                    resolve = partial_call(adopt.resolve_copies, groups, self.checkouts, self.root, {}, self.candidates,
                                           ranks, inputs, endpoints=overlap.OverlapEndpoints(judge, EMBED_PROVIDER))
                    if judge != EMBED_PROVIDER:
                        self.assertEqual(resolve(), {copy: f'copy-of:{original}'})
                        self.assertIn('comparing descriptions instead of vectors', stderr.getvalue())
                    elif cache == partial and model:
                        self.assertEqual(resolve(), dict.fromkeys((original, copy), 'missing-embedding-vector'))
                    else:
                        self.assertRaises(ValueError, resolve)

    def test_group_waits_for_a_member_without_readable_text(self):
        """Both ways of comparing defer a group when the text of one member cannot be read at its pin."""
        ranks = {'one/repo': 1, 'two/repo': 2}
        pins = {source: self.source({'SKILL.md': MD.format(name='demo'), 'LICENSE': LICENCE}, source=source)
                for source in ranks}
        for source in ranks:
            self.candidate(folder='', source=source, blob_id=source, pin=pins[source])
        members = [adopt.candidate_id(row) for row in self.candidates]
        cache = self.embedding_cache({'one/repo': [1, 0], 'two/repo': [1, 0]})
        for judge in ('https://judge.test', EMBED_PROVIDER):
            for pin, expected in ((pins['one/repo'], {members[1]: f'copy-of:{members[0]}'}),
                                  ('0' * 40, dict.fromkeys(members, 'missing-skill-text'))):
                with self.subTest(judge=judge, pin=pin), redirect_stderr(io.StringIO()) as stderr:
                    inputs = adopt._copy_embedding_inputs(cache, EMBED_MODEL, None, EMBED_PROVIDER, None, True)
                    result = adopt.resolve_copies([{'group_id': '7', 'members': ','.join(members)}], self.checkouts,
                                                  self.root, {**pins, 'one/repo': pin}, self.candidates, ranks, inputs,
                                                  endpoints=overlap.OverlapEndpoints(judge, EMBED_PROVIDER))
                    self.assertEqual(result, expected)
                    self.assertEqual(f'group 7: cannot read the skill text of {members[0]}' in stderr.getvalue(),
                                     pin == '0' * 40)

    def test_missing_vector_keeps_copies_that_other_vectors_decide(self):
        """Refuse a decided copy, but defer its original: it may itself copy the member without a vector."""
        ranks = {'one/repo': 1, 'two/repo': 2, 'three/repo': 3}
        for source in ranks:
            text = (COPY_MD if source == 'one/repo' else MD).format(name='demo')
            pin = self.source({'SKILL.md': text, 'LICENSE': LICENCE}, source=source)
            self.candidate(folder='', source=source, blob_id=source, pin=pin)
        first, second, third = [adopt.candidate_id(row) for row in self.candidates]
        cache = self.embedding_cache({'two/repo': [1, 0], 'three/repo': [1, 0]})
        inputs = adopt._copy_embedding_inputs(cache, EMBED_MODEL, None, EMBED_PROVIDER, None, True)
        with redirect_stderr(io.StringIO()):
            result = adopt.resolve_copies(
                [{'group_id': '7', 'members': f'{first},{second},{third}'}], self.checkouts, self.root, {},
                self.candidates, ranks, inputs, endpoints=overlap.OverlapEndpoints(EMBED_PROVIDER, EMBED_PROVIDER))
        self.assertEqual(result, {first: 'missing-embedding-vector', second: 'missing-embedding-vector',
                                  third: f'copy-of:{second}'})

    def test_group_adopts_original_and_refuses_composio_copy(self):
        """Collapse a copy only when matching embeddings support it."""
        orig_pin = self.source({'pack/demo/SKILL.md': MD.format(name='demo'), 'pack/demo/LICENSE': LICENCE},
                               source='anthropics/skills')
        orig_cand = self.candidate(name='demo', folder='pack/demo', source='anthropics/skills', pin=orig_pin,
                                   blob_id='orig_blob', domains='coding;testing')
        copy_pin = self.source({'pack/demo/SKILL.md': COPY_MD.format(name='demo'), 'pack/demo/LICENSE': LICENCE},
                               source='ComposioHQ/awesome-claude-skills')
        copy_cand = self.candidate(name='demo', folder='pack/demo', source='ComposioHQ/awesome-claude-skills', pin=copy_pin,
                                   blob_id='copy_blob', domains='testing')
        self.groups = [{
            'group_id': '101',
            'members': f'{orig_cand["source"]}:{orig_cand["path"]},{copy_cand["source"]}:{copy_cand["path"]}',
        }]
        cache_file = self.embedding_cache({'orig_blob': [1.0, 0.0], 'copy_blob': [0.99, math.sqrt(1 - 0.99**2)]})
        with self.assertRaisesRegex(ValueError, r'python3 tools/overlap\.py run --cache .* --embed-model other-model') as error:
            self.invoke(apply=False, include_grouped=True, cache=cache_file, embed_model='other-model')
        self.assertIn(str(cache_file), str(error.exception))
        copy_checkout = self.checkouts / copy_cand['source'].replace('/', '__')
        adopt.git(copy_checkout, 'sparse-checkout', 'set', '--no-cone', '--stdin', data=b'**/LICENSE\n')
        self.assertFalse((copy_checkout / copy_cand['path']).exists())
        rows, _ = self.invoke(apply=True, include_grouped=True, cache=cache_file)
        self.assertEqual(len(rows), 2)
        # Anthropics original adopted
        self.assertEqual(rows[0]['verdict'], 'adopted')
        self.assertEqual(rows[0]['directory'], 'skills/demo')
        # Composio copy refused as copy-of original
        self.assertEqual(rows[1]['verdict'], 'refused')
        self.assertEqual(rows[1]['reason'], f'copy-of:{orig_cand["source"]}:{orig_cand["path"]}')
        self.assertTrue((self.root / 'skills/demo').is_dir())
        self.assertFalse((self.root / 'skills/demo-composiohq').exists())
        # Check INDEX.tsv has demo with overlap_group 101
        index_text = (self.root / 'skills/INDEX.tsv').read_text(encoding='utf-8')
        lines = index_text.splitlines()
        self.assertEqual(lines[0], adopt.INDEX_HEADER)
        row_demo = [l for l in lines[1:] if l.startswith('demo\t')][0]
        parts = row_demo.split('\t')
        self.assertEqual(parts[0], 'demo')
        self.assertEqual(parts[1], 'anthropics/skills')
        self.assertEqual(parts[2], 'testing;coding')
        self.assertEqual(parts[3], 'coding;testing')
        self.assertEqual(parts[4], '101')
        self.assertEqual(check_skills.check(self.root), 0)

    def test_partial_group_cache_is_reported_before_apply(self):
        """Defer both members when a matching namespace lacks a current vector."""
        for name, source in (('alpha', 'anthropics/skills'), ('beta', 'obra/superpowers')):
            pin = self.source({'SKILL.md': MD.format(name=name), 'LICENSE': LICENCE}, source=source)
            self.candidate(name=name, folder='', source=source, pin=pin, blob_id=name)
        members = [adopt.candidate_id(row) for row in self.candidates]
        self.groups = [{'group_id': '42', 'members': ','.join(members)}]
        cache_file = self.embedding_cache({'alpha': [1.0, 0.0]})
        stderr = io.StringIO()

        def publish_after_report(*args, **kwargs):
            """Check that the missing-vector report precedes application."""
            self.assertIn(f'group 42: missing embedding vectors for {members[1]}', stderr.getvalue())
            self.assertIn('python3 tools/overlap.py run --cache', stderr.getvalue())
            publish(*args, **kwargs)

        publish = adopt.publish
        with redirect_stderr(stderr), patch.object(adopt, 'publish', side_effect=publish_after_report):
            rows, _ = self.invoke(include_grouped=True, cache=cache_file)
        self.assertEqual([row['reason'] for row in rows], ['missing-embedding-vector'] * 2)
        self.assertFalse((self.root / 'skills/alpha').exists())
        self.assertFalse((self.root / 'skills/beta').exists())

    def test_partial_group_cache_still_resolves_explicit_provenance(self):
        """Adopt the named original and refuse its copy without vector evidence for either."""
        upstream = 'anthropics/skills'
        for name, source, provenance in (
            ('original', upstream, ''), ('copy', 'obra/superpowers', f'\nsource_repo: {upstream}'),
            ('unrelated', 'owner/repo', ''),
        ):
            text = MD.format(name=name).replace('\n---\n', f'{provenance}\n---\n')
            pin = self.source({'SKILL.md': text, 'LICENSE': LICENCE}, source=source)
            self.candidate(name=name, folder='', source=source, pin=pin, blob_id=name)
        members = [adopt.candidate_id(row) for row in self.candidates]
        self.groups = [{'group_id': '43', 'members': ','.join(members)}]
        cache_file = self.embedding_cache({'unrelated': [1.0, 0.0]})
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            rows, _ = self.invoke(include_grouped=True, cache=cache_file)
        self.assertIn(f'group 43: missing embedding vectors for {members[0]}, {members[1]}', stderr.getvalue())
        self.assertEqual([row['verdict'] for row in rows], ['adopted', 'refused', 'refused'])
        self.assertEqual(rows[1]['reason'], f'copy-of:{members[0]}')
        self.assertEqual(rows[2]['reason'], 'missing-embedding-vector')

    def test_group_different_skills_adopts_both_with_group_id(self):
        """Adopt both same-name members when orthogonal embeddings show distinct uses."""
        md_a = (
            '---\nname: alpha_skill\ndescription: Use when testing scientific workflows.\n---\n\n'
            '# Alpha\n\nCheck science.\n'
        )
        md_b = (
            '---\nname: alpha-skill\ndescription: Use when testing developer workflows.\n---\n\n'
            '# Alpha\n\nCheck dev.\n'
        )
        pin_a = self.source({'pack/alpha/SKILL.md': md_a, 'pack/alpha/LICENSE': LICENCE},
                            source='anthropics/skills')
        cand_a = self.candidate(name='alpha_skill', folder='pack/alpha', source='anthropics/skills', pin=pin_a,
                                blob_id='alpha_blob', domains='science')
        pin_b = self.source({'pack/beta/SKILL.md': md_b, 'pack/beta/LICENSE': LICENCE},
                            source='obra/superpowers')
        cand_b = self.candidate(name='alpha-skill', folder='pack/beta', source='obra/superpowers', pin=pin_b,
                                blob_id='beta_blob', domains='dev')
        self.assertEqual(adopt.normalize_name(cand_a['skill_name']), adopt.normalize_name(cand_b['skill_name']))
        self.groups = [{
            'group_id': '42',
            'members': f'{cand_a["source"]}:{cand_a["path"]},{cand_b["source"]}:{cand_b["path"]}',
        }]
        cache_file = self.embedding_cache({'alpha_blob': [1.0, 0.0], 'beta_blob': [0.0, 1.0]})
        rows, _ = self.invoke(apply=True, include_grouped=True, cache=cache_file)
        self.assertEqual([r['verdict'] for r in rows], ['adopted', 'adopted'])
        self.assertEqual([r['directory'] for r in rows], ['skills/alpha-skill', 'skills/alpha-skill-obra'])
        self.assertTrue((self.root / 'skills/alpha-skill').is_dir())
        self.assertTrue((self.root / 'skills/alpha-skill-obra').is_dir())
        lines = (self.root / 'skills/INDEX.tsv').read_text(encoding='utf-8').splitlines()
        row_alpha = next(line for line in lines[1:] if line.startswith('alpha-skill\t'))
        row_beta = next(line for line in lines[1:]
                        if line.startswith('alpha-skill-obra\t'))
        self.assertEqual(row_alpha.split('\t')[3:5], ['science', '42'])
        self.assertEqual(row_beta.split('\t')[3:5], ['dev', '42'])
        self.assertEqual(check_skills.check(self.root), 0)

    def test_original_refused_by_gate_leaves_copy_refused(self):
        """Keep a copy refused when its original fails the adoption gate."""
        orig_pin = self.source({'pack/demo/SKILL.md': MD.format(name='demo'), 'pack/demo/LICENSE': LICENCE},
                               source='anthropics/skills')
        orig_cand = self.candidate(name='demo', folder='pack/demo', source='anthropics/skills', pin=orig_pin,
                                   blob_id='orig_blob')
        copy_pin = self.source({'pack/demo/SKILL.md': COPY_MD.format(name='demo'), 'pack/demo/LICENSE': LICENCE},
                               source='ComposioHQ/awesome-claude-skills')
        copy_cand = self.candidate(name='demo', folder='pack/demo', source='ComposioHQ/awesome-claude-skills', pin=copy_pin,
                                   blob_id='copy_blob')
        self.groups = [{
            'group_id': '101',
            'members': f'{orig_cand["source"]}:{orig_cand["path"]},{copy_cand["source"]}:{copy_cand["path"]}',
        }]
        cache_file = self.embedding_cache({'orig_blob': [1.0, 0.0], 'copy_blob': [0.99, math.sqrt(1 - 0.99**2)]})

        def gate_reject_demo(root, staging, skill):
            """Refuse the original skill staged under its canonical name."""
            if skill.name == 'demo':
                raise adopt.Refused('markdown: reject original')

        rows, _ = self.invoke(apply=True, include_grouped=True, cache=cache_file, gate=gate_reject_demo)
        self.assertEqual(rows[0]['verdict'], 'refused')
        self.assertEqual(rows[0]['reason'], 'markdown: reject original')
        self.assertEqual(rows[1]['verdict'], 'refused')
        self.assertEqual(rows[1]['reason'], f'copy-of:{orig_cand["source"]}:{orig_cand["path"]}')
        self.assertFalse((self.root / 'skills/demo').exists())
        self.assertFalse((self.root / 'skills/demo-composiohq').exists())

    def test_index_tsv_lists_every_skill_and_check_refuses_missing_and_extra(self):
        self.fixture()
        self.invoke(apply=True)
        self.assertTrue((self.root / 'skills/demo').is_dir())
        self.assertTrue((self.root / 'skills/INDEX.tsv').is_file())
        self.assertEqual(check_skills.check(self.root), 0)
        # Check missing row refused
        check_skills.write_index(self.root, [])
        problems = check_skills.index_problems(self.root)
        self.assertTrue(any('missing row for demo' in p for p in problems), problems)
        self.assertEqual(check_skills.check(self.root), 1)
        # Check extra row refused
        check_skills.write_index(self.root, [{'skill': 'demo', 'source': 'owner/repo'}, {'skill': 'extra', 'source': 'owner/repo'}])
        problems = check_skills.index_problems(self.root)
        self.assertTrue(any('extra row for extra' in p for p in problems), problems)
        self.assertEqual(check_skills.check(self.root), 1)

    def test_already_adopted_candidate_is_present_and_no_second_directory(self):
        self.fixture()
        rows, totals = self.invoke(apply=True)
        self.assertEqual(rows[0]['verdict'], 'adopted')
        self.assertTrue((self.root / 'skills/demo').is_dir())
        self.assertEqual(check_skills.check(self.root), 0)

        rows2, totals2 = self.invoke(apply=True)
        self.assertEqual(rows2[0]['verdict'], 'present')
        self.assertEqual(rows2[0]['directory'], 'skills/demo')
        self.assertEqual(rows2[0]['reason'], '')
        self.assertFalse((self.root / 'skills/demo-owner').exists())
        dirs = [p.name for p in (self.root / 'skills').iterdir() if p.is_dir()]
        self.assertEqual(dirs, ['demo'])
        self.assertIn('present=1', totals2)
        self.assertIn('adopted=0', totals2)
        self.assertEqual(check_skills.check(self.root), 0)

    def test_present_candidate_different_commit_reported_not_rewritten(self):
        self.fixture()
        pin1 = self.census[0]['pin']
        rows1, _ = self.invoke(apply=True)
        self.assertEqual(rows1[0]['verdict'], 'adopted')
        origin1 = (self.root / 'skills/demo/ORIGIN.md').read_text(encoding='utf-8')
        self.assertIn(f'commit: {pin1}', origin1)

        pin2 = 'f' * 40
        self.census[0]['pin'] = pin2
        rows2, _ = self.invoke(apply=True)
        self.assertEqual(rows2[0]['verdict'], 'present')
        self.assertEqual(rows2[0]['directory'], 'skills/demo')
        self.assertEqual(rows2[0]['reason'], f'present: pinned {pin1[:12]}, census {pin2[:12]}')
        origin2 = (self.root / 'skills/demo/ORIGIN.md').read_text(encoding='utf-8')
        self.assertEqual(origin1, origin2)
        self.assertIn(f'commit: {pin1}', origin2)
        self.assertNotIn(pin2, origin2)

    def test_group_whose_original_is_present_keeps_copy_refused(self):
        """Keep a copy refused when its original has already been adopted."""
        orig_pin = self.source({'pack/demo/SKILL.md': MD.format(name='demo'), 'pack/demo/LICENSE': LICENCE},
                                source='anthropics/skills')
        orig_cand = self.candidate(name='demo', folder='pack/demo', source='anthropics/skills', pin=orig_pin,
                                   blob_id='orig_blob', domains='coding;testing')
        copy_pin = self.source({'pack/demo/SKILL.md': COPY_MD.format(name='demo'), 'pack/demo/LICENSE': LICENCE},
                                source='ComposioHQ/awesome-claude-skills')
        copy_cand = self.candidate(name='demo', folder='pack/demo', source='ComposioHQ/awesome-claude-skills', pin=copy_pin,
                                   blob_id='copy_blob', domains='testing')
        self.groups = [{
            'group_id': '101',
            'members': f'{orig_cand["source"]}:{orig_cand["path"]},{copy_cand["source"]}:{copy_cand["path"]}',
        }]
        cache_file = self.embedding_cache({'orig_blob': [1.0, 0.0], 'copy_blob': [0.99, math.sqrt(1 - 0.99**2)]})

        rows1, _ = self.invoke(apply=True, include_grouped=True, cache=cache_file)
        self.assertEqual(rows1[0]['verdict'], 'adopted')
        self.assertEqual(rows1[1]['verdict'], 'refused')
        self.assertEqual(rows1[1]['reason'], f'copy-of:{orig_cand["source"]}:{orig_cand["path"]}')
        self.assertTrue((self.root / 'skills/demo').is_dir())

        rows2, _ = self.invoke(apply=True, include_grouped=True, cache=cache_file)
        self.assertEqual(rows2[0]['verdict'], 'present')
        self.assertEqual(rows2[0]['directory'], 'skills/demo')
        self.assertEqual(rows2[1]['verdict'], 'refused')
        self.assertEqual(rows2[1]['reason'], f'copy-of:{orig_cand["source"]}:{orig_cand["path"]}')
        self.assertFalse((self.root / 'skills/demo-composiohq').exists())
        dirs = [p.name for p in (self.root / 'skills').iterdir() if p.is_dir()]
        self.assertEqual(dirs, ['demo'])

    def test_cli_grouped_cache_defers_the_model_to_the_generation(self):
        """Read the inputs first, because a generation that compares descriptions needs no embedding model."""
        argv = ['--candidates', 'candidates.tsv', '--groups', 'groups.tsv', '--census', 'census.tsv',
                '--checkouts', 'checkouts', '--cache', 'cache.json', '--include-grouped']
        stderr = io.StringIO()
        with (patch.dict(os.environ, {'PERITIA_LLM_EMBED_MODEL': ''}), redirect_stderr(stderr),
              patch.object(adopt, 'run', return_value=([], 'totals')) as run, redirect_stdout(io.StringIO())):
            os.environ.pop('PERITIA_LLM_BASE_URL', None)
            self.assertEqual(adopt.main(argv), 0, stderr.getvalue())
        self.assertEqual((run.call_args.kwargs['cache'], run.call_args.kwargs['embed_model']), (Path('cache.json'), ''))

    def test_root_skill_member_falls_back_to_adopted_text(self):
        """Find a root-level member by the dot path in the adopted-skill index."""
        skills = self.root / 'skills'
        adopted = skills / 'demo'
        adopted.mkdir(parents=True)
        text = MD.format(name='demo')
        (adopted / 'SKILL.md').write_text(text, encoding='utf-8')
        (adopted / 'ORIGIN.md').write_text('upstream: <https://github.com/owner/repo>\npath: .\n', encoding='utf-8')
        self.assertEqual(adopt.get_member_skill_text('owner/repo:SKILL.md', self.checkouts, skills), text)

    def test_fresh_candidate_with_colliding_name_gets_owner_suffix(self):
        pin_other = self.source({'pack/demo/SKILL.md': MD.format(name='demo'), 'pack/demo/LICENSE': LICENCE},
                                source='other/repo')
        self.candidate(name='demo', folder='pack/demo', source='other/repo', pin=pin_other)
        rows1, _ = self.invoke(apply=True)
        self.assertEqual(rows1[0]['verdict'], 'adopted')
        self.assertEqual(rows1[0]['directory'], 'skills/demo')
        self.assertTrue((self.root / 'skills/demo').is_dir())

        self.candidates, self.census = [], []
        pin_fresh = self.source({'pack/custom/SKILL.md': MD.format(name='demo'), 'pack/custom/LICENSE': LICENCE},
                                source='owner/repo')
        self.candidate(name='demo', folder='pack/custom', source='owner/repo', pin=pin_fresh)
        rows2, _ = self.invoke(apply=True)
        self.assertEqual(rows2[0]['verdict'], 'adopted')
        self.assertEqual(rows2[0]['directory'], 'skills/demo-owner')
        skill = self.root / 'skills/demo-owner'
        self.assertTrue(skill.is_dir())
        self.assertIn('name: demo-owner\n', (skill / 'SKILL.md').read_text())
        self.assertIn('name changed from demo to demo-owner', (skill / 'ORIGIN.md').read_text())
        self.assertEqual(check_skills.check(self.root), 0)

    def test_checkout_without_git_is_refused(self):
        checkout = self.checkouts / 'owner__nogit'
        checkout.mkdir()
        (checkout / 'SKILL.md').write_text(MD.format(name='nogit'), encoding='utf-8')
        (checkout / 'LICENSE').write_text(LICENCE, encoding='utf-8')
        self.candidate(name='nogit', folder='', source='owner/nogit', pin='4' * 40)
        rows, _ = self.invoke(apply=True)
        self.assertEqual(rows[0]['verdict'], 'refused', rows)
        self.assertEqual(rows[0]['reason'], 'missing-git-checkout')
        self.assertFalse((self.root / 'skills/nogit').exists())

    def test_normalizer_fixture_reuses_install_across_isolated_skills(self):
        """Run real lint on two different skills, preserving the first install and its contents."""
        first, second = self.base / 'first', self.base / 'second'
        for folder in (first, second):
            folder.mkdir()
            (folder / 'guide.md').write_text(f'# {folder.name}\nBody', encoding='utf-8')
        adopt.normalize_skill_markdown(self.root, first)
        package = self.normalizer.directory / 'installed/node_modules/markdownlint/package.json'
        self.copy_markdownlint()
        with package.open('rb') as original, patch.object(subprocess, 'run', wraps=run_fixture_command) as run:
            changes, _ = adopt.normalize_skill_markdown(self.root, second)
            self.assertEqual(run.call_args.args[0], ['node', str(self.normalizer.driver), 'guide.md'])
            self.assertTrue(os.path.samestat(os.fstat(original.fileno()), package.stat()))
        self.assertIn('MD022', changes['guide.md'])
        for folder in (first, second):
            self.assertEqual((folder / 'guide.md').read_text(encoding='utf-8'), f'# {folder.name}\n\nBody\n')

    def test_normalizer_fixture_child_uses_original_cli_before_lock(self):
        """A forked child must run the original CLI without entering the inherited lock."""
        args = ['node', str(MARKDOWNLINT / 'normalize.mjs'), 'guide.md']
        original = Mock()
        with (patch.object(os, 'getpid', return_value=self.normalizer.owner + 1),
              patch.object(self.normalizer, 'lock') as lock):
            result = self.normalizer.command(original, self.root, args, cwd=self.base, timeout=adopt.TIMEOUT)
        lock.__enter__.assert_not_called()
        original.assert_called_once_with(args, cwd=self.base, timeout=adopt.TIMEOUT)
        self.assertIs(result, original.return_value)

    def test_normalizer_fixture_refuses_private_tree_tampering(self):
        """A replaced entry, redirected install or foreign process cannot reuse dependencies."""
        normalizer = _FixtureNormalizer(self.enterContext(tempfile.TemporaryDirectory()))
        tool = normalizer.directory / 'normalize.mjs'
        tool.write_bytes(b'changed')
        with self.assertRaises(ValueError):
            normalizer.script(MARKDOWNLINT, self.root)
        tool.write_bytes((MARKDOWNLINT / tool.name).read_bytes())
        link = normalizer.directory / 'installed'
        link.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            normalizer.script(MARKDOWNLINT, self.root)
        link.unlink()
        with patch.object(os, 'getpid', return_value=-1), self.assertRaises(ValueError):
            normalizer.script(MARKDOWNLINT, self.root)

    def test_normalizer_fixture_refuses_root_overrides(self):
        """A filename cannot redirect normalization to a different root."""
        for args in (['--root', str(self.root)], [f'--root={self.root}']):
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, 'stay in the skill'):
                adopt.command(['node', str(MARKDOWNLINT / 'normalize.mjs'), *args, 'a.md'], cwd=self.base)

    def test_normalizer_fixture_refuses_changed_missing_and_linked_tools(self):
        """Neither a modified tool nor a symlink to identical bytes may select the suite install."""
        tools = self.copy_markdownlint()
        for name in ('normalize.mjs', 'package.json', 'package-lock.json'):
            path = tools / name
            original = path.read_bytes()
            for kind in ('changed', 'missing', 'linked'):
                with self.subTest(name=name, kind=kind):
                    path.unlink()
                    if kind == 'changed':
                        path.write_bytes(original + b' ')
                    elif kind == 'linked':
                        path.symlink_to(REPO / 'tools/markdownlint' / name)
                    with self.assertRaises(ValueError), patch.object(subprocess, 'run') as run:
                        adopt.command(['node', str(tools / 'normalize.mjs'), 'a.md'], cwd=self.base)
                    run.assert_not_called()
                path.unlink(missing_ok=True)
                path.write_bytes(original)
        other = self.base / 'other'
        shutil.copytree(tools, other)
        with self.assertRaises(ValueError):
            self.normalizer.script(other, self.root)
        tools.rename(self.base / 'moved')
        tools.symlink_to(self.base / 'moved', target_is_directory=True)
        with self.assertRaises(ValueError):
            self.normalizer.script(tools, self.root)

    def test_normalizer_refuses_inputs_outside_the_skill_folder(self):
        """An absolute path, a .. segment or a link out of the folder is refused before any install or write."""
        folder = self.base / 'norm-inputs'
        folder.mkdir()
        (folder / 'ok.md').write_text('# Ok\n', encoding='utf-8')
        outside = self.base / 'outside.md'
        outside.write_text('# Outside\n', encoding='utf-8')
        (folder / 'link.md').symlink_to(outside)
        script = REPO / 'tools/markdownlint/normalize.mjs'
        node_bin = shutil.which('node')
        if not node_bin:
            self.fail('node executable not found on PATH')
        # The absolute executable exercises the production CLI. Adoption uses 'node'.
        for executable in (node_bin, 'node'):
            for bad in (str(outside), '../outside.md', 'link.md', 'missing.md'):
                with (self.subTest(executable=executable, input=bad),
                      self.assertRaisesRegex(adopt.Refused, 'refusing Markdown input')):
                    adopt.command([executable, str(script), bad], cwd=folder)
        self.assertEqual(outside.read_text(encoding='utf-8'), '# Outside\n')

    def test_whitespace_arbiter_omits_a_file_the_normalizer_changes_beyond_whitespace(self):
        """Ruling peritia-code-review-skill-markdown-refinement-0013: a file whose text changes beyond whitespace
        (fence tags aside) stays out and ORIGIN.md lists it; the other files stay normalized."""
        pin = self.source({
            'pack/demo/SKILL.md': MD.format(name='demo'),
            'pack/demo/LICENSE': LICENCE,
            'pack/demo/reference/guide.md': '# Guide\n\nIntro paragraph.\n',
            'pack/demo/reference/keep.md': '# Keep\n\nStays as is.\n',
        })
        self.candidate(pin=pin)
        self.copy_markdownlint()
        self.enterContext(patch.object(adopt, 'command', self.original_command))
        fake = self.root / 'tools/markdownlint/normalize.mjs'
        fake.write_text(
            'import fs from "node:fs";\n'
            'const out = {};\n'
            'for (const f of process.argv.slice(2)) {\n'
            '  if (f.endsWith("guide.md")) {\n'
            '    fs.writeFileSync(f, fs.readFileSync(f, "utf8").replace("Intro", "Introduction"));\n'
            '    out[f] = ["MD022"];\n'
            '  }\n'
            '}\n'
            'process.stdout.write(JSON.stringify(out));\n',
            encoding='utf-8')
        rows, _ = self.invoke(apply=True, gate=adopt.markdown_gate)
        self.assertEqual(rows[0]['verdict'], 'adopted', rows)
        skill = self.root / 'skills/demo'
        self.assertFalse((skill / 'reference/guide.md').exists())
        self.assertTrue((skill / 'reference/keep.md').is_file())
        origin = (skill / 'ORIGIN.md').read_text(encoding='utf-8')
        self.assertIn('omitted files the whitespace normalizer would change beyond whitespace (reference/guide.md)', origin)

    def test_markdown_normalizer_fixes_supporting_files_and_records_rules_and_fails_closed(self):
        """Record markdown repairs and refuse adoption if the normalizer is unavailable."""
        unnormalized_ref = (
            '# Reference\n'
            '## Tight Heading\n'
            'Intro paragraph:\n'
            '- item one\n'
            '```python\n'
            'x = 1\n'
            '```\n'
            'After fence.\n\n'
            '| Header One | Header Two |\n'
            '|---|---|\n'
            '| 1 | 2 |'
        )
        pin = self.source({
            'pack/demo/SKILL.md': MD.format(name='demo'),
            'pack/demo/LICENSE': LICENCE,
            'pack/demo/reference/guide.md': unnormalized_ref,
        })
        self.candidate(pin=pin)
        self.copy_markdownlint()
        rows, _ = self.invoke(apply=True, gate=adopt.markdown_gate)
        self.assertEqual(rows[0]['verdict'], 'adopted', rows)
        skill = self.root / 'skills/demo'
        self.assertTrue((skill / 'reference/guide.md').is_file())
        origin = (skill / 'ORIGIN.md').read_text(encoding='utf-8')
        self.assertIn(
            'normalized Markdown whitespace (reference/guide.md (MD022, MD031, MD032, MD047, MD060))',
            origin,
        )
        fenced_upstream = self.base / 'fenced-upstream.md'
        fenced_text, _ = adopt.rewrite_fences(unnormalized_ref)
        fenced_upstream.write_text(fenced_text, encoding='utf-8')
        git_bin = shutil.which('git')
        if not git_bin:
            self.fail('git executable not found on PATH')
        diff_output = adopt.command(
            [git_bin, 'diff', '--no-index', '-w', '--ignore-blank-lines',
             str(fenced_upstream), str(skill / 'reference/guide.md')],
            timeout=adopt.TIMEOUT,
        )
        self.assertEqual(diff_output, b'')
        # Fail-closed when normalizer script is broken or absent
        shutil.rmtree(skill)
        (self.root / 'tools/markdownlint/normalize.mjs').unlink()
        rows_fail, _ = self.invoke(apply=True, gate=adopt.markdown_gate)
        self.assertEqual(rows_fail[0]['verdict'], 'refused', rows_fail)
        self.assertEqual(rows_fail[0]['reason'], 'markdown-normalize')
        self.assertFalse(skill.exists())

    def test_root_skill_omits_furniture_workbench_and_gate_refused_files(self):
        """Record omissions from a root skill while preserving valid references."""
        files = {
            'SKILL.md': MD.format(name='root-skill'),
            'LICENSE': LICENCE,
            'README.md': '# Repo readme\n',
            'index.html': '<html></html>\n',
            '.gitignore': '*.pyc\n',
            '.hive/PROTOCOL.md': '# Hive\n',
            'reference/good.md': '# Good\n\nValid reference text.\n',
            'reference/bad.md': '#BadHeading\n',
        }
        pin = self.source(files, source='owner/root-skill')
        self.candidate(name='root-skill', folder='', source='owner/root-skill', pin=pin)
        self.copy_markdownlint()
        rows, _ = self.invoke(apply=True, gate=adopt.markdown_gate)
        self.assertEqual(rows[0]['verdict'], 'adopted', rows)
        skill = self.root / 'skills/root-skill'
        self.assertTrue((skill / 'SKILL.md').is_file())
        self.assertTrue((skill / 'reference/good.md').is_file())
        self.assertFalse((skill / 'README.md').exists())
        self.assertFalse((skill / 'index.html').exists())
        self.assertFalse((skill / '.gitignore').exists())
        self.assertFalse((skill / '.hive').exists())
        self.assertFalse((skill / 'reference/bad.md').exists())
        origin = (skill / 'ORIGIN.md').read_text(encoding='utf-8')
        self.assertIn('path: .', origin)
        self.assertIn('omitted repository furniture (.gitignore, README.md, index.html)', origin)
        self.assertIn('omitted agent workbench files (.hive/PROTOCOL.md)', origin)
        self.assertIn('omitted files refused by markdown gate (reference/bad.md (MD018))', origin)
        self.assertEqual(check_skills.check(self.root), 0)

    def test_markdown_refused_file_named_by_skill_refuses_the_skill(self):
        """Keep a skill out when dropping its refused Markdown file would leave a dead reference."""
        self.copy_markdownlint()
        for name, body, verdict in (('named', '\nRead reference/bad.md first.\n', 'refused'),
                                    ('entity', '\nRead <a href="reference/bad&#46;md">notes</a>.\n', 'refused'),
                                    ('unnamed', '\nRead the guide first.\n', 'adopted')):
            with self.subTest(name=name):
                self.candidates, self.census = [], []
                source = f'owner/{name}'
                pin = self.source({'SKILL.md': MD.format(name=name) + body, 'LICENSE': LICENCE,
                                   'reference/bad.md': '#BadHeading\n'}, source=source)
                self.candidate(name=name, folder='', source=source, pin=pin)
                rows, _ = self.invoke(apply=True, gate=adopt.markdown_gate)
                self.assertEqual(rows[0]['verdict'], verdict, rows)
                self.assertEqual((self.root / 'skills' / name).exists(), verdict == 'adopted')
                if verdict == 'refused':
                    self.assertEqual(rows[0]['reason'], 'markdown: MD018 in reference/bad.md')

    def refuse_long_script(self, body, rel='scripts/tool.py'):
        """Adopt a root skill whose script the invariant gate refuses."""
        pin = self.source({'SKILL.md': MD.format(name='root-skill') + body, 'LICENSE': LICENCE,
                           rel: 'print("long")\n'}, source='owner/root-skill')
        self.candidate(name='root-skill', folder='', source='owner/root-skill', pin=pin)

        def gate(_root, _staging, skill):
            """Raise Refused while the staged skill still contains the offending script."""
            if (skill / rel).is_file():
                raise adopt.Refused(f'hiss: HISS-04 in {rel}')

        rows, _ = self.invoke(apply=True, hiss_gate=gate)
        return rows[0]

    def test_names_file_distinguishes_sibling_scripts(self):
        """Match a bare name or a complete path suffix, including skill-directory prefixes."""
        document = self.root / 'SKILL.md'
        first, second = 'scripts/a/run.py', 'scripts/b/run.py'
        for prefix in ('', './', '<skill-name>/', 'demo/'):
            with self.subTest(prefix=prefix):
                document.write_text(f'Run `python3 {prefix}{second}`.', encoding='utf-8')
                self.assertTrue(adopt.names_file(document, second))
                self.assertFalse(adopt.names_file(document, first))
        for either in ('See run.py.', 'Run `./run.py`.', 'Run ..\\run.py now'):
            with self.subTest(either=either):
                document.write_text(either, encoding='utf-8')
                self.assertTrue(adopt.names_file(document, first))
                self.assertTrue(adopt.names_file(document, second))
        document.write_text('In scripts, run b/run.py.', encoding='utf-8')
        self.assertTrue(adopt.names_file(document, second))
        self.assertFalse(adopt.names_file(document, first))
        for folder, text in (('scripts/a+b', 'Run scripts/a+b/run.py.'), ('scripts', 'Run scripts/legacy/../run.py.'),
                             ('scripts/a', 'Use --file=scripts/a/run.py.'), ('scripts/a', '[run](scripts/a/run.py)'),
                             ('scripts/my dir', 'Run "scripts/my dir/run.py".'), ('scripts/a', 'Use --file=run.py.')):
            with self.subTest(text=text):
                document.write_text(text, encoding='utf-8')
                self.assertTrue(adopt.names_file(document, f'{folder}/run.py'))
                self.assertEqual(adopt.names_file(document, second), 'file=run.py' in text)
        document.write_text('Run scripts/a+b/run.py.', encoding='utf-8')
        self.assertFalse(adopt.names_file(document, 'b/run.py'))
        document.write_text('See other-scripts/a/run.py or rerun.py.', encoding='utf-8')
        self.assertFalse(adopt.names_file(document, first))

    def test_names_file_rejects_a_longer_file_name(self):
        """A name that goes on after the suffix is another file; punctuation ends the reference."""
        document = self.root / 'SKILL.md'
        for ending, expected in (('+backup.py', False), ('-old', False), ('_old', False), ('.bak', False),
                                 ('/next', False), ('.', True), (',', True), ('', True)):
            with self.subTest(ending=ending):
                document.write_text(f'Run scripts/run.py{ending}', encoding='utf-8')
                self.assertEqual(adopt.names_file(document, 'scripts/run.py'), expected)

    def test_names_file_requires_a_folder_boundary(self):
        """Only a reference delimiter can hide the start of a real folder name."""
        document = self.root / 'SKILL.md'
        document.write_text('cd scripts; python3 legacy/run.py', encoding='utf-8')
        for folder, expected in (('@legacy', False), ('legacy', True), ('old legacy', True)):
            with self.subTest(folder=folder):
                self.assertEqual(adopt.names_file(document, f'scripts/{folder}/run.py'), expected)

    def test_names_file_preserves_long_folder_names(self):
        """A long path must retain the part of the folder name before the shared tail."""
        document = self.root / 'SKILL.md'
        document.write_text(f'Run `python3 {LONG_SCRIPT}`.', encoding='utf-8')
        self.assertFalse(adopt.names_file(document, LONG_SCRIPT.replace('x@tail', 'y@tail')))
        self.assertTrue(adopt.names_file(document, LONG_SCRIPT))

    def test_names_file_matches_reference(self):
        """Compare generated short references with the original prefix algorithm."""
        parts = ('scripts', 'target', 'run.py', 'rerun.py', '..', '.', '', 'path=scripts', 'x@tail', 'wrong')
        separators = ('/', '!', ',', ' ', '"')
        endings = ('run.py', 'run.py!', 'run.py/next', 'target/run.py')
        cases = ['run.py/next', 'run.py.bak', 'run.py-', 'run.py+backup.py', 'wrong/run.py!run.py', 'x@tail/run.py',
                 'path=scripts/target/run.py', 'wrong/../target/run.py', 'scripts\\target\\run.py']
        for index in range(500):
            # A fixed seed and case number give reproducible choices across Python versions.
            choices = hashlib.sha256(f'names-file-20261222-{index}'.encode()).digest()
            prefix = ''.join(parts[choices[i] % len(parts)] + separators[choices[i + 1] % len(separators)]
                             for i in range(0, 12, 2))
            cases.append(prefix + endings[choices[12] % len(endings)])
        document = self.root / 'SKILL.md'
        for text in cases:
            with patch.object(Path, 'read_text', return_value=text):
                for rel in ('scripts/target/run.py', 'scripts/old target/run.py', 'x@tail/run.py'):
                    self.assertEqual(adopt.names_file(document, rel), reference_names_file(text, rel), (text, rel))

    def test_names_file_linear_work(self):
        """Doubling a token must not quadruple the characters read by indexing and slicing."""
        def work(text):
            """Count document characters copied or inspected outside the regex engine."""
            reads = 0

            class CountedText(str):
                def replace(self, *args, **kwargs):
                    """Preserve counting across path normalization."""
                    return CountedText(super().replace(*args, **kwargs))

                def __getitem__(self, key):
                    """Charge for every character of a slice, including repeated prefixes."""
                    nonlocal reads
                    result = super().__getitem__(key)
                    reads += len(result)
                    return result

            with patch.object(Path, 'read_text', return_value=CountedText(text)):
                self.assertFalse(adopt.names_file(self.root / 'SKILL.md', 'scripts/target/run.py'))
            return reads

        for chunk in ('wrong/run.py!/', 'xrun.py,'):
            with self.subTest(chunk=chunk):
                small = work(chunk * 128)
                self.assertGreater(small, 0)
                self.assertLessEqual(work(chunk * 256), 2 * small + len(chunk))

    def test_names_file_last_match_in_long_token(self):
        """A valid final path still counts after thousands of unrelated matches."""
        document = self.root / 'SKILL.md'
        rel = 'scripts/target/run.py'
        document.write_text('wrong/run.py!/' * 8000 + rel, encoding='utf-8')
        self.assertTrue(adopt.names_file(document, rel))

    def test_names_file_ignores_web_addresses(self):
        """A link to the upstream copy still works when the local file is omitted."""
        document = self.root / 'SKILL.md'
        link = '[Guide](https://github.com/owner/repo/blob/main/reference/guide.md)'
        for text, expected in ((link, False), (f'{link} or reference/guide.md', True),
                               (link.replace('Guide', 'reference/guide.md'), False),
                               (link.replace('Guide', 'guide.md') + ' and guide.md', True),
                               ('[reference/guide.md](<https://github.com/owner/repo> "guide.md")', False),
                               ('[reference/guide.md] (https://github.com/owner/repo)', True),
                               ('[see [reference/guide.md]](https://example.org/x)', False),
                               ('[reference/guide.md](https://example.org/x (title))', False),
                               ('[reference/guide.md](https://example.org/x_(y))', False),
                               ('[`reference/guide.md`](HTTPS://example.org/x)', False),
                               ('[reference/guide.md][up]\n\n[up]: https://example.org/x', False),
                               ('![reference/guide.md](https://example.org/x.png)', False),
                               ('Link `[label](https://example.org`, read `reference/guide.md`, append `)`.', True),
                               ('`[reference/guide.md](https://example.org/x)`', True),
                               ('```sh\ncat reference/guide.md # https://example.org/x\n```', True),
                               ('    cat reference/guide.md\n\nhttps://example.org/x', True),
                               ('<https://example.org/x> and <b>reference/guide.md</b>', True),
                               ('https://example.org/x\n\n[Guide][g]\n\n[g]: reference/guide.md', True),
                               ('https://example.org/x\n\n[unused]: reference/guide.md', True),
                               ('https://example.org/x ![Guide](reference/guide.md)', True),
                               ('https://example.org/x and reference\\guide.md', True),
                               ('[Guide](reference/guide.md)', True), ('file://reference/guide.md', True)):
            with self.subTest(text=text):
                document.write_text(text, encoding='utf-8')
                self.assertEqual(adopt.names_file(document, 'reference/guide.md'), expected)

    def test_names_file_keeps_names_beside_a_web_link(self):
        """Markdown parsing must not alter names that contain markup characters or spaces."""
        document = self.root / 'SKILL.md'
        for text, rel in (('Run scripts/__init__.py', 'scripts/__init__.py'), ('Run scripts\\_x.py', 'scripts/_x.py'),
                          ('[x](<scripts/a b.py>)', 'scripts/a b.py'), ('**scripts/run.py**', 'scripts/run.py'),
                          ('> - scripts/run.py', 'scripts/run.py'),
                          ('<https://example.org/x>scripts/run.py', 'scripts/run.py'),
                          ('[x](https://example.org/x)scripts/run.py', 'scripts/run.py'), ('| a | scripts/run.py |', 'scripts/run.py')):
            with self.subTest(text=text):
                document.write_text(f'{text}\n\n[upstream](https://example.org/x)\n', encoding='utf-8')
                self.assertTrue(adopt.names_file(document, rel))

    def test_names_file_decodes_local_links(self):
        """An encoded link names the same file whether or not the document also links to the web."""
        document = self.root / 'SKILL.md'
        for text, rel in (('[notes](reference/bad%2Emd)', 'reference/bad.md'), ('[x](<scripts/a%20b.py>)', 'scripts/a b.py'),
                          ('<a href="reference/bad%2Emd">notes</a>', 'reference/bad.md'),
                          ('[notes](reference/bad&#46;md)', 'reference/bad.md'),
                          ('Read reference/100%25.md', 'reference/100%25.md')):
            for web in ('', '\n\nhttps://example.org/x'):
                with self.subTest(text=text, web=web):
                    document.write_text(text + web, encoding='utf-8')
                    self.assertTrue(adopt.names_file(document, rel))
                    self.assertFalse(adopt.names_file(document, 'reference/other.md'))

    def test_names_file_keeps_percent_text_literal(self):
        """A command names the path as written, so only link and URI attribute values are percent-decoded."""
        document = self.root / 'SKILL.md'
        for text in ('```sh\npython3 scripts/run%2Epy\n```', 'Use `python3 scripts/run%2Epy`.', 'Run scripts/run%2Epy now.',
                     '<pre>\npython3 scripts/run%2Epy\n</pre>', '<b title="scripts/run%2Epy">x</b>'):
            for web in ('', '\n\nhttps://example.org/x'):
                with self.subTest(text=text, web=web):
                    document.write_text(text + web, encoding='utf-8')
                    self.assertFalse(adopt.names_file(document, 'scripts/run.py'))
                    self.assertTrue(adopt.names_file(document, 'scripts/run%2Epy'))

    def test_names_file_decodes_raw_html(self):
        """Raw HTML names a file as a browser resolves it, inline and as a block."""
        document = self.root / 'SKILL.md'
        for text, expected in (('See <a href="reference/bad&#46;md">notes</a>.', True),
                               ('<div>\n<a href="reference/bad&#46;md">notes</a>\n</div>', True),
                               ('<div>\n<img src="reference/bad%2Emd">\n</div>', True),
                               ('<pre>\ncat reference/bad&#46;md\n</pre>', True),
                               ('<div>\nRead <reference/bad.md> first.\n</div>', True),
                               ('<!-- reference/bad.md -->', True),
                               ('See reference/bad.md<!--old--> first.', True),
                               ('See old<!--reference/bad.md-->text.', True),
                               ('<div>\nreference/bad.md<!--old-->\n</div>', True),
                               ('<div>\nreference/bad.md<?old?>\n</div>', True),
                               ('Write `reference/bad&#46;md` as shown.', False),
                               ('<a href="https&#58;//example.org/reference/bad.md">notes</a>', False),
                               ('<div>\n<a href="https://example.org/x_(y)/reference/bad.md">notes</a>\n</div>', False)):
            for web in ('', '\n\nhttps://example.org/x'):
                with self.subTest(text=text, web=web):
                    document.write_text(text + web, encoding='utf-8')
                    self.assertEqual(adopt.names_file(document, 'reference/bad.md'), expected)

    def test_names_file_at_start_of_text(self):
        """A bare file name needs no preceding delimiter."""
        document = self.root / 'SKILL.md'
        document.write_text('run.py is required.', encoding='utf-8')
        self.assertTrue(adopt.names_file(document, 'scripts/run.py'))

    def test_names_file_reads_through_emphasis(self):
        """Emphasis marks around a name are no part of it, but underscores inside a name are."""
        document = self.root / 'SKILL.md'
        for text, rel, expected in (('Run _scripts/run.py_ first.', 'scripts/run.py', True),
                                    ('Run __scripts/run.py__ first.', 'scripts/run.py', True),
                                    ('Run _python scripts/run.py_ first.', 'scripts/run.py', True),
                                    ('Import __init__.py first.', 'scripts/__init__.py', True),
                                    ('Run _scripts/other.py_ first.', 'scripts/run.py', False)):
            with self.subTest(text=text):
                document.write_text(text, encoding='utf-8')
                self.assertEqual(adopt.names_file(document, rel), expected)

    def test_name_beside_a_removed_link_or_image_refuses_the_skill(self):
        """A name that starts where a link or an image ends still names the refused file."""
        for text in ('Required<img src="assets/icon.png">scripts/tool.py',
                     '<div>\nRequired<img src="assets/icon.png">scripts/tool.py\n</div>',
                     'Required![icon](assets/icon.png)scripts/tool.py',
                     'Required[icon](assets/icon.png)scripts/tool.py',
                     '<a href="assets/icon.png">scripts/tool.py</a>'):
            with self.subTest(text=text):
                self.assert_refused_without_a_drop({'SKILL.md': text, 'assets/icon.png': 'icon', 'scripts/tool.py': '#'},
                                                   'scripts/tool.py')

    def test_link_to_a_namesake_refuses_the_skill(self):
        """A link to a file with the same path ending counts as a name, so the skill is refused with every file kept."""
        self.assert_refused_without_a_drop(
            {'SKILL.md': 'Read the guide.', 'docs/guide.md': 'See [notes](reference/bad.md).',
             'reference/bad.md': '#Refused', 'docs/reference/bad.md': 'Kept.'}, 'reference/bad.md')

    def assert_refused_without_a_drop(self, texts, rel):
        """Check that a gate finding in the file refuses the skill and removes nothing."""
        skill = self.root / 'skill'
        shutil.rmtree(skill, ignore_errors=True)
        for name, text in texts.items():
            (skill / name).parent.mkdir(parents=True, exist_ok=True)
            (skill / name).write_text(text, encoding='utf-8')
        dropped = {}
        self.assertFalse(adopt.drop_gate_refused(skill, f'markdown: MD018 in {rel}', dropped))
        self.assertEqual((dropped, (skill / rel).is_file()), ({}, True))

    def test_refused_file_named_by_another_kept_document_refuses_the_skill(self):
        """A dead reference is as bad in a reference document as in SKILL.md, unless its document goes as well."""
        skill = self.root / 'skill'
        texts = {'SKILL.md': 'Read the guide.', 'ORIGIN.md': 'changes: reference/bad.md (MD032)',
                 'reference/bad.md': 'This is bad.md.', 'reference/worse.md': 'See [bad](bad.md).'}
        for message, extra, expected in (('markdown: MD018 in reference/bad.md; MD018 in reference/worse.md', '', True),
                                         ('markdown: MD018 in reference/bad.md', '', False),
                                         ('markdown: MD018 in reference/worse.md', '', True),
                                         ('markdown: MD018 in reference/worse.md', 'See worse.md.', False)):
            with self.subTest(message=message, extra=extra):
                shutil.rmtree(skill, ignore_errors=True)
                for rel, text in {**texts, 'docs/guide.md': extra}.items():
                    (skill / rel).parent.mkdir(parents=True, exist_ok=True)
                    (skill / rel).write_text(text, encoding='utf-8')
                dropped = {}
                self.assertEqual(adopt.drop_gate_refused(skill, message, dropped), expected)
                self.assertEqual((skill / 'reference/bad.md').exists(), 'reference/bad.md' not in dropped)

    def test_refused_script_at_long_path_refuses_the_skill(self):
        """Refuse the skill without dropping the script named by its full path."""
        with patch.object(adopt, 'drop_file', wraps=adopt.drop_file) as drop:
            row = self.refuse_long_script(f'\nRun `python3 {LONG_SCRIPT}`.\n', LONG_SCRIPT)
        self.assertEqual(row['verdict'], 'refused', row)
        self.assertEqual(row['reason'], f'hiss: HISS-04 in {LONG_SCRIPT}')
        drop.assert_not_called()
        self.assertFalse((self.root / 'skills/root-skill').exists())

    def test_refused_script_the_skill_names_refuses_the_skill(self):
        """Verify that a HISS refusal blocks adoption when the skill names the script."""
        row = self.refuse_long_script('\nRun `python3 scripts/tool.py`.\n')
        self.assertNotEqual(row['verdict'], 'adopted', row)
        self.assertEqual(row['reason'], 'hiss: HISS-04 in scripts/tool.py')
        self.assertFalse((self.root / 'skills/root-skill').exists())

    def test_refused_script_the_skill_does_not_name_is_omitted(self):
        """Verify that adoption records the omission of a refused script the skill never names."""
        row = self.refuse_long_script('\nRun `python3 scripts/mytool.py`.\n')
        self.assertEqual(row['verdict'], 'adopted', row)
        origin = (self.root / 'skills/root-skill/ORIGIN.md').read_text(encoding='utf-8')
        self.assertIn('omitted files refused by HISS gate (scripts/tool.py (HISS-04))', origin)

    def test_arbiter_planted_listed_patch_passes(self):
        """Accept a listed patch against the normalized guide."""
        pin = self.source({
            'pack/demo/SKILL.md': MD.format(name='demo'),
            'pack/demo/LICENSE': LICENCE,
            'pack/demo/reference/guide.md': '# Guide\n## Tight\nOld line.\n',
        })
        self.candidate(pin=pin)
        self.copy_markdownlint()
        patch_file = self.root / 'tools/skill-patches/demo/reference/guide.md.patch'
        patch_file.parent.mkdir(parents=True, exist_ok=True)
        patch_file.write_text(
            '# threads: PRRT_test1, PRRT_test2\n'
            '--- a/reference/guide.md\n'
            '+++ b/reference/guide.md\n'
            '@@ -3,3 +3,3 @@\n'
            ' ## Tight\n'
            ' \n'
            '-Old line.\n'
            '+New line.\n',
            encoding='utf-8',
        )
        rows, _ = self.invoke(apply=True, gate=adopt.markdown_gate)
        self.assertEqual(rows[0]['verdict'], 'adopted', rows)
        skill = self.root / 'skills/demo'
        self.assertEqual((skill / 'reference/guide.md').read_text(encoding='utf-8'), '# Guide\n\n## Tight\n\nNew line.\n')
        origin = (skill / 'ORIGIN.md').read_text(encoding='utf-8')
        self.assertIn('applied review patches (reference/guide.md (PRRT_test1, PRRT_test2))', origin)

    def test_arbiter_planted_unlisted_edit_is_refused(self):
        """Preserve the listed edit and drop the unrelated content change."""
        pin = self.source({
            'pack/demo/SKILL.md': MD.format(name='demo'),
            'pack/demo/LICENSE': LICENCE,
            'pack/demo/reference/listed.md': '# Listed\n\nOld text.\n',
            'pack/demo/reference/unlisted.md': '# Unlisted\n\nOriginal text.\n',
        })
        self.candidate(pin=pin)
        self.copy_markdownlint()
        patch_file = self.root / 'tools/skill-patches/demo/reference/listed.md.patch'
        patch_file.parent.mkdir(parents=True, exist_ok=True)
        patch_file.write_text(
            '# threads: PRRT_listed\n'
            '--- a/reference/listed.md\n'
            '+++ b/reference/listed.md\n'
            '@@ -1,3 +1,3 @@\n'
            ' # Listed\n'
            ' \n'
            '-Old text.\n'
            '+Patched text.\n',
            encoding='utf-8',
        )
        self.enterContext(patch.object(adopt, 'command', self.original_command))
        fake = self.root / 'tools/markdownlint/normalize.mjs'
        fake.write_text(
            'import fs from "node:fs";\n'
            'const out = {};\n'
            'for (const f of process.argv.slice(2)) {\n'
            '  if (f.endsWith("unlisted.md")) {\n'
            '    fs.writeFileSync(f, fs.readFileSync(f, "utf8").replace("Original", "Tampered"));\n'
            '    out[f] = ["MD022"];\n'
            '  }\n'
            '}\n'
            'process.stdout.write(JSON.stringify(out));\n',
            encoding='utf-8',
        )
        rows, _ = self.invoke(apply=True, gate=adopt.markdown_gate)
        self.assertEqual(rows[0]['verdict'], 'adopted', rows)
        skill = self.root / 'skills/demo'
        self.assertTrue((skill / 'reference/listed.md').is_file())
        self.assertEqual((skill / 'reference/listed.md').read_text(encoding='utf-8'), '# Listed\n\nPatched text.\n')
        self.assertFalse((skill / 'reference/unlisted.md').exists())
        # Direct arbiter check: even a file with a patch is dropped if an extra unlisted edit is present.
        (skill / 'reference/listed.md').write_text('# Listed\n\nPatched text plus unlisted edit.\n', encoding='utf-8')
        dropped = adopt.whitespace_arbiter(
            skill,
            {'reference/listed.md': '# Listed\n\nOld text.\n'},
            patch_dir=self.root / 'tools/skill-patches/demo',
        )
        self.assertEqual(dropped, ['reference/listed.md'])
        self.assertFalse((skill / 'reference/listed.md').exists())

    def test_arbiter_planted_unapplicable_patch_fails_adoption(self):
        """Refuse a patch whose expected lines no longer match the source."""
        pin = self.source({
            'pack/demo/SKILL.md': MD.format(name='demo'),
            'pack/demo/LICENSE': LICENCE,
            'pack/demo/reference/guide.md': '# Guide\n\nUpstream bumped this line.\n',
        })
        self.candidate(pin=pin)
        self.copy_markdownlint()
        patch_file = self.root / 'tools/skill-patches/demo/reference/guide.md.patch'
        patch_file.parent.mkdir(parents=True, exist_ok=True)
        patch_file.write_text(
            '# threads: PRRT_stale\n'
            '--- a/reference/guide.md\n'
            '+++ b/reference/guide.md\n'
            '@@ -1,3 +1,3 @@\n'
            ' # Guide\n'
            ' \n'
            '-Old line that no longer exists.\n'
            '+Patched line.\n',
            encoding='utf-8',
        )
        rows, _ = self.invoke(apply=True, gate=adopt.markdown_gate)
        self.assertEqual(rows[0]['verdict'], 'refused', rows)
        self.assertIn('reference/guide.md', rows[0]['reason'])
        self.assertFalse((self.root / 'skills/demo').exists())

    def test_pinned_member_text_size_cap_boundary_and_unreadable(self):
        """Return truncated text at MAX_BYTES, refuse MAX_BYTES + 1 before git show, and ignore missing blobs."""
        prefix = '---\r\nname: demo\r\ndescription: Use when testing cap.\r\n---\r\n\r\n'
        prefix_bytes = prefix.encode('utf-8')
        at_cap = prefix_bytes + (b'a' * (adopt.MAX_BYTES - len(prefix_bytes)))
        over_cap = at_cap + b'z'
        self.assertEqual(len(at_cap), adopt.MAX_BYTES)
        self.assertEqual(len(over_cap), adopt.MAX_BYTES + 1)
        pin = self.source({'pack/cap/SKILL.md': at_cap, 'pack/over/SKILL.md': over_cap, 'LICENSE': LICENCE})
        checkout = self.checkouts / 'owner__repo'
        adopt.git(checkout, 'sparse-checkout', 'set', '--no-cone', '--stdin', data=b'**/LICENSE\n')
        self.assertFalse((checkout / 'pack/cap/SKILL.md').exists())
        self.assertFalse((checkout / 'pack/over/SKILL.md').exists())

        got = adopt._pinned_member_text(checkout, pin, 'pack/cap/SKILL.md')
        self.assertEqual(len(got), overlap.MAX_SKILL_CHARS)
        self.assertNotIn('\r', got)
        self.assertTrue(got.startswith('---\nname: demo\n'))

        calls = []
        real_git = adopt.git

        def spy_git(repo_dir, *args, **kwargs):
            """Record git subcommands invoked while reading pinned blobs."""
            calls.append(args)
            return real_git(repo_dir, *args, **kwargs)

        with patch.object(adopt, 'git', side_effect=spy_git):
            self.assertEqual(adopt._pinned_member_text(checkout, pin, 'pack/over/SKILL.md'), '')
            self.assertEqual(adopt._pinned_member_text(checkout, pin, 'pack/missing/SKILL.md'), '')
        self.assertTrue(any(args[:2] == ('cat-file', '-s') for args in calls))
        self.assertFalse(any(args and args[0] == 'show' for args in calls), calls)
        self.assertEqual(adopt._pinned_member_text(self.base / 'absent', pin, 'pack/cap/SKILL.md'), '')
        self.assertEqual(adopt._pinned_member_text(checkout, '', 'pack/cap/SKILL.md'), '')

    def test_member_text_comes_from_the_census_pin(self):
        """An edit in the checkout reaches neither the copy decision nor the text it falls back to."""
        pinned = MD.format(name='demo')
        pin = self.source({'pack/demo/SKILL.md': pinned, 'LICENSE': LICENCE})
        (self.checkouts / 'owner__repo/pack/demo/SKILL.md').write_text('edited', encoding='utf-8')
        read = partial_call(adopt.get_member_skill_text, 'owner/repo:pack/demo/SKILL.md', self.checkouts,
                            self.root / 'skills')
        for pins, expected in (({'owner/repo': pin}, pinned), ({'owner/repo': '0' * 40}, ''), ({}, 'edited')):
            with self.subTest(pins=pins):
                self.assertEqual(read(pins), expected)

    def test_unreadable_census_pin_does_not_fall_back_to_the_adopted_copy(self):
        """Adoption may have renamed the copy in the tree, so it cannot stand in for the pinned text."""
        adopted = self.root / 'skills/demo-owner'
        adopted.mkdir(parents=True)
        text = MD.format(name='demo-owner')
        (adopted / 'SKILL.md').write_text(text, encoding='utf-8')
        (adopted / 'ORIGIN.md').write_text('upstream: <https://github.com/owner/repo>\npath: .\n', encoding='utf-8')
        for pins, expected in (({'owner/repo': '0' * 40}, ''), ({}, text)):
            with self.subTest(pins=pins):
                self.assertEqual(adopt.get_member_skill_text('owner/repo:SKILL.md', self.checkouts, self.root / 'skills',
                                                             pins), expected)

    def test_adopted_member_fallback_confines_to_skills_dir(self):
        """Refuse fallback SKILL.md paths resolving outside skills_dir while keeping in-tree copies."""
        skills = self.root / 'skills'
        skills.mkdir()
        outside = self.root / 'skills-outside'
        outside.mkdir()
        (outside / 'SKILL.md').write_text(MD.format(name='demo'), encoding='utf-8')
        origin_text = 'upstream: <https://github.com/owner/repo>\npath: .\n'
        (outside / 'ORIGIN.md').write_text(origin_text, encoding='utf-8')

        (skills / 'demo').symlink_to(outside)
        self.assertEqual(adopt.get_member_skill_text('owner/repo:SKILL.md', self.checkouts, skills), '')
        (skills / 'demo').unlink()

        in_tree = skills / 'demo'
        in_tree.mkdir()
        (in_tree / 'ORIGIN.md').write_text(origin_text, encoding='utf-8')
        (in_tree / 'SKILL.md').symlink_to(outside / 'SKILL.md')
        self.assertEqual(adopt.get_member_skill_text('owner/repo:SKILL.md', self.checkouts, skills), '')

        (in_tree / 'SKILL.md').unlink()
        expected = MD.format(name='demo')
        (in_tree / 'SKILL.md').write_text(expected, encoding='utf-8')
        self.assertEqual(adopt.get_member_skill_text('owner/repo:SKILL.md', self.checkouts, skills), expected)

    def refill_inputs(self, producer, selected=EMBED_PROVIDER):
        """Bind grouped-adoption inputs to the endpoints recorded for a generation."""
        inputs = adopt._copy_embedding_inputs('cache.json', EMBED_MODEL, None, selected, None, True)
        return replace(inputs, producer=producer)

    def test_refill_never_fills_in_a_judge(self):
        """Name the recorded judge, but let neither the manifest nor the environment pick who gets the key."""
        judge = 'https://judge.example.test/v1'
        for recorded in (judge, EMBED_PROVIDER):
            for inherited in ('https://alice:private@other.example.test/v1', EMBED_PROVIDER, ''):
                with (self.subTest(recorded=recorded, inherited=inherited),
                      patch.dict(os.environ, {'PERITIA_LLM_BASE_URL': inherited, 'PERITIA_LLM_JUDGE_MODEL': 'judge'})):
                    inputs = self.refill_inputs(overlap.OverlapEndpoints(recorded, EMBED_PROVIDER))
                    command, hint = inputs.refill_command(), inputs.refill_hint()
                    self.assertIn('--base-url <judge-url>', command)
                    self.assertNotIn(judge, command)
                    self.assertNotIn('other.example.test', hint)
                    self.assertIn(f'(recorded as {recorded}); it receives skill names, descriptions and '
                                  'PERITIA_LLM_API_KEY', hint)
                    self.assertNotIn('adopt with', hint)
                    # Once the adopter fills in the recorded judge, the run restores the producer's roles.
                    filled = shlex.split(command.replace('<judge-url>', recorded))[2:]
                    parsed = overlap.parse_args([*filled, '--judge-model', 'judge'])
                    self.assertEqual((parsed.base_url, parsed.embed_base_url), (recorded, EMBED_PROVIDER))

    def test_refill_hint_names_the_recorded_embedding_endpoint(self):
        """A refill for the producer's namespace helps only if adoption selects it too."""
        for judge, placeholder in ((EMBED_PROVIDER, False), ('https://judge.example.test/v1', True)):
            with self.subTest(judge=judge):
                inputs = self.refill_inputs(overlap.OverlapEndpoints(judge, EMBED_PROVIDER), 'https://other.test/v1')
                command, hint = inputs.refill_command(), inputs.refill_hint()
                self.assertNotIn(EMBED_PROVIDER, command)
                self.assertEqual('--embed-base-url <embed-url>' in command, placeholder)
                self.assertEqual(f'embedding endpoint (recorded as {EMBED_PROVIDER})' in hint, placeholder)
                self.assertTrue(hint.endswith(f'; then adopt with --embed-base-url {EMBED_PROVIDER}'))
                self.assertNotIn('other.test', hint)

    @patch.dict(os.environ, {'PERITIA_LLM_BASE_URL': 'https://judge.example.test/v1'})
    def test_refill_command_requires_unknown_judge_url(self):
        """Never fill an unrecorded judge from the environment or the embedding endpoint."""
        command = self.refill_inputs(overlap.OverlapEndpoints('', EMBED_PROVIDER)).refill_command()
        self.assertIn(f'--base-url <judge-url> --embed-base-url {EMBED_PROVIDER}', command)
        self.assertNotIn('judge.example.test', command)

    @patch.dict(os.environ, {'PERITIA_LLM_BASE_URL': 'invalid'})
    def test_cache_ignores_invalid_inherited_judge_with_explicit_embed_url(self):
        """A cache lookup with its own embedding endpoint needs no usable judge."""
        inputs = adopt._copy_embedding_inputs('cache.json', EMBED_MODEL, None, EMBED_PROVIDER, None, True)
        self.assertEqual(inputs.endpoint, EMBED_PROVIDER)

    def test_cache_rejects_invalid_explicit_judge_url(self):
        """An explicit judge URL must be valid even with a separate embedding endpoint."""
        for base in ('invalid', ''):
            with self.subTest(base=base), self.assertRaisesRegex(ValueError, '--base-url'):
                adopt._copy_embedding_inputs('cache.json', EMBED_MODEL, base, EMBED_PROVIDER, None, True)

    @patch.dict(os.environ, {'PERITIA_LLM_BASE_URL': 'invalid'})
    def test_cache_rejects_invalid_explicit_embed_url(self):
        """An unusable inherited judge must not hide an invalid embedding option."""
        for embed in ('invalid', ''):
            with self.subTest(embed=embed), self.assertRaisesRegex(ValueError, '--embed-base-url'):
                adopt._copy_embedding_inputs('cache.json', EMBED_MODEL, None, embed, None, True)

    @patch.dict(os.environ, {'PERITIA_LLM_BASE_URL': 'invalid'})
    def test_cache_rejects_invalid_inherited_embed_url(self):
        """Validate the inherited URL when it identifies the embedding cache."""
        with self.assertRaisesRegex(ValueError, 'PERITIA_LLM_BASE_URL'):
            adopt._copy_embedding_inputs('cache.json', EMBED_MODEL, None, None, None, True)

    def test_refill_command_includes_judge_model_placeholder_without_env(self):
        """Append --judge-model <model> when unset in env, and leave command unchanged when env sets it."""
        for name, source in (('alpha', 'anthropics/skills'), ('beta', 'obra/superpowers')):
            pin = self.source({'SKILL.md': MD.format(name=name), 'LICENSE': LICENCE}, source=source)
            self.candidate(name=name, folder='', source=source, pin=pin, blob_id=name)
        cand_path = self.base / 'candidates.tsv'
        tsv(cand_path, [*CANDIDATE_FIELDS, 'blob_id'], self.candidates)
        overlap_out = self.base / 'overlap.tsv'
        groups_out = self.base / 'groups.tsv'
        cache_path = self.base / 'orig-cache.json'
        overlap.run(
            candidates_tsv=cand_path, checkouts=self.checkouts, skills_dir=self.root / 'skills',
            overlap_out=overlap_out, groups_out=groups_out,
            embed_fn=lambda texts: [[1.0, 0.0] for _ in texts],
            judge_fn=lambda _prompt: {'same_use': True, 'reason': 'same'},
            judge_model='cli-flag-judge', cache_path=cache_path,
            embed_model=EMBED_MODEL, provider=EMBED_PROVIDER,
        )
        partial_cache = self.embedding_cache({'alpha': [1.0, 0.0]})
        env_without = {k: v for k, v in os.environ.items() if k != 'PERITIA_LLM_JUDGE_MODEL'}
        stderr_unset = io.StringIO()
        with patch.dict(os.environ, env_without, clear=True), redirect_stderr(stderr_unset):
            adopt.run(cand_path, groups_out, self.base / 'census.tsv' if (self.base / 'census.tsv').exists() else self._write_census(),
                      self.checkouts, self.root, apply=False, gate=passing_gate, hiss_gate=passing_gate,
                      include_grouped=True, cache=partial_cache, embed_model=EMBED_MODEL, base_url=EMBED_PROVIDER)
        self.assertIn('--judge-model <model>', stderr_unset.getvalue())

        with patch.dict(os.environ, {**env_without, 'PERITIA_LLM_JUDGE_MODEL': 'env-judge'}, clear=True):
            inputs_with_env = adopt._copy_embedding_inputs(partial_cache, EMBED_MODEL, EMBED_PROVIDER, None, None, True)
            cmd_env = inputs_with_env.refill_command()
        self.assertNotIn('--judge-model', cmd_env)

    def _write_census(self):
        """Write current fixture census rows and return the TSV path."""
        census_path = self.base / 'census.tsv'
        tsv(census_path, ['source', 'path', 'pin'], self.census)
        return census_path

    def test_missing_vectors_stderr_mentions_working_tree_restore_hint(self):
        """Print the working-tree checkout hint and verify it restores only the named sparse path."""
        pins = {}
        for name, source in (('alpha', 'anthropics/skills'), ('beta', 'obra/superpowers')):
            pins[source] = self.source(
                {'SKILL.md': MD.format(name=name), 'LICENSE': LICENCE, 'OTHER.md': 'excluded\n'},
                source=source,
            )
            self.candidate(name=name, folder='', source=source, pin=pins[source], blob_id=name)
        members = [adopt.candidate_id(row) for row in self.candidates]
        self.groups = [{'group_id': '77', 'members': ','.join(members)}]
        cache_file = self.embedding_cache({'alpha': [1.0, 0.0]})
        expected_cmd = replace(adopt._copy_embedding_inputs(
            cache_file, EMBED_MODEL, EMBED_PROVIDER, None, None, True,
            refill_paths=(self.base / 'candidates.tsv', self.checkouts, self.root / 'skills'),
        ), producer=overlap.OverlapEndpoints(EMBED_PROVIDER, EMBED_PROVIDER)).refill_command()
        hint_cmd = 'git -C <checkout> checkout --ignore-skip-worktree-bits <pin> -- <path>'

        stderr_present = io.StringIO()
        with redirect_stderr(stderr_present):
            self.invoke(apply=False, include_grouped=True, cache=cache_file)
        self.assertIn(f'run {expected_cmd}', stderr_present.getvalue())
        self.assertIn(hint_cmd, stderr_present.getvalue())
        self.assertIn('only the listed member path at the census pin', stderr_present.getvalue())

        beta_checkout = self.checkouts / 'obra__superpowers'
        beta_pin = pins['obra/superpowers']
        adopt.git(beta_checkout, 'sparse-checkout', 'set', '--no-cone', '--stdin', data=b'**/LICENSE\n')
        self.assertFalse((beta_checkout / 'SKILL.md').exists())
        self.assertFalse((beta_checkout / 'OTHER.md').exists())
        stderr_absent = io.StringIO()
        with redirect_stderr(stderr_absent):
            self.invoke(apply=False, include_grouped=True, cache=cache_file)
        printed = stderr_absent.getvalue()
        self.assertIn(f'run {expected_cmd}', printed)
        self.assertIn(hint_cmd, printed)

        with self.assertRaises(adopt.Refused):
            adopt.git(beta_checkout, 'checkout', beta_pin, '--', 'SKILL.md')
        self.assertFalse((beta_checkout / 'SKILL.md').exists())

        _, _, after_prefix = printed.partition('e.g. git -C <checkout> ')
        raw_args, _, _ = after_prefix.partition(', before rerunning')
        substitutions = {'<pin>': beta_pin, '<path>': 'SKILL.md'}
        adopt.git(beta_checkout, *(substitutions.get(tok, tok) for tok in raw_args.split()))
        self.assertTrue((beta_checkout / 'SKILL.md').is_file())
        self.assertFalse((beta_checkout / 'OTHER.md').exists())

    def test_origin_empty_path_not_present_while_dot_and_skill_md_are_present(self):
        """Ignore existing ORIGIN.md entries lacking a path while honoring explicit . and SKILL.md paths."""
        pin = self.source({'SKILL.md': MD.format(name='root-demo'), 'LICENSE': LICENCE}, source='owner/repo')
        self.candidate(name='root-demo', folder='', source='owner/repo', pin=pin)
        existing = self.root / 'skills/existing'
        existing.mkdir(parents=True)
        (existing / 'SKILL.md').write_text(MD.format(name='existing'), encoding='utf-8')
        (existing / 'LICENSE').write_text(LICENCE, encoding='utf-8')

        for bad_origin in (
            f'upstream: <https://github.com/owner/repo>\ncommit: {pin}\nlicence: MIT\nchanges: none\n',
            f'upstream: <https://github.com/owner/repo>\npath:   \ncommit: {pin}\nlicence: MIT\nchanges: none\n',
        ):
            (existing / 'ORIGIN.md').write_text(bad_origin, encoding='utf-8')
            self.assertEqual(adopt.read_present_skills(self.root / 'skills'), {})
            rows, _ = self.invoke(apply=False)
            self.assertEqual(rows[0]['verdict'], 'adopted')

        for valid_path in ('.', 'SKILL.md'):
            (existing / 'ORIGIN.md').write_text(
                f'upstream: <https://github.com/owner/repo>\npath: {valid_path}\ncommit: {pin}\n',
                encoding='utf-8',
            )
            rows, _ = self.invoke(apply=False)
            self.assertEqual(rows[0]['verdict'], 'present')
            self.assertEqual(rows[0]['directory'], 'skills/existing')

    def test_embedding_cache_distinct_vectors_and_conflict_check(self):
        """Keep distinct vectors for distinct copy descriptions, enforce 0.97 boundary, and reject conflicts."""
        orig_pin = self.source({'pack/demo/SKILL.md': MD.format(name='demo'), 'pack/demo/LICENSE': LICENCE},
                               source='anthropics/skills')
        orig_cand = self.candidate(name='demo', folder='pack/demo', source='anthropics/skills', pin=orig_pin,
                                   blob_id='orig_blob')
        copy_pin = self.source({'pack/demo/SKILL.md': COPY_MD.format(name='demo'), 'pack/demo/LICENSE': LICENCE},
                               source='ComposioHQ/awesome-claude-skills')
        copy_cand = self.candidate(name='demo', folder='pack/demo', source='ComposioHQ/awesome-claude-skills', pin=copy_pin,
                                   blob_id='copy_blob')
        orig_id, copy_id = adopt.candidate_id(orig_cand), adopt.candidate_id(copy_cand)
        self.groups = [{'group_id': '101', 'members': f'{orig_id},{copy_id}'}]
        cache_99 = self.embedding_cache({'orig_blob': [1.0, 0.0], 'copy_blob': [0.99, math.sqrt(1 - 0.99**2)]})
        items = [
            overlap.item_from_skill(orig_id, 'orig_blob', 'demo', MD.format(name='demo')),
            overlap.item_from_skill(copy_id, 'copy_blob', 'demo', COPY_MD.format(name='demo')),
        ]
        loaded = overlap.load_embeddings(cache_99, items, EMBED_MODEL, EMBED_PROVIDER, require_namespace=True)
        self.assertNotEqual(loaded[orig_id], loaded[copy_id])
        self.assertAlmostEqual(overlap.cosine_similarity(loaded[orig_id], loaded[copy_id]), 0.99, places=6)

        cache_99.unlink()
        cache_low = self.embedding_cache({'orig_blob': [1.0, 0.0], 'copy_blob': [0.96, math.sqrt(1 - 0.96**2)]})
        rows_low, _ = self.invoke(apply=False, include_grouped=True, cache=cache_low)
        self.assertEqual([r['verdict'] for r in rows_low], ['adopted', 'adopted'])

        self.candidates, self.census = [], []
        dup_pin = self.source({'pack/demo/SKILL.md': MD.format(name='demo'), 'pack/demo/LICENSE': LICENCE},
                              source='other/repo')
        self.candidates.extend([
            orig_cand,
            self.candidate(name='demo', folder='pack/demo', source='other/repo', pin=dup_pin, blob_id='dup_blob'),
        ])
        with self.assertRaisesRegex(ValueError, 'conflicting vectors for identical embed text'):
            self.embedding_cache({'orig_blob': [1.0, 0.0], 'dup_blob': [0.0, 1.0]})

    def _concurrent_apply_fixtures(self):
        """Prepare two independent single-skill apply inputs sharing self.root."""
        (self.root / 'LICENSES').mkdir(exist_ok=True)
        (self.root / 'LICENSES/MIT.txt').write_text(LICENCE, encoding='utf-8')
        pin1 = self.source({'pack/first/SKILL.md': MD.format(name='first'), 'pack/first/LICENSE': LICENCE},
                           source='owner/first')
        pin2 = self.source({'pack/second/SKILL.md': MD.format(name='second'), 'pack/second/LICENSE': LICENCE},
                           source='other/second')
        groups = self.base / 'concurrent-groups.tsv'
        tsv(groups, ['members'], [])
        paths = {}
        for idx, (name, repo, pin) in enumerate((('first', 'owner/first', pin1), ('second', 'other/second', pin2)), 1):
            cand_path = self.base / f'cand-{idx}.tsv'
            cen_path = self.base / f'cen-{idx}.tsv'
            tsv(cand_path, CANDIDATE_FIELDS, [{
                'source': repo, 'path': f'pack/{name}/SKILL.md', 'skill_name': name,
                'verdict': 'candidate', 'licence': 'MIT', 'licence_evidence': 'folder', 'functions': 'testing',
            }])
            tsv(cen_path, ['source', 'path', 'pin'], [{'source': repo, 'path': f'pack/{name}/SKILL.md', 'pin': pin}])
            paths[name] = (cand_path, cen_path)
        return groups, paths

    def test_concurrent_applies_serialize_under_output_lock(self):
        """Serialize overlapping --apply runs so the second reads root only after the first publishes."""
        groups, paths = self._concurrent_apply_fixtures()
        first_in_gate, release_first, second_ready = threading.Event(), threading.Event(), threading.Event()
        real_reconcile, real_eval = adopt._reconcile_publish_journal, adopt._evaluate_and_publish
        events, errors = [], []
        @contextmanager
        def tracked_lock(path):
            events.append(f'{threading.current_thread().name}:lock-attempt')
            if threading.current_thread().name == 'second':
                second_ready.set()
            with input_identity.output_lock(path):
                yield
        def tracked_reconcile(root, *, apply):
            events.append(f'{threading.current_thread().name}:root-read')
            return real_reconcile(root, apply=apply)
        def tracked_eval(root, checkouts, parsed, opts):
            rows = real_eval(root, checkouts, parsed, opts)
            events.append(f'{threading.current_thread().name}:published')
            return rows
        def worker(name, gate_fn):
            try:
                adopt.run(paths[name][0], groups, paths[name][1], self.checkouts, self.root,
                          apply=True, gate=gate_fn, hiss_gate=passing_gate)
            except (OSError, ValueError, RuntimeError, AssertionError) as exc:
                errors.append(exc)
            finally:
                if name == 'second':
                    second_ready.set()
        first = threading.Thread(target=worker, name='first', args=(
            'first', lambda *_: (first_in_gate.set(), self.assertTrue(release_first.wait(timeout=5.0)))))
        second = threading.Thread(target=worker, args=('second', passing_gate), name='second')
        with (patch.object(adopt, 'output_lock', side_effect=tracked_lock),
              patch.object(adopt, '_reconcile_publish_journal', side_effect=tracked_reconcile),
              patch.object(adopt, '_evaluate_and_publish', side_effect=tracked_eval)):
            try:
                first.start()
                self.assertTrue(first_in_gate.wait(timeout=5.0))
                second.start()
                self.assertTrue(second_ready.wait(timeout=5.0))
                self.assertIn('second:lock-attempt', events)
                self.assertNotIn('second:root-read', events)
            finally:
                release_first.set()
                for thread in (first, second):
                    if thread.ident is not None:
                        thread.join(timeout=5.0)
        self.assertEqual((first.is_alive(), second.is_alive(), errors), (False, False, []))
        self.assertEqual(events, ['first:lock-attempt', 'first:root-read', 'second:lock-attempt',
                                  'first:published', 'second:root-read', 'second:published'])
        self.assertEqual(((self.root / '.adopt-skills.lock').is_file(),
                          (self.root / adopt.JOURNAL_NAME).exists(), check_skills.check(self.root)), (True, False, 0))
        for name in ('first', 'second'):
            self.assertTrue((self.root / 'skills' / name).is_dir())
            self.assertIn(f'skills/{name}/**', (self.root / 'REUSE.toml').read_text(encoding='utf-8'))
            self.assertIn(f'`{name}`', (self.root / 'CREDITS.md').read_text(encoding='utf-8'))
            self.assertIn(f'{name}\t', (self.root / 'skills/INDEX.tsv').read_text(encoding='utf-8'))

    def test_unusable_inputs_do_not_block_recovery(self):
        """Roll an interrupted publication back even if the next run's groups cover other candidates."""
        self._seed_existing_skill()
        before = snapshot(self.root)
        fake_runner, _ = self._two_mit0_candidates()
        self._fork_kill_on_second_skill(fake_runner)
        self.assertTrue((self.root / adopt.JOURNAL_NAME).is_file())
        tables = [self.base / name for name in ('candidates.tsv', 'groups.tsv', 'census.tsv')]
        overlap._write_overlap_generation(tables[1], [], [], overlap.OverlapEndpoints(
            candidates_sha256=overlap.candidates_sha256(['other/repo:SKILL.md'])))
        with self.assertRaisesRegex(ValueError, 'different set of candidates'):
            adopt.run(*tables, self.checkouts, self.root, apply=True, reader=self.reader)
        self.assertFalse((self.root / adopt.JOURNAL_NAME).exists())
        after = snapshot(self.root)
        after.pop('.adopt-skills.lock', None)
        before.pop('.adopt-skills.lock', None)
        self.assertEqual(after, before)

    def test_apply_lock_timeout_preserves_interrupted_journal(self):
        """Leave an interrupted publish journal and its staged backups untouched when --apply times out on the lock."""
        self._seed_existing_skill()
        fake_runner, _ = self._two_mit0_candidates()
        self._fork_kill_on_second_skill(fake_runner)
        journal_file = self.root / adopt.JOURNAL_NAME
        self.assertTrue(journal_file.is_file())
        staged = [p for p in self.root.iterdir() if p.is_dir() and p.name.startswith('.adopt-publish-')]
        self.assertEqual(len(staged), 1)
        self.assertTrue((staged[0] / 'backup/0-REUSE.toml').is_file())

        with (input_identity.output_lock(self.root / '.adopt-skills'),
              patch.object(input_identity, 'LOCK_WAIT_SECONDS', 0.05)):
            before = snapshot(self.root)
            with self.assertRaisesRegex(TimeoutError, r'\.adopt-skills\.lock.*timed out'):
                self.invoke(apply=True, runner=fake_runner)
            self.assertEqual(snapshot(self.root), before)
            self.assertTrue(journal_file.is_file())
            self.assertTrue((staged[0] / 'backup/0-REUSE.toml').is_file())

    def test_preview_completes_while_apply_lock_held(self):
        """Complete preview without waiting on a held apply lock when no publish journal exists."""
        (self.root / 'LICENSES').mkdir(exist_ok=True)
        (self.root / 'LICENSES/MIT.txt').write_text(LICENCE, encoding='utf-8')
        self.fixture()
        self.assertFalse((self.root / adopt.JOURNAL_NAME).exists())
        with (input_identity.output_lock(self.root / '.adopt-skills'),
              patch.object(input_identity, 'LOCK_WAIT_SECONDS', 0.05)):
            before = snapshot(self.root)
            rows, _ = self.invoke(apply=False)
            self.assertEqual([r['verdict'] for r in rows], ['adopted'])
            self.assertEqual(snapshot(self.root), before)

    def test_skill_directories_filters_dirs_before_max_skills_slice(self):
        """Keep all MAX_SKILLS directories in INDEX.tsv when skills/INDEX.tsv sits beside them."""
        (self.root / 'LICENSES').mkdir(exist_ok=True)
        (self.root / 'LICENSES/MIT.txt').write_text(LICENCE, encoding='utf-8')
        pin = self.source({
            'pack/mu/SKILL.md': MD.format(name='mu'), 'pack/mu/LICENSE': LICENCE,
            'pack/nu/SKILL.md': MD.format(name='nu'), 'pack/nu/LICENSE': LICENCE,
        })
        for name in ('mu', 'nu'):
            self.candidate(name=name, folder=f'pack/{name}', pin=pin)
        self.invoke(apply=True)
        self.assertEqual(check_skills.check(self.root), 0)
        self.candidates, self.census = [], []
        with patch.object(check_skills, 'MAX_SKILLS', 2):
            self.invoke(apply=True)
            index_text = (self.root / 'skills/INDEX.tsv').read_text(encoding='utf-8')
            self.assertIn('mu\towner/repo\t', index_text)
            self.assertIn('nu\towner/repo\t', index_text)
            self.assertEqual(check_skills.check(self.root), 0)

    def test_restore_backup_file_stages_temp_under_backup_parent(self):
        """Create restore temporaries inside backup.parent so target.parent never holds *.restore.* files."""
        backup_dir = self.root / '.adopt-publish-stage' / 'backup'
        backup_dir.mkdir(parents=True)
        backup = backup_dir / '0-REUSE.toml'
        backup.write_text('version = 1\n', encoding='utf-8')
        target = self.root / 'REUSE.toml'
        target.write_text('modified\n', encoding='utf-8')
        recorded = {}

        def fail_replace(src, dst):
            """Capture temp file placement right before replacement and fail."""
            recorded['src'] = Path(src)
            recorded['dst'] = Path(dst)
            recorded['backup_tmp'] = list(backup.parent.glob('*.restore.*'))
            recorded['target_tmp'] = list(target.parent.glob('*.restore.*'))
            raise OSError('simulated restore replace failure')

        with (patch.object(adopt, 'os', _OsReplaceProxy(fail_replace)),
              self.assertRaisesRegex(OSError, 'simulated restore replace failure')):
            adopt._restore_backup_file(backup, target)
        self.assertEqual(recorded['dst'], target)
        self.assertEqual(recorded['src'].parent, backup.parent)
        self.assertEqual(recorded['backup_tmp'], [recorded['src']])
        self.assertEqual(recorded['target_tmp'], [])
        self.assertEqual(list(target.parent.glob('*.restore.*')), [])
        self.assertEqual(list(backup.parent.glob('*.restore.*')), [])
        self.assertEqual(target.read_text(encoding='utf-8'), 'modified\n')
        adopt._restore_backup_file(backup, target)
        self.assertEqual(target.read_text(encoding='utf-8'), 'version = 1\n')

    def test_journal_swapped_backup_paths_refused_without_modifying_root(self):
        """Refuse a journal whose backup slots were swapped before executing any recovery step."""
        self._seed_existing_skill()
        fake_runner, _ = self._two_mit0_candidates()
        self._fork_kill_on_second_skill(fake_runner)
        journal_file = self.root / adopt.JOURNAL_NAME
        payload = json.loads(journal_file.read_text(encoding='utf-8'))
        payload['backups']['REUSE.toml']['backup'], payload['backups']['CREDITS.md']['backup'] = (
            payload['backups']['CREDITS.md']['backup'], payload['backups']['REUSE.toml']['backup'],
        )
        journal_file.write_text(json.dumps(payload), encoding='utf-8')
        before = snapshot(self.root)
        with self.assertRaisesRegex(ValueError, r'invalid backup path'):
            self.invoke(apply=True, runner=fake_runner)
        self.assertEqual(snapshot(self.root), before)

    def test_reconcile_continues_after_restore_failure_and_names_backup(self):
        """Run remaining recovery steps when REUSE.toml restore fails, keep journal/staging, then recover."""
        self._seed_existing_skill()
        pre_credits = (self.root / 'CREDITS.md').read_text(encoding='utf-8')
        before_seed = snapshot(self.root)
        fake_runner, _ = self._two_mit0_candidates()
        self._fork_kill_on_second_skill(fake_runner)
        self.assertIn('`second`', (self.root / 'CREDITS.md').read_text(encoding='utf-8'))
        staging = next(p for p in self.root.iterdir() if p.is_dir() and p.name.startswith('.adopt-publish-'))
        backup_reuse = staging / 'backup/0-REUSE.toml'
        real_restore = adopt._restore_backup_file

        def fail_reuse_only(backup_path, target_path):
            """Fail restoring REUSE.toml while letting CREDITS.md and INDEX.tsv succeed."""
            if target_path == self.root / 'REUSE.toml':
                raise OSError('simulated reuse reconcile failure')
            return real_restore(backup_path, target_path)

        with (patch.object(adopt, '_restore_backup_file', side_effect=fail_reuse_only),
              self.assertRaises(adopt._PublishRollbackError) as ctx):
            self.invoke(apply=True, runner=fake_runner)
        self.assertIn('REUSE.toml', str(ctx.exception))
        self.assertIn(str(backup_reuse), str(ctx.exception))
        self.assertNotIn('.restore.', str(ctx.exception))
        self.assertEqual((self.root / 'CREDITS.md').read_text(encoding='utf-8'), pre_credits)
        self.assertTrue((self.root / adopt.JOURNAL_NAME).is_file())
        self.assertTrue(staging.is_dir() and backup_reuse.is_file())

        tsv(self.base / 'cand-empty.tsv', CANDIDATE_FIELDS, [])
        adopt.run(self.base / 'cand-empty.tsv', self.base / 'groups.tsv', self.base / 'census.tsv',
                  self.checkouts, self.root, apply=True, gate=passing_gate, hiss_gate=passing_gate,
                  runner=fake_runner)
        self.assertEqual(snapshot(self.root), before_seed)

    def _assert_interrupt_at_replace_rolls_back(self, target_dest: Path, *, after_replace: bool) -> None:
        """Raise KeyboardInterrupt right after or before replacing target_dest and assert clean rollback."""
        self._seed_existing_skill()
        fake_runner, _ = self._two_mit0_candidates()
        before = snapshot(self.root)
        real_replace = os.replace
        fired = False

        def interrupt_replace(src, dst):
            """Trigger one KeyboardInterrupt at target_dest and delegate rollback calls."""
            nonlocal fired
            if not fired and Path(dst) == target_dest:
                fired = True
                if after_replace:
                    real_replace(src, dst)
                raise KeyboardInterrupt('simulated interrupt')
            return real_replace(src, dst)

        with (patch.object(adopt, 'os', _OsReplaceProxy(interrupt_replace)),
              self.assertRaises(KeyboardInterrupt)):
            self.invoke(apply=True, runner=fake_runner)
        self.assertTrue(fired)
        self.assertEqual(snapshot(self.root), before)
        self.assertFalse((self.root / adopt.JOURNAL_NAME).exists())
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith('.adopt-publish-')], [])

    def test_commit_interrupt_after_skill_replace_rolls_back_cleanly(self):
        """Roll back a moved skill directory when KeyboardInterrupt arrives right after os.replace."""
        self._assert_interrupt_at_replace_rolls_back(self.root / 'skills/first', after_replace=True)

    def test_commit_interrupt_before_skill_replace_rolls_back_cleanly(self):
        """Roll back cleanly when KeyboardInterrupt arrives after undo recording but before os.replace."""
        self._assert_interrupt_at_replace_rolls_back(self.root / 'skills/first', after_replace=False)

    def test_commit_interrupt_after_licence_replace_rolls_back_cleanly(self):
        """Unlink a moved licence file when KeyboardInterrupt arrives right after os.replace."""
        self._assert_interrupt_at_replace_rolls_back(self.root / 'LICENSES/MIT-0.txt', after_replace=True)

    def test_licence_destination_symlink_refused_before_journal(self):
        """Refuse dangling and live LICENSES/<id>.txt symlinks before writing a publish journal."""
        self._seed_existing_skill()
        fake_runner, _ = self._two_mit0_candidates()
        lic_link = self.root / 'LICENSES/MIT-0.txt'
        live_target = self.base / 'outside-mit0.txt'
        live_target.write_text('Outside MIT-0\n', encoding='utf-8')
        for target in (self.base / 'dangling-mit0.txt', live_target):
            if os.path.lexists(lic_link):
                lic_link.unlink()
            lic_link.symlink_to(target)
            before = snapshot(self.root)
            with self.assertRaisesRegex(ValueError, r'LICENSES/MIT-0\.txt: output symlink refused'):
                self.invoke(apply=True, runner=fake_runner)
            self.assertTrue(os.path.lexists(lic_link) and lic_link.is_symlink())
            self.assertFalse((self.root / adopt.JOURNAL_NAME).exists())
            self.assertEqual(snapshot(self.root), before)

    def test_commit_journal_unlink_failure_rolls_back_and_keeps_staging(self):
        """Roll back root and preserve staging backups if unlinking the publish journal fails."""
        self._seed_existing_skill()
        before = snapshot(self.root)
        fake_runner, _ = self._two_mit0_candidates()
        journal_path = self.root / adopt.JOURNAL_NAME
        real_unlink = Path.unlink

        def fail_journal_unlink(path_self, missing_ok=False):
            """Raise OSError only when unlinking the publish journal."""
            if path_self == journal_path:
                raise OSError('simulated journal unlink failure')
            return real_unlink(path_self, missing_ok=missing_ok)

        with (patch.object(Path, 'unlink', fail_journal_unlink),
              self.assertRaises(adopt._PublishRollbackError) as ctx):
            self.invoke(apply=True, runner=fake_runner)
        self.assertIn(str(journal_path), str(ctx.exception))
        self.assertTrue(journal_path.is_file())
        staged_dirs = [p for p in self.root.iterdir() if p.is_dir() and p.name.startswith('.adopt-publish-')]
        self.assertEqual(len(staged_dirs), 1)
        staging = staged_dirs[0]
        self.assertIn(str(staging), str(ctx.exception))
        for slot in ('0-REUSE.toml', '1-CREDITS.md', '2-INDEX.tsv'):
            self.assertTrue((staging / 'backup' / slot).is_file(), slot)
        filtered = {
            rel: entry for rel, entry in snapshot(self.root).items()
            if rel != adopt.JOURNAL_NAME and rel != staging.name and not rel.startswith(f'{staging.name}/')
        }
        self.assertEqual(filtered, before)

        tsv(self.base / 'cand-empty.tsv', CANDIDATE_FIELDS, [])
        adopt.run(self.base / 'cand-empty.tsv', self.base / 'groups.tsv', self.base / 'census.tsv',
                  self.checkouts, self.root, apply=True, gate=passing_gate, hiss_gate=passing_gate,
                  runner=fake_runner)
        self.assertEqual(snapshot(self.root), before)

        rows, _ = self.invoke(apply=True, runner=fake_runner)
        self.assertEqual([r['verdict'] for r in rows], ['adopted', 'adopted'])
        self.assertEqual(check_skills.check(self.root), 0)

    def test_reconcile_preserves_operator_skill_when_rename_did_not_run(self):
        """Keep operator-created skills/second when its staged rename never ran, while undoing completed moves."""
        self._seed_existing_skill()
        pre_reuse = (self.root / 'REUSE.toml').read_bytes()
        pre_credits = (self.root / 'CREDITS.md').read_bytes()
        pre_index = (self.root / 'skills/INDEX.tsv').read_bytes()
        fake_runner, _ = self._two_mit0_candidates()
        self._fork_kill_on_second_skill(fake_runner)

        self.assertTrue((self.root / 'skills/first').is_dir())
        self.assertFalse((self.root / 'skills/second').exists())
        operator_second = self.root / 'skills/second'
        operator_second.mkdir()
        marker = operator_second / 'operator-marker.txt'
        marker.write_text('handcrafted by operator\n', encoding='utf-8')

        adopt._reconcile_publish_journal(self.root, apply=True)

        self.assertTrue(operator_second.is_dir())
        self.assertEqual(marker.read_text(encoding='utf-8'), 'handcrafted by operator\n')
        self.assertFalse((self.root / 'skills/first').exists())
        self.assertFalse((self.root / 'LICENSES/MIT-0.txt').exists())
        self.assertFalse((self.root / adopt.JOURNAL_NAME).exists())
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith('.adopt-publish')], [])
        self.assertEqual((self.root / 'REUSE.toml').read_bytes(), pre_reuse)
        self.assertEqual((self.root / 'CREDITS.md').read_bytes(), pre_credits)
        self.assertEqual((self.root / 'skills/INDEX.tsv').read_bytes(), pre_index)

    def test_reconcile_preserves_operator_licence_when_rename_did_not_run(self):
        """Keep operator-created LICENSES/MIT-0.txt when hard-killed before its staged rename ran."""
        self._seed_existing_skill()
        templates = {
            'Apache-2.0': (REPO / 'LICENSES/Apache-2.0.txt').read_text(encoding='utf-8'),
            'MIT-0': MIT_ZERO_LICENCE,
        }
        pin = self.source({
            'pack/first/SKILL.md': MD.format(name='first'), 'pack/first/LICENSE': templates['Apache-2.0'],
            'pack/second/SKILL.md': MD.format(name='second'), 'pack/second/LICENSE': MIT_ZERO_LICENCE,
        })
        for name, lic in (('first', 'Apache-2.0'), ('second', 'MIT-0')):
            self.candidates.append({
                'source': 'owner/repo', 'path': f'pack/{name}/SKILL.md',
                'skill_name': name, 'verdict': 'candidate', 'licence': lic,
                'licence_evidence': 'folder', 'functions': 'testing',
            })
            self.census.append({'source': 'owner/repo', 'path': f'pack/{name}/SKILL.md', 'pin': pin})

        def multi_runner(cmd, *, cwd=None):
            """Write deterministic staged licence files for Apache-2.0 and MIT-0."""
            self.assertIsNotNone(cwd)
            Path(cmd[cmd.index('-o') + 1]).write_text(templates[cmd[-1]], encoding='utf-8')
            return b'ok'

        self._fork_kill_before_replace(multi_runner, self.root / 'LICENSES/MIT-0.txt', exit_code=96)
        self.assertTrue((self.root / 'LICENSES/Apache-2.0.txt').is_file())
        self.assertFalse((self.root / 'LICENSES/MIT-0.txt').exists())
        operator_lic = self.root / 'LICENSES/MIT-0.txt'
        operator_lic.write_text('Operator custom MIT-0\n', encoding='utf-8')

        adopt._reconcile_publish_journal(self.root, apply=True)

        self.assertEqual(operator_lic.read_text(encoding='utf-8'), 'Operator custom MIT-0\n')
        self.assertFalse((self.root / 'LICENSES/Apache-2.0.txt').exists())
        self.assertTrue((self.root / 'LICENSES/MIT.txt').is_file())
        self.assertFalse((self.root / adopt.JOURNAL_NAME).exists())
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith('.adopt-publish')], [])

    def test_reconcile_preserves_edited_reuse_when_killed_before_metadata_replace(self):
        """Keep operator edits to REUSE.toml when hard-killed before the REUSE.toml replacement ran."""
        self._seed_existing_skill()
        pre_credits = (self.root / 'CREDITS.md').read_bytes()
        pre_index = (self.root / 'skills/INDEX.tsv').read_bytes()
        fake_runner, _ = self._two_mit0_candidates()
        self._fork_kill_before_replace(fake_runner, self.root / 'REUSE.toml', exit_code=97)

        self.assertTrue((self.root / adopt.JOURNAL_NAME).is_file())
        self.assertTrue((self.root / 'LICENSES/MIT-0.txt').is_file())
        edited_reuse = (self.root / 'REUSE.toml').read_text(encoding='utf-8') + '# operator comment\n'
        (self.root / 'REUSE.toml').write_text(edited_reuse, encoding='utf-8')

        adopt._reconcile_publish_journal(self.root, apply=True)

        self.assertEqual((self.root / 'REUSE.toml').read_bytes(), edited_reuse.encode('utf-8'))
        self.assertEqual((self.root / 'CREDITS.md').read_bytes(), pre_credits)
        self.assertEqual((self.root / 'skills/INDEX.tsv').read_bytes(), pre_index)
        self.assertFalse((self.root / 'LICENSES/MIT-0.txt').exists())
        self.assertFalse((self.root / adopt.JOURNAL_NAME).exists())
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith('.adopt-publish')], [])

    def test_reconcile_preserves_operator_index_when_index_not_staged(self):
        """Leave operator-created skills/INDEX.tsv untouched when publish staged no index."""
        pre_reuse = (self.root / 'REUSE.toml').read_bytes()
        self.assertFalse((self.root / 'skills').exists())
        self._fork_kill_before_replace(None, self.root / 'CREDITS.md', exit_code=97)

        journal_file = self.root / adopt.JOURNAL_NAME
        payload = json.loads(journal_file.read_text(encoding='utf-8'))
        self.assertEqual(payload['backups']['skills/INDEX.tsv'], {'backup': None, 'source': None})
        edited_credits = (self.root / 'CREDITS.md').read_text(encoding='utf-8') + '<!-- operator note -->\n'
        (self.root / 'CREDITS.md').write_text(edited_credits, encoding='utf-8')
        (self.root / 'skills').mkdir()
        index_file = self.root / 'skills/INDEX.tsv'
        index_file.write_text('skill\tsource\tfunctions\tdomains\toverlap_group\n', encoding='utf-8')

        adopt._reconcile_publish_journal(self.root, apply=True)

        self.assertEqual(index_file.read_text(encoding='utf-8'), 'skill\tsource\tfunctions\tdomains\toverlap_group\n')
        self.assertEqual((self.root / 'CREDITS.md').read_text(encoding='utf-8'), edited_credits)
        self.assertEqual((self.root / 'REUSE.toml').read_bytes(), pre_reuse)
        self.assertFalse(journal_file.exists())
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith('.adopt-publish')], [])

    def test_journal_invalid_or_null_backup_source_refused_without_modifying_root(self):
        """Refuse journals with mismatched or null metadata backup sources without modifying root."""
        self._seed_existing_skill()
        fake_runner, _ = self._two_mit0_candidates()
        self._fork_kill_on_second_skill(fake_runner)
        journal_file = self.root / adopt.JOURNAL_NAME
        valid = json.loads(journal_file.read_text(encoding='utf-8'))
        staging = valid['staging']
        bad_backups = [
            {**valid['backups'], 'REUSE.toml': {**valid['backups']['REUSE.toml'], 'source': f'{staging}/CREDITS.md'}},
            {**valid['backups'], 'skills/INDEX.tsv': {
                **valid['backups']['skills/INDEX.tsv'], 'source': f'{staging}/skills/INDEX.tsv',
            }},
            {**valid['backups'], 'REUSE.toml': {**valid['backups']['REUSE.toml'], 'source': 'REUSE.toml'}},
            {**valid['backups'], 'REUSE.toml': {**valid['backups']['REUSE.toml'], 'source': None}},
            {**valid['backups'], 'CREDITS.md': {**valid['backups']['CREDITS.md'], 'source': None}},
        ]
        for backups_entry in bad_backups[:8]:
            journal_file.write_text(json.dumps({**valid, 'backups': backups_entry}), encoding='utf-8')
            before = snapshot(self.root)
            with self.assertRaisesRegex(ValueError, r'invalid backup source'):
                self.invoke(apply=True, runner=fake_runner)
            self.assertEqual(snapshot(self.root), before)

    def _moves_with_source(self, moves: list[dict], destination: str, source: str) -> list[dict]:
        """Return moves copied with destination's source replaced, asserting destination exists."""
        self.assertLessEqual(len(moves), 8)
        updated = []
        matched = 0
        for entry in moves[:8]:
            if entry['destination'] == destination:
                matched += 1
                updated.append({**entry, 'source': source})
            else:
                updated.append(dict(entry))
        self.assertEqual(matched, 1, destination)
        return updated

    def test_journal_invalid_move_source_refused_without_modifying_root(self):
        """Refuse journals whose skill or licence move source mismatches destination without modifying root."""
        self._seed_existing_skill()
        fake_runner, _ = self._two_mit0_candidates()
        self._fork_kill_on_second_skill(fake_runner)
        journal_file = self.root / adopt.JOURNAL_NAME
        valid = json.loads(journal_file.read_text(encoding='utf-8'))
        staging = valid['staging']
        moves = valid['moves']
        self.assertTrue((self.root / staging / 'skills/second').is_dir())
        bad_payloads = [
            {**valid, 'moves': self._moves_with_source(moves, 'skills/first', f'{staging}/skills/second')},
            {**valid, 'moves': self._moves_with_source(moves, 'skills/first', f'{staging}/LICENSES/MIT-0.txt')},
            {**valid, 'moves': self._moves_with_source(moves, 'LICENSES/MIT-0.txt', f'{staging}/LICENSES/other.txt')},
            {**valid, 'moves': self._moves_with_source(moves, 'LICENSES/MIT-0.txt', f'{staging}/skills/first')},
        ]
        for payload in bad_payloads[:8]:
            journal_file.write_text(json.dumps(payload), encoding='utf-8')
            before = snapshot(self.root)
            with self.assertRaisesRegex(ValueError, r'invalid move source'):
                self.invoke(apply=True, runner=fake_runner)
            self.assertEqual(snapshot(self.root), before)
        journal_file.write_text(json.dumps(valid), encoding='utf-8')
        rows, _ = self.invoke(apply=True, runner=fake_runner)
        self.assertEqual([r['verdict'] for r in rows[:8]], ['adopted', 'adopted'])
        self.assertEqual([p.name for p in list(self.root.iterdir())[:64] if p.name.startswith('.adopt-publish')], [])
        self.assertEqual(check_skills.check(self.root), 0)


class RewriteFencesTests(unittest.TestCase):
    def test_top_level_four_space_backticks_unchanged(self):
        text = "    ```\n    code\n    ```\n"
        new_text, changed = adopt.rewrite_fences(text)
        self.assertFalse(changed)
        self.assertEqual(new_text, text)

    def test_nested_list_four_space_fence_rewritten(self):
        text = "* item\n    ```\n    code\n    ```\n"
        new_text, changed = adopt.rewrite_fences(text)
        self.assertTrue(changed)
        self.assertEqual(new_text, "* item\n    ```text\n    code\n    ```\n")

    def test_tilde_fence_rewritten(self):
        text = "~~~\ncode\n~~~\n"
        new_text, changed = adopt.rewrite_fences(text)
        self.assertTrue(changed)
        self.assertEqual(new_text, "~~~text\ncode\n~~~\n")

    def test_unclosed_fence_rewritten(self):
        text = "```\nunclosed code\n"
        new_text, changed = adopt.rewrite_fences(text)
        self.assertTrue(changed)
        self.assertEqual(new_text, "```text\nunclosed code\n")

    def test_fence_with_info_unchanged(self):
        text = "```python\nprint('hello')\n```\n"
        new_text, changed = adopt.rewrite_fences(text)
        self.assertFalse(changed)
        self.assertEqual(new_text, text)


if __name__ == '__main__':
    unittest.main()
