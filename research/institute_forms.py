import json

from django import forms

from research.desk_rules import REQUIRED_REVIEWS, WORKING_STATUSES
from research.doi import is_invented
from research.models import (
    AnalysisSession,
    Biosample,
    DataAccessRequest,
    DatasetFile,
    EditorialDecision,
    FeeRule,
    KnowledgeArticle,
    LabNotebookEntry,
    LiteratureReference,
    ManuscriptSubmission,
    ModelMonitoringSnapshot,
    PeerReviewAssignment,
    ReferenceDataAsset,
    ResearchCall,
    ResearcherApplication,
    ResearchGrant,
    WorkflowPipeline,
    WorkflowRun,
)


class BiosampleForm(forms.ModelForm):
    class Meta:
        model = Biosample
        fields = [
            'sample_id',
            'study',
            'parent_sample',
            'organism_taxon',
            'tissue_source',
            'sample_type',
            'collection_date',
            'freezer_location',
            'plate_batch_ref',
            'consent_verified',
            'consent_allowed_uses',
            'consent_expires_at',
            'biosafety_level',
            'linked_datasets',
            'notes',
        ]
        widgets = {
            'sample_id': forms.TextInput(attrs={'class': 'form-control font-mono', 'placeholder': 'SMP-CARDIO-003'}),
            'study': forms.Select(attrs={'class': 'form-control'}),
            'parent_sample': forms.Select(attrs={'class': 'form-control'}),
            'organism_taxon': forms.TextInput(attrs={'class': 'form-control'}),
            'tissue_source': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Peripheral whole blood (UBERON:0000178)'}),
            'sample_type': forms.TextInput(attrs={'class': 'form-control'}),
            'collection_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'freezer_location': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Freezer-B2 / Rack-4 / Box-12 / Slot-A3'}),
            'plate_batch_ref': forms.TextInput(attrs={'class': 'form-control'}),
            'consent_allowed_uses': forms.TextInput(attrs={'class': 'form-control'}),
            'consent_expires_at': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'biosafety_level': forms.Select(attrs={'class': 'form-control'}),
            'linked_datasets': forms.SelectMultiple(attrs={'class': 'form-control', 'size': 3}),
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }


class LabNotebookEntryForm(forms.ModelForm):
    class Meta:
        model = LabNotebookEntry
        fields = [
            'entry_id',
            'title',
            'study',
            'protocol_version',
            'template_type',
            'samples',
            'datasets',
            'experiment_run',
            'content',
        ]
        widgets = {
            'entry_id': forms.TextInput(attrs={'class': 'form-control font-mono', 'placeholder': 'ELN-2026-004'}),
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'study': forms.Select(attrs={'class': 'form-control'}),
            'protocol_version': forms.TextInput(attrs={'class': 'form-control'}),
            'template_type': forms.Select(attrs={'class': 'form-control'}),
            'samples': forms.SelectMultiple(attrs={'class': 'form-control', 'size': 3}),
            'datasets': forms.SelectMultiple(attrs={'class': 'form-control', 'size': 3}),
            'experiment_run': forms.Select(attrs={'class': 'form-control'}),
            'content': forms.Textarea(attrs={'class': 'form-control', 'rows': 5}),
        }


class DataAccessRequestForm(forms.ModelForm):
    class Meta:
        model = DataAccessRequest
        fields = ['request_code', 'dataset', 'study', 'expires_at', 'dua_verified', 'ethics_verified', 'justification']
        widgets = {
            'request_code': forms.TextInput(attrs={'class': 'form-control font-mono', 'placeholder': 'DAR-2026-002'}),
            'dataset': forms.Select(attrs={'class': 'form-control'}),
            'study': forms.Select(attrs={'class': 'form-control'}),
            'expires_at': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'justification': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
        }


class DatasetFileForm(forms.ModelForm):
    class Meta:
        model = DatasetFile
        fields = ['filename', 'path_uri', 'file_format', 'size_bytes', 'checksum_sha256', 'storage_tier', 'qc_status']
        widgets = {
            'filename': forms.TextInput(attrs={'class': 'form-control font-mono'}),
            'path_uri': forms.TextInput(attrs={'class': 'form-control font-mono', 'placeholder': 's3://multition-research-vault/...'}),
            'file_format': forms.Select(attrs={'class': 'form-control'}),
            'size_bytes': forms.NumberInput(attrs={'class': 'form-control'}),
            'checksum_sha256': forms.TextInput(attrs={'class': 'form-control font-mono'}),
            'storage_tier': forms.Select(attrs={'class': 'form-control'}),
            'qc_status': forms.Select(attrs={'class': 'form-control'}),
        }


