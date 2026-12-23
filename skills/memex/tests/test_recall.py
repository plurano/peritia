#!/usr/bin/env python3
"""Regression tests for recall.py.

Covers: query sanitization, project matching, CJK fallback, orphan cleanup,
subagent filtering, slug deduplication, directory checkpointing, noise filtering.
"""

import argparse
import ast
import inspect
import io
import json
import os
import re
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from functools import partial
from pathlib import Path
from unittest.mock import patch

# Add scripts dir to path so we can import recall
SCRIPTS_DIR = str(Path(__file__).resolve().parent.parent / "scripts")
import sys

sys.path.insert(0, SCRIPTS_DIR)

import recall
from recall_common import extract_text, is_noise

# Valid JSON that no transcript should contain, but that must not stop indexing or reading.
ODD_LINES = [
    '[1]', '"x"', '5', 'null', "[" * 100_000, '{"timestamp": NaN}', '{"timestamp": Infinity}', '{"timestamp": 1e300}',
    '{"timestamp": {}, "cwd": [1], "slug": [1], "leafName": 5, "type": ["user"], "role": {}}',
    '{"cwd": "/a\\u0000b"}', '{"timestamp": 99999999999999999999}',
    '{"type": "user", "message": {"content": [5, {"type": ["text"]}, {"type": "text", "text": 5}]}}',
    '{"type": "user", "message": {"content": "half \\ud83d"}}', '{"type": "user", "message": 5, "content": 5}',
    '{"type": "session_meta", "payload": [1]}', '{"type": "session_meta", "payload": {"id": [1], "cwd": 5}}',
    '{"type": "response_item", "payload": "x"}', '{"id": [1], "instructions": 5}',
    '{"role": "user", "content": [{"text": 5}]}', '{"role": "user", "content": "half \\udc00"}',
]


class DBTestCase(unittest.TestCase):
    """Base class that sets up an in-memory DB with the recall schema."""

    def setUp(self):
        """Create an in-memory database with the recall schema for each test."""
        self.conn = sqlite3.connect(":memory:")
        recall.create_schema(self.conn)
        self.conn.commit()

    def tearDown(self):
        """Close the test's in-memory database connection."""
        self.conn.close()

    def _insert_session(self, session_id, source="claude", project="/test", timestamp=None,
                        summary="", parent_session_id="", file_path=""):
        """Insert a session with the supplied metadata, using the current time by default."""
        ts = timestamp or int(time.time() * 1000)
        self.conn.execute(
            "INSERT INTO sessions (session_id, source, file_path, project, slug, timestamp, mtime, summary, is_subagent, parent_session_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (session_id, source, file_path, project, "test-slug", ts, time.time(), summary,
             int(bool(parent_session_id)), parent_session_id),
        )

    def _insert_messages(self, session_id, messages):
        """Add the supplied role and text pairs to the session's message index."""
        self.conn.executemany(
            "INSERT INTO messages (session_id, role, text) VALUES (?, ?, ?)",
            [(session_id, role, text) for role, text in messages],
        )


# ── Query sanitization ────────────────────────────────────────────────────────

class TestSanitizeFtsQuery(unittest.TestCase):

    def test_plain_words_unchanged(self):
        """Verify that plain words pass through FTS5 query sanitization without added quotes."""
        self.assertEqual(recall.sanitize_fts_query("hello world"), "hello world")

    def test_dashes_auto_quoted(self):
        """Verify that FTS5 receives a hyphenated term enclosed in double quotes."""
        result = recall.sanitize_fts_query("local-command-caveat")
        self.assertEqual(result, '"local-command-caveat"')

    def test_explicit_fts_syntax_preserved(self):
        """Verify that sanitization preserves a quoted phrase combined with AND."""
        q = '"exact phrase" AND term'
        self.assertEqual(recall.sanitize_fts_query(q), q)

    def test_prefix_syntax_preserved(self):
        """Verify that a trailing asterisk survives as an FTS5 prefix operator."""
        q = "buffer*"
        self.assertEqual(recall.sanitize_fts_query(q), q)

    def test_empty_returns_empty(self):
        """Verify that an empty query stays empty and None stays None."""
        self.assertEqual(recall.sanitize_fts_query(""), "")
        self.assertIsNone(recall.sanitize_fts_query(None))

    def test_mixed_tokens(self):
        """Verify that only the hyphenated term gains quotes in a mixed query."""
        result = recall.sanitize_fts_query("hello my-var world")
        self.assertEqual(result, 'hello "my-var" world')


# ── Project matching ──────────────────────────────────────────────────────────

class TestProjectMatchClause(DBTestCase):

    def test_exact_match(self):
        """Verify that the first parameter selects the exact project."""
        params = recall.project_match_clause("/Users/admin/work")
        self.assertEqual(params[0], "/Users/admin/work")
        self._insert_session("exact", project=params[0])
        self.assertEqual([r.session_id for r in recall.list_sessions(self.conn, project=params[0])], ["exact"])

    def test_child_path_match(self):
        """Verify that the LIKE pattern matches children while escaping wildcard characters."""
        params = recall.project_match_clause("/Users/admin/work")
        self.assertTrue(params[1].endswith("/%"))
        self._insert_session("child", project="/a_b/sub")
        self._insert_session("sibling", project="/axb/sub")
        self.assertEqual([r.session_id for r in recall.list_sessions(self.conn, project="/a_b")], ["child"])

    def test_trailing_slash_stripped(self):
        """Verify that the exact match parameter omits the project's trailing slash."""
        params = recall.project_match_clause("/Users/admin/work/")
        self.assertEqual(params[0], "/Users/admin/work")

    def test_no_sibling_match(self):
        """Ensure /Users/admin/work does NOT match /Users/admin/work2."""
        params = recall.project_match_clause("/Users/admin/work")
        # The LIKE pattern should be /Users/admin/work/% (with trailing slash)
        self.assertTrue(params[1].startswith("/Users/admin/work/"))


class TestProjectMatchIntegration(DBTestCase):

    def test_root_includes_absolute_children(self):
        """Root includes every absolute path and excludes relative and unknown projects."""
        for sid, path in (("root", "/"), ("child", "/a/b"), ("relative", "a/b"), ("unknown", "")):
            self._insert_session(sid, project=path)
        results = recall.list_sessions(self.conn, project="/")
        self.assertCountEqual([row.session_id for row in results], ["root", "child"])

    def test_exact_project_found(self):
        """Verify that listing a project includes sessions at its exact path."""
        self._insert_session("s1", project="/Users/admin/work")
        self._insert_messages("s1", [("user", "hello")])

        results = recall.list_sessions(self.conn, project="/Users/admin/work", include_subagents=True)
        self.assertEqual(len(results), 1)

    def test_child_project_found(self):
        """Verify that listing a project includes sessions in its subdirectories."""
        self._insert_session("s1", project="/Users/admin/work/subdir")
        self._insert_messages("s1", [("user", "hello")])

        results = recall.list_sessions(self.conn, project="/Users/admin/work", include_subagents=True)
        self.assertEqual(len(results), 1)

    def test_sibling_project_excluded(self):
        """Verify that a sibling directory sharing the project name's prefix is excluded."""
        self._insert_session("s1", project="/Users/admin/work2")
        self._insert_messages("s1", [("user", "hello")])

        results = recall.list_sessions(self.conn, project="/Users/admin/work", include_subagents=True)
        self.assertEqual(len(results), 0)


# ── Infer project from path ──────────────────────────────────────────────────

class TestInferProjectFromPath(unittest.TestCase):

    def test_standard_path(self):
        """Verify that an encoded Claude project directory yields its absolute project path."""
        path = "/Users/test/.claude/projects/-Users-test-myproject/session.jsonl"
        self.assertEqual(recall.infer_project_from_path(path), "/Users/test/myproject")

    def test_nested_path(self):
        """Verify that decoding the project directory restores the user and work directories."""
        path = "/Users/admin/.claude/projects/-Users-admin-work/session.jsonl"
        self.assertEqual(recall.infer_project_from_path(path), "/Users/admin/work")

    def test_no_match(self):
        """Verify that an unrelated session path yields an empty project path."""
        self.assertEqual(recall.infer_project_from_path("/srv/session.jsonl"), "")

    def test_none_input(self):
        """Verify that a missing session path yields an empty project path."""
        self.assertEqual(recall.infer_project_from_path(None), "")


class TestNormalizeProjectPath(unittest.TestCase):

    def test_trailing_slash_removed(self):
        """Verify that normalization removes a trailing slash from the project path."""
        self.assertEqual(
            recall.normalize_project_path("/Users/admin/work/"),
            "/Users/admin/work",
        )

    def test_symlink_resolved(self):
        """Verify that a symlink and its target resolve to the same project path."""
        with tempfile.TemporaryDirectory() as tmpdir:
            real_dir = Path(tmpdir) / "real"
            link_dir = Path(tmpdir) / "link"
            real_dir.mkdir()
            os.symlink(real_dir, link_dir)
            self.assertEqual(
                recall.normalize_project_path(str(link_dir)),
                os.path.realpath(str(real_dir)),
            )


class TestResumeCommand(unittest.TestCase):

    def test_claude_resume_command(self):
        """Verify that the Claude resume command quotes a project path containing spaces."""
        cmd = recall.build_resume_command("claude", "/srv/my project", "abc-123")
        self.assertEqual(cmd, "cd '/srv/my project' && claude --resume abc-123")

    def test_codex_resume_command(self):
        """Verify that the Codex command changes to the project directory before resuming by ID."""
        cmd = recall.build_resume_command("codex", "/srv/work", "sid")
        self.assertEqual(cmd, "cd /srv/work && codex resume sid")

    def test_unknown_source(self):
        """Verify that an unknown session source yields an empty resume command."""
        self.assertEqual(recall.build_resume_command("unknown", "/srv", "sid"), "")


class TestResultSerialization(unittest.TestCase):

    def test_summary_truncation_and_resume_command(self):
        """Verify that a result with a shortened summary retains its Codex resume command."""
        row = recall.SearchResult(
            "sid-1234", "codex", "/srv/file.jsonl", "/srv/work", "slug",
            1709510400000, "", 0.0, "a" * 40,
        )
        result = recall.result_to_dict(row, summary_len=10, include_summary=True)
        self.assertEqual(result["summary"], "aaaaaaa...")
        self.assertEqual(result["resume_command"], "cd /srv/work && codex resume sid-1234")

    def test_summary_disabled(self):
        """Verify that disabling summaries leaves the serialized summary field empty."""
        row = recall.SearchResult(
            "sid-1", "claude", "/srv/file.jsonl", "/srv/work", "slug",
            1709510400000, "", 0.0, "hello world",
        )
        result = recall.result_to_dict(row, summary_len=20, include_summary=False)
        self.assertEqual(result["summary"], "")


# ── CJK support ──────────────────────────────────────────────────────────────

class TestCJKHelpers(unittest.TestCase):

    def test_contains_cjk_chinese(self):
        """Verify that Chinese characters trigger CJK detection."""
        self.assertTrue(recall.contains_cjk("测试"))

    def test_contains_cjk_japanese_katakana(self):
        """Verify that Japanese katakana triggers CJK detection."""
        self.assertTrue(recall.contains_cjk("カタカナ"))

    def test_contains_cjk_korean_hangul(self):
        """Verify that Korean Hangul triggers CJK detection."""
        self.assertTrue(recall.contains_cjk("한글"))

    def test_contains_cjk_english(self):
        """Verify that an English word alone does not trigger CJK detection."""
        self.assertFalse(recall.contains_cjk("test"))

    def test_extract_cjk_terms(self):
        """Verify that extraction keeps Chinese terms in order and skips English words."""
        terms = recall.extract_cjk_terms("hello 你好 world 世界")
        self.assertEqual(terms, ["你好", "世界"])

    def test_extract_cjk_terms_japanese(self):
        """Verify that extraction retains kanji, katakana, and hiragana as separate terms."""
        terms = recall.extract_cjk_terms("検索 カタカナ ひらがな")
        self.assertEqual(terms, ["検索", "カタカナ", "ひらがな"])

    def test_extract_cjk_dedup(self):
        """Verify that a repeated Chinese term appears only once in the extracted terms."""
        terms = recall.extract_cjk_terms("你好 test 你好")
        self.assertEqual(terms, ["你好"])


class TestCJKFallbackSearch(DBTestCase):

    def test_mixed_query_requires_every_word(self):
        """Both fallback paths require all words in one message, ignoring ASCII case."""
        for sid, text in (("both", "讨论数据库迁移 PostgreSQL WAL"), ("cjk", "讨论数据库迁移"),
                          ("partial", "讨论数据库迁移 postgres"), ("latin", "postgres wal")):
            self._insert_session(sid)
            self._insert_messages(sid, [("user", text)])
        for find in (recall.search, recall.list_sessions):
            with self.subTest(path=find.__name__):
                results = find(self.conn, query="数据库 postgres wal")
                self.assertEqual([row.session_id for row in results], ["both"])

    def test_cjk_substring_match(self):
        """Verify that substring search finds a Chinese term embedded in mixed-language text."""
        self._insert_session("s1", project="/test")
        self._insert_messages("s1", [("user", "讨论WebSocket重连策略")])

        results = recall.search_cjk_fallback(self.conn, "重连", include_subagents=True)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0][0], "s1")

    def test_cjk_no_match(self):
        """Verify that the CJK fallback returns no sessions when the term is absent."""
        self._insert_session("s1", project="/test")
        self._insert_messages("s1", [("user", "讨论WebSocket")])

        results = recall.search_cjk_fallback(self.conn, "数据库", include_subagents=True)
        self.assertEqual(len(results), 0)


# ── LIKE fallback ─────────────────────────────────────────────────────────────

