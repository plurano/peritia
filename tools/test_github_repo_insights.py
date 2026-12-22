# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Tests for the patched collector of the adopted github-repo-insights skill."""
from __future__ import annotations

import importlib.util
import io
import os
import stat
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parent.parent / 'skills/github-repo-insights/scripts/collect_github_repo_insights.py'
END = datetime(2026, 12, 20, tzinfo=timezone.utc)
START = END - timedelta(days=13)


def load_collector():
    """Load and return a fresh collector module from the adopted skill script."""
    spec = importlib.util.spec_from_file_location('collect_github_repo_insights', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def star_page(more, days_ago):
    """One GraphQL answer with a single star event."""
    starred_at = (END - timedelta(days=days_ago)).isoformat()
    return {'data': {'repository': {'stargazers': {
        'totalCount': 7,
        'edges': [{'starredAt': starred_at}],
        'pageInfo': {'hasPreviousPage': more, 'startCursor': 'next'},
    }}}}


class CollectorTests(unittest.TestCase):
    def setUp(self):
        """Give each test its own collector module."""
        self.collector = load_collector()

    def stars(self, pages):
        """Return the star summary, warnings, and mock call count for the supplied pages."""
        warnings = []
        with patch.object(self.collector, 'run_gh', side_effect=pages) as gh:
            result = self.collector.collect_recent_stars('owner', 'name', START, END, warnings)
        return result, warnings, gh.call_count

    def test_stars_are_counted_until_the_last_page(self):
        """Verify that both pages contribute stars and collection ends without warnings."""
        (total, daily, status), warnings, calls = self.stars([star_page(True, 1), star_page(False, 2)])
        self.assertEqual((total, status, calls, warnings), (7, 'available', 2, []))
        self.assertEqual(sum(day['count'] for day in daily), 2)

    def test_star_pages_older_than_the_window_end_the_loop(self):
        """Verify that a star before the window stops pagination without adding to the count."""
        (_, daily, status), _, calls = self.stars([star_page(True, 1), star_page(True, 40)])
        self.assertEqual((status, calls), ('available', 2))
        self.assertEqual(sum(day['count'] for day in daily), 1)

    def test_star_paging_stops_at_the_cap_and_says_so(self):
        """Verify that the page cap marks star history incomplete and warns of truncation."""
        cap = self.collector.MAX_STAR_PAGES
        (_, _, status), warnings, calls = self.stars([star_page(True, 1)] * (cap + 1))
        self.assertEqual((status, calls), ('incomplete', cap))
        self.assertIn('truncated', warnings[0])

    def test_star_page_uses_raw_strings(self):
        """Keep boolean-like owners, numeric names and file-like cursors literal."""
        with patch.object(self.collector, 'run_gh', return_value=star_page(False, 1)) as gh:
            self.collector.star_page('true', '123', '@file')
        gh.assert_called_once_with([
            'api', 'graphql', '-f', f'query={self.collector.STAR_QUERY}',
            '-f', 'owner=true', '-f', 'name=123', '-f', 'cursor=@file',
        ])

    def test_latest_release_failure_warnings(self):
        """Only an HTTP 404 represents a repository without a release."""
        metadata = {'full_name': 'owner/123', 'html_url': 'https://example.test/owner/123'}
        for error, warn in (('gh: Not Found (HTTP 404)', False), ('gh: Server Error (HTTP 500)', True),
                            ('gh gave no answer within 60 seconds', True), ('gh: error 404', True)):
            with self.subTest(error=error):
                responses = [metadata, {}, {}, [], [], self.collector.GitHubError(error)]
                with (patch.object(self.collector, 'api', side_effect=responses) as api,
                      patch.object(self.collector, 'collect_recent_stars', return_value=(0, [], 'available'))):
                    result = self.collector.build_snapshot('owner/123')
                self.assertEqual(api.call_args.args, ('repos/owner/123/releases/latest',))
                self.assertIsNone(result['community']['latest_release'])
                self.assertEqual(result['warnings'], [f'latest release unavailable: {error}'] if warn else [])

    def collect_to(self, path):
        """Exercise the CLI writer with a synthetic snapshot and capture diagnostics."""
        errors = io.StringIO()
        with (patch.object(sys, 'argv', [str(SCRIPT), 'owner/123', '--output', str(path)]),
              patch.object(self.collector, 'build_snapshot', return_value={'views': 1}),
              redirect_stdout(io.StringIO()), redirect_stderr(errors)):
            status = self.collector.main()
        return status, errors.getvalue()

    def test_private_output(self):
        """Create private files, and replace an existing one so its open readers see only old data."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'new' / 'snapshot.json'
            for existing in (False, True):
                with self.subTest(existing=existing):
                    if existing:
                        path.write_text('old snapshot with trailing text', encoding='utf-8')
                        path.chmod(0o644)
                    if existing and os.name == 'posix':
                        with path.open(encoding='utf-8') as reader:
                            self.assertEqual(self.collect_to(path), (0, ''))
                            self.assertEqual(reader.read(), 'old snapshot with trailing text')
                    else:
                        self.assertEqual(self.collect_to(path), (0, ''))
                    self.assertEqual(path.read_text(encoding='utf-8'), '{\n  "views": 1\n}\n')
                    self.assertEqual(list(path.parent.iterdir()), [path])
                    if os.name == 'posix':
                        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_long_output_name(self):
        """A 250-character output name must leave room for an independent temporary name."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / ('x' * 245 + '.json')
            self.assertEqual(self.collect_to(path), (0, ''))
            self.assertEqual(path.read_text(encoding='utf-8'), '{\n  "views": 1\n}\n')
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_failed_replace_preserves_old_output(self):
        """Keep the old file and leave no temporary file when the replacement fails."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'snapshot.json'
            path.write_text('old', encoding='utf-8')
            with patch.object(os, 'replace', side_effect=PermissionError('denied')):
                status, errors = self.collect_to(path)
            self.assertEqual(status, 2)
            self.assertIn('denied', errors)
            self.assertEqual(path.read_text(encoding='utf-8'), 'old')
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_output_refuses_symlink(self):
        """Reject a symlink without modifying its target."""
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'target'
            target.write_text('unchanged', encoding='utf-8')
            link = Path(folder) / 'link'
            try:
                link.symlink_to(target)
            except OSError as exc:
                self.skipTest(f'symlinks unavailable: {exc}')
            status, errors = self.collect_to(link)
            self.assertEqual(status, 2)
            self.assertIn('symlink', errors.lower())
            self.assertEqual(target.read_text(encoding='utf-8'), 'unchanged')
            with patch.object(Path, 'is_symlink', return_value=False):  # a link planted after the check
                self.collect_to(link)
            self.assertEqual(target.read_text(encoding='utf-8'), 'unchanged')

    def test_gh_resolution(self):
        """Launch the resolved path and report a missing executable before spawning."""
        with (patch('shutil.which', return_value='/fixture/bin/gh') as which,
              patch.object(self.collector.subprocess, 'run') as run):
            self.collector.run_gh_process(['api', 'graphql'])
            which.assert_called_once_with('gh')
            self.assertEqual(run.call_args.args[0], ['/fixture/bin/gh', 'api', 'graphql'])
            which.return_value = None
            with self.assertRaises(FileNotFoundError):
                self.collector.run_gh_process(['api', 'graphql'])
            run.assert_called_once()

    def test_missing_gh_during_detection(self):
        """Report a missing CLI even when the repository must be detected."""
        errors = io.StringIO()
        with (patch.object(sys, 'argv', [str(SCRIPT)]), patch('shutil.which', return_value=None),
              patch.object(self.collector.subprocess, 'run') as run, redirect_stderr(errors)):
            self.assertEqual(self.collector.main(), 2)
        run.assert_not_called()
        self.assertIn("GitHub CLI 'gh' is required", errors.getvalue())

    def test_private_snapshot_example(self):
        """Keep the documented snapshot out of a predictable shared filename."""
        text = (SCRIPT.parents[1] / 'SKILL.md').read_text(encoding='utf-8')
        self.assertIn('out="$(mktemp -d)/github-repo-insights.json"\n'
                      'python3 scripts/collect_github_repo_insights.py OWNER/REPO --output "$out"', text)
        self.assertIn('owner-only', text)

    def test_every_gh_call_has_a_deadline_and_reports_it(self):
        """Verify that API calls and repository detection report timeouts as GitHubError."""
        def slow(command, **options):
            """Raise TimeoutExpired using the deadline supplied by the caller."""
            raise self.collector.subprocess.TimeoutExpired(command, options['timeout'])

        with (patch('shutil.which', return_value='/fixture/bin/gh'),
              patch.object(self.collector.subprocess, 'run', side_effect=slow)):
            with self.assertRaisesRegex(self.collector.GitHubError, 'no answer within'):
                self.collector.api('repos/owner/name')
            with self.assertRaisesRegex(self.collector.GitHubError, 'no answer within'):
                self.collector.detect_repository()


if __name__ == '__main__':
    unittest.main()
