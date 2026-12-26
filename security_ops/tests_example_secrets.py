"""No secret that is printed in this repository can protect a live site."""

import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase, override_settings

from multition.secrets_check import is_example
from scripts.generate_prod_env import render_prod_env
from security_ops.checks import secrets_are_not_examples

SECRETS = (
    'DJANGO_SECRET_KEY', 'POSTGRES_PASSWORD', 'REDIS_PASSWORD', 'MULTITION_DATA_ENCRYPTION_KEY', 'MULTITION_BACKUP_ENCRYPTION_KEY',
)
GOOD = {
    'DEBUG': False, 'SECRET_KEY': 'k' * 64, 'MULTITION_DATA_ENCRYPTION_KEY': 'd' * 64, 'MULTITION_BACKUP_ENCRYPTION_KEY': 'b' * 64,
    'REDIS_URL': 'redis://:pass@redis:6379/0', 'CELERY_BROKER_URL': 'redis://:pass@redis:6379/1',
    'CELERY_RESULT_BACKEND': 'redis://:pass@redis:6379/2',
}


def read(name):
    return (Path(settings.BASE_DIR) / name).read_text(encoding='utf-8')


class ExampleSecretTests(SimpleTestCase):
    def test_docker_compose_has_no_default_for_a_secret(self):
        compose = read('docker-compose.yml')
        for name in SECRETS:
            uses = re.findall(r'\$\{%s(.)(.)' % name, compose)
            self.assertTrue(uses, name)
            self.assertEqual(set(uses), {(':', '?')}, name)
        self.assertFalse(is_example(compose))
        self.assertIn('check --deploy', read('docker/entrypoint.sh'))

    def test_the_deploy_check_refuses_every_example_value(self):
        examples = dict(re.findall(r'^#? ?([A-Z_]+)=(\S+)', read('.env.example'), re.MULTILINE))
        with override_settings(**GOOD):
            self.assertEqual(secrets_are_not_examples(None), [])
            for setting, variable in (
                ('SECRET_KEY', 'DJANGO_SECRET_KEY'), ('MULTITION_DATA_ENCRYPTION_KEY',) * 2,
                ('MULTITION_BACKUP_ENCRYPTION_KEY',) * 2, ('REDIS_URL',) * 2, ('CELERY_BROKER_URL',) * 2,
            ):
                with override_settings(**{setting: examples[variable]}):
                    found = secrets_are_not_examples(None)
                    self.assertEqual([error.id for error in found], ['security_ops.E001'], variable)
                    self.assertIn(variable, found[0].msg)
                    self.assertNotIn(examples[variable], str(found[0]))
            for old in ('django-insecure-local-dev-key-change-in-production', 'change-me-32-byte-aes256-data-encryption-key'):
                with override_settings(SECRET_KEY=old):
                    self.assertTrue(secrets_are_not_examples(None), old)
                    with override_settings(DEBUG=True):
                        self.assertEqual(secrets_are_not_examples(None), [])

    def test_the_generator_makes_secrets_that_pass(self):
        made = dict(re.findall(r'^([A-Z_]+)=(\S+)$', render_prod_env(domain='x.example', email='a@x.example'), re.MULTILINE))
        for name in SECRETS:
            self.assertGreater(len(made[name]), 40, name)
            self.assertFalse(is_example(made[name]), name)
