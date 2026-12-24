"""System checks: TRUSTED_PROXY_COUNT at deploy time, and the catalogue of roles at every start."""

import os

from django.core.checks import Error, Tags, Warning, register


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


@register()
def role_catalogue_is_complete(app_configs, **kwargs):
    """A role must not name an action or a kind of place that no app registered."""
    from accounts.role_registry import GROUP, actions, places, roles

    errors = []
    for role in roles.values():
        unknown = sorted((role.actions | {role.grant_action}) - set(actions))
        unknown += sorted(set(role.places) - set(places) - {GROUP})
        if unknown:
            errors.append(Error(f'The role "{role.slug}" uses unknown names: {", ".join(unknown)}.', id='accounts.E001'))
    return errors
