"""
Data subject rights tooling (Kenya Data Protection Act 2019): access/portability exports and erasure.

Design:
- One registry (_sources) lists every place personal data lives, keyed by how to find a person
  (their account and/or their email address). NOT_IN_THE_COPY says why a model that names people is not
  there, and a test fails when a new model is in neither. Erasure has its own plan below.
- Exports are a readable page, JSON and the files that belong to the records, zipped. Staff make one for a
  request (stored privately, audited), and people with an account download their own (accounts.my_data).
  Internal assessments (reviewer/screener notes) are withheld and the README says so. The same holds for other
  people: their names, addresses and links stay out, and an account other than the requester's reads
  ANOTHER_PERSON. Every row goes through _rows(), which sees to that.
- Reviewers and authors of a paper must not learn about each other through an export, so someone who is
  part of the journals does not handle the request of another person who is.
- Erasure never silently destroys records the law or the scholarly record requires us to keep. Every
  record is either DELETED, ANONYMIZED, or RETAINED with the stated legal basis, and the officer sees the
  full plan (dry run) before executing it.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import secrets
import shutil
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from django.contrib.auth import get_user_model
from django.core.files.base import File
from django.db import transaction
from django.db.models.fields.files import FieldFile
from django.db.models import Model, Q
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.text import capfirst, get_valid_filename

WITHHELD_FIELDS = {
    'password',
    'totp_secret',
    'mfa_recovery_hashes',
    'invitation_token',
    'access_token',
    'confirmation_token',
    'private_notes',
    'screener_notes',
    'screener_score',
    'ai_screening_note',
    'private_reviewer_notes',
    'confidential_to_editor',
    'review_notes',
    'internal_notes',
    'legal_note',
    'evaluation_notes',
    'confidential_comments_to_editor',
    'paystack_access_code',
    'paystack_authorization_url',
    # Written by the person, but about others.
    'suggested_reviewers',
    'opposed_reviewers',
    'referees',
    'emergency_contact_name',
    'emergency_contact_phone',
}
ABOUT_OTHERS = {'suggested_reviewers', 'opposed_reviewers', 'referees', 'emergency_contact_name', 'emergency_contact_phone'}
ACTIVITY_WITHHELD = {'metadata'}  # What was changed, often on the record of someone else.
MESSAGE_KINDS = {'publishing_notifications', 'internship_notifications', 'workspace_notifications'}
MESSAGE_TEXTS = {'subject', 'title', 'body'}
WORK_MESSAGE = '(left out: a message about the work or the data of other people)'
LINK = re.compile(r'https?://\S+')


# In words, for the person who asked. Fixed for a kind of record, so it says nothing about a single one.
SECRET_FIELDS = {
    'password', 'totp_secret', 'mfa_recovery_hashes', 'invitation_token', 'access_token', 'confirmation_token',
    'paystack_access_code',
    'paystack_authorization_url',
}
WHY_SECRETS = 'Security secrets such as password hashes, tokens and payment codes are left out, because they protect the account.'
WHY_NOTES = 'Internal notes of staff and reviewers are left out, because they are part of an assessment.'
WHY_OTHERS = 'Names and contact details of other people are left out, because they belong to them.'
WHY_MESSAGES = 'Links are left out, because they can open an account. The text of a message about the work of other people is left out too.'
WHY_ACTIVITY = 'What exactly was changed is left out, because it is often about the record of another person.'
NOTHING_HELD_BACK = 'Nothing is left out.'
THE_PERSON = 'you'
ANOTHER_PERSON = 'another person'


def _jsonable(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (Decimal, UUID)):
        return str(value)
    if isinstance(value, FieldFile):
        return value.name or ''
    return value


def _withheld(model) -> set[str]:
    """
    A model can name more fields that the person must not learn about, for example that an item was a check.

    It says so in ``WHY_WITHHELD``, in words that fit every row. ``SHOWN_IN_EXPORT`` names fields with a common
    withheld name that the person wrote themselves.
    """
    shown = getattr(model, 'SHOWN_IN_EXPORT', frozenset())
    return (WITHHELD_FIELDS - shown) | getattr(model, 'WITHHELD_FROM_EXPORT', frozenset())


def held_back(model, key: str = '') -> str:
    """Which kinds of data an export leaves out for this kind of record, and why."""
    left_out = _withheld(model) & {field.name for field in model._meta.concrete_fields}
    reasons = [
        *([WHY_SECRETS] if left_out & SECRET_FIELDS else []),
        *([WHY_NOTES] if left_out & (WITHHELD_FIELDS - SECRET_FIELDS - ABOUT_OTHERS) else []),
        *([WHY_OTHERS] if left_out & ABOUT_OTHERS else []),
        *([WHY_MESSAGES] if key in MESSAGE_KINDS else []),
        *([WHY_ACTIVITY] if key == 'activity_log' else []),
        *([model.WHY_WITHHELD] if hasattr(model, 'WITHHELD_FROM_EXPORT') else []),
    ]
    return ' '.join(reasons) or NOTHING_HELD_BACK


def serialize_instance(obj: Model, person=None) -> dict:
    data = {}
    withheld = _withheld(type(obj))
    for f in obj._meta.concrete_fields:
        if f.name in withheld:
            continue
        value = getattr(obj, f.attname)
        if value is not None and f.related_model is get_user_model():
            value = THE_PERSON if person is not None and value == person.pk else ANOTHER_PERSON
        data[f.name] = _jsonable(value)
    return data


@dataclass
class Subject:
    email: str
    user: object | None


def find_subject(email: str) -> Subject:
    from accounts.models import User

    email = (email or '').strip().lower()
    return Subject(email=email, user=User.objects.filter(email__iexact=email).first())


def _is_member_of_staff(user) -> bool:
    if user.is_staff or user.is_superuser or user.role_assignments.exists():
        return True
    profile = getattr(user, 'internship_profile', None)
    tasks = ('is_supervisor', 'is_mentor', 'is_recruitment_officer', 'is_coordinator', 'is_director')
    return profile is not None and any(getattr(profile, task) for task in tasks)


def _written_by(subject: Subject) -> Q:
    q = Q(authors__email__iexact=subject.email)
    return q | Q(submitting_author=subject.user) if subject.user else q


def _message_rows(notices, is_own, person) -> list[dict]:
    """Messages as they were sent, without links, and without the text of those that came with a task."""
    rows = []
    for notice in notices:
        row = serialize_instance(notice, person)
        for name in MESSAGE_TEXTS & row.keys():
            row[name] = LINK.sub('(link left out)', row[name]) if is_own(notice) else WORK_MESSAGE
        rows.append(row)
    return rows


def _rows(key: str, records, subject: Subject) -> list[dict]:
    if key == 'publishing_notifications':
        from publishing.models import Manuscript

        own = set(Manuscript.objects.filter(_written_by(subject)).values_list('pk', flat=True))
        return _message_rows(records, lambda notice: notice.manuscript_id is None or notice.manuscript_id in own, subject.user)
    if key in ('internship_notifications', 'workspace_notifications'):
        about_work = subject.user is not None and _is_member_of_staff(subject.user)
        return _message_rows(records, lambda notice: not about_work, subject.user)
    rows = [serialize_instance(record, subject.user) for record in records]
    if key == 'activity_log':
        rows = [{name: value for name, value in row.items() if name not in ACTIVITY_WITHHELD} for row in rows]
    return rows


def _is_part_of_the_journals(subject: Subject) -> bool:
    """Everyone with a paper to write, review or decide, and everyone with a role to handle papers in some journal."""
    from accounts.access import live_grants
    from accounts.role_registry import roles_with
    from publishing.access_rules import HANDLE_PAPER
    from publishing.models import Manuscript

    if subject.user is not None and any(grant.role.slug in roles_with(HANDLE_PAPER) for grant in live_grants(subject.user)):
        return True
    q = _written_by(subject)
    if subject.user is not None:
        for relation in ('peer_reviews__reviewer', 'assigned_editor', 'editorial_decisions__editor'):
            q |= Q(**{relation: subject.user})
    return Manuscript.objects.filter(q).exists()


def needs_another_officer(officer, email: str) -> bool:
    """
    Whether someone else has to handle the data of this person.

    It does not matter if both are part of the same paper. An answer that depends on that would itself tell
    an author who reviews the paper.
    """
    return _is_part_of_the_journals(find_subject(officer.email)) and _is_part_of_the_journals(find_subject(email))


# ---------------------------------------------------------------------------
# Registry of personal data. Each entry: (key, label, queryset builder).
# ---------------------------------------------------------------------------


def _q_user_or_email(subject: Subject, user_field: str, email_field: str | None):
    q = Q(pk__in=[])
    if subject.user is not None and user_field:
        q |= Q(**{user_field: subject.user})
    if email_field:
        q |= Q(**{f'{email_field}__iexact': subject.email})
    return q


def _journal_papers(subject: Subject):
    """Papers the person sent to a journal, or to the research desk before they moved to one."""
    from publishing.models import Manuscript

    return Manuscript.objects.filter(
        _q_user_or_email(subject, 'submitting_author', 'moved_record__submission__corresponding_email')
    )


def _reading_help_consents(subject: Subject):
    """Agreements to reading help, given by the person or for a paper they sent."""
    from publishing.models import ReadingHelpConsent

    return ReadingHelpConsent.objects.filter(
        Q(manuscript__in=_journal_papers(subject)) | _q_user_or_email(subject, 'given_by', None)
    )


def _of(model, field_name: str, subject: Subject):
    """Records that belong to the account of the person."""
    return model.objects.filter(**{field_name: subject.user}) if subject.user else model.objects.none()


def _named_as_author(subject: Subject):
    """Places in the author list of a paper. A co-author often has no account."""
    from publishing.models import ManuscriptAuthor

    return ManuscriptAuthor.objects.filter(email__iexact=subject.email)


def _internship_work() -> list[tuple]:
    """What an intern did, handed in and was told, in the form of ``_sources``."""
    from internships import models as ims

    return [
        (key, label, lambda s, model=model, path=path: _of(model, path, s))
        for key, label, model, path in (
            ('internship_places', 'Internships', ims.InternshipEnrollment, 'intern'),
            ('internship_onboarding', 'Internship starting steps', ims.OnboardingRecord, 'enrollment__intern'),
            ('internship_projects', 'Places in internship projects', ims.ProjectMember, 'enrollment__intern'),
            ('internship_tasks', 'Internship tasks', ims.InternTask, 'assigned_enrollment__intern'),
            ('internship_work', 'Work handed in', ims.WorkSubmission, 'enrollment__intern'),
            ('internship_work_versions', 'Versions of work handed in', ims.SubmissionVersion, 'submission__enrollment__intern'),
            ('internship_work_files', 'Files handed in', ims.SubmissionAttachment, 'version__submission__enrollment__intern'),
            ('internship_reports', 'Weekly reports', ims.WeeklyReport, 'enrollment__intern'),
            ('internship_attendance', 'Attendance', ims.AttendanceRecord, 'enrollment__intern'),
            ('internship_leave', 'Leave asked for', ims.LeaveRequest, 'enrollment__intern'),
            ('internship_learning', 'Learning', ims.LearningCompletion, 'enrollment__intern'),
            ('internship_evaluations', 'Evaluations of the internship', ims.InternEvaluation, 'enrollment__intern'),
            ('internship_sessions', 'Mentoring sessions', ims.MentoringSession, 'enrollment__intern'),
            ('internship_comments', 'Comments in the internship portal', ims.WorkspaceComment, 'author'),
        )
    ]


def _sources():
    from accounts.models import AuditEvent, User, UserRoleAssignment
    from annotation import privacy as annotation
    from chat import privacy as chat
    from chat.models import ReadMark
    from internships.models import (
        ApplicationDocument,
        CertificateBatchItem,
        InternshipApplication,
        InternshipNotification,
        InternshipOffer,
        InternshipProfile,
        InterviewSchedule,
        IssuedCertificate,
    )
    from payments.models import DiscountRedemption
    from publishing.models import (
        AuthorProfile,
        EditorialDecisionRecord,
        ManuscriptAppeal,
        ManuscriptVersion,
        PeerReview,
        PublishingFeeInvoice,
        PublishingNotification,
        ReadingHelpRequest,
        ReviewerCertificate,
        ReviewerCertificateBatchItem,
        SupplementaryFile,
    )
    from reminders.models import ReminderLog
    from research.models import (
        AssistantQueryLog,
        DataAccessRequest,
        ManuscriptSubmission,
        PaymentTransaction,
        PeerReviewAssignment,
        ResearcherApplication,
        ResearcherProfile,
    )
    from security_ops.models import DataSubjectRequest
    from services import privacy as services
    from website.models import Inquiry
    from workspace.models import Applicant, Employee, ExpenseRecord, Notification

    return [
        ('account', 'Account', lambda s: User.objects.filter(email__iexact=s.email)),
        ('roles', 'Roles', lambda s: _of(UserRoleAssignment, 'user', s)),
        ('privacy_requests', 'Requests about personal data', lambda s: DataSubjectRequest.objects.filter(subject_email__iexact=s.email)),
        ('employee', 'Employee record', lambda s: _of(Employee, 'user', s)),
        ('expenses', 'Expenses handed in', lambda s: _of(ExpenseRecord, 'submitted_by', s)),
        ('researcher_profile', 'Researcher profile', lambda s: _of(ResearcherProfile, 'user', s)),
        ('research_data_requests', 'Requests to use research data', lambda s: _of(DataAccessRequest, 'requester', s)),
        ('research_assistant', 'Questions to the research assistant', lambda s: _of(AssistantQueryLog, 'user', s)),
        ('research_reviews', 'Reviews for the research desk', lambda s: _of(PeerReviewAssignment, 'reviewer', s)),
        ('author_profile', 'Author profile', lambda s: AuthorProfile.objects.filter(user=s.user) if s.user else AuthorProfile.objects.none()),
        ('internship_profile', 'Internship profile', lambda s: InternshipProfile.objects.filter(user=s.user) if s.user else InternshipProfile.objects.none()),
        ('inquiries', 'Website inquiries', lambda s: Inquiry.objects.filter(email__iexact=s.email)),
        ('job_applications', 'Job applications', lambda s: Applicant.objects.filter(email__iexact=s.email)),
        ('researcher_applications', 'Researcher / fellowship applications', lambda s: ResearcherApplication.objects.filter(email__iexact=s.email)),
        (
            'research_submissions',
            'Research institute submissions',
            lambda s: ManuscriptSubmission.objects.filter(_q_user_or_email(s, 'corresponding_author', 'corresponding_email')),
        ),
        ('research_payments', 'Research fee payments', lambda s: PaymentTransaction.objects.filter(_q_user_or_email(s, 'payer_user', 'payer_email'))),
        ('discounts', 'Discount codes used', lambda s: DiscountRedemption.objects.filter(_q_user_or_email(s, 'payer_user', 'payer_email'))),
        ('manuscripts', 'Journal manuscripts', _journal_papers),
        ('manuscript_versions', 'Versions of journal manuscripts', lambda s: ManuscriptVersion.objects.filter(manuscript__in=_journal_papers(s))),
        ('manuscript_files', 'Files sent with journal manuscripts', lambda s: SupplementaryFile.objects.filter(manuscript__in=_journal_papers(s))),
        ('manuscript_decisions', 'Decisions on journal manuscripts', lambda s: EditorialDecisionRecord.objects.filter(manuscript__in=_journal_papers(s))),
        ('manuscript_appeals', 'Appeals', lambda s: _of(ManuscriptAppeal, 'submitted_by', s)),
        ('named_as_author', 'Named as an author of a paper', _named_as_author),
        ('reviews', 'Reviews of papers', lambda s: _of(PeerReview, 'reviewer', s)),
        ('reading_help_consents', 'Agreement to reading help for reviewers', _reading_help_consents),
        ('reading_help_requests', 'Reading help asked for as a reviewer', lambda s: _of(ReadingHelpRequest, 'review__reviewer', s)),
        (
            'publishing_invoices',
            'Publishing invoices',
            lambda s: PublishingFeeInvoice.objects.filter(manuscript__submitting_author=s.user) if s.user else PublishingFeeInvoice.objects.none(),
        ),
        (
            'internship_applications',
            'Internship applications',
            lambda s: InternshipApplication.objects.filter(_q_user_or_email(s, 'applicant', 'email')),
        ),
        (
            'internship_documents',
            'Internship application documents',
            lambda s: ApplicationDocument.objects.filter(
                application__in=InternshipApplication.objects.filter(_q_user_or_email(s, 'applicant', 'email'))
            ),
        ),
        ('internship_interviews', 'Internship interviews', lambda s: InterviewSchedule.objects.filter(_q_user_or_email(s, 'application__applicant', 'application__email'))),
        ('internship_offers', 'Internship offers', lambda s: InternshipOffer.objects.filter(_q_user_or_email(s, 'application__applicant', 'application__email'))),
        *_internship_work(),
        ('internship_certificates', 'Internship certificates', lambda s: _of(IssuedCertificate, 'enrollment__intern', s)),
        (
            'internship_certificate_lists', 'Places on lists for internship certificates',
            lambda s: _of(CertificateBatchItem, 'enrollment__intern', s),
        ),
        ('reviewer_certificates', 'Certificates as a reviewer', lambda s: _of(ReviewerCertificate, 'reviewer', s)),
        (
            'reviewer_certificate_lists', 'Places on lists for reviewer certificates',
            lambda s: _of(ReviewerCertificateBatchItem, 'reviewer', s),
        ),
        ('service_requests', 'Requests for services', lambda s: services.requests_of(s.email, s.user)),
        ('service_messages', 'Messages in client projects', lambda s: services.messages_of(s.user)),
        ('chat_messages', 'Messages in the portals', lambda s: chat.messages_of(s.user)),
        ('chat_read_marks', 'Conversations opened', lambda s: _of(ReadMark, 'person', s)),
        ('annotation_places', 'Work as an annotator', lambda s: annotation.places_of(s.user)),
        ('annotation_labels', 'Labels made in annotation projects', lambda s: annotation.labels_of(s.user)),
        ('annotation_clinicians', 'Confirmations of clinicians', lambda s: annotation.clinicians_of(s.user)),
        ('publishing_notifications', 'Publishing notifications', lambda s: PublishingNotification.objects.filter(recipient=s.user) if s.user else PublishingNotification.objects.none()),
        ('internship_notifications', 'Internship notifications', lambda s: InternshipNotification.objects.filter(recipient=s.user) if s.user else InternshipNotification.objects.none()),
        ('workspace_notifications', 'Workspace notifications', lambda s: Notification.objects.filter(recipient=s.user) if s.user else Notification.objects.none()),
        ('reminders', 'Reminder emails sent', lambda s: ReminderLog.objects.filter(recipient_email__iexact=s.email)),
        ('activity_log', 'Account activity log', lambda s: AuditEvent.objects.filter(actor=s.user).order_by('-created_at')[:1000] if s.user else AuditEvent.objects.none()),
    ]


# Models that name people and are not in _sources(), by reason. A test keeps both lists complete.
NOT_IN_THE_COPY = {
    'Organization work: the record only names who did, checked or owns something. Their acts are in the activity log.': {
        'divisions.Division', 'website.NewsArticle', 'website.SitePage', 'workspace.Department', 'workspace.Project',
        'workspace.ProjectMember', 'workspace.Task', 'workspace.TaskComment', 'workspace.DocumentVersion',
        'workspace.Announcement', 'workspace.Meeting', 'workspace.Decision', 'workspace.ActionItem',
        'research.ResearchStudy', 'research.Dataset', 'research.ExperimentRun', 'research.ModelVersion',
        'research.EvaluationReport', 'research.PartnerStudyAccess', 'research.PartnerReviewNote', 'research.Biosample',
        'research.LabNotebookEntry', 'research.DatasetFile', 'research.WorkflowRun', 'research.AnalysisSession',
        'research.KnowledgeArticle', 'research.LiteratureReference', 'research.ResearchGrant', 'research.EditorialDecision',
        'publishing.JournalAuthorTemplate', 'publishing.VerificationReport', 'publishing.AIDetectionReport',
        'publishing.SimilarityReport', 'publishing.ResearchIntegrityCheck', 'publishing.PublicationRecord',
        'publishing.MovedSubmission', 'publishing.PublicationVersionHistory', 'publishing.ManuscriptStateTransition',
        'internships.InternshipOpportunity', 'internships.InternProject', 'internships.ProjectMilestone',
        'internships.LearningResource', 'deployments.DeploymentApiKey', 'deployments.ModelLicenseCertificate',
        'security_ops.BackupSnapshot', 'security_ops.RecoveryDrillLog', 'security_ops.VulnerabilityScan',
        'security_ops.VulnerabilityFinding', 'security_ops.IPBlockRule', 'payments.FeeRule', 'payments.PaymentIssue',
        'payments.DiscountCode', 'ai_cloud.ModelRelease', 'ai_cloud.GateDecision', 'ai_cloud.ReleaseContract',
        'annotation.AnnotationProject', 'annotation.LabelGuide', 'annotation.Result', 'annotation.Batch', 'annotation.Item',
        'workspace.Document', 'internships.CertificateBatch', 'publishing.ReviewerCertificateBatch',
    },
    'Part of the contract with a client organization, which answers for its own contacts.': {
        'deployments.ClientDeployment', 'deployments.DeploymentInvoice', 'services.Quote', 'services.Engagement',
        'services.Deliverable', 'services.DataAgreement', 'services.ProjectFile', 'services.ServiceInvoice',
    },
    'An internal assessment. The outcome is in the copy with the application.': {'internships.ApplicationReview'},
    'An open or closed investigation. The privacy team answers questions about it.': {
        'publishing.IntegrityAllegationCase', 'security_ops.SecurityIncident',
    },
    'A sign-in secret.': {'authtoken.Token', 'authtoken.TokenProxy'},
    'Holds addresses of the organization or a yes or no, no person.': {'website.SiteSettings', 'publishing.TemplateFormattingRule'},
}


def _records(subject: Subject):
    """(key, label, model, records) for every place that holds something about the person."""
    for key, label, builder in _sources():
        records = builder(subject)
        if rows := list(records):
            yield key, label, records.model, rows


def _summary(subject: Subject, found) -> dict:
    return {
        'subject_email': subject.email,
        'has_account': subject.user is not None,
        'generated_at': timezone.now().isoformat(),
        'sections': {
            key: {'label': label, 'held_back': held_back(model, key), 'records': _rows(key, rows, subject)}
            for key, label, model, rows in found
        },
    }


def collect_personal_data(email: str) -> dict:
    subject = find_subject(email)
    return _summary(subject, _records(subject))


EXPORT_README = """Personal data export
====================

