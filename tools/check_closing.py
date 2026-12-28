#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Check that a pull request closes an issue only when it covers every requirement the issue lists.

Requirements are the list items under "Done when", "Acceptance criteria" or "Acceptance", sub-headings included, and
every task-list item. A section opened by a plain label line runs to the next heading. The pull request body covers
them in a section headed "Covers #N", one item each: `<requirement> -> <evidence>`, where the item repeats the wording
of the requirement and the evidence holds a code span or a URL. The heading holds nothing else, and only the list right
below it counts: a sub-heading, a line of text, a quote or a rule ends the section, so a list of what is not done never
counts. Nor does a nested item, or a task item whose box is not ticked. A hidden comment changes nothing.

Closing keywords count inside code spans and code fences: GitHub's page "Linking a pull request to an issue" does
not say it skips them, so this check takes the safe side. Keywords inside HTML comments of the body do not count. The
title and the commit messages are read as plain text, because a merge copies them into the commit message.

Usage: check_closing.py --repo OWNER/NAME (--event FILE | --body FILE [--title TEXT]) [--commits FILE]
                        [--issue N=FILE ...]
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
from html.parser import HTMLParser
from pathlib import Path

from markdown_it import MarkdownIt
from markdown_it.token import Token

FETCH_TIMEOUT_SECONDS = 30
MAX_ISSUES = 20
MAX_INPUT_BYTES = 4 * 1024 * 1024
MAX_QUOTE_CHARS = 120
MAX_ARROWS = 20  # arrows tried as the split between requirement and evidence in one item
REQUIREMENT_TITLES = frozenset({"done when", "acceptance criteria", "acceptance"})

REPOSITORY = r"[A-Za-z0-9][A-Za-z0-9-]{0,99}/[A-Za-z0-9._-]{1,100}"
CLOSING = re.compile(
    r"(?<!\w)(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?)"
    r"(?:[^\S\n]*:[^\S\n]*(?:\n[^\S\n]*)?|[^\S\n]+(?:\n[^\S\n]*)?|\n[^\S\n]*|(?=#))"  # at most one line break
    rf"(?:https?://(?:www\.)?github\.com/(?P<url_repo>{REPOSITORY})/(?:issues|pull)/(?P<url_number>\d{{1,10}})"
    rf"|(?:(?P<repo>{REPOSITORY})?#|GH-)(?P<number>\d{{1,10}}))(?!\w)",
    re.IGNORECASE,
)
COMMENT = re.compile(r"<!--(?:>|->|(?s:.*?)(?:--!?>|\Z))")
TASK = re.compile(r"\[(?P<box>[ xX])\](?:\s+|\Z)")
# The block parser skips text below its nesting limit. This limit is out of reach: deeper text ends in a RecursionError.
MARKDOWN = MarkdownIt("commonmark", {"maxNesting": 100_000})
MARKUP = re.compile(r"[*_:`]")
# A requirement title with words after it; "acceptance of" something is no list of requirements.
EXTENDED_TITLE = re.compile(r"(acceptance criteria|acceptance(?! of\b)|done when)\b")
LABEL = re.compile(r"\W*(?:acceptance criteria|acceptance|done when) ?[(:\u2013\u2014-]", re.IGNORECASE)
COVERS = re.compile(r"covers:? #(?P<number>\d{1,10}):?", re.IGNORECASE)
LIST_TOKENS = frozenset({"bullet_list_open", "bullet_list_close", "ordered_list_open", "ordered_list_close"})
INLINE_TAGS = frozenset(
    "a abbr b bdi bdo cite code del dfn em font i ins kbd mark q s samp small span strike strong sub sup tt u var".split()
)
WORDS = re.compile(r"\w(?s:.*\w)?")
LABEL_LEVEL = 7  # a label line ranks below every heading
ARROW = re.compile(r"->|→")
EVIDENCE = re.compile(r"`[^`]+`|https?://[^\s<>]+")

Runner = Callable[..., "subprocess.CompletedProcess[str]"]


class CheckError(Exception):
    """An input could not be read or an issue could not be fetched; nothing was judged."""


@dataclass
class Item:
    """One list item of an issue or a pull request body."""

    section: str  # title of the heading or requirement label above the item, normalised
    covers: int | None = None  # the issue whose "Covers" section holds the item
    task: bool = False
    ticked: bool = True  # False only for a task item with an open box
    text: str = ""


