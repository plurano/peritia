#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Check that a pull request closes an issue only when it covers every requirement the issue lists.

Requirements are the list items under "Done when", "Acceptance criteria" or "Acceptance", and every task-list item.
The pull request body covers them in a section headed "Covers #N", one item each: `<requirement> -> <evidence>`,
where the evidence holds a code span or a URL.

Closing keywords count inside code spans and code fences: GitHub's page "Linking a pull request to an issue" does
not say it skips them, so this check takes the safe side. Keywords inside HTML comments of the body do not count.

Usage: check_closing.py --repo OWNER/NAME (--event FILE | --body FILE) [--commits FILE] [--issue N=FILE ...]
Exit status: 0 nothing closed or all covered, 1 findings, 2 usage, unreadable input or failed fetch.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess  # nosec B404 - one call to gh: fixed argument list, no shell, deadline (category D, expires 2027-04-22)
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

FETCH_TIMEOUT_SECONDS = 30
MAX_ISSUES = 20
MAX_INPUT_BYTES = 4 * 1024 * 1024
MAX_QUOTE_CHARS = 120
MAX_ARROWS = 20  # arrows tried as the split between requirement and evidence in one item
REQUIREMENT_TITLES = frozenset({"done when", "acceptance criteria", "acceptance"})

REPOSITORY = r"[A-Za-z0-9][A-Za-z0-9-]{0,99}/[A-Za-z0-9._-]{1,100}"
CLOSING = re.compile(
    r"(?<!\w)(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?)(?:[ \t]*:\s*|\s+|(?=#))"
    rf"(?:https?://(?:www\.)?github\.com/(?P<url_repo>{REPOSITORY})/(?:issues|pull)/(?P<url_number>\d{{1,10}})"
    rf"|(?:(?P<repo>{REPOSITORY})?#|GH-)(?P<number>\d{{1,10}}))(?!\w)",
    re.IGNORECASE,
)
# One scan, leftmost first: a comment opener inside code is text, a fence inside a comment is hidden.
# The rule flags the blank-line guard in the code span. On 65,000 characters, about GitHub's limit for a body, the slowest
# text tried (nothing but unclosed "<!--") took 5 s and long runs of backticks 0.4 s; a stalled job ends at its 5-minute
# deadline and fails (category D, expires 2027-04-22).
BLOCKS = re.compile(  # nosemgrep: python.lang.security.audit.regex-dos.regex_dos
    r"(?P<fence>^ {0,3}(?P<mark>`{3,}(?=[^`\n]*$)|~{3,})[^\n]*$(?s:.*?)(?:^ {0,3}(?P=mark)[`~]*[ \t]*$|\Z))"
    r"|(?P<comment><!--(?:>|->|(?s:.*?)-->))"
    r"|(?P<code>(?<!`)(?P<ticks>`+)(?!`)(?:(?!\n[ \t]*\n)(?s:.))+?(?<!`)(?P=ticks)(?!`))",
    re.MULTILINE,
)
OPEN_COMMENT = re.compile(r"^ {0,3}<!--(?s:.*)", re.MULTILINE)
HEADING = re.compile(r"^ {0,3}#{1,6}(?:[ \t]+(?P<title>.*))?$")
ITEM = re.compile(
    r"^(?P<indent>[ \t]*)(?:[-*+]|\d{1,9}[.)])[ \t]+(?P<task>\[[ xX]\](?:[ \t]+|$))?(?P<text>.*)$"
)
RULE = re.compile(r"^ {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$")
ARROW = re.compile(r"->|→")
EVIDENCE = re.compile(r"`[^`]+`|https?://[^\s<>]+")

Runner = Callable[..., "subprocess.CompletedProcess[str]"]


class CheckError(Exception):
    """An input could not be read or an issue could not be fetched; nothing was judged."""


@dataclass
class Item:
    """One list item of an issue or a pull request body."""

    section: str  # title of the heading or requirement label above the item, normalised
    heading: bool  # the section was opened by a Markdown heading
    task: bool
    indent: int
    text: str


def drop_comments(text: str) -> str:
    """Remove HTML comments, keeping code spans and fences as they are."""
    return BLOCKS.sub(lambda found: " " if found["comment"] else found[0], text)


