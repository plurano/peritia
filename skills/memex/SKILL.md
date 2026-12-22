---
name: memex
description: >
  Search past Claude Code and Codex sessions. Triggers: /memex, "search old conversations",
  "find a past session", "recall a previous conversation", "search session history",
  "what did we discuss", "remember when we"
metadata:
  author: awesome-skills
  version: "0.4.0"
  license: MIT
---

# /memex — Search Past Claude & Codex Sessions

Search all past Claude Code and Codex sessions using full-text search with BM25 ranking.

## Usage

```bash
python3 <MEMEX_SKILL_DIR>/scripts/recall.py [QUERY] [--list] [--project PATH] [--days N] [--source claude|codex] [--limit N] [--offset N] [--summary-len N] [--no-summary] [--include-subagents] [--reindex] [--json] [--version] [--doctor] [--fix]
```

`<MEMEX_SKILL_DIR>` varies by installation. Common examples:

- `~/.claude/skills/memex`
- `~/.agents/skills/memex`
- `~/.codex/skills/memex`

## Examples

```bash
# Simple keyword search
python3 <MEMEX_SKILL_DIR>/scripts/recall.py "bufferStore"

# Phrase search (exact match)
python3 <MEMEX_SKILL_DIR>/scripts/recall.py '"ACP protocol"'

# Boolean query
python3 <MEMEX_SKILL_DIR>/scripts/recall.py "rust AND async"

# Prefix search
python3 <MEMEX_SKILL_DIR>/scripts/recall.py "buffer*"

# Filter by project and recency
python3 <MEMEX_SKILL_DIR>/scripts/recall.py "state machine" --project ~/my-project --days 7

# Search only Claude Code sessions
python3 <MEMEX_SKILL_DIR>/scripts/recall.py "buffer" --source claude

# Search only Codex sessions
python3 <MEMEX_SKILL_DIR>/scripts/recall.py "buffer" --source codex

# Force reindex
python3 <MEMEX_SKILL_DIR>/scripts/recall.py --reindex "test"

# List recent sessions
python3 <MEMEX_SKILL_DIR>/scripts/recall.py --list --limit 20

# List mode with optional text filter
python3 <MEMEX_SKILL_DIR>/scripts/recall.py --list "state machine" --limit 20

# Machine-readable JSON output
python3 <MEMEX_SKILL_DIR>/scripts/recall.py --json --source codex --list "auth api"

# Paginate results
python3 <MEMEX_SKILL_DIR>/scripts/recall.py --list --limit 10 --offset 10

# Include subagent sessions (hidden by default)
python3 <MEMEX_SKILL_DIR>/scripts/recall.py --list --include-subagents

# Hide summary lines
python3 <MEMEX_SKILL_DIR>/scripts/recall.py --list --no-summary

# Shorter summaries
python3 <MEMEX_SKILL_DIR>/scripts/recall.py --list --summary-len 80

# Show installed version metadata
python3 <MEMEX_SKILL_DIR>/scripts/recall.py --version

# Run local health checks
python3 <MEMEX_SKILL_DIR>/scripts/recall.py --doctor

# Run doctor with safe auto-fixes
python3 <MEMEX_SKILL_DIR>/scripts/recall.py --doctor --fix
```

## Query Syntax (FTS5)

- **Words**: `bufferStore` — matches stemmed variants (e.g., "discussing" matches "discuss")
- **Phrases**: `"ACP protocol"` — exact phrase match
- **Boolean**: `rust AND async`, `tauri OR electron`, `rust NOT deprecated`
- **Prefix**: `buffer*` — matches bufferStore, bufferMap, etc.
- **Combined**: `"state machine" AND test`

## After Finding a Match

To resume a session, `cd` into the project directory and use the appropriate command:

```bash
# Claude Code sessions [claude]
cd /path/to/project
claude --resume SESSION_ID

# Codex sessions [codex]
cd /path/to/project
codex resume SESSION_ID
```

If you just installed Memex into a Codex skill directory during an already-running Codex session, restart or reopen that session before expecting `/memex` to be available.

Each result includes a `File:` path. Use it to read the raw transcript (auto-detects format):

```bash
python3 <MEMEX_SKILL_DIR>/scripts/read_session.py <File-path-from-result>
```

If results are missing `File:` paths, run `--reindex` to backfill.

## Notes

- Index is stored at `~/.memex.db` (SQLite FTS5, auto-migrated from legacy paths)
- Native Windows is not supported because Memex cannot restrict the index to your account there; use WSL and keep the index on the Linux file system
- Indexes both `~/.claude/projects/` (Claude Code) and `~/.codex/sessions/` (Codex)
- Each session shows a one-line summary (first meaningful user message)
- Subagent sessions are hidden by default; use `--include-subagents` to show them
- `--project` matches an exact project path or child paths only
- Queries with special characters (e.g. dashes) are auto-quoted; on FTS error, falls back to LIKE search
- `--fix` can be used with `--doctor` to apply safe automatic fixes (e.g. auto-index when DB is empty)
- First run indexes all sessions (a few seconds); subsequent runs are incremental
- Automatically prunes orphaned DB rows when indexed source files are removed
- Each transcript file has its own entry, so files that share a session ID can appear as separate results with the same ID
- The first run on an index from an older version reads every transcript again; messages of a file that cannot be read then stay searchable, without a project or path if several files could have written them, until Memex can read it
- Only user and assistant messages are indexed; system noise (`<local-command-caveat>`, `<system-reminder>`, etc.) is filtered
- Results show `[claude]` or `[codex]` tags to indicate the source
- For simple CJK queries, adds substring fallback matching to improve recall

### Downgrading

Close all programs that use the database. Run this command to fold committed changes from `~/.memex.db-wal` into `~/.memex.db`.

```bash
python3 - <<'PY'
import sqlite3
from contextlib import closing
from pathlib import Path

uri = (Path.home() / ".memex.db").as_uri() + "?mode=rw"
try:
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
        if db.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
            raise SystemExit("SQLite did not switch to DELETE mode. Do not move the database.")
except sqlite3.Error as error:
    raise SystemExit(f"Do not move the database. SQLite reported {error}.") from error
PY
```

Only if the command succeeds, choose the destination: `~/.claude/recall.db` for v0.1–v0.2, or `~/.recall.db` for v0.3–v0.4.

An interrupted or failed upgrade can leave an older database there, with sessions that `~/.memex.db` does not have. If the destination or a file with the same name plus `-wal`, `-shm` or `-journal` exists, move all of them together into an empty private folder first, and keep them. Then move `~/.memex.db` to the destination.
