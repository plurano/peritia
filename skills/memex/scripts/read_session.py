#!/usr/bin/env python3
"""Pretty-print a Claude Code or Codex session transcript."""

import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from recall_common import (
    entry_payload,
    extract_claude_content,
    extract_text,
    is_noise,
    parse_entry,
)


def iter_messages(path):
    """Yield (role, text) pairs from a session file, auto-detecting format."""
    fmt = detect_format(path)

    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            entry = parse_entry(line)
            if entry is None:
                continue

            # Skip Codex state snapshots (legacy)
            if entry.get("record_type") == "state":
                continue

            if fmt == "claude":
                # Resolve role from type or role fields
                role = entry.get("role", "")
                if role not in ("user", "assistant"):
                    etype = entry.get("type", "")
                    if etype in ("user", "human"):
                        role = "user"
                    elif etype == "assistant":
                        role = "assistant"
                    else:
                        continue

                # Claude wraps in entry.message.content
                content = extract_claude_content(entry)

            else:
                # Codex — handle both legacy and current (wrapped payload) formats
                etype = entry.get("type", "")

                if etype in ("session_meta", "event_msg", "turn_context"):
                    continue

                if etype == "response_item":
                    payload = entry_payload(entry)
                    role = payload.get("role", "")
                    content = payload.get("content", "")
                else:
                    role = entry.get("role", "")
                    content = entry.get("content", "")

                if role not in ("user", "assistant"):
                    continue

            text = extract_text(content)
            if not text or is_noise(text):
                continue

            yield role, text


def detect_format(path):
    """Detect whether a session file is Claude Code or Codex format.

    Only inspects the first 50 lines to avoid reading entire large files.
    """
    lines_checked = 0
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            lines_checked += 1
            if lines_checked > 50:
                break
            entry = parse_entry(line)
            if entry is None:
                continue
            if entry.get("record_type") == "state":
                return "codex"
            if "parentUuid" in entry or "message" in entry:
                return "claude"
            if "id" in entry and "instructions" in entry:
                return "codex"
            # Current Codex format uses type: "session_meta"
            if entry.get("type") == "session_meta":
                return "codex"
    return "claude"


def main():
    """Print messages as JSON, or up to 500 characters of each in pretty mode; return 1 if the file is unreadable."""
    import argparse
    parser = argparse.ArgumentParser(description="Pretty-print a Claude Code or Codex session transcript")
    parser.add_argument("path", help="Path to a session .jsonl file")
    parser.add_argument("--pretty", action="store_true", help="Human-readable output instead of JSON")
    args = parser.parse_args()

    try:
        messages = list(iter_messages(args.path))
    except OSError as exc:
        print(f"Error: cannot read {args.path}: {exc.strerror or exc}", file=sys.stderr)
        return 1

    if args.pretty:
        for role, text in messages:
            print(f"--- {role} ---")
            if len(text) > 500:
                print(text[:500])
                print(f"    ... [{len(text) - 500} chars truncated]")
            else:
                print(text)
            print()
    else:
        msgs = [{"role": role, "text": text} for role, text in messages]
        print(json.dumps(msgs, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
