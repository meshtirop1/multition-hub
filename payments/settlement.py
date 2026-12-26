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
from payments.issues import Kind, close_returned, record_event_issue, record_issue, was_refunded_first
from payments.models import PaymentIssue
from payments.refunds import has_refund, refunded_summary, total_refunded, was_refunded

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


def _money(amount_minor: int | None, currency: str) -> str:
    if amount_minor is None:
        return 'an unknown amount'
    code = (currency or '').upper()
    value = f'{Decimal(amount_minor) / 100:.2f}'
    return f'{code} {value}' if code else value


def refund_before_settlement(
    event: paystack.ChargeEvent, *, flow: str, record: str, request=None
) -> Decision | None:
    """
    Handle a refund known before a fee settles, and a payment arriving after such a refund.

    On ``refund.processed`` for an unsettled fee, records a finance issue once and changes nothing.
    On ``charge.success`` when a refund is already known for the reference, never settles: a full refund
    is ignored, and a partial refund keeps the fee open and updates the single finance issue with both
    the paid and refunded amounts. Returns ``None`` when no earlier refund is involved.
    """
    if event.event == 'refund.processed':
        total_refunded(event)
        record_event_issue(
            event, flow=flow, kind=Kind.REFUND_FIRST, record=record, request=request,
            detail='Paystack refunded a payment that was never recorded here. Nothing changed.',
        )
        return Decision(False, True, f'Refund for {record} acknowledged; no payment was recorded.')

    if event.event != 'charge.success':
        return None
    if not has_refund(event.reference) and not was_refunded_first(flow=flow, reference=event.reference):
        return None
    if was_refunded(event):
        record_event_issue(
            event, flow=flow, kind=Kind.REFUND_FIRST, record=record, request=request,
            detail='Paystack refunded a payment that was never recorded here. Nothing changed.',
        )
        return Decision(False, True, f'Payment {event.reference} was already refunded, so it was not counted.')

    paid_text = _money(event.amount_minor, event.currency)
    refunded_text = refunded_summary(event.reference) or 'a part of it'
    detail = (
        f'Paystack paid {paid_text} after refunding {refunded_text}. '
        'The fee stays open for finance to check.'
    )
    paid_amount = None if event.amount_minor is None else Decimal(event.amount_minor) / 100
    paid_currency = (event.currency or '').upper()[:8]
    issue, created = PaymentIssue.objects.get_or_create(
        flow=flow, kind=Kind.REFUND_FIRST, record=record[:48], reference=(event.reference or '')[:140],
        defaults={'amount': paid_amount, 'currency': paid_currency, 'detail': detail},
    )
    if created:
        log_audit_event(
            action='payments.issue.recorded',
            resource_type='payment_issue',
            resource_id=str(issue.pk),
            request=request,
            metadata={'flow': flow, 'kind': Kind.REFUND_FIRST, 'record': record, 'reference': event.reference, 'detail': detail},
        )
    elif issue.detail != detail:
        issue.amount = paid_amount
        issue.currency = paid_currency
        issue.detail = detail
        update_fields = ['amount', 'currency', 'detail']
        if issue.resolved_at is not None:
            issue.resolved_at = None
            issue.resolved_by = None
            issue.resolution = ''
            update_fields += ['resolved_at', 'resolved_by', 'resolution']
        issue.save(update_fields=update_fields)
        log_audit_event(
            action='payments.issue.recorded',
            resource_type='payment_issue',
            resource_id=str(issue.pk),
            request=request,
            metadata={'flow': flow, 'kind': Kind.REFUND_FIRST, 'record': record, 'reference': event.reference, 'detail': detail},
        )
    return Decision(
        False, True, f'Payment {event.reference} was partly refunded before it settled, so {record} stays open for finance.'
    )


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
    if held := refund_before_settlement(event, flow=fee.flow, record=fee.record, request=request):
        return held
    ok, why = paystack.amount_matches(event, fee.amount, fee.currency)
    if not ok:
        note(Kind.MISMATCH, f'{why} The fee stays open.')
        return Decision(False, False, why)
    extra = paystack.overpaid_by(event, fee.amount, fee.currency)
    if extra > 0:
        record_issue(  # The amount is what has to go back, not the whole payment.
            flow=fee.flow, kind=Kind.OVERPAID, record=fee.record, reference=event.reference, amount=extra,
            currency=event.currency, request=request,
            detail=f'{event.currency} {extra:.2f} more than the fee was paid. Refund the difference.',
        )
    return Decision(True, True, '')


