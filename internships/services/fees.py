"""
The application fee: charged once when an application is sent, and settled before recruiters hear about it.

Every way to settle a fee (Paystack, the signed webhook, a discount code, finance) ends in ``after_settlement``.
See docs/FEES.md.
"""

from __future__ import annotations

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.audit import log_audit_event
from internships.models import InternshipApplication, InternshipOpportunity
from payments import discounts, paystack
from payments.fee_rules import is_finance, same_person
from payments.fees import FeeQuote, position_fee
from payments.issues import Kind, close_refund_due, record_issue
from payments.refunds import RefundOutcome, refund_payment

Status = InternshipApplication.Status
FeeStatus = InternshipApplication.FeeStatus

MIN_REASON = 8


def _detail_path(app: InternshipApplication) -> str:
    return f'/internships/portal/applicant/applications/{app.application_number}/'


def _audit(action: str, app: InternshipApplication, *, actor=None, request=None, outcome: str = 'success', **metadata):
    log_audit_event(
        action=f'internships.fee.{action}',
        resource_type='internship_application',
        resource_id=app.application_number,
        actor=actor,
        request=request,
        outcome=outcome,
        metadata=metadata,
    )


def _covering_application(app: InternshipApplication) -> InternshipApplication | None:
    """An earlier application of the same person for the same position whose fee was settled and kept."""
    settled = Q(fee_status=FeeStatus.PAID, fee_amount__gt=0) | Q(
        fee_status=FeeStatus.WAIVED, fee_charged_amount__gt=0
    )
    return InternshipApplication.objects.filter(
        settled, opportunity_id=app.opportunity_id, applicant_id=app.applicant_id
    ).exclude(pk=app.pk).first()


def charge(app: InternshipApplication, *, request=None) -> None:
    """
    Charge for an application that is being sent. The caller saves it afterwards, in the same transaction.

    The amount is copied here and never changes with the rules later. The application goes to recruiters at once
    when there is nothing to pay, and waits for its fee otherwise.
    """
    now = timezone.now()
    settled_before = app.fee_status == FeeStatus.PAID or (
        app.fee_status == FeeStatus.WAIVED and app.fee_waiver_reason
    )
    if not settled_before:
        quote: FeeQuote = position_fee(app.opportunity)
        app.fee_amount, app.fee_currency = quote.amount, quote.currency
        app.fee_rule, app.fee_charged_amount, app.fee_charged_at = quote.rule, quote.amount, now
        covering = None if quote.is_free else _covering_application(app)
        if quote.is_free:
            app.fee_status = FeeStatus.WAIVED
            app.fee_waiver_reason = 'No fee applied when the application was sent.'
        elif covering:
            app.fee_status = FeeStatus.WAIVED
            app.fee_waiver_reason = f'Covered by the fee of application {covering.application_number}.'
        else:
            app.fee_status = FeeStatus.PENDING_VERIFICATION if app.payment_reference else FeeStatus.UNPAID
    if app.is_fee_cleared:
        app.status = Status.SUBMITTED
        app.submitted_at = now
    else:
        app.status = Status.AWAITING_PAYMENT
        app.submitted_at = None


def announce(app: InternshipApplication, *, request=None) -> None:
    """Recruiters have the application now: audit it and tell the applicant and the officer."""
    from internships.services.workflows import notify_ims_user

    opportunity = app.opportunity
    log_audit_event(
        action='internships.application.submitted',
        resource_type='internship_application',
        resource_id=app.application_number,
        actor=app.applicant,
        request=request,
        metadata={
            'opportunity': opportunity.reference_number,
            'fee': f'{app.fee_currency} {app.fee_amount}',
            'fee_status': app.fee_status,
        },
    )

    def tell():
        notify_ims_user(
            recipient=app.applicant,
            event_type='application_received',
            subject=f'Application received: {app.application_number} ({opportunity.title})',
            body=f'Your application {app.application_number} for {opportunity.title} is with our recruiters now.',
            target_url=_detail_path(app),
            dedup_key=f'app_received:{app.application_number}',
        )
        if opportunity.assigned_recruitment_officer:
            notify_ims_user(
                recipient=opportunity.assigned_recruitment_officer,
                event_type='new_application_officer',
                subject=f'New Internship Application: {app.application_number}',
                body=f'{app.full_legal_name} submitted an application for {opportunity.title}.',
                target_url=f'/internships/portal/recruitment/applications/{app.application_number}/',
                dedup_key=f'app_new:{app.application_number}',
            )

    transaction.on_commit(tell)


