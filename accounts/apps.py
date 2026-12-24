from django.apps import AppConfig


class AccountsConfig(AppConfig):
    name = 'accounts'

    def ready(self):
        from accounts import checks, role_catalogue  # noqa: F401

        role_catalogue.register()