class TestLikeFallback(DBTestCase):

    def test_special_char_query(self):
        """Verify that LIKE search finds a hyphenated term within a message."""
        self._insert_session("s1", project="/test")
        self._insert_messages("s1", [("user", "check local-command-caveat handling")])

        results = recall.search_like_fallback(
            self.conn, "local-command-caveat", include_subagents=True
        )
        self.assertEqual(len(results), 1)

    def test_percent_in_query_escaped(self):
        """Verify that a query containing a percent sign finds the matching percentage."""
        self._insert_session("s1", project="/test")
        self._insert_messages("s1", [("user", "100% done")])

        results = recall.search_like_fallback(self.conn, "100%", include_subagents=True)
        self.assertEqual(len(results), 1)


# ── Escape helpers ────────────────────────────────────────────────────────────

class TestEscapeLike(unittest.TestCase):

    def test_percent_escaped(self):
        """Verify that LIKE escaping prefixes a percent sign with a backslash."""
        self.assertIn("\\%", recall.escape_like("100%"))

    def test_underscore_escaped(self):
        """Verify that LIKE escaping prefixes an underscore with a backslash."""
        self.assertIn("\\_", recall.escape_like("my_var"))

    def test_plain_unchanged(self):
        """Verify that LIKE escaping leaves plain letters unchanged."""
        self.assertEqual(recall.escape_like("hello"), "hello")


# ── Subagent filtering ────────────────────────────────────────────────────────

class TestSubagentFiltering(DBTestCase):

    def test_subagents_hidden_by_default(self):
        """Verify that excluding subagents keeps the parent session visible and hides its child."""
        self._insert_session("parent1", project="/test")
        self._insert_messages("parent1", [("user", "hello")])
        self._insert_session("sub1", project="/test", parent_session_id="parent1")
        self._insert_messages("sub1", [("user", "subtask")])

        results = recall.list_sessions(self.conn, include_subagents=False)
        session_ids = [r[0] for r in results]
        self.assertIn("parent1", session_ids)
        self.assertNotIn("sub1", session_ids)

    def test_subagents_shown_with_flag(self):
        """Verify that enabling subagents lists both parent and child sessions."""
        self._insert_session("parent1", project="/test")
        self._insert_messages("parent1", [("user", "hello")])
        self._insert_session("sub1", project="/test", parent_session_id="parent1")
        self._insert_messages("sub1", [("user", "subtask")])

        results = recall.list_sessions(self.conn, include_subagents=True)
        session_ids = [r[0] for r in results]
        self.assertIn("parent1", session_ids)
        self.assertIn("sub1", session_ids)


class TestSubagentDetection(unittest.TestCase):

    def test_subagent_path(self):
        """Verify that a subagent transcript path yields its parent session ID."""
        path = "/Users/test/.claude/projects/-Users-test-work/abc123/subagents/agent-def456.jsonl"
        self.assertEqual(recall.subagent_parent_session_id(path), "abc123")

    def test_normal_path(self):
        """Verify that a regular transcript path yields no parent session ID."""
        path = "/Users/test/.claude/projects/-Users-test-work/session.jsonl"
        self.assertIsNone(recall.subagent_parent_session_id(path))


# ── Orphan cleanup ────────────────────────────────────────────────────────────

class TestOrphanCleanup(DBTestCase):

    def test_removes_orphaned_sessions(self):
        """Verify that pruning removes and counts a session whose transcript is missing."""
        # Insert a session pointing to a non-existent file
        self._insert_session("orphan1", file_path="/nonexistent/path.jsonl")
        self._insert_messages("orphan1", [("user", "old")])

        count = recall.prune_orphan_sessions(self.conn)
        self.assertEqual(count, 1)

        remaining = self.conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
        self.assertEqual(remaining, 0)

    def test_keeps_existing_files(self):
        """Verify that pruning keeps a session whose file exists and reports zero removals."""
        # Use a file that exists
        with tempfile.NamedTemporaryFile(suffix=".jsonl", delete=False) as f:
            existing_path = f.name
            f.write(b'{"type":"user"}\n')

        try:
            self._insert_session("real1", file_path=existing_path)
            self._insert_messages("real1", [("user", "current")])

            count = recall.prune_orphan_sessions(self.conn)
            self.assertEqual(count, 0)

            remaining = self.conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
            self.assertEqual(remaining, 1)
        finally:
            os.unlink(existing_path)


# ── Slug deduplication ────────────────────────────────────────────────────────

class TestSlugDeduplication(unittest.TestCase):

    def test_unique_slugs_unchanged(self):
        """Verify that distinct session slugs retain their original spelling."""
        results = [
            recall.SearchResult("sess-aaa11111", "claude", "", "/test", "slug-a", 1000, "", 0.0, ""),
            recall.SearchResult("sess-bbb22222", "claude", "", "/test", "slug-b", 1000, "", 0.0, ""),
        ]
        slugs = recall.deduplicate_slugs(results)
        self.assertEqual(slugs["sess-aaa11111"], "slug-a")
        self.assertEqual(slugs["sess-bbb22222"], "slug-b")

    def test_duplicate_slugs_get_suffix(self):
        """Verify that session ID suffixes distinguish otherwise identical slugs."""
        results = [
            recall.SearchResult("sess-aaa11111", "claude", "", "/test", "same-slug", 1000, "", 0.0, ""),
            recall.SearchResult("sess-bbb22222", "claude", "", "/test", "same-slug", 1000, "", 0.0, ""),
        ]
        slugs = recall.deduplicate_slugs(results)
        self.assertIn("aaa11111", slugs["sess-aaa11111"])
        self.assertIn("bbb22222", slugs["sess-bbb22222"])
        self.assertNotEqual(slugs["sess-aaa11111"], slugs["sess-bbb22222"])

    def test_mixed_unique_and_duplicate(self):
        """Verify that a unique slug stays intact alongside a duplicate with an ID suffix."""
        results = [
            recall.SearchResult("sess-aaa11111", "claude", "", "/test", "dup", 1000, "", 0.0, ""),
            recall.SearchResult("sess-bbb22222", "claude", "", "/test", "dup", 1000, "", 0.0, ""),
            recall.SearchResult("sess-ccc33333", "claude", "", "/test", "unique", 1000, "", 0.0, ""),
        ]
        slugs = recall.deduplicate_slugs(results)
        self.assertEqual(slugs["sess-ccc33333"], "unique")
        self.assertIn("aaa11111", slugs["sess-aaa11111"])


# ── Noise filtering ──────────────────────────────────────────────────────────

class TestNoiseFiltering(unittest.TestCase):

    def test_system_reminder_is_noise(self):
        """Verify that the noise filter recognizes a system reminder."""
        self.assertTrue(is_noise("<system-reminder>Some content here"))

    def test_local_command_caveat_is_noise(self):
        """Verify that the noise filter recognizes the local command caveat tag."""
        self.assertTrue(is_noise("<local-command-caveat>"))

    def test_user_instructions_is_noise(self):
        """Verify that the noise filter recognizes the user instructions tag."""
        self.assertTrue(is_noise("<user_instructions>..."))

    def test_normal_text_not_noise(self):
        """Verify that an ordinary request for help passes the noise filter."""
        self.assertFalse(is_noise("Help me fix this bug"))

    def test_empty_is_noise(self):
        """Verify that the noise filter rejects both empty strings and None."""
        self.assertTrue(is_noise(""))
        self.assertTrue(is_noise(None))

    def test_leading_whitespace_handled(self):
        """Verify that leading spaces do not hide a system reminder from the noise filter."""
        self.assertTrue(is_noise("  <system-reminder>content"))


# ── extract_text ──────────────────────────────────────────────────────────────

class TestExtractText(unittest.TestCase):

    def test_string_passthrough(self):
        """Verify that text extraction returns a plain string unchanged."""
        self.assertEqual(extract_text("hello"), "hello")

    def test_text_block_list(self):
        """Verify that text extraction joins consecutive text blocks with a newline."""
        content = [{"type": "text", "text": "hello"}, {"type": "text", "text": "world"}]
        self.assertEqual(extract_text(content), "hello\nworld")

    def test_skips_non_text_blocks(self):
        """Verify that text extraction skips a tool call and keeps the following text."""
        content = [{"type": "tool_use", "name": "bash"}, {"type": "text", "text": "result"}]
        self.assertEqual(extract_text(content), "result")

    def test_empty_list(self):
        """Verify that an empty block list yields an empty string."""
        self.assertEqual(extract_text([]), "")

    def test_none(self):
        """Verify that missing content yields an empty string."""
        self.assertEqual(extract_text(None), "")


# ── Timestamp formatting ─────────────────────────────────────────────────────

class TestFormatTimestamp(unittest.TestCase):

    def test_date_only(self):
        """Verify that the default timestamp shows a year, month, and day without a time."""
        ts_ms = 1709510400000  # 2024-03-04 approx
        result = recall.format_timestamp(ts_ms)
        self.assertRegex(result, r"\d{4}-\d{2}-\d{2}")
        self.assertNotIn(":", result)

    def test_precise_includes_time(self):
        """Verify that precise timestamp output includes a time separator."""
        ts_ms = 1709510400000
        result = recall.format_timestamp(ts_ms, precise=True)
        self.assertIn(":", result)

    def test_zero_returns_unknown(self):
        """Verify that zero and missing timestamps both display as unknown."""
        self.assertEqual(recall.format_timestamp(0), "unknown")
        self.assertEqual(recall.format_timestamp(None), "unknown")


# ── make_excerpt ──────────────────────────────────────────────────────────────

class TestMakeExcerpt(unittest.TestCase):

    def test_short_text_unchanged(self):
        """Verify that short messages appear in full without an ellipsis."""
        self.assertEqual(recall.make_excerpt("hello world"), "hello world")

    def test_long_text_truncated(self):
        """Verify that a long excerpt ends in an ellipsis and fits within 210 characters."""
        text = "a" * 300
        result = recall.make_excerpt(text)
        self.assertTrue(result.endswith("..."))
        self.assertLessEqual(len(result), 210)

    def test_needle_centering(self):
        """Verify that an excerpt retains a search term buried in the middle of a long message."""
        text = "x" * 200 + "NEEDLE" + "y" * 200
        result = recall.make_excerpt(text, "NEEDLE")
        self.assertIn("NEEDLE", result)


# ── Directory checkpoint ──────────────────────────────────────────────────────

class TestDirCheckpoint(DBTestCase):

    def test_checkpoint_table_created(self):
        """Verify that schema creation adds the directory checkpoint table."""
        # Verify the table exists
        row = self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='dir_checkpoints'"
        ).fetchone()
        self.assertIsNotNone(row)

    def test_checkpoint_skips_unchanged_dirs(self):
        """Verify that a second scan skips files in an unchanged directory."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Create a session file
            session_file = os.path.join(tmpdir, "test.jsonl")
            with open(session_file, "w") as f:
                f.write('{"type":"user","role":"user","message":{"content":"hello"}}\n')

            # First collection should find the file
            files1 = recall._collect_files_with_dir_checkpoint(
                self.conn, Path(tmpdir), "claude", force=False
            )
            self.assertEqual(len(files1), 1)

            # Second collection should skip (dir mtime unchanged)
            files2 = recall._collect_files_with_dir_checkpoint(
                self.conn, Path(tmpdir), "claude", force=False
            )
            self.assertEqual(len(files2), 0)

    def test_force_ignores_checkpoints(self):
        """Verify that a forced scan rediscovers files despite an existing checkpoint."""
        with tempfile.TemporaryDirectory() as tmpdir:
            session_file = os.path.join(tmpdir, "test.jsonl")
            with open(session_file, "w") as f:
                f.write('{"type":"user","role":"user","message":{"content":"hello"}}\n')

            # First run
            recall._collect_files_with_dir_checkpoint(
                self.conn, Path(tmpdir), "claude", force=False
            )

            # Force should find the file again
            files = recall._collect_files_with_dir_checkpoint(
                self.conn, Path(tmpdir), "claude", force=True
            )
            self.assertEqual(len(files), 1)

    def test_nonexistent_dir(self):
        """Verify that scanning a missing directory returns no files."""
        files = recall._collect_files_with_dir_checkpoint(
            self.conn, Path("/nonexistent/dir"), "claude", force=False
        )
        self.assertEqual(len(files), 0)


# ── Session parsing ───────────────────────────────────────────────────────────

class TestClaudeSessionParser(unittest.TestCase):

    def test_basic_parsing(self):
        """Verify that parsing keeps both messages and uses the user's message as the summary."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".jsonl", delete=False) as f:
            entries = [
                {"type": "user", "role": "user", "message": {"content": "hello world"}, "timestamp": "2026-03-04T10:00:00Z"},
                {"type": "assistant", "role": "assistant", "message": {"content": "hi there"}, "timestamp": "2026-03-04T10:00:01Z"},
            ]
            for entry in entries:
                f.write(json.dumps(entry) + "\n")
            path = f.name

        try:
            result = recall.parse_claude_session(path)
            self.assertIsNotNone(result)
            metadata, messages = result
            self.assertEqual(len(messages), 2)
            self.assertEqual(metadata["summary"], "hello world")
        finally:
            os.unlink(path)

    def test_noise_filtered(self):
        """Verify that a system reminder appears in neither the messages nor the summary."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".jsonl", delete=False) as f:
            entries = [
                {"type": "user", "role": "user", "message": {"content": "<system-reminder>noise</system-reminder>"}},
                {"type": "user", "role": "user", "message": {"content": "real question"}},
            ]
            for entry in entries:
                f.write(json.dumps(entry) + "\n")
            path = f.name

        try:
            result = recall.parse_claude_session(path)
            metadata, messages = result
            self.assertEqual(len(messages), 1)
            self.assertEqual(messages[0][1], "real question")
            self.assertEqual(metadata["summary"], "real question")
        finally:
            os.unlink(path)

    def test_top_level_content_parsed(self):
        """Verify that top-level content supplies the first message and the session summary."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".jsonl", delete=False) as f:
            entries = [
                {"type": "user", "role": "user", "content": "top level content"},
                {"type": "assistant", "role": "assistant", "content": "reply"},
            ]
            for entry in entries:
                f.write(json.dumps(entry) + "\n")
            path = f.name

        try:
            result = recall.parse_claude_session(path)
            self.assertIsNotNone(result)
            metadata, messages = result
            self.assertEqual(len(messages), 2)
            self.assertEqual(messages[0][1], "top level content")
            self.assertEqual(metadata["summary"], "top level content")
        finally:
            os.unlink(path)


