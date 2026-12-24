"""The AI models of one division. Called through the division registry, see docs/DIVISIONS.md."""

from deployments.engine import CLINICAL_SAFETY_NOTICE, DEMONSTRATION_REF, has_trained_runtime
from deployments.kinds import is_medical
from deployments.models import ModelPackage
from divisions.listing import render_module_list
from divisions.registry import Module

# For models that are not medical. No program answers for them, not even with fixed rules.
PREPARATION_NOTICE = 'Models marked "Nothing yet" are in preparation and give no answers.'


def models(request, division):
    # Prices, descriptions and the pilot stage of a package read like an offer, so the page leaves them out and
    # shows only what the sale check and the runtime list say. Packages have no public page to link to.
    packages = ModelPackage.objects.public().filter(division=division)
    without_model = [kind for code, kind in packages.values_list('code', 'modality') if not has_trained_runtime(code)]
    return render_module_list(
        request,
        division,
        Module.AI_MODELS,
        'deployments/division_models.html',
        records=packages.select_related('model_version').order_by('name', 'pk'),
        heading='AI models',
        description=f'The models {division.full_name} is working on, and whether each one can be rented or bought today.',
        context={
            'any_demonstration': any(is_medical(kind) for kind in without_model),
            'demonstration_notice': CLINICAL_SAFETY_NOTICE,
            'demonstration_ref': DEMONSTRATION_REF,
            'preparation_notice': '' if all(is_medical(kind) for kind in without_model) else PREPARATION_NOTICE,
        },
    )
