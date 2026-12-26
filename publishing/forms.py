"""Validated forms for author registration, submission, revisions, editorial review, and branded publishing."""

from __future__ import annotations

import io
import os
from itertools import groupby

from django import forms
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db.models import Q
from pypdf import PdfReader

from accounts.models import User
from accounts.portals import PUBLISHING, WORKSPACE, email_taken_message
from multition.plain_text import refuse_addresses, refuse_control_characters
from multition.uploads import SUPPLEMENT_TYPES, check_upload
from publishing.models import (
    AIDetectionReport,
    AuthorProfile,
    EditorialDecisionRecord,
    IntegrityAllegationCase,
    Journal,
    Manuscript,
    ManuscriptAppeal,
    ManuscriptVersion,
    PeerReview,
    PublicationRecord,
    PublisherBrandTemplate,
    PublishingFeeInvoice,
    ReadingHelpConsent,
    ResearchIntegrityCheck,
    SimilarityReport,
    SupplementaryFile,
)
from publishing.services.reading_help import journals_that_offer_it
from publishing.services.verification_engine import (
    InvalidDocxUploadError,
    open_docx_safely,
)

MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB
MAX_AUTHORS = 50


def validate_manuscript_upload(uploaded_file) -> str:
    """Validate file extension, size limit, magic signature, macro-free status, and DOCX/PDF structural readability."""
    if not uploaded_file:
        raise ValidationError('Please select a manuscript file (.docx or .pdf).')
    if uploaded_file.size > MAX_UPLOAD_BYTES:
        raise ValidationError('Manuscript file exceeds the 25 MB upload limit.')
    fname = uploaded_file.name or ''
    ext = os.path.splitext(fname)[1].lower()
    if ext == '.docm':
        raise ValidationError(
            'Macro-enabled Word documents (.docm) are not permitted for security reasons. '
            'Please save as a standard macro-free Word Document (.docx).'
        )
    if ext not in {'.docx', '.pdf'}:
        raise ValidationError('Only Microsoft Word (.docx) and PDF (.pdf) files are accepted.')

    pos = uploaded_file.tell()
    raw_bytes = uploaded_file.read()
    uploaded_file.seek(pos)

    if ext == '.docx':
        if not raw_bytes.startswith(b'PK'):
            raise ValidationError('Uploaded .docx file does not have a valid Office Open XML (.docx) signature.')
        try:
            open_docx_safely(raw_bytes, filename=fname)
        except InvalidDocxUploadError as exc:
            raise ValidationError(str(exc)) from exc
        return 'docx'

    if not raw_bytes.startswith(b'%PDF-'):
        raise ValidationError('Uploaded .pdf file does not have a valid PDF signature.')
    try:
        reader = PdfReader(io.BytesIO(raw_bytes))
        if reader.is_encrypted:
            raise ValidationError('Uploaded PDF is password-protected. Please upload an unencrypted PDF or .docx file.')
        if len(reader.pages) == 0:
            raise ValidationError('Uploaded PDF contains no pages.')
    except ValidationError:
        raise
    except Exception as exc:
        raise ValidationError(f'Uploaded PDF file appears corrupted or unreadable ({exc}).') from exc
    return 'pdf'


class AuthorRegistrationForm(forms.Form):
    full_name = forms.CharField(max_length=150, label='Full Name', validators=[refuse_control_characters, refuse_addresses])
    email = forms.EmailField(label='Institutional or Academic Email')
    password1 = forms.CharField(widget=forms.PasswordInput, label='Password (minimum 10 characters)')
    password2 = forms.CharField(widget=forms.PasswordInput, label='Confirm Password')
    affiliation = forms.CharField(max_length=220, label='Institutional Affiliation')
    department = forms.CharField(max_length=180, required=False, label='Department / Faculty')
    city = forms.CharField(max_length=100, label='City')
    country = forms.CharField(max_length=100, label='Country')
    orcid = forms.CharField(max_length=40, required=False, label='ORCID (optional, e.g. 0000-0002-1825-0097)')
    biography = forms.CharField(widget=forms.Textarea(attrs={'rows': 3}), required=False, label='Short Academic Biography')

    def clean_email(self):
        email = self.cleaned_data['email'].strip().lower()
        existing = User.objects.filter(email__iexact=email).first()
        if existing is not None:

            raise ValidationError(email_taken_message(existing, PUBLISHING))
        return email

    def clean(self):
        cleaned = super().clean()
        p1 = cleaned.get('password1')
        p2 = cleaned.get('password2')
        if p1 and p2 and p1 != p2:
            self.add_error('password2', 'Passwords do not match.')
        if p1:
            try:
                validate_password(p1)
            except ValidationError as exc:
                self.add_error('password1', exc)
        return cleaned