def tell_applicant_to_pay(app: InternshipApplication, *, request=None) -> None:
    """The application is saved and waits for its fee. Only the applicant and finance know."""
    from internships.services.workflows import notify_ims_user
    from reminders.engine import absolute_url

    _audit(
        'charged', app, actor=app.applicant, request=request,
        amount=str(app.fee_amount), currency=app.fee_currency, rule=app.fee_rule_id,
    )
    transaction.on_commit(
        lambda: notify_ims_user(
            recipient=app.applicant,
            event_type='application_fee_due',
            subject=f'One step left: the application fee for {app.application_number}',
            body=(
                f'Your application {app.application_number} for {app.opportunity.title} is saved. We pass it to our '
                f'recruiters once the application fee of {app.fee_currency} {app.fee_amount} is settled: '
                f'{absolute_url(_detail_path(app))}'
            ),
            target_url=_detail_path(app),
            dedup_key=f'app_fee_due:{app.application_number}',
        )
    )


def after_settlement(app: InternshipApplication, *, request=None) -> None:
    """Call with the row locked, after the fee was paid or waived. Hands a waiting application to recruiters."""
    if app.status != Status.AWAITING_PAYMENT or not app.is_fee_cleared:
        return
    app.status = Status.SUBMITTED
    app.submitted_at = timezone.now()
    app.save(update_fields=['status', 'submitted_at', 'updated_at'])
    announce(app, request=request)


# ---------------------------------------------------------------------------
# Finance
# ---------------------------------------------------------------------------


def _locked(app: InternshipApplication) -> InternshipApplication:
    return (
        InternshipApplication.objects.select_for_update(of=('self',))
        .select_related('opportunity', 'applicant')
        .get(pk=app.pk)
    )


def _require_finance(app: InternshipApplication, person, action: str, request) -> None:
    if not is_finance(person):
        raise PermissionDenied('Only finance can change an application fee.')
    if same_person(app.applicant, person) or app.email.lower() == person.email.lower():
        _audit(f'own_{action}_blocked', app, actor=person, request=request, outcome='denied')
        raise PermissionDenied('This is your own application, so another person from finance has to do this.')


def confirm_outside_payment(app: InternshipApplication, person, *, reference: str = '', request=None):
    """Finance found the full amount on the account, for example a bank transfer."""
    from internships.services.payments import send_application_fee_receipt

    _require_finance(app, person, 'payment', request)
    with transaction.atomic():
        app = _locked(app)
        reference = (reference or app.payment_reference).strip()[:140]
        if not reference:
            raise ValidationError('Enter the reference of the payment.')
        if not app.is_fee_payable:
            raise ValidationError(f'Nothing is due for application {app.application_number}.')
        used = InternshipApplication.objects.filter(payment_reference=reference, fee_status=FeeStatus.PAID)
        if used.exclude(pk=app.pk).exists():
            raise ValidationError('This payment reference is already used for another application.')
        app.fee_status = FeeStatus.PAID
        app.payment_reference = reference
        app.payment_method = app.payment_method or 'Confirmed by finance'
        app.paid_at = timezone.now()
        app.paid_amount, app.paid_currency, app.exchange_rate = app.fee_amount, app.fee_currency, 1
        app.fee_verified_by = person
        app.save()
        _audit('payment_confirmed', app, actor=person, request=request, reference=reference)
        after_settlement(app, request=request)
        transaction.on_commit(lambda: send_application_fee_receipt(app))
    return app


def waive(app: InternshipApplication, person, *, reason: str, request=None):
    _require_finance(app, person, 'waiver', request)
    reason = (reason or '').strip()
    if len(reason) < MIN_REASON:
        raise ValidationError('Write down why the fee is waived.')
    with transaction.atomic():
        app = _locked(app)
        if not app.is_fee_payable:
            raise ValidationError(f'Nothing is due for application {app.application_number}.')
        app.fee_status = FeeStatus.WAIVED
        app.fee_waiver_reason = reason
        app.fee_verified_by = person
        app.save(update_fields=['fee_status', 'fee_waiver_reason', 'fee_verified_by', 'updated_at'])
        _audit('waived', app, actor=person, request=request, reason=reason[:200])
        after_settlement(app, request=request)
    return app


