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
- Kept model inputs ............. the client's own ``input_retention_until`` date (none are kept by default)

Payments, published research and audit logs are never touched here; they have their own legal bases.
Run with dry_run=True (or ``manage.py apply_retention --dry-run``) to preview.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

logger = logging.getLogger(__name__)


def _months_ago(months: int):
    return timezone.now() - timedelta(days=round(months * 30.44))


def apply_retention(*, dry_run: bool = False) -> dict:
    from deployments.tasks import purge_expired_inputs
    from internships.models import ApplicationDocument, InternshipApplication
    from research.models import ResearcherApplication
    from security_ops.models import DataSubjectRequest
    from website.models import Inquiry
    from workspace.models import Applicant

    inquiry_cutoff = _months_ago(settings.RETENTION_INQUIRY_MONTHS)
    app_cutoff = _months_ago(settings.RETENTION_APPLICATION_MONTHS)
    today = timezone.localdate()

    inquiries = Inquiry.objects.filter(created_at__lt=inquiry_cutoff)
    job_applicants = Applicant.objects.exclude(stage=Applicant.Stage.HIRED).filter(
        Q(retention_until__lt=today) | Q(retention_until__isnull=True, updated_at__lt=app_cutoff)
    )
    researcher_apps = ResearcherApplication.objects.filter(
        stage=ResearcherApplication.Stage.REJECTED, updated_at__lt=app_cutoff
    )
    closed_internship_apps = InternshipApplication.objects.filter(
        status__in=[InternshipApplication.Status.REJECTED, InternshipApplication.Status.WITHDRAWN],
        updated_at__lt=app_cutoff,
    ).exclude(full_legal_name='Retention-expired applicant')
    internship_docs = ApplicationDocument.objects.filter(application__in=closed_internship_apps)
    export_cutoff = timezone.now() - timedelta(days=settings.DSR_EXPORT_TTL_DAYS)
    stale_exports = DataSubjectRequest.objects.filter(export_generated_at__lt=export_cutoff).exclude(export_file='')

    summary = {
        'dry_run': dry_run,
        'inquiries_deleted': inquiries.count(),
        'job_applicants_deleted': job_applicants.count(),
        'researcher_applications_deleted': researcher_apps.count(),
        'internship_applications_anonymized': closed_internship_apps.count(),
        'internship_documents_deleted': internship_docs.count(),
        'privacy_exports_deleted': stale_exports.count(),
        'kept_model_inputs_deleted': purge_expired_inputs(dry_run=True) if dry_run else 0,
    }
    if dry_run:
        return summary

    with transaction.atomic():
        for doc in internship_docs:
            if doc.file:
                doc.file.delete(save=False)
        internship_docs.delete()
        closed_internship_apps.update(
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
        job_applicants.delete()
        inquiries.delete()
        researcher_apps.delete()
        for dsr in stale_exports:
            dsr.export_file.delete(save=False)
            dsr.export_file = ''
            dsr.save(update_fields=['export_file', 'updated_at'])

    # Purged outside the shared transaction in small batches so kept-input cleanup never locks other apps.
    summary['kept_model_inputs_deleted'] = purge_expired_inputs()

    logger.info('Retention schedule applied: %s', summary)
    return summary
