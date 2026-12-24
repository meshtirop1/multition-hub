from django import forms
from django.utils import timezone

from deployments.kinds import grouped_choices
from deployments.models import (
    PILOT_END_DATE_MESSAGE,
    PILOT_LICENSE_ONLY_MESSAGE,
    ClientDeployment,
    ModelLicenseCertificate,
    ModelPackage,
    RegisteredEdgeDevice,
)


def package_choice_label(package: ModelPackage) -> str:
    return str(package) if package.can_be_sold else f'{package} [Not for sale]'


class ModelPackageForm(forms.ModelForm):
    class Meta:
        model = ModelPackage
        fields = '__all__'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if 'modality' in self.fields:  # Not there once somebody signed for a release.
            self.fields['modality'].choices = [('', '---------'), *grouped_choices()]


class ClientContractForm(forms.ModelForm):
    """
    The not-for-sale rule for client contracts, shared by the workspace and the admin. An existing paying
    contract can still be edited, including removing packages or adding packages that are for sale; when its
    commercial model stays the same, only newly added packages are checked.
    """

    class Meta:
        model = ClientDeployment
        fields = '__all__'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields['licensed_packages']
        field.queryset = field.queryset.select_related('model_version')
        field.label_from_instance = package_choice_label

    def clean(self):
        cleaned = super().clean()
        commercial_model = cleaned.get('commercial_model')
        if not commercial_model or commercial_model == ClientDeployment.CommercialModel.PILOT_TRIAL:
            return cleaned
        if not self.instance._state.adding and not {'commercial_model', 'licensed_packages'} & set(self.changed_data):
            return cleaned
        packages = cleaned.get('licensed_packages') or []
        if not self.instance._state.adding and 'commercial_model' not in self.changed_data:
            existing_ids = set(self.instance.licensed_packages.values_list('pk', flat=True))
            packages = [pkg for pkg in packages if pkg.pk not in existing_ids]
        blocked = [pkg.code for pkg in packages if not pkg.can_be_sold]
        if blocked:
            self.add_error(
                'licensed_packages',
                f'Not for sale: {", ".join(blocked)}. Choose the commercial model '
                f'"{ClientDeployment.CommercialModel.PILOT_TRIAL.label}" or remove these packages.',
            )
        return cleaned


class ClientDeploymentForm(ClientContractForm):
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
    package = forms.ModelChoiceField(queryset=ModelPackage.objects.medical().filter(is_active=True).select_related('model_version'))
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

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['package'].label_from_instance = package_choice_label

    def clean(self):
        cleaned = super().clean()
        package = cleaned.get('package')
        license_type = cleaned.get('license_type')
        if package and license_type and not package.can_be_sold:
            if license_type != ModelLicenseCertificate.LicenseType.PILOT_TRIAL:
                self.add_error('license_type', PILOT_LICENSE_ONLY_MESSAGE)
            elif not cleaned.get('valid_days') and 'valid_days' not in self.errors:
                self.add_error('valid_days', PILOT_END_DATE_MESSAGE)
        return cleaned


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
