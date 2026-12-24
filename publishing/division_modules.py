"""Tells the division registry which divisions have a public journal."""

from divisions.registry import Highlight, register_module
from publishing.models import Journal


def divisions_with_journals():
    return Journal.objects.accepting_submissions().order_by().values_list('division_id', flat=True).distinct()


def journal_highlights(division_id, limit):
    journals = Journal.objects.accepting_submissions().filter(division_id=division_id)
    return [Highlight(journal.title, journal.get_absolute_url()) for journal in journals.only('slug', 'title')[:limit]]


def register():
    register_module(
        'journals',
        published_division_ids=divisions_with_journals,
        watches=[Journal],
        highlights=journal_highlights,
        view='publishing.division_views.journals',
        action='publishing:submit_manuscript',
    )