# ── Concurrent safety ─────────────────────────────────────────────────────────

class TestConcurrentSafety(unittest.TestCase):

    def test_begin_immediate_used(self):
        """Verify that the main function pattern uses BEGIN IMMEDIATE for writes."""
        import inspect
        source = inspect.getsource(recall.main)
        self.assertIn("BEGIN IMMEDIATE", source)


# ── ISO timestamp parsing ────────────────────────────────────────────────────

class TestParseIsoTimestamp(unittest.TestCase):

    def test_z_suffix(self):
        """Verify that an ISO timestamp ending in Z parses to an integer."""
        ts = recall.parse_iso_timestamp("2026-03-04T10:00:00.000Z")
        self.assertIsNotNone(ts)
        self.assertIsInstance(ts, int)

    def test_numeric_passthrough(self):
        """Verify that a numeric timestamp passes through unchanged."""
        self.assertEqual(recall.parse_iso_timestamp(1234567890000), 1234567890000)

    def test_none_returns_none(self):
        """Verify that parsing a missing timestamp returns None."""
        self.assertIsNone(recall.parse_iso_timestamp(None))

    def test_invalid_returns_none(self):
        """Verify that an invalid date string yields None."""
        self.assertIsNone(recall.parse_iso_timestamp("not a date"))


# ── Schema migration ─────────────────────────────────────────────────────────

class TestSchemaMigration(unittest.TestCase):

    def test_create_then_migrate_legacy_sessions(self):
        """Upgrade a pre-source table before creating indexes on new columns."""
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("CREATE TABLE sessions (session_id TEXT PRIMARY KEY, timestamp INTEGER)")
            conn.execute("INSERT INTO sessions VALUES ('legacy', 1)")
            recall.create_schema(conn)
            recall.migrate_schema(conn)
            self.assertEqual(conn.execute("SELECT source, is_subagent FROM sessions").fetchone(), ("claude", 0))
            indexes = {row[1] for row in conn.execute("PRAGMA index_list(sessions)")}
            self.assertTrue({"idx_sessions_source", "idx_sessions_subagent"} <= indexes)

    def test_schema_version_statement(self):
        """The literal user_version statement must set the declared schema version."""
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute(recall.SET_SCHEMA_VERSION)
            self.assertEqual(recall.get_db_schema_version(conn), recall.SCHEMA_VERSION)

    def test_migrate_adds_missing_columns(self):
        """Simulate an old schema without summary/subagent columns."""
        conn = sqlite3.connect(":memory:")
        conn.execute("""
            CREATE TABLE sessions (
                session_id TEXT PRIMARY KEY,
                source TEXT,
                file_path TEXT,
                project TEXT,
                slug TEXT,
                timestamp INTEGER,
                mtime REAL
            )
        """)
        conn.execute("""
            CREATE VIRTUAL TABLE messages USING fts5(
                session_id UNINDEXED, role, text, tokenize='porter unicode61'
            )
        """)

        # Should not raise
        recall.migrate_schema(conn)

        # Verify new columns exist
        conn.execute("SELECT summary, is_subagent, parent_session_id FROM sessions LIMIT 1")
        conn.close()


