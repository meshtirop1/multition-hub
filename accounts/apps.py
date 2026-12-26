from django.apps import AppConfig


class AccountsConfig(AppConfig):
    name = 'accounts'

    def ready(self):
        from django.contrib.auth.signals import user_logged_in

        from accounts import checks, role_catalogue  # noqa: F401
        from accounts.portals import keep_session_in_portal

        role_catalogue.register()
        user_logged_in.connect(keep_session_in_portal, dispatch_uid='accounts.keep_session_in_portal')
