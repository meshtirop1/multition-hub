"""
Step 7: accepted milestones are billed and paid.

Checkout, webhooks, reconciliation, discount codes, receipts and the ledger are the shared ones in
``payments``. This module only knows which invoice a payment belongs to.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.utils import timezone

from accounts.audit import log_audit_event
from payments import discounts, paystack, settlement
from payments.issues import close_returned
from payments.models import DiscountCode
from payments.receipts import Receipt
from payments.refunds import refunded_summary, total_refunded, was_refunded
from services.access_rules import CLIENT_MONEY, MANAGE_INVOICES, need, step
from services.models import Milestone, ServiceCheckout, ServiceInvoice, ServiceInvoiceLine
from services.notifications import record, tell_client, tell_staff
from services.requests import lock
from services.states import StepRefused, move

Status = ServiceInvoice.Status
Kind = ServiceInvoiceLine.Kind

UNMATCHED = (
    'Your payment arrived, but it does not match this invoice. Please do not pay again. '
    'Our finance team has been told and will look at it.'
)


def raise_invoice(milestone: Milestone, *, by, request=None) -> ServiceInvoice | None:
    """Bill one accepted milestone at the agreed price. A milestone without a price has no invoice."""
    if milestone.status != Milestone.Status.ACCEPTED:
        raise StepRefused('Only an accepted milestone can be billed.')
    if milestone.amount <= 0:
        return None
    engagement = milestone.engagement
    service_request = engagement.request
    if milestone.invoices.exclude(status__in=ServiceInvoice.REISSUABLE).exists():
        raise StepRefused('This milestone already has an invoice.')
    invoice = ServiceInvoice.objects.create(
        engagement=engagement,
        milestone=milestone,
        billed_to=service_request.organization.name,
        currency=engagement.currency,
        total=milestone.amount,
        due_on=timezone.localdate() + timedelta(days=engagement.payment_days),
    )
    ServiceInvoiceLine.objects.create(
        invoice=invoice,
        kind=Kind.MILESTONE,
        description=f'Milestone {milestone.position}: {milestone.title}',
        amount=milestone.amount,
    )
    _record('invoice_issued', invoice, by=by, request=request, total=str(invoice.total), currency=invoice.currency)
    tell_client(service_request, 'New invoice', 'There is a new invoice for you.', action=CLIENT_MONEY)
    return invoice


def _record(step_name: str, invoice: ServiceInvoice, *, by=None, request=None, **details) -> None:
    record(step_name, invoice.engagement.request, by=by, request=request, invoice=invoice.number, **details)


def _locked(**lookup) -> ServiceInvoice | None:
    return (
        ServiceInvoice.objects.select_for_update(of=('self',))
        .select_related('engagement__request__division', 'milestone')
        .filter(**lookup)
        .first()
    )


def may_reissue(invoice: ServiceInvoice) -> bool:
    """Whether a new invoice can be made for this invoice's milestone."""
    return (
        invoice.status in ServiceInvoice.REISSUABLE
        and not invoice.milestone.invoices.exclude(status__in=ServiceInvoice.REISSUABLE).exists()
    )


@step
def reissue(invoice: ServiceInvoice, *, by, request=None) -> ServiceInvoice | None:
    """A new invoice for a milestone whose invoice was cancelled or refunded."""
    need(by, MANAGE_INVOICES, invoice, request=request)
    lock(invoice.engagement.request)  # A milestone can have several closed invoices, so one of them is not enough.
    invoice = _locked(pk=invoice.pk)
    if invoice.status not in ServiceInvoice.REISSUABLE:
        raise StepRefused('Only a cancelled or refunded invoice can be replaced.')
    milestone = invoice.milestone
    milestone.engagement = invoice.engagement
    return raise_invoice(milestone, by=by, request=request)


# ------------------------------------------------------------------------------ discount


def discount_key(invoice: ServiceInvoice) -> str:
    return f'service_invoice:{invoice.number}'


def _payable(invoice: ServiceInvoice) -> None:
    if not invoice.is_payable:
        raise StepRefused(f'Invoice {invoice.number} has nothing to pay.')
    if invoice.has_unmatched_payment:
        raise StepRefused(UNMATCHED)


