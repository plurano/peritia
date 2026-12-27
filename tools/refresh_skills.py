#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Bring already adopted skills to the checked-out commit of their upstream repository.

Each skill of the named sources is staged again with the adoption pipeline (adopt_skills.stage_one, the Markdown and
HISS gates, the licence checks) and replaces the present copy only when it passes all of them. Without --apply the
tool prints what would change. All replacements and the metadata move into place together or not at all. A skill keeps
its present copy and is reported when

- it holds hand edits the pipeline cannot repeat, recorded in ORIGIN.md or found by comparing it with the recorded
  upstream commit (manual),
- upstream declares another licence than ORIGIN.md records and --relicense does not name it, or nothing upstream states
  the recorded licence any more (licence), or
- its folder is gone upstream or a gate refuses the new text (refused).
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Any

import adopt_skills
import check_skills
from candidates import AGGREGATOR_UPSTREAM_KEYS, identify_licence_text
from licence_policy import (
    SPDX_IDS,
    candidate_licence_id,
    find_folder_licence_file,
    normalise_licence,
    reuse_terms,
)

FIELDS = ('skill', 'verdict', 'old', 'new', 'reason')
UPSTREAM_TEXT = re.compile(r'licence text from <https://github\.com/([^>]+)>')
# Notes the adoption pipeline writes itself; any other note marks a change made by hand.
PIPELINE_NOTES = re.compile('|'.join((
    r"markdown formatting normalized for this repository's markdown gate \(fence languages, blank lines, list numbering, "
    r'table spacing, emphasis lines as headings\), wording otherwise unchanged',
    r'front matter name updated to match directory name',
    r'added provenance and licence attribution',
    r'name changed from .+ to [a-z0-9-]+',
    r'code fences without a language marked text',
    r'licence text \S+ from the SPDX licence list, as upstream ships no full text for this skill',
    r'licence text from <https://github\.com/[^>]+> at commit [0-9a-f]{40}',
    r'omitted (?:repository furniture|agent workbench files) \(.+\)',
    r'omitted files the whitespace normalizer would change beyond whitespace \(.+\)',
    r'omitted files refused by (?:markdown|HISS) gate \(.+\)',
    r'normalized Markdown whitespace \(.+\)',
    r'applied review patches \(.+\)',
)))
PATCH_NOTE = re.compile(r'applied review patches \((.+)\)')
PATCHED_FILE = re.compile(r'([^\s(),]+) \(')
# Layout the Markdown gate may change: list markers, heading marks, table rules, emphasis lines turned into headings.
LIST_MARKER = re.compile(r'^(?:[-*+]|\d+[.)])[ \t]+')
TABLE_RULE = re.compile(r'[|:\- \t]+')
HEADING = re.compile(r'#+[ \t]*(.*?)[ \t]*#*')
EMPHASIS_LINE = re.compile(r'(\*\*|__|\*|_)(.+?):?\1:?')
SOURCE_FIELDS = (*AGGREGATOR_UPSTREAM_KEYS, 'source_type')
ADDED_FENCE_LANGUAGE = re.compile(r'^([ \t>]*(?:[-*+] |\d+[.)] )?[ \t]*(?:`{3,}|~{3,}))[ \t]*text[ \t]*$', re.MULTILINE)
NAME_LINE = re.compile(r'^name:.*$', re.MULTILINE)

READ_MAX_AGE_SECONDS = 24 * 60 * 60


class CachedReader:
    """Ask the forge once per endpoint: many skills share one licence repository, and runs repeat.

    Answers stay in folder for a day. A missing page is remembered for this run only; other failures are not kept.
    """

    def __init__(self, reader, folder: Path):
        """Keep the reader that asks the forge and the folder for its answers."""
        self.reader = reader
        self.folder = folder
        self.missing: dict[str, Exception] = {}

    def __call__(self, endpoint: str) -> Any:
        """Return the answer for one endpoint, from the folder when it is less than a day old."""
        if endpoint in self.missing:
            raise self.missing[endpoint]
        kept = self.folder / f'{hashlib.sha256(endpoint.encode()).hexdigest()}.json'
        if kept.is_file() and time.time() - kept.stat().st_mtime < READ_MAX_AGE_SECONDS:
            return json.loads(kept.read_text(encoding='utf-8'))
        try:
            answer = self.reader(endpoint)
        except Exception as error:
            if '404' in str(error):
                self.missing[endpoint] = error
            raise
        self.folder.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=self.folder, suffix='.part', delete=False) as part:
            json.dump(answer, part)
        Path(part.name).replace(kept)
        return answer


