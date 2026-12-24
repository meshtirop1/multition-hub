"""One refund policy for every flow: money paid through Paystack goes back through Paystack."""

from __future__ import annotations

from dataclasses import dataclass

from payments import paystack as paystack_core
from payments.models import PaymentRefund


@dataclass
class RefundOutcome:
    ok: bool
    refund_reference: str = ''
    mode: str = ''  # 'paystack' | 'sandbox' | 'manual'
    error: str = ''


def total_refunded(event: paystack_core.ChargeEvent) -> int | None:
    """Write this refund down, once, and say how much of the payment has come back. None means all of it."""
    PaymentRefund.objects.get_or_create(
        event_id=event.event_id or f'{event.reference}:{event.amount_minor}',
        defaults={'reference': event.reference, 'amount_minor': event.amount_minor},
    )
    return _total(event.reference)


def _total(reference: str) -> int | None:
    parts = PaymentRefund.objects.filter(reference=reference).values_list('amount_minor', flat=True)
    return None if None in parts else sum(parts)


def was_refunded(charge: paystack_core.ChargeEvent) -> bool:
    """Whether all of this payment went back. Paystack may tell us about the payment after the refund."""
    total = _total(charge.reference)
    return total is None or 0 < (charge.amount_minor or 0) <= total


def refund_payment(*, reference: str, paid_via_paystack: bool, reason: str) -> RefundOutcome:
    """
    Refund a payment the right way for how it was paid.

    - Paid through Paystack: the refund is requested from Paystack. If that fails (or no live key is
      configured) nothing is marked refunded, so the books never say "refunded" while the money stays put.
    - Paid outside Paystack (bank transfer, direct M-Pesa): staff are recording a refund they made
      themselves; it is labelled MANUAL so the ledger shows it was not automated.
    """
    reason = (reason or '').strip()
    if not reason:
        return RefundOutcome(ok=False, error='A refund reason is required.')

    if not paid_via_paystack:
        return RefundOutcome(ok=True, refund_reference=f'MANUAL-RFD-{reference or "OFFLINE"}', mode='manual')

    if not reference:
        return RefundOutcome(ok=False, error='This payment has no Paystack reference to refund.')
    res = paystack_core.refund_transaction(reference, reason)
    if not res.get('ok'):
        return RefundOutcome(ok=False, error=res.get('error') or 'Paystack refund failed.')
    return RefundOutcome(
        ok=True,
        refund_reference=res.get('refund_reference', ''),
        mode='sandbox' if res.get('mode') == 'sandbox' else 'paystack',
    )