@step
def apply_discount(invoice: ServiceInvoice, raw_code: str, *, by, request=None) -> str:
    """Take a discount code. It becomes a line of its own, so the lines still add up to the total."""
    need(by, CLIENT_MONEY, invoice, request=request)
    invoice = _locked(pk=invoice.pk)
    _payable(invoice)
    redemption = discounts.redeem(
        raw_code=raw_code,
        scope=DiscountCode.AppliesTo.SERVICE_INVOICE,
        target_key=discount_key(invoice),
        target_label=f'Invoice {invoice.number}',
        amount=invoice.total,
        currency=invoice.currency,
        payer_email=by.email,
        payer_user=by,
        request=request,
    )
    ServiceInvoiceLine.objects.create(
        invoice=invoice,
        kind=Kind.DISCOUNT,
        description=f'Discount code {redemption.code.code} ({redemption.percent_off}% off)',
        amount=-redemption.discount_amount,
    )
    invoice.total = redemption.final_amount
    invoice.save(update_fields=['total', 'updated_at'])
    if invoice.total <= 0:
        move(invoice, Status.WAIVED, note=discounts.describe(redemption))
        return f'Code {redemption.code.code} applied. There is nothing left to pay on invoice {invoice.number}.'
    return f'Code {redemption.code.code} applied: you now pay {invoice.currency} {invoice.total}.'


# ------------------------------------------------------------------------------ paying


def start_checkout(invoice: ServiceInvoice, *, by, callback_url: str, request=None) -> dict:
    """
    Begin a Paystack checkout. Returns the dictionary of ``paystack.initialize_checkout``.

    No transaction is held open while Paystack answers.
    """
    need(by, CLIENT_MONEY, invoice, request=request)
    invoice = ServiceInvoice.objects.get(pk=invoice.pk)
    _payable(invoice)
    result = paystack.initialize_checkout(
        kind='services',
        reference=paystack.new_reference('services'),
        email=by.email,
        amount=invoice.total,
        currency=invoice.currency,
        callback_url=callback_url,
        metadata={'invoice_number': invoice.number},
        details={'Invoice': invoice.number},
    )
    if result['mode'] in ('live', 'sandbox'):
        ServiceCheckout.objects.create(invoice=invoice, reference=result['reference'], amount=invoice.total)
        _record('checkout_started', invoice, by=by, request=request, payment=result['reference'])
    return result


def is_own_checkout(invoice: ServiceInvoice, reference: str) -> bool:
    return bool(reference) and invoice.checkouts.filter(reference=reference).exists()


def _paid_money(event: paystack.ChargeEvent) -> dict:
    """What was really charged, and the rate that was used if the price was in another currency."""
    paid = {'paid_amount': Decimal(event.amount_minor) / 100, 'paid_currency': event.currency.upper()[:3]}
    try:
        rate = Decimal(str((event.metadata or {})['fx_rate']))
        if rate.is_finite() and 0 < rate < 10**7:
            paid['exchange_rate'] = rate.quantize(Decimal('0.000001'))
    except (KeyError, InvalidOperation):
        pass
    return paid


@transaction.atomic
def handle_charge_event(event: paystack.ChargeEvent, request=None) -> tuple[bool, str]:
    """Called by the shared payments code with a verified event. Safe to call again with the same event."""
    started = ServiceCheckout.objects.filter(reference=event.reference).only('invoice_id').first()
    if started is None:
        return False, f'No service invoice matches Paystack reference {event.reference}.'
    invoice = _locked(pk=started.invoice_id)
    checkout = ServiceCheckout.objects.get(pk=started.pk)  # Read again, now that nobody else can change it.
    if event.event == 'charge.success':
        return _charged(invoice, checkout, event, request)
    if event.event == 'refund.processed':
        return _refunded(invoice, checkout, event, request)
    if event.event == 'refund.failed':
        failed = settlement.note_failed_refund(event, flow='services', record=invoice.number, request=request)
        _tell_finance_once(
            invoice, event, request, 'refund_failed', 'Refund not finished',
            'Paystack could not finish a refund. The client still has to get the money back.',
        )
        return failed.ok, failed.message
    return True, f'Paystack event "{event.event}" acknowledged for {invoice.number}.'


