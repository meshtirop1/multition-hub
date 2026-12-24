from __future__ import annotations

from decimal import Decimal

from django import forms
from django.utils import timezone

from multition.plain_text import refuse_addresses, refuse_control_characters
from services.access_rules import MANAGE_OFFERINGS
from services.files import ACCEPT, MAX_FILES_AT_ONCE
from services.models import (
    MAX_MONEY,
    DataAgreement,
    Quote,
    QuoteMilestone,
    ServiceOffering,
    ServiceRequest,
)

DATE = {'type': 'date', 'class': 'form-control'}
CONTACT_FIELDS = ('contact_name', 'contact_email', 'organization_name', 'country')


def _style(form) -> None:
    """The look of the site's other forms. Checkboxes and radio buttons keep their own."""
    for field in form.fields.values():
        if not isinstance(field.widget, (forms.CheckboxInput, forms.RadioSelect, forms.HiddenInput)):
            field.widget.attrs.setdefault('class', 'form-control')


def _date(**options):
    return forms.DateField(widget=forms.DateInput(attrs=DATE, format='%Y-%m-%d'), **options)


def _text(rows: int = 4, **options):
    return forms.CharField(widget=forms.Textarea(attrs={'rows': rows}), **options)


# ------------------------------------------------------------------------------ public


class RequestForm(forms.ModelForm):
    """Asks for one service. Somebody who already decides for a client picks the client instead of typing it."""

    submission_key = forms.UUIDField(widget=forms.HiddenInput)
    needed_by = _date(label='By when do you need it?', required=False)
    says_personal_data = forms.ChoiceField(
        label='Does it contain data about people?',
        choices=ServiceRequest.SaysPersonalData.choices,
        widget=forms.RadioSelect,
        help_text='For example names, faces, voices, addresses or health records.',
    )
    website_url = forms.CharField(
        required=False,
        label='Leave this field blank',
        widget=forms.TextInput(attrs={'tabindex': '-1', 'autocomplete': 'off', 'aria-hidden': 'true'}),
    )
    consent_given = forms.BooleanField(
        label='I understand that Multition uses these details only to answer this request, as the privacy notice says.'
    )

    class Meta:
        model = ServiceRequest
        fields = [*CONTACT_FIELDS, 'what_they_have', 'how_much']
        labels = {
            'contact_name': 'Your name',
            'contact_email': 'Your email address',
            'organization_name': 'Your organization',
            'country': 'Country',
            'what_they_have': 'What do you have, and what should we do with it?',
            'how_much': 'How much is it?',
        }
        help_texts = {
            'what_they_have': 'Describe it only. Please do not include private data or records of people.',
            'how_much': 'For example the number of images, hours or pages.',
        }
        widgets = {
            'contact_name': forms.TextInput(attrs={'autocomplete': 'name'}),
            'contact_email': forms.EmailInput(attrs={'autocomplete': 'email'}),
            'organization_name': forms.TextInput(attrs={'autocomplete': 'organization'}),
            'country': forms.TextInput(attrs={'autocomplete': 'country-name'}),
            'what_they_have': forms.Textarea(attrs={'rows': 5}),
        }

    def __init__(self, *args, offering: ServiceOffering, organizations, **kwargs):
        super().__init__(*args, **kwargs)
        self.questions = [
            (f'question_{number}', question, required)
            for number, (question, required) in enumerate(offering.question_list)
        ]
        for name, question, required in self.questions:
            self.fields[name] = _text(3, label=question, required=required, max_length=3000)
        self.organization = None
        if organizations:
            for name in CONTACT_FIELDS:
                del self.fields[name]
            self.fields['client'] = forms.ModelChoiceField(
                organizations, label='Organization', initial=organizations[0], empty_label=None
            )
        order = [
            *CONTACT_FIELDS, 'client', 'what_they_have', 'how_much', 'needed_by',
            *(name for name, _question, _required in self.questions), 'says_personal_data',
        ]
        self.order_fields(order)
        _style(self)

    def clean_website_url(self):
        if self.cleaned_data.get('website_url'):
            raise forms.ValidationError('Leave this field blank.')
        return ''

    def clean_needed_by(self):
        day = self.cleaned_data.get('needed_by')
        if day and day < timezone.localdate():
            raise forms.ValidationError('This day is in the past.')
        return day

    def clean(self):
        cleaned = super().clean()
        self.organization = cleaned.get('client')
        return cleaned

    def details(self, user) -> dict:
        """The fields of the new request. The questions are kept as they were asked."""
        cleaned = self.cleaned_data
        details = {
            name: cleaned[name] for name in ('what_they_have', 'how_much', 'needed_by', 'says_personal_data')
        }
        if self.organization is not None:
            details.update(
                contact_name=user.full_name or user.email,
                contact_email=user.email,
                organization_name=self.organization.name,
                country=self.organization.country,
            )
        else:
            details.update({name: cleaned[name] for name in CONTACT_FIELDS})
        details['answers'] = [
            {'question': question, 'answer': cleaned[name]} for name, question, _required in self.questions
        ]
        return details