def origin_row(skill: Path) -> dict[str, str]:
    """Read ORIGIN.md as an adoption row with the recorded commit and notes."""
    text = (skill / 'ORIGIN.md').read_text(encoding='utf-8')
    record = check_skills.fields(text)
    path = re.search(r'^path:[ \t]*(.*)$', text, re.MULTILINE)
    folder = path.group(1).strip().removesuffix('SKILL.md').rstrip('/') if path else ''
    return {'source': adopt_skills.extract_source(skill / 'ORIGIN.md'), 'skill_name': skill.name,
            'path': 'SKILL.md' if folder in ('', '.') else f'{folder}/SKILL.md',
            'licence': record.get('licence', '').strip(), 'commit': record.get('commit', '').strip(),
            'author': record.get('author', '').strip(), 'changes': record.get('changes', '').strip()}


def hand_edits(changes: str) -> list[str]:
    """Return the notes that the adoption pipeline does not write."""
    return [note for note in changes.split('; ') if note and not PIPELINE_NOTES.fullmatch(note)]


def missing_patches(changes: str, patches: Path) -> list[str]:
    """Return the files ORIGIN.md calls patched whose patch is no longer in the patch folder of the skill."""
    notes = [match.group(1) for note in changes.split('; ') if (match := PATCH_NOTE.fullmatch(note))]
    return [name for note in notes for name in PATCHED_FILE.findall(note) if not (patches / f'{name}.patch').is_file()]


def wording(text: str) -> str:
    """Return every character of a Markdown text except the layout the pipeline itself changes in it."""
    lines = []
    for line in ADDED_FENCE_LANGUAGE.sub(r'\1', NAME_LINE.sub('', text, count=1)).splitlines():
        line = LIST_MARKER.sub('', line.strip())
        if TABLE_RULE.fullmatch(line):
            continue
        if match := HEADING.fullmatch(line):
            line = match.group(1)
        elif match := EMPHASIS_LINE.fullmatch(line):
            line = match.group(2)
        lines.append(''.join(line.split()))
    return ''.join(lines)


def without_patch(root: Path, skill: str, name: str, now: bytes) -> list[bytes]:
    """Return the texts a patched file can have had before its patch; none when no known patch explains it.

    The patch in the working tree may already be the one for the next refresh, so the committed one counts as well.
    A file that does not hold its patch yet counts as it is.
    """
    relative = f'{adopt_skills.PATCHES_DIR}/{skill}/{name}.patch'
    patches = [(root / relative).read_bytes()]
    try:
        patches.append(adopt_skills.git(root, 'show', f'HEAD:{relative}'))
    except (adopt_skills.Refused, subprocess.SubprocessError):  # Not committed, or no repository.
        pass
    texts = [now]
    for patch in patches:
        with tempfile.TemporaryDirectory(prefix='refresh-patch-') as folder:
            target = Path(folder) / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(now)
            try:
                adopt_skills.command(['git', 'apply', '--reverse', '--whitespace=nowarn', '-'], cwd=folder, data=patch)
            except (adopt_skills.Refused, OSError, subprocess.SubprocessError):
                continue
            texts.append(target.read_bytes())
    return texts