class AuthorProfileForm(forms.ModelForm):
    full_name = forms.CharField(max_length=150, label='Full Name', validators=[refuse_control_characters, refuse_addresses])

    class Meta:
        model = AuthorProfile
        fields = [
            'affiliation',
            'department',
            'city',
            'country',
            'orcid',
            'biography',
            'reviewer_expertise',
            'public_profile_enabled',
        ]
        labels = {'public_profile_enabled': 'Show my public author page once an article of mine is published'}
        widgets = {
            'biography': forms.Textarea(attrs={'rows': 4}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.orcid_verified_at:
            # A verified iD can only change by re-authenticating with ORCID, never by typing.
            self.fields['orcid'].disabled = True
            self.fields['orcid'].help_text = 'Verified with ORCID. Use "Disconnect" below to change it.'


class JournalsByDivision(forms.models.ModelChoiceIterator):
    """The journals of a select box, under the names of their divisions."""

    def __iter__(self):
        if self.field.empty_label is not None:
            yield '', self.field.empty_label
        for division, journals in groupby(self.queryset, key=lambda journal: journal.division):
            yield division.name, [self.choice(journal) for journal in journals]


class ManuscriptSubmissionForm(forms.ModelForm):
    manuscript_file = forms.FileField(
        required=False,
        label='Manuscript Document (.docx recommended, .pdf supported)',
        help_text='DOCX enables full automated font, margin, spacing, heading, table, and image DPI verification. Required on final submission (optional while saving a draft).',
    )
    anonymized_review_file = forms.FileField(
        required=False,
        label='Anonymized Review Copy (for journals that hide the authors from reviewers)',
    )
    co_authors_lines = forms.CharField(
        required=False,
        widget=forms.Textarea(
            attrs={
                'rows': 4,
                'placeholder': 'Jane A. Mwangi | Department of Biomedical Engineering | Example University | Nairobi | Kenya | j.mwangi@example.edu | 0000-0002-1825-0097 | yes | Conceptualization, Methodology | yes',
            }
        ),
        label='Authors, Affiliations & CRediT Roles (one author per line)',
        help_text='Format: Full Name | Department | Institution | City | Country | Email | ORCID | Corresponding (yes/no) | CRediT Roles (optional) | Publish Email (yes/no). Leave blank to use your Author Profile.',
    )
    supplementary_title = forms.CharField(max_length=180, required=False, label='Supplementary File Title (optional)')
    supplementary_category = forms.ChoiceField(
        choices=SupplementaryFile.FileCategory.choices,
        required=False,
        label='Supplementary Category',
    )
    supplementary_file = forms.FileField(required=False, label='Supplementary Material (dataset, figure, appendix)')

    article_type = forms.CharField(
        max_length=64,
        required=False,
        initial='Original Research',
        label='Article Type',
        help_text='E.g. Original Research, Review Article, Short Communication, Clinical Trial, Case Report, Methods Paper.',
    )
    originality_confirmed = forms.BooleanField(
        required=False,
        initial=True,
        label='I confirm this manuscript is original work and has not been published previously.',
    )
    no_parallel_submission_confirmed = forms.BooleanField(
        required=False,
        initial=True,
        label='I confirm this manuscript is not currently under consideration at any other journal.',
    )
    license_policy_confirmed = forms.BooleanField(
        required=False,
        initial=True,
        label='I agree to the journal open-access licence, peer-review model, and publication ethics policy.',
    )
    reading_help_agreed = forms.BooleanField(
        required=False, label='Reviewers of this paper may ask Gemini, a program of Google, to read it with them.'
    )

    class Meta:
        model = Manuscript
        fields = [
            'journal',
            'article_type',
            'title',
            'abstract',
            'keywords',
            'cover_letter',
            'suggested_reviewers',
            'opposed_reviewers',
            'funding_declaration',
            'coi_declaration',
            'ethical_approval_info',
            'data_availability_statement',
            'ai_use_disclosure_type',
            'ai_use_disclosure_details',
            'originality_confirmed',
            'no_parallel_submission_confirmed',
            'license_policy_confirmed',
        ]
        widgets = {
            'abstract': forms.Textarea(attrs={'rows': 5}),
            'cover_letter': forms.Textarea(attrs={'rows': 3}),
            'suggested_reviewers': forms.Textarea(attrs={'rows': 2}),
            'opposed_reviewers': forms.Textarea(attrs={'rows': 2}),
            'funding_declaration': forms.Textarea(attrs={'rows': 2}),
            'coi_declaration': forms.Textarea(attrs={'rows': 2}),
            'ethical_approval_info': forms.Textarea(attrs={'rows': 2}),
            'data_availability_statement': forms.Textarea(attrs={'rows': 2}),
            'ai_use_disclosure_details': forms.Textarea(attrs={'rows': 2}),
        }

    def __init__(self, *args, is_draft: bool = False, **kwargs):
        self.is_draft = is_draft
        super().__init__(*args, **kwargs)
        journals = Journal.objects.accepting_submissions()
        if self.instance.journal_id:
            # A saved draft keeps its journal, so its author can still open and edit it. See clean_journal.
            journals = Journal.objects.filter(Q(pk__in=journals) | Q(pk=self.instance.journal_id))
        self.fields['journal'].iterator = JournalsByDivision
        self.fields['journal'].queryset = journals.by_division()
        self.journals_with_reading_help = list(journals_that_offer_it(journals).order_by('title'))
        if self.journals_with_reading_help:
            self.fields['reading_help_agreed'].initial = bool(
                self.instance.pk and ReadingHelpConsent.objects.filter(manuscript=self.instance).exists()
            )
        else:
            del self.fields['reading_help_agreed']
        if self.is_draft:
            for fld in ('abstract', 'keywords', 'funding_declaration', 'coi_declaration', 'ai_use_disclosure_type'):
                self.fields[fld].required = False

    def clean_journal(self):
        journal = self.cleaned_data['journal']
        if not self.is_draft and not journal.accepts_submissions:
            raise ValidationError(
                'This journal does not accept new submissions at the moment. Choose another journal or keep your draft.'
            )
        return journal

    def clean_article_type(self):
        val = (self.cleaned_data.get('article_type') or '').strip()
        return val or 'Original Research'

    def clean_manuscript_file(self):
        f = self.cleaned_data.get('manuscript_file')
        if f:
            validate_manuscript_upload(f)
        elif not self.is_draft:
            raise ValidationError('Please select a manuscript file (.docx or .pdf).')
        return f

    def clean_anonymized_review_file(self):
        f = self.cleaned_data.get('anonymized_review_file')
        if f:
            validate_manuscript_upload(f)
        return f

    def clean_supplementary_file(self):
        check_upload(self.cleaned_data['supplementary_file'], SUPPLEMENT_TYPES)
        return self.cleaned_data['supplementary_file']

    def clean_co_authors_lines(self):
        lines = self.cleaned_data['co_authors_lines']
        if sum(1 for line in lines.splitlines() if line.strip()) > MAX_AUTHORS:
            raise ValidationError(f'This form takes {MAX_AUTHORS} authors at most. For more, write to the editorial office.')
        return lines

    def clean(self):
        cleaned = super().clean()
        if self.is_draft:
            if not cleaned.get('funding_declaration'):
                cleaned['funding_declaration'] = 'No external funding received.'
            if not cleaned.get('coi_declaration'):
                cleaned['coi_declaration'] = 'The authors declare no competing financial or personal interests.'
            if not cleaned.get('ai_use_disclosure_type'):
                cleaned['ai_use_disclosure_type'] = Manuscript.AIDisclosureType.NONE
        else:
            # Enforce explicit declaration checkboxes when rendered in the Spec v2 form
            if self.data.get('declarations_present') == '1':
                for fld in ('originality_confirmed', 'no_parallel_submission_confirmed', 'license_policy_confirmed'):
                    if not cleaned.get(fld):
                        self.add_error(fld, 'This mandatory author declaration must be confirmed before submission.')
            else:
                cleaned['originality_confirmed'] = True
                cleaned['no_parallel_submission_confirmed'] = True
                cleaned['license_policy_confirmed'] = True
        return cleaned


class ManuscriptRevisionForm(forms.Form):
    manuscript_file = forms.FileField(label='Clean Revised Manuscript (.docx or .pdf)')
    tracked_changes_file = forms.FileField(
        required=False,
        label='Tracked-Changes / Marked-Up Copy (optional .docx or .pdf)',
    )
    anonymized_review_file = forms.FileField(required=False, label='Updated Anonymized Review Copy (needed when a PDF names the authors)')
    author_revision_notes = forms.CharField(
        widget=forms.Textarea(attrs={'rows': 3}),
        label='Summary of Corrections',
    )
    point_by_point_response = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={'rows': 5}),
        label='Point-by-Point Response to Editorial & Reviewer Comments',
        help_text='Address each reviewer comment item by item.',
    )

    def clean_manuscript_file(self):
        f = self.cleaned_data.get('manuscript_file')
        validate_manuscript_upload(f)
        return f

    def clean_tracked_changes_file(self):
        f = self.cleaned_data.get('tracked_changes_file')
        if f:
            validate_manuscript_upload(f)
        return f

    def clean_anonymized_review_file(self):
        f = self.cleaned_data.get('anonymized_review_file')
        if f:
            validate_manuscript_upload(f)
        return f

    def clean(self):
        cleaned = super().clean()
        if not (cleaned.get('point_by_point_response') or '').strip():
            cleaned['point_by_point_response'] = (cleaned.get('author_revision_notes') or '').strip()
        return cleaned