def _charged(invoice, checkout, event, request) -> tuple[bool, str]:
    if invoice.status != Status.ISSUED:
        if invoice.payment_reference == event.reference:
            return True, f'Invoice {invoice.number} is already settled.'
        # Two open browser tabs, or a payment that arrived after the invoice was cancelled.
        _tell_finance_once(invoice, event, request, 'unexpected_payment', 'Payment to check', (
            'A payment arrived for an invoice that was already settled or cancelled. It probably has to be refunded.'
        ))
        return True, f'Invoice {invoice.number} was already closed. Our finance team will look at this payment.'
    if held := settlement.refund_before_settlement(event, flow='services', record=invoice.number, request=request):
        if not was_refunded(event):
            _tell_finance_once(
                invoice, event, request, 'refund_before_payment', 'Payment after a refund',
                'A payment arrived after part of it had already been refunded. The invoice stays open for finance to check.',
                refunded=refunded_summary(event.reference),
            )
        return held.ok, held.message
    fits, why = paystack.amount_matches(event, invoice.total, invoice.currency)
    if not fits:
        first = _tell_finance_once(invoice, event, request, 'payment_mismatch', 'Payment does not match', (
            'A payment does not match the amount or the currency of its invoice.'
        ), why=why)
        if first:  # A repeated message must not close the invoice again after a refund.
            checkout.unmatched_minor = event.amount_minor or 0
            checkout.save(update_fields=['unmatched_minor'])
            tell_client(
                invoice.engagement.request, 'Payment does not match', f'About an invoice: {UNMATCHED}',
                action=CLIENT_MONEY,
            )
        return False, UNMATCHED
    method = ServiceInvoice.Method.SANDBOX if event.sandbox else ServiceInvoice.Method.PAYSTACK
    move(
        invoice, Status.PAID, paid_at=timezone.now(), payment_method=method, payment_reference=event.reference[:80],
        **_paid_money(event),
    )
    _record(
        'invoice_paid', invoice, request=request, payment=event.reference, paid=str(invoice.paid_amount),
        currency=invoice.paid_currency, sandbox=event.sandbox, verified_via_api=event.verified_via_api,
    )
    _tell_paid(invoice)
    extra = paystack.overpaid_by(event, invoice.total, invoice.currency)
    if extra > 0:
        _tell_finance_once(invoice, event, request, 'overpaid', 'Paid too much', (
            'A client paid more than the invoice total. The invoice is paid. Please look at the difference.'
        ), difference=f'{extra:.2f}', overpaid_currency=(event.currency or '').upper())
        return True, (
            f'Invoice {invoice.number} is paid. You paid more than the invoice total. '
            'Our finance team has been told about the difference.'
        )
    return True, f'Invoice {invoice.number} is paid. Thank you.'


def _known_extra_payment(reference: str) -> bool:
    from accounts.models import AuditEvent

    return AuditEvent.objects.filter(
        action__in=('services.payment_mismatch', 'services.unexpected_payment'),
        resource_type='service_payment',
        resource_id=reference,
    ).exists()


def _refunded(invoice, checkout, event, request) -> tuple[bool, str]:
    refunded = total_refunded(event)
    close_returned(event, refunded, flow='services', record=invoice.number, kinds=(settlement.Kind.REFUND_DUE,))
    if invoice.status == Status.REFUNDED and invoice.payment_reference == event.reference:
        return True, f'Refund already recorded for invoice {invoice.number}.'
    if invoice.status == Status.PAID and invoice.payment_reference != event.reference:
        _record('extra_payment_refunded', invoice, request=request, payment=event.reference)
        return True, f'Refund noted. Invoice {invoice.number} stays as it is.'
    if invoice.status != Status.PAID:
        if checkout.unmatched_minor is not None:
            if refunded is None or refunded >= checkout.unmatched_minor:
                checkout.unmatched_minor = None  # All of it went back, so the client can pay again.
                checkout.save(update_fields=['unmatched_minor'])
            _record('extra_payment_refunded', invoice, request=request, payment=event.reference)
            return True, f'Refund noted. Invoice {invoice.number} stays as it is.'
        if _known_extra_payment(event.reference):
            _record('extra_payment_refunded', invoice, request=request, payment=event.reference)
            return True, f'Refund noted. Invoice {invoice.number} stays as it is.'
        held = settlement.refund_before_settlement(event, flow='services', record=invoice.number, request=request)
        _tell_finance_once(
            invoice, event, request, 'refund_first', 'Refund without a payment',
            'Paystack refunded a payment that was never recorded here. The invoice did not change.',
        )
        return held.ok, held.message
    paid_minor = settlement.paid_minor_for(
        event, amount=invoice.total, currency=invoice.currency,
        paid_amount=invoice.paid_amount, paid_currency=invoice.paid_currency,
    )
    if refunded is not None and refunded < paid_minor:
        _tell_finance_once(invoice, event, request, 'partial_refund', 'Partial refund', (
            'A part of a payment was refunded. The invoice stays paid.'
        ))
        return True, f'Partial refund noted. Invoice {invoice.number} stays paid.'
    move(invoice, Status.REFUNDED, note='Refunded through Paystack.')
    _record('invoice_refunded', invoice, request=request, payment=event.reference)
    return True, f'Refund recorded for invoice {invoice.number}.'