class ReferenceDataAssetForm(forms.ModelForm):
    class Meta:
        model = ReferenceDataAsset
        fields = ['asset_id', 'name', 'version', 'category', 'organism', 'source_url', 'storage_uri', 'checksum_sha256', 'description']
        widgets = {
            'asset_id': forms.TextInput(attrs={'class': 'form-control font-mono', 'placeholder': 'REF-GRCH38-P14'}),
            'name': forms.TextInput(attrs={'class': 'form-control'}),
            'version': forms.TextInput(attrs={'class': 'form-control'}),
            'category': forms.Select(attrs={'class': 'form-control'}),
            'organism': forms.TextInput(attrs={'class': 'form-control'}),
            'source_url': forms.URLInput(attrs={'class': 'form-control'}),
            'storage_uri': forms.TextInput(attrs={'class': 'form-control font-mono'}),
            'checksum_sha256': forms.TextInput(attrs={'class': 'form-control font-mono'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }


class WorkflowPipelineForm(forms.ModelForm):
    class Meta:
        model = WorkflowPipeline
        fields = [
            'pipeline_id',
            'name',
            'version',
            'engine',
            'category',
            'git_repository',
            'git_tag',
            'container_image_digest',
            'est_cost_usd_per_run',
            'description',
        ]
        widgets = {
            'pipeline_id': forms.TextInput(attrs={'class': 'form-control font-mono', 'placeholder': 'PIPE-NF-VARIANT'}),
            'name': forms.TextInput(attrs={'class': 'form-control'}),
            'version': forms.TextInput(attrs={'class': 'form-control'}),
            'engine': forms.Select(attrs={'class': 'form-control'}),
            'category': forms.Select(attrs={'class': 'form-control'}),
            'git_repository': forms.TextInput(attrs={'class': 'form-control'}),
            'git_tag': forms.TextInput(attrs={'class': 'form-control font-mono'}),
            'container_image_digest': forms.TextInput(attrs={'class': 'form-control font-mono'}),
            'est_cost_usd_per_run': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }


class WorkflowRunForm(forms.ModelForm):
    parameters_text = forms.CharField(
        required=False,
        label='Pipeline Parameters (JSON)',
        initial='{"reference": "GRCh38.p14", "threads": 8, "min_q30": 30}',
        widget=forms.Textarea(attrs={'class': 'form-control font-mono', 'rows': 2}),
    )

    class Meta:
        model = WorkflowRun
        fields = ['run_id', 'pipeline', 'study', 'queue_name', 'priority', 'input_datasets']
        widgets = {
            'run_id': forms.TextInput(attrs={'class': 'form-control font-mono', 'placeholder': 'WFR-2026-004'}),
            'pipeline': forms.Select(attrs={'class': 'form-control'}),
            'study': forms.Select(attrs={'class': 'form-control'}),
            'queue_name': forms.Select(attrs={'class': 'form-control'}),
            'priority': forms.Select(attrs={'class': 'form-control'}),
            'input_datasets': forms.SelectMultiple(attrs={'class': 'form-control', 'size': 3}),
        }

    def clean_parameters_text(self):
        raw = (self.cleaned_data.get('parameters_text') or '').strip()
        if not raw:
            return {}
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise forms.ValidationError(f'Parameters must be valid JSON: {exc}')
        if not isinstance(parsed, dict):
            raise forms.ValidationError('Parameters must be a JSON object.')
        return parsed


class AnalysisSessionForm(forms.ModelForm):
    class Meta:
        model = AnalysisSession
        fields = ['session_id', 'study', 'tool', 'environment_image', 'cpu_cores', 'memory_gb', 'gpu_enabled', 'notebook_report_url']
        widgets = {
            'session_id': forms.TextInput(attrs={'class': 'form-control font-mono', 'placeholder': 'SES-2026-003'}),
            'study': forms.Select(attrs={'class': 'form-control'}),
            'tool': forms.Select(attrs={'class': 'form-control'}),
            'environment_image': forms.TextInput(attrs={'class': 'form-control font-mono'}),
            'cpu_cores': forms.NumberInput(attrs={'class': 'form-control', 'min': 1, 'max': 64}),
            'memory_gb': forms.NumberInput(attrs={'class': 'form-control', 'min': 2, 'max': 256}),
            'notebook_report_url': forms.TextInput(attrs={'class': 'form-control'}),
        }


class ModelMonitoringSnapshotForm(forms.ModelForm):
    class Meta:
        model = ModelMonitoringSnapshot
        fields = ['input_drift_score', 'eval_accuracy', 'latency_p95_ms', 'request_count', 'notes']
        widgets = {
            'input_drift_score': forms.NumberInput(attrs={'class': 'form-control font-mono', 'step': '0.0001'}),
            'eval_accuracy': forms.NumberInput(attrs={'class': 'form-control font-mono', 'step': '0.0001'}),
            'latency_p95_ms': forms.NumberInput(attrs={'class': 'form-control font-mono', 'step': '0.01'}),
            'request_count': forms.NumberInput(attrs={'class': 'form-control'}),
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }


class KnowledgeArticleForm(forms.ModelForm):
    class Meta:
        model = KnowledgeArticle
        fields = ['title', 'category', 'version', 'tags', 'body']
        widgets = {
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'category': forms.Select(attrs={'class': 'form-control'}),
            'version': forms.TextInput(attrs={'class': 'form-control'}),
            'tags': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'sop, ecg, de-identification'}),
            'body': forms.Textarea(attrs={'class': 'form-control', 'rows': 5}),
        }