class TestDatabaseFiles(unittest.TestCase):
    """Run migration and CLI startup against isolated files."""

    def setUp(self):
        """Keep all database, source and legacy paths inside the test directory."""
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.old = home / "recall.db"
        self.db = home / "memex.db"
        self.stderr = self.enterContext(patch("sys.stderr", new_callable=io.StringIO))
        self.enterContext(patch("sys.argv", ["recall.py", "--list"]))
        self.enterContext(patch.object(Path, "home", return_value=home))
        self.enterContext(patch.multiple(recall, DB_PATH=self.db, CLAUDE_DIR=home,
                                       CLAUDE_PROJECTS_DIR=home / "projects", CODEX_SESSIONS_DIR=home / "sessions"))
        self.enterContext(patch.object(recall, "_run_query"))

    def _blocked(self):
        """A blocked CLI migration must be retryable without losing the legacy file."""
        self.assertEqual(recall.cli(), 1)
        self.assertTrue(self.old.exists())
        self.assertFalse(self.db.exists())
        self.assertIn(str(self.old), self.stderr.getvalue())
        self.assertIn("retry", self.stderr.getvalue().lower())

    def test_busy_reader_preserves_wal(self):
        """Keep the original file and both sidecars while a reader holds an old snapshot."""
        with closing(sqlite3.connect(self.old)) as writer, closing(sqlite3.connect(self.old)) as reader:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("CREATE TABLE data (value)")
            reader.execute("BEGIN")
            reader.execute("SELECT * FROM data").fetchall()
            writer.execute("INSERT INTO data VALUES (42)")
            writer.commit()
            wal = Path(str(self.old) + "-wal")
            before = wal.read_bytes()
            self._blocked()
            self.assertEqual(wal.read_bytes(), before)
            self.assertTrue(Path(str(self.old) + "-shm").exists())
            self.assertEqual(writer.execute("SELECT * FROM data").fetchone(), (42,))

    def test_checkpoint_busy_or_error(self):
        """Both a busy result and an exception must close SQLite and preserve sidecars."""
        extras = [Path(str(self.old) + suffix) for suffix in ("-wal", "-shm")]
        for error in (None, sqlite3.OperationalError("checkpoint failed")):
            with self.subTest(error=error), patch.object(sqlite3, "connect") as connect:
                self.old.touch()
                for extra in extras:
                    extra.write_bytes(b"keep")
                conn = connect.return_value
                conn.execute.return_value.fetchone.side_effect = [("ok",), error or (1, 2, 1)]
                self._blocked()
                self.assertIn("checkpoint failed" if error else "busy", self.stderr.getvalue())
                conn.close.assert_called_once()
                self.assertEqual([extra.read_bytes() for extra in extras], [b"keep", b"keep"])

    def test_corrupt_legacy_stays_put(self):
        """A corrupt DB must not shadow a future migration or be overwritten."""
        self.old.write_bytes(b"not a sqlite database")
        self._blocked()
        self.assertEqual(self.old.read_bytes(), b"not a sqlite database")

    def test_missing_checkpoint_control_stops_migration(self):
        """Do not open a WAL for recovery if closing might silently remove it."""
        self._legacy_wal()
        with patch.object(sqlite3, "SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE", None, create=True):
            self._blocked()
        self.assertIn("checkpoint control", self.stderr.getvalue())

    def _legacy_wal(self):
        """Snapshot a DB with a committed row present only in its WAL."""
        target = self.old
        source = self.old.with_name("source.db")
        with closing(sqlite3.connect(source)) as writer:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("CREATE TABLE data (value)")
            writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            writer.execute("INSERT INTO data VALUES (42)")
            writer.commit()
            target.write_bytes(source.read_bytes())
            Path(str(target) + "-wal").write_bytes(Path(str(source) + "-wal").read_bytes())

    def test_failed_checkpoint_does_not_checkpoint_on_close(self):
        """An SQLite error must leave the original WAL available for recovery."""
        self._legacy_wal()
        wal = Path(str(self.old) + "-wal")
        before = wal.read_bytes()

        def deny_checkpoint(action, name, value, db, trigger):
            """Fail the checkpoint on a real connection without affecting other statements."""
            if action == sqlite3.SQLITE_PRAGMA and name == "wal_checkpoint":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        conn = sqlite3.connect(self.old)
        conn.set_authorizer(deny_checkpoint)
        with patch.object(sqlite3, "connect", return_value=conn):
            self._blocked()
        self.assertEqual(wal.read_bytes(), before)
        with self.assertRaises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")

    def test_committed_wal_survives_move(self):
        """Migrate a snapshot containing a commit only in the WAL under a writer lock."""
        self._legacy_wal()
        link = os.link

        def check_lock(src, dst):
            """A second writer cannot commit between the checkpoint and the publication."""
            with closing(sqlite3.connect(self.old, timeout=0)) as other:
                with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                    other.execute("BEGIN IMMEDIATE")
            link(src, dst)

        with patch.object(os, "link", side_effect=check_lock) as move:
            recall.migrate_db_location()
            move.assert_called_once()
        self.assertFalse(self.old.exists())
        with closing(sqlite3.connect(self.db)) as migrated:
            self.assertEqual(migrated.execute("SELECT * FROM data").fetchall(), [(42,)])

    def test_open_legacy_handle_cannot_read_new_data(self):
        """The migrated database is a new private file, not the inode an earlier reader holds."""
        self._legacy_wal()
        self.old.chmod(0o644)
        with open(self.old, "rb") as reader:
            recall.migrate_db_location()
            with closing(sqlite3.connect(self.db)) as migrated:
                migrated.execute("INSERT INTO data VALUES ('new-transcript')")
                migrated.commit()
                migrated.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self.assertNotEqual(os.fstat(reader.fileno()).st_ino, self.db.stat().st_ino)
            self.assertNotIn(b"new-transcript", reader.read())
        self.assertIn(b"new-transcript", self.db.read_bytes())
        if os.name != "nt":
            self.assertEqual(self.db.stat().st_mode & 0o777, 0o600)

    def test_interrupted_removal_leaves_separate_files(self):
        """Stopping between publication and removal must not leave two names for one database."""
        self._legacy_wal()
        with patch.object(recall, "_publish_private_copy", wraps=recall._publish_private_copy) as publish, \
             patch.object(Path, "unlink", autospec=True, side_effect=self._interrupt_on_old(Path.unlink)):
            self.assertRaises(KeyboardInterrupt, recall.migrate_db_location)
            publish.assert_called_once()
        self.assertTrue(self.old.exists())
        self.assertFalse(self.old.samefile(self.db))
        self.assertEqual(self.db.stat().st_nlink, 1)
        with closing(sqlite3.connect(self.db)) as migrated:
            self.assertEqual(migrated.execute("SELECT * FROM data").fetchall(), [(42,)])

    def test_leftover_legacy_database_becomes_private(self):
        """The next start restricts a file that an interrupted move left behind, without changing or removing it."""
        self._legacy_wal()
        with patch.object(Path, "unlink", autospec=True, side_effect=self._interrupt_on_old(Path.unlink)):
            self.assertRaises(KeyboardInterrupt, recall.migrate_db_location)
        files = [self.old, *(Path(str(self.old) + suffix) for suffix in ("-wal", "-shm"))]
        for path in files:
            path.touch()
            path.chmod(0o644)
        before = [path.read_bytes() for path in files]
        self.stderr.truncate(0)
        recall.migrate_db_location()
        self.assertEqual([path.stat().st_mode & 0o777 for path in files], [0o600] * 3)
        self.assertEqual([path.read_bytes() for path in files], before)
        self.assertIn(f"{self.old} is an old index", self.stderr.getvalue())

    def test_leftover_that_cannot_be_secured_stops_startup(self):
        """Name the legacy file whose permissions cannot be changed."""
        self.db.touch()
        self.old.touch()
        with patch.object(os, "chmod", side_effect=OSError("denied")):
            self.assertRaisesRegex(recall.StartupError, f"{self.old}: denied", recall.migrate_db_location)

    def _legacy_files(self):
        """Return the legacy database and its sidecars, readable by other users."""
        files = [self.old, *(Path(str(self.old) + suffix) for suffix in ("-wal", "-shm", "-journal"))]
        for path in files:
            path.touch()
            path.chmod(0o644)
        return files

    def test_failed_move_makes_legacy_database_private(self):
        """A move that fails before publication restricts the legacy files and does not call them unused."""
        self._legacy_wal()
        files = self._legacy_files()
        with patch.object(recall, "_move_legacy_db", side_effect=sqlite3.OperationalError("locked")):
            self.assertRaisesRegex(recall.StartupError, "locked", recall.migrate_db_location)
        self.assertFalse(self.db.exists())
        self.assertEqual([path.stat().st_mode & 0o777 for path in files], [0o600] * 4)
        self.assertNotIn("no longer reads", self.stderr.getvalue())

    def test_unsecurable_legacy_database_stops_before_the_move(self):
        """Nothing moves while old transcripts may be readable by other users."""
        self._legacy_wal()
        with patch.object(recall, "_move_legacy_db") as move, \
             patch.object(os, "chmod", side_effect=PermissionError("denied")):
            self.assertRaisesRegex(recall.StartupError, "denied", recall.migrate_db_location)
        move.assert_not_called()

    def test_linked_legacy_database_becomes_private_and_is_named(self):
        """Moving a symbolic link leaves its target, which must be private and known to the user."""
        real = self.old.parent / "elsewhere" / "real.db"
        real.parent.mkdir()
        with patch.object(self, "old", real):
            self._legacy_wal()
            files = self._legacy_files()
        self.old.symlink_to(real)
        recall.migrate_db_location()
        self.assertFalse(self.old.is_symlink())
        self.assertTrue(real.exists())
        self.assertEqual({path.stat().st_mode & 0o777 for path in files if path.exists()}, {0o600})
        self.assertIn(f"{real} is an old index", self.stderr.getvalue())
        with closing(sqlite3.connect(self.db)) as migrated:
            self.assertEqual(migrated.execute("SELECT * FROM data").fetchall(), [(42,)])

    def test_sidecars_beside_a_linked_database_become_private(self):
        """SQLite writes the sidecars of a symbolic link beside its target."""
        with patch.object(self, "old", self.old.with_name("real.db")):
            files = self._legacy_files()
        self.db.touch()
        self.old.symlink_to(files[0])
        recall.migrate_db_location()
        self.assertEqual([path.stat().st_mode & 0o777 for path in files], [0o600] * 4)

    def test_hard_linked_legacy_sidecars_become_private(self):
        """A second name for the current database can have old sidecars of its own, but is no old index."""
        self.db.touch()
        files = self._legacy_files()
        self.old.unlink()
        os.link(self.db, self.old)
        recall.migrate_db_location()
        self.assertEqual([path.stat().st_mode & 0o777 for path in files], [0o600] * 4)
        self.assertEqual(self.stderr.getvalue(), "")

    def test_locked_database_ends_with_one_line(self):
        """A database that another process keeps locked is an error message, not a traceback."""
        recall._open_db().close()
        open_db = recall._open_db

        def open_without_wait():
            """Keep the test from waiting for the lock."""
            conn = open_db()
            conn.execute("PRAGMA busy_timeout = 0")
            return conn

        with closing(sqlite3.connect(self.db)) as writer, patch.object(recall, "_open_db", open_without_wait):
            writer.execute("BEGIN IMMEDIATE")
            self.assertEqual(recall.cli(), 1)
        self.assertEqual(self.stderr.getvalue(),
                         f"Error: cannot read or update the index {self.db}: database is locked\n")

    def test_query_error_ends_with_one_line(self):
        """A database error while searching is reported like one while indexing."""
        with patch.object(recall, "_run_query", side_effect=sqlite3.DatabaseError("malformed")):
            self.assertEqual(recall.cli(), 1)
        self.assertEqual(self.stderr.getvalue(), f"Error: cannot read or update the index {self.db}: malformed\n")

    def test_odd_transcript_lines_do_not_stop_indexing(self):
        """Skip lines that are no object and fields of a wrong type, and still index the rest."""
        good = {"claude": {"type": "user", "message": {"content": "kept"}},
                "codex": {"type": "response_item", "payload": {"role": "user", "content": "kept"}}}
        folders = {"claude": self.db.parent / "projects/-p", "codex": self.db.parent / "sessions/2026/01/01"}
        for source, folder in folders.items():
            folder.mkdir(parents=True)
            text = "\n".join([*ODD_LINES, json.dumps(good[source])])
            (folder / f"rollout-{source}.jsonl").write_text(text, encoding="utf-8")
        self.assertEqual(recall.cli(), 0, self.stderr.getvalue())
        with closing(sqlite3.connect(self.db)) as conn:
            rows = conn.execute("SELECT source, COUNT(*) FROM sessions JOIN messages USING (session_id) "
                                "WHERE text = 'kept' GROUP BY source ORDER BY source").fetchall()
        self.assertEqual(rows, [("claude", 1), ("codex", 1)])

    def test_legacy_database_removed_during_startup_is_no_error(self):
        """Another process may delete the legacy file at any step; its remaining sidecars become private."""
        self.db.touch()
        files = self._legacy_files()
        chmod = os.chmod

        def vanish(path, mode):
            """Delete the legacy database just before its permissions change."""
            if Path(path) == self.old:
                self.old.unlink(missing_ok=True)
            chmod(path, mode)

        with patch.object(os, "chmod", side_effect=vanish):
            recall.migrate_db_location()
        self.assertFalse(self.old.exists())
        self.assertEqual([path.stat().st_mode & 0o777 for path in files[1:]], [0o600] * 3)
        files[1].chmod(0o644)
        recall.migrate_db_location()
        self.assertEqual(files[1].stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.stderr.getvalue(), "")

    def test_missing_current_database_cannot_be_secured(self):
        """Only a legacy database may be missing."""
        self.assertRaisesRegex(recall.StartupError, "cannot secure", recall._secure_db_files, self.db)

    def test_no_leftover_notice_without_a_second_file(self):
        """Stay silent without a legacy file, or when its path is only a link to the current database."""
        self.db.touch()
        recall.migrate_db_location()
        self.old.symlink_to(self.db)
        recall.migrate_db_location()
        self.assertEqual(self.stderr.getvalue(), "")

    def _interrupt_on_old(self, unlink):
        """Return an unlink that stops the process when the old database would be removed."""
        def interrupt(path, missing_ok=False):
            """Remove any other file normally."""
            if path == self.old:
                raise KeyboardInterrupt
            unlink(path, missing_ok=missing_ok)
        return interrupt

    def test_existing_database_is_not_replaced(self):
        """A database that appears during the copy wins, and the old one and no temporary file stay."""
        self._legacy_wal()

        def appear(src, dst):
            """Simulate another process publishing first."""
            Path(dst).write_bytes(b"other")
            raise FileExistsError(dst)

        with patch.object(os, "link", side_effect=appear):
            recall.migrate_db_location()
        self.assertEqual(self.db.read_bytes(), b"other")
        self.assertTrue(self.old.exists())
        self.assertEqual(list(self.db.parent.glob("memex.db.*")), [])

    def test_filesystem_without_hard_links(self):
        """Block migration and explain how to move the database manually."""
        self._legacy_wal()

        def refuse_link(src, dst):
            """Leave temporary sidecars behind when publication fails."""
            for suffix in ("-wal", "-shm", "-journal"):
                Path(src + suffix).touch()
            raise PermissionError("link denied")

        with patch.object(os, "link", side_effect=refuse_link):
            self._blocked()
        message = self.stderr.getvalue()
        self.assertIn("link denied", message)
        self.assertIn("does not support hard links", message)
        self.assertIn("close all users", message.lower())
        self.assertIn(f"to {self.db} by hand", message)
        self.assertLess(message.index("chmod 600"), message.index("move it to"))
        self.assertEqual(list(self.db.parent.glob("memex.db.*")), [])

    def test_schema_failure_keeps_legacy_for_retry(self):
        """A failed upgrade must leave the original usable and the destination free."""
        self._legacy_wal()
        with patch.object(recall, "migrate_schema", side_effect=sqlite3.OperationalError("upgrade failed")):
            self._blocked()
        self.assertIn("upgrade failed", self.stderr.getvalue())
        self.assertEqual(list(self.db.parent.glob("memex.db.*")), [])
        self.assertEqual(recall.cli(), 0)
        self.assertFalse(self.old.exists())
        with closing(sqlite3.connect(self.db)) as migrated:
            self.assertEqual(migrated.execute("SELECT * FROM data").fetchall(), [(42,)])

    def _failed_publication(self, stage, cause):
        """Fail only the published database and retry with both files still present."""
        with closing(sqlite3.connect(self.old)) as legacy:
            legacy.execute("CREATE TABLE data (value)")
            legacy.execute("INSERT INTO data VALUES (42)")
            legacy.commit()
        before = self.old.read_bytes()
        connect = sqlite3.connect
        opened = []

        def open_file(path, **kwargs):
            """Keep the original and the temporary copy fully functional."""
            if str(path) != str(self.db):
                return connect(path, **kwargs)
            if stage == "open":
                raise sqlite3.OperationalError(cause)
            conn = connect(path, **kwargs)
            opened.append(conn)
            if stage == "wal":
                conn.set_authorizer(lambda action, name, *_: sqlite3.SQLITE_DENY
                                    if action == sqlite3.SQLITE_PRAGMA and name == "journal_mode"
                                    else sqlite3.SQLITE_OK)
            return conn

        with patch.object(sqlite3, "connect", side_effect=open_file), \
             patch.object(os, "chmod", wraps=os.chmod) as chmod:
            if stage == "chmod":
                chmod.side_effect = lambda path, mode: self._refuse_published(path, cause)
            self.assertEqual(recall.cli(), 1)
        for conn in opened:
            with self.assertRaises(sqlite3.ProgrammingError):
                conn.execute("SELECT 1")
        self.assertEqual(self.old.read_bytes(), before)
        self.assertTrue(self.db.is_file())
        for text in (str(self.old), str(self.db), "The old index is unchanged", cause,
                     "Fix the reported cause", f"run memex again to use {self.db}",
                     "Delete neither file while another memex may be running",
                     "still works with the older version"):
            self.assertIn(text, self.stderr.getvalue())
        with patch.object(recall, "_move_legacy_db") as move:
            self.assertEqual(recall.cli(), 0)
            move.assert_not_called()
        for path in (self.old, self.db):
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                self.assertEqual(db.execute("SELECT * FROM data").fetchall(), [(42,)])

    def _refuse_published(self, path, cause):
        """Refuse new permissions only for the published database."""
        if str(path) == str(self.db):
            raise PermissionError(cause)

    def test_published_open_failure(self):
        """Keep both files when the new path cannot be opened."""
        self._failed_publication("open", "open denied")

    def test_published_chmod_failure(self):
        """Include permission failures in the migration diagnostic."""
        self._failed_publication("chmod", "chmod denied")

    def test_published_wal_failure(self):
        """Keep the legacy index when WAL setup fails after linking."""
        self._failed_publication("wal", "not authorized")

    def test_validation_closes_before_legacy_removal(self):
        """Check startup, read and close under the old lock before unlinking."""
        self._legacy_wal()
        connect, unlink = sqlite3.connect, Path.unlink
        published, statements = [], []

        def observe_open(path, **kwargs):
            """Trace the published connection and check the legacy lock."""
            if str(path) == str(self.db):
                with closing(connect(self.old, timeout=0)) as writer:
                    with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                        writer.execute("BEGIN IMMEDIATE")
            conn = connect(path, **kwargs)
            if str(path) == str(self.db):
                published.append(conn)
                conn.set_trace_callback(statements.append)
            return conn

        def observe_unlink(path, **kwargs):
            """The last operation on the published file must have been a read."""
            if path == self.old:
                self.assertEqual(len(published), 1)
                self.assertIn("PRAGMA journal_mode=WAL", statements)
                self.assertTrue(statements[-1].startswith("SELECT"))
                with self.assertRaises(sqlite3.ProgrammingError):
                    published[0].execute("SELECT 1")
            unlink(path, **kwargs)

        with patch.object(sqlite3, "connect", side_effect=observe_open), \
             patch.object(Path, "unlink", autospec=True, side_effect=observe_unlink):
            recall.migrate_db_location()
        self.assertFalse(self.old.exists())

    def test_legacy_schema_is_current_at_publication(self):
        """Inspect the upgraded copy before the destination becomes visible."""
        with closing(sqlite3.connect(self.old)) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("CREATE TABLE sessions (session_id TEXT PRIMARY KEY, timestamp INTEGER)")
        link = os.link

        def publish(src, dst):
            """Check the committed version before linking the file."""
            self.assertFalse(Path(src + "-wal").exists())
            self.assertEqual(Path(src).read_bytes()[18:20], b"\x01\x01", "the copy must not be in WAL mode")
            self.assertEqual(recall.read_db_schema_version(Path(src)), recall.SCHEMA_VERSION)
            link(src, dst)

        with patch.object(os, "link", side_effect=publish):
            recall.migrate_db_location()
        self.assertEqual(recall.read_db_schema_version(self.db), recall.SCHEMA_VERSION)

    def test_nonempty_wal_after_move_is_kept(self):
        """Leave a nonempty sidecar at the legacy path for recovery."""
        with closing(sqlite3.connect(self.old)) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
        wal = Path(str(self.old) + "-wal")
        link = os.link

        def link_with_wal(src, dst):
            """Simulate a sidecar appearing while the file is moved."""
            link(src, dst)
            wal.write_bytes(b"keep")

        with patch.object(os, "link", side_effect=link_with_wal):
            recall.migrate_db_location()
        self.assertEqual(wal.read_bytes(), b"keep")

    @unittest.skipIf(os.name == "nt", "Windows chmod does not implement POSIX mode bits")
    def test_private_before_indexing(self):
        """New, existing and migrated databases and live sidecars must be private."""
        def check_modes(conn, force):
            """Observe all three files immediately before transcript writes."""
            for suffix in ("", "-wal", "-shm"):
                self.assertEqual(Path(str(self.db) + suffix).stat().st_mode & 0o777, 0o600)
            return 0, 0, 0, 0, 0

        with patch.object(recall, "index_sessions", side_effect=check_modes) as index:
            recall.main()
            with self.subTest(origin="existing"), closing(sqlite3.connect(self.db)) as other:
                other.execute("SELECT * FROM sessions").fetchall()
                for suffix in ("", "-wal", "-shm"):
                    Path(str(self.db) + suffix).chmod(0o644)
                recall.main()
            with self.subTest(origin="migrated"):
                self.db.rename(self.old)
                self.old.chmod(0o644)
                recall.main()
            self.assertEqual(index.call_count, 3)
            self.assertFalse(self.old.exists())

    def test_main_uses_busy_timeout(self):
        """Check startup overrides the connection's initial timeout before indexing."""
        conn = sqlite3.connect(self.db, timeout=0)

        def check_timeout(db, force):
            """Read the effective timeout on the indexing connection."""
            self.assertEqual(db.execute("PRAGMA busy_timeout").fetchone(), (5000,))
            return 0, 0, 0, 0, 0

        with patch.object(sqlite3, "connect", return_value=conn), \
             patch.object(recall, "index_sessions", side_effect=check_timeout) as index:
            recall.main()
            index.assert_called_once()

    def test_windows_stops_before_touching_a_database(self):
        """Refuse native Windows without creating, moving or indexing a database."""
        with patch.object(recall.sys, "platform", "win32"), \
             patch.object(recall, "migrate_db_location") as migrate, \
             patch.object(recall, "read_db_schema_version") as read_version, \
             patch.object(recall, "index_sessions") as index:
            for arguments in (sys.argv, ["recall.py", "--version"]):
                with self.subTest(arguments=arguments), patch.object(sys, "argv", arguments):
                    self.assertEqual(recall.cli(), 1)
        self.assertIn("native Windows", self.stderr.getvalue())
        self.assertFalse(self.db.exists())
        migrate.assert_not_called()
        read_version.assert_not_called()
        index.assert_not_called()

    def test_chmod_failure_stops_indexing(self):
        """Report permission failures and never pass transcripts to SQLite."""
        def deny(path, _mode):
            """Fail as chmod does: a missing file is reported as missing, not as denied."""
            os.stat(path)
            raise OSError("denied")

        with patch.object(os, "chmod", side_effect=deny), \
             patch.object(recall, "index_sessions", return_value=(0, 0, 0, 0, 0)) as index:
            self.assertEqual(recall.cli(), 1)
        self.assertIn(str(self.db), self.stderr.getvalue())
        self.assertIn("denied", self.stderr.getvalue())
        index.assert_not_called()