This archive contains the personal data Multition Health Tech holds about the requester, prepared in
response to a data subject access request under the Kenya Data Protection Act, 2019.

- your_data.html     : every record in words. Open it with any browser.
- personal_data.json : the same records for a computer, grouped by where they are stored.
- files/             : the files that belong to the records (for example CVs, papers and certificates).

Staff, editors and reviewers who handled a record are not named: they read "another person".
Withheld: internal assessment notes written by staff or reviewers (screening scores, reviewer notes,
internal triage notes), security secrets (password hashes, MFA secrets), links and payment-provider session codes.
Names and contact details of other people (for example referees, suggested reviewers and emergency contacts),
and the text of messages about the work of other people.
Each group of records in personal_data.json says under "held_back" what is left out there and why.
Contact the Data Protection Officer if you have questions about this export.
"""


def _files(rows: list[Model]):
    """(name in the archive, stored file) for the files of these records."""
    for obj in rows:
        withheld = _withheld(type(obj))
        for column in obj._meta.concrete_fields:
            stored = getattr(obj, column.attname)
            if isinstance(stored, FieldFile) and stored and column.name not in withheld:
                given = getattr(obj, 'original_filename', '') or stored.name
                name = given.replace('\\', '/').rsplit('/', 1)[-1].lstrip('.') or 'file'
                yield f'{obj.pk}_{column.name}_{get_valid_filename(name)[-100:]}', stored


def _for_reading(data: dict, found) -> list[dict]:
    """The same records with the names of the fields in words."""
    return [
        {
            'label': label,
            'held_back': data['sections'][key]['held_back'],
            'records': [
                [
                    (capfirst(model._meta.get_field(name).verbose_name), value)
                    for name, value in row.items() if value not in ('', None, [], {})
                ]
                for row in data['sections'][key]['records']
            ],
        }
        for key, label, model, _ in found
    ]


def write_export(email: str, target) -> dict:
    """Write the zip into the open file ``target`` and return what is in it. Files are never read whole."""
    subject = find_subject(email)
    found = list(_records(subject))
    data = _summary(subject, found)
    missing = []
    with zipfile.ZipFile(target, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for key, _, _, rows in found:
            for name, stored in _files(rows):
                try:
                    source = stored.storage.open(stored.name, 'rb')
                except OSError:
                    missing.append(f'{key}/{name}')
                    continue
                # Papers and pictures are compressed already.
                entry = zipfile.ZipInfo(f'files/{key}/{name}', date_time=timezone.localtime().timetuple()[:6])
                with source, zf.open(entry, 'w', force_zip64=True) as place:
                    shutil.copyfileobj(source, place)
        data['files_not_found'] = missing
        zf.writestr('README.txt', EXPORT_README)
        zf.writestr('personal_data.json', json.dumps(data, indent=2, ensure_ascii=False, default=str))
        zf.writestr('your_data.html', render_to_string('security_ops/your_data.html', {
            'email': subject.email, 'made_at': timezone.now(), 'sections': _for_reading(data, found), 'missing': missing,
        }))
    return data


def build_export_archive(email: str) -> tuple[bytes, dict]:
    buf = io.BytesIO()
    data = write_export(email, buf)
    return buf.getvalue(), data


# ---------------------------------------------------------------------------
# Erasure
# ---------------------------------------------------------------------------

LEGAL_BASIS = {
    'financial': 'Financial record kept 7 years after the financial year (Tax Procedures Act, 2015).',
    'scholarly': 'Published or editorially decided research is kept as part of the scholarly record.',
    'security': 'Security audit trail kept for accountability (DPA 2019 s.41, CMCA 2018).',
    'contract': 'Part of the contract with a client organization, kept without the name of the person who asked.',
    'employment': 'Accepted internship / hire record kept for certification and employment obligations.',
}


@dataclass
class ErasurePlan:
    email: str
    blocked_reason: str = ''
    delete: dict = field(default_factory=dict)  # label -> count
    anonymize: dict = field(default_factory=dict)
    retain: dict = field(default_factory=dict)  # label -> (count, basis)
    executed: bool = False
    only_account: bool = False  # Kept with the request. A restore of a backup needs to know it.

    def as_dict(self) -> dict:
        return {
            'email': self.email,
            'blocked_reason': self.blocked_reason,
            'delete': self.delete,
            'anonymize': self.anonymize,
            'retain': {k: {'count': v[0], 'basis': v[1]} for k, v in self.retain.items()},
            'executed': self.executed,
            'only_account': self.only_account,
        }


def _count(qs) -> int:
    return qs.count()


def plan_or_execute_erasure(email: str, *, execute: bool = False, only_account: bool = False) -> ErasurePlan:
    """
    ``only_account`` finds records through the account alone, not through its email address. It is for a person who
    did not confirm the address: records under it may belong to somebody else, so they are neither named nor changed.
    """
    from accounts.models import AuditEvent
    from accounts.role_services import end_all_grants
    from annotation import privacy as annotation
    from chat import privacy as chat
    from internships.models import (
        ApplicationDocument,
        InternshipApplication,
        InternshipNotification,
        InternshipProfile,
        IssuedCertificate,
    )
    from payments.models import DiscountRedemption
    from publishing.models import (
        AuthorProfile,
        PeerReview,
        PublishingFeeInvoice,
        PublishingNotification,
        ReadingHelp,
        ReadingHelpRequest,
        ReviewerCertificate,
    )
    from reminders.models import ReminderLog
    from research.models import (
        AssistantQueryLog,
        DataAccessRequest,
        ManuscriptSubmission,
        PaymentTransaction,
        PeerReviewAssignment,
        ResearcherApplication,
        ResearcherProfile,
    )
    from services import privacy as services
    from website.models import Inquiry
    from workspace.models import Applicant, Notification

    subject = find_subject(email)
    plan = ErasurePlan(email=subject.email, only_account=only_account)
    user = subject.user
    if only_account:
        subject = Subject(email=f'unconfirmed-{secrets.token_hex(16)}@erased.invalid', user=user)  # Finds no record.

    if user is not None and (user.is_staff or user.is_superuser or user.active_roles.exists()):
        plan.blocked_reason = (
            'This person is a staff member or holds workspace roles. Off-board them first (remove roles and '
            'staff access); staff records follow the employment retention schedule, not self-service erasure.'
        )
        return plan

    q_app = _q_user_or_email(subject, 'applicant', 'email')
    apps_all = InternshipApplication.objects.filter(q_app)
    apps_accepted = apps_all.filter(status=InternshipApplication.Status.ACCEPTED)
    apps_other = apps_all.exclude(status=InternshipApplication.Status.ACCEPTED)

    inquiries = Inquiry.objects.filter(email__iexact=subject.email)
    job_apps = Applicant.objects.filter(email__iexact=subject.email).exclude(stage=Applicant.Stage.HIRED)
    job_hired = Applicant.objects.filter(email__iexact=subject.email, stage=Applicant.Stage.HIRED)
    researcher_apps = ResearcherApplication.objects.filter(email__iexact=subject.email).exclude(
        stage=ResearcherApplication.Stage.ACCEPTED
    )
    docs = ApplicationDocument.objects.filter(application__in=apps_other)
    reminders = ReminderLog.objects.filter(recipient_email__iexact=subject.email)
    reading_help_consents = _reading_help_consents(subject)
    reading_help_requests = _of(ReadingHelpRequest, 'review__reviewer', subject)
    service_requests = services.requests_of(subject.email, user)
    reviewer_certificates = _of(ReviewerCertificate, 'reviewer', subject).exclude(reviewer_name='')
    named_as_author = _named_as_author(subject)
    # Readers never saw these addresses. An address that is printed with a paper stays with it.
    hidden_addresses = named_as_author.filter(is_corresponding=False, publish_email=False)
    researcher_profiles = _of(ResearcherProfile, 'user', subject)
    assistant_questions = _of(AssistantQueryLog, 'user', subject)
    discounts = DiscountRedemption.objects.filter(_q_user_or_email(subject, 'payer_user', 'payer_email'))
    notif_qs = []
    if user is not None:
        notif_qs = [
            PublishingNotification.objects.filter(recipient=user),
            InternshipNotification.objects.filter(recipient=user),
            Notification.objects.filter(recipient=user),
        ]

    plan.delete = {
        'Website inquiries': _count(inquiries),
        'Job applications (not hired)': _count(job_apps),
        'Researcher applications (not accepted)': _count(researcher_apps),
        'Internship application documents (not accepted)': _count(docs),
        'Requests for services (no client space)': _count(services.never_opened(service_requests)),
        # Counts agreements only, so that an author does not learn whether a reviewer used it.
        'Agreements to reading help, with any answer': _count(reading_help_consents),
        'Reading help asked for as a reviewer': _count(reading_help_requests),
        'Questions to the research assistant': _count(assistant_questions),
        'Notifications': sum(_count(q) for q in notif_qs),
        'Reminder log entries': _count(reminders),
        'Messages in the portals (the words; an empty place stays)': _count(chat.written_by(user)),
    }
    plan.anonymize = {
        'Account (email, name, profile picture, login disabled)': 1 if user is not None else 0,
        'Author / internship profiles': (
            (AuthorProfile.objects.filter(user=user).count() + InternshipProfile.objects.filter(user=user).count()) if user else 0
        ),
        'Researcher profile': _count(researcher_profiles),
        'Email address as a co-author (the name stays with the paper)': _count(hidden_addresses),
        'Internship applications (not accepted)': _count(apps_other),
        'Certificates as a reviewer (the name goes, the number stays valid)': _count(reviewer_certificates),
        'Requests for services of a client organization': _count(service_requests.filter(organization__isnull=False)),
    }
    research_subs = ManuscriptSubmission.objects.filter(_q_user_or_email(subject, 'corresponding_author', 'corresponding_email'))
    plan.retain = {
        'Payments and invoices': (
            PaymentTransaction.objects.filter(_q_user_or_email(subject, 'payer_user', 'payer_email')).count()
            + (PublishingFeeInvoice.objects.filter(manuscript__submitting_author=user).count() if user else 0)
            + _count(discounts),
            LEGAL_BASIS['financial'],
        ),
        'Manuscripts and research submissions': (
            _journal_papers(subject).count() + research_subs.count(),
            LEGAL_BASIS['scholarly'],
        ),
        'Name and author details on papers': (_count(named_as_author), LEGAL_BASIS['scholarly']),
        'Reviews of papers': (
            _count(_of(PeerReview, 'reviewer', subject)) + _count(_of(PeerReviewAssignment, 'reviewer', subject)),
            LEGAL_BASIS['scholarly'],
        ),
        'Requests to use research data': (_count(_of(DataAccessRequest, 'requester', subject)), LEGAL_BASIS['security']),
        'Accepted internships and hires': (_count(apps_accepted) + _count(job_hired), LEGAL_BASIS['employment']),
        'Internship work, reports, attendance and evaluations': (
            sum(_count(records(subject)) for _, _, records in _internship_work()), LEGAL_BASIS['employment'],
        ),
        'Internship certificates': (
            _count(_of(IssuedCertificate, 'enrollment__intern', subject)), LEGAL_BASIS['employment'],
        ),
        'Messages in client projects': (_count(services.messages_of(user)), LEGAL_BASIS['contract']),
        'Labels made in annotation projects': (_count(annotation.labels_of(user)), LEGAL_BASIS['contract']),
        'Confirmations of clinicians': (_count(annotation.clinicians_of(user)), LEGAL_BASIS['contract']),
        'Security audit events': (AuditEvent.objects.filter(actor=user).count() if user else 0, LEGAL_BASIS['security']),
    }
    plan.delete = {k: v for k, v in plan.delete.items() if v}
    plan.anonymize = {k: v for k, v in plan.anonymize.items() if v}
    plan.retain = {k: v for k, v in plan.retain.items() if v[0]}

    if not execute:
        return plan

    tombstone = f'erased-{secrets.token_hex(6)}@erased.invalid'
    with transaction.atomic():
        if user is not None:
            end_all_grants(user, note='The account was erased.')
        for doc in docs:
            if doc.file:
                doc.file.delete(save=False)
        docs.delete()
        inquiries.delete()
        job_apps.delete()
        researcher_apps.delete()
        reminders.delete()
        assistant_questions.delete()
        for place in hidden_addresses:
            place.email, place.confirmation_token = tombstone, uuid4()
            place.save(update_fields=['email', 'confirmation_token'])
        researcher_profiles.update(orcid='', affiliation='', expertise_tags='', bio='', conflict_of_interest='')
        ReadingHelp.objects.filter(
            manuscript_version__manuscript__in=reading_help_consents.values('manuscript')
        ).delete()
        reading_help_consents.delete()
        reading_help_requests.delete()
        services.delete_never_opened(service_requests)
        services.anonymize(services.requests_of(subject.email, user), tombstone)
        annotation.clear_notes(user)
        reviewer_certificates.update(reviewer_name='')
        chat.erase(user)
        for q in notif_qs:
            q.delete()

        apps_other.update(
            full_legal_name='Erased applicant',
            email=tombstone,
            phone='',
            country='',
            location='',
            educational_background='',
            institution='',
            course_specialization='',
            academic_level='',
            relevant_experience='',
            technical_skills='',
            professional_interests='',
            motivation_statement='',
            availability='',
            portfolio_url='',
            github_url='',
        )
        # Financial rows keep the money trail but drop the contact address.
        PaymentTransaction.objects.filter(_q_user_or_email(subject, 'payer_user', 'payer_email')).update(
            payer_email=tombstone
        )
        discounts.update(payer_email=tombstone)

        if user is not None:
            AuthorProfile.objects.filter(user=user).update(
                affiliation='',
                department='',
                city='',
                country='',
                orcid='',
                biography='',
                reviewer_expertise='',
                named_on_certificates=False,
                public_profile_enabled=False,
                public_slug=None,
            )
            InternshipProfile.objects.filter(user=user).update(
                phone='',
                country='',
                location='',
                institution='',
                course_specialization='',
                academic_level='',
                graduation_status='',
                skills_csv='',
                professional_interests='',
                portfolio_url='',
                github_url='',
                linkedin_url='',
                emergency_contact_name='',
                emergency_contact_phone='',
                bio='',
                public_profile_enabled=False,
                public_slug=None,
            )
            if user.profile_photo:
                user.profile_photo.delete(save=False)
            user.email = tombstone
            user.full_name = 'Erased user'
            user.is_active = False
            user.mfa_enabled = False
            user.totp_secret = ''
            user.mfa_recovery_hashes = []
            user.invitation_token = ''
            user.set_unusable_password()
            user.save()
    plan.executed = True
    return plan


def store_export(dsr) -> dict:
    """Make the copy for a request and keep it with the request."""
    with tempfile.TemporaryFile() as archive:
        data = write_export(dsr.subject_email, archive)
        archive.seek(0)
        dsr.export_sha256 = hashlib.file_digest(archive, 'sha256').hexdigest()
        archive.seek(0)
        dsr.export_file.save(f'{dsr.reference}.zip', File(archive), save=False)
    dsr.export_generated_at = timezone.now()
    dsr.save(update_fields=['export_file', 'export_sha256', 'export_generated_at', 'updated_at'])
    return data