class EditorialDecisionForm(forms.ModelForm):
    class Meta:
        model = EditorialDecisionRecord
        fields = ['decision', 'decision_letter', 'internal_notes']
        widgets = {
            'decision_letter': forms.Textarea(attrs={'rows': 4}),
            'internal_notes': forms.Textarea(attrs={'rows': 3}),
        }


class AssignReviewerForm(forms.Form):
    reviewer = forms.ModelChoiceField(queryset=User.objects.none(), label='Select Peer Reviewer')
    due_date = forms.DateField(required=False, widget=forms.DateInput(attrs={'type': 'date'}), label='Review Due Date')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Not the accounts of interns and applicants. An editor has no reason to see those.
        self.fields['reviewer'].queryset = User.objects.filter(
            is_active=True, portal__in=(PUBLISHING, WORKSPACE)
        ).order_by('full_name', 'email')


SCORE_CHOICES = [
    ('', 'Select a score'),
    (1, '1: Poor'),
    (2, '2: Weak'),
    (3, '3: Adequate'),
    (4, '4: Strong'),
    (5, '5: Excellent'),
]


class PeerReviewSubmissionForm(forms.ModelForm):
    class Meta:
        model = PeerReview
        labels = {
            'score_originality': 'Originality',
            'score_methodology': 'Methodology',
            'score_clarity': 'Clarity of writing',
            'score_significance': 'Significance',
            'comments_to_author': 'Comments to the authors',
            'confidential_comments_to_editor': 'Confidential comments to the editor',
            'coi_confirmed_none': 'I have no competing interests with this manuscript',
            'coi_declaration_text': 'Conflict of interest disclosure',
            'used_reading_help': 'I used the reading help. Every judgement is mine.',
        }
        fields = [
            'recommendation',
            'score_originality',
            'score_methodology',
            'score_clarity',
            'score_significance',
            'comments_to_author',
            'confidential_comments_to_editor',
            'coi_confirmed_none',
            'coi_declaration_text',
            'used_reading_help',
        ]
        help_texts = {'used_reading_help': 'Tick this if you asked Gemini to read the paper. The editor sees it.'}
        widgets = {
            'comments_to_author': forms.Textarea(attrs={'rows': 5}),
            'confidential_comments_to_editor': forms.Textarea(attrs={'rows': 4}),
            'coi_declaration_text': forms.Textarea(attrs={'rows': 2}),
        }

    SCORE_FIELDS = ('score_originality', 'score_methodology', 'score_clarity', 'score_significance')

    def __init__(self, *args, asks_about_reading_help: bool = False, **kwargs):
        super().__init__(*args, **kwargs)
        if not asks_about_reading_help:
            del self.fields['used_reading_help']
        for name in self.SCORE_FIELDS:
            self.fields[name] = forms.TypedChoiceField(
                choices=SCORE_CHOICES, coerce=int, empty_value=None, required=False, label=self.fields[name].label,
            )

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get('coi_confirmed_none') and not (cleaned.get('coi_declaration_text') or '').strip():
            self.add_error('coi_declaration_text', 'Describe the conflict of interest, or confirm you have none.')
        return cleaned