class ReadableText(HTMLParser):
    """Collects the text of an HTML fragment without its tags and comments; a block tag starts a new paragraph."""

    def __init__(self) -> None:
        """Start with no text."""
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        """Keep one run of text."""
        self.parts.append(data)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Keep the break a tag makes in the text."""
        if tag not in INLINE_TAGS:
            self.parts.append("\n" if tag == "br" else "\n\n")

    def handle_endtag(self, tag: str) -> None:
        """An end tag breaks the text like its start tag."""
        self.handle_starttag(tag, [])


def html_text(fragment: str) -> str:
    """The text a reader sees of an HTML block."""
    reader = ReadableText()
    reader.feed(fragment)
    reader.close()
    return "".join(reader.parts)


def parse(text: str) -> list[Token]:
    """The Markdown blocks of a text."""
    try:
        return MARKDOWN.parse(text)
    except RecursionError as exc:
        raise CheckError("Markdown is nested too deeply to be read") from exc


def visible(token: Token) -> str:
    """The text of an inline token as a reader sees it, with code spans marked and web addresses written out."""
    shown: list[str] = []
    for child in token.children or []:
        if child.type == "code_inline":
            shown.append(f"`{child.content}`")
        elif child.type in ("link_open", "image"):
            shown.append(f"{child.attrGet('href') or child.attrGet('src')} ")
        else:
            shown.append(plain_content(child))
    return "".join(shown)


def plain_content(child: Token) -> str:
    """The text of one part of a line: a break as a line end, no tags, a space for a comment."""
    if child.type in ("softbreak", "hardbreak"):
        return "\n"
    if child.type == "html_inline":
        return COMMENT.sub(" ", child.content) if child.content.startswith("<!--") else ""
    return child.content


def rendered(token: Token) -> Iterator[str]:
    """What a reader sees of one token: its text without markup, then again with each link shown as its address."""
    if token.type == "html_block":
        yield COMMENT.sub(" ", token.content)
        yield html_text(token.content)
        return
    if token.type != "inline":
        yield token.content
        return
    children = token.children or []
    yield "".join(plain_content(child) for child in children)
    yield "".join(
        f"{child.attrGet('href')} " if child.type == "link_open" else plain_content(child) for child in children
    )


def plain_title(line: str) -> str:
    """A heading or label line in the form titles are compared: words only at both ends, single spaces, one case."""
    words = WORDS.search(MARKUP.sub("", line))
    return " ".join(words[0].split()).casefold() if words else ""


def title_of(line: str, *, label: bool = False) -> str:
    """Normalise a heading or label line. A known title loses the words after it, so they never hide its items.

    A plain line that starts like a requirement title is a label only with a separator after the title or a colon at
    its end; otherwise it is a sentence.
    """
    title = plain_title(line)
    known = title.partition(" (")[0]
    if known in REQUIREMENT_TITLES:
        return known
    extended = EXTENDED_TITLE.match(title)
    shown = " ".join(line.replace("`", "").split())
    is_label = not label or LABEL.match(shown) or shown.endswith(":")
    return extended[1] if extended and is_label else title


class Sections:
    """Follows the headings and label lines of a text and names the section that is open."""

    def __init__(self) -> None:
        """Start above the first heading."""
        self.title, self.level = "", LABEL_LEVEL

    def heading(self, line: str, rank: int, quoted: bool) -> None:
        """Read a heading; a deeper or quoted one does not end a section of requirements."""
        title, open_list = title_of(line), self.title in REQUIREMENT_TITLES
        ends = rank <= self.level and not (quoted and open_list)
        if ends or (title in REQUIREMENT_TITLES and not open_list):
            self.title, self.level = title, rank

    def paragraph(self, text: str) -> None:
        """Read text outside a list; its last line may be a requirement label."""
        title = title_of(text.strip().rpartition("\n")[2], label=True)
        if title in REQUIREMENT_TITLES and self.title not in REQUIREMENT_TITLES:
            self.title, self.level = title, LABEL_LEVEL


class Coverage:
    """Knows whether the block being read is a list right below a heading "Covers #N"."""

    def __init__(self) -> None:
        """Start outside such a section."""
        self.number: int | None = None

    def block(self, token: Token) -> None:
        """Read the start of a top-level block. Only a list or a hidden comment keeps the section open."""
        hidden = token.type == "html_block" and not COMMENT.sub("", token.content).strip()
        if token.level == 0 and token.type not in LIST_TOKENS and token.type != "heading_close" and not hidden:
            self.number = None

    def heading(self, line: str, quoted: bool) -> None:
        """Open the section at a heading that says "Covers #N" and nothing else."""
        match = None if quoted else COVERS.fullmatch(" ".join(line.split()))
        self.number = int(match["number"]) if match else None


def list_items(text: str) -> list[Item]:
    """Return every list item with the section it stands in."""
    items: list[Item] = []
    open_items: list[Item] = []
    sections, coverage = Sections(), Coverage()
    heading, quoted = 0, False
    for token in parse(text):
        coverage.block(token)
        if token.type == "heading_open":
            heading, quoted = int(token.tag[1:]), token.level > 0
        elif token.type == "heading_close":
            heading = 0
        elif token.type == "list_item_open":
            # Level 1 is an item of a top-level list: neither nested nor quoted.
            open_items.append(Item(sections.title, coverage.number if token.level == 1 else None))
            items.append(open_items[-1])
        elif token.type == "list_item_close":
            open_items.pop()
        elif open_items:
            if token.type == "inline":
                add_text(open_items[-1], visible(token))
            elif token.type in ("fence", "code_block") and not open_items[-1].text:
                open_items[-1].text = token.content.strip()
        elif heading and token.type == "inline":
            sections.heading(visible(token), heading, quoted)
            coverage.heading(visible(token), quoted)
        elif token.type == "inline":
            sections.paragraph(visible(token))
    return items


def add_text(item: Item, text: str) -> None:
    """Append one paragraph to an item; a task marker counts only at its start."""
    marker = TASK.match(text) if not item.text else None
    if marker:
        item.task, item.ticked, text = True, marker["box"] != " ", text[marker.end():]
    item.text = f"{item.text} {text}".strip()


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


def covered(items: list[Item], number: int) -> set[str]:
    """Normalised requirements that the "Covers #N" section of the body's items backs with evidence."""
    return {
        requirement
        for item in items
        if item.covers == number and item.ticked
        for requirement, evidence in splits(item.text)
        if EVIDENCE.search(evidence)
    }


