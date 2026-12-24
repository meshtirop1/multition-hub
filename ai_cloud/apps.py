from django.apps import AppConfig


class AiCloudConfig(AppConfig):
    name = 'ai_cloud'
    verbose_name = 'AI releases'

    def ready(self):
        from ai_cloud import access_rules, checks  # noqa: F401 - Importing the checks registers them.

        access_rules.register()
