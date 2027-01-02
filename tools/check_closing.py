#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Check that a pull request closes an issue only when it covers every requirement the issue lists.

Requirements are the Markdown list items under "Done when", "Acceptance criteria" or "Acceptance", sub-headings
included, and every task-list item. A section opened by a plain label line runs to the next heading.

The pull request body covers them in a section headed "Covers #N". The check does not work out what a reader would make
of free Markdown there: it accepts one form and refuses the rest. The heading holds nothing else. Right below it stands
a list, and each item is one line `<requirement> -> <evidence>` that repeats the wording of the requirement and names a
code span or a URL. Text, code, bold, italics and links may stand in an item. Any other item under the heading is a
finding, also one with an open box, and any other block ends the section. A section below raw HTML is a
finding too, because the HTML may hide it. A hidden comment between lists changes nothing.
The check cannot judge what the evidence says; that is left to the reviewer.

Closing keywords count inside code spans and code fences: GitHub's page "Linking a pull request to an issue" does
not say it skips them, so this check takes the safe side. Raw HTML in the body is not read the way a page shows it
either: a keyword counts anywhere in it, also in an attribute and with markup between its letters, and one right
before a tag closes every issue named after it in the same block. Only a closed HTML comment outside other raw HTML
does not count. Raw HTML that is not in a plain form all readers agree on is a finding, because it may hide a
reference. In an issue item, raw HTML other than bare tags such as <b> and closed comments stays part of the
requirement as it is written, so no item is lost. The title and the commit messages are read as plain text, because a
merge copies them into the commit message.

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
from dataclasses import dataclass, field
from html import escape, unescape
from itertools import groupby
from pathlib import Path

from markdown_it import MarkdownIt
from markdown_it.rules_inline import StateInline
from markdown_it.token import Token

FETCH_TIMEOUT_SECONDS = 30
MAX_ISSUES = 20
MAX_INPUT_BYTES = 4 * 1024 * 1024
MAX_QUOTE_CHARS = 120
MAX_BEFORE_LINK = 64  # characters kept of the text before a link; a keyword with its gap is shorter
MAX_UNCLEAR = 5  # texts with unclear raw HTML named in the findings
MAX_ARROWS = 20  # arrows tried as the split between requirement and evidence in one item
REQUIREMENT_TITLES = frozenset({"done when", "acceptance criteria", "acceptance"})

