from django.apps import AppConfig


class AnnotationConfig(AppConfig):
    name = 'annotation'
    verbose_name = 'Data annotation'

    def ready(self):
        from annotation import access_rules

        access_rules.register()