class TestVersionHelpers(unittest.TestCase):

    def test_git_lookup(self):
        """Use an absolute executable and skip the subprocess when git is missing."""
        for found in (None, "bin/git"):
            with self.subTest(found=found), patch("shutil.which", return_value=found) as which, \
                 patch.object(recall.subprocess, "check_output", return_value="abc\n") as run:
                self.assertEqual(recall.detect_commit_sha(), "abc" if found else "unknown")
                which.assert_called_once_with("git")
                if found:
                    self.assertEqual(run.call_args.args[0][0], os.path.abspath(found))
                else:
                    run.assert_not_called()

    def test_build_version_payload_without_db(self):
        """Verify that version output still includes the commit when the database is absent."""
        with patch.object(recall, "DB_PATH", Path("/srv/nonexistent-recall-db.sqlite")), \
             patch.object(recall, "detect_commit_sha", return_value="abc1234"):
            payload = recall.build_version_payload()
        self.assertEqual(payload["name"], "memex")
        self.assertEqual(payload["owner"], "awesome-skills")
        self.assertEqual(payload["version"], recall.SKILL_VERSION)
        self.assertEqual(payload["schema_version"], recall.SCHEMA_VERSION)
        self.assertEqual(payload["commit"], "abc1234")
        self.assertFalse(payload["db_exists"])
        self.assertIsNone(payload["db_schema_version"])

    def test_read_db_schema_version(self):
        """Verify that the reported schema version matches SQLite's user_version value."""
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = Path(f.name)
        try:
            conn = sqlite3.connect(str(db_path))
            conn.execute("PRAGMA user_version = 7")
            conn.commit()
            conn.close()
            self.assertEqual(recall.read_db_schema_version(db_path), 7)
        finally:
            if db_path.exists():
                db_path.unlink()


class TestDoctorPayload(DBTestCase):

    def test_doctor_payload_contains_expected_fields(self):
        """Verify that diagnostics include checks, index counts by source, and timestamps."""
        self._insert_session("s1", source="codex", summary="hello")
        self._insert_messages("s1", [("user", "hello")])
        payload = recall.build_doctor_payload(self.conn)
        self.assertEqual(payload["name"], "memex")
        self.assertIn("checks", payload)
        self.assertIn("index", payload)
        self.assertEqual(payload["index"]["total_sessions"], 1)
        self.assertEqual(payload["index"]["total_messages"], 1)
        self.assertEqual(payload["index"]["sessions_by_source"].get("codex"), 1)
        self.assertIn("latest_session_at", payload["index"])
        self.assertIn("latest_indexed_file_mtime", payload["index"])


class TestDoctorFixes(DBTestCase):

    def test_fix_indexes_when_empty(self):
        """Verify that repairing an empty index adds sessions and reports the actions taken."""
        with tempfile.TemporaryDirectory() as tmpdir:
            claude_dir = Path(tmpdir) / ".claude" / "projects"
            codex_dir = Path(tmpdir) / ".codex" / "sessions"
            claude_dir.mkdir(parents=True)
            codex_dir.mkdir(parents=True)

            session_path = claude_dir / "sample.jsonl"
            session_path.write_text(
                json.dumps(
                    {
                        "type": "user",
                        "role": "user",
                        "cwd": "/srv/demo",
                        "message": {"content": "hello"},
                        "timestamp": "2026-03-05T10:00:00Z",
                    }
                ) + "\n",
                encoding="utf-8",
            )

            with patch.object(recall, "CLAUDE_PROJECTS_DIR", claude_dir), patch.object(
                recall, "CODEX_SESSIONS_DIR", codex_dir
            ):
                payload = recall.build_doctor_payload(self.conn)
                actions = recall.apply_doctor_fixes(self.conn, payload)
                refreshed = recall.build_doctor_payload(self.conn, fix_applied=True, actions=actions)

            self.assertGreaterEqual(refreshed["index"]["total_sessions"], 1)
            self.assertTrue(refreshed["actions"])


# ── Recency ranking direction ─────────────────────────────────────────────

class TestRecencyRanking(DBTestCase):
    """Recent sessions must rank higher than older ones at equal BM25 relevance."""

    def test_recent_session_ranks_higher(self):
        """Verify that the newer session comes first when both messages match equally well."""
        now_ms = int(time.time() * 1000)
        old_ts = now_ms - 90 * 86_400_000  # 90 days ago
        new_ts = now_ms - 1 * 86_400_000   # 1 day ago

        self._insert_session("old-session", timestamp=old_ts)
        self._insert_messages("old-session", [("user", "websocket reconnect strategy")])
        self._insert_session("new-session", timestamp=new_ts)
        self._insert_messages("new-session", [("user", "websocket reconnect strategy")])

        results = recall.search(self.conn, "websocket reconnect", include_subagents=True)
        self.assertEqual(len(results), 2)
        # Recent session should appear first (lower blended rank)
        self.assertEqual(results[0][0], "new-session")
        self.assertEqual(results[1][0], "old-session")


# ── Incremental index: file update without dir mtime change ──────────────

class TestIncrementalIndexFileUpdate(DBTestCase):
    """Appended file content must be re-indexed even if directory mtime is unchanged."""

    def _session_file(self):
        """Create a session in an isolated source directory."""
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(recall, "CLAUDE_PROJECTS_DIR", root))
        self.enterContext(patch.object(recall, "CODEX_SESSIONS_DIR", root / "missing"))
        path = root / "pending.jsonl"
        path.touch()
        return path

    def test_empty_then_appended(self):
        """An empty file remains eligible without a directory timestamp change."""
        path = self._session_file()
        self.assertEqual(recall.index_sessions(self.conn)[2:4], (0, 0))
        with path.open("a") as stream:
            stream.write('{"type":"user","message":{"content":"eventual"}}\n')
        recall.index_sessions(self.conn)
        self.assertEqual([r.session_id for r in recall.search(self.conn, "eventual")], ["pending"])

    def test_unreadable_then_readable(self):
        """Retry an initially unreadable transcript without re-reading indexed siblings."""
        path = self._session_file()
        path.write_text('{"type":"user","message":{"content":"eventual"}}\n')
        with patch.object(recall, "parse_claude_session", return_value=None):
            recall.index_sessions(self.conn)
        self.assertEqual(recall.index_sessions(self.conn)[2:4], (1, 1))
        with patch.object(recall, "parse_claude_session") as parse:
            recall.index_sessions(self.conn)
            parse.assert_not_called()

    def test_parse_failure_preserves_rows_until_empty(self):
        """A failed parse keeps both tables intact, a successful empty parse clears both."""
        path = self._session_file()
        path.write_text('{"type":"user","message":{"content":"original"}}\n')
        recall.index_sessions(self.conn)
        path.write_text("")
        os.utime(path, (1, 1))
        for force in (False, True):
            with self.subTest(force=force), patch.object(recall, "parse_claude_session", return_value=None):
                self.assertEqual(recall.index_sessions(self.conn, force=force)[2:4], (1, 1))
                self.assertEqual([r.session_id for r in recall.search(self.conn, "original")], ["pending"])
        self.assertEqual(recall.index_sessions(self.conn)[2:4], (0, 0))

    def test_forced_reindex_keeps_every_file_of_a_shared_session(self):
        """Transcripts that share a session ID all survive repeated forced reindexing."""
        root = self._session_file().parent
        for folder, word in (("first", "alphaword"), ("second", "bravoword")):
            (root / folder).mkdir()
            (root / folder / "shared.jsonl").write_text(json.dumps({"type": "user", "message": {"content": word}}) + "\n")
        for _ in range(3):
            recall.index_sessions(self.conn, force=True)
            self.assertEqual(self._shared_words(), ["alphaword", "bravoword"])

    def _shared_session(self):
        """Index two transcripts with the same session ID and return their paths."""
        root = self._session_file().parent
        paths = []
        for folder, word in (("first", "alphaword"), ("second", "bravoword")):
            (root / folder).mkdir()
            paths.append(root / folder / "shared.jsonl")
            paths[-1].write_text(json.dumps({"type": "user", "message": {"content": word}}) + "\n")
        recall.index_sessions(self.conn, force=True)
        return paths

    def _shared_words(self):
        """Return the indexed messages of the shared session."""
        return [text for row_id, text in self.conn.execute("SELECT session_id, text FROM messages ORDER BY text")
                if recall.public_session_id(row_id) == "shared"]

    def _merge_as_older_version(self):
        """Give transcripts with one session ID a single row that names the last file, as older versions did."""
        rows = self.conn.execute("SELECT * FROM sessions ORDER BY file_path").fetchall()
        self.conn.execute("DELETE FROM sessions")
        for row_id, *rest in rows:
            session_id = recall.public_session_id(row_id)
            self.conn.execute("INSERT OR REPLACE INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (session_id, *rest))
            self.conn.execute("UPDATE messages SET session_id = ? WHERE session_id = ?", (session_id, row_id))
        self.conn.execute("DELETE FROM metadata WHERE key = '_row_per_file'")

    def _index_without(self, unreadable, force=False):
        """Index while one transcript cannot be read."""
        parsers = {name: getattr(recall, name) for name in ("parse_claude_session", "parse_codex_session")}

        def parse(name, path):
            """Fail for one transcript only."""
            return None if path == str(unreadable) else parsers[name](path)

        with patch.multiple(recall, **{name: partial(parse, name) for name in parsers}):
            recall.index_sessions(self.conn, force=force)

    @staticmethod
    def _append(path, word):
        """Add a message and move the file time forward."""
        with path.open("a") as handle:
            handle.write(json.dumps({"type": "user", "message": {"content": word}}) + "\n")
        later = path.stat().st_mtime + 10
        os.utime(path, (later, later))

    def test_unreadable_file_keeps_its_shared_session(self):
        """Neither kind of reindexing drops messages of a file that cannot be read, whichever file it is."""
        paths = self._shared_session()
        for unreadable in paths:
            for force in (True, False):
                with self.subTest(unreadable=unreadable.parent.name, force=force):
                    before = self._shared_words()
                    self._append(paths[unreadable == paths[0]], f"laterword{len(before)}")
                    expected = sorted([*before, f"laterword{len(before)}"])
                    for _ in range(2):  # The second run must not drop or repeat anything.
                        self._index_without(unreadable, force)
                        self.assertEqual(self._shared_words(), expected)
                    recall.index_sessions(self.conn)
                    self.assertEqual(self._shared_words(), expected)
                    paths_in_index = self.conn.execute("SELECT file_path FROM sessions ORDER BY file_path").fetchall()
                    self.assertEqual(paths_in_index, [(str(path),) for path in paths])

    def test_old_index_is_rebuilt_from_readable_files(self):
        """An old index cannot say which file wrote a message, so only files that can be read may fill the new one."""
        paths = self._shared_session()
        contents = [path.read_text() for path in paths]
        words = ["alphaword", "bravoword"]
        for unread, deleted in ((0, None), (1, None), (0, 1), (1, 0)):
            with self.subTest(unread=unread, deleted=deleted), patch("sys.stderr", new_callable=io.StringIO) as stderr:
                recall.index_sessions(self.conn, force=True)
                self._merge_as_older_version()
                if deleted is not None:
                    paths[deleted].unlink()
                kept = [words[1 - unread]] if deleted is None else []
                for _ in range(2):  # The second run is an ordinary one and must not repeat the warning.
                    self._index_without(paths[unread])
                    self.assertEqual(self._shared_words(), kept)
                self.assertEqual(stderr.getvalue().count("could not read 1 files or folders"), 1)
                self.assertIn(str(paths[unread]), stderr.getvalue())
                recall.index_sessions(self.conn)
                self.assertEqual(self._shared_words(), words if deleted is None else [words[unread]])
                for path, content in zip(paths, contents, strict=True):
                    path.write_text(content)

    def test_project_search_stays_in_the_project_of_each_file(self):
        """A shared session ID must not show one project's text in a search of another project."""
        paths = self._shared_session()
        for path in paths:
            path.write_text(json.dumps({"type": "user", "cwd": f"/srv/{path.parent.name}", "message": {
                "content": f"commonword {path.parent.name}word"}}) + "\n")
        recall.index_sessions(self.conn, force=True)
        for legacy in (False, True):
            if legacy:
                self._merge_as_older_version()
                recall.index_sessions(self.conn)
            for own, other in (("first", "second"), ("second", "first")):
                with self.subTest(legacy=legacy, project=own):
                    result, = recall.search(self.conn, "commonword", project=f"/srv/{own}")
                    self.assertIn(f"{own}word", result.excerpt)
                    self.assertEqual(result.file_path, str(paths[own == "second"]))
                    self.assertEqual(recall.result_to_dict(result)["session_id"], "shared")
                    self.assertEqual(recall.search(self.conn, f"{other}word", project=f"/srv/{own}"), [])

    def test_deleted_file_is_dropped_while_its_sibling_is_unreadable(self):
        """An unreadable transcript protects its own messages only."""
        paths = self._shared_session()
        content = paths[1].read_text()
        for force in (True, False):
            with self.subTest(force=force):
                paths[1].write_text(content)
                recall.index_sessions(self.conn, force=True)
                self.assertEqual(self._shared_words(), ["alphaword", "bravoword"])
                paths[1].unlink()
                self.assertEqual(recall.search(self.conn, "bravoword"), [])
                self.conn.execute("DELETE FROM metadata WHERE key LIKE '%prune%'")
                self._index_without(paths[0], force)
                self.assertEqual(self._shared_words(), ["alphaword"])

    def test_unlistable_folder_keeps_its_sessions(self):
        """A folder that cannot be listed says nothing about the transcripts inside it."""
        paths = self._shared_session()
        listed, real = [str(paths[0].parent)], os.scandir

        def scandir(path):
            """Refuse to list one folder."""
            if str(path) in listed:
                raise PermissionError(13, "Permission denied", str(path))
            return real(path)

        words = ["alphaword", "bravoword"]
        for legacy in (False, True):
            for folder, readable in ((paths[0].parent, words[1:]), (paths[1].parent, words[:1]), (paths[0].parent.parent, [])):
                with self.subTest(legacy=legacy, folder=folder.name):
                    if legacy:  # A rebuilt index lacks the folder until it can be listed.
                        self._merge_as_older_version()
                    listed[:] = [str(folder)]
                    with patch.object(os, "scandir", scandir), patch("sys.stderr", new_callable=io.StringIO) as stderr:
                        for force in (True, False):
                            recall.index_sessions(self.conn, force=force)
                            self.assertEqual(self._shared_words(), readable if legacy else words)
                    self.assertEqual(str(folder) in stderr.getvalue(), legacy)
                    recall.index_sessions(self.conn)
                    self.assertEqual(self._shared_words(), words)

    def test_only_a_missing_file_counts_as_deleted(self):
        """A closed folder hides nothing, whereas a missing file or parent does."""
        path = self._session_file()
        self.assertFalse(recall._file_missing(str(path)))
        self.assertTrue(recall._file_missing(str(path / "child")))
        self.assertTrue(recall._file_missing(str(path) + "x"))
        with patch.object(os, "stat", side_effect=PermissionError):
            self.assertFalse(recall._file_missing(str(path)))

    def test_changed_file_keeps_the_rest_of_its_session(self):
        """An update to one transcript neither drops nor repeats the messages of the other."""
        paths = self._shared_session()
        for number, path in enumerate(paths):
            self._append(path, f"laterword{number}")
            (path.parent / f"new{number}.jsonl").write_text("{}\n")  # The folder is scanned again.
            recall.index_sessions(self.conn)
            self.assertEqual(self._shared_words(),
                             ["alphaword", "bravoword", *(f"laterword{n}" for n in range(number + 1))])

    def test_removed_file_leaves_the_rest_of_its_session(self):
        """Pruning drops only the missing transcript, then the whole session."""
        paths = self._shared_session()
        paths[1].unlink()
        self.assertEqual(recall.prune_orphan_sessions(self.conn), 1)
        self.assertEqual(self._shared_words(), ["alphaword"])
        paths[0].unlink()
        self.assertEqual(recall.prune_orphan_sessions(self.conn), 1)
        self.assertEqual(self._shared_words(), [])

    def test_changed_session_id_moves_the_messages(self):
        """A Codex transcript that gains an ID leaves its old session and joins the other file's."""
        root = self._session_file().parent
        rows = [{"type": "session_meta", "payload": {"id": "joined"}},
                {"type": "response_item", "payload": {"role": "user", "content": [{"type": "input_text", "text": "x"}]}}]
        paths = [root / "rollout-a.jsonl", root / "rollout-b.jsonl"]
        with patch.object(recall, "CLAUDE_PROJECTS_DIR", root / "none"), patch.object(recall, "CODEX_SESSIONS_DIR", root):
            paths[0].write_text("".join(json.dumps(row) + "\n" for row in rows))
            paths[1].write_text(json.dumps(rows[1]) + "\n")
            recall.index_sessions(self.conn, force=True)

            def session_ids():
                """Return the public session ID of each message."""
                return sorted(recall.public_session_id(row_id)
                              for row_id, in self.conn.execute("SELECT session_id FROM messages"))

            self.assertEqual(session_ids(), ["joined", "rollout-b"])
            paths[1].write_text(paths[0].read_text())
            for force in (False, True, False):
                recall.index_sessions(self.conn, force=force)
                self.assertEqual(session_ids(), ["joined", "joined"])

    def test_appended_file_reindexed(self):
        """Verify that appended messages are indexed even when the directory time is unchanged."""
        with tempfile.TemporaryDirectory() as tmpdir:
            session_file = os.path.join(tmpdir, "test-session.jsonl")
            with open(session_file, "w") as f:
                f.write(json.dumps({
                    "type": "user", "role": "user",
                    "message": {"content": "initial message"},
                    "timestamp": "2026-03-04T10:00:00Z",
                }) + "\n")

            claude_dir = Path(tmpdir)
            with patch.object(recall, "CLAUDE_PROJECTS_DIR", claude_dir), \
                 patch.object(recall, "CODEX_SESSIONS_DIR", Path("/nonexistent")):
                # First full index
                recall.index_sessions(self.conn, force=True)
                msgs1 = self.conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]

                # Append new content — preserve dir mtime to simulate the bug
                dir_stat = os.stat(tmpdir)
                with open(session_file, "a") as f:
                    f.write(json.dumps({
                        "type": "assistant", "role": "assistant",
                        "message": {"content": "new assistant response"},
                        "timestamp": "2026-03-04T10:01:00Z",
                    }) + "\n")
                os.utime(tmpdir, (dir_stat.st_atime, dir_stat.st_mtime))

                # Incremental index should still detect the file change
                recall.index_sessions(self.conn, force=False)
                msgs2 = self.conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]

            self.assertGreater(msgs2, msgs1)


