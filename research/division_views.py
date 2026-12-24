"""The public studies of one division. Called through the division registry, see docs/DIVISIONS.md."""

from django.db.models import Prefetch

from divisions.listing import render_module_list
from divisions.registry import Module
from research.models import Publication, ResearchStudy


def studies(request, division):
    # Only the fields the public research page already shows. ``get_absolute_url`` of a study leads into the
    # staff workspace, so the page has no link to a study.
    records = (
        ResearchStudy.objects.filter(division=division, is_public=True)
        .only('study_id', 'title', 'product_line', 'objective', 'status', 'updated_at')
        .prefetch_related(
            Prefetch('publications', Publication.objects.filter(is_public=True), to_attr='public_publications')
        )
        .order_by('-updated_at', 'pk')
    )
    return render_module_list(
        request,
        division,
        Module.RESEARCH,
        'research/division_studies.html',
        records=records,
        heading='Research',
        description=f'Studies of {division.full_name} that are cleared for the public, with their current state.',
    )
