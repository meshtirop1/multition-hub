from django.apps import AppConfig


class ResearchConfig(AppConfig):
    name = 'research'

    def ready(self):
        from django.db.models.signals import pre_delete

        from accounts.role_registry import register_place
        from research import division_modules
        from research.models import EvaluationReport, ModelVersion, PartnerOrganization
        from research.release_rules import keep_approved

        for model in (ModelVersion, EvaluationReport):
            pre_delete.connect(keep_approved, sender=model, dispatch_uid=f'research:keep_approved:{model.__name__}')

        # No role is granted for a client yet.
        register_place('client', label='Client organization', model=PartnerOrganization)
        division_modules.register()
