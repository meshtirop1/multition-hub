from django import forms

from website.models import Inquiry, Product


class BaseInquiryForm(forms.ModelForm):
    # Honeypot field for lightweight spam filtering without invasive third-party CAPTCHAs
    website_url = forms.CharField(
        required=False,
        label='Leave this field blank',
        widget=forms.TextInput(attrs={'tabindex': '-1', 'autocomplete': 'off', 'aria-hidden': 'true'}),
    )
    consent_given = forms.BooleanField(
        required=True,
        label=(
            'I understand that Multition Health Tech will process the information submitted here '
            'solely to respond to this inquiry in line with the Privacy Notice.'
        ),
    )

    def clean_website_url(self):
        if self.cleaned_data.get('website_url'):
            raise forms.ValidationError('Spam submission detected.')
        return ''


class ContactInquiryForm(BaseInquiryForm):
    class Meta:
        model = Inquiry
        fields = [
            'inquiry_type',
            'full_name',
            'email',
            'organization',
            'role_title',
            'related_product',
            'subject',
            'message',
            'consent_given',
        ]
        widgets = {
            'inquiry_type': forms.Select(attrs={'class': 'form-control'}),
            'full_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Dr. / Name'}),
            'email': forms.EmailInput(attrs={'class': 'form-control', 'placeholder': 'you@organization.org'}),
            'organization': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Hospital, university or company'}),
            'role_title': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Your role or department'}),
            'related_product': forms.Select(attrs={'class': 'form-control'}),
            'subject': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Brief subject'}),
            'message': forms.Textarea(attrs={'class': 'form-control', 'rows': 5, 'placeholder': 'Please avoid including any patient-identifiable health data.'}),
        }

    def __init__(self, *args, products, division=None, **kwargs):
        """``products`` are the ones to choose from. ``division`` is where the message goes, if that is known."""
        super().__init__(*args, **kwargs)
        self.fields['related_product'].queryset = products
        self.fields['related_product'].required = False
        self.fields['related_product'].empty_label = 'Not specific to a single product'
        if division and not products.exists():
            del self.fields['related_product']
        if division and not division.is_regulated:
            self.fields['organization'].widget.attrs['placeholder'] = 'Company or institution'
            self.fields['message'].widget.attrs['placeholder'] = 'Please do not include private or confidential data.'


class PartnershipInquiryForm(BaseInquiryForm):
    class Meta:
        model = Inquiry
        fields = [
            'full_name',
            'email',
            'organization',
            'role_title',
            'related_product',
            'subject',
            'message',
            'consent_given',
        ]
        widgets = {
            'full_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Your full name'}),
            'email': forms.EmailInput(attrs={'class': 'form-control', 'placeholder': 'institutional@domain.org'}),
            'organization': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Institution / Organization name'}),
            'role_title': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Title / Department'}),
            'related_product': forms.Select(attrs={'class': 'form-control'}),
            'subject': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Proposed collaboration area'}),
            'message': forms.Textarea(attrs={'class': 'form-control', 'rows': 5, 'placeholder': 'Describe the collaboration scope, clinical or research setting, and timeline. Do not include patient data.'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['organization'].required = True
        self.fields['related_product'].queryset = Product.objects.public()
        self.fields['related_product'].required = False
        self.fields['related_product'].empty_label = 'General institutional partnership'


class CareerInquiryForm(BaseInquiryForm):
    class Meta:
        model = Inquiry
        fields = [
            'full_name',
            'email',
            'role_title',
            'subject',
            'message',
            'consent_given',
        ]
        labels = {
            'role_title': 'Primary discipline or area of interest',
            'subject': 'Headline / Link to portfolio or CV',
            'message': 'Brief introduction and relevant experience',
        }
        widgets = {
            'full_name': forms.TextInput(attrs={'class': 'form-control'}),
            'email': forms.EmailInput(attrs={'class': 'form-control'}),
            'role_title': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. ML Engineer, Full-Stack Engineer, Clinical Adviser'}),
            'subject': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Role or LinkedIn / GitHub / Google Scholar URL'}),
            'message': forms.Textarea(attrs={'class': 'form-control', 'rows': 5}),
        }
