from django.apps import AppConfig


class DeploymentsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'deployments'
    verbose_name = 'Clinical AI Model Distribution, Licensing & Inference'

    def ready(self):
        from deployments import checks  # noqa: F401