def missing_files(row: dict[str, str], checkout: Path, skill: Path) -> list[str]:
    """Return the files of the recorded commit that the skill lacks although no note says they were left out."""
    folder = PurePosixPath(row['path']).parent
    entries, _ = adopt_skills.filter_entries(adopt_skills.tree_files(checkout, row['commit'], folder), folder)
    omitted = ' '.join(note for note in row['changes'].split('; ') if note.startswith('omitted '))
    names = [entry[0].as_posix() for entry in entries if not adopt_skills.is_licence_name(entry[0].name)]
    return [name for name in names if not (skill / name).is_file()
            and not re.search(rf'(?<![\w./-]){re.escape(name)}(?![\w/-])', omitted)]


def upstream_bytes(checkout: Path, commit: str, path: str) -> bytes | None:
    """Return a file at the recorded commit, or None when upstream had no such file."""
    if not adopt_skills.git(checkout, 'ls-tree', '--name-only', commit, '--', path):
        return None
    return adopt_skills.git(checkout, 'show', f'{commit}:{path}', allow_fetch=True)


def unrecorded_edits(row: dict[str, str], checkout: Path, skill: Path, root: Path) -> list[str]:
    """Return the files that say something else than upstream at the recorded commit, without a patch that explains it.

    Markdown is compared without its layout, as the pipeline changes only that; every other file by its bytes. A file
    of upstream that is gone here without a note counts as edited.
    """
    patches = root / adopt_skills.PATCHES_DIR / skill.name
    try:
        adopt_skills.git(checkout, 'cat-file', '-e', f"{row['commit']}^{{commit}}")
    except adopt_skills.Refused:  # A shallow clone lacks the older commit.
        adopt_skills.git(checkout, 'fetch', '--quiet', '--depth', '1', 'origin', row['commit'], allow_fetch=True)
    folder = row['path'].removesuffix('SKILL.md')
    edited = missing_files(row, checkout, skill)
    for path in sorted(skill.rglob('*'))[:check_skills.MAX_SKILL_ENTRIES]:
        name = path.relative_to(skill).as_posix()
        if path.is_dir() or name == 'ORIGIN.md' or adopt_skills.is_licence_name(name):
            continue
        before, now = upstream_bytes(checkout, row['commit'], folder + name), path.read_bytes()
        if before == now:
            continue
        texts = without_patch(root, skill.name, name, now) if (patches / f'{name}.patch').is_file() else [now]
        if before in texts:
            continue
        if before is not None and path.suffix.lower() in adopt_skills.MARKDOWN_EXTENSIONS:
            try:
                if wording(before.decode('utf-8')) in {wording(text.decode('utf-8')) for text in texts}:
                    continue
            except UnicodeDecodeError:
                pass  # Undecodable content is an edit, never a formatting change.
        edited.append(name)
    return edited


class LicenceChanged(ValueError):
    """Raised when nothing upstream states the recorded licence."""


def licence_evidence(row: dict[str, str], names: list[str], repository_text: str, declared: str,
                     recorded_text: str = '') -> str:
    """Choose where the licence text comes from.

    The text of the SPDX list stands in only for a licence the skill itself declares. Otherwise an upstream that changes
    its licence file would keep the recorded licence here. For the same reason a repository that stated the recorded
    licence in recorded_text, its licence file at the recorded commit, and states another one now needs a reader.
    """
    if match := UPSTREAM_TEXT.search(row['changes']):
        return f'upstream:{match.group(1)}'
    if any(adopt_skills.is_licence_name(name) for name in names):
        return 'folder'
    found = identify_licence_text(repository_text)
    if found and found in normalise_licence(row['licence'])[:2]:
        return 'repository'
    before = identify_licence_text(recorded_text)
    if before and before in normalise_licence(row['licence'])[:2]:
        raise LicenceChanged(f"the repository licence was {before} and is now {found or 'no known licence text'}")
    if declared == row['licence']:
        return f"spdx:{row['licence']}"
    raise LicenceChanged(f"recorded {row['licence']}, upstream has {found or 'no known licence text'} and the skill declares none")


def declared_licence(text: str) -> str:
    """Return the SPDX id the upstream front matter declares in either spelling, or an empty string."""
    front = check_skills.front_matter(text, require_string_licence=True)
    spdx, _, known = normalise_licence(front.get('license') or front.get('licence') or '')
    return spdx if known else ''


