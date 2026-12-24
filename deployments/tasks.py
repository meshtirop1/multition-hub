"""
Celery async inference execution and HMAC-signed webhook delivery for hospital/app clients.
"""

from __future__ import annotations

import json
import logging
import time
import traceback

from celery import shared_task
from cryptography.exceptions import InvalidTag
from django.conf import settings
from django.db.models import Q
from django.utils import timezone
from kombu.exceptions import OperationalError

from accounts.audit import log_audit_event
from accounts.models import AuditEvent
from deployments.engine import (
    ANALYSIS_PAUSED_MESSAGE,
    UnsupportedModalityError,
    build_fhir_diagnostic_report,
    run_model_analysis,
    strip_echoed_inputs,
    validate_modality,
)
from deployments.licensing import canonical_json, fingerprint_payload, sign_webhook_payload
from deployments.limits import release_monthly_quota
from deployments.readings import ReadingsRefused, read_readings
from deployments.webhooks import UnsafeWebhookUrl, WebhookDeliveryFailed, post_webhook
from security_ops.crypto import decrypt_text, encrypt_text

logger = logging.getLogger(__name__)

PURGE_BATCH_SIZE = 500


def _fail_job(job, message: str) -> None:
    from deployments.models import InferenceJob

    now = timezone.now()
    prior_units = job.billable_units
    released = False
    if prior_units > 0:
        updated = (
            InferenceJob.objects.filter(pk=job.pk, billable_units=prior_units)
            .exclude(status=InferenceJob.Status.FAILED)
            .update(
                status=InferenceJob.Status.FAILED,
                billable_units=0,
                error_message=message,
                completed_at=now,
            )
        )
        released = bool(updated)
    job.status = InferenceJob.Status.FAILED
    job.billable_units = 0
    job.error_message = message
    job.completed_at = now
    if not released:
        job.save(update_fields=['status', 'billable_units', 'error_message', 'completed_at'])
    if released:
        release_monthly_quota(job.deployment_id, prior_units, at=job.created_at)


def _refuse_while_paused(job) -> bool:
    """Fail a job while the analysis is switched off, before anything is kept. It costs nothing."""
    if settings.CLINICAL_ANALYSIS_ENABLED:
        return False
    logger.warning('Inference job %s refused: the analysis is paused', job.reference_code)
    _fail_job(job, ANALYSIS_PAUSED_MESSAGE)
    return True


def _refuse_unusable_readings(job, payload: dict) -> bool:
    """Fail a job whose readings cannot be used, before anything is kept. Only their names are recorded."""
    try:
        read_readings(job.modality, payload)
    except ReadingsRefused as exc:
        logger.warning('Inference job %s refused: unusable readings %s', job.reference_code, ', '.join(exc.fields))
        _fail_job(job, str(exc))
        return True
    return False


def execute_inference_job(job, payload: dict) -> tuple[dict, dict] | None:
    """
    Run the analysis and store the result and a fingerprint of the input, never the input itself.

    Returns the full (clinical report, FHIR report) so the caller can show it once, or None if the
    analysis failed. ``job`` holds only what is stored, which leaves out the client's readings.
    """
    from deployments.models import InferenceJob

    if _refuse_while_paused(job):
        return None
    started = time.perf_counter()
    try:
        validate_modality(job.modality)
    except UnsupportedModalityError as exc:
        logger.warning(
            'Inference job %s refused: unsupported modality %r',
            job.reference_code,
            job.modality,
        )
        _fail_job(job, str(exc))
        return None
    if _refuse_unusable_readings(job, payload):
        return None

    try:
        job.status = InferenceJob.Status.PROCESSING
        job.input_fingerprint = fingerprint_payload(payload)
        job.retain_input(payload)
        job.save(update_fields=['status', 'input_fingerprint', 'retained_input'])

        result = run_model_analysis(
            modality=job.modality,
            payload=payload,
            model_ref=job.package.model_ref_label,
        )
        fhir = build_fhir_diagnostic_report(
            reference_code=job.reference_code,
            external_study_ref=job.external_study_ref,
            package_name=job.package.name,
            model_ref=job.package.model_ref_label,
            modality=job.modality,
            risk_score=result['risk_score'],
            risk_tier=result['risk_tier'],
            confidence_score=result['confidence_score'],
            clinical_report=result['clinical_report'],
        )
        elapsed_ms = max(1, int((time.perf_counter() - started) * 1000))

        job.status = InferenceJob.Status.COMPLETED
        job.risk_score = result['risk_score']
        job.risk_tier = result['risk_tier']
        job.confidence_score = result['confidence_score']
        job.clinical_report, job.fhir_diagnostic_report = strip_echoed_inputs(
            result['clinical_report'],
            fhir,
            risk_tier=job.risk_tier,
            risk_score=job.risk_score,
        )
        job.latency_ms = elapsed_ms
        job.completed_at = timezone.now()
        job.error_message = ''
        job.save(
            update_fields=[
                'status',
                'risk_score',
                'risk_tier',
                'confidence_score',
                'clinical_report',
                'fhir_diagnostic_report',
                'latency_ms',
                'completed_at',
                'error_message',
            ]
        )
        return result['clinical_report'], fhir
    except Exception as exc:
        # The exception text can quote the client's readings, so only its type and code lines are kept.
        logger.error(
            'Inference job %s failed: %s\n%s',
            job.reference_code,
            type(exc).__name__,
            ''.join(traceback.format_tb(exc.__traceback__)),
        )
        _fail_job(job, type(exc).__name__)
        return None


