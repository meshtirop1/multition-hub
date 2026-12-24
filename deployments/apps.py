from django.apps import AppConfig


class DeploymentsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'deployments'
    verbose_name = 'Clinical AI Model Distribution, Licensing & Inference'

    def ready(self):
        from deployments import checks, division_modules, limits  # noqa: F401

        division_modules.register()
        limits.register_quota_signals()
