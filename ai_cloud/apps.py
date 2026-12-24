from django.apps import AppConfig


class AiCloudConfig(AppConfig):
    name = 'ai_cloud'
    verbose_name = 'AI releases'

    def ready(self):
        from ai_cloud import access_rules, checks  # noqa: F401 - Importing the checks registers them.

        from ai_cloud.gates import signed_releases_problem
        from divisions.registry import register_regulated_check

        access_rules.register()
        register_regulated_check(signed_releases_problem)
