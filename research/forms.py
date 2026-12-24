import json

from django import forms

from research.models import (
    Dataset,
    EvaluationReport,
    ExperimentRun,
    ModelVersion,
    PartnerOrganization,
    PartnerReviewNote,
    PartnerStudyAccess,
    Publication,
    ResearchStudy,
)


class ResearchStudyForm(forms.ModelForm):
    class Meta:
        labels = {'study_id': 'Study ID'}
        model = ResearchStudy
        fields = [
            'division',
            'study_id',
            'title',
            'product_line',
            'principal_investigator',
            'protocol_reference',
            'ethics_approval_ref',
            'ethics_approval_date',
            'status',
            'start_date',
            'end_date',
            'objective',
            'hypothesis',
            'is_public',
        ]
        widgets = {
            'division': forms.Select(attrs={'class': 'form-control'}),
            'study_id': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'STD-CARDIO-001'}),
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'product_line': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Multition CardioAI'}),
            'principal_investigator': forms.Select(attrs={'class': 'form-control'}),
            'protocol_reference': forms.TextInput(attrs={'class': 'form-control'}),
            'ethics_approval_ref': forms.TextInput(attrs={'class': 'form-control'}),
            'ethics_approval_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'status': forms.Select(attrs={'class': 'form-control'}),
            'start_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'end_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'objective': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'hypothesis': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }


class DatasetForm(forms.ModelForm):
    class Meta:
        labels = {'dataset_id': 'Dataset ID'}
        model = Dataset
        fields = [
            'dataset_id',
            'name',
            'source',
            'modality',
            'record_count',
            'size_description',
            'license_terms',
            'permission_status',
            'collection_period',
            'access_class',
            'storage_reference',
            'label_schema',
            'quality_notes',
            'provenance_notes',
            'bias_risks_notes',
            'deidentified_confirmed',
            'irb_ethics_verified',
            'dua_signed',
            'patient_split_enforced',
            'subgroup_representation_documented',
        ]
        widgets = {
            'dataset_id': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'DS-ECG-001'}),
            'name': forms.TextInput(attrs={'class': 'form-control'}),
            'source': forms.TextInput(attrs={'class': 'form-control'}),
            'modality': forms.TextInput(attrs={'class': 'form-control', 'placeholder': '12-lead ECG, Brain MRI, Genomics'}),
            'record_count': forms.NumberInput(attrs={'class': 'form-control'}),
            'size_description': forms.TextInput(attrs={'class': 'form-control'}),
            'license_terms': forms.TextInput(attrs={'class': 'form-control'}),
            'permission_status': forms.TextInput(attrs={'class': 'form-control'}),
            'collection_period': forms.TextInput(attrs={'class': 'form-control'}),
            'access_class': forms.Select(attrs={'class': 'form-control'}),
            'storage_reference': forms.TextInput(attrs={'class': 'form-control'}),
            'label_schema': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'quality_notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'provenance_notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'bias_risks_notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }


class DatasetChecklistForm(forms.ModelForm):
    class Meta:
        model = Dataset
        fields = [
            'permission_status',
            'deidentified_confirmed',
            'irb_ethics_verified',
            'dua_signed',
            'patient_split_enforced',
            'subgroup_representation_documented',
            'bias_risks_notes',
            'quality_notes',
        ]
        widgets = {
            'permission_status': forms.TextInput(attrs={'class': 'form-control'}),
            'bias_risks_notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'quality_notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
        }


