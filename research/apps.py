from django.apps import AppConfig


class ResearchConfig(AppConfig):
    name = 'research'

    def ready(self):
        from research import division_modules

        division_modules.register()
