"""
What to do with a Paystack event for a fee, decided the same way for journal invoices and internship fees.

``Fee`` describes the one fee as it is in the database, locked by the caller. ``decide_charge`` and
``decide_refund`` answer with a ``Decision``. They write down everything that needs a person, but change
nothing on the fee itself: the caller does that when the decision says so. See docs/FEES.md.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from django.utils import timezone

from accounts.audit import log_audit_event
from payments import paystack
from payments.issues import Kind, record_event_issue, was_refunded_first
from payments.models import PaymentIssue
from payments.refunds import total_refunded

OPEN, PAID, REFUNDED, CLOSED = 'open', 'paid', 'refunded', 'closed'


@dataclass(frozen=True)
class Fee:
    flow: str
    record: str  # the invoice or application number
    state: str  # OPEN, PAID, REFUNDED or CLOSED (waived, cancelled or withdrawn)
    amount: Decimal
    currency: str
    paid_reference: str = ''  # the payment that settled the fee
    paid_amount: Decimal | None = None
    paid_currency: str = ''


@dataclass(frozen=True)
class Decision:
    apply: bool  # the caller changes the fee
    ok: bool  # False tells Paystack that we did not accept the event
    message: str


def decide_charge(event: paystack.ChargeEvent, fee: Fee, request=None) -> Decision:
    """Whether a successful payment settles the fee."""

    def note(kind, detail):
        record_event_issue(event, flow=fee.flow, kind=kind, record=fee.record, detail=detail, request=request)

    same_payment = bool(fee.paid_reference) and fee.paid_reference == event.reference
    if fee.state == PAID:
        if same_payment:
            return Decision(False, True, f'{fee.record} already paid (idempotent).')
        note(Kind.DUPLICATE, f'Already paid with {fee.paid_reference or "another payment"}. Refund this second payment.')
        return Decision(False, True, f'{fee.record} was already paid. Finance will return the second payment.')
    if fee.state == REFUNDED and same_payment:
        return Decision(False, True, f'{fee.record} was paid and refunded before; charge acknowledged without change.')
    if fee.state in (REFUNDED, CLOSED):
        note(Kind.LATE, 'The payment arrived after the fee was waived, cancelled or refunded. Refund it.')
        return Decision(False, True, f'{fee.record} is closed; charge acknowledged without change.')
    if was_refunded_first(flow=fee.flow, reference=event.reference):
        return Decision(False, True, f'Payment {event.reference} was already refunded, so it was not counted.')
    ok, why = paystack.amount_matches(event, fee.amount, fee.currency)
    if not ok:
        note(Kind.MISMATCH, f'{why} The fee stays open.')
        return Decision(False, False, why)
    extra = paystack.overpaid_by(event, fee.amount, fee.currency)
    if extra > 0:
        note(Kind.OVERPAID, f'{event.currency} {extra:.2f} more than the fee was paid. Refund the difference.')
    return Decision(True, True, '')


def decide_refund(event: paystack.ChargeEvent, fee: Fee, request=None) -> Decision:
    """Whether a refund that Paystack finished closes the fee as refunded."""
    refunded = total_refunded(event)
    open_issues = PaymentIssue.objects.filter(
        flow=fee.flow, record=fee.record, reference=event.reference, resolved_at__isnull=True,
    )
    others = open_issues.filter(kind__in=(Kind.DUPLICATE, Kind.LATE, Kind.MISMATCH))
    if fee.paid_reference != event.reference and others:
        for issue in others:
            if refunded is None or refunded >= paystack.to_minor(issue.amount or 0):
                issue.resolved_at, issue.resolution = timezone.now(), 'Paystack confirmed the refund.'
                issue.save(update_fields=['resolved_at', 'resolution'])
        return Decision(False, True, f'Refund of payment {event.reference} recorded. {fee.record} did not change.')
    if fee.state == REFUNDED:
        return Decision(False, True, f'Refund for {fee.record} acknowledged; it was refunded already.')
    if fee.state == PAID and fee.paid_reference and fee.paid_reference != event.reference:
        return Decision(False, True, f'Refund acknowledged; {fee.record} was paid with another payment.')
    if fee.state != PAID:
        record_event_issue(
            event, flow=fee.flow, kind=Kind.REFUND_FIRST, record=fee.record, request=request,
            detail='Paystack refunded a payment that was never recorded here. Nothing changed.',
        )
        return Decision(False, True, f'Refund for {fee.record} acknowledged; no payment was recorded.')
    if refunded is not None and refunded < _paid_minor(fee, event):
        record_event_issue(
            event, flow=fee.flow, kind=Kind.PARTLY_REFUNDED, record=fee.record, request=request,
            detail='Only a part was refunded, so the fee still counts as paid.',
        )
        return Decision(False, True, f'Partial refund for {fee.record} recorded; it still counts as paid.')
    open_issues.filter(kind=Kind.PARTLY_REFUNDED).update(
        resolved_at=timezone.now(), resolution='Paystack refunded the rest.'
    )
    return Decision(True, True, '')


def _paid_minor(fee: Fee, event: paystack.ChargeEvent) -> int:
    currency = (event.currency or fee.paid_currency or fee.currency).upper()
    if fee.paid_amount is not None and fee.paid_currency.upper() == currency:
        return paystack.to_minor(fee.paid_amount)
    if fee.currency.upper() == currency:
        return paystack.to_minor(fee.amount)
    return 0  # Paid before amounts were stored, in another currency: take Paystack's word for it.


def note_failed_refund(event: paystack.ChargeEvent, fee: Fee, request=None) -> Decision:
    """Paystack accepted a refund first and could not finish it, so the money is still here."""
    record_event_issue(
        event, flow=fee.flow, kind=Kind.REFUND_DUE, record=fee.record, request=request,
        detail='Paystack could not finish the refund. The payer still has to get the money back.',
    )
    log_audit_event(
        action='payments.refund.failed', resource_type='payment', resource_id=fee.record, request=request,
        metadata={'reference': event.reference},
    )
    return Decision(False, True, f'Failed refund for {fee.record} recorded.')