class LiteratureReferenceForm(forms.ModelForm):
    class Meta:
        model = LiteratureReference
        fields = ['pmid', 'doi', 'title', 'authors', 'journal', 'year', 'tags', 'pdf_url', 'related_study', 'abstract']
        widgets = {
            'pmid': forms.TextInput(attrs={'class': 'form-control font-mono'}),
            'doi': forms.TextInput(attrs={'class': 'form-control font-mono'}),
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'authors': forms.TextInput(attrs={'class': 'form-control'}),
            'journal': forms.TextInput(attrs={'class': 'form-control'}),
            'year': forms.NumberInput(attrs={'class': 'form-control'}),
            'tags': forms.TextInput(attrs={'class': 'form-control'}),
            'pdf_url': forms.URLInput(attrs={'class': 'form-control'}),
            'related_study': forms.Select(attrs={'class': 'form-control'}),
            'abstract': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
        }


class ResearchGrantForm(forms.ModelForm):
    class Meta:
        model = ResearchGrant
        fields = [
            'grant_code',
            'title',
            'funder',
            'study',
            'principal_investigator',
            'billing_code',
            'total_budget_usd',
            'compute_quota_usd',
            'compute_spend_usd',
            'start_date',
            'end_date',
            'next_report_due',
            'status',
        ]
        widgets = {
            'grant_code': forms.TextInput(attrs={'class': 'form-control font-mono'}),
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'funder': forms.TextInput(attrs={'class': 'form-control'}),
            'study': forms.Select(attrs={'class': 'form-control'}),
            'principal_investigator': forms.Select(attrs={'class': 'form-control'}),
            'billing_code': forms.TextInput(attrs={'class': 'form-control font-mono'}),
            'total_budget_usd': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'compute_quota_usd': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'compute_spend_usd': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'start_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'end_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'next_report_due': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'status': forms.Select(attrs={'class': 'form-control'}),
        }


class ResearchCallForm(forms.ModelForm):
    class Meta:
        model = ResearchCall
        fields = [
            'title',
            'call_type',
            'field',
            'review_mode',
            'submission_fee_usd',
            'publication_fee_usd',
            'deadline',
            'is_open',
            'description',
        ]
        widgets = {
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'call_type': forms.Select(attrs={'class': 'form-control'}),
            'field': forms.TextInput(attrs={'class': 'form-control'}),
            'review_mode': forms.Select(attrs={'class': 'form-control'}),
            'submission_fee_usd': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'publication_fee_usd': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'deadline': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
        }


class ResearcherApplicationForm(forms.ModelForm):
    class Meta:
        model = ResearcherApplication
        fields = ['full_name', 'email', 'orcid', 'affiliation', 'research_interests', 'cv_url', 'referees', 'cover_note']
        widgets = {
            'full_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Dr. Amina Ochieng'}),
            'email': forms.EmailInput(attrs={'class': 'form-control', 'placeholder': 'amina.ochieng@university.ac.ke'}),
            'orcid': forms.TextInput(attrs={'class': 'form-control font-mono', 'placeholder': '0000-0002-1825-0097'}),
            'affiliation': forms.TextInput(attrs={'class': 'form-control'}),
            'research_interests': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'cv_url': forms.URLInput(attrs={'class': 'form-control', 'placeholder': 'https://orcid.org/... or CV PDF URL'}),
            'referees': forms.Textarea(attrs={'class': 'form-control', 'rows': 2, 'placeholder': 'Referee 1 Name <email>; Referee 2 Name <email>'}),
            'cover_note': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
        }


