from django.apps import AppConfig


class PublishingConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'publishing'
    verbose_name = 'Academic Publishing & Verification'

    def ready(self):
        from publishing import access_rules, chat_rules, division_modules

        access_rules.register()
        division_modules.register()
        chat_rules.register()
