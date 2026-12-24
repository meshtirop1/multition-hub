"""Startup checks for license signing. Neither one stops the site: only licensing needs the key."""

from django.conf import settings
from django.core.checks import Info, Tags, Warning, register

from deployments.licensing import get_license_public_key_hex


@register(Tags.security)
def license_key_is_readable(app_configs, **kwargs):
    if settings.MULTITION_LICENSE_PRIVATE_KEY and not get_license_public_key_hex():
        return [
            Warning(
                'MULTITION_LICENSE_PRIVATE_KEY is not a valid key, so licenses cannot be issued or checked.',
                hint='It must be 64 hexadecimal characters. Create one with: manage.py generate_license_keys',
                id='deployments.W001',
            )
        ]
    return []


@register(Tags.security, deploy=True)
def license_key_is_set(app_configs, **kwargs):
    if not settings.MULTITION_LICENSE_PRIVATE_KEY:
        return [
            Info(
                'MULTITION_LICENSE_PRIVATE_KEY is not set, so licenses cannot be issued or checked.',
                hint='Create one with: manage.py generate_license_keys',
                id='deployments.I001',
            )
        ]
    return []


@register(Tags.security, deploy=True)
def webhook_queue_is_isolated(app_configs, **kwargs):
    if getattr(settings, 'REDIS_URL', '') and getattr(settings, 'CELERY_WEBHOOK_QUEUE', 'default') == 'default':
        return [
            Info(
                'Outbound client webhooks are sharing the default Celery queue.',
                hint='Start a celery_webhooks worker (-Q webhooks) and set CELERY_WEBHOOK_QUEUE=webhooks so slow client endpoints cannot hold up other work.',
                id='deployments.I002',
            )
        ]
    return []
