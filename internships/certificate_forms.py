"""Forms for issuing certificates to many interns."""

from __future__ import annotations

from django import forms

from divisions.models import Division
from internships.models import CertificateTemplate, InternshipProgram, IssuedCertificate
from workspace.models import Department


class CompletedInternsFilter(forms.Form):
    program = forms.ModelChoiceField(InternshipProgram.objects.all(), required=False, label='Programme', empty_label='All')
    department = forms.ModelChoiceField(Department.objects.all(), required=False, empty_label='All')
    division = forms.ModelChoiceField(Division.objects.all(), required=False, empty_label='All')
    completed_from = forms.DateField(required=False, widget=forms.DateInput(attrs={'type': 'date'}))
    completed_to = forms.DateField(required=False, label='Completed until', widget=forms.DateInput(attrs={'type': 'date'}))
    without_certificate = forms.BooleanField(required=False, label='Only people with no certificate yet')

    LOOKUPS = {
        'program': 'program',
        'department': 'department',
        'division': 'program__division',
        'completed_from': 'actual_end_date__gte',
        'completed_to': 'actual_end_date__lte',
    }

    def apply(self, interns):
        """A value that makes no sense is not used. The page says so next to the field."""
        self.is_valid()
        chosen = {self.LOOKUPS[name]: value for name, value in self.cleaned_data.items() if name in self.LOOKUPS and value}
        interns = interns.filter(**chosen)
        return interns.filter(has_certificate=False) if self.cleaned_data.get('without_certificate') else interns


class CertificateChoiceForm(forms.Form):
    certificate_type = forms.ChoiceField(choices=IssuedCertificate.CertificateType.choices, label='Type of certificate')
    template = forms.ModelChoiceField(CertificateTemplate.objects.filter(is_active=True), empty_label=None)
    replace_valid = forms.BooleanField(
        required=False,
        label='Also give a new certificate to people who have a valid one',
        help_text='Their old certificate stops being valid.',
    )
