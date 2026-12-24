from django.conf import settings
from django.core.checks import Error, Tags, register


@register(Tags.security, deploy=True)
def runtime_is_behind_a_unix_socket(app_configs, **kwargs):
    if settings.AI_RUNTIME and not settings.AI_RUNTIME.startswith('unix:/'):
        return [
            Error(
                'AI_RUNTIME has to be a Unix socket in production.',
                hint='Use unix:/path/of/the/socket, or leave it empty. See docs/MODEL_RUNTIME.md.',
                id='ai_cloud.E001',
            )
        ]
    return []