def queue_inference_job(job, payload: dict) -> None:
    """
    Hand a job to a worker. The payload crosses the queue encrypted and is never written to the database.

    The queue message is therefore the only copy. If it cannot be sent the job is marked failed and any
    reserved quota unit is returned, so the client knows to submit again instead of waiting.
    """
    if _refuse_while_paused(job):
        return
    try:
        validate_modality(job.modality)
    except UnsupportedModalityError as exc:
        logger.warning(
            'Inference job %s refused before queueing: unsupported modality %r',
            job.reference_code,
            job.modality,
        )
        _fail_job(job, str(exc))
        return
    if _refuse_unusable_readings(job, payload):
        return

    try:
        job.input_fingerprint = fingerprint_payload(payload)
        job.save(update_fields=['input_fingerprint'])
        encrypted = encrypt_text(canonical_json(payload), aad=str(job.id))
        run_inference_job_task.delay(str(job.id), encrypted)
    except Exception as exc:
        logger.error('Inference job %s could not be queued: %s', job.reference_code, type(exc).__name__)
        _fail_job(job, type(exc).__name__)


def purge_expired_inputs(*, dry_run: bool = False, batch_size: int = PURGE_BATCH_SIZE) -> int:
    """Delete kept inputs whose client end date has arrived or whose opt-in was withdrawn."""
    from deployments.models import InferenceJob

    expired = InferenceJob.objects.filter(retained_input__isnull=False).filter(
        Q(deployment__input_retention_until__isnull=True)
        | Q(deployment__input_retention_until__lte=timezone.localdate())
    )
    if dry_run:
        return expired.count()
    total = 0
    while True:
        pks = list(expired.values_list('pk', flat=True)[:batch_size])
        if not pks:
            break
        total += InferenceJob.objects.filter(pk__in=pks, retained_input__isnull=False).update(retained_input=None)
    return total


def dispatch_signed_webhook(job) -> bool:
    """Deliver an HMAC-SHA256 signed inference completion webhook if configured."""
    webhook_url = (job.deployment.webhook_url or '').strip()
    if not webhook_url:
        return False

    envelope = {
        'event': 'inference.completed' if job.status == 'completed' else 'inference.failed',
        'job_id': str(job.id),
        'reference_code': job.reference_code,
        'external_study_ref': job.external_study_ref,
        'package_code': job.package.code,
        **job.result,
        'summary': (job.labelled_report or {}).get('summary', ''),
    }
    signature_header, _ts = sign_webhook_payload(job.deployment.webhook_secret or '', envelope)
    try:
        post_webhook(
            webhook_url,
            canonical_json(envelope).encode('utf-8'),
            {
                'Content-Type': 'application/json',
                'X-Multition-Signature': signature_header,
                'X-Multition-Event': envelope['event'],
            },
        )
    except (UnsafeWebhookUrl, WebhookDeliveryFailed) as exc:
        # Kept in the staff audit log only. An unsafe address is refused for good and must never be retried.
        refused = isinstance(exc, UnsafeWebhookUrl)
        logger.warning('Webhook delivery %s for %s: %s', 'refused' if refused else 'failed', job.reference_code, exc)
        log_audit_event(
            action='deployment.webhook.refused' if refused else 'deployment.webhook.failed',
            resource_type='InferenceJob',
            resource_id=str(job.id),
            outcome=AuditEvent.Outcome.DENIED if refused else AuditEvent.Outcome.FAILURE,
            metadata={
                'client_code': job.deployment.client_code,
                'reference_code': job.reference_code,
                'reason': str(exc),
            },
        )
        return False
    job.webhook_dispatched_at = timezone.now()
    job.save(update_fields=['webhook_dispatched_at'])
    return True