def prose(text: str) -> str:
    """Remove what a reader does not see as a list: HTML comments and fenced code."""
    kept = BLOCKS.sub(lambda found: found["code"] or " ", text.replace("\r\n", "\n").replace("\r", "\n"))
    return OPEN_COMMENT.sub("", kept)


def title_of(line: str) -> str:
    """Normalise a heading or label line: no bold markers, no colon, one case."""
    bare = line.strip().strip("*_ ").rstrip(": ").strip("*_ ")
    return " ".join(bare.split()).casefold()


def list_items(text: str) -> list[Item]:
    """Return every list item with its section; continuation lines belong to their item."""
    items: list[Item] = []
    section, heading, current, blank = "", False, None, False
    for line in prose(text).split("\n"):
        if not line.strip():
            blank = True
            continue
        head, item = HEADING.match(line), ITEM.match(line)
        label = not head and not item and title_of(line) in REQUIREMENT_TITLES
        if head or label:
            section = title_of((head["title"] or "").rstrip(" \t#") if head else line)
            heading, current = bool(head), None
        elif RULE.match(line):
            current = None
        elif item:
            current = Item(section, heading, bool(item["task"]), len(item["indent"]), item["text"].strip())
            items.append(current)
        elif current and (not blank or len(line) - len(line.lstrip()) > current.indent):
            current.text = f"{current.text} {line.strip()}".strip()
        else:
            current = None
        blank = False
    return items


def normalise(text: str) -> str:
    """The form in which requirement texts are compared: one case, single spaces, no list punctuation at the end."""
    text = " ".join(text.split()).casefold()
    end = len(text)
    # One pass from the end; a regular expression for this needs quadratic time on a long run of semicolons.
    for _ in range(len(text)):
        if text.endswith((" ", ".", ";"), 0, end):
            end -= 1
            continue
        word = next((word for word in ("and", "or") if text.endswith(word, 0, end)), "")
        before = end - len(word)
        before -= text.endswith(" ", 0, before)
        if not word or not text.endswith(";", 0, before):
            break
        end = before
    return text[:end]


def requirements(issue: str) -> list[str]:
    """The requirement texts an issue lists."""
    return [
        " ".join(item.text.split())
        for item in list_items(issue)
        if (item.task or item.section in REQUIREMENT_TITLES) and normalise(item.text)
    ]


def splits(text: str) -> Iterator[tuple[str, str]]:
    """Every (requirement, evidence) reading of a covered item; a requirement may hold an arrow itself."""
    for count, arrow in enumerate(ARROW.finditer(text)):
        if count >= MAX_ARROWS:
            return
        yield normalise(text[:arrow.start()]), text[arrow.end():]


def covered(body: str, number: int) -> set[str]:
    """Normalised requirements that the body's "Covers #N" section backs with evidence."""
    wanted = f"covers #{number}"
    return {
        requirement
        for item in list_items(body)
        if item.heading and item.section == wanted
        for requirement, evidence in splits(item.text)
        if EVIDENCE.search(evidence)
    }


def uncovered(number: int, issue: str, body: str) -> list[str]:
    """Findings for one closed issue."""
    wanted = requirements(issue)
    if not wanted:
        return [f"issue #{number} lists no requirements; add a 'Done when' list to it or write 'Refs #{number}'"]
    have = covered(body, number)
    return [
        f"issue #{number} requirement not covered under 'Covers #{number}' with a code span or URL: "
        f"\"{text[:MAX_QUOTE_CHARS]}\""
        for text in wanted
        if normalise(text) not in have
    ]


def closing_references(text: str, repo: str) -> list[tuple[str, int]]:
    """Distinct (repository, number) pairs the text closes; a bare number belongs to repo."""
    found: dict[tuple[str, int], tuple[str, int]] = {}
    for match in CLOSING.finditer(text):
        target = match["url_repo"] or match["repo"] or repo
        number = int(match["url_number"] or match["number"])
        found.setdefault((target.casefold(), number), (target, number))
    return list(found.values())


