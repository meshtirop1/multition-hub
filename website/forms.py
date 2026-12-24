from django import forms

from website.models import Inquiry, Product


LABELS = {
    'inquiry_type': 'What is it about?',
    'full_name': 'Your name',
    'email': 'Your email address',
    'organization': 'Organisation',
    'role_title': 'Your role',
    'related_product': 'Product',
    'subject': 'Subject',
    'message': 'Message',
}

# The stored values are those of the model; the public form names them in plain words.
INQUIRY_CHOICES = [
    (Inquiry.InquiryType.GENERAL, 'A question'),
    (Inquiry.InquiryType.PARTNERSHIP, 'A service or a partnership'),
    (Inquiry.InquiryType.PILOT, 'Testing a product'),
    (Inquiry.InquiryType.RESEARCH, 'A research project'),
    (Inquiry.InquiryType.CAREERS, 'Working at Multition'),
    (Inquiry.InquiryType.PRIVACY, 'My personal data or a legal matter'),
]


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
            'Multition may use what I write here to answer me, as the privacy policy describes.'
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, autocomplete in (('full_name', 'name'), ('email', 'email'), ('organization', 'organization')):
            if name in self.fields:
                self.fields[name].widget.attrs['autocomplete'] = autocomplete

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
        labels = LABELS
        widgets = {
            'inquiry_type': forms.Select(attrs={'class': 'form-control'}),
            'full_name': forms.TextInput(attrs={'class': 'form-control'}),
            'email': forms.EmailInput(attrs={'class': 'form-control'}),
            'organization': forms.TextInput(attrs={'class': 'form-control'}),
            'role_title': forms.TextInput(attrs={'class': 'form-control'}),
            'related_product': forms.Select(attrs={'class': 'form-control'}),
            'subject': forms.TextInput(attrs={'class': 'form-control'}),
            'message': forms.Textarea(attrs={'class': 'form-control', 'rows': 5}),
        }

    def __init__(self, *args, products, division=None, **kwargs):
        """``products`` are the ones to choose from. ``division`` is where the message goes, if that is known."""
        super().__init__(*args, **kwargs)
        self.fields['related_product'].queryset = products
        self.fields['related_product'].required = False
        self.fields['related_product'].empty_label = 'No single product'
        if division and not products.exists():
            del self.fields['related_product']
        self.fields['inquiry_type'].choices = INQUIRY_CHOICES
        if division and not division.is_regulated:
            self.fields['message'].help_text = 'Please do not send private or confidential data.'
        else:
            self.fields['message'].help_text = 'Please do not send names, records or pictures of patients.'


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
        labels = LABELS
        widgets = {
            'full_name': forms.TextInput(attrs={'class': 'form-control'}),
            'email': forms.EmailInput(attrs={'class': 'form-control'}),
            'organization': forms.TextInput(attrs={'class': 'form-control'}),
            'role_title': forms.TextInput(attrs={'class': 'form-control'}),
            'related_product': forms.Select(attrs={'class': 'form-control'}),
            'subject': forms.TextInput(attrs={'class': 'form-control'}),
            'message': forms.Textarea(attrs={'class': 'form-control', 'rows': 5}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['organization'].required = True
        self.fields['message'].help_text = 'What you want to do, where, and by when.'
        self.fields['related_product'].queryset = Product.objects.public()
        self.fields['related_product'].required = False
        self.fields['related_product'].empty_label = 'No single product'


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
            **LABELS,
            'role_title': 'Your field, for example nursing or software',
            'message': 'About you',
        }
        help_texts = {'message': 'Say what you have done, and add a link to your CV or portfolio.'}
        widgets = {
            'full_name': forms.TextInput(attrs={'class': 'form-control'}),
            'email': forms.EmailInput(attrs={'class': 'form-control'}),
            'role_title': forms.TextInput(attrs={'class': 'form-control'}),
            'subject': forms.TextInput(attrs={'class': 'form-control'}),
            'message': forms.Textarea(attrs={'class': 'form-control', 'rows': 5}),
        }
