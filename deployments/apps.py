from django.apps import AppConfig


class DeploymentsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'deployments'
    verbose_name = 'AI model distribution, licensing and inference'

    def ready(self):
        from deployments import checks, division_modules, limits, package_rules  # noqa: F401
        from divisions.registry import register_regulated_check

        division_modules.register()
        register_regulated_check(package_rules.regulated_problem)
        limits.register_quota_signals()