def fetch_issue(repo: str, number: int, run: Runner) -> dict:
    """Read one issue through `gh api`."""
    name = f"{repo}#{number}"
    try:
        done = run(
            ["gh", "api", f"repos/{repo}/issues/{number}"],
            capture_output=True, text=True, encoding="utf-8", timeout=FETCH_TIMEOUT_SECONDS, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise CheckError(f"fetch of {name} timed out after {FETCH_TIMEOUT_SECONDS} s") from exc
    except (OSError, UnicodeError) as exc:
        raise CheckError(f"fetch of {name} failed: {exc}") from exc
    if done.returncode != 0:
        cause = " ".join(done.stderr.split())[:300]
        raise CheckError(f"fetch of {name} failed: gh exit {done.returncode}: {cause}")
    try:
        issue = json.loads(done.stdout)
    except ValueError as exc:
        raise CheckError(f"fetch of {name} returned no JSON: {exc}") from exc
    if not isinstance(issue, dict) or "body" not in issue or not isinstance(issue["body"], str | None):
        raise CheckError(f"fetch of {name} returned no issue")
    return issue


def check(repo: str, body: str, commits: str, offline: dict[int, str], run: Runner) -> list[str]:
    """Judge every closing reference of the body and the commit messages."""
    references = closing_references(f"{drop_comments(body)}\n\n{commits}", repo)
    local = [number for target, number in references if target.casefold() == repo.casefold()]
    if len(local) > MAX_ISSUES:
        raise CheckError(f"closes {len(local)} issues, at most {MAX_ISSUES} can be checked")
    findings = [
        f"cannot check {target}#{number} from here; write Refs"
        for target, number in references
        if target.casefold() != repo.casefold()
    ]
    for number in local:
        if number in offline:
            issue = {"body": offline[number]}
        else:
            issue = fetch_issue(repo, number, run)
        if "pull_request" in issue:
            findings.append(f"#{number} is a pull request, not an issue; write Refs")
        else:
            findings.extend(uncovered(number, issue["body"] or "", body))
    return findings


def read_text(path: str) -> str:
    """Read one UTF-8 input file of bounded size."""
    try:
        with Path(path).open("rb") as handle:
            data = handle.read(MAX_INPUT_BYTES + 1)
        if len(data) > MAX_INPUT_BYTES:
            raise CheckError(f"{path}: larger than {MAX_INPUT_BYTES} bytes")
        return data.decode("utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise CheckError(f"cannot read {path}: {exc}") from exc


def event_body(path: str) -> str:
    """The pull request body of a GitHub event file; null is an empty body."""
    try:
        body = json.loads(read_text(path))["pull_request"]["body"]
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise CheckError(f"{path}: no pull_request.body in event JSON ({type(exc).__name__})") from exc
    if body is not None and not isinstance(body, str):
        raise CheckError(f"{path}: pull_request.body is not text")
    return body or ""


def offline_issues(specs: list[str]) -> dict[int, str]:
    """Read the --issue N=FILE arguments."""
    issues: dict[int, str] = {}
    for spec in specs:
        number, separator, path = spec.partition("=")
        if not separator or not re.fullmatch(r"[0-9]{1,10}", number) or int(number) in issues:
            raise CheckError(f"--issue wants N=FILE, each N once: {spec!r}")
        issues[int(number)] = read_text(path)
    return issues


def parse_arguments(argv: list[str] | None) -> argparse.Namespace:
    """Read the command line."""
    parser = argparse.ArgumentParser(description="Check the closing references of a pull request.")
    parser.add_argument("--repo", required=True, help="OWNER/NAME of the pull request's repository")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--event", help="GitHub event JSON file")
    source.add_argument("--body", help="pull request body as a text file")
    parser.add_argument("--commits", help="text file with the commit messages")
    parser.add_argument("--issue", action="append", default=[], metavar="N=FILE", help="issue body from a file")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None, run: Runner = subprocess.run) -> int:
    """Print the findings and return the exit status."""
    args = parse_arguments(argv)
    try:
        if not re.fullmatch(REPOSITORY, args.repo):
            raise CheckError(f"--repo wants OWNER/NAME: {args.repo!r}")
        body = event_body(args.event) if args.event else read_text(args.body)
        commits = read_text(args.commits) if args.commits else ""
        findings = check(args.repo, body, commits, offline_issues(args.issue), run)
    except CheckError as exc:
        print(f"closing-scope: error: {exc}", file=sys.stderr)
        return 2
    for finding in findings:
        print(f"closing-scope: {finding}", file=sys.stderr)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
