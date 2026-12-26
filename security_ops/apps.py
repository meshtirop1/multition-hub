from django.apps import AppConfig


class SecurityOpsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'security_ops'
    verbose_name = 'Security Operations, Data Protection & Recovery'

    def ready(self):
        import security_ops.checks  # noqa: F401
        import security_ops.signals  # noqa: F401