REPOSITORY = r"[A-Za-z0-9][A-Za-z0-9-]{0,99}/[A-Za-z0-9._-]{1,100}"
KEYWORD = r"(?<!\w)(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?)"
NUMBERED = (
    rf"(?:https?://(?:www\.)?github\.com/(?P<url_repo>{REPOSITORY})/(?:issues|pull)/(?P<url_number>\d{{1,10}})"
    rf"|(?:(?P<repo>{REPOSITORY})?#|GH-)(?P<number>\d{{1,10}}))"
)
REFERENCE = NUMBERED + r"(?!\w)"
CLOSING = re.compile(
    KEYWORD + r"(?:[^\S\n]*:[^\S\n]*(?:\n[^\S\n]*)?|[^\S\n]+(?:\n[^\S\n]*)?|\n[^\S\n]*|(?=#))"  # at most one line break
    + REFERENCE,
    re.IGNORECASE,
)
COMMENT = re.compile(r"<!--(?:>|->|(?s:.*?)(?:--!?>|(?P<open>\Z)))")
# A tag close to how the HTML standard reads it: a value right after "=" may be quoted, and "<!", "<?" and "</" before
# anything but a letter start a comment that ends at the first ">". Nothing is given back, so each text is read once.
STANDARD_TAG = r"""</?[A-Za-z](?:[^>=]|=\s*(?:"[^"]*"|'[^']*')?)*+(?:>|\Z)|<(?:[!?]|/(?![A-Za-z]))[^>]*+(?:>|\Z)"""
# Where a piece of markup ends depends on the reader, so raw HTML is read in each of these ways: as the standard says,
# a tag ends at the first ">" or at the first one outside quotes, a comment counts as a comment, as a tag or up to a
# stray "-->", and nothing is markup, for a keyword inside a tag.
TAGS = (r"<[^<>]*>", r"""<(?:[^<>"']|"[^"<]*"|'[^'<]*')*>""")
MARKUPS = tuple(
    re.compile(pattern)
    for pattern in (f"{COMMENT.pattern}|{STANDARD_TAG}", *TAGS, *(f"{COMMENT.pattern}|{tag}" for tag in TAGS), TAGS[0] + r"(?:[^<>]*--!?>)*", r"(?!)")
)
# Raw HTML that every reader takes apart in the same way, read from its start: text, a "<" that opens nothing, a closed
# comment, and a tag in the plain form, with no quote, "<", ">" or "=" where readers may differ. All else is unclear: also
# "--" in a comment, which makes it text for older Markdown readers, and a tab or line break in a quoted value, which
# drops out of a link address.
CLEAR_COMMENT = re.compile(r"<!--(?!-?>)(?:[^-]|-(?!-))*+-->")
BREAK = r"&(?:\#0*+(?:9|1[03])(?![0-9])|\#[xX]0*+[9aAdD](?![0-9a-fA-F])|Tab;|NewLine;)"
CLEAR_MARKUP = re.compile(
    rf"""(?:[^<]
    |<(?![A-Za-z/!?])
    |{CLEAR_COMMENT.pattern}
    |</[A-Za-z][A-Za-z0-9-]*+[ \t\r\n\f]*+>
    |<[A-Za-z][A-Za-z0-9-]*+
        (?:[ \t\r\n\f]++[A-Za-z_:][A-Za-z0-9_.:-]*+
            (?:[ \t\r\n\f]*=[ \t\r\n\f]*(?:"(?:[^"<>&\t\r\n]|(?!{BREAK})&)*+"|'(?:[^'<>&\t\r\n]|(?!{BREAK})&)*+'|(?:[^\s"'=<>`&]|(?!{BREAK})&)++))?+)*+
        [ \t\r\n\f]*+/?>
    )*+""",
    re.VERBOSE,
)
# A keyword in text whose markup is replaced by HOLE. A hole may stand between any two letters and parts words.
HOLE = "\1"
HOLED_WORD = (
    r"(?<!\w)(?:"
    + "|".join(f"{HOLE}*".join(word) for word in "closes closed close fixes fixed fix resolves resolved resolve".split())
    + ")"
)
HOLED_KEYWORD = re.compile(
    HOLED_WORD + rf"(?:(?P<gap>[ {HOLE}]+:?[ {HOLE}]*|:[ {HOLE}]*)|(?=[#<]))",
    re.IGNORECASE,
)
# The gap may stand before the link or in its words; a number needs none, as in "closes#33".
KEYWORD_BEFORE_LINK = re.compile(HOLED_WORD + rf"(?P<gap>[ {HOLE}]*:?[ {HOLE}]*)\Z", re.IGNORECASE)
GAP_IN_LINK = (" ", ":", "#", HOLE)
GAP = re.compile(rf"[\s{HOLE}]+")
SPACE = re.compile(rf"[\s{HOLE}]")  # in text, where a literal HOLE is no markup
LINK_TAG = re.compile(r"</?a(?![a-z0-9-])", re.IGNORECASE)
HOLED_REFERENCE = re.compile(NUMBERED, re.IGNORECASE)
TASK = re.compile(r"\A\[(?P<box>[ xX])\](?:\s+|\Z)")
# The block parser skips text below its nesting limit. This limit is out of reach: deeper text ends in a RecursionError.
MARKDOWN = MarkdownIt("commonmark", {"maxNesting": 100_000, "strikethrough_single_tilde": True}).enable("strikethrough")
MARKUP = re.compile(r"\0\([^\0]*\0\)|\0[<>]|[*_`]")
# A requirement title with words after it; "acceptance of" something is no list of requirements.
EXTENDED_TITLE = re.compile(r"(acceptance criteria|acceptance(?! of\b)|done when)\b")
LABEL = re.compile(  # a title with a separator, or with nothing but a remark in brackets after it
    r"\W*(?:acceptance criteria|acceptance|done when) ?(?:\([^()]*\)(?:\W*\Z| ?[:\u2013\u2014-])|[:\u2013\u2014-])", re.IGNORECASE
)
COVERS = re.compile(r"covers:? #(?P<number>\d{1,10}):?", re.IGNORECASE)
PLAIN_HEADING = frozenset("text strong_open strong_close em_open em_close".split())
PLAIN_ITEM = PLAIN_HEADING | frozenset("code_inline softbreak hardbreak link_open link_close".split())
# One step through raw HTML from its start: text, a closed comment, or a tag that holds nothing but its name.
PLAIN_HTML = re.compile(r"(?P<text>[^<]+)|<!--(?:>|->|(?s:.*?)--!?>)|</?(?P<name>[a-z][a-z0-9]*) ?/?>", re.IGNORECASE)
LINE_BREAK = re.compile(r"<br\b", re.IGNORECASE)
SECTION_TOKENS = frozenset(
    "heading_close bullet_list_open bullet_list_close ordered_list_open ordered_list_close".split()
)
WORDS = re.compile(r"\w(?s:.*\w)?")
LABEL_LEVEL = 7  # a label line ranks below every heading
ARROW = re.compile(r"->|→")
# The marks of a code span hold a NUL, which the parser never leaves in a text: a typed backtick is no code span. The
# two differ, so the text between two spans is no span either.
CODE_START, CODE_END = "\0<", "\0>"
# Link addresses and image addresses in titles never match the same words in plain text.
ADDRESS_START, ADDRESS_END = "\0(", "\0)"
EVIDENCE = re.compile(r"\0<[^\0\w]*\w[^\0]*\0>|https?://[^\s<>\0]+")

