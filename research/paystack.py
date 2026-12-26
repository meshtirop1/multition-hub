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
from payments.issues import close_refund_due
from payments.models import DiscountCode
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
    with transaction.atomic():
        # Locked, like when a payment arrives, so that one fee is not paid and waived at the same moment.
        locked = ManuscriptSubmission.objects.select_for_update(of=('self',)).get(pk=submission.pk)
        ok, message = _apply_discount_code(locked, fee_type, raw_code, payer_user=payer_user, request=request)
    submission.refresh_from_db(fields=['status', 'updated_at'])
    return ok, message


def _apply_discount_code(
    submission: ManuscriptSubmission, fee_type: str, raw_code: str, *, payer_user, request
) -> tuple[bool, str]:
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


def _as_fee(tx: PaymentTransaction, reference: str) -> settlement.Fee:
    """
    The fee this checkout is for. Every checkout of a paper is a row of its own, so another one may have paid it.

    The caller holds the lock on the paper.
    """
    Status = PaymentTransaction.Status
    state, paid_reference = settlement.OPEN, ''
    if tx.status in (Status.PAID, Status.REFUNDED):
        state, paid_reference = tx.status, reference
    elif tx.status == Status.WAIVED:
        state = settlement.CLOSED
    else:
        others = tx.submission.payments.filter(fee_type=tx.fee_type).exclude(pk=tx.pk)
        if other := others.filter(status=Status.PAID).first():
            state, paid_reference = settlement.PAID, other.paystack_reference or other.reference
        elif others.filter(status=Status.WAIVED).exists():
            state = settlement.CLOSED
    return settlement.Fee(
        flow='research', record=tx.submission.submission_code, state=state, amount=tx.amount_usd,
        currency=tx.currency or 'USD', paid_reference=paid_reference, paid_amount=tx.paid_amount,
        paid_currency=tx.paid_currency,
    )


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
                PaymentTransaction.objects.select_for_update(of=('self', 'submission'))
                .select_related('submission')
                .filter(Q(reference=reference) | Q(paystack_reference=reference))
                .first()
            )
            if not tx:
                return False, f'Transaction reference {reference} not found.'

            if event.event == 'charge.success':
                decision = settlement.decide_charge(event, _as_fee(tx, reference), request)
                if not decision.apply:
                    if not decision.ok:
                        log_audit_event(
                            action='research.payment.amount_mismatch',
                            resource_type='payment_transaction',
                            resource_id=str(tx.id),
                            request=request,
                            metadata={'reference': tx.reference, 'detail': decision.message},
                        )
                    return decision.ok, decision.message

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
                decision = settlement.decide_refund(event, _as_fee(tx, reference), request)
                if not decision.apply:
                    return decision.ok, decision.message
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
                close_refund_due(
                    flow='research', record=tx.submission.submission_code, reference=reference,
                    resolution='Refunded through Paystack.',
                )
                return True, f'Refund confirmed for {tx.reference}.'

            if event.event == 'refund.failed':
                decision = settlement.note_failed_refund(
                    event, flow='research', record=tx.submission.submission_code, request=request
                )
                return decision.ok, decision.message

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

    A note for finance that this payment must go back is closed by a refund made by hand. A refund at Paystack can still
    fail, so then the note stays until Paystack confirms that the money went back.
    """
    with transaction.atomic():
        # Locked and read again, so a second click waits and then sees that the money was already sent back.
        current = PaymentTransaction.objects.select_for_update().get(pk=tx.pk)
        if current.status != PaymentTransaction.Status.PAID:
            return False, 'Only paid transactions can be refunded.'

        if paystack_core.live_enabled():
            res = paystack_core.refund_transaction(current.paystack_reference or current.reference, reason)
            if not res.get('ok'):
                return False, res.get('error') or 'Paystack refund failed.'
            refund_ref = res['refund_reference']
        else:
            refund_ref = f'MANUAL-RFD-{current.reference}'
            close_refund_due(
                flow='research', record=current.submission.submission_code, person=actor,
                reference=current.paystack_reference or current.reference, resolution=f'Refunded: {reason[:200]}',
            )

        current.status = PaymentTransaction.Status.REFUNDED
        current.refund_reference = refund_ref
        current.refunded_at = timezone.now()
        current.refund_reason = reason[:240]
        current.save(update_fields=['status', 'refund_reference', 'refunded_at', 'refund_reason'])
    tx.refresh_from_db(fields=['status', 'refund_reference', 'refunded_at', 'refund_reason'])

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