def enqueue_inference_webhook(job) -> bool:
    """Hand outbound webhook delivery to the webhook queue so slow client endpoints cannot block other work."""
    queue = (getattr(settings, 'CELERY_WEBHOOK_QUEUE', 'default') or 'default').strip() or 'default'
    try:
        deliver_inference_webhook_task.apply_async(args=[str(job.id)], queue=queue)
    except OperationalError as exc:
        logger.warning('Webhook task could not be queued for %s: %s', job.reference_code, type(exc).__name__)
        log_audit_event(
            action='deployment.webhook.failed',
            resource_type='InferenceJob',
            resource_id=str(job.id),
            outcome=AuditEvent.Outcome.FAILURE,
            metadata={
                'client_code': job.deployment.client_code,
                'reference_code': job.reference_code,
                'reason': f'Could not queue webhook delivery ({type(exc).__name__}).',
            },
        )
        return False
    return True


@shared_task(
    name='deployments.tasks.deliver_inference_webhook_task',
    soft_time_limit=20,
    time_limit=30,
)
def deliver_inference_webhook_task(job_id: str) -> dict:
    """Deliver one signed inference completion webhook on the dedicated webhook queue."""
    from deployments.models import InferenceJob

    job = InferenceJob.objects.select_related('deployment', 'package').filter(pk=job_id).first()
    if not job or not job.deployment.webhook_url or job.webhook_dispatched_at:
        return {'job_id': str(job_id), 'delivered': False, 'skipped': True}
    delivered = dispatch_signed_webhook(job)
    return {'job_id': str(job.id), 'delivered': delivered, 'skipped': False}


@shared_task(name='deployments.tasks.run_inference_job_task', queue='default')
def run_inference_job_task(job_id: str, encrypted_payload: str = '') -> dict:
    """
    Asynchronous Celery worker task for heavy hospital/app clinical inference.

    A worker crash makes the broker deliver the same message again, encrypted payload included, so an
    unfinished job runs again and a finished one is left alone. Once the message is gone there is
    nothing to replay: the client submits the request again.
    """
    from deployments.models import InferenceJob

    job = InferenceJob.objects.select_related('deployment', 'package', 'package__model_version').get(pk=job_id)
    unfinished = job.status not in {InferenceJob.Status.COMPLETED, InferenceJob.Status.FAILED}
    if unfinished and not _refuse_while_paused(job):
        try:
            validate_modality(job.modality)
        except UnsupportedModalityError as exc:
            logger.warning(
                'Inference job %s refused in worker: unsupported modality %r',
                job.reference_code,
                job.modality,
            )
            _fail_job(job, str(exc))
        else:
            try:
                payload = json.loads(decrypt_text(encrypted_payload, aad=str(job.id), require_encrypted=True))
            except (InvalidTag, ValueError) as exc:
                # A message queued before this release has no payload, or the encryption key has changed.
                logger.error('Inference job %s has no readable payload: %s', job.reference_code, type(exc).__name__)
                _fail_job(job, type(exc).__name__)
            else:
                execute_inference_job(job, payload)
    if job.deployment.webhook_url and not job.webhook_dispatched_at:
        enqueue_inference_webhook(job)
    return {
        'job_id': str(job.id),
        'reference_code': job.reference_code,
        'status': job.status,
        'risk_tier': job.result['risk_tier'],
    }


@shared_task(name='deployments.tasks.generate_monthly_deployment_invoices_task', queue='default')
def generate_monthly_deployment_invoices_task(year: int | None = None, month: int | None = None) -> dict:
    """Monthly Celery Beat job generating metered invoices for all active hospital, app, and OEM clients."""
    from deployments.billing import generate_monthly_invoices_for_all_active

    invoices = generate_monthly_invoices_for_all_active(year=year, month=month)
    return {
        'invoices_processed': len(invoices),
        'invoice_numbers': [inv.invoice_number for inv in invoices],
    }