def refund(app: InternshipApplication, person, *, reason: str, request=None) -> RefundOutcome:
    """Give a paid fee back. The row stays locked meanwhile, so two clicks refund once."""
    from internships.services.workflows import notify_ims_user

    _require_finance(app, person, 'refund', request)
    reason = (reason or '').strip()
    with transaction.atomic():
        app = _locked(app)
        if app.fee_status != FeeStatus.PAID:
            raise ValidationError('Only a paid application fee can be refunded.')
        # The payment that counted may belong to an earlier checkout than the last one started.
        paid_via_paystack = bool(app.payment_reference) and (
            app.payment_reference == app.paystack_reference
            or app.payment_reference.startswith(paystack.KIND_PREFIX['internships'])
        )
        outcome = refund_payment(reference=app.payment_reference, paid_via_paystack=paid_via_paystack, reason=reason)
        if not outcome.ok:
            raise ValidationError(f'Refund not recorded: {outcome.error}')
        app.fee_status = FeeStatus.REFUNDED
        app.fee_verified_by = person
        app.save(update_fields=['fee_status', 'fee_verified_by', 'updated_at'])
        close_refund_due(
            flow='internships', record=app.application_number, reference=app.payment_reference, person=person,
            resolution=f'Refunded: {reason[:200]}',
        )
        _audit(
            'refunded', app, actor=person, request=request, reason=reason[:200],
            refund_reference=outcome.refund_reference, refund_mode=outcome.mode, reference=app.payment_reference,
        )
        transaction.on_commit(
            lambda: notify_ims_user(
                recipient=app.applicant,
                event_type='application_fee_refunded',
                subject=f'Application fee refunded: {app.application_number}',
                body=(
                    f'Your {app.fee_currency} {app.fee_amount} application fee for {app.opportunity.title} has been '
                    f'refunded.\nRefund reference: {outcome.refund_reference}\n'
                    'Card and mobile-money refunds usually take a few business days to appear.'
                ),
                target_url=_detail_path(app),
            )
        )
    return outcome


# ---------------------------------------------------------------------------
# Cancelling a position
# ---------------------------------------------------------------------------


def cancel_position(opportunity: InternshipOpportunity, person, *, reason: str, request=None) -> InternshipOpportunity:
    """
    Multition takes the position back, for good.

    Applications that wait for their fee are closed and owe nothing. Paid fees become refunds for finance, except
    for people who withdrew, were not chosen, or already have the internship.
    """
    from internships.services.payments import discount_key
    from internships.tasks import tell_applicants_position_cancelled

    reason = (reason or '').strip()
    if len(reason) < MIN_REASON:
        raise ValidationError('Write down why the position is cancelled. Applicants will read it.')
    with transaction.atomic():
        opportunity = InternshipOpportunity.objects.select_for_update().get(pk=opportunity.pk)
        if opportunity.status == InternshipOpportunity.Status.CANCELLED:
            raise ValidationError('This position was already cancelled.')
        opportunity.status = InternshipOpportunity.Status.CANCELLED
        opportunity.save(update_fields=['status', 'updated_at'])

        applications = list(opportunity.applications.select_for_update().order_by('pk'))
        enrolled = set(opportunity.enrollments.values_list('application_id', flat=True))
        open_ones = [
            app for app in applications
            if app.pk not in enrolled and app.status not in (Status.DRAFT, Status.WITHDRAWN, Status.REJECTED)
        ]
        concerned = {app.applicant_id for app in open_ones}
        for app in open_ones:
            if app.status == Status.AWAITING_PAYMENT:
                app.status = Status.WITHDRAWN
                app.save(update_fields=['status', 'updated_at'])
            if app.fee_status in (FeeStatus.UNPAID, FeeStatus.WAIVED):
                discounts.release(discount_key(app), actor=person, request=request)
        for app in applications:
            # Somebody who applied twice paid once, perhaps for the application that is closed by now.
            if app.fee_status == FeeStatus.PAID and app.fee_amount > 0 and app.applicant_id in concerned:
                record_issue(
                    flow='internships', kind=Kind.REFUND_DUE, record=app.application_number,
                    reference=app.payment_reference, amount=app.fee_amount, currency=app.fee_currency,
                    detail=f'Multition cancelled the position {opportunity.reference_number}. Refund the fee.',
                    request=request,
                )
        log_audit_event(
            action='internships.opportunity.cancelled',
            resource_type='internship_opportunity',
            resource_id=opportunity.reference_number,
            actor=person,
            request=request,
            metadata={'reason': reason[:200]},
        )
        numbers = [app.application_number for app in open_ones]
        if numbers:
            transaction.on_commit(lambda: tell_applicants_position_cancelled.delay(numbers, reason), robust=True)
    return opportunity
