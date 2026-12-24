from django import forms
from django.utils import timezone

from deployments.models import (
    ClientDeployment,
    ModelLicenseCertificate,
    ModelPackage,
    RegisteredEdgeDevice,
)


class ClientDeploymentForm(forms.ModelForm):
    class Meta:
        model = ClientDeployment
        fields = [
            'client_code',
            'organization_name',
            'partner_organization',
            'client_type',
            'delivery_mode',
            'commercial_model',
            'status',
            'licensed_packages',
            'monthly_call_quota',
            'max_registered_devices',
            'monthly_contract_value_usd',
            'one_time_purchase_usd',
            'webhook_url',
            'input_retention_until',
            'allowed_ip_cidrs',
            'contact_name',
            'contact_email',
            'country',
            'contract_start',
            'contract_end',
            'notes',
        ]
        labels = {'input_retention_until': 'Keep submitted data until (optional)'}
        widgets = {
            'licensed_packages': forms.CheckboxSelectMultiple(),
            'input_retention_until': forms.DateInput(attrs={'type': 'date'}),
            'contract_start': forms.DateInput(attrs={'type': 'date'}),
            'contract_end': forms.DateInput(attrs={'type': 'date'}),
            'notes': forms.Textarea(attrs={'rows': 2}),
        }

    def clean_input_retention_until(self):
        value = self.cleaned_data['input_retention_until']
        if value and value <= timezone.localdate():
            raise forms.ValidationError('Choose a date after today, or leave it empty to store no submitted data.')
        return value


class IssueApiKeyForm(forms.Form):
    name = forms.CharField(max_length=120, label='Key Label (e.g. KenyaEMR Production)')
    environment = forms.ChoiceField(choices=[('live', 'Production (mht_live_)'), ('test', 'Sandbox (mht_test_)')])
    rate_limit_per_minute = forms.IntegerField(min_value=10, max_value=5000, initial=120)
    expires_days = forms.IntegerField(
        min_value=1,
        max_value=1095,
        required=False,
        label='Expires in Days (leave blank for non-expiring)',
    )


class IssueLicenseForm(forms.Form):
    package = forms.ModelChoiceField(queryset=ModelPackage.objects.filter(is_active=True))
    license_type = forms.ChoiceField(choices=ModelLicenseCertificate.LicenseType.choices)
    hardware_binding = forms.CharField(
        max_length=128,
        required=False,
        label='Hardware Fingerprint (optional TPM/CPU serial)',
    )
    max_seats_or_devices = forms.IntegerField(min_value=1, max_value=100000, initial=1)
    offline_grace_days = forms.IntegerField(min_value=1, max_value=3650, initial=30)
    valid_days = forms.IntegerField(
        min_value=1,
        max_value=3650,
        required=False,
        initial=365,
        label='Validity Days (leave blank for Perpetual Buy)',
    )


class RegisterDeviceForm(forms.ModelForm):
    class Meta:
        model = RegisteredEdgeDevice
        fields = [
            'device_id',
            'device_name',
            'device_category',
            'hardware_fingerprint',
            'runtime_target',
            'firmware_version',
            'installed_model_version',
            'license_certificate',
        ]
