"""
Data subject rights tooling (Kenya Data Protection Act 2019): access/portability exports and erasure.

Design:
- One registry (SOURCES) lists every place personal data lives, keyed by how to find a person
  (their account and/or their email address). Export and erasure both read from it, so a new data
  store only needs registering once.
- Exports are JSON + the person's own uploaded files, zipped, stored privately and downloadable only
  through an audited staff view. Internal assessments (reviewer/screener notes) are withheld and the
  README says so.
- Erasure never silently destroys records the law or the scholarly record requires us to keep. Every
  record is either DELETED, ANONYMIZED, or RETAINED with the stated legal basis, and the officer sees the
  full plan (dry run) before executing it.
"""

from __future__ import annotations

import hashlib
import io
import json
import secrets
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models.fields.files import FieldFile
from django.db.models import Model, Q
from django.utils import timezone

WITHHELD_FIELDS = {
    'password',
    'totp_secret',
    'mfa_recovery_hashes',
    'invitation_token',
    'access_token',
    'private_notes',
    'screener_notes',
    'internal_notes',
    'legal_note',
    'evaluation_notes',
    'confidential_comments_to_editor',
    'paystack_access_code',
    'paystack_authorization_url',
}


# In words, for the person who asked. Fixed for a kind of record, so it says nothing about a single one.
SECRET_FIELDS = {
    'password', 'totp_secret', 'mfa_recovery_hashes', 'invitation_token', 'access_token', 'paystack_access_code',
    'paystack_authorization_url',
}
WHY_SECRETS = 'Security secrets such as password hashes, tokens and payment codes are left out, because they protect the account.'
WHY_NOTES = 'Internal notes of staff and reviewers are left out, because they are part of an assessment.'
NOTHING_HELD_BACK = 'Nothing is left out.'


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

    It says so in ``WHY_WITHHELD``, in words that fit every row.
    """
    return WITHHELD_FIELDS | getattr(model, 'WITHHELD_FROM_EXPORT', frozenset())


def held_back(model) -> str:
    """Which kinds of data an export leaves out for this kind of record, and why."""
    left_out = _withheld(model) & {field.name for field in model._meta.concrete_fields}
    reasons = [
        *([WHY_SECRETS] if left_out & SECRET_FIELDS else []),
        *([WHY_NOTES] if left_out & (WITHHELD_FIELDS - SECRET_FIELDS) else []),
        *([model.WHY_WITHHELD] if hasattr(model, 'WITHHELD_FROM_EXPORT') else []),
    ]
    return ' '.join(reasons) or NOTHING_HELD_BACK


def serialize_instance(obj: Model) -> dict:
    data = {}
    withheld = _withheld(type(obj))
    for f in obj._meta.concrete_fields:
        if f.name in withheld:
            continue
        value = getattr(obj, f.attname)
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


def _sources():
    from accounts.models import AuditEvent, User
    from annotation import privacy as annotation
    from chat import privacy as chat
    from internships.models import (
        ApplicationDocument,
        CertificateBatchItem,
        InternshipApplication,
        InternshipNotification,
        InternshipProfile,
        IssuedCertificate,
    )
    from publishing.models import (
        AuthorProfile,
        PublishingFeeInvoice,
        PublishingNotification,
        ReadingHelpRequest,
        ReviewerCertificate,
        ReviewerCertificateBatchItem,
    )
    from reminders.models import ReminderLog
    from research.models import ManuscriptSubmission, PaymentTransaction, ResearcherApplication
    from services import privacy as services
    from website.models import Inquiry
    from workspace.models import Applicant, Notification

    return [
        ('account', 'Account', lambda s: User.objects.filter(email__iexact=s.email)),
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
        ('manuscripts', 'Journal manuscripts', _journal_papers),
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
        ('annotation_places', 'Work as an annotator', lambda s: annotation.places_of(s.user)),
        ('annotation_labels', 'Labels made in annotation projects', lambda s: annotation.labels_of(s.user)),
        ('annotation_clinicians', 'Confirmations of clinicians', lambda s: annotation.clinicians_of(s.user)),
        ('publishing_notifications', 'Publishing notifications', lambda s: PublishingNotification.objects.filter(recipient=s.user) if s.user else PublishingNotification.objects.none()),
        ('internship_notifications', 'Internship notifications', lambda s: InternshipNotification.objects.filter(recipient=s.user) if s.user else InternshipNotification.objects.none()),
        ('workspace_notifications', 'Workspace notifications', lambda s: Notification.objects.filter(recipient=s.user) if s.user else Notification.objects.none()),
        ('reminders', 'Reminder emails sent', lambda s: ReminderLog.objects.filter(recipient_email__iexact=s.email)),
        ('activity_log', 'Account activity log', lambda s: AuditEvent.objects.filter(actor=s.user).order_by('-created_at')[:1000] if s.user else AuditEvent.objects.none()),
    ]


def collect_personal_data(email: str) -> dict:
    subject = find_subject(email)
    sections = {}
    for key, label, builder in _sources():
        records = builder(subject)
        rows = [serialize_instance(obj) for obj in records]
        if rows:
            sections[key] = {'label': label, 'held_back': held_back(records.model), 'records': rows}
    return {
        'subject_email': subject.email,
        'has_account': subject.user is not None,
        'generated_at': timezone.now().isoformat(),
        'sections': sections,
    }


EXPORT_README = """Personal data export
====================

