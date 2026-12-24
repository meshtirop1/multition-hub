from django.apps import AppConfig


class InternshipsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'internships'
    verbose_name = 'Internship Recruitment, Management & Certification'

    def ready(self):
        from internships import division_modules

        division_modules.register()
