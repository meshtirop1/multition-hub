from django.apps import AppConfig


class PublishingConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'publishing'
    verbose_name = 'Academic Publishing & Verification'

    def ready(self):
        from publishing import division_modules

        division_modules.register()