def moved_source(before: str, now: str) -> str:
    """Say which source field of the front matter names another repository than at the recorded commit, if any."""
    old, new = (check_skills.front_matter(text) for text in (before, now))
    return ', '.join(f'{key} was {old.get(key)} and is now {new.get(key)}' for key in SOURCE_FIELDS
                     if old.get(key) != new.get(key))


def same_text(old: Path, new: Path) -> bool:
    """Compare two skill folders, leaving out ORIGIN.md."""
    def files(folder: Path) -> dict[str, bytes]:
        """Map each path below folder to its bytes."""
        return {path.relative_to(folder).as_posix(): path.read_bytes() for path in sorted(folder.rglob('*'))
                if path.is_file() and path.name != 'ORIGIN.md'}
    return files(old) == files(new)


def stage_refresh(row: dict[str, str], pin: str, staging: Path, present: Path, stage,
                  declared: str) -> tuple[Path, bool]:
    """Stage one skill at pin and return it with whether its text changed; raise when a check refuses it."""
    checkout, folder = adopt_skills.checkout_for(stage.checkouts, row, pin)
    names = [entry[0].name for entry in adopt_skills.tree_files(checkout, pin, folder) if len(entry[0].parts) == 1]
    _, repository_text = adopt_skills._repository_licence_text(checkout, pin, stage.apply)
    _, recorded_text = adopt_skills._repository_licence_text(checkout, row['commit'], False)
    row['licence_evidence'] = licence_evidence(row, names, repository_text.decode('utf-8', errors='replace'), declared,
                                               recorded_text.decode('utf-8', errors='replace'))
    spdx = candidate_licence_id(row['licence'], row['source'])
    if spdx is None:
        raise ValueError(f"licence {row['licence']} is not accepted from {row['source']}")
    skill, _, folder, state, templates = adopt_skills.stage_one(row, pin, staging, stage, spdx)
    # The Markdown gate reads LICENSE.md as a document; a licence text must stay as it is, so it ships as LICENSE.
    licence = find_folder_licence_file(skill)
    if licence is not None and licence.name == 'LICENSE.md' and row['licence_evidence'] == 'repository':
        meta = check_skills.front_matter((skill / 'SKILL.md').read_text(encoding='utf-8'))
        if not any(check_skills.licence_pointer_name(meta.get(key) or '') == licence.name for key in ('license', 'licence')):
            licence.rename(skill / 'LICENSE')
    adopt_skills._check_staged_skill(skill, templates, stage.licence_scan)
    changed = not same_text(present, skill)
    if changed:  # An unchanged text passed these gates when it was adopted, and make verify-all reads it again.
        gates = adopt_skills.GateOptions(adopt_skills.markdown_gate, adopt_skills.hiss_gate)
        adopt_skills.run_gates(stage.root, staging, skill, row, folder, pin, state, gates)
        adopt_skills._check_staged_skill(skill, templates, stage.licence_scan)
    return skill, changed


def kept_by_hand(row: dict[str, str], checkout: Path, skill: Path, root: Path) -> str:
    """Say why a refresh would lose work done by hand on this skill, or return an empty string."""
    patches = root / adopt_skills.PATCHES_DIR / skill.name
    if edits := hand_edits(row['changes']):
        return 'hand edits: ' + '; '.join(edits)
    if gone := missing_patches(row['changes'], patches):
        return 'review patch is gone: ' + ', '.join(gone)
    if edited := unrecorded_edits(row, checkout, skill, root):
        return 'differs from upstream at the recorded commit without a note: ' + ', '.join(edited)
    return ''


