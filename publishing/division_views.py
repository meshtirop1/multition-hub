"""The journals of one division. Called through the division registry, see docs/DIVISIONS.md."""

from django.db.models import Count, Q

from divisions.listing import render_module_list
from divisions.registry import Module
from publishing.models import Journal


def journals(request, division):
    # The Journal record has no "in preparation" state, so the page never claims one.
    records = (
        Journal.objects.accepting_submissions()
        .filter(division=division)
        .annotate(article_count=Count('publications', filter=Q(publications__is_published=True)))
        .order_by('-is_featured', 'title', 'pk')
    )
    return render_module_list(
        request,
        division,
        Module.JOURNALS,
        'publishing/division_journals.html',
        records=records,
        heading='Journals',
        description=f'Peer-reviewed journals of {division.full_name} that are open for submissions.',
        link=lambda journal: (journal.title, journal.get_absolute_url()),
    )