Runner = Callable[..., "subprocess.CompletedProcess[str]"]


class CheckError(Exception):
    """An input could not be read or an issue could not be fetched; nothing was judged."""


@dataclass
class Item:
    """One list item of an issue."""

    section: str  # title of the heading or requirement label above the item, normalised
    task: bool = False
    parts: list[str] = field(default_factory=list)  # text of each block, never empty

    @property
    def text(self) -> str:
        """The whole text of the item."""
        return " ".join(self.parts)


@dataclass
class Coverage:
    """What the "Covers #N" sections of a pull request body say about one issue."""

    lines: list[str] = field(default_factory=list)  # items in the accepted form
    refused: list[str] = field(default_factory=list)  # source text of the other items
    after_html: bool = False  # a section stands below raw HTML and was not read


def html_words(fragment: str, tag: str = " ") -> str:
    """Raw HTML of an issue without closed comments and bare tags; tag is put in place of each such tag.

    From the first "<" that starts neither, the rest stays as it is written: this check does not work out what a page
    would show of it, and a requirement must not lose words.
    """
    parts: list[str] = []
    end = 0
    while step := PLAIN_HTML.match(fragment, end):
        end = step.end()
        if step["name"]:
            parts.append("\n" if step["name"].casefold() == "br" else tag)
        else:
            parts.append(step["text"] or " ")
    return unescape("".join(parts) + fragment[end:])


def keep_boxes(state: StateInline, silent: bool) -> bool:
    """Keep a leading box as text without losing links and images that refer to x."""
    if state.pos or not state.env.get("boxes") or not TASK.match(state.src):
        return False
    state.pos = len("[x]")
    if not silent:
        state.push("text", "", 0).content = state.src[:state.pos]
    return True


MARKDOWN.inline.ruler.before("link", "keep_boxes", keep_boxes)


