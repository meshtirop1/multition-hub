"""Refuse to go live with a secret that is printed in this repository."""

from django.conf import settings
from django.core.checks import Error, Tags, register

from multition.secrets_check import is_example


@register(Tags.security, deploy=True)
def secrets_are_not_examples(app_configs, **kwargs):
    if settings.DEBUG:
        return []
    values = {
        'DJANGO_SECRET_KEY': settings.SECRET_KEY,
        'MULTITION_DATA_ENCRYPTION_KEY': settings.MULTITION_DATA_ENCRYPTION_KEY,
        'MULTITION_BACKUP_ENCRYPTION_KEY': settings.MULTITION_BACKUP_ENCRYPTION_KEY,
        'POSTGRES_PASSWORD': settings.DATABASES['default'].get('PASSWORD'),
        'REDIS_URL': settings.REDIS_URL,
        'CELERY_BROKER_URL': settings.CELERY_BROKER_URL,
        'CELERY_RESULT_BACKEND': settings.CELERY_RESULT_BACKEND,
    }
    return [
        Error(
            f'{name} still has an example value that everybody can read.',
            hint='Make new secrets with: python scripts/generate_prod_env.py',
            id='security_ops.E001',
        )
        for name, value in values.items()
        if is_example(value)
    ]