def refresh_one(skill: Path, stage, relicense: frozenset[str], ready: Path | None) -> dict[str, str]:
    """Stage one present skill anew, keep it in ready when it passes, and return its report row."""
    row = origin_row(skill)
    result = dict(zip(FIELDS, (skill.name, 'refused', row['commit'][:12], '', ''), strict=True))
    try:
        checkout = stage.checkouts / row['source'].replace('/', '__')
        pin = adopt_skills.git(checkout, 'rev-parse', 'HEAD').decode().strip()
        result['new'] = pin[:12]
        if pin == row['commit']:
            return result | {'verdict': 'current'}
        if reason := kept_by_hand(row, checkout, skill, stage.root):
            return result | {'verdict': 'manual', 'reason': reason}
        text = adopt_skills.git(checkout, 'show', f"{pin}:{row['path']}", allow_fetch=True)
        before = adopt_skills.git(checkout, 'show', f"{row['commit']}:{row['path']}", allow_fetch=True)
        if moved := moved_source(before.decode('utf-8'), text.decode('utf-8')):
            raise LicenceChanged(moved)
        declared = declared_licence(text.decode('utf-8'))
        if declared and declared != row['licence']:
            result['reason'] = f"recorded {row['licence']}, upstream declares {declared}"
            if declared not in relicense:
                return result | {'verdict': 'licence'}
            row['licence'] = declared
        with tempfile.TemporaryDirectory(prefix='refresh-gate-') as work:
            staging = Path(work)
            adopt_skills.prepare_staging(stage.root, staging)
            staged, changed = stage_refresh(row, pin, staging, skill, stage, declared)
            if ready is not None:
                shutil.copytree(staged, ready / skill.name)
        return result | {'verdict': 'refreshed' if changed else 'repinned'}
    except LicenceChanged as error:
        return result | {'verdict': 'licence', 'reason': str(error)}
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        return result | {'reason': ' '.join(str(error).split())[:300]}


def reuse_licence(reuse: str, name: str, spdx: str, author: str = '', source: str = '') -> str:
    """Set the licence of one skill in its REUSE.toml annotation, and its holder when the licence names one."""
    block = re.compile(r'(?<=path = \["skills/' + re.escape(name) + r'/\*\*"\]\n)(?:(?!\[\[).*\n)*')
    if len(blocks := block.findall(reuse)) != 1:
        raise ValueError(f'REUSE.toml: {len(blocks)} annotations for skills/{name}, expected 1')
    year = re.search(r'^SPDX-FileCopyrightText = \[?"(\d{4}) ', blocks[0], re.MULTILINE)
    if author and not year:
        raise ValueError(f'REUSE.toml: no copyright year for skills/{name}')
    expression, holders = reuse_terms(spdx, f'{year.group(1)} {author}' if author else '', source)
    values = {'SPDX-License-Identifier': expression} | ({'SPDX-FileCopyrightText': holders} if author else {})
    updated = blocks[0]
    for key, value in values.items():
        line = f'{key} = {json.dumps(value, ensure_ascii=False)}'
        updated, count = re.subn(rf'^{key} = .*$', lambda _, line=line: line, updated, flags=re.MULTILINE)
        if count != 1:
            raise ValueError(f'REUSE.toml: {count} {key} lines for skills/{name}, expected 1')
    return block.sub(lambda _: updated, reuse)


def staged_metadata(root: Path, staged: list[Path]) -> tuple[str, str]:
    """Return REUSE.toml and CREDITS.md in line with the staged skills."""
    reuse, credits_text = adopt_skills.initial_metadata(root)
    for skill in staged:
        origin = origin_row(skill)
        updated = reuse_licence(reuse, skill.name, origin['licence'], origin['author'], origin['source'])
        if updated != reuse:
            reuse = updated
            _, credits_text = adopt_skills.add_metadata(reuse, credits_text, origin, skill.name, '')
    return reuse, credits_text