# ── List mode FTS fallback ───────────────────────────────────────────────

class TestListFTSFallback(DBTestCase):
    """--list with query should fall back to LIKE when FTS fails."""

    @patch("sys.stderr", new_callable=io.StringIO)
    def test_fts_error_falls_back_to_like(self, _mock_stderr):
        """Verify that listing finds the original term via LIKE after a full-text syntax error."""
        self._insert_session("s1", project="/test")
        self._insert_messages("s1", [("user", "deploy kubernetes cluster")])

        # Force FTS error by making sanitize_fts_query return invalid syntax
        with patch.object(recall, "sanitize_fts_query", return_value="NEAR(broken"):
            results = recall.list_sessions(
                self.conn, query="deploy", include_subagents=True,
            )
        # Should find the result via LIKE fallback instead of returning empty
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0][0], "s1")


# ── read_session.py noise filtering ──────────────────────────────────────

class TestReadSessionNoiseFiltering(unittest.TestCase):
    """read_session noise filter should use prefix matching, not substring."""

    def test_mention_of_marker_in_body_not_filtered(self):
        """User text that mentions a marker string mid-sentence should pass through."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".jsonl", delete=False) as f:
            f.write(json.dumps({
                "type": "user", "role": "user",
                "message": {"content": "Can you explain what <system-reminder> tags do?"},
            }) + "\n")
            path = f.name

        try:
            import importlib

            import read_session
            importlib.reload(read_session)
            messages = list(read_session.iter_messages(path))
            self.assertEqual(len(messages), 1)
        finally:
            os.unlink(path)

    def test_top_level_content_is_not_dropped(self):
        """Verify that the transcript reader preserves the role and text of top-level content."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".jsonl", delete=False) as f:
            f.write(json.dumps({
                "type": "user",
                "role": "user",
                "content": "top level content survives",
            }) + "\n")
            path = f.name

        try:
            import importlib

            import read_session
            importlib.reload(read_session)
            messages = list(read_session.iter_messages(path))
            self.assertEqual(messages, [("user", "top level content survives")])
        finally:
            os.unlink(path)

    def test_odd_lines_are_skipped(self):
        """Read past lines that are no object and fields of a wrong type, whichever format is detected."""
        import read_session
        kept = json.dumps({"role": "user", "content": "kept"})
        for first in ('{"message": 5}', '{"type": "session_meta"}'):
            with self.subTest(first=first), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "session.jsonl"
                path.write_text("\n".join([ODD_LINES[0], first, *ODD_LINES, kept]), encoding="utf-8")
                messages = list(read_session.iter_messages(path))
                self.assertEqual(messages[-1], ("user", "kept"))
                "".join(text for _, text in messages).encode("utf-8")

    def test_missing_transcript_ends_with_one_line(self):
        """Report a file that cannot be read without a traceback."""
        import read_session
        with tempfile.TemporaryDirectory() as folder, patch("sys.stderr", new_callable=io.StringIO) as stderr:
            path = Path(folder) / "gone.jsonl"
            with patch("sys.argv", ["read_session.py", str(path)]):
                self.assertEqual(read_session.main(), 1)
        self.assertEqual(stderr.getvalue(), f"Error: cannot read {path}: No such file or directory\n")


# ── Codex session parser ─────────────────────────────────────────────────

class TestCodexSessionParser(unittest.TestCase):

    def test_legacy_format_basic(self):
        """Parse legacy Codex format with flat {role, content} entries."""
        # Codex filenames start with "rollout-" — session_id override only triggers for this prefix
        tmpdir = tempfile.mkdtemp()
        path = os.path.join(tmpdir, "rollout-2026-03-04T10-00-00-aabbccdd.jsonl")
        try:
            with open(path, "w") as f:
                entries = [
                    {"id": "sess-legacy", "instructions": "You are helpful"},
                    {"role": "user", "content": "hello codex"},
                    {"role": "assistant", "content": "hi there"},
                ]
                for entry in entries:
                    f.write(json.dumps(entry) + "\n")

            result = recall.parse_codex_session(path)
            self.assertIsNotNone(result)
            metadata, messages = result
            self.assertEqual(metadata["source"], "codex")
            self.assertEqual(metadata["session_id"], "sess-legacy")
            self.assertEqual(len(messages), 2)
            self.assertEqual(metadata["summary"], "hello codex")
        finally:
            os.unlink(path)
            os.rmdir(tmpdir)

    def test_current_format_basic(self):
        """Parse current Codex format with wrapped {type, payload} entries."""
        tmpdir = tempfile.mkdtemp()
        path = os.path.join(tmpdir, "rollout-2026-03-04T10-00-00-11223344.jsonl")
        try:
            with open(path, "w") as f:
                entries = [
                    {"timestamp": "2026-03-04T10:00:00Z", "type": "session_meta",
                     "payload": {"id": "my-session", "cwd": "/srv/test"}},
                    {"timestamp": "2026-03-04T10:00:01Z", "type": "response_item",
                     "payload": {"role": "user", "content": "hello"}},
                    {"timestamp": "2026-03-04T10:00:02Z", "type": "response_item",
                     "payload": {"role": "assistant", "content": "world"}},
                ]
                for entry in entries:
                    f.write(json.dumps(entry) + "\n")

            result = recall.parse_codex_session(path)
            self.assertIsNotNone(result)
            metadata, messages = result
            self.assertEqual(metadata["source"], "codex")
            self.assertEqual(metadata["session_id"], "my-session")
            self.assertEqual(metadata["project"], recall.normalize_project_path("/srv/test"))
            self.assertEqual(len(messages), 2)
            self.assertEqual(metadata["summary"], "hello")
        finally:
            os.unlink(path)
            os.rmdir(tmpdir)

    def test_state_records_skipped(self):
        """Legacy state snapshots should be ignored."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".jsonl", delete=False) as f:
            entries = [
                {"record_type": "state", "data": "snapshot"},
                {"role": "user", "content": "actual message"},
            ]
            for entry in entries:
                f.write(json.dumps(entry) + "\n")
            path = f.name

        try:
            result = recall.parse_codex_session(path)
            self.assertIsNotNone(result)
            metadata, messages = result
            self.assertEqual(len(messages), 1)
            self.assertEqual(messages[0][1], "actual message")
        finally:
            os.unlink(path)

    def test_noise_filtered(self):
        """System noise should be filtered from Codex sessions."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".jsonl", delete=False) as f:
            entries = [
                {"role": "user", "content": "<system-reminder>noise"},
                {"role": "user", "content": "real question"},
            ]
            for entry in entries:
                f.write(json.dumps(entry) + "\n")
            path = f.name

        try:
            result = recall.parse_codex_session(path)
            metadata, messages = result
            self.assertEqual(len(messages), 1)
            self.assertEqual(messages[0][1], "real question")
            self.assertEqual(metadata["summary"], "real question")
        finally:
            os.unlink(path)

    def test_event_msg_and_turn_context_skipped(self):
        """Current format event_msg and turn_context entries should be skipped."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".jsonl", delete=False) as f:
            entries = [
                {"timestamp": "2026-03-04T10:00:00Z", "type": "event_msg", "payload": {}},
                {"timestamp": "2026-03-04T10:00:01Z", "type": "turn_context", "payload": {}},
                {"timestamp": "2026-03-04T10:00:02Z", "type": "response_item",
                 "payload": {"role": "user", "content": "hello"}},
            ]
            for entry in entries:
                f.write(json.dumps(entry) + "\n")
            path = f.name

        try:
            result = recall.parse_codex_session(path)
            metadata, messages = result
            self.assertEqual(len(messages), 1)
        finally:
            os.unlink(path)

    def test_timestamp_extracted(self):
        """Earliest timestamp should be captured from entries."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".jsonl", delete=False) as f:
            entries = [
                {"timestamp": "2026-03-04T12:00:00Z", "type": "response_item",
                 "payload": {"role": "user", "content": "later"}},
                {"timestamp": "2026-03-04T10:00:00Z", "type": "response_item",
                 "payload": {"role": "user", "content": "earlier"}},
            ]
            for entry in entries:
                f.write(json.dumps(entry) + "\n")
            path = f.name

        try:
            result = recall.parse_codex_session(path)
            metadata, messages = result
            self.assertIsNotNone(metadata["timestamp"])
            # Earlier timestamp should be selected
            earlier_ts = recall.parse_iso_timestamp("2026-03-04T10:00:00Z")
            self.assertEqual(metadata["timestamp"], earlier_ts)
        finally:
            os.unlink(path)


# ── CLI end-to-end ───────────────────────────────────────────────────────