def uncovered(number: int, issue: str, body: list[Item]) -> list[str]:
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


def body_references(body: str) -> str:
    """The text of the body in which closing keywords count, one paragraph or code block per part."""
    return "\n\n".join(text for token in parse(body) if token.content for text in rendered(token))


def check(repo: str, body: str, messages: str, offline: dict[int, str], run: Runner) -> list[str]:
    """Judge every closing reference of the body and of the texts a merge copies into the commit message."""
    references = closing_references(f"{body_references(body)}\n\n{messages}", repo)
    local = [number for target, number in references if target.casefold() == repo.casefold()]
    if len(local) > MAX_ISSUES:
        raise CheckError(f"closes {len(local)} issues, at most {MAX_ISSUES} can be checked")
    findings = [
        f"cannot check {target}#{number} from here; write Refs"
        for target, number in references
        if target.casefold() != repo.casefold()
    ]
    items = list_items(body) if local else []
    for number in local:
        if number in offline:
            issue = {"body": offline[number]}
        else:
            issue = fetch_issue(repo, number, run)
        if "pull_request" in issue:
            findings.append(f"#{number} is a pull request, not an issue; write Refs")
        else:
            findings.extend(uncovered(number, issue["body"] or "", items))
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


def event_texts(path: str) -> tuple[str, str]:
    """The title and body of the pull request in a GitHub event file; a null body is empty."""
    try:
        pull = json.loads(read_text(path))["pull_request"]
        title, body = pull["title"], pull["body"]
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise CheckError(f"{path}: no pull request title and body in event JSON ({type(exc).__name__})") from exc
    if not isinstance(title, str) or not isinstance(body, str | None):
        raise CheckError(f"{path}: the pull request title or body is not text")
    return title, body or ""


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
    parser.add_argument("--title", default="", help="pull request title, for use with --body")
    parser.add_argument("--commits", help="text file with the commit messages")
    parser.add_argument("--issue", action="append", default=[], metavar="N=FILE", help="issue body from a file")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None, run: Runner = subprocess.run) -> int:
    """Print the findings and return the exit status."""
    args = parse_arguments(argv)
    try:
        if not re.fullmatch(REPOSITORY, args.repo):
            raise CheckError(f"--repo wants OWNER/NAME: {args.repo!r}")
        title, body = event_texts(args.event) if args.event else (args.title, read_text(args.body))
        commits = read_text(args.commits) if args.commits else ""
        findings = check(args.repo, body, f"{title}\n\n{commits}", offline_issues(args.issue), run)
    except CheckError as exc:
        print(f"closing-scope: error: {exc}", file=sys.stderr)
        return 2
    for finding in findings:
        print(f"closing-scope: {finding}", file=sys.stderr)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
