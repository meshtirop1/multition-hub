"""
Paystack USD payment service for Module M14 (Publication & Optional Abstract Submission Fees).

Security & Governance Rules (Spec Section M14):
- Card details are NEVER stored or processed on our servers; checkout happens on Paystack.
- Browser redirects are NEVER trusted alone: payment completion is confirmed via HMAC-SHA512
  verified webhook + Paystack API verification.
- Webhook processing is strictly idempotent using `webhook_event_id` and transaction status checks.
- Publication step stays locked until the publication fee is `paid` or `waived`.
"""

from __future__ import annotations

import secrets
from decimal import Decimal

from django.conf import settings
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from accounts.audit import log_audit_event
from payments import discounts, settlement
from payments import paystack as paystack_core
from payments.issues import Kind as IssueKind
from payments.issues import record_event_issue
from payments.models import DiscountCode, PaymentIssue
from payments.refunds import total_refunded
from research.models import FeeRule, ManuscriptSubmission, PaymentTransaction


def generate_payment_reference(prefix: str = 'MLT-PAY') -> str:
    stamp = timezone.now().strftime('%Y%m%d')
    token = secrets.token_hex(4).upper()
    return f'{prefix}-{stamp}-{token}'


def get_applicable_fee_rule(submission: ManuscriptSubmission, fee_type: str) -> FeeRule | None:
    """Return call-specific active FeeRule if present, else active institute-wide default FeeRule."""
    if submission.call_id:
        rule = FeeRule.objects.filter(
            call=submission.call,
            fee_type=fee_type,
            is_active=True,
        ).first()
        if rule:
            return rule
    return FeeRule.objects.filter(call__isnull=True, fee_type=fee_type, is_active=True).first()


def get_required_fee_amount(submission: ManuscriptSubmission, fee_type: str) -> Decimal:
    """Determine required USD fee from call override or active FeeRule."""
    if submission.call_id:
        if fee_type == FeeRule.FeeType.ABSTRACT_SUBMISSION and submission.call.submission_fee_usd > 0:
            return submission.call.submission_fee_usd
        if fee_type == FeeRule.FeeType.PUBLICATION_FEE and submission.call.publication_fee_usd > 0:
            return submission.call.publication_fee_usd
    rule = get_applicable_fee_rule(submission, fee_type)
    if rule:
        return rule.amount_usd
    return Decimal('0.00')


def is_fee_satisfied(submission: ManuscriptSubmission, fee_type: str) -> bool:
    """
    Return True when either:
    - Required fee amount is $0.00 (free), OR
    - A PaymentTransaction for this submission & fee_type is `paid` or `waived`.
    """
    required = get_required_fee_amount(submission, fee_type)
    if required <= Decimal('0.00'):
        return True
    return submission.payments.filter(
        fee_type=fee_type,
        status__in=[PaymentTransaction.Status.PAID, PaymentTransaction.Status.WAIVED],
    ).exists()


FEE_DISCOUNT_SCOPES = {
    FeeRule.FeeType.ABSTRACT_SUBMISSION: DiscountCode.AppliesTo.RESEARCH_ABSTRACT,
    FeeRule.FeeType.PUBLICATION_FEE: DiscountCode.AppliesTo.RESEARCH_PUBLICATION,
}


def discount_key(submission: ManuscriptSubmission, fee_type: str) -> str:
    return f'research:{submission.submission_code}:{fee_type}'


def get_payable_fee_amount(submission: ManuscriptSubmission, fee_type: str) -> Decimal:
    """The fee the author is charged: the required amount less any discount code applied to it."""
    required = get_required_fee_amount(submission, fee_type)
    redemption = discounts.redemption_for(discount_key(submission, fee_type))
    if redemption is None:
        return required
    return discounts.discounted(required, redemption.percent_off)


def apply_discount_code(
    submission: ManuscriptSubmission, fee_type: str, raw_code: str, *, payer_user=None, request=None
) -> tuple[bool, str]:
    """Apply a discount code to a research fee. A 100% code records a waiver, which unlocks the fee."""
    if fee_type not in FEE_DISCOUNT_SCOPES:
        return False, 'Unknown fee type.'
    if is_fee_satisfied(submission, fee_type):
        return False, 'No payment is due for this fee.'
    try:
        redemption = discounts.redeem(
            raw_code=raw_code,
            scope=FEE_DISCOUNT_SCOPES[fee_type],
            target_key=discount_key(submission, fee_type),
            target_label=f'{submission.submission_code} {FeeRule.FeeType(fee_type).label}',
            amount=get_required_fee_amount(submission, fee_type),
            currency='USD',
            payer_email=submission.corresponding_email,
            payer_user=payer_user if payer_user is not None else submission.corresponding_author,
            restriction=discounts.Restriction(research_call_id=submission.call_id),
            request=request,
        )
    except discounts.DiscountError as exc:
        return False, str(exc)

    if redemption.final_amount > 0:
        return True, f'Code {redemption.code.code} applied: you now pay USD {redemption.final_amount}.'

    with transaction.atomic():
        tx = PaymentTransaction.objects.create(
            reference=generate_payment_reference('MLT-WVR'),
            submission=submission,
            fee_rule=get_applicable_fee_rule(submission, fee_type),
            fee_type=fee_type,
            payer_email=submission.corresponding_email,
            payer_user=redemption.payer_user,
            amount_usd=redemption.original_amount,
            currency='USD',
            status=PaymentTransaction.Status.WAIVED,
            waiver_reason=discounts.describe(redemption)[:240],
            paid_at=timezone.now(),
        )
        if fee_type == FeeRule.FeeType.ABSTRACT_SUBMISSION and submission.status == ManuscriptSubmission.Status.FEE_PENDING:
            submission.status = ManuscriptSubmission.Status.SUBMITTED
            submission.save(update_fields=['status', 'updated_at'])
    log_audit_event(
        action='research.payment.waiver_granted',
        resource_type='payment_transaction',
        resource_id=str(tx.id),
        request=request,
        metadata={'submission_code': submission.submission_code, 'fee_type': fee_type, 'reason': tx.waiver_reason[:120]},
    )
    return True, f'Code {redemption.code.code} applied. This fee is waived.'


