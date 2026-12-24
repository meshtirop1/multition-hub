"""
Automated enforcement of the retention schedule published in the Privacy Policy (DPA 2019 s.39).

Each rule deletes or anonymizes personal data once its retention period ends. Periods come from
settings so they can follow the published policy exactly:

- Website inquiries ............. RETENTION_INQUIRY_MONTHS (policy: up to 24 months)
- Job applicants (not hired) .... their own ``retention_until`` date, else RETENTION_APPLICATION_MONTHS
- Researcher applications ....... RETENTION_APPLICATION_MONTHS after a rejection (policy: 12 months)
- Internship applications ....... RETENTION_APPLICATION_MONTHS after rejection/withdrawal: documents
                                  deleted and personal fields anonymized; fee/payment fields kept
                                  (financial records follow the 7-year schedule)
- Data subject export archives .. DSR_EXPORT_TTL_DAYS after generation
- Messages in the portals ....... CHAT_RETENTION_DAYS after they were written
- Reading help for reviewers .... PUBLISHING_READING_HELP_DAYS_KEPT, or earlier when the paper is decided
- Kept model inputs ............. the client's own ``input_retention_until`` date (none are kept by default)

Payments, published research and audit logs are never touched here; they have their own legal bases.
Run with dry_run=True (or ``manage.py apply_retention --dry-run``) to preview.
"""

from __future__ import annotations

import logging
from contextlib import nullcontext
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

logger = logging.getLogger(__name__)


class RetentionRunFailed(RuntimeError):
    """Raised by callers (such as scheduled tasks) when one or more apps failed retention cleanup."""

    def __init__(self, summary: dict):
        self.summary = summary
        failed = ', '.join(sorted((summary.get('errors') or {}).keys()))
        super().__init__(f'Retention cleanup failed for: {failed}.')


def _months_ago(months: int):
    return timezone.now() - timedelta(days=round(months * 30.44))


def _clean_internships(*, dry_run: bool, app_cutoff) -> dict[str, int]:
    from internships.models import ApplicationDocument, InternshipApplication

    closed_internship_apps = InternshipApplication.objects.filter(
        status__in=[InternshipApplication.Status.REJECTED, InternshipApplication.Status.WITHDRAWN],
        updated_at__lt=app_cutoff,
    ).exclude(full_legal_name='Retention-expired applicant')
    if dry_run:
        internship_docs = ApplicationDocument.objects.filter(application__in=closed_internship_apps)
        return {
            'internship_applications_anonymized': closed_internship_apps.count(),
            'internship_documents_deleted': internship_docs.count(),
        }

    app_pks = list(closed_internship_apps.values_list('pk', flat=True))
    if not app_pks:
        return {
            'internship_applications_anonymized': 0,
            'internship_documents_deleted': 0,
        }

    docs = list(ApplicationDocument.objects.filter(application_id__in=app_pks))
    doc_count = len(docs)
    if doc_count:
        ApplicationDocument.objects.filter(pk__in=[doc.pk for doc in docs]).delete()

    app_count = InternshipApplication.objects.filter(pk__in=app_pks).update(
        full_legal_name='Retention-expired applicant',
        email='retention-expired@erased.invalid',
        phone='',
        location='',
        educational_background='',
        relevant_experience='',
        technical_skills='',
        professional_interests='',
        motivation_statement='',
        availability='',
        portfolio_url='',
        github_url='',
    )
    for doc in docs:
        if doc.file:
            doc.file.delete(save=False)

    return {
        'internship_applications_anonymized': app_count,
        'internship_documents_deleted': doc_count,
    }


def _clean_workspace(*, dry_run: bool, today, app_cutoff) -> dict[str, int]:
    from workspace.models import Applicant

    job_applicants = Applicant.objects.exclude(stage=Applicant.Stage.HIRED).filter(
        Q(retention_until__lt=today) | Q(retention_until__isnull=True, updated_at__lt=app_cutoff)
    )
    if dry_run:
        return {'job_applicants_deleted': job_applicants.count()}
    _, by_model = job_applicants.delete()
    return {'job_applicants_deleted': by_model.get(Applicant._meta.label, 0)}


def _clean_website(*, dry_run: bool, inquiry_cutoff) -> dict[str, int]:
    from website.models import Inquiry

    inquiries = Inquiry.objects.filter(created_at__lt=inquiry_cutoff)
    if dry_run:
        return {'inquiries_deleted': inquiries.count()}
    _, by_model = inquiries.delete()
    return {'inquiries_deleted': by_model.get(Inquiry._meta.label, 0)}