This archive contains the personal data Multition Health Tech holds about the requester, prepared in
response to a data subject access request under the Kenya Data Protection Act, 2019.

- personal_data.json : every record, grouped by where it is stored.
- files/             : documents the requester uploaded (for example CVs and application documents).

Withheld: internal assessment notes written by staff or reviewers (screening scores, reviewer notes,
internal triage notes), security secrets (password hashes, MFA secrets) and payment-provider session codes.
Each group of records in personal_data.json says under "held_back" what is left out there and why.
Contact the Data Protection Officer if you have questions about this export.
"""


def build_export_archive(email: str) -> tuple[bytes, dict]:
    """Return (zip bytes, data dict). Includes the person's own uploaded application documents."""
    from internships.models import ApplicationDocument, InternshipApplication

    data = collect_personal_data(email)
    subject = find_subject(email)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('README.txt', EXPORT_README)
        zf.writestr('personal_data.json', json.dumps(data, indent=2, ensure_ascii=False, default=str))
        docs = ApplicationDocument.objects.filter(
            application__in=InternshipApplication.objects.filter(_q_user_or_email(subject, 'applicant', 'email'))
        )
        for doc in docs:
            if not doc.file:
                continue
            try:
                with doc.file.open('rb') as fh:
                    zf.writestr(f'files/{doc.pk}_{(doc.original_filename or doc.file.name).split("/")[-1]}', fh.read())
            except (FileNotFoundError, OSError):
                continue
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

    def as_dict(self) -> dict:
        return {
            'email': self.email,
            'blocked_reason': self.blocked_reason,
            'delete': self.delete,
            'anonymize': self.anonymize,
            'retain': {k: {'count': v[0], 'basis': v[1]} for k, v in self.retain.items()},
            'executed': self.executed,
        }


def _count(qs) -> int:
    return qs.count()


def plan_or_execute_erasure(email: str, *, execute: bool = False) -> ErasurePlan:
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
    from publishing.models import (
        AuthorProfile,
        PublishingFeeInvoice,
        PublishingNotification,
        ReadingHelp,
        ReadingHelpRequest,
        ReviewerCertificate,
    )
    from reminders.models import ReminderLog
    from research.models import ManuscriptSubmission, PaymentTransaction, ResearcherApplication
    from services import privacy as services
    from website.models import Inquiry
    from workspace.models import Applicant, Notification

    subject = find_subject(email)
    plan = ErasurePlan(email=subject.email)
    user = subject.user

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
        'Notifications': sum(_count(q) for q in notif_qs),
        'Reminder log entries': _count(reminders),
        'Messages in the portals (the words; an empty place stays)': _count(chat.written_by(user)),
    }
    plan.anonymize = {
        'Account (email, name, profile picture, login disabled)': 1 if user is not None else 0,
        'Author / internship profiles': (
            (AuthorProfile.objects.filter(user=user).count() + InternshipProfile.objects.filter(user=user).count()) if user else 0
        ),
        'Internship applications (not accepted)': _count(apps_other),
        'Certificates as a reviewer (the name goes, the number stays valid)': _count(reviewer_certificates),
        'Requests for services of a client organization': _count(service_requests.filter(organization__isnull=False)),
    }
    research_subs = ManuscriptSubmission.objects.filter(_q_user_or_email(subject, 'corresponding_author', 'corresponding_email'))
    plan.retain = {
        'Payments and invoices': (
            PaymentTransaction.objects.filter(_q_user_or_email(subject, 'payer_user', 'payer_email')).count()
            + (PublishingFeeInvoice.objects.filter(manuscript__submitting_author=user).count() if user else 0),
            LEGAL_BASIS['financial'],
        ),
        'Manuscripts and research submissions': (
            _journal_papers(subject).count() + research_subs.count(),
            LEGAL_BASIS['scholarly'],
        ),
        'Accepted internships and hires': (_count(apps_accepted) + _count(job_hired), LEGAL_BASIS['employment']),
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
        PaymentTransaction.objects.filter(payer_email__iexact=subject.email).update(payer_email=tombstone)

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


def store_export(dsr, archive_bytes: bytes) -> None:
    digest = hashlib.sha256(archive_bytes).hexdigest()
    dsr.export_file.save(f'{dsr.reference}.zip', ContentFile(archive_bytes), save=False)
    dsr.export_sha256 = digest
    dsr.export_generated_at = timezone.now()
    dsr.save(update_fields=['export_file', 'export_sha256', 'export_generated_at', 'updated_at'])