def initialize_paystack_transaction(
    tx: PaymentTransaction,
    callback_url: str = '',
) -> dict:
    """
    Start a Paystack checkout for a research fee transaction.
    Returns the shared checkout dict (mode: live | sandbox | unavailable | error).
    """
    res = paystack_core.initialize_checkout(
        kind='research',
        reference=tx.reference,
        email=tx.payer_email,
        amount=tx.amount_usd,
        currency=tx.currency or 'USD',
        callback_url=callback_url,
        metadata={
            'submission_code': tx.submission.submission_code,
            'fee_type': tx.fee_type,
        },
        details={'Fee': tx.get_fee_type_display(), 'Submission': tx.submission.submission_code},
    )
    if res.get('mode') in {'live', 'sandbox'}:
        tx.paystack_reference = res.get('reference') or tx.reference
        tx.paystack_access_code = res.get('access_code') or ''
        tx.paystack_authorization_url = res.get('authorization_url') or ''
        tx.save(update_fields=['paystack_reference', 'paystack_access_code', 'paystack_authorization_url'])
    return res


def send_payment_receipt_email(tx: PaymentTransaction) -> None:
    send_mail(
        subject=f'[Multition Research Institute] Payment Receipt ({tx.reference})',
        message=(
            f'Thank you. Your {tx.get_fee_type_display()} payment has been verified.\n\n'
            f'Reference: {tx.reference}\n'
            f'Manuscript: {tx.submission.submission_code} - {tx.submission.title}\n'
            f'Amount: {tx.currency} {tx.amount_usd}\n'
            f'Status: {tx.get_status_display()}\n'
            f'Paid at: {tx.paid_at.isoformat() if tx.paid_at else timezone.now().isoformat()}\n'
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[tx.payer_email],
        fail_silently=True,
    )
    tx.receipt_sent_at = timezone.now()
    tx.save(update_fields=['receipt_sent_at'])


def handle_charge_event(event: paystack_core.ChargeEvent, request=None) -> tuple[bool, str]:
    """
    Idempotently apply a normalized Paystack event to a research PaymentTransaction.
    Called by the shared webhook dispatcher, the checkout return callback and the local sandbox.
    """
    reference = event.reference
    event_id = event.event_id

    if event_id and PaymentTransaction.objects.filter(webhook_event_id=event_id).exists():
        return True, 'Duplicate webhook event ignored (idempotent).'

    try:
        with transaction.atomic():
            tx = (
                PaymentTransaction.objects.select_for_update()
                .select_related('submission')
                .filter(Q(reference=reference) | Q(paystack_reference=reference))
                .first()
            )
            if not tx:
                return False, f'Transaction reference {reference} not found.'

            if event.event == 'charge.success':
                if tx.status == PaymentTransaction.Status.PAID:
                    return True, 'Transaction already marked paid (idempotent).'
                if tx.status in {PaymentTransaction.Status.REFUNDED, PaymentTransaction.Status.WAIVED}:
                    return True, f'Transaction {tx.reference} is {tx.status}; charge acknowledged without change.'
                if held := settlement.refund_before_settlement(
                    event, flow='research', record=tx.submission.submission_code, request=request
                ):
                    return held.ok, held.message

                ok, why = paystack_core.amount_matches(event, tx.amount_usd, tx.currency)
                if not ok:
                    log_audit_event(
                        action='research.payment.amount_mismatch',
                        resource_type='payment_transaction',
                        resource_id=str(tx.id),
                        request=request,
                        metadata={'reference': tx.reference, 'detail': why},
                    )
                    return False, why

                tx.status = PaymentTransaction.Status.PAID
                tx.verified_via_api = event.verified_via_api
                tx.paid_at = timezone.now()
                paid = paystack_core.payment_record(event, tx.currency)
                for name, value in paid.items():
                    setattr(tx, name, value)
                update_fields = ['status', 'verified_via_api', 'paid_at', *paid]
                if event_id:
                    tx.webhook_event_id = event_id
                    update_fields.append('webhook_event_id')
                tx.save(update_fields=update_fields)

                # Unlock submission stage if waiting on submission fee
                sub = tx.submission
                if (
                    tx.fee_type == FeeRule.FeeType.ABSTRACT_SUBMISSION
                    and sub.status == ManuscriptSubmission.Status.FEE_PENDING
                ):
                    sub.status = ManuscriptSubmission.Status.SUBMITTED
                    sub.save(update_fields=['status', 'updated_at'])

                send_payment_receipt_email(tx)
                log_audit_event(
                    action='research.payment.verified_webhook',
                    resource_type='payment_transaction',
                    resource_id=str(tx.id),
                    request=request,
                    metadata={
                        'reference': tx.reference,
                        'submission_code': sub.submission_code,
                        'amount_usd': str(tx.amount_usd),
                        'fee_type': tx.fee_type,
                        'sandbox': event.sandbox,
                        'verified_via_api': event.verified_via_api,
                    },
                )
                return True, f'Payment {tx.reference} verified and unlocked.'

            if event.event == 'charge.failed':
                if tx.status == PaymentTransaction.Status.PENDING:
                    tx.status = PaymentTransaction.Status.FAILED
                    if event_id:
                        tx.webhook_event_id = event_id
                    tx.save(update_fields=['status', 'webhook_event_id'])
                    log_audit_event(
                        action='research.payment.failed_webhook',
                        resource_type='payment_transaction',
                        resource_id=str(tx.id),
                        request=request,
                        metadata={'reference': tx.reference},
                    )
                return True, f'Payment failure recorded for {tx.reference}.'

            if event.event == 'refund.processed':
                if tx.status == PaymentTransaction.Status.REFUNDED:
                    return True, f'Refund already recorded for {tx.reference} (idempotent).'
                if tx.status != PaymentTransaction.Status.PAID:
                    held = settlement.refund_before_settlement(
                        event, flow='research', record=tx.submission.submission_code, request=request
                    )
                    return held.ok, held.message
                refunded = total_refunded(event)
                paid_minor = settlement.paid_minor_for(
                    event,
                    amount=tx.amount_usd,
                    currency=tx.currency or 'USD',
                    paid_amount=tx.paid_amount,
                    paid_currency=tx.paid_currency,
                )
                if refunded is not None and refunded < paid_minor:
                    record_event_issue(
                        event,
                        flow='research',
                        kind=IssueKind.PARTLY_REFUNDED,
                        record=tx.submission.submission_code,
                        request=request,
                        detail='Only a part was refunded, so the fee still counts as paid.',
                    )
                    return True, f'Partial refund for {tx.reference} noted; it still counts as paid.'
                PaymentIssue.objects.filter(
                    flow='research',
                    record=tx.submission.submission_code,
                    reference=event.reference,
                    kind=IssueKind.PARTLY_REFUNDED,
                    resolved_at__isnull=True,
                ).update(resolved_at=timezone.now(), resolution='Paystack refunded the rest.')
                tx.status = PaymentTransaction.Status.REFUNDED
                tx.refunded_at = timezone.now()
                update_fields = ['status', 'refunded_at']
                if event_id:
                    tx.webhook_event_id = event_id
                    update_fields.append('webhook_event_id')
                tx.save(update_fields=update_fields)
                log_audit_event(
                    action='research.payment.refund_webhook',
                    resource_type='payment_transaction',
                    resource_id=str(tx.id),
                    request=request,
                    metadata={'reference': tx.reference},
                )
                return True, f'Refund confirmed for {tx.reference}.'

            return True, f'Unhandled Paystack event "{event.event}" acknowledged.'
    except IntegrityError:
        return True, 'Duplicate webhook event ignored (idempotent constraint).'


def issue_paystack_refund(
    tx: PaymentTransaction,
    reason: str,
    actor=None,
    request=None,
) -> tuple[bool, str]:
    """
    Refund a paid transaction. With a live key the refund is requested at Paystack; otherwise staff are
    recording a refund made outside Paystack (bank transfer, M-Pesa reversal) and it is labelled MANUAL.
    """
    if tx.status != PaymentTransaction.Status.PAID:
        return False, 'Only paid transactions can be refunded.'

    if paystack_core.live_enabled():
        res = paystack_core.refund_transaction(tx.paystack_reference or tx.reference, reason)
        if not res.get('ok'):
            return False, res.get('error') or 'Paystack refund failed.'
        refund_ref = res['refund_reference']
    else:
        refund_ref = f'MANUAL-RFD-{tx.reference}'

    tx.status = PaymentTransaction.Status.REFUNDED
    tx.refund_reference = refund_ref
    tx.refunded_at = timezone.now()
    tx.refund_reason = reason[:240]
    tx.save(update_fields=['status', 'refund_reference', 'refunded_at', 'refund_reason'])

    log_audit_event(
        action='research.payment.refunded',
        resource_type='payment_transaction',
        resource_id=str(tx.id),
        actor=actor,
        request=request,
        metadata={
            'reference': tx.reference,
            'refund_reference': refund_ref,
            'amount_usd': str(tx.amount_usd),
            'reason': reason[:120],
        },
    )
    return True, f'Refund {refund_ref} recorded for {tx.reference}.'
