"""A production server starts only with secrets of its own."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

from multition.secrets_check import require_own_secret

ROOT = Path(__file__).resolve().parent.parent
SECRETS = (
    'DJANGO_SECRET_KEY',
    'POSTGRES_PASSWORD',
    'REDIS_PASSWORD',
    'MULTITION_DATA_ENCRYPTION_KEY',
    'MULTITION_BACKUP_ENCRYPTION_KEY',
)


def start(**env):
    """Import the settings in a fresh Python, the way a server start does."""
    keep = {k: v for k, v in os.environ.items() if not k.startswith(('DJANGO_', 'MULTITION_', 'POSTGRES_'))}
    return subprocess.run(
        [sys.executable, '-c', 'import multition.settings'],
        cwd=ROOT,
        env={**keep, 'DJANGO_DEBUG': 'false', 'DJANGO_ALLOWED_HOSTS': 'example.org', **env},
        capture_output=True,
        text=True,
        timeout=60,
    )


class ProductionSecretTests(SimpleTestCase):
    def test_empty_and_example_values_are_refused(self):
        for value in ('', 'replace-with-64-byte-cryptographically-random-secret', 'Change-Me-32-byte', 'my-changeme-1', 'django-insecure-x'):
            with self.subTest(value=value), self.assertRaises(ImproperlyConfigured):
                require_own_secret('NAME', value)
        require_own_secret('NAME', 'own-random-value')
        require_own_secret('NAME', '', required=False)

    def test_production_needs_its_own_secret_key(self):
        result = start()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('DJANGO_SECRET_KEY', result.stderr)

    def test_production_refuses_an_example_encryption_key(self):
        own = {'DJANGO_SECRET_KEY': 'own-random-value-for-this-test'}
        result = start(**own, MULTITION_DATA_ENCRYPTION_KEY='change-me-32-byte-aes256-data-encryption-key')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('MULTITION_DATA_ENCRYPTION_KEY', result.stderr)
        result = start(**own, MULTITION_DATA_ENCRYPTION_KEY='another-own-value-for-this-test')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_the_compose_file_gives_no_secret_a_default(self):
        text = (ROOT / 'docker-compose.yml').read_text(encoding='utf-8')
        for name in SECRETS:
            with self.subTest(name=name):
                self.assertIn('${' + name + ':?', text)
                self.assertIsNone(re.search(r'\$\{' + name + r'(:?-|\})', text))

    def test_the_image_does_not_run_in_debug_mode(self):
        self.assertIn('DJANGO_DEBUG="false"', (ROOT / 'Dockerfile').read_text(encoding='utf-8'))
