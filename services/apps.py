from django.apps import AppConfig


class ServicesConfig(AppConfig):
    name = 'services'
    verbose_name = 'Services and client projects'

    def ready(self):
        from services import access_rules, division_modules

        access_rules.register()
        division_modules.register()