def _clean_research(*, dry_run: bool, app_cutoff) -> dict[str, int]:
    from research.models import ResearcherApplication

    researcher_apps = ResearcherApplication.objects.filter(
        stage=ResearcherApplication.Stage.REJECTED, updated_at__lt=app_cutoff
    )
    if dry_run:
        return {'researcher_applications_deleted': researcher_apps.count()}
    _, by_model = researcher_apps.delete()
    return {'researcher_applications_deleted': by_model.get(ResearcherApplication._meta.label, 0)}


def _clean_security_ops(*, dry_run: bool, export_cutoff) -> dict[str, int]:
    from security_ops.models import DataSubjectRequest

    stale_exports = DataSubjectRequest.objects.filter(export_generated_at__lt=export_cutoff).exclude(
        export_file=''
    )
    if dry_run:
        return {'privacy_exports_deleted': stale_exports.count()}
    dsrs = list(stale_exports)
    files_to_delete = [
        (dsr.export_file.storage, dsr.export_file.name)
        for dsr in dsrs
        if dsr.export_file
    ]
    for dsr in dsrs:
        dsr.export_file = ''
        dsr.save(update_fields=['export_file', 'updated_at'])
    for storage, name in files_to_delete:
        storage.delete(name)
    return {'privacy_exports_deleted': len(dsrs)}


def _clean_publishing(*, dry_run: bool) -> dict[str, int]:
    from publishing.services.reading_help import clean_up

    return {'reading_help_deleted': clean_up(dry_run=dry_run)}


def _clean_deployments(*, dry_run: bool) -> dict[str, int]:
    from deployments.tasks import purge_expired_inputs

    return {'kept_model_inputs_deleted': purge_expired_inputs(dry_run=dry_run)}


def _clean_ai_cloud(*, dry_run: bool) -> dict[str, int]:
    from ai_cloud.calls import delete_expired_answers

    return {'ai_answers_deleted': delete_expired_answers(dry_run=dry_run)}


def _clean_chat(*, dry_run: bool) -> dict[str, int]:
    from chat.privacy import delete_old_messages

    return {'chat_messages_deleted': delete_old_messages(dry_run=dry_run)}


def apply_retention(*, dry_run: bool = False) -> dict:
    inquiry_cutoff = _months_ago(settings.RETENTION_INQUIRY_MONTHS)
    app_cutoff = _months_ago(settings.RETENTION_APPLICATION_MONTHS)
    today = timezone.localdate()
    export_cutoff = timezone.now() - timedelta(days=settings.DSR_EXPORT_TTL_DAYS)

    errors: dict[str, str] = {}
    summary: dict = {
        'dry_run': dry_run,
        'ok': True,
        'errors': errors,
        'inquiries_deleted': 0,
        'job_applicants_deleted': 0,
        'researcher_applications_deleted': 0,
        'internship_applications_anonymized': 0,
        'internship_documents_deleted': 0,
        'privacy_exports_deleted': 0,
        'kept_model_inputs_deleted': 0,
        'ai_answers_deleted': 0,
        'chat_messages_deleted': 0,
        'reading_help_deleted': 0,
    }

    steps = (
        ('internships', lambda: _clean_internships(dry_run=dry_run, app_cutoff=app_cutoff)),
        ('workspace', lambda: _clean_workspace(dry_run=dry_run, today=today, app_cutoff=app_cutoff)),
        ('website', lambda: _clean_website(dry_run=dry_run, inquiry_cutoff=inquiry_cutoff)),
        ('research', lambda: _clean_research(dry_run=dry_run, app_cutoff=app_cutoff)),
        ('security_ops', lambda: _clean_security_ops(dry_run=dry_run, export_cutoff=export_cutoff)),
        ('chat', lambda: _clean_chat(dry_run=dry_run)),
        ('publishing', lambda: _clean_publishing(dry_run=dry_run)),
        ('deployments', lambda: _clean_deployments(dry_run=dry_run)),
        ('ai_cloud', lambda: _clean_ai_cloud(dry_run=dry_run)),
    )

    for app_label, runner in steps:
        try:
            # Kept model inputs go in small batches of their own, so they never hold many rows for long.
            with nullcontext() if app_label == 'deployments' else transaction.atomic():
                counts = runner()
        except Exception as exc:
            # Only the kind of error. The text of a database error can repeat personal data.
            logger.error('Retention cleanup failed for app "%s": %s', app_label, type(exc).__name__)
            errors[app_label] = type(exc).__name__
        else:
            summary.update(counts)

    summary['ok'] = not errors
    if errors:
        logger.error(
            'Retention schedule finished with failures in %s: %s',
            ', '.join(sorted(errors)),
            summary,
        )
    elif not dry_run:
        logger.info('Retention schedule applied: %s', summary)
    return summary
