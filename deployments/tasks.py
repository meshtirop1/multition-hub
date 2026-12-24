"""
Celery async inference execution and HMAC-signed webhook delivery for hospital/app clients.
"""

from __future__ import annotations

import logging
import time

from celery import shared_task
from django.utils import timezone

from accounts.audit import log_audit_event
from accounts.models import AuditEvent
from deployments.engine import build_fhir_diagnostic_report, run_model_analysis
from deployments.licensing import canonical_json, sign_webhook_payload
from deployments.webhooks import UnsafeWebhookUrl, WebhookDeliveryFailed, post_webhook

logger = logging.getLogger(__name__)


def execute_inference_job(job) -> None:
    """Run model inference synchronously or inside a Celery worker and persist report + FHIR output."""
    from deployments.models import InferenceJob

    started = time.perf_counter()
    job.status = InferenceJob.Status.PROCESSING
    job.save(update_fields=['status'])

    try:
        result = run_model_analysis(
            modality=job.modality,
            payload=job.input_summary or {},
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
        job.clinical_report = result['clinical_report']
        job.fhir_diagnostic_report = fhir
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
    except Exception as exc:
        logger.exception('Inference job %s failed', job.reference_code)
        job.status = InferenceJob.Status.FAILED
        job.error_message = str(exc)[:500]
        job.completed_at = timezone.now()
        job.save(update_fields=['status', 'error_message', 'completed_at'])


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
        'risk_tier': job.risk_tier,
        'risk_score': job.risk_score,
        'confidence_score': job.confidence_score,
        'summary': (job.clinical_report or {}).get('summary', ''),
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


@shared_task(name='deployments.tasks.run_inference_job_task', queue='default')
def run_inference_job_task(job_id: str) -> dict:
    """Asynchronous Celery worker task for heavy hospital/app clinical inference."""
    from deployments.models import InferenceJob

    job = InferenceJob.objects.select_related('deployment', 'package', 'package__model_version').get(pk=job_id)
    execute_inference_job(job)
    if job.deployment.webhook_url:
        dispatch_signed_webhook(job)
    return {
        'job_id': str(job.id),
        'reference_code': job.reference_code,
        'status': job.status,
        'risk_tier': job.risk_tier,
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