class TestCLIEndToEnd(DBTestCase):
    """End-to-end tests for CLI output formats and behavior."""

    def test_search_returns_results(self):
        """Verify that searching for an indexed word returns the matching session first."""
        self._insert_session("s1", project="/test/proj", summary="hello world")
        self._insert_messages("s1", [("user", "hello world search term")])

        results = recall.search(self.conn, "hello", include_subagents=True)
        self.assertGreaterEqual(len(results), 1)
        self.assertEqual(results[0][0], "s1")

    def test_json_result_has_all_fields(self):
        """Verify that results include session details, rank, parent ID, and a resume command."""
        self._insert_session("s1", project="/test", source="claude", summary="test summary")
        self._insert_messages("s1", [("user", "hello search term")])

        results = recall.search(self.conn, "hello", include_subagents=True)
        self.assertGreaterEqual(len(results), 1)

        display_slugs = recall.deduplicate_slugs(results)
        result_dict = recall.result_to_dict(results[0], display_slugs.get(results[0][0]))

        expected_fields = [
            "session_id", "source", "file_path", "project", "slug",
            "timestamp", "date", "summary", "excerpt", "rank",
            "is_subagent", "parent_session_id", "resume_command",
        ]
        for field in expected_fields:
            self.assertIn(field, result_dict, f"Missing field: {field}")

    def test_list_with_offset_pagination(self):
        """Verify that consecutive two-session list pages are full and share no session IDs."""
        for i in range(5):
            ts = int(time.time() * 1000) - i * 86_400_000
            self._insert_session(f"s{i}", timestamp=ts)
            self._insert_messages(f"s{i}", [("user", f"message {i}")])

        page1 = recall.list_sessions(self.conn, limit=2, offset=0, include_subagents=True)
        page2 = recall.list_sessions(self.conn, limit=2, offset=2, include_subagents=True)

        self.assertEqual(len(page1), 2)
        self.assertEqual(len(page2), 2)
        ids1 = {r[0] for r in page1}
        ids2 = {r[0] for r in page2}
        self.assertEqual(len(ids1 & ids2), 0)

    def test_doctor_payload_has_suggestions(self):
        """Verify that diagnostics recommend reindexing when the index is empty."""
        payload = recall.build_doctor_payload(self.conn)
        self.assertIn("suggestions", payload)
        # Empty index should suggest reindex
        self.assertTrue(any("reindex" in s.lower() for s in payload["suggestions"]))


# ── Search offset ────────────────────────────────────────────────────────

class TestQuerySnapshot(unittest.TestCase):
    """Refresh the index from a second connection in the middle of a query."""

    def test_refresh_between_reads_stays_out_of_the_result(self):
        """A session that moves to another project must not appear in a search of its old project."""
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "memex.db"
        with patch.object(recall, "DB_PATH", path):
            conn, other = self.enterContext(closing(recall._open_db())), self.enterContext(closing(recall._open_db()))
        self._replace(conn, "/srv/first", "commonword firstword")
        ranked_page = recall._ranked_page

        def refresh(*args):
            """Commit the replacement after the filter matched and before the metadata is read."""
            self._replace(other, "/srv/second", "commonword secondword")
            return ranked_page(*args)

        args = argparse.Namespace(list=False, query="commonword", project="/srv/first", days=None, source=None,
                                  limit=10, offset=0)
        with patch.object(recall, "_ranked_page", side_effect=refresh):
            result, = recall._read_results(conn, args, False)
        self.assertEqual(result.project, "/srv/first")
        self.assertIn("firstword", result.excerpt)
        self.assertFalse(conn.in_transaction)
        self.assertEqual(recall._read_results(conn, args, False), [])

    def _replace(self, conn, project, text):
        """Store one session in the given project, as a refresh does."""
        conn.execute("DELETE FROM messages")
        conn.execute("INSERT OR REPLACE INTO sessions (session_id, source, file_path, project, slug, timestamp, mtime) "
                     "VALUES ('shared', 'claude', '', ?, 's', ?, 0)", (project, int(time.time() * 1000)))
        conn.execute("INSERT INTO messages (session_id, role, text) VALUES ('shared', 'user', ?)", (text,))
        conn.commit()


class TestSearchOffset(DBTestCase):
    """search() should support offset for pagination."""

    def test_fixed_fts_filters(self):
        """Filter values change bindings only, and the plan starts with the FTS index."""
        _, plain, _ = recall._build_fts_query("word", None, None, None, True)
        _, filtered, params = recall._build_fts_query("word", "/a", 1, "claude", False)
        self.assertEqual(plain, filtered)
        plan = self.conn.execute("EXPLAIN QUERY PLAN " + filtered, params).fetchall()
        self.assertIn("VIRTUAL TABLE INDEX", plan[0][3], plan)

    def test_search_offset_skips_top_results(self):
        """Verify that an offset of two returns the third through fifth matches in order."""
        now_ms = int(time.time() * 1000)
        for i in range(5):
            ts = now_ms - i * 86_400_000
            self._insert_session(f"s{i}", timestamp=ts)
            self._insert_messages(f"s{i}", [("user", "common search keyword")])

        all_results = recall.search(
            self.conn, "common search keyword", limit=5, include_subagents=True,
        )
        offset_results = recall.search(
            self.conn, "common search keyword", limit=3, offset=2, include_subagents=True,
        )

        self.assertEqual(len(offset_results), 3)
        # offset=2 results should match all_results[2:5]
        all_ids = [r[0] for r in all_results]
        offset_ids = [r[0] for r in offset_results]
        self.assertEqual(offset_ids, all_ids[2:5])


# ── Version consistency ──────────────────────────────────────────────────

class TestVersionConsistency(unittest.TestCase):
    """Verify version strings are consistent across files."""

    def test_documented_not_query(self):
        """Every documented NOT expression must be valid binary FTS5 syntax."""
        content = (Path(SCRIPTS_DIR).parent / "SKILL.md").read_text(encoding="utf-8")
        queries = re.findall(r"`([^`\n]*\bNOT\b[^`\n]*)`", content)
        self.assertIn("rust NOT deprecated", queries)
        with closing(sqlite3.connect(":memory:")) as conn:
            recall.create_schema(conn)
            for query in queries:
                conn.execute("SELECT rowid FROM messages WHERE messages MATCH ?", (query,)).fetchall()

    def test_unique_list_helpers(self):
        """Each nested function in list_sessions has a distinct name."""
        nodes = ast.walk(ast.parse(inspect.getsource(recall.list_sessions)))
        names = [node.name for node in nodes if isinstance(node, ast.FunctionDef)]
        self.assertEqual(len(names), len(set(names)))

    def test_parameter_counts(self):
        """Keep both the fallback and its session fixture within the parameter budget."""
        for func in (recall.search_cjk_fallback, DBTestCase._insert_session):
            with self.subTest(name=func.__name__):
                self.assertLessEqual(len(inspect.signature(func).parameters), 8)

    def test_skill_md_matches_recall_version(self):
        """Verify that the version in SKILL.md matches the recall module's skill version."""
        skill_md = Path(__file__).resolve().parent.parent / "SKILL.md"
        content = skill_md.read_text(encoding="utf-8")
        import re
        match = re.search(r'version:\s*"([^"]+)"', content)
        self.assertIsNotNone(match, "Could not find version in SKILL.md")
        self.assertEqual(match.group(1), recall.SKILL_VERSION)


# ── Fallback pagination ──────────────────────────────────────────────────

class TestFallbackPagination(DBTestCase):
    """Verify offset is correctly applied through fallback search paths."""

    def test_bound_batch_sizes(self):
        """Batch and term counts must not inflate SQLite's variable count."""
        for i in range(24):
            self._insert_session(str(i))
            self._insert_messages(str(i), [("user", "讨论数据库迁移 postgres")])
        self.conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 16)
        for find, query in ((recall.search, "postgres"), (recall.search_like_fallback, "postgres"),
                            (recall.search_cjk_fallback, "数据库")):
            with self.subTest(path=find.__name__):
                self.assertEqual(len(find(self.conn, query, limit=24)), 24)

    def test_like_fallback_with_offset(self):
        """Verify that consecutive LIKE fallback pages each have two hits with no overlap."""
        for i in range(5):
            ts = int(time.time() * 1000) - i * 86_400_000
            self._insert_session(f"s{i}", timestamp=ts)
            self._insert_messages(f"s{i}", [("user", f"unique-special-term item {i}")])

        page1 = recall.search_like_fallback(
            self.conn, "unique-special-term", limit=2, offset=0, include_subagents=True,
        )
        page2 = recall.search_like_fallback(
            self.conn, "unique-special-term", limit=2, offset=2, include_subagents=True,
        )
        self.assertEqual(len(page1), 2)
        self.assertEqual(len(page2), 2)
        ids1 = {r[0] for r in page1}
        ids2 = {r[0] for r in page2}
        self.assertEqual(len(ids1 & ids2), 0, "Pages should not overlap")

    def test_cjk_fallback_with_offset(self):
        """Verify that consecutive CJK fallback pages each have two hits with no overlap."""
        for i in range(5):
            ts = int(time.time() * 1000) - i * 86_400_000
            self._insert_session(f"s{i}", timestamp=ts)
            self._insert_messages(f"s{i}", [("user", f"讨论数据库迁移策略 第{i}次")])

        page1 = recall.search_cjk_fallback(
            self.conn, "数据库", limit=2, offset=0, include_subagents=True,
        )
        page2 = recall.search_cjk_fallback(
            self.conn, "数据库", limit=2, offset=2, include_subagents=True,
        )
        self.assertEqual(len(page1), 2)
        self.assertEqual(len(page2), 2)
        ids1 = {r[0] for r in page1}
        ids2 = {r[0] for r in page2}
        self.assertEqual(len(ids1 & ids2), 0, "Pages should not overlap")


# ── Project path inference with dashes ────────────────────────────────────