class ExperimentRunForm(forms.ModelForm):
    configuration_text = forms.CharField(
        required=False,
        label='Configuration (JSON)',
        initial='{"learning_rate": 0.001, "batch_size": 32, "epochs": 25}',
        widget=forms.Textarea(attrs={'class': 'form-control font-mono', 'rows': 3}),
    )
    metrics_text = forms.CharField(
        required=False,
        label='Metrics (JSON)',
        initial='{"roc_auc": 0.0, "sensitivity": 0.0, "specificity": 0.0, "f1": 0.0}',
        widget=forms.Textarea(attrs={'class': 'form-control font-mono', 'rows': 3}),
    )

    class Meta:
        labels = {'run_id': 'Run ID'}
        model = ExperimentRun
        fields = [
            'run_id',
            'study',
            'dataset',
            'dataset_version',
            'code_commit',
            'random_seed',
            'split_strategy',
            'environment_spec',
            'artifact_reference',
            'status',
            'notes',
        ]
        widgets = {
            'run_id': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'EXP-2026-001'}),
            'study': forms.Select(attrs={'class': 'form-control'}),
            'dataset': forms.Select(attrs={'class': 'form-control'}),
            'dataset_version': forms.TextInput(attrs={'class': 'form-control'}),
            'code_commit': forms.TextInput(attrs={'class': 'form-control font-mono'}),
            'random_seed': forms.NumberInput(attrs={'class': 'form-control'}),
            'split_strategy': forms.TextInput(attrs={'class': 'form-control'}),
            'environment_spec': forms.TextInput(attrs={'class': 'form-control'}),
            'artifact_reference': forms.TextInput(attrs={'class': 'form-control'}),
            'status': forms.Select(attrs={'class': 'form-control'}),
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }

    def _parse_json(self, raw: str, field_label: str):
        raw = (raw or '').strip()
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise forms.ValidationError(f'{field_label} must be valid JSON: {exc}')
        if not isinstance(data, dict):
            raise forms.ValidationError(f'{field_label} must be a JSON object.')
        return data

    def clean(self):
        cleaned = super().clean()
        cleaned['configuration_parsed'] = self._parse_json(cleaned.get('configuration_text'), 'Configuration')
        cleaned['metrics_parsed'] = self._parse_json(cleaned.get('metrics_text'), 'Metrics')
        return cleaned

    def save(self, commit=True):
        obj = super().save(commit=False)
        obj.configuration = self.cleaned_data.get('configuration_parsed', {})
        obj.metrics = self.cleaned_data.get('metrics_parsed', {})
        if commit:
            obj.save()
        return obj


class ModelVersionForm(forms.ModelForm):
    class Meta:
        labels = {'model_id': 'Model ID'}
        model = ModelVersion
        fields = [
            'model_id',
            'version',
            'product_line',
            'model_family',
            'architecture',
            'training_run',
            'artifact_reference',
            'artifact_checksum',
            'release_state',
            'intended_use',
            'prohibited_use',
            'known_limitations',
            'evaluation_summary',
        ]
        widgets = {
            'model_id': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'cardioai-ecg-baseline'}),
            'version': forms.TextInput(attrs={'class': 'form-control', 'placeholder': '0.1.0'}),
            'product_line': forms.TextInput(attrs={'class': 'form-control'}),
            'model_family': forms.Select(attrs={'class': 'form-control'}),
            'architecture': forms.TextInput(attrs={'class': 'form-control', 'placeholder': '1D ResNet / Baseline Logistic Regression'}),
            'training_run': forms.Select(attrs={'class': 'form-control'}),
            'artifact_reference': forms.TextInput(attrs={'class': 'form-control'}),
            'artifact_checksum': forms.TextInput(attrs={'class': 'form-control font-mono'}),
            'release_state': forms.Select(attrs={'class': 'form-control'}),
            'intended_use': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'prohibited_use': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'known_limitations': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'evaluation_summary': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['model_family'].required = False  # Left out, it keeps the usual one.


