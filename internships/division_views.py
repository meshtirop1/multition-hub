"""The open internships of one division. Called through the division registry, see docs/DIVISIONS.md."""

from django.db.models import F

from divisions.listing import render_module_list
from divisions.registry import Module
from internships.division_modules import open_positions
from payments.fees import attach_position_fees


def positions(request, division):
    # A position has no division of its own: it belongs to the division of its programme.
    records = (
        open_positions()
        .filter(program__division=division)
        .select_related('program')
        .order_by(F('close_date').asc(nulls_last=True), 'title', 'pk')
    )
    return render_module_list(
        request,
        division,
        Module.INTERNSHIPS,
        'internships/division_positions.html',
        records=records,
        heading='Open internships',
        description=f'Internships at {division.full_name} that take applications today.',
        link=lambda position: (position.title, position.get_absolute_url()),
        prepare=attach_position_fees,
    )
