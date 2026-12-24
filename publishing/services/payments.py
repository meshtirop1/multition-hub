"""Author-facing Paystack checkout and settlement for publishing fee invoices (submission fees and APCs)."""

from __future__ import annotations

from accounts.audit import log_audit_event
from django.db import transaction
from django.utils import timezone

from payments import discounts
from payments import paystack as paystack_core
from payments.models import DiscountCode
from payments.receipts import Receipt
from publishing.models import PublishingFeeInvoice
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
        extra_lines=(f'Invoice     : {invoice.invoice_number}', f'Manuscript  : {invoice.manuscript.title[:120]}'),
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
    reference = paystack_core.new_reference('publishing')
    res = paystack_core.initialize_checkout(
        kind='publishing',
        reference=reference,
        email=payer_email,
        amount=invoice.amount,
        currency=invoice.currency,
        callback_url=callback_url,
        metadata={
            'invoice_number': invoice.invoice_number,
            'manuscript_number': invoice.manuscript.manuscript_number,
            'fee_type': invoice.fee_type,
        },
    )
    if res.get('mode') in {'live', 'sandbox'}:
        invoice.paystack_reference = res.get('reference') or reference
        invoice.save(update_fields=['paystack_reference', 'updated_at'])
        res['reference'] = invoice.paystack_reference
    return res


def discount_key(invoice: PublishingFeeInvoice) -> str:
    return f'publishing_invoice:{invoice.invoice_number}'


def apply_discount_code(invoice: PublishingFeeInvoice, raw_code: str, *, payer_user, request=None) -> tuple[bool, str]:
    """Apply a discount code to an unpaid invoice: lower its amount, or waive it for a 100% code."""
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
    return True, message


def handle_charge_event(event: paystack_core.ChargeEvent, request=None) -> tuple[bool, str]:
    """Idempotently apply a verified Paystack event to the publishing invoice that started the checkout."""
    with transaction.atomic():
        invoice = (
            PublishingFeeInvoice.objects.select_for_update()
            .select_related('manuscript')
            .filter(paystack_reference=event.reference)
            .first()
        )
        if not invoice:
            return False, f'No publishing invoice matches Paystack reference {event.reference}.'

        if event.event == 'charge.success':
            if invoice.status == PublishingFeeInvoice.Status.PAID:
                return True, f'Invoice {invoice.invoice_number} already paid (idempotent).'
            if invoice.status != PublishingFeeInvoice.Status.UNPAID:
                return True, f'Invoice {invoice.invoice_number} is {invoice.status}; charge acknowledged without change.'
            ok, why = paystack_core.amount_matches(event, invoice.amount, invoice.currency)
            if not ok:
                log_audit_event(
                    action='publishing.fee.amount_mismatch',
                    resource_type='fee_invoice',
                    resource_id=invoice.invoice_number,
                    request=request,
                    metadata={'reference': event.reference, 'detail': why},
                )
                return False, why
            invoice.status = PublishingFeeInvoice.Status.PAID
            invoice.paid_at = timezone.now()
            invoice.external_reference = event.reference[:120]
            update_fields = ['status', 'paid_at', 'external_reference', 'updated_at']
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
                    'sandbox': event.sandbox,
                    'verified_via_api': event.verified_via_api,
                },
            )
            transaction.on_commit(
                lambda: send_invoice_receipt(invoice, method='Paystack (sandbox)' if event.sandbox else 'Paystack')
            )
            return True, f'Invoice {invoice.invoice_number} paid. Thank you.'

        if event.event == 'refund.processed':
            if invoice.status != PublishingFeeInvoice.Status.PAID:
                return True, f'Refund for {invoice.invoice_number} acknowledged; invoice was {invoice.status}.'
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
            return True, f'Refund recorded for invoice {invoice.invoice_number}.'

        return True, f'Paystack event "{event.event}" acknowledged for {invoice.invoice_number}.'
