"""The AI models of one division. Called through the division registry, see docs/DIVISIONS.md."""

from deployments.engine import CLINICAL_SAFETY_NOTICE, DEMONSTRATION_REF, has_trained_runtime
from deployments.models import ModelPackage
from divisions.listing import render_module_list
from divisions.registry import Module


def models(request, division):
    # Prices, descriptions and the pilot stage of a package read like an offer, so the page leaves them out and
    # shows only what the sale check and the runtime list say. Packages have no public page to link to.
    packages = ModelPackage.objects.filter(division=division, is_active=True)
    return render_module_list(
        request,
        division,
        Module.AI_MODELS,
        'deployments/division_models.html',
        records=packages.select_related('model_version').order_by('name', 'pk'),
        heading='AI models',
        description=f'The models {division.full_name} is working on, and whether each one can be rented or bought today.',
        context={
            'any_demonstration': any(not has_trained_runtime(code) for code in packages.values_list('code', flat=True)),
            'demonstration_notice': CLINICAL_SAFETY_NOTICE,
            'demonstration_ref': DEMONSTRATION_REF,
        },
    )
