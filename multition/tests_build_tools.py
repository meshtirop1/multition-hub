"""The check that tools from other people are named by fingerprint."""

import tempfile
from pathlib import Path

from django.test import SimpleTestCase

from scripts.ci_guards import check_build_tools_are_pinned

COMMIT = 'a' * 40
IMAGE = f'python:3.12-slim@sha256:{"b" * 64}'


class PinnedBuildToolTests(SimpleTestCase):
    def found(self, workflow='', dockerfile=''):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / '.github' / 'workflows').mkdir(parents=True)
            (root / '.github' / 'workflows' / 'ci.yml').write_text(workflow, encoding='utf-8')
            (root / 'Dockerfile').write_text(dockerfile, encoding='utf-8')
            return check_build_tools_are_pinned(root)

    def test_this_project_is_pinned(self):
        self.assertEqual(check_build_tools_are_pinned(), [])

    def test_names_that_can_change_are_refused(self):
        for tool in ('actions/checkout@v7', 'actions/checkout@main', f'actions/checkout@{COMMIT[:-1]}', 'docker://alpine:3'):
            with self.subTest(tool):
                self.assertEqual(len(self.found(f'    steps:\n      - uses: {tool}\n')), 1)
                self.assertEqual(len(self.found(f'      - name: Step\n        uses: "{tool}"  # note\n')), 1)
        self.assertEqual(len(self.found(dockerfile='FROM python:3.12-slim AS builder\n')), 1)
        self.assertEqual(len(self.found(dockerfile='FROM --platform=linux/amd64 python:3.12-slim\n')), 1)

    def test_fingerprints_and_own_parts_are_fine(self):
        self.assertEqual(self.found(f'      - uses: actions/checkout@{COMMIT} # v7\n      - uses: ./.github/own\n'), [])
        self.assertEqual(self.found(dockerfile=f'FROM {IMAGE} AS builder\nRUN true\nFROM builder\n'), [])
