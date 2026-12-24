"""Paystack checkout and settlement for internship application processing fees."""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from accounts.audit import log_audit_event
from internships.models import InternshipApplication
from payments import discounts
from payments import paystack as paystack_core
from payments.models import DiscountCode
from payments.receipts import Receipt

def send_application_fee_receipt(app: InternshipApplication) -> None:
    """Email + in-app receipt to the applicant once their application fee is paid or verified."""
    from internships.services.workflows import notify_ims_user

    receipt = Receipt(
        description=f'Internship application fee ({app.opportunity.title})',
        reference=app.payment_reference or app.application_number,
        amount=app.fee_amount,
        currency=app.fee_currency,
        paid_at=app.paid_at,
        method=app.payment_method or 'Paystack',
        payer_name=app.full_legal_name,
        extra_lines=(f'Application : {app.application_number}',),
    )
    notify_ims_user(
        recipient=app.applicant,
        event_type='application_fee_receipt',
        subject=f'{receipt.subject} (application {app.application_number})',
        body=receipt.as_text(),
        target_url=f'/internships/portal/applicant/applications/{app.application_number}/',
        dedup_key=f'fee-receipt:{app.application_number}:{app.payment_reference}'[:140],
    )


PAYABLE_STATUSES = {
    InternshipApplication.FeeStatus.UNPAID,
    InternshipApplication.FeeStatus.PENDING_VERIFICATION,
}


def start_application_fee_checkout(app: InternshipApplication, *, callback_url: str) -> dict:
    """Begin a Paystack checkout for an application fee that is still owed."""
    if app.is_fee_cleared or app.fee_status not in PAYABLE_STATUSES:
        return {'mode': 'not_payable', 'error': 'No application fee is due.'}
    reference = paystack_core.new_reference('internships')
    res = paystack_core.initialize_checkout(
        kind='internships',
        reference=reference,
        email=app.email or app.applicant.email,
        amount=app.fee_amount,
        currency=app.fee_currency,
        callback_url=callback_url,
        metadata={
            'application_number': app.application_number,
            'opportunity': app.opportunity.reference_number,
        },
    )
    if res.get('mode') in {'live', 'sandbox'}:
        app.paystack_reference = res.get('reference') or reference
        app.save(update_fields=['paystack_reference', 'updated_at'])
        res['reference'] = app.paystack_reference
    return res


def discount_key(app: InternshipApplication) -> str:
    return f'internship_application:{app.application_number}'


def apply_discount_code(app: InternshipApplication, raw_code: str, *, request=None) -> tuple[bool, str]:
    """Apply a discount code to an owed application fee: lower the fee, or waive it for a 100% code."""
    if app.is_fee_cleared or app.fee_status not in PAYABLE_STATUSES:
        return False, 'Your application fee is already settled.'
    try:
        redemption = discounts.redeem(
            raw_code=raw_code,
            scope=DiscountCode.AppliesTo.INTERNSHIP_APPLICATION,
            target_key=discount_key(app),
            target_label=f'Application {app.application_number} ({app.opportunity.title})',
            amount=app.fee_amount,
            currency=app.fee_currency,
            payer_email=app.email or app.applicant.email,
            payer_user=app.applicant,
            restriction=discounts.Restriction(internship_opportunity_id=app.opportunity_id),
            request=request,
        )
    except discounts.DiscountError as exc:
        return False, str(exc)
    note = discounts.describe(redemption)
    app.fee_amount = redemption.final_amount
    fields = ['fee_amount', 'updated_at']
    if redemption.final_amount <= 0:
        app.fee_status = InternshipApplication.FeeStatus.WAIVED
        app.fee_waiver_reason = note
        app.payment_method = 'Discount code'
        fields += ['fee_status', 'fee_waiver_reason', 'payment_method']
        message = f'Code {redemption.code.code} applied. Your application fee is waived.'
    else:
        message = f'Code {redemption.code.code} applied: you now pay {app.fee_currency} {app.fee_amount}.'
    app.save(update_fields=fields)
    return True, message


def handle_charge_event(event: paystack_core.ChargeEvent, request=None) -> tuple[bool, str]:
    """Idempotently apply a verified Paystack event to the internship application that started the checkout."""
    with transaction.atomic():
        app = (
            InternshipApplication.objects.select_for_update()
            .filter(paystack_reference=event.reference)
            .first()
        )
        if not app:
            return False, f'No internship application matches Paystack reference {event.reference}.'

        if event.event == 'charge.success':
            if app.fee_status == InternshipApplication.FeeStatus.PAID and app.payment_reference == event.reference:
                return True, f'Application fee for {app.application_number} already paid (idempotent).'
            if app.fee_status not in PAYABLE_STATUSES:
                return True, f'Application {app.application_number} fee is {app.fee_status}; charge acknowledged without change.'
            ok, why = paystack_core.amount_matches(event, app.fee_amount, app.fee_currency)
            if not ok:
                log_audit_event(
                    action='internships.fee.amount_mismatch',
                    resource_type='internship_application',
                    resource_id=app.application_number,
                    request=request,
                    metadata={'reference': event.reference, 'detail': why},
                )
                return False, why
            app.fee_status = InternshipApplication.FeeStatus.PAID
            app.paid_at = timezone.now()
            app.payment_reference = event.reference[:140]
            app.payment_method = 'Paystack (sandbox)' if event.sandbox else 'Paystack'
            app.fee_webhook_event_id = event.event_id[:120]
            app.save(
                update_fields=[
                    'fee_status',
                    'paid_at',
                    'payment_reference',
                    'payment_method',
                    'fee_webhook_event_id',
                    'updated_at',
                ]
            )
            log_audit_event(
                action='internships.fee.paystack_paid',
                resource_type='internship_application',
                resource_id=app.application_number,
                request=request,
                metadata={
                    'reference': event.reference,
                    'amount': str(app.fee_amount),
                    'currency': app.fee_currency,
                    'sandbox': event.sandbox,
                    'verified_via_api': event.verified_via_api,
                },
            )
            transaction.on_commit(lambda: send_application_fee_receipt(app))
            return True, f'Application fee for {app.application_number} paid. Thank you.'

        if event.event == 'refund.processed':
            if app.fee_status != InternshipApplication.FeeStatus.PAID:
                return True, f'Refund for {app.application_number} acknowledged; fee was {app.fee_status}.'
            app.fee_status = InternshipApplication.FeeStatus.REFUNDED
            app.save(update_fields=['fee_status', 'updated_at'])
            log_audit_event(
                action='internships.fee.paystack_refunded',
                resource_type='internship_application',
                resource_id=app.application_number,
                request=request,
                metadata={'reference': event.reference},
            )
            return True, f'Refund recorded for application {app.application_number}.'

        return True, f'Paystack event "{event.event}" acknowledged for {app.application_number}.'