def parse(text: str, *, boxes: bool = False) -> list[Token]:
    """The Markdown blocks of a text; with boxes, "[x]" is a checked box even where the text defines a link "x"."""
    try:
        return MARKDOWN.parse(text, {"boxes": boxes})
    except RecursionError as exc:
        raise CheckError("Markdown is nested too deeply to be read") from exc


def link_or_image(child: Token, *, title: bool) -> str:
    """Quote an image in a requirement and mark other addresses as hidden."""
    address = child.attrGet("href") or child.attrGet("src") or ""
    if child.type == "image" and not title:
        return f"![{own_words(child)}]({address})"
    if not address:
        return " "
    return f"{ADDRESS_START}{address}{ADDRESS_END} "


def visible(token: Token, *, title: bool = False) -> str:
    """The text of an inline token with code spans and the address of each link marked.

    Raw HTML goes through html_words; for a title every tag is dropped, so that none hides a list of requirements.
    """
    shown: list[str] = []
    for child in token.children or []:
        if child.type in ("softbreak", "hardbreak"):
            shown.append("\n")
        elif child.type == "code_inline":
            shown.append(f"{CODE_START}{child.content}{CODE_END}")
        elif child.type == "html_inline":
            if title and not child.content.startswith("<!--"):
                shown.append("\n" if LINE_BREAK.match(child.content) else "")
            else:
                shown.append(html_words(child.content, ""))
        elif child.type == "image" or (child.type == "link_open" and child.markup != "autolink"):
            shown.append(link_or_image(child, title=title))
        else:
            shown.append(child.content if child.type == "text" else "")
    return "".join(shown)


def quoted_text(text: str) -> str:
    """The start of a text on one line, as a finding shows it."""
    for mark, sign in ((CODE_START, "`"), (CODE_END, "`"), (ADDRESS_START, ""), (ADDRESS_END, "")):
        text = text.replace(mark, sign)
    return " ".join(text.split())[:MAX_QUOTE_CHARS]


def own_words(child: Token) -> str:
    """The words of text, of code or of a picture, whose text the parser leaves with its entities unread."""
    if child.type == "image":
        return unescape(child.content)
    return child.content if child.type in ("text", "code_inline") else ""


def inline_source(token: Token) -> str:
    """The text of an inline token of the body with its raw HTML as it is written, without the addresses of links.

    Text is escaped, so that a "<" in it opens no tag. A clear comment keeps its place but loses its words.
    """
    shown: list[str] = []
    children = token.children or []
    for index, child in enumerate(children):
        if child.type in ("softbreak", "hardbreak"):
            shown.append(" ")
        elif child.type == "link_open":
            shown.append("|" if child.markup != "autolink" and starts_with_number(children, index + 1) else "")
        elif child.type == "html_inline":
            shown.append("<!---->" if CLEAR_COMMENT.fullmatch(child.content) else child.content)
        else:
            shown.append(escape(own_words(child)))
    return "".join(shown)


def link_words(children: list[Token], start: int) -> str:
    """The words of the link whose first child has this index, with a hole for each piece of raw HTML.

    A raw link tag ends the link for a reader. It leaves a "<" after its hole, so that no number after it starts the words.
    """
    words: list[str] = []
    for index in range(start, len(children)):  # no slice: a copy per link takes quadratic time
        child = children[index]
        if child.type == "link_close":
            break
        if child.type in ("softbreak", "hardbreak"):
            words.append(" ")
        elif child.type == "html_inline":
            words.append(f"{HOLE}<" if LINK_TAG.match(child.content) else HOLE)
        else:
            words.append(SPACE.sub(" ", own_words(child)))
    return "".join(words)


def starts_with_number(children: list[Token], start: int) -> bool:
    """Whether the words of a link start with an issue number: GitHub goes by the address of such a link instead."""
    return HOLED_REFERENCE.match(link_words(children, start).replace(HOLE, "").lstrip(" :")) is not None