def _tell_finance_once(invoice, event, request, step_name: str, subject: str, text: str, **details) -> bool:
    """Paystack repeats its messages. People hear about each payment once. Says whether this was the first time."""
    from accounts.models import AuditEvent

    known = AuditEvent.objects.filter(
        action=f'services.{step_name}', resource_id=event.reference, resource_type='service_payment'
    ).exists()
    if known:
        return False
    log_audit_event(
        action=f'services.{step_name}', resource_type='service_payment', resource_id=event.reference, request=request,
        metadata={'invoice': invoice.number, 'amount_minor': event.amount_minor, 'currency': event.currency, **details},
    )
    _tell_finance(invoice, subject, text)
    return True


def _tell_finance(invoice, subject: str, text: str) -> None:
    from django.urls import reverse

    tell_staff(
        invoice.engagement.request, MANAGE_INVOICES, subject, text,
        path=reverse('services:invoice', kwargs={'pk': invoice.pk}),
    )


def _tell_paid(invoice) -> None:
    tell_client(
        invoice.engagement.request, 'Payment received', 'Thank you. We received your payment. The receipt is online.',
        action=CLIENT_MONEY,
    )
    _tell_finance(invoice, 'Invoice paid', 'An invoice was paid.')


@step
def record_bank_payment(invoice: ServiceInvoice, *, bank_reference: str, by, request=None) -> ServiceInvoice:
    """Finance saw the whole amount on the bank account."""
    need(by, MANAGE_INVOICES, invoice, request=request)
    reference = (bank_reference or '').strip()
    if not reference:
        raise StepRefused('Write the reference from the bank statement.')
    if len(reference) > 80:
        raise StepRefused('The bank reference can be at most 80 characters long.')
    invoice = _locked(pk=invoice.pk)
    if (
        ServiceInvoice.objects.filter(
            payment_method=ServiceInvoice.Method.BANK,
            payment_reference__iexact=reference,
        )
        .exclude(pk=invoice.pk)
        .exists()
    ):
        raise StepRefused('This bank reference was already used for another invoice.')
    try:
        with transaction.atomic():
            move(
                invoice, Status.PAID, paid_at=timezone.now(), payment_method=ServiceInvoice.Method.BANK,
                payment_reference=reference, paid_amount=invoice.total, paid_currency=invoice.currency, settled_by=by,
            )
    except IntegrityError:
        raise StepRefused('This bank reference was already used for another invoice.') from None
    _record('invoice_paid_by_bank', invoice, by=by, request=request, total=str(invoice.total))
    _tell_paid(invoice)
    return invoice


@step
def void_invoice(invoice: ServiceInvoice, *, reason: str, by, request=None) -> ServiceInvoice:
    """Cancel an unpaid invoice. It stays in the list with its reason."""
    need(by, MANAGE_INVOICES, invoice, request=request)
    invoice = _locked(pk=invoice.pk)
    move(invoice, Status.VOID, note=reason, settled_by=by)
    discounts.release(discount_key(invoice), actor=by, request=request)
    _record('invoice_cancelled', invoice, by=by, request=request)
    tell_client(
        invoice.engagement.request, 'Invoice cancelled', 'We cancelled an invoice. You do not have to pay it.',
        action=CLIENT_MONEY,
    )
    return invoice


def receipt_text(invoice: ServiceInvoice) -> str:
    """The receipt of a paid invoice, in the wording every other payment uses."""
    lines = [f'Invoice     : {invoice.number}']
    lines += [f'  {line.description}: {invoice.currency} {line.amount:,.2f}' for line in invoice.lines.all()]
    if invoice.paid_currency and invoice.paid_currency != invoice.currency:
        lines.append(f'Charged     : {invoice.paid_currency} {invoice.paid_amount:,.2f}')
    return Receipt(
        description=f'{invoice.milestone.title} ({invoice.engagement.request.reference})',
        reference=invoice.payment_reference or invoice.number,
        amount=invoice.total,
        currency=invoice.currency,
        paid_at=invoice.paid_at,
        method=invoice.get_payment_method_display(),
        payer_name=invoice.billed_to,
        extra_lines=tuple(lines),
    ).as_text()