def publish_refresh(root: Path, staging: Path) -> None:
    """Swap the skills staged below staging/skills into place with their metadata, or leave root as it was."""
    ready = staging / adopt_skills.SKILLS_DIR
    staged = sorted(path for path in ready.iterdir() if path.is_dir())[:check_skills.MAX_SKILLS]
    if not staged:
        return
    reuse, credits_text = staged_metadata(root, staged)
    (staging / adopt_skills.REUSE_FILE).write_text(reuse, encoding='utf-8')
    (staging / adopt_skills.CREDITS_FILE).write_text(credits_text, encoding='utf-8')
    licences = adopt_skills.sync_licences(root, reuse, staging=staging)
    replaced = staging / adopt_skills.REPLACED_DIR
    replaced.mkdir()
    undo = []
    try:
        for skill in staged:
            present = root / adopt_skills.SKILLS_DIR / skill.name
            undo.append(('move', replaced / skill.name, present))
            os.replace(present, replaced / skill.name)
        adopt_skills.write_index(root, target=staging / 'INDEX.tsv', staged_skills=ready)
        adopt_skills._commit_publish(root, staging, licences, staged, True)
    except BaseException as error:
        if failures := adopt_skills._rollback_publish(undo):
            raise adopt_skills._rollback_error(staging, failures) from error
        raise


def refresh(root: Path, checkouts: Path, sources: list[str], skills: list[str],
            relicense: frozenset[str], apply: bool) -> list[dict[str, str]]:
    """Refresh the present skills of the named sources, or only the named skills of them."""
    root, checkouts = root.resolve(), checkouts.resolve()
    wanted = {source.lower() for source in sources}
    if not apply:
        adopt_skills._reconcile_publish_journal(root, apply=False)
        return refresh_rows(root, checkouts, wanted, skills, relicense, None)
    with adopt_skills.output_lock(root / adopt_skills.APPLY_LOCK_PREFIX):
        adopt_skills._reconcile_publish_journal(root, apply=True)
        adopt_skills._check_output_symlinks(root)
        with adopt_skills._publication_staging(root) as staging:
            (staging / adopt_skills.SKILLS_DIR).mkdir()
            rows = refresh_rows(root, checkouts, wanted, skills, relicense, staging / adopt_skills.SKILLS_DIR)
            publish_refresh(root, staging)
    return rows


def refresh_rows(root: Path, checkouts: Path, wanted: set[str], skills: list[str],
                 relicense: frozenset[str], ready: Path | None) -> list[dict[str, str]]:
    """Stage the wanted skills and return their report rows; ready takes those that pass, None only previews."""
    folders = [path for path in adopt_skills._skill_directories(root / adopt_skills.SKILLS_DIR)
               if (path / 'ORIGIN.md').is_file() and adopt_skills.extract_source(path / 'ORIGIN.md').lower() in wanted]
    if unknown := set(skills) - {path.name for path in folders}:
        raise ValueError(f"no such skill of these sources: {', '.join(sorted(unknown))}")
    folders = [path for path in folders if not skills or path.name in skills]
    scan = check_skills.read_licence_scan(root)
    reader = CachedReader(adopt_skills.default_reader, checkouts / '.forge-reads')
    with tempfile.TemporaryDirectory(prefix='refresh-licences-') as cache:
        stage = adopt_skills.StageInputs(checkouts, root, set(), ready is not None, reader, Path(cache),
                                         adopt_skills.default_download_runner, scan)
        return [refresh_one(folder, stage, relicense, ready) for folder in folders]


def main(argv=None) -> int:
    """Print the refresh report; exit 1 when a skill was refused."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--checkouts', required=True, type=Path, help='folder of <owner>__<repository> clones')
    parser.add_argument('--root', type=Path, default=Path('.'))
    parser.add_argument('--source', action='append', required=True, help='upstream owner/repository, repeatable')
    parser.add_argument('--skill', action='append', default=[], help='refresh only this skill of the sources, repeatable')
    parser.add_argument('--relicense', action='append', default=[], choices=sorted(SPDX_IDS),
                        help='accept this licence where upstream now declares it, repeatable')
    parser.add_argument('--apply', action='store_true', help='replace the skills that pass every check')
    args = parser.parse_args(argv)
    rows = refresh(args.root, args.checkouts, args.source, args.skill, frozenset(args.relicense), args.apply)
    print('\t'.join(FIELDS))
    for row in rows:
        print('\t'.join(row[name] for name in FIELDS))
    return 1 if any(row['verdict'] == 'refused' for row in rows) else 0


if __name__ == '__main__':
    sys.exit(main())