def linked_references(token: Token) -> Iterator[str]:
    """A plain line for the address of each link right after a closing keyword.

    Only the end of the text before a link is kept, so each paragraph is read once whatever number of links it holds.
    Markup and other links may stand in the keyword or after it; they part nothing.
    """
    before = ""
    children = token.children or []
    for index, child in enumerate(children):
        if child.type == "link_open":
            keyword = KEYWORD_BEFORE_LINK.search(before)
            if keyword and (keyword["gap"] or link_words(children, index + 1).startswith(GAP_IN_LINK)):
                yield f"Closes {child.attrGet('href')}"
        elif child.type == "html_inline":
            before += HOLE
        elif child.type in ("softbreak", "hardbreak"):
            before += " "
        else:
            before += own_words(child).replace(HOLE, " ")
        before = GAP.sub(joined_gap, before)[-MAX_BEFORE_LINK:]


def joined_gap(gap: re.Match[str]) -> str:
    """A run of spaces and holes as at most one of each."""
    return (" " if gap[0].strip(HOLE) else "") + (HOLE if HOLE in gap[0] else "")


def html_references(source: str) -> list[str]:
    """Text with raw HTML as texts to search: as it is written, and a plain line for each reference markup may hide."""
    texts = [" ".join(unescape(source).split())]
    for markup in MARKUPS:
        texts += holed_references(source, markup)
    return texts


def holed_references(source: str, markup: re.Pattern[str]) -> list[str]:
    """A plain line for each reference a keyword closes when markup may stand anywhere in the two.

    The address may also stand in the markup right after the keyword, finished or not, where another number can come
    first. So every reference after the first such keyword counts.
    """
    source = source.replace(HOLE, " ")
    ends = [match.end() for match in markup.finditer(source)]
    holed = one_line(markup.sub(HOLE, source))
    plain = holed.replace(HOLE, "")
    found_numbers: dict[str, None] = {}  # each once: a text may repeat one a million times
    seen = holes = 0
    all_later = False
    for keyword in HOLED_KEYWORD.finditer(holed):
        end = keyword.end()
        word_end = end if keyword["gap"] is None else keyword.start("gap")
        word_holes = holes + holed.count(HOLE, seen, word_end)
        holes, seen = word_holes + holed.count(HOLE, word_end, end), end
        if found := HOLED_REFERENCE.match(plain, end - holes):
            found_numbers[found[0]] = None
        if not all_later and (holes > word_holes or holed.startswith("<", end)):
            all_later = True
            later = one_line(source[ends[word_holes - 1] if word_holes else 0:])
            start = word_end - holed.rfind(HOLE, 0, word_end) - 1
            found_numbers.update((found[0], None) for found in HOLED_REFERENCE.finditer(later, start))
    return [f"Closes {number}" for number in found_numbers]


def one_line(source: str) -> str:
    """Raw HTML with its entities read and with single spaces, one also at the start and the end if there was any."""
    return " ".join(f"|{unescape(source)}|".split())[1:-1]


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
    extended = EXTENDED_TITLE.match(title)
    if not extended:
        return title
    shown = " ".join(MARKUP.sub("", line).split())
    is_label = not label or title == extended[1] or LABEL.match(shown) or shown.endswith(":")
    return extended[1] if is_label else title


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


def covers_number(heading: Token) -> int | None:
    """The issue number of a heading that says "Covers #N" and nothing else."""
    if any(child.type not in PLAIN_HEADING for child in heading.children or []):
        return None
    match = COVERS.fullmatch(" ".join(visible(heading).split()))
    return int(match["number"]) if match else None


def item_line(token: Token, *, first: bool = True) -> tuple[str, str | None]:
    """Separate a leading task box from the visible text only if it starts the inline source."""
    text = visible(token)
    if first and (marker := TASK.match(token.content)):
        return TASK.sub("", text, count=1), marker["box"]
    return text, None