def decide_refund(event: paystack.ChargeEvent, fee: Fee, request=None) -> Decision:
    """Whether a refund that Paystack finished closes the fee as refunded."""
    refunded = total_refunded(event)

    def close(*kinds):
        return close_returned(event, refunded, flow=fee.flow, record=fee.record, kinds=kinds)

    if fee.paid_reference != event.reference and close(Kind.DUPLICATE, Kind.LATE, Kind.MISMATCH, Kind.REFUND_DUE):
        return Decision(False, True, f'Refund of payment {event.reference} recorded. {fee.record} did not change.')
    if fee.state == REFUNDED:
        close(Kind.REFUND_DUE)
        return Decision(False, True, f'Refund for {fee.record} acknowledged; it was refunded already.')
    if fee.state == PAID and fee.paid_reference and fee.paid_reference != event.reference:
        return Decision(False, True, f'Refund acknowledged; {fee.record} was paid with another payment.')
    if fee.state != PAID:
        return refund_before_settlement(event, flow=fee.flow, record=fee.record, request=request)
    if refunded is not None and refunded < _paid_minor(fee, event):
        close(Kind.OVERPAID, Kind.REFUND_DUE)
        if refunded <= _extra_minor(fee, event):
            return Decision(False, True, f'{fee.record} was paid with too much, and money of that went back.')
        record_event_issue(
            event, flow=fee.flow, kind=Kind.PARTLY_REFUNDED, record=fee.record, request=request,
            detail='Only a part was refunded, so the fee still counts as paid.',
        )
        return Decision(False, True, f'Partial refund for {fee.record} recorded; it still counts as paid.')
    PaymentIssue.objects.filter(
        flow=fee.flow, record=fee.record, reference=event.reference, resolved_at__isnull=True,
        kind__in=(Kind.PARTLY_REFUNDED, Kind.OVERPAID),
    ).update(resolved_at=timezone.now(), resolution='Paystack refunded the rest.')
    return Decision(True, True, '')


def why_not_refunded(fee: Fee, *, reference: str, event_id: str, amount, currency: str) -> str:
    """
    For the older signed fee messages: why a refund does not close a paid fee, or nothing when it does.

    The refund must name the payment that settled the fee and cover all of it. Everything else is written down for
    finance. A message without an amount means the whole payment, as it does for Paystack.
    """
    currency = (currency or fee.paid_currency or fee.currency).upper()
    try:
        value = None if amount is None else Decimal(str(amount)).quantize(Decimal('0.01'))
        readable = value is None or value.is_finite()
    except ArithmeticError:
        readable = False
    value = value if readable else None
    if not fee.paid_reference or reference != fee.paid_reference:
        kind, key = Kind.REFUND_FIRST, reference or event_id
        why = f'The refund is for {reference or "a payment without a name"}, not for the payment that settled the fee.'
    else:
        whole = {fee.currency.upper(): fee.amount}
        if fee.paid_amount is not None:
            whole[fee.paid_currency.upper()] = fee.paid_amount
        if amount is None or (readable and currency in whole and value >= whole[currency]):
            return ''
        # Each part is a message of its own, so finance sees all of them.
        kind, key = Kind.PARTLY_REFUNDED, event_id
        why = f'The refund of payment {reference} does not cover all of it.'
    why = f'{why} The fee still counts as paid.'
    record_issue(
        flow=fee.flow, kind=kind, record=fee.record, reference=key, amount=value, currency=currency, detail=why,
    )
    return why


def paid_minor_for(
    event: paystack.ChargeEvent,
    *,
    amount: Decimal,
    currency: str,
    paid_amount: Decimal | None = None,
    paid_currency: str = '',
) -> int:
    """The settled amount in minor units of ``event.currency``, or 0 when no amount in that currency is known."""
    target = (event.currency or paid_currency or currency).upper()
    if paid_amount is not None and (paid_currency or '').upper() == target:
        return paystack.to_minor(paid_amount)
    if (currency or '').upper() == target:
        return paystack.to_minor(amount)
    return 0  # Paid before amounts were stored, in another currency: take Paystack's word for it.


def _paid_minor(fee: Fee, event: paystack.ChargeEvent) -> int:
    return paid_minor_for(
        event, amount=fee.amount, currency=fee.currency, paid_amount=fee.paid_amount, paid_currency=fee.paid_currency
    )


def _extra_minor(fee: Fee, event: paystack.ChargeEvent) -> int:
    """How much more than the price came with this payment, in the currency of the refund."""
    issue = PaymentIssue.objects.filter(
        flow=fee.flow, record=fee.record, reference=event.reference, kind=Kind.OVERPAID, currency=event.currency,
    ).first()  # Also when it is closed: Paystack repeats its messages.
    return paystack.to_minor(issue.amount or 0) if issue else 0


def note_failed_refund(event: paystack.ChargeEvent, *, flow: str, record: str, request=None) -> Decision:
    """
    Paystack accepted a refund first and could not finish it, so the money is still here.

    This can be the payment of the fee, or a second or late payment that never settled anything. The issue may have
    been closed when the refund was accepted, so it is opened again.
    """
    issue = record_event_issue(
        event, flow=flow, kind=Kind.REFUND_DUE, record=record, request=request,
        detail='Paystack could not finish the refund. The payer still has to get the money back.',
    )
    PaymentIssue.objects.filter(pk=issue.pk, resolved_at__isnull=False).update(
        resolved_at=None, resolved_by=None, resolution='',
        detail='Paystack could not finish the refund after all. The payer still has to get the money back.',
    )
    log_audit_event(
        action='payments.refund.failed', resource_type='payment', resource_id=record, request=request,
        metadata={'flow': flow, 'reference': event.reference},
    )
    return Decision(False, True, f'Failed refund for {record} recorded.')
