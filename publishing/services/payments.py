"""Author-facing Paystack checkout and settlement for publishing fee invoices (submission fees and APCs)."""

from __future__ import annotations

from accounts.audit import log_audit_event
from django.db import transaction
from django.utils import timezone

from payments import discounts, settlement
from payments import paystack as paystack_core
from payments.issues import close_refund_due
from payments.models import DiscountCode, PaymentCheckout
from payments.receipts import Receipt
from publishing.models import PublishingFeeInvoice
from publishing.services import fees
from publishing.services.notifications import notify_user


def send_invoice_receipt(invoice: PublishingFeeInvoice, *, method: str = 'Paystack') -> None:
    """Email + in-app receipt to the submitting author once an invoice is paid."""
    author = invoice.manuscript.submitting_author
    if not author:
        return
    receipt = Receipt(
        description=f'{invoice.get_fee_type_display()} for manuscript {invoice.manuscript.manuscript_number}',
        reference=invoice.external_reference or invoice.invoice_number,
        amount=invoice.amount,
        currency=invoice.currency,
        paid_at=invoice.paid_at,
        method=method,
        payer_name=author.full_name or author.email,
        extra_lines=(
            f'Journal     : {invoice.manuscript.journal.title}',
            f'Invoice     : {invoice.invoice_number}',
            f'Manuscript  : {invoice.manuscript.title[:120]}',
        ),
    )
    notify_user(
        author,
        subject=f'{receipt.subject} (invoice {invoice.invoice_number})',
        body=receipt.as_text(),
        event_type='fee_payment_receipt',
        manuscript=invoice.manuscript,
    )


def start_invoice_checkout(invoice: PublishingFeeInvoice, *, payer_email: str, callback_url: str) -> dict:
    """Begin a Paystack checkout for an unpaid invoice. Returns the shared checkout dict."""
    if not invoice.is_payable:
        return {'mode': 'not_payable', 'error': f'Invoice {invoice.invoice_number} has nothing to pay.'}
    manuscript, journal = invoice.manuscript, invoice.manuscript.journal
    reference = paystack_core.new_reference('publishing', journal.code)
    res = paystack_core.initialize_checkout(
        kind='publishing',
        reference=reference,
        email=payer_email,
        amount=invoice.amount,
        currency=invoice.currency,
        callback_url=callback_url,
        metadata={
            'invoice_number': invoice.invoice_number,
            'manuscript_number': manuscript.manuscript_number,
            'fee_type': invoice.fee_type,
            'journal': journal.code,
        },
        details={
            'Journal': journal.title,
            'Fee': invoice.get_fee_type_display(),
            'Paper number': manuscript.manuscript_number,
            'Invoice': invoice.invoice_number,
        },
    )
    if res.get('mode') in {'live', 'sandbox'}:
        invoice.paystack_reference = res.get('reference') or reference
        invoice.save(update_fields=['paystack_reference', 'updated_at'])
        PaymentCheckout.record_attempt(flow='publishing', record=invoice.invoice_number, reference=invoice.paystack_reference)
        res['reference'] = invoice.paystack_reference
    return res


def discount_key(invoice: PublishingFeeInvoice) -> str:
    return f'publishing_invoice:{invoice.invoice_number}'


def apply_discount_code(invoice: PublishingFeeInvoice, raw_code: str, *, payer_user, request=None) -> tuple[bool, str]:
    """Apply a discount code to an unpaid invoice: lower its amount, or waive it for a 100% code."""
    with transaction.atomic():
        # Locked, so that a payment that arrives now is not overwritten.
        locked = (
            PublishingFeeInvoice.objects.select_for_update(of=('self',)).select_related('manuscript').get(pk=invoice.pk)
        )
        ok, message = _apply_discount_code(locked, raw_code, payer_user=payer_user, request=request)
    invoice.refresh_from_db()
    return ok, message


def _apply_discount_code(invoice: PublishingFeeInvoice, raw_code: str, *, payer_user, request) -> tuple[bool, str]:
    if not invoice.is_payable:
        return False, f'Invoice {invoice.invoice_number} has nothing to pay.'
    manuscript = invoice.manuscript
    try:
        redemption = discounts.redeem(
            raw_code=raw_code,
            scope=DiscountCode.AppliesTo.PUBLISHING_INVOICE,
            target_key=discount_key(invoice),
            target_label=f'Invoice {invoice.invoice_number} ({manuscript.manuscript_number})',
            amount=invoice.amount,
            currency=invoice.currency,
            payer_email=getattr(payer_user, 'email', '') or '',
            payer_user=payer_user,
            restriction=discounts.Restriction(journal_id=manuscript.journal_id),
            request=request,
        )
    except discounts.DiscountError as exc:
        return False, str(exc)
    invoice.amount = redemption.final_amount
    invoice.waiver_reason = discounts.describe(redemption)
    fields = ['amount', 'waiver_reason', 'updated_at']
    if redemption.final_amount <= 0:
        invoice.status = PublishingFeeInvoice.Status.WAIVED
        fields.append('status')
        message = f'Code {redemption.code.code} applied. Invoice {invoice.invoice_number} is waived.'
    else:
        message = f'Code {redemption.code.code} applied: you now pay {invoice.currency} {invoice.amount}.'
    invoice.save(update_fields=fields)
    fees.after_settlement(invoice, request=request)
    return True, message