# ------------------------------------------------------------------------------ Multition's side


class OfferingForm(forms.ModelForm):
    class Meta:
        model = ServiceOffering
        fields = ['division', 'name', 'slug', 'summary', 'questions', 'reply_days', 'position', 'is_active']
        widgets = {
            'summary': forms.Textarea(attrs={'rows': 4}),
            'questions': forms.Textarea(attrs={'rows': 5}),
        }

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        from accounts.access import allowed

        if self.instance.pk:
            # A service that moved to another division would take its requests with it.
            del self.fields['division']
        else:
            divisions = allowed(user, MANAGE_OFFERINGS, ServiceOffering._meta.get_field('division').related_model.objects.all())
            self.fields['division'].queryset = divisions
            if len(divisions) == 1:
                self.fields['division'].initial = divisions[0]
        _style(self)


class ScopeForm(forms.Form):
    personal_data = forms.TypedChoiceField(
        label='Does the work involve personal data?',
        choices=[('', 'Not known yet'), ('no', 'No'), ('yes', 'Yes, a signed data agreement is needed')],
        coerce=lambda value: value == 'yes',
        empty_value=None,
        required=False,
    )
    legal_note = _text(
        3, label='Legal needs', required=False, max_length=3000, help_text='Only Multition sees this note.'
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self)


class ClientSpaceForm(forms.Form):
    """Either a new organization, or one the person who asked already decides for."""

    organization = forms.ChoiceField(label='Client organization')
    name = forms.CharField(label='Name of the new organization', max_length=180, required=False)

    def __init__(self, *args, existing, **kwargs):
        super().__init__(*args, **kwargs)
        self._existing = {str(organization.pk): organization for organization in existing}
        self.fields['organization'].choices = [
            *((key, organization.name) for key, organization in self._existing.items()), ('new', 'A new organization')
        ]
        if not existing:
            self.fields['organization'].widget = forms.HiddenInput()
            self.fields['organization'].initial = 'new'
        _style(self)

    def clean(self):
        cleaned = super().clean()
        if cleaned.get('organization') == 'new' and not (cleaned.get('name') or '').strip():
            self.add_error('name', 'Write the name of the organization.')
        return cleaned

    def choice(self) -> dict:
        organization = self._existing.get(self.cleaned_data['organization'])
        return {'organization': organization} if organization else {'organization_name': self.cleaned_data['name']}


