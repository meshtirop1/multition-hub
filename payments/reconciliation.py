"""
Payment reconciliation: the safety net behind webhooks.

Webhooks can be delayed, dropped by a proxy, or arrive while the server is down. Every run:

1. Finds checkouts that were started but never confirmed (older than PAYMENT_RECONCILE_MIN_AGE_MINUTES,
   younger than PAYMENT_CHECKOUT_EXPIRY_HOURS) across all flows.
2. In live mode, asks Paystack for each one's real status. Successful charges are settled through the
   SAME handler as the webhook, so amount/currency checks and idempotency still apply.
3. Marks research fee checkouts abandoned beyond the expiry window as EXPIRED, so ledgers stop
   showing them as "pending" forever. (Publishing invoices, internship fees and deployment invoices
   stay owed: only the abandoned checkout attempt lapses, the debt does not.)
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from payments import paystack as paystack_core

logger = logging.getLogger('payments')


@dataclass
class ReconcileSummary:
    mode: str = ''
    checked: int = 0
    settled: int = 0
    still_pending: int = 0
    errors: int = 0
    expired: int = 0

    def as_dict(self) -> dict:
        return asdict(self)


def _pending_references(now) -> list[str]:
    from deployments.models import DeploymentInvoice
    from internships.models import InternshipApplication
    from payments.models import PaymentCheckout
    from publishing.models import PublishingFeeInvoice
    from research.models import PaymentTransaction
    from services.models import ServiceCheckout, ServiceInvoice

    min_age = now - timedelta(minutes=settings.PAYMENT_RECONCILE_MIN_AGE_MINUTES)
    window_start = now - timedelta(hours=settings.PAYMENT_CHECKOUT_EXPIRY_HOURS)
    limit = settings.PAYMENT_RECONCILE_BATCH_SIZE

    refs: list[str] = []
    refs += list(
        PaymentTransaction.objects.filter(status=PaymentTransaction.Status.PENDING, created_at__lte=min_age)
        .order_by('created_at')
        .values_list('reference', flat=True)[:limit]
    )
    open_publishing = PublishingFeeInvoice.objects.filter(status=PublishingFeeInvoice.Status.UNPAID)
    refs += list(
        PaymentCheckout.objects.filter(
            flow='publishing',
            record__in=open_publishing.values('invoice_number'),
            started_at__lte=min_age,
            started_at__gte=window_start,
        )
        .order_by('started_at')
        .values_list('reference', flat=True)[:limit]
    )
    refs += list(
        open_publishing.filter(updated_at__lte=min_age, updated_at__gte=window_start)
        .exclude(paystack_reference='')
        .values_list('paystack_reference', flat=True)[:limit]
    )
    open_internships = InternshipApplication.objects.filter(
        fee_status__in=[InternshipApplication.FeeStatus.UNPAID, InternshipApplication.FeeStatus.PENDING_VERIFICATION]
    )
    refs += list(
        PaymentCheckout.objects.filter(
            flow='internships',
            record__in=open_internships.values('application_number'),
            started_at__lte=min_age,
            started_at__gte=window_start,
        )
        .order_by('started_at')
        .values_list('reference', flat=True)[:limit]
    )
    refs += list(
        open_internships.filter(updated_at__lte=min_age, updated_at__gte=window_start)
        .exclude(paystack_reference='')
        .values_list('paystack_reference', flat=True)[:limit]
    )
    open_deployments = DeploymentInvoice.objects.filter(
        status__in=[DeploymentInvoice.Status.ISSUED, DeploymentInvoice.Status.OVERDUE]
    )
    refs += list(
        PaymentCheckout.objects.filter(
            flow='deployments',
            record__in=open_deployments.values('invoice_number'),
            started_at__lte=min_age,
            started_at__gte=window_start,
        )
        .order_by('started_at')
        .values_list('reference', flat=True)[:limit]
    )
    refs += list(
        open_deployments.filter(payment_method='paystack', updated_at__lte=min_age, updated_at__gte=window_start)
        .exclude(payment_reference='')
        .values_list('payment_reference', flat=True)[:limit]
    )
    refs += list(
        ServiceCheckout.objects.filter(
            invoice__status=ServiceInvoice.Status.ISSUED, started_at__lte=min_age, started_at__gte=window_start
        )
        .order_by('started_at')
        .values_list('reference', flat=True)[:limit]
    )
    return list(dict.fromkeys(refs))  # de-duplicate, keep order


def _expire_abandoned_research_checkouts(now) -> int:
    from research.models import PaymentTransaction

    cutoff = now - timedelta(hours=settings.PAYMENT_CHECKOUT_EXPIRY_HOURS)
    return PaymentTransaction.objects.filter(status=PaymentTransaction.Status.PENDING, created_at__lt=cutoff).update(
        status=PaymentTransaction.Status.EXPIRED
    )


def reconcile_pending_payments(now=None) -> ReconcileSummary:
    now = now or timezone.now()
    summary = ReconcileSummary(mode=paystack_core.payment_mode())

    if paystack_core.live_enabled():
        for reference in _pending_references(now):
            summary.checked += 1
            try:
                ok, message = paystack_core.confirm_reference(reference)
            except Exception:  # noqa: BLE001 - one bad reference must not stop the sweep
                summary.errors += 1
                logger.exception('Reconciliation failed for %s', reference)
                continue
            if ok:
                summary.settled += 1
                logger.info('Reconciled %s: %s', reference, message)
            elif 'not confirmed' in message:
                summary.still_pending += 1
            else:
                summary.errors += 1
                logger.warning('Reconciliation rejected %s: %s', reference, message)

    summary.expired = _expire_abandoned_research_checkouts(now)
    logger.info('Payment reconciliation finished: %s', summary.as_dict())
    return summary
