from django.apps import AppConfig


class ResearchConfig(AppConfig):
    name = 'research'

    def ready(self):
        from accounts.role_registry import register_place
        from research import division_modules
        from research.models import PartnerOrganization

        # No role is granted for a client yet.
        register_place('client', label='Client organization', model=PartnerOrganization)
        division_modules.register()
