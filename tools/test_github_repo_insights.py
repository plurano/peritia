# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Tests for the patched collector of the adopted github-repo-insights skill."""
from __future__ import annotations

import importlib.util
import subprocess
import unittest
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

    def test_every_gh_call_has_a_deadline_and_reports_it(self):
        """Verify that API calls and repository detection report timeouts as GitHubError."""
        def slow(command, **options):
            """Raise TimeoutExpired using the deadline supplied by the caller."""
            raise subprocess.TimeoutExpired(command, options['timeout'])

        with patch.object(self.collector.subprocess, 'run', side_effect=slow):
            with self.assertRaisesRegex(self.collector.GitHubError, 'no answer within'):
                self.collector.api('repos/owner/name')
            with self.assertRaisesRegex(self.collector.GitHubError, 'no answer within'):
                self.collector.detect_repository()


if __name__ == '__main__':
    unittest.main()