class TestInferProjectDash(unittest.TestCase):
    """Verify project path inference handles dashes in directory names."""

    def test_project_name_with_dash(self):
        """Dashes in the last path segment should be preserved when the dir exists."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_dir = os.path.join(tmpdir, "my-project")
            os.makedirs(project_dir)
            real_project = os.path.realpath(project_dir)
            encoded = real_project.lstrip("/").replace("/", "-")
            file_path = f"/x/.claude/projects/-{encoded}/session.jsonl"
            result = recall.infer_project_from_path(file_path)
            self.assertEqual(result, real_project)

    def test_naive_fallback_when_path_absent(self):
        """When no directories exist to validate, fall back to naive slash decode."""
        path = "/Users/test/.claude/projects/-Users-test-myproject/session.jsonl"
        # Should still produce /Users/test/myproject (same as before)
        self.assertEqual(recall.infer_project_from_path(path), "/Users/test/myproject")

    def test_multiple_dashed_segments(self):
        """Multiple directory levels with dashes should all be preserved."""
        with tempfile.TemporaryDirectory() as tmpdir:
            nested = os.path.join(tmpdir, "my-org", "my-project")
            os.makedirs(nested)
            real_path = os.path.realpath(nested)
            encoded = real_path.lstrip("/").replace("/", "-")
            file_path = f"/x/.claude/projects/-{encoded}/session.jsonl"
            result = recall.infer_project_from_path(file_path)
            self.assertEqual(result, real_path)

    def test_ambiguous_path_prefers_more_segments(self):
        """When both /a/b-c and /a/b/c exist, prefer /a/b/c (more segments)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Create both ambiguous paths
            os.makedirs(os.path.join(tmpdir, "a", "b-c"))
            os.makedirs(os.path.join(tmpdir, "a", "b", "c"))
            real_abc = os.path.realpath(os.path.join(tmpdir, "a", "b", "c"))
            # Both paths produce the same encoding: tmpdir-a-b-c
            encoded = real_abc.lstrip("/").replace("/", "-")
            file_path = f"/x/.claude/projects/-{encoded}/session.jsonl"
            result = recall.infer_project_from_path(file_path)
            self.assertEqual(result, real_abc, "Should prefer /a/b/c over /a/b-c")

    def test_ambiguous_path_inherent_limitation(self):
        """Encoding is lossy: /a-b/c and /a/b/c both encode to a-b-c.

        When both exist, shortest-match-first always picks /a/b/c.
        This is a known limitation — cwd-based inference (the primary path)
        avoids this entirely.
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            os.makedirs(os.path.join(tmpdir, "a-b", "c"))
            os.makedirs(os.path.join(tmpdir, "a", "b", "c"))
            # The real path was /a-b/c, but encoding is identical to /a/b/c
            real_ab_c = os.path.realpath(os.path.join(tmpdir, "a-b", "c"))
            encoded = real_ab_c.lstrip("/").replace("/", "-")
            file_path = f"/x/.claude/projects/-{encoded}/session.jsonl"
            result = recall.infer_project_from_path(file_path)
            # Shortest-match-first picks /a/b/c — this is the known tradeoff
            expected = os.path.realpath(os.path.join(tmpdir, "a", "b", "c"))
            self.assertEqual(result, expected)


# ── Prune orphan rate-limiting ────────────────────────────────────────────

class TestPruneOrphanRateLimit(DBTestCase):
    """Orphan pruning rate-limiting in index_sessions, direct prune always works."""

    def test_direct_prune_always_works(self):
        """prune_orphan_sessions always scans regardless of rate-limit state."""
        # First call — records timestamp
        recall.prune_orphan_sessions(self.conn)

        # Insert an orphan immediately after
        self.conn.execute(
            "INSERT INTO sessions (session_id, file_path, source, timestamp) VALUES (?, ?, ?, ?)",
            ("orphan1", "/nonexistent/file.jsonl", "claude", 1000),
        )
        self.conn.commit()

        # Direct prune should always remove orphans (no rate-limiting)
        result = recall.prune_orphan_sessions(self.conn)
        self.assertEqual(result, 1)
        count = self.conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
        self.assertEqual(count, 0)

    def test_index_sessions_skips_prune_within_interval(self):
        """index_sessions rate-limits prune via _should_skip_prune."""
        # Record a recent prune timestamp
        recall._record_prune_timestamp(self.conn)
        self.conn.commit()

        # _should_skip_prune should return True
        self.assertTrue(recall._should_skip_prune(self.conn))

    def test_index_sessions_allows_prune_after_interval(self):
        """_should_skip_prune returns False after interval expires."""
        past = time.time() - recall._PRUNE_INTERVAL_SECONDS - 1
        self.conn.execute(
            "INSERT OR REPLACE INTO metadata (key, value) VALUES ('_prune_last_run', ?)",
            (str(past),),
        )
        self.conn.commit()

        self.assertFalse(recall._should_skip_prune(self.conn))

    def test_corrupted_metadata_does_not_crash(self):
        """Non-numeric _prune_last_run value should not raise."""
        self.conn.execute(
            "INSERT OR REPLACE INTO metadata (key, value) VALUES ('_prune_last_run', 'oops')",
        )
        self.conn.commit()
        # Should return False (proceed with prune), not raise ValueError
        self.assertFalse(recall._should_skip_prune(self.conn))


# ── Doctor --fix with stale checkpoints ───────────────────────────────────

class TestDoctorFixForceReindex(DBTestCase):
    """doctor --fix should force-rebuild even when dir checkpoints exist."""

    def test_fix_clears_checkpoints_on_empty_index(self):
        """Verify that repair repopulates an empty index despite a stale directory checkpoint."""
        with tempfile.TemporaryDirectory() as tmpdir:
            claude_dir = Path(tmpdir)
            codex_dir = Path("/nonexistent")

            session_path = os.path.join(tmpdir, "session.jsonl")
            with open(session_path, "w") as f:
                f.write(json.dumps({
                    "type": "user", "role": "user",
                    "cwd": "/srv/demo",
                    "message": {"content": "hello"},
                    "timestamp": "2026-03-05T10:00:00Z",
                }) + "\n")

            # Plant a stale checkpoint — would cause incremental index to skip
            self.conn.execute(
                "INSERT INTO dir_checkpoints (dir_path, mtime) VALUES (?, ?)",
                (tmpdir, os.path.getmtime(tmpdir)),
            )
            self.conn.commit()

            with patch.object(recall, "CLAUDE_PROJECTS_DIR", claude_dir), \
                 patch.object(recall, "CODEX_SESSIONS_DIR", codex_dir):
                payload = recall.build_doctor_payload(self.conn)
                actions = recall.apply_doctor_fixes(self.conn, payload)
                refreshed = recall.build_doctor_payload(
                    self.conn, fix_applied=True, actions=actions,
                )

            self.assertGreaterEqual(refreshed["index"]["total_sessions"], 1)


# ── CJK fallback ranking ─────────────────────────────────────────────────

class TestCJKFallbackRecencyRanking(DBTestCase):
    """CJK fallback ranks should be negative so they interleave with FTS results."""

    def test_cjk_fallback_ranks_are_negative(self):
        """Verify that the CJK fallback assigns a negative rank to a matching session."""
        now_ms = int(time.time() * 1000)
        self._insert_session("s1", timestamp=now_ms - 1 * 86_400_000)
        self._insert_messages("s1", [("user", "数据库迁移问题")])

        results = recall.search_cjk_fallback(self.conn, "数据库迁移", limit=10)
        self.assertEqual(len(results), 1)
        self.assertLess(results[0].rank, 0.0,
                        f"CJK fallback rank should be negative, got {results[0].rank}")

    def test_recent_session_ranks_higher(self):
        """Verify that the CJK fallback gives the newer match a lower numeric rank."""
        now_ms = int(time.time() * 1000)
        self._insert_session("old", timestamp=now_ms - 90 * 86_400_000)
        self._insert_messages("old", [("user", "数据库迁移问题")])
        self._insert_session("new", timestamp=now_ms - 1 * 86_400_000)
        self._insert_messages("new", [("user", "数据库迁移方案")])

        results = recall.search_cjk_fallback(self.conn, "数据库迁移", limit=10)
        self.assertEqual(len(results), 2)
        ranks = {r.session_id: r.rank for r in results}
        self.assertLess(ranks["new"], ranks["old"])


# ── search() CJK integration ────────────────────────────────────────────

class TestSearchCJKFallbackIntegration(DBTestCase):
    """search() should automatically try CJK fallback when FTS returns empty."""

    def test_search_returns_cjk_results_directly(self):
        """Verify that search finds a Chinese phrase embedded in a longer message."""
        now_ms = int(time.time() * 1000)
        self._insert_session("s1", timestamp=now_ms)
        self._insert_messages("s1", [("user", "讨论数据库迁移方案")])

        results = recall.search(self.conn, "数据库迁移", limit=10)
        self.assertGreaterEqual(len(results), 1)
        self.assertEqual(results[0].session_id, "s1")

    def test_search_returns_japanese_results_via_fallback(self):
        """Verify that search finds a katakana term within a Japanese message."""
        now_ms = int(time.time() * 1000)
        self._insert_session("s1", timestamp=now_ms)
        self._insert_messages("s1", [("user", "カタカナ検索の話")])

        results = recall.search(self.conn, "カタカナ", limit=10)
        self.assertGreaterEqual(len(results), 1)
        self.assertEqual(results[0].session_id, "s1")


    def assert_pages_match_one_long_page(self, count, limit=2, query="数据库"):
        """Check that short pages list the same sessions in the same order as one page that holds them all."""
        whole = [row.session_id for row in recall.search(self.conn, query, limit=count)]
        paged = [row.session_id for offset in range(0, count + limit, limit)
                 for row in recall.search(self.conn, query, limit=limit, offset=offset)]
        self.assertEqual(sorted(whole), sorted(f"s{i}" for i in range(count)))
        self.assertEqual(paged, whole)

    def test_pages_cover_full_text_and_substring_matches_once(self):
        """Verify that paging over both kinds of match neither skips nor repeats a session."""
        now_ms = int(time.time() * 1000)
        for i, text in enumerate(("数据库 迁移", "讨论数据库迁移", "数据库 索引", "关于数据库", "数据库 备份", "修复数据库", "优化数据库")):
            self._insert_session(f"s{i}", timestamp=now_ms - i * 86_400_000)
            self._insert_messages(f"s{i}", [("user", text)])
        self.assert_pages_match_one_long_page(7)

    def test_pages_keep_their_order_if_recency_reorders_many_matches(self):
        """Verify that a recent session with a weak match keeps its place on every page, in any script."""
        now_ms = int(time.time() * 1000)
        for i in range(20):
            self._insert_session(f"s{i}", timestamp=now_ms - (0 if i == 19 else 400) * 86_400_000)
            self._insert_messages(f"s{i}", [("user", "数据库 deploy " + "填充 " * (12 if i == 19 else 10))])
        for query in ("数据库", "deploy", "deploy OR missing"):
            with self.subTest(query=query):
                self.assert_pages_match_one_long_page(20, query=query)


# ── Deleted file filtering ──────────────────────────────────────────────

class TestListFilterDeletedFiles(DBTestCase):
    """list_sessions() should exclude sessions whose source file no longer exists."""

    def test_list_excludes_deleted_file(self):
        """Verify that listing excludes missing files but keeps sessions with no recorded path."""
        import tempfile
        now_ms = int(time.time() * 1000)

        with tempfile.NamedTemporaryFile(suffix=".jsonl", delete=False) as f:
            existing_path = f.name
            f.write(b'{"type":"human","message":{"content":"hello"}}\n')

        self._insert_session("s1", timestamp=now_ms, file_path=existing_path)
        self._insert_messages("s1", [("user", "existing session")])
        self._insert_session("s2", timestamp=now_ms - 1000, file_path="/nonexistent/fake.jsonl")
        self._insert_messages("s2", [("user", "deleted session")])
        self._insert_session("s3", timestamp=now_ms - 2000, file_path="")
        self._insert_messages("s3", [("user", "no path session")])

        results = recall.list_sessions(self.conn, limit=10)
        session_ids = [r.session_id for r in results]
        self.assertIn("s1", session_ids)
        self.assertNotIn("s2", session_ids)
        self.assertIn("s3", session_ids)

        os.unlink(existing_path)

    def test_list_backfills_page_after_deleted_rows(self):
        """Verify that listing fills the page in recency order after skipping a missing file."""
        now_ms = int(time.time() * 1000)
        self._insert_session("gone", timestamp=now_ms + 3000, file_path="/nonexistent/gone.jsonl")
        self._insert_messages("gone", [("user", "deleted session")])
        self._insert_session("live1", timestamp=now_ms + 2000, file_path="")
        self._insert_messages("live1", [("user", "live session 1")])
        self._insert_session("live2", timestamp=now_ms + 1000, file_path="")
        self._insert_messages("live2", [("user", "live session 2")])

        results = recall.list_sessions(self.conn, limit=2, include_subagents=True)
        self.assertEqual([r.session_id for r in results], ["live1", "live2"])

    def test_search_backfills_page_after_deleted_rows(self):
        """Verify that search fills the page with live matches after skipping a missing file."""
        now_ms = int(time.time() * 1000)
        self._insert_session("gone", timestamp=now_ms + 3000, file_path="/nonexistent/gone.jsonl")
        self._insert_messages("gone", [("user", "hello world")])
        self._insert_session("live1", timestamp=now_ms + 2000, file_path="")
        self._insert_messages("live1", [("user", "hello world")])
        self._insert_session("live2", timestamp=now_ms + 1000, file_path="")
        self._insert_messages("live2", [("user", "hello world")])

        results = recall.search(self.conn, "hello", limit=2, include_subagents=True)
        self.assertEqual([r.session_id for r in results], ["live1", "live2"])


class TestIndexSessionsSkipsNoiseOnlyFiles(DBTestCase):
    """Noise-only transcripts should not create empty sessions."""

    def test_noise_only_file_not_indexed(self):
        """Verify that a transcript containing only a reminder leaves all index counts at zero."""
        with tempfile.TemporaryDirectory() as tmpdir:
            claude_dir = Path(tmpdir)
            session_path = claude_dir / "noise.jsonl"
            session_path.write_text(
                json.dumps({
                    "type": "user",
                    "role": "user",
                    "cwd": "/srv/demo",
                    "message": {"content": "<system-reminder>noise"},
                    "timestamp": "2026-03-05T10:00:00Z",
                }) + "\n",
                encoding="utf-8",
            )

            with patch.object(recall, "CLAUDE_PROJECTS_DIR", claude_dir), \
                 patch.object(recall, "CODEX_SESSIONS_DIR", Path("/nonexistent")):
                indexed, skipped, total_sessions, total_messages, orphaned = recall.index_sessions(
                    self.conn, force=True
                )

        self.assertEqual(indexed, 0)
        self.assertEqual(skipped, 0)
        self.assertEqual(orphaned, 0)
        self.assertEqual(total_sessions, 0)
        self.assertEqual(total_messages, 0)


# ── Unbalanced quotes ───────────────────────────────────────────────────

class TestSanitizeUnbalancedQuotes(unittest.TestCase):
    """sanitize_fts_query should handle unbalanced double quotes gracefully."""

    def test_unbalanced_opening_quote(self):
        """Verify that a lone opening quote leaves an even quote count after sanitization."""
        result = recall.sanitize_fts_query('he said "hello')
        self.assertEqual(result.count('"') % 2, 0, f"Unbalanced quotes in: {result}")

    def test_unbalanced_closing_quote(self):
        """Verify that a stray closing quote leaves an even quote count after sanitization."""
        result = recall.sanitize_fts_query('hello" world')
        self.assertEqual(result.count('"') % 2, 0, f"Unbalanced quotes in: {result}")

    def test_balanced_quotes_preserved(self):
        """Verify that sanitization preserves a fully quoted phrase verbatim."""
        result = recall.sanitize_fts_query('"hello world"')
        self.assertEqual(result, '"hello world"')

    def test_multiple_unbalanced(self):
        """Verify that an unfinished second phrase leaves an even number of quotes."""
        result = recall.sanitize_fts_query('"a" "b')
        self.assertEqual(result.count('"') % 2, 0, f"Unbalanced quotes in: {result}")

    def test_preserves_valid_phrase_in_mixed_input(self):
        """Verify that sanitization balances a stray quote while preserving a valid phrase."""
        # "hello world" foo" — the valid phrase should be preserved, trailing quote closed
        result = recall.sanitize_fts_query('"hello world" foo"')
        self.assertIn('"hello world"', result)
        self.assertEqual(result.count('"') % 2, 0)


# ── LIKE fallback recency ranking ───────────────────────────────────────

class TestLikeFallbackRecencyRanking(DBTestCase):
    """search_like_fallback should apply recency-based ranking."""

    def test_results_have_nonzero_rank(self):
        """Verify that LIKE matches have nonzero ranks and the newer match has the lower rank."""
        now_ms = int(time.time() * 1000)
        self._insert_session("s1", timestamp=now_ms - 1 * 86_400_000)
        self._insert_messages("s1", [("user", "special-chars-query test")])
        self._insert_session("s2", timestamp=now_ms - 60 * 86_400_000)
        self._insert_messages("s2", [("user", "special-chars-query test")])

        results = recall.search_like_fallback(self.conn, "special-chars-query", limit=10)
        self.assertEqual(len(results), 2)
        for r in results:
            self.assertNotEqual(r.rank, 0.0, "LIKE fallback should compute recency rank")
        ranks = {r.session_id: r.rank for r in results}
        self.assertLess(ranks["s1"], ranks["s2"])


# ── Doctor integrity check ──────────────────────────────────────────────

class TestDoctorIntegrityCheck(DBTestCase):
    """--doctor should include a db_integrity check."""

    def test_integrity_check_present(self):
        """Verify that diagnostics include a database integrity check."""
        payload = recall.build_doctor_payload(self.conn)
        self.assertIn("db_integrity", payload["checks"])

    def test_integrity_check_ok_for_healthy_db(self):
        """Verify that a healthy database passes the diagnostic integrity check."""
        payload = recall.build_doctor_payload(self.conn)
        self.assertTrue(payload["checks"]["db_integrity"])


# ── SearchResult namedtuple ─────────────────────────────────────────────

class TestSearchResultNamedtuple(unittest.TestCase):
    """SearchResult should support both named and positional access."""

    def test_named_access(self):
        """Verify that session ID, rank, and file path are accessible by name."""
        r = recall.SearchResult("s1", "claude", "/srv/f.jsonl", "/p", "sl", 1000, "ex", -0.5, "sum")
        self.assertEqual(r.session_id, "s1")
        self.assertEqual(r.rank, -0.5)
        self.assertEqual(r.file_path, "/srv/f.jsonl")

    def test_tuple_unpacking(self):
        """Verify that unpacking a result places the session ID first and rank eighth."""
        r = recall.SearchResult("s1", "claude", "/srv/f.jsonl", "/p", "sl", 1000, "ex", -0.5, "sum")
        sid, src, fp, proj, slug, ts, exc, rank, summ = r
        self.assertEqual(sid, "s1")
        self.assertEqual(rank, -0.5)


if __name__ == "__main__":
    unittest.main()