def _invoice_of(event: paystack_core.ChargeEvent) -> PublishingFeeInvoice | None:
    """
    The invoice this payment is for, locked.

    An author may start a checkout twice and pay the first one. The invoice then remembers only the second
    reference, so the reference that was paid, the list of checkouts and the number we sent along are tried as well.
    """
    invoices = PublishingFeeInvoice.objects.select_for_update(of=('self',)).select_related('manuscript')
    number = PaymentCheckout.record_for(flow='publishing', reference=event.reference) or str(
        (event.metadata or {}).get('invoice_number') or ''
    )
    return (
        invoices.filter(paystack_reference=event.reference).first()
        or invoices.filter(external_reference=event.reference).first()
        or (invoices.filter(invoice_number=number).first() if number else None)
    )


def _as_fee(invoice: PublishingFeeInvoice) -> settlement.Fee:
    Status = PublishingFeeInvoice.Status
    states = {
        Status.UNPAID: settlement.OPEN,
        Status.PAID: settlement.PAID,
        Status.REFUNDED: settlement.REFUNDED,
    }
    return settlement.Fee(
        flow='publishing',
        record=invoice.invoice_number,
        state=states.get(invoice.status, settlement.CLOSED),
        amount=invoice.amount,
        currency=invoice.currency,
        paid_reference=invoice.external_reference,
        paid_amount=invoice.paid_amount,
        paid_currency=invoice.paid_currency,
    )


def handle_charge_event(event: paystack_core.ChargeEvent, request=None) -> tuple[bool, str]:
    """Idempotently apply a verified Paystack event to the publishing invoice that started the checkout."""
    with transaction.atomic():
        invoice = _invoice_of(event)
        if not invoice:
            return False, f'No publishing invoice matches Paystack reference {event.reference}.'

        if event.event == 'charge.success':
            decision = settlement.decide_charge(event, _as_fee(invoice), request)
            if not decision.apply:
                if not decision.ok:
                    log_audit_event(
                        action='publishing.fee.amount_mismatch',
                        resource_type='fee_invoice',
                        resource_id=invoice.invoice_number,
                        request=request,
                        metadata={'reference': event.reference, 'detail': decision.message},
                    )
                return decision.ok, decision.message
            invoice.status = PublishingFeeInvoice.Status.PAID
            invoice.paid_at = timezone.now()
            invoice.external_reference = event.reference[:120]
            update_fields = ['status', 'paid_at', 'external_reference', 'updated_at']
            for name, value in paystack_core.payment_record(event, invoice.currency).items():
                setattr(invoice, name, value)
                update_fields.append(name)
            if event.event_id and not PublishingFeeInvoice.objects.filter(webhook_event_id=event.event_id).exists():
                invoice.webhook_event_id = event.event_id[:140]
                update_fields.append('webhook_event_id')
            invoice.save(update_fields=update_fields)
            log_audit_event(
                action='publishing.fee.paystack_paid',
                resource_type='fee_invoice',
                resource_id=invoice.invoice_number,
                request=request,
                metadata={
                    'reference': event.reference,
                    'amount': str(invoice.amount),
                    'currency': invoice.currency,
                    'exchange_rate': str(invoice.exchange_rate or ''),
                    'sandbox': event.sandbox,
                    'verified_via_api': event.verified_via_api,
                },
            )
            fees.after_settlement(invoice, request=request)
            transaction.on_commit(
                lambda: send_invoice_receipt(invoice, method='Paystack (sandbox)' if event.sandbox else 'Paystack')
            )
            return True, f'Invoice {invoice.invoice_number} paid. Thank you.'

        if event.event == 'refund.processed':
            decision = settlement.decide_refund(event, _as_fee(invoice), request)
            if not decision.apply:
                return decision.ok, decision.message
            invoice.status = PublishingFeeInvoice.Status.REFUNDED
            invoice.refund_reason = invoice.refund_reason or 'Refund processed by Paystack.'
            invoice.save(update_fields=['status', 'refund_reason', 'updated_at'])
            log_audit_event(
                action='publishing.fee.paystack_refunded',
                resource_type='fee_invoice',
                resource_id=invoice.invoice_number,
                request=request,
                metadata={'reference': event.reference},
            )
            close_refund_due(
                flow='publishing', record=invoice.invoice_number, reference=event.reference,
                resolution='Refunded through Paystack.',
            )
            return True, f'Refund recorded for invoice {invoice.invoice_number}.'

        if event.event == 'refund.failed':
            decision = settlement.note_failed_refund(
                event, flow='publishing', record=invoice.invoice_number, request=request
            )
            return decision.ok, decision.message

        return True, f'Paystack event "{event.event}" acknowledged for {invoice.invoice_number}.'