class ResearchIntegrityForm(forms.ModelForm):
    class Meta:
        labels = {'funding_coi_verified': 'Funding and conflicts of interest verified'}
        model = ResearchIntegrityCheck
        fields = [
            'references_inspected',
            'methodology_inspected',
            'ethics_consent_verified',
            'clinical_trial_registry_verified',
            'animal_ethics_verified',
            'image_integrity_verified',
            'data_availability_verified',
            'funding_coi_verified',
            'supplementary_materials_checked',
            'flagged_concerns',
            'editorial_notes',
        ]
        widgets = {
            'flagged_concerns': forms.Textarea(attrs={'rows': 3}),
            'editorial_notes': forms.Textarea(attrs={'rows': 3}),
        }


class AIEditorialReviewForm(forms.ModelForm):
    class Meta:
        model = AIDetectionReport
        fields = ['editorial_classification', 'editorial_review_notes']
        widgets = {'editorial_review_notes': forms.Textarea(attrs={'rows': 3})}


class SimilarityEditorialReviewForm(forms.ModelForm):
    class Meta:
        model = SimilarityReport
        fields = ['editorial_assessment', 'editorial_notes']
        widgets = {'editorial_notes': forms.Textarea(attrs={'rows': 3})}


class ManuscriptAppealForm(forms.ModelForm):
    class Meta:
        model = ManuscriptAppeal
        fields = ['grounds']
        widgets = {'grounds': forms.Textarea(attrs={'rows': 4})}


