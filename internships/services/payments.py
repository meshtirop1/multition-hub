"""Paystack checkout and settlement for internship application processing fees."""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from accounts.audit import log_audit_event
from internships.models import InternshipApplication
from internships.services import fees
from payments import discounts, settlement
from payments import paystack as paystack_core
from payments.issues import close_refund_due
from payments.models import DiscountCode, PaymentCheckout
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



def start_application_fee_checkout(app: InternshipApplication, *, callback_url: str) -> dict:
    """Begin a Paystack checkout for an application fee that is still owed."""
    if not app.is_fee_payable:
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
        details={
            'Internship': app.opportunity.title,
            'Fee': 'Application fee',
            'Application': app.application_number,
        },
    )
    if res.get('mode') in {'live', 'sandbox'}:
        app.paystack_reference = res.get('reference') or reference
        app.save(update_fields=['paystack_reference', 'updated_at'])
        PaymentCheckout.record_attempt(flow='internships', record=app.application_number, reference=app.paystack_reference)
        res['reference'] = app.paystack_reference
    return res


def discount_key(app: InternshipApplication) -> str:
    return f'internship_application:{app.application_number}'


def apply_discount_code(app: InternshipApplication, raw_code: str, *, request=None) -> tuple[bool, str]:
    """Apply a discount code to an owed application fee: lower the fee, or waive it for a 100% code."""
    with transaction.atomic():
        # Locked, so that a payment that arrives now is not overwritten.
        locked = (
            InternshipApplication.objects.select_for_update(of=('self',))
            .select_related('opportunity', 'applicant')
            .get(pk=app.pk)
        )
        ok, message = _apply_discount_code(locked, raw_code, request=request)
    app.refresh_from_db()
    return ok, message


def _apply_discount_code(app: InternshipApplication, raw_code: str, *, request) -> tuple[bool, str]:
    if not app.is_fee_payable:
        return False, 'No application fee is due.'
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
    fees.after_settlement(app, request=request)
    return True, message


def _application_of(event: paystack_core.ChargeEvent) -> InternshipApplication | None:
    """
    The application this payment is for, locked. Somebody may start two checkouts and pay the first one, so the
    reference that was paid, the list of checkouts and the number we sent along are tried after the last reference.
    """
    applications = InternshipApplication.objects.select_for_update(of=('self',)).select_related(
        'opportunity', 'applicant'
    )
    number = PaymentCheckout.record_for(flow='internships', reference=event.reference) or str(
        (event.metadata or {}).get('application_number') or ''
    )
    return (
        applications.filter(paystack_reference=event.reference).first()
        or applications.filter(payment_reference=event.reference, fee_status__in=SETTLED_STATUSES).first()
        or (applications.filter(application_number=number).first() if number else None)
    )


# A payment reference that an applicant typed in counts only once the payment was confirmed.
SETTLED_STATUSES = (InternshipApplication.FeeStatus.PAID, InternshipApplication.FeeStatus.REFUNDED)


def as_fee(app: InternshipApplication) -> settlement.Fee:
    states = {
        InternshipApplication.FeeStatus.PAID: settlement.PAID,
        InternshipApplication.FeeStatus.REFUNDED: settlement.REFUNDED,
    }
    return settlement.Fee(
        flow='internships',
        record=app.application_number,
        state=settlement.OPEN if app.accepts_payment else states.get(app.fee_status, settlement.CLOSED),
        amount=app.fee_amount,
        currency=app.fee_currency,
        paid_reference=app.payment_reference if app.fee_status in SETTLED_STATUSES else '',
        paid_amount=app.paid_amount,
        paid_currency=app.paid_currency,
    )


def handle_charge_event(event: paystack_core.ChargeEvent, request=None) -> tuple[bool, str]:
    """Idempotently apply a verified Paystack event to the internship application that started the checkout."""
    with transaction.atomic():
        app = _application_of(event)
        if not app:
            return False, f'No internship application matches Paystack reference {event.reference}.'

        if event.event == 'charge.success':
            decision = settlement.decide_charge(event, as_fee(app), request)
            if not decision.apply:
                if not decision.ok:
                    log_audit_event(
                        action='internships.fee.amount_mismatch',
                        resource_type='internship_application',
                        resource_id=app.application_number,
                        request=request,
                        metadata={'reference': event.reference, 'detail': decision.message},
                    )
                return decision.ok, decision.message
            app.fee_status = InternshipApplication.FeeStatus.PAID
            app.paid_at = timezone.now()
            app.payment_reference = event.reference[:140]
            app.payment_method = 'Paystack (sandbox)' if event.sandbox else 'Paystack'
            app.fee_webhook_event_id = event.event_id[:120]
            record = paystack_core.payment_record(event, app.fee_currency)
            for name, value in record.items():
                setattr(app, name, value)
            app.save(
                update_fields=[
                    *record,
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
                    'exchange_rate': str(app.exchange_rate or ''),
                    'sandbox': event.sandbox,
                    'verified_via_api': event.verified_via_api,
                },
            )
            fees.after_settlement(app, request=request)
            transaction.on_commit(lambda: send_application_fee_receipt(app))
            return True, f'Application fee for {app.application_number} paid. Thank you.'

        if event.event == 'refund.processed':
            decision = settlement.decide_refund(event, as_fee(app), request)
            if not decision.apply:
                return decision.ok, decision.message
            app.fee_status = InternshipApplication.FeeStatus.REFUNDED
            app.save(update_fields=['fee_status', 'updated_at'])
            log_audit_event(
                action='internships.fee.paystack_refunded',
                resource_type='internship_application',
                resource_id=app.application_number,
                request=request,
                metadata={'reference': event.reference},
            )
            close_refund_due(
                flow='internships', record=app.application_number, reference=event.reference,
                resolution='Refunded through Paystack.',
            )
            return True, f'Refund recorded for application {app.application_number}.'

        if event.event == 'refund.failed':
            decision = settlement.note_failed_refund(
                event, flow='internships', record=app.application_number, request=request
            )
            return decision.ok, decision.message

        return True, f'Paystack event "{event.event}" acknowledged for {app.application_number}.'
