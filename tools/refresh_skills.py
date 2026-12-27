#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Bring already adopted skills to the checked-out commit of their upstream repository.

Each skill of the named sources is staged again with the adoption pipeline (adopt_skills.stage_one, the Markdown and
HISS gates, the licence checks) and replaces the present copy only when it passes all of them. Without --apply the
tool prints what would change. A skill keeps its present copy and is reported when

- its ORIGIN.md records hand edits the pipeline cannot repeat (manual),
- upstream declares another licence than ORIGIN.md records and --relicense does not name it (licence), or
- its folder is gone upstream or a gate refuses the new text (refused).
"""
import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import adopt_skills
import check_skills
from candidates import identify_licence_text
from licence_policy import SPDX_LOOKUP, find_folder_licence_file, normalise_licence

FIELDS = ('skill', 'verdict', 'old', 'new', 'reason')
UPSTREAM_TEXT = re.compile(r'licence text from <https://github\.com/([^>]+)>')
# Notes the adoption pipeline writes itself; any other note marks a change made by hand.
PIPELINE_NOTES = re.compile(
    r'^(?:markdown formatting normalized for this repository\'s markdown gate .*|front matter name updated to match directory name'
    r'|added provenance and licence attribution|name changed from \S+ to \S+|code fences without a language marked text'
    r'|licence text \S+ from the SPDX licence list, .*|licence text from <https://github\.com/[^>]+> at commit [0-9a-f]{40}|omitted (?:repository furniture|agent workbench'
    r' files|files the whitespace normalizer|files refused by) .*|normalized Markdown whitespace .*|applied review patches .*)$')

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
    return [note for note in changes.split('; ') if note and not PIPELINE_NOTES.match(note)]


def licence_evidence(row: dict[str, str], names: list[str], repository_text: str) -> str:
    """Choose where the licence text comes from; a repository text of another licence never stands in."""
    if match := UPSTREAM_TEXT.search(row['changes']):
        return f'upstream:{match.group(1)}'
    if any(adopt_skills.is_licence_name(name) for name in names):
        return 'folder'
    return 'repository' if identify_licence_text(repository_text) == row['licence'] else f"spdx:{row['licence']}"


def declared_licence(text: str) -> str:
    """Return the SPDX id the upstream front matter declares, or an empty string."""
    raw = check_skills.front_matter(text, require_string_licence=True).get('license') or ''
    spdx, _, known = normalise_licence(raw)
    return spdx if known else ''


def same_text(old: Path, new: Path) -> bool:
    """Compare two skill folders, leaving out ORIGIN.md."""
    def files(folder: Path) -> dict[str, bytes]:
        """Map each path below folder to its bytes."""
        return {path.relative_to(folder).as_posix(): path.read_bytes() for path in sorted(folder.rglob('*'))
                if path.is_file() and path.name != 'ORIGIN.md'}
    return files(old) == files(new)


def stage_refresh(row: dict[str, str], pin: str, staging: Path, present: Path, stage) -> tuple[Path, bool]:
    """Stage one skill at pin and return it with whether its text changed; raise when a check refuses it."""
    checkout, folder = adopt_skills.checkout_for(stage.checkouts, row, pin)
    names = [entry[0].name for entry in adopt_skills.tree_files(checkout, pin, folder) if len(entry[0].parts) == 1]
    _, repository_text = adopt_skills._repository_licence_text(checkout, pin, stage.apply)
    row['licence_evidence'] = licence_evidence(row, names, repository_text.decode('utf-8', errors='replace'))
    skill, _, folder, state, templates = adopt_skills.stage_one(row, pin, staging, stage, SPDX_LOOKUP[row['licence'].upper()])
    # The Markdown gate reads LICENSE.md as a document; a licence text must stay as it is, so it ships as LICENSE.
    licence = find_folder_licence_file(skill)
    if licence is not None and licence.name == 'LICENSE.md' and row['licence_evidence'] == 'repository':
        licence.rename(skill / 'LICENSE')
    adopt_skills._check_staged_skill(skill, templates, stage.licence_scan)
    changed = not same_text(present, skill)
    if changed:  # An unchanged text passed these gates when it was adopted, and make verify-all reads it again.
        gates = adopt_skills.GateOptions(adopt_skills.markdown_gate, adopt_skills.hiss_gate)
        adopt_skills.run_gates(stage.root, staging, skill, row, folder, pin, state, gates)
        adopt_skills._check_staged_skill(skill, templates, stage.licence_scan)
    return skill, changed


def replace_skill(staged: Path, skill: Path) -> None:
    """Put the staged copy in place of the present one, restoring the present one on failure."""
    kept = skill.with_name(f'.{skill.name}.old')
    skill.rename(kept)
    try:
        shutil.copytree(staged, skill)
    except OSError:
        shutil.rmtree(skill, ignore_errors=True)
        kept.rename(skill)
        raise
    shutil.rmtree(kept)


def refresh_one(skill: Path, stage, relicense: frozenset[str], apply: bool) -> dict[str, str]:
    """Refresh one present skill, returning its report row."""
    row = origin_row(skill)
    result = dict(zip(FIELDS, (skill.name, 'refused', row['commit'][:12], '', ''), strict=True))
    try:
        checkout = stage.checkouts / row['source'].replace('/', '__')
        pin = adopt_skills.git(checkout, 'rev-parse', 'HEAD').decode().strip()
        result['new'] = pin[:12]
        if pin == row['commit']:
            return result | {'verdict': 'current'}
        if edits := hand_edits(row['changes']):
            return result | {'verdict': 'manual', 'reason': 'hand edits: ' + '; '.join(edits)}
        declared = declared_licence(adopt_skills.git(checkout, 'show', f"{pin}:{row['path']}").decode('utf-8'))
        if declared and declared != row['licence']:
            result['reason'] = f"recorded {row['licence']}, upstream declares {declared}"
            if declared not in relicense:
                return result | {'verdict': 'licence'}
            row['licence'] = declared
        with tempfile.TemporaryDirectory(prefix='refresh-gate-') as work:
            staging = Path(work)
            adopt_skills.prepare_staging(stage.root, staging)
            staged, changed = stage_refresh(row, pin, staging, skill, stage)
            if apply:
                replace_skill(staged, skill)
        return result | {'verdict': 'refreshed' if changed else 'repinned'}
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        return result | {'reason': ' '.join(str(error).split())[:300]}


def reuse_licence(reuse: str, name: str, spdx: str, author: str = '') -> str:
    """Set the licence of one skill in its REUSE.toml annotation, and its holder when the licence names one."""
    pattern = re.compile(r'(path = \["skills/' + re.escape(name) + r'/\*\*"\]\n(?:(?!\[\[).*\n)*?SPDX-License-Identifier = )"[^"]*"')
    updated, count = pattern.subn(lambda match: f'{match.group(1)}"{spdx}"', reuse)
    if count != 1:
        raise ValueError(f'REUSE.toml: {count} annotations for skills/{name}, expected 1')
    if author:
        holder = re.compile(r'(path = \["skills/' + re.escape(name) + r'/\*\*"\]\n(?:(?!\[\[).*\n)*?SPDX-FileCopyrightText = "\d{4}) [^"]*"')
        updated, count = holder.subn(lambda match: f'{match.group(1)} {json.dumps(author)[1:]}', updated)
        if count != 1:
            raise ValueError(f'REUSE.toml: {count} copyright lines for skills/{name}, expected 1')
    return updated


def write_metadata(root: Path, rows: list[dict[str, str]]) -> None:
    """Bring REUSE.toml, CREDITS.md, LICENSES/ and skills/INDEX.tsv in line with the replaced skills."""
    reuse, credits_text = adopt_skills.initial_metadata(root)
    for row in rows:
        if row['verdict'] not in ('refreshed', 'repinned'):
            continue
        origin = origin_row(root / adopt_skills.SKILLS_DIR / row['skill'])
        updated = reuse_licence(reuse, row['skill'], origin['licence'], origin['author'])
        if updated != reuse:
            reuse = updated
            _, credits_text = adopt_skills.add_metadata(reuse, credits_text, origin, row['skill'], '')
    adopt_skills.sync_licences(root, reuse)
    (root / adopt_skills.REUSE_FILE).write_text(reuse, encoding='utf-8')
    (root / adopt_skills.CREDITS_FILE).write_text(credits_text, encoding='utf-8')
    adopt_skills.write_index(root)


def refresh(root: Path, checkouts: Path, sources: list[str], skills: list[str],
            relicense: frozenset[str], apply: bool) -> list[dict[str, str]]:
    """Refresh the present skills of the named sources, or only the named skills of them."""
    root, checkouts = root.resolve(), checkouts.resolve()
    wanted = {source.lower() for source in sources}
    folders = [path for path in adopt_skills._skill_directories(root / adopt_skills.SKILLS_DIR)
               if (path / 'ORIGIN.md').is_file() and adopt_skills.extract_source(path / 'ORIGIN.md').lower() in wanted]
    if unknown := set(skills) - {path.name for path in folders}:
        raise ValueError(f"no such skill of these sources: {', '.join(sorted(unknown))}")
    folders = [path for path in folders if not skills or path.name in skills]
    scan = check_skills.read_licence_scan(root)
    reader = CachedReader(adopt_skills.default_reader, checkouts / '.forge-reads')
    with tempfile.TemporaryDirectory(prefix='refresh-licences-') as cache:
        stage = adopt_skills.StageInputs(checkouts, root, set(), True, reader, Path(cache),
                                         adopt_skills.default_download_runner, scan)
        rows = [refresh_one(folder, stage, relicense, apply) for folder in folders]
    if apply:
        write_metadata(root, rows)
    return rows


def main(argv=None) -> int:
    """Print the refresh report; exit 1 when a skill was refused."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--checkouts', required=True, type=Path, help='folder of <owner>__<repository> clones')
    parser.add_argument('--root', type=Path, default=Path('.'))
    parser.add_argument('--source', action='append', required=True, help='upstream owner/repository, repeatable')
    parser.add_argument('--skill', action='append', default=[], help='refresh only this skill of the sources, repeatable')
    parser.add_argument('--relicense', action='append', default=[], choices=sorted(SPDX_LOOKUP.values()),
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
