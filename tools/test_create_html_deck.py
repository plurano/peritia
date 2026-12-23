# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Regression tests for the adopted HTML deck template and structural checker."""
from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from adopt_skills import command

SKILL = Path(__file__).resolve().parent.parent / 'skills/create-html-deck'
TEMPLATE = (SKILL / 'assets/deck-template.html').read_text(encoding='utf-8')
SCRIPT = TEMPLATE.split('<script>', 1)[1].split('</script>', 1)[0]
DOM = """
const location = {pathname: '/deck.html'};
const handlers = {};
const window = {innerWidth: 1920, innerHeight: 1080,
  addEventListener(type, fn) { handlers[type] = fn; }};
const slides = ['First', 'Middle', 'Last'].map(title => ({
  dataset: {title}, classList: {toggle() {}}, setAttribute() {}
}));
const elements = {deck: {style: {}}, counter: {}};
for (const id of ['prev', 'next']) {
  elements[id] = {addEventListener(type, fn) { this[type] = fn; }};
}
const document = {getElementById: id => elements[id], querySelectorAll: () => slides};
const log = [];
function key(tagName, key) {
  let prevented = false;
  handlers.keydown({target: {tagName}, key, preventDefault() { prevented = true; }});
  log.push([document.title, prevented]);
}
"""


def run_deck(storage, actions):
    """Run the actual template script against a small DOM fixture in Node."""
    code = [DOM, 'const localStorage = ' + storage + ';', SCRIPT, actions, 'console.log(JSON.stringify(log));']
    return json.loads(command(['node', '-'], data='\n'.join(code).encode(), timeout=10))


class TemplateTests(unittest.TestCase):
    def test_print_includes_every_slide_without_trailing_page(self):
        """Check paper size, both clipping ancestors and the last page break."""
        css = TEMPLATE.split('@media print', 1)[1].split('</style>', 1)[0]
        with self.subTest(rule='overflow'):
            self.assertRegex(css, r'\.stage,\s*\.deck\s*\{[^}]*overflow:\s*visible')
        with self.subTest(rule='page size'):
            self.assertRegex(TEMPLATE, r'@page\s*\{\s*size:\s*1920px 1080px;\s*margin:\s*0;')
        with self.subTest(rule='page breaks'):
            self.assertRegex(css, r'\.slide\s*\{[^}]*page-break-after:\s*always')
            self.assertRegex(css, r'\.slide:last-child\s*\{[^}]*page-break-after:\s*auto')

    def test_blocked_storage_keeps_navigation_working(self):
        """Block reads and writes independently and verify saved state still works when available."""
        for read, write, expected in (
            ('throw Error("blocked")', 'log.push(value)', ['0', 'First', '1', 'Middle']),
            ('return "1"', 'throw Error("blocked")', ['Middle', 'Last']),
            ('return "1"', 'log.push(value)', ['1', 'Middle', '2', 'Last']),
        ):
            with self.subTest(read=read, write=write):
                storage = f'{{getItem() {{ {read} }}, setItem(key, value) {{ {write} }} }}'
                actions = 'log.push(document.title); elements.next.click(); log.push(document.title);'
                self.assertEqual(run_deck(storage, actions), expected)

    def test_navigation_after_button_click(self):
        """Keep navigation keys active on buttons while preserving native activation and form input."""
        log = run_deck('{getItem() {}, setItem() {}}', """
            elements.next.click();
            for (const name of [' ', 'Enter', 'ArrowRight', 'PageUp', 'Home', 'PageDown', 'End', 'ArrowLeft']) {
              key('BUTTON', name);
            }
            for (const tag of ['INPUT', 'TEXTAREA', 'SELECT']) key(tag, 'ArrowRight');
            key('BODY', ' ');
        """)
        self.assertEqual(log, [
            ['Middle', False], ['Middle', False], ['Last', True], ['Middle', True],
            ['First', True], ['Middle', True], ['Last', True], ['Middle', True],
            ['Middle', False], ['Middle', False], ['Middle', False], ['Last', True],
        ])


class CheckerTests(unittest.TestCase):
    def setUp(self):
        """Load the checker and isolate local asset lookups in an empty directory."""
        spec = importlib.util.spec_from_file_location('check_deck', SKILL / 'scripts/check_deck.py')
        self.checker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.checker)
        self.deck = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'deck.html'

    def errors(self, html):
        """Return image diagnostics for a fragment of a deck."""
        parser = self.checker.DeckParser()
        parser.feed(html)
        return self.checker.image_errors(parser, self.deck)

    def test_alt_without_src(self):
        """Require alt even without a fallback URL, accepting explicit decorative images."""
        for image in ('<img>', '<img srcset="https://example.test/a.jpg 2x">'):
            with self.subTest(image=image):
                self.assertEqual(len(errors := self.errors(image)), 1)
                self.assertIn('image missing alt attribute', errors[0])
        self.assertEqual(self.errors('<img alt="">'), [])

    def test_srcset_candidates(self):
        """Check every local candidate without splitting data URLs or checking media sources."""
        html = """
            <picture>
              <source srcset="wide.jpg 800w,large.jpg 1600w">
              <img alt="" src="fallback.jpg" srcset="data:image/svg+xml,%3Csvg%3E,a 1x,small.jpg 2x">
            </picture>
            <img alt="" src="//example.test/image.jpg" srcset="first.jpg, second.jpg 2x, https://example.test/w_1,h_2/x 3x">
            <img alt="" srcset="data:image/png;base64,AAAA, final%20image.jpg 2x">
            <video><source srcset="video.mp4"></video><audio><source srcset="audio.mp3"></audio>
        """
        missing = ['wide.jpg', 'large.jpg', 'fallback.jpg', 'small.jpg', 'first.jpg', 'second.jpg', 'final image.jpg']
        self.assertCountEqual(self.errors(html), [f'missing image asset: {self.deck.parent / name}' for name in missing])
        for name in missing:
            (self.deck.parent / name).touch()
        self.assertEqual(self.errors(html), [])

    def test_srcset_scan_is_linear(self):
        """Finish long separator runs, which made a backtracking pattern take minutes."""
        for value, urls in ((',' * 200_000, []), (', ' * 100_000 + 'a.jpg', ['a.jpg']),
                            ('a,' * 100_000 + 'b 1x', ['a,' * 100_000 + 'b'])):
            with self.subTest(start=value[:4]):
                started = time.monotonic()
                self.assertEqual(self.checker.srcset_urls(value), urls)
                self.assertLess(time.monotonic() - started, 5)

    def test_srcset_only_pass_counts(self):
        """Count an img once even when two local resolutions are available."""
        (self.deck.parent / 'image.jpg').touch()
        image = '<img alt="" srcset="image.jpg 1x, image.jpg?large 2x">'
        self.deck.write_text(TEMPLATE.replace('</main>', image + '</main>'), encoding='utf-8')
        output = io.StringIO()
        with patch.object(sys, 'argv', ['check_deck.py', str(self.deck)]), redirect_stdout(output):
            self.assertEqual(self.checker.main(), 0)
        self.assertEqual(output.getvalue(), 'PASS: 2 slides; 1 images (1 local); 4 unique ids; structural contract present\n')


if __name__ == '__main__':
    unittest.main()
