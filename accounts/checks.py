"""Deploy-time check for TRUSTED_PROXY_COUNT."""

import os

from django.core.checks import Tags, Warning, register


@register(Tags.security, deploy=True)
def trusted_proxy_count_is_set(app_configs, **kwargs):
    if not os.environ.get('TRUSTED_PROXY_COUNT', '').strip():
        return [
            Warning(
                'TRUSTED_PROXY_COUNT is not set explicitly, so Django is using the default of 1 proxy.',
                hint=(
                    'Set TRUSTED_PROXY_COUNT to the number of proxies in front of Django '
                    '(0 = none, 1 = nginx, 2 = Cloudflare in front of nginx). '
                    'A wrong count breaks IP allowlists, sign-in lockouts and rate limits.'
                ),
                id='accounts.W001',
            )
        ]
    return []
