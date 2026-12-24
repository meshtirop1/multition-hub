from django.apps import AppConfig


class InternshipsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'internships'
    verbose_name = 'Internship Recruitment, Management & Certification'

    def ready(self):
        from accounts.audit import hide_events
        from accounts.role_registry import register_place
        from internships import chat_rules, division_modules
        from internships.models import InternshipProgram

        # No role is granted for a programme yet: internships still use the helpers in permissions.py.
        register_place(
            'programme', label='Internship programme', model=InternshipProgram, parent='division', parent_path='division'
        )
        division_modules.register()
        chat_rules.register()

        from internships.permissions import hidden_audit_events

        hide_events(hidden_audit_events)