class EvaluationReportForm(forms.ModelForm):
    metrics_text = forms.CharField(
        required=False,
        label='Additional Task Metrics (JSON, optional)',
        initial='{}',
        widget=forms.Textarea(attrs={'class': 'form-control font-mono', 'rows': 2}),
    )

    class Meta:
        model = EvaluationReport
        fields = [
            'test_protocol',
            'cohort_description',
            'roc_auc',
            'pr_auc',
            'sensitivity',
            'specificity',
            'f1_score',
            'brier_score',
            'ece_calibration',
            'subgroup_audit_passed',
            'calibration_notes',
            'confidence_intervals',
            'subgroup_results',
            'failure_analysis',
            'limitations',
        ]
        widgets = {
            'test_protocol': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'External Holdout Protocol v1.0'}),
            'cohort_description': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'roc_auc': forms.NumberInput(attrs={'class': 'form-control font-mono', 'step': '0.0001', 'min': '0', 'max': '1', 'placeholder': '0.0000'}),
            'pr_auc': forms.NumberInput(attrs={'class': 'form-control font-mono', 'step': '0.0001', 'min': '0', 'max': '1', 'placeholder': '0.0000'}),
            'sensitivity': forms.NumberInput(attrs={'class': 'form-control font-mono', 'step': '0.0001', 'min': '0', 'max': '1', 'placeholder': '0.0000'}),
            'specificity': forms.NumberInput(attrs={'class': 'form-control font-mono', 'step': '0.0001', 'min': '0', 'max': '1', 'placeholder': '0.0000'}),
            'f1_score': forms.NumberInput(attrs={'class': 'form-control font-mono', 'step': '0.0001', 'min': '0', 'max': '1', 'placeholder': '0.0000'}),
            'brier_score': forms.NumberInput(attrs={'class': 'form-control font-mono', 'step': '0.0001', 'min': '0', 'max': '1', 'placeholder': '0.0000'}),
            'ece_calibration': forms.NumberInput(attrs={'class': 'form-control font-mono', 'step': '0.0001', 'min': '0', 'max': '1', 'placeholder': '0.0000'}),
            'calibration_notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'confidence_intervals': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'subgroup_results': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'failure_analysis': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'limitations': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
        }

    def clean_metrics_text(self):
        raw = (self.cleaned_data.get('metrics_text') or '').strip()
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise forms.ValidationError(f'Metrics must be valid JSON: {exc}')
        if not isinstance(data, dict):
            raise forms.ValidationError('Metrics must be a JSON object.')
        return data

    def save(self, commit=True):
        obj = super().save(commit=False)
        obj.metrics = self.cleaned_data.get('metrics_text', {})
        if commit:
            obj.save()
        return obj


class PublicationForm(forms.ModelForm):
    class Meta:
        model = Publication
        fields = [
            'title',
            'authors',
            'affiliations',
            'venue',
            'doi',
            'submission_status',
            'related_study',
            'file_link',
            'published_date',
            'abstract',
            'is_public',
        ]
        widgets = {
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'authors': forms.TextInput(attrs={'class': 'form-control'}),
            'affiliations': forms.TextInput(attrs={'class': 'form-control'}),
            'venue': forms.TextInput(attrs={'class': 'form-control'}),
            'doi': forms.TextInput(attrs={'class': 'form-control'}),
            'submission_status': forms.Select(attrs={'class': 'form-control'}),
            'related_study': forms.Select(attrs={'class': 'form-control'}),
            'file_link': forms.URLInput(attrs={'class': 'form-control'}),
            'published_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'abstract': forms.Textarea(attrs={'class': 'form-control', 'rows': 4}),
        }


class PartnerOrganizationForm(forms.ModelForm):
    class Meta:
        model = PartnerOrganization
        fields = ['name', 'institution_type', 'country', 'dua_reference', 'ethics_reference', 'is_active']
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'University Teaching Hospital'}),
            'institution_type': forms.Select(attrs={'class': 'form-control'}),
            'country': forms.TextInput(attrs={'class': 'form-control'}),
            'dua_reference': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'DUA-2026-001'}),
            'ethics_reference': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'IRB-2026-XXX'}),
        }


class PartnerStudyAccessForm(forms.ModelForm):
    class Meta:
        model = PartnerStudyAccess
        fields = ['organization', 'partner_user', 'study', 'access_role', 'expires_at', 'nda_confirmed', 'is_active']
        widgets = {
            'organization': forms.Select(attrs={'class': 'form-control'}),
            'partner_user': forms.Select(attrs={'class': 'form-control'}),
            'study': forms.Select(attrs={'class': 'form-control'}),
            'access_role': forms.Select(attrs={'class': 'form-control'}),
            'expires_at': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
        }


class PartnerReviewNoteForm(forms.ModelForm):
    class Meta:
        model = PartnerReviewNote
        fields = ['model_version', 'category', 'severity', 'summary', 'details']
        widgets = {
            'model_version': forms.Select(attrs={'class': 'form-control'}),
            'category': forms.Select(attrs={'class': 'form-control'}),
            'severity': forms.Select(attrs={'class': 'form-control'}),
            'summary': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Concise clinical or ethics finding'}),
            'details': forms.Textarea(attrs={'class': 'form-control', 'rows': 4, 'placeholder': 'Document observations, safety concerns, subgroup checks, or protocol notes (zero patient PII).'}),
        }

