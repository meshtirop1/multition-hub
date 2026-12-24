"""
High-throughput Celery background tasks for document verification, screening, and branded PDF generation.

Configured with:
- acks_late=True and reject_on_worker_lost=True so killed workers never drop submitted manuscripts
- Automatic exponential-backoff retries on transient storage/network errors
- Dedicated Celery queues ('publishing_verify', 'publishing_pdf') isolated from fast web/email workers
- transaction.on_commit() dispatch so remote workers never race ahead of uncommitted DB writes
"""

from __future__ import annotations

import logging

from celery import shared_task
from django.conf import settings
from django.db import transaction

from publishing.models import Manuscript, ManuscriptVersion, PublicationRecord, VerificationReport
from publishing.services.notifications import notify_user
from publishing.services.publisher_engine import generate_publication_preview_pdf
from publishing.services.screening_providers import run_ai_content_screening, run_similarity_screening
from publishing.services.verification_engine import run_template_verification

logger = logging.getLogger(__name__)


def execute_verification_pipeline(version: ManuscriptVersion) -> dict:
    """
    Run Stage 1 (Automated Template Verification) and Stage 2 (AI Content + Similarity Screening)
    for a specific ManuscriptVersion, update manuscript status, and notify the submitting author.
    """
    manuscript = version.manuscript
    from publishing.services.lifecycle import transition_manuscript_status

    if manuscript.status != Manuscript.Status.VERIFYING:
        transition_manuscript_status(
            manuscript,
            Manuscript.Status.VERIFYING,
            version=version,
            reason=f'Automated Stage 1 verification and Stage 2 screening started for v{version.version_number}.',
        )

    v_report = run_template_verification(version)
    ai_report = run_ai_content_screening(version)
    sim_report = run_similarity_screening(version)

    if v_report.overall_status == VerificationReport.OverallStatus.FAILED:
        transition_manuscript_status(
            manuscript,
            Manuscript.Status.COMPLIANCE_REVISION,
            version=version,
            reason=(
                f'Automated verification failed with {v_report.blocking_failed_count} blocking issue(s) '
                f'({v_report.compliance_score_pct}% score, {v_report.check_coverage_pct}% coverage).'
            ),
        )
        notify_user(
            recipient=manuscript.submitting_author,
            subject=f'Formatting Corrections Required: {manuscript.manuscript_number}',
            body=(
                f'Automated verification completed for "{manuscript.title}" (Version {version.version_number}).\n\n'
                f'Formatting Compliance Score: {v_report.compliance_score_pct}% '
                f'({v_report.passed_count} passed, {v_report.warning_count} warnings, '
                f'{v_report.failed_count} failed, {v_report.blocking_failed_count} blocking, '
                f'{v_report.not_verifiable_count} not verifiable).\n'
                f'{v_report.summary_notes}\n\n'
                'Please log into your Author Dashboard to inspect the itemized report and upload a corrected revision.'
            ),
            event_type='verification_corrections_required',
            manuscript=manuscript,
        )
    else:
        transition_manuscript_status(
            manuscript,
            Manuscript.Status.EDITORIAL_ASSESSMENT,
            version=version,
            reason=(
                f'Automated verification passed all blocking checks '
                f'({v_report.compliance_score_pct}% score, {v_report.check_coverage_pct}% coverage).'
            ),
        )
        notify_user(
            recipient=manuscript.submitting_author,
            subject=f'Verification Complete - Editorial Assessment Started: {manuscript.manuscript_number}',
            body=(
                f'Automated verification completed for "{manuscript.title}" (Version {version.version_number}).\n\n'
                f'Formatting Compliance Score: {v_report.compliance_score_pct}% ({v_report.get_overall_status_display()}).\n'
                'Your manuscript has now entered the Editorial Assessment queue. '
                'Remember that formatting compliance does not indicate scientific acceptance; human editorial and peer review are now underway.'
            ),
            event_type='editorial_assessment_started',
            manuscript=manuscript,
        )

    return {
        'verification_report_id': str(v_report.pk),
        'ai_report_id': str(ai_report.pk),
        'similarity_report_id': str(sim_report.pk),
        'manuscript_status': manuscript.status,
    }


