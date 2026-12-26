// SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
// SPDX-License-Identifier: EUPL-1.2
import type { PraetorFigure } from '../../tools/figures/types.ts';

export default {
  title: 'From upstream to your agent',
  alt: 'An upstream skill passes the checks, enters the library, ships in a release and is linked into each client.',
  evidence: [
    'tools/adopt_skills.py:run_gates',
    'tools/check_skills.py:front_matter',
    'tools/install_user_skills.py:INSTALL_SET_FILE',
  ],
  props: {
    layout: {
      direction: 'row',
      children: [
        { id: 'upstream', label: 'Upstream', sub: 'pinned commit' },
        { id: 'checks', label: 'Checks', sub: 'licence, text' },
        { id: 'library', label: 'Library', sub: 'skills/', shape: 'store' },
        { id: 'release', label: 'Release', sub: 'git tag' },
        { id: 'clients', label: 'Your clients', sub: 'one link each' },
      ],
    },
    edges: [
      { from: 'upstream', to: 'checks' },
      { from: 'checks', to: 'library' },
      { from: 'library', to: 'release' },
      { from: 'release', to: 'clients' },
    ],
    steps: [
      {
        label: 'Adopt',
        caption: 'A skill enters the library with its licence, credit and origin.',
        flow: [
          { edges: 'upstream->checks', say: 'The skill is read at one pinned commit.' },
          { edges: 'checks->library', say: 'Only a skill that passes every check is stored.' },
        ],
      },
      {
        label: 'Install',
        caption: 'The installer links one tagged release into each client.',
        flow: [
          { edges: 'library->release', say: 'A tag fixes the content of a release.' },
          { edges: 'release->clients', say: 'Each client gets one link per skill.' },
        ],
      },
    ],
  },
} satisfies PraetorFigure;
