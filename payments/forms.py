"""Forms of the finance pages."""

from __future__ import annotations

from decimal import Decimal

from django import forms

from accounts.access import allowed
from payments.fee_rules import PROPOSE_FEES, is_finance
from payments.models import FeeRule


class FeeProposalForm(forms.Form):
    """One list with everything that can have a fee, limited to what the person may propose for."""

    target = forms.ChoiceField(label='What is the fee for?')
    amount = forms.DecimalField(label='Amount (0 makes it free)', min_value=Decimal('0.00'), max_digits=10, decimal_places=2)
    currency = forms.CharField(label='Currency', max_length=3, min_length=3, initial='USD')
    starts_at = forms.DateTimeField(
        label='Starts (empty: on approval)', required=False, widget=forms.DateTimeInput(attrs={'type': 'datetime-local'})
    )
    ends_at = forms.DateTimeField(
        label='Ends (empty: no end)', required=False, widget=forms.DateTimeInput(attrs={'type': 'datetime-local'})
    )
    note = forms.CharField(label='Reason', widget=forms.Textarea(attrs={'rows': 2}), max_length=2000)

    def __init__(self, *args, person, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['target'].choices = self._target_choices(person)
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'form-control')

    def _target_choices(self, person):
        from internships.models import InternshipOpportunity, InternshipProgram
        from publishing.models import Journal

        programmes = InternshipProgram.objects.order_by('name')
        positions = InternshipOpportunity.objects.exclude(
            status__in=[InternshipOpportunity.Status.ARCHIVED, InternshipOpportunity.Status.CANCELLED]
        ).order_by('title')
        journals = Journal.objects.order_by('title')
        if not is_finance(person):
            programmes = allowed(person, PROPOSE_FEES, programmes)
            positions = positions.filter(program__in=programmes.order_by().values('pk'))
            journals = allowed(person, PROPOSE_FEES, journals)
        self._querysets = {'programme': programmes, 'position': positions, 'journal': journals}
        journals = list(journals.only('pk', 'title'))
        submission, publication = FeeRule.Kind.PAPER_SUBMISSION, FeeRule.Kind.PAPER_PUBLICATION
        return [
            ('', 'Choose one'),
            ('Applications for every position of a programme', [
                (f'programme:{row.pk}', row.name) for row in programmes.only('pk', 'name')
            ]),
            ('Applications for one position', [
                (f'position:{row.pk}', f'{row.title} ({row.reference_number})')
                for row in positions.only('pk', 'title', 'reference_number')
            ]),
            ('Sending a paper', [(f'{submission}:{row.pk}', row.title) for row in journals]),
            ('Publishing an accepted paper', [(f'{publication}:{row.pk}', row.title) for row in journals]),
        ]

    def clean_target(self):
        what, _, pk = self.cleaned_data['target'].partition(':')
        self.cleaned_data['kind'] = what if what in FeeRule.Kind.values else FeeRule.Kind.INTERNSHIP_APPLICATION
        return self._querysets.get(what, self._querysets['journal']).get(pk=pk)