def plain_line(block: list[Token]) -> str | None:
    """The text of a list item in the accepted form, None for any other item."""
    if [token.type for token in block] != ["paragraph_open", "inline", "paragraph_close"]:
        return None
    children = block[1].children or []
    if any(child.type not in PLAIN_ITEM for child in children) or has_unclear_link(children):
        return None
    text, box = item_line(block[1])
    return None if box == " " or not any(EVIDENCE.search(evidence) for _, evidence in splits(text)) else text


def has_unclear_link(children: list[Token]) -> bool:
    """Whether a link shows no word, or holds an arrow: a reader does not see the address that would stand before it."""
    shown: str | None = None
    for child in children:
        if child.type == "link_open":
            shown = ""
        elif child.type == "link_close" and shown is not None:
            if not WORDS.search(shown) or ARROW.search(shown):
                return True
            shown = None
        elif shown is not None:
            shown += child.content
    return False


def coverage(body: str) -> dict[int, Coverage]:
    """Read the lists right below the headings "Covers #N"; every other block but a hidden comment ends a section.

    A section below raw HTML is not read: the HTML may fold it away or strike it out, and this check does not work out
    whether it does.
    """
    found: dict[int, Coverage] = {}
    number: int | None = None
    tokens = parse(body, boxes=True)
    start, after_html = 0, False
    for index, token in enumerate(tokens):
        after_html = after_html or has_html(token)
        if token.level == 0 and token.type == "heading_open":
            number = covers_number(tokens[index + 1])
            if number is not None and after_html:
                found.setdefault(number, Coverage()).after_html = True
                number = None
        elif token.level == 0 and token.type not in SECTION_TOKENS and not is_hidden(token):
            number = None
        elif token.level == 1 and token.type == "list_item_open":
            start = index + 1
        elif token.level == 1 and token.type == "list_item_close" and number is not None:
            block, entry = tokens[start:index], found.setdefault(number, Coverage())
            line = plain_line(block)
            if line is None:
                entry.refused.append(" ".join(part.content for part in block))
            else:
                entry.lines.append(line)
    return found


def without_comments(fragment: str) -> str:
    """HTML without the comments that every reader hides."""
    return CLEAR_COMMENT.sub("", fragment).strip()


def has_html(token: Token) -> bool:
    """Whether a block holds raw HTML other than comments that every reader hides."""
    return any(
        part.type in ("html_block", "html_inline") and bool(without_comments(part.content))
        for part in [token, *(token.children or [])]
    )


def is_hidden(token: Token) -> bool:
    """Whether a block is nothing but comments that every reader hides."""
    return token.type == "html_block" and not without_comments(token.content)


def list_items(text: str) -> list[Item]:
    """Return every list item of an issue with the section it stands in."""
    items: list[Item] = []
    open_items: list[Item] = []
    sections = Sections()
    heading, quoted = 0, False
    for token in parse(text, boxes=True):
        if token.type == "heading_open":
            heading, quoted = int(token.tag[1:]), token.level > 0
        elif token.type == "heading_close":
            heading = 0
        elif token.type == "list_item_open":
            open_items.append(Item(sections.title))
            items.append(open_items[-1])
        elif token.type == "list_item_close":
            open_items.pop()
        elif open_items:
            add_block(open_items[-1], token)
        elif heading and token.type == "inline":
            sections.heading(visible(token, title=True), heading, quoted)
        elif token.type == "inline":
            sections.paragraph(visible(token, title=True))
    return items


def add_block(item: Item, token: Token) -> None:
    """Append one block to an item; a task marker counts only at its start."""
    text = written = ""
    if token.type == "inline":
        text, box = item_line(token, first=not item.parts and not item.task)
        written = token.content
        if box is not None:
            item.task = True
            written = TASK.sub("", written, count=1)
    elif token.type == "html_block":
        text, written = html_words(token.content), token.content
    elif token.type in ("fence", "code_block") and not item.parts:
        text = token.content
    # A lone tag leaves no text; quote it as written, without comments.
    text = (text if normalise(text) else COMMENT.sub(" ", written)).strip()
    if text:
        item.parts.append(text)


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


