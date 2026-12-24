"""Forms for the certificates of reviewers."""

from __future__ import annotations

from django import forms

from publishing.models import AuthorProfile, Journal
from publishing.services import reviewer_certificates as service


class JournalYearForm(forms.Form):
    journal = forms.ModelChoiceField(Journal.objects.none(), to_field_name='slug', empty_label=None)
    year = forms.TypedChoiceField(coerce=int)

    def __init__(self, *args, journals, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['journal'].queryset = journals
        self.fields['journal'].label_from_instance = lambda journal: journal.title
        self.fields['year'].choices = [(year, year) for year in service.years()]


class RevokeForm(forms.Form):
    reason = forms.CharField(
        min_length=10, max_length=1000, widget=forms.Textarea(attrs={'rows': 3}),
        help_text='The reviewer reads this. Do not name a paper or an author.',
    )


class NamingForm(forms.ModelForm):
    class Meta:
        model = AuthorProfile
        fields = ('named_on_certificates',)
        labels = {'named_on_certificates': 'Show my name on the public check page'}