@shared_task(
    bind=True,
    name='publishing.run_manuscript_verification_pipeline',
    queue='publishing_verify',
    acks_late=True,
    reject_on_worker_lost=True,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_backoff_max=300,
    max_retries=3,
    soft_time_limit=120,
    time_limit=180,
)
def run_manuscript_verification_pipeline_task(self, version_id: str) -> dict:
    version = ManuscriptVersion.objects.select_related(
        'manuscript__journal',
        'manuscript__submitting_author',
        'template_version__formatting_rules',
    ).get(pk=version_id)
    return execute_verification_pipeline(version)


@shared_task(
    bind=True,
    name='publishing.generate_branded_publication_pdf',
    queue='publishing_pdf',
    acks_late=True,
    reject_on_worker_lost=True,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_backoff_max=300,
    max_retries=3,
    soft_time_limit=120,
    time_limit=180,
)
def generate_branded_publication_pdf_task(self, publication_id: str) -> str:
    pub = PublicationRecord.objects.select_related('manuscript', 'journal', 'brand_template').get(pk=publication_id)
    generate_publication_preview_pdf(pub)
    return str(pub.pk)


def _has_distributed_broker() -> bool:
    broker = getattr(settings, 'CELERY_BROKER_URL', 'memory://') or 'memory://'
    return broker.startswith(('redis://', 'rediss://', 'amqp://', 'amqps://'))


def dispatch_verification_pipeline(version: ManuscriptVersion) -> dict:
    """
    Dispatch verification asynchronously to dedicated Celery workers when Redis/AMQP is active,
    deferring enqueue until DB transaction commit so workers never see uncommitted rows.
    Falls back to synchronous execution in local dev/tests.
    """
    if _has_distributed_broker() and not getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', False):
        version_id = str(version.pk)
        Manuscript.objects.filter(pk=version.manuscript_id).update(status=Manuscript.Status.VERIFYING)

        def _enqueue():
            try:
                run_manuscript_verification_pipeline_task.apply_async(
                    args=[version_id],
                    queue='publishing_verify',
                )
            except Exception as exc:
                logger.warning('Celery broker unavailable (%s); falling back to synchronous verification.', exc)
                fresh = ManuscriptVersion.objects.select_related(
                    'manuscript__journal',
                    'manuscript__submitting_author',
                    'template_version__formatting_rules',
                ).get(pk=version_id)
                execute_verification_pipeline(fresh)

        transaction.on_commit(_enqueue)
        return {'queued': True, 'manuscript_status': Manuscript.Status.VERIFYING}

    return execute_verification_pipeline(version)


@shared_task(name='publishing.tasks.issue_reviewer_certificate', queue='default')
def issue_reviewer_certificate(item_id: str) -> str:
    """The certificate of one reviewer of a batch. Safe to run twice."""
    from multition.certificates.batches import work_on
    from publishing.models import ReviewerCertificateBatchItem
    from publishing.services.reviewer_certificates import issue_line

    return work_on(ReviewerCertificateBatchItem, item_id, issue_line)


@shared_task(name='publishing.tasks.check_crossref_deposits_task')
def check_crossref_deposits_task() -> dict:
    """Record Crossref's verdict on DOI deposits that are still awaiting confirmation."""
    from publishing.services.crossref import check_pending_deposits

    return check_pending_deposits()


@shared_task(
    name='publishing.tasks.make_reading_help', queue='default', ignore_result=True, soft_time_limit=240, time_limit=270,
)
def make_reading_help(run_id: str) -> None:
    """Ask Gemini to read one version of a paper. Never tried again by itself, because each call costs money."""
    from publishing.services.reading_help import make

    make(run_id)
