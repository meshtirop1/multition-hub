from django.apps import AppConfig


class DivisionsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'divisions'
    verbose_name = 'Divisions'

    def ready(self):
        from divisions.registry import watch
        from divisions.services import invalidate_divisions

        watch(self.get_model('Division'), invalidate_divisions)
        watch(self.get_model('DivisionModule'), invalidate_divisions)