class ReasonForm(forms.Form):
    reason = _text(3, max_length=2000)

    def __init__(self, *args, label: str = 'Reason', required: bool = True, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['reason'].label = label
        self.fields['reason'].required = required
        _style(self)


class QuoteForm(forms.ModelForm):
    valid_until = _date(label='Last day to accept')

    class Meta:
        model = Quote
        fields = ['currency', 'valid_until', 'payment_days', 'terms']
        widgets = {'terms': forms.Textarea(attrs={'rows': 8})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self)

    def clean_valid_until(self):
        day = self.cleaned_data['valid_until']
        if day < timezone.localdate():
            raise forms.ValidationError('This day is in the past.')
        return day


class QuoteMilestoneForm(forms.ModelForm):
    due_on = _date(label='Ready by', required=False)

    class Meta:
        model = QuoteMilestone
        fields = ['title', 'description', 'amount', 'due_on', 'change_rounds']
        widgets = {
            'description': forms.Textarea(attrs={'rows': 3}),
            'amount': forms.NumberInput(attrs={'step': '0.01', 'min': '0', 'inputmode': 'decimal'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self)


class BaseMilestoneFormSet(forms.BaseFormSet):
    def milestones(self) -> list[dict]:
        """The filled rows that were not taken out, in their order. An empty row has no cleaned data."""
        return [
            {name: form.cleaned_data[name] for name in QuoteMilestoneForm.Meta.fields}
            for form in self.forms
            if form.cleaned_data and not form.cleaned_data.get('DELETE')
        ]

    def clean(self):
        if any(self.errors):
            return
        rows = self.milestones()
        if not rows:
            raise forms.ValidationError('Add at least one milestone.')
        if sum((row['amount'] for row in rows), Decimal('0.00')) > MAX_MONEY:
            raise forms.ValidationError(f'The total of the milestones cannot be more than {MAX_MONEY:,.2f}.')


def milestone_formset(data=None, *, quote: Quote | None = None):
    initial = [
        {name: getattr(row, name) for name in QuoteMilestoneForm.Meta.fields} for row in quote.milestones.all()
    ] if quote else []
    factory = forms.formset_factory(
        QuoteMilestoneForm, formset=BaseMilestoneFormSet, extra=1 if initial else 3, can_delete=True, max_num=30,
        validate_max=True,
    )
    return factory(data, initial=initial, prefix='milestones')


class FilesField(forms.FileField):
    """Several files in one field. The type, size and content are checked in ``services.files``."""

    class Input(forms.ClearableFileInput):
        allow_multiple_selected = True

    def __init__(self, **options):
        super().__init__(widget=self.Input(attrs={'accept': ACCEPT, 'multiple': True}), **options)

    def clean(self, data, initial=None):
        files = [item for item in (data if isinstance(data, (list, tuple)) else [data]) if item]
        if not files:
            super().clean(None, initial)
            return []
        if len(files) > MAX_FILES_AT_ONCE:
            raise forms.ValidationError(f'Choose at most {MAX_FILES_AT_ONCE} files at once.')
        return [super(FilesField, self).clean(item, initial) for item in files]


class UploadForm(forms.Form):
    files = FilesField(label='Files')
    note = forms.CharField(label='Note', max_length=300, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self)


class DeliveryForm(forms.Form):
    note = _text(4, label='What do you deliver?', max_length=5000)
    files = FilesField(label='Files', required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self)


class MessageForm(forms.Form):
    body = _text(4, label='Message', max_length=8000)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self)


class DataAgreementForm(forms.ModelForm):
    signed_on = _date(label='Signed on')
    ends_on = _date(label='Last day', required=False, help_text='Leave it empty if it has no end date.')

    class Meta:
        model = DataAgreement
        fields = ['reference', 'signed_on', 'signed_for_client', 'signed_for_multition', 'ends_on']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self)

    def clean(self):
        cleaned = super().clean()
        signed, ends = cleaned.get('signed_on'), cleaned.get('ends_on')
        if signed and signed > timezone.localdate():
            self.add_error('signed_on', 'This day is in the future.')
        if signed and ends and ends < signed:
            self.add_error('ends_on', 'The last day is before the day of signing.')
        return cleaned


class MemberForm(forms.Form):
    email = forms.EmailField(label='Email of the colleague')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self)


class BankPaymentForm(forms.Form):
    bank_reference = forms.CharField(
        label='Reference on the bank statement', max_length=80, help_text='Only when the whole amount has arrived.'
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self)


# ------------------------------------------------------------------------------ the client's side


class ColleagueForm(forms.Form):
    email = forms.EmailField(label='Email of your colleague', max_length=254)
    full_name = forms.CharField(label='Full name', max_length=120, validators=[refuse_control_characters, refuse_addresses])

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self)


class AcceptQuoteForm(forms.Form):
    full_name = forms.CharField(label='Your full name', max_length=150)
    agree = forms.BooleanField(label='I accept the price, the milestones and the terms, and I may do so for my organization.')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self)