def uncovered(number: int, issue: str, stated: Coverage) -> list[str]:
    """Findings for one closed issue."""
    wanted = requirements(issue)
    if not wanted:
        return [f"issue #{number} lists no requirements; add a 'Done when' list to it or write 'Refs #{number}'"]
    have = {
        requirement for line in stated.lines for requirement, evidence in splits(line) if EVIDENCE.search(evidence)
    }
    refused = [
        f"item under 'Covers #{number}' is not one plain line '<requirement> -> <evidence>' with a code span or URL: "
        f"\"{quoted_text(text)}\""
        for text in stated.refused
    ]
    if stated.after_html:
        refused.append(f"section 'Covers #{number}' stands below raw HTML, which may hide it; move it above the HTML")
    return refused + [
        f"issue #{number} requirement not covered under 'Covers #{number}' with a code span or URL: "
        f"\"{quoted_text(text)}\""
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


def body_sources(body: str) -> Iterator[tuple[str, bool]]:
    """Each paragraph or code block of the body as written, and whether raw HTML stands in it.

    Raw HTML blocks that follow each other are read as one, because nothing separates them on the page.
    """
    for is_html, group in groupby(parse(body), key=lambda token: token.type == "html_block"):
        if is_html:
            yield "".join(token.content for token in group if not is_hidden(token)), True
            continue
        for token in group:
            yield (inline_source(token), has_inline_html(token)) if token.type == "inline" else (escape(token.content), False)


def has_inline_html(token: Token) -> bool:
    """Whether raw HTML stands in a paragraph, a clear comment included."""
    return any(child.type == "html_inline" for child in token.children or [])


def body_references(body: str) -> str:
    """The text of the body in which closing keywords count, one paragraph, code block or linked issue per part."""
    parts: dict[str, None] = {}  # each once: the readings of raw HTML mostly agree
    for source, has_markup in body_sources(body):
        parts.update(dict.fromkeys(html_references(source) if has_markup else [unescape(source)]))
    for token in parse(body):
        parts.update(dict.fromkeys(linked_references(token)))
    return "\n\n".join(part for part in parts if part)


def unclear_markup(body: str) -> list[str]:
    """A finding for each text with raw HTML that readers may take apart differently.

    Such HTML can hide a closing reference from this check, also one in a later paragraph, whatever way it reads the
    text. The finding quotes the text from the first tag or comment that is not in the plain form.
    """
    rests = [
        source[CLEAR_MARKUP.match(source).end():]
        for source, has_markup in body_sources(body)
        if has_markup
    ]
    return [
        f"unclear raw HTML may hide a closing reference, from here: {quoted_text(rest)!r}; close every tag, quote and "
        "comment, write &lt; and &gt; for the signs in text and attribute values, "
        'and use no "--" in a comment and no tab or line break in an attribute value'
        for rest in rests
        if rest
    ][:MAX_UNCLEAR]


def check(repo: str, body: str, messages: str, offline: dict[int, str], run: Runner) -> list[str]:
    """Judge every closing reference of the body and of the texts a merge copies into the commit message."""
    references = closing_references(f"{body_references(body)}\n\n{messages}", repo)
    local = [number for target, number in references if target.casefold() == repo.casefold()]
    if len(local) > MAX_ISSUES:
        raise CheckError(f"closes {len(local)} issues, at most {MAX_ISSUES} can be checked")
    findings = unclear_markup(body)
    findings += [
        f"cannot check {target}#{number} from here; write Refs"
        for target, number in references
        if target.casefold() != repo.casefold()
    ]
    stated = coverage(body) if local else {}
    for number in local:
        if number in offline:
            issue = {"body": offline[number]}
        else:
            issue = fetch_issue(repo, number, run)
        if "pull_request" in issue:
            findings.append(f"#{number} is a pull request, not an issue; write Refs")
        else:
            findings.extend(uncovered(number, issue["body"] or "", stated.get(number, Coverage())))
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