class IntegrityAllegationCaseForm(forms.ModelForm):
    class Meta:
        model = IntegrityAllegationCase
        fields = ['category', 'summary', 'outcome_notes']
        widgets = {
            'summary': forms.Textarea(attrs={'rows': 3}),
            'outcome_notes': forms.Textarea(attrs={'rows': 3}),
        }


class PublicationProductionForm(forms.ModelForm):
    class Meta:
        model = PublicationRecord
        fields = [
            'brand_template',
            'article_number',
            'volume',
            'issue',
            'page_range',
            'publication_date',
            'notice_type',
            'notice_text',
        ]
        widgets = {
            'publication_date': forms.DateInput(attrs={'type': 'date'}),
            'notice_text': forms.Textarea(attrs={'rows': 3}),
        }

    def __init__(self, *args, journal=None, **kwargs):
        super().__init__(*args, **kwargs)
        if journal is not None:
            self.fields['brand_template'].queryset = PublisherBrandTemplate.objects.filter(journal=journal)


class PublishingFeeInvoiceForm(forms.ModelForm):
    class Meta:
        model = PublishingFeeInvoice
        fields = ['manuscript', 'fee_type', 'amount', 'currency']

    def __init__(self, *args, manuscripts, **kwargs):
        super().__init__(*args, **kwargs)
        # ``manuscripts`` are the papers whose fees this person manages.
        # A sliced queryset cannot validate the chosen value (Django filters it on clean), so every
        # submission used to fail with "Select a valid choice". Limit by state instead of by slicing.
        self.fields['manuscript'].queryset = manuscripts.exclude(
            status__in=[Manuscript.Status.DRAFT, Manuscript.Status.WITHDRAWN]
        ).order_by('-created_at')
