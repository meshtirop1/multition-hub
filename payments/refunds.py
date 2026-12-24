"""One refund policy for every flow: money paid through Paystack goes back through Paystack."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from django.db.models import Q

from payments import paystack as paystack_core
from payments.models import PaymentRefund


@dataclass
class RefundOutcome:
    ok: bool
    refund_reference: str = ''
    mode: str = ''  # 'paystack' | 'sandbox' | 'manual'
    error: str = ''


def total_refunded(event: paystack_core.ChargeEvent) -> int | None:
    """Write this refund down, once, and say how much came back in its currency. None means all of it."""
    currency = (event.currency or '').upper()[:8]
    PaymentRefund.objects.get_or_create(
        event_id=event.event_id or f'{event.reference}:{currency}:{event.amount_minor}',
        defaults={'reference': event.reference, 'amount_minor': event.amount_minor, 'currency': currency},
    )
    return _total(event.reference, currency)


def _total(reference: str, currency: str = '') -> int | None:
    rows = PaymentRefund.objects.filter(reference=reference)
    code = (currency or '').upper()
    full_rows = rows.filter(amount_minor__isnull=True)
    if code:
        # An amountless row without a currency means the whole payment went back.
        if full_rows.filter(Q(currency='') | Q(currency=code)).exists():
            return None
        return sum(rows.filter(currency=code).values_list('amount_minor', flat=True))
    if full_rows.exists():
        return None
    return 0


def has_refund(reference: str) -> bool:
    """Whether Paystack has already reported any refund for this payment."""
    return PaymentRefund.objects.filter(reference=reference).exists()


def refunded_summary(reference: str) -> str:
    """A plain-English summary of refunds recorded for ``reference``, keeping currencies separate."""
    rows = list(PaymentRefund.objects.filter(reference=reference).values_list('currency', 'amount_minor'))
    if not rows:
        return ''
    if any(amount is None for _, amount in rows):
        return 'the full amount'
    totals: dict[str, int] = {}
    for currency, amount in rows:
        key = currency or 'unknown currency'
        totals[key] = totals.get(key, 0) + amount
    return ', '.join(f'{cur} {Decimal(minor) / 100:.2f}' for cur, minor in sorted(totals.items()))


def was_refunded(charge: paystack_core.ChargeEvent) -> bool:
    """Whether all of this payment went back. Paystack may tell us about the payment after the refund."""
    total = _total(charge.reference, charge.currency)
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
