#!/usr/bin/env python3
"""Shared helpers for parsing Claude/Codex session message blocks."""

import json

TEXT_BLOCK_TYPES = {"text", "input_text", "output_text"}

SKIP_MARKERS = (
    "<user_instructions>",
    "<environment_context>",
    "<permissions instructions>",
    "# AGENTS.md instructions",
    "<local-command-caveat>",
    "<local-command-stdout>",
    "<command-name>",
    "<command-message>",
    "<system-reminder>",
    "<task-notification>",
    "<task-id>",
    "<tool-use-id>",
    "<bash-stdout>",
    "<bash-input>",
)


def parse_entry(line):
    """Return the JSON object on a transcript line, or None if the line holds anything else."""
    try:
        entry = json.loads(line)
        if "\\ud" in line.lower():
            # Half of a surrogate pair cannot be stored or printed, so it becomes a question mark.
            entry = json.loads(json.dumps(entry, ensure_ascii=False).encode("utf-8", "replace"))
    except (ValueError, RecursionError):
        return None
    return entry if isinstance(entry, dict) else None


def text_field(entry, key):
    """Return a text value, or an empty string if it is missing or of another type."""
    value = entry.get(key)
    return value if isinstance(value, str) else ""


def entry_payload(entry):
    """Return the payload of a Codex entry, or an empty object if it is missing or of another type."""
    payload = entry.get("payload")
    return payload if isinstance(payload, dict) else {}


def extract_text(content):
    """Extract plain text from message content (string or array format)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            text_field(block, "text")
            for block in content
            if isinstance(block, dict) and text_field(block, "type") in TEXT_BLOCK_TYPES
        ]
        return "\n".join(filter(None, parts))
    return ""


def extract_claude_content(entry):
    """Extract Claude message content from wrapped or top-level entry shapes."""
    message = entry.get("message")
    if isinstance(message, dict):
        if "content" in message:
            return message.get("content", "")
        return entry.get("content", "")
    if isinstance(message, (str, list)):
        return message
    return entry.get("content", "")


def is_noise(text):
    """Return True if text is system noise that should not be indexed or shown as summary."""
    if not text:
        return True
    stripped = text.lstrip()
    if not stripped:
        return True
    return any(stripped.startswith(marker) for marker in SKIP_MARKERS)