class PublicManuscriptSubmissionForm(forms.ModelForm):
    class Meta:
        model = ManuscriptSubmission
        fields = [
            'call',
            'title',
            'field',
            'keywords',
            'authors_text',
            'corresponding_email',
            'abstract',
            'ethics_statement',
            'data_availability_statement',
            'code_availability_statement',
            'coi_declaration',
            'pdf_url',
        ]
        widgets = {
            'call': forms.Select(attrs={'class': 'form-control'}),
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'field': forms.TextInput(attrs={'class': 'form-control'}),
            'keywords': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'ECG, diabetes, clinical AI, validation'}),
            'authors_text': forms.Textarea(attrs={'class': 'form-control', 'rows': 2, 'placeholder': 'One author per line with affiliation and ORCID'}),
            'corresponding_email': forms.EmailInput(attrs={'class': 'form-control'}),
            'abstract': forms.Textarea(attrs={'class': 'form-control', 'rows': 5}),
            'ethics_statement': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'data_availability_statement': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'code_availability_statement': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'coi_declaration': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'pdf_url': forms.URLInput(attrs={'class': 'form-control', 'placeholder': 'https://...'}),
        }


class SubmissionValidationForm(forms.ModelForm):
    class Meta:
        model = ManuscriptSubmission
        fields = [
            'status',
            'linked_workflow_run',
            'validation_plagiarism_passed',
            'validation_similarity_pct',
            'validation_references_passed',
            'validation_ethics_passed',
            'validation_data_code_passed',
            'validation_coi_passed',
            'validation_reproducibility_passed',
            'copyediting_status',
            'author_proof_approved',
            'doi',
            'license_spdx',
            'notice_type',
            'notice_text',
        ]
        widgets = {
            'status': forms.Select(attrs={'class': 'form-control'}),
            'linked_workflow_run': forms.Select(attrs={'class': 'form-control'}),
            'validation_similarity_pct': forms.NumberInput(attrs={'class': 'form-control font-mono', 'step': '0.1'}),
            'copyediting_status': forms.Select(attrs={'class': 'form-control'}),
            'doi': forms.TextInput(attrs={'class': 'form-control font-mono', 'placeholder': 'Leave empty until the DOI is registered'}),
            'license_spdx': forms.TextInput(attrs={'class': 'form-control'}),
            'notice_type': forms.Select(attrs={'class': 'form-control'}),
            'notice_text': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.stored_doi = self.instance.doi
        self.initial['doi'] = self.instance.public_doi
        if self.instance.status in WORKING_STATUSES:
            labels = dict(ManuscriptSubmission.Status.choices)
            self.fields['status'].choices = [(status, labels[status]) for status in WORKING_STATUSES]
        else:  # The result of a decision, a payment or a notice, which a form must not change.
            del self.fields['status']

    def clean_doi(self):
        doi = self.cleaned_data['doi'].strip()
        if is_invented(doi):
            raise forms.ValidationError('10.5555 is only for tests. Enter a DOI that is registered.')
        if not doi and is_invented(self.stored_doi):
            return self.stored_doi
        return doi


class PeerReviewForm(forms.ModelForm):
    class Meta:
        model = PeerReviewAssignment
        fields = [
            'score_originality',
            'score_methodology',
            'score_reproducibility',
            'score_clarity',
            'recommendation',
            'coi_declared_none',
            'comments_to_author',
            'confidential_to_editor',
        ]
        widgets = {
            'score_originality': forms.NumberInput(attrs={'class': 'form-control', 'min': 1, 'max': 5}),
            'score_methodology': forms.NumberInput(attrs={'class': 'form-control', 'min': 1, 'max': 5}),
            'score_reproducibility': forms.NumberInput(attrs={'class': 'form-control', 'min': 1, 'max': 5}),
            'score_clarity': forms.NumberInput(attrs={'class': 'form-control', 'min': 1, 'max': 5}),
            'recommendation': forms.Select(attrs={'class': 'form-control'}),
            'comments_to_author': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'confidential_to_editor': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }


class EditorialDecisionForm(forms.ModelForm):
    review_exception_reason = forms.CharField(
        required=False,
        label=f'Fewer than {REQUIRED_REVIEWS} reviews: why this paper can still be accepted',
        widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
    )

    class Meta:
        model = EditorialDecision
        fields = ['decision', 'rationale']
        widgets = {
            'decision': forms.Select(attrs={'class': 'form-control'}),
            'rationale': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
        }


class FeeRuleForm(forms.ModelForm):
    class Meta:
        model = FeeRule
        fields = ['name', 'fee_type', 'amount_usd', 'currency', 'call', 'waiver_policy', 'is_active']
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control'}),
            'fee_type': forms.Select(attrs={'class': 'form-control'}),
            'amount_usd': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'currency': forms.TextInput(attrs={'class': 'form-control'}),
            'call': forms.Select(attrs={'class': 'form-control'}),
            'waiver_policy': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }
