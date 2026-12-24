"""
The fees of a paper: when they are charged, what waits for them, and how they are waived or cancelled.

- sending the paper charges the submission fee, if the journal has one; the paper stays hidden until it is settled
- accepting the paper charges the publication fee, if the journal has one; publishing waits until it is settled

An amount is copied when it is charged. ``charge_key`` is unique, so one fee never gets two invoices. Papers from
before fee rules (``set_fees_apply`` off) are never charged automatically. See docs/FEES.md.
"""

from __future__ import annotations

import functools
from decimal import Decimal, InvalidOperation

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from accounts.audit import log_audit_event
from payments import discounts, paystack
from payments.fee_rules import check_currency
from payments.fees import FeeQuote, journal_fees
from payments.issues import Kind, close_refund_due, record_issue
from payments.refunds import RefundOutcome, refund_payment
from publishing.models import Manuscript, ManuscriptVersion, PublishingFeeInvoice

FeeType = PublishingFeeInvoice.FeeType
Status = PublishingFeeInvoice.Status

# All that production and editors are told. It does not say why, because they may not know who paid.
PUBLICATION_HOLD = 'This paper is on hold. The publishing office has to release it before it can be published.'
MIN_REASON = 8


def live_invoice(manuscript: Manuscript, fee_type: str) -> PublishingFeeInvoice | None:
    """The invoice that counts for this fee. Refunded and cancelled ones do not."""
    return (
        PublishingFeeInvoice.objects.filter(manuscript=manuscript, fee_type=fee_type)
        .exclude(status__in=PublishingFeeInvoice.CLOSED_STATUSES)
        .order_by('created_at')
        .first()
    )


def _create_once(manuscript: Manuscript, fee_type: str, quote: FeeQuote) -> tuple[PublishingFeeInvoice, bool]:
    """Return the invoice that counts, or make one. Safe when two requests arrive together."""
    with transaction.atomic():
        Manuscript.objects.select_for_update().get(pk=manuscript.pk)
        existing = live_invoice(manuscript, fee_type)
        if existing:
            return existing, False
        closed = PublishingFeeInvoice.objects.filter(manuscript=manuscript, fee_type=fee_type).count()
        free = quote.is_free
        try:
            with transaction.atomic():
                invoice = PublishingFeeInvoice.objects.create(
                    manuscript=manuscript,
                    fee_type=fee_type,
                    amount=quote.amount,
                    currency=quote.currency,
                    charged_amount=quote.amount,
                    fee_rule=quote.rule,
                    charge_key=f'{fee_type}:{manuscript.pk}:{closed}',
                    status=Status.WAIVED if free else Status.UNPAID,
                    waiver_reason='The journal charges nothing for this.' if free else '',
                )
        except IntegrityError:
            # The unique key stopped a second invoice in the database itself.
            return PublishingFeeInvoice.objects.get(charge_key=f'{fee_type}:{manuscript.pk}:{closed}'), False
        return invoice, True


def _audit_charge(invoice: PublishingFeeInvoice, actor, request) -> None:
    log_audit_event(
        action='publishing.fee.charged',
        resource_type='fee_invoice',
        resource_id=invoice.invoice_number,
        actor=actor if getattr(actor, 'is_authenticated', False) else None,
        request=request,
        metadata={
            'fee_type': invoice.fee_type,
            'amount': str(invoice.amount),
            'currency': invoice.currency,
            'rule': str(invoice.fee_rule_id or ''),
            'status': invoice.status,
        },
    )


def tell_author_what_to_pay(invoice: PublishingFeeInvoice) -> None:
    """Write to the author once the invoice is really saved."""
    from publishing.services.notifications import notify_user
    from reminders.engine import absolute_url

    if not invoice.is_payable:
        return
    paper = invoice.manuscript
    link = absolute_url(reverse('publishing:manuscript_detail', kwargs={'manuscript_number': paper.manuscript_number}))
    if invoice.fee_type == FeeType.SUBMISSION:
        opening = f'We received "{paper.title}". Its checks start once the submission fee is settled.'
    else:
        opening = f'"{paper.title}" was accepted. It can be published once the publication fee is settled.'
    body = (
        f'{opening}\n\nInvoice: {invoice.invoice_number}\nAmount due: {invoice.currency} {invoice.amount}\n\n'
        f'Pay it, or use a discount code, on the page of your paper:\n{link}\n\n'
        'If you cannot pay, answer the publishing office before you pay and ask for a waiver. '
        'Paying or asking for a waiver never influences a decision about a paper.'
    )
    transaction.on_commit(
        functools.partial(
            notify_user, paper.submitting_author, subject=f'Invoice {invoice.invoice_number} for {paper.manuscript_number}',
            body=body, event_type='fee_invoice_issued', manuscript=paper,
        ),
        robust=True,
    )


def charge_submission(manuscript: Manuscript, quote: FeeQuote, *, actor, request=None) -> PublishingFeeInvoice:
    """The author sends the paper. Call it inside the transaction that saves the paper."""
    invoice, created = _create_once(manuscript, FeeType.SUBMISSION, quote)
    if created:
        _audit_charge(invoice, actor, request)
        tell_author_what_to_pay(invoice)
    return invoice


def charge_publication(manuscript: Manuscript, *, actor=None) -> PublishingFeeInvoice | None:
    """The paper was accepted. Nothing happens without a rule, or for a paper from before fee rules."""
    if not manuscript.set_fees_apply:
        return None
    quote = journal_fees(manuscript.journal, at=manuscript.accepted_at).publication
    if quote is None:
        return None
    invoice, created = _create_once(manuscript, FeeType.PUBLICATION_APC, quote)
    if created:
        _audit_charge(invoice, actor, None)
        tell_author_what_to_pay(invoice)
    else:
        close_refund_due(
            flow='publishing', record=invoice.invoice_number, reference=invoice.external_reference,
            resolution='The paper was accepted after all.',
        )
    return invoice


def issue_by_hand(
    manuscript: Manuscript, *, fee_type: str, amount: Decimal, currency: str, actor, request=None
) -> PublishingFeeInvoice:
    """Finance sends an invoice, for example to a paper from before fee rules. It counts like any other."""
    S = Manuscript.Status
    if fee_type == FeeType.PUBLICATION_APC and manuscript.status in (*Manuscript.UNDECIDED, S.REJECTED, S.WITHDRAWN):
        raise ValidationError('A publication fee is charged only for an accepted paper.')
    try:
        amount = Decimal(amount)
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError('Write a valid amount.') from None
    if not amount.is_finite() or amount < 0:
        raise ValidationError('The amount cannot be negative.')
    currency = check_currency(currency)
    invoice, created = _create_once(manuscript, fee_type, FeeQuote(amount, currency))
    if not created:
        raise ValidationError(f'This paper already has invoice {invoice.invoice_number} for this fee.')
    _audit_charge(invoice, actor, request)
    return invoice


def publication_is_held(manuscript: Manuscript, *, lock: bool = False) -> bool:
    """
    Whether an open publication fee stops this paper from being published.

    Invoices from before fee rules have no ``charge_key`` and never stop a paper, as before.
    """
    invoices = PublishingFeeInvoice.objects.filter(
        manuscript=manuscript, fee_type=FeeType.PUBLICATION_APC, charge_key__isnull=False
    ).exclude(status=Status.VOID)
    if lock:
        invoices = invoices.select_for_update()
    states = set(invoices.values_list('status', flat=True))
    if states:
        return Status.UNPAID in states or not states & {Status.PAID, Status.WAIVED}
    if not manuscript.set_fees_apply:
        return False
    due = journal_fees(manuscript.journal, at=manuscript.accepted_at).publication
    return due is not None and not due.is_free


def require_no_publication_hold(manuscript: Manuscript) -> None:
    if publication_is_held(manuscript, lock=transaction.get_connection().in_atomic_block):
        raise ValidationError(PUBLICATION_HOLD, code='publication_hold')


def after_settlement(invoice: PublishingFeeInvoice, *, request=None) -> None:
    """The fee was paid, waived or fully discounted: let the waiting paper go on."""
    if invoice.fee_type == FeeType.SUBMISSION and invoice.is_settled:
        release_submission(invoice.manuscript, request=request)


def release_submission(manuscript: Manuscript, *, request=None) -> bool:
    """Hand a waiting paper to the journal, as if it was sent at this moment."""
    from publishing.services.lifecycle import transition_manuscript_status
    from publishing.services.notifications import notify_user

    with transaction.atomic():
        paper = Manuscript.objects.select_for_update().select_related('journal').get(pk=manuscript.pk)
        if not paper.submission_held or paper.status != Manuscript.Status.DRAFT:
            return False
        paper.submission_held = False
        paper.submitted_at = timezone.now()
        paper.save(update_fields=['submission_held', 'submitted_at', 'updated_at'])
        # The file reached the journal now. An older date would tell the editors that the paper had to wait.
        ManuscriptVersion.objects.filter(manuscript=paper).update(created_at=paper.submitted_at)
        transition_manuscript_status(
            paper, Manuscript.Status.SUBMITTED, actor=paper.submitting_author,
            reason='Draft finalized and submitted for automated verification.',
        )
        manuscript.refresh_from_db(fields=['submission_held', 'submitted_at', 'status'])
        version = paper.versions.order_by('-version_number').first()
        log_audit_event(
            action='publishing.manuscript.submitted',
            resource_type='manuscript',
            resource_id=paper.manuscript_number,
            actor=paper.submitting_author,
            request=request,
            metadata={
                'journal': paper.journal.code,
                'format': version.file_format if version else '',
                'article_type': paper.article_type,
                'policy_version': paper.policy_version_accepted,
            },
        )
        transaction.on_commit(
            functools.partial(
                notify_user, paper.submitting_author,
                subject=f'Manuscript Received: {paper.manuscript_number}',
                body=f'The submission fee of "{paper.title}" is settled, and the checks of your paper have started.',
                event_type='manuscript_submitted', manuscript=paper,
            ),
            robust=True,
        )
        if version:
            transaction.on_commit(functools.partial(_start_checks, version.pk), robust=True)
    return True


def _start_checks(version_pk) -> None:
    from publishing.tasks import dispatch_verification_pipeline

    dispatch_verification_pipeline(
        ManuscriptVersion.objects.select_related('manuscript__journal', 'manuscript__submitting_author').get(pk=version_pk)
    )


def close_fees_of_stopped_paper(manuscript: Manuscript, *, actor=None) -> None:
    """The paper was rejected or withdrawn. Open invoices are cancelled, and finance hears about a paid one."""
    from publishing.services.payments import discount_key

    rejected = manuscript.status == Manuscript.Status.REJECTED
    open_ones = PublishingFeeInvoice.objects.select_for_update().filter(manuscript=manuscript, status=Status.UNPAID)
    if rejected:
        open_ones = open_ones.filter(fee_type=FeeType.PUBLICATION_APC)
    for invoice in open_ones:
        invoice.status = Status.VOID
        invoice.save(update_fields=['status', 'updated_at'])
        discounts.release(discount_key(invoice), actor=actor)
        log_audit_event(
            action='publishing.fee.cancelled', resource_type='fee_invoice', resource_id=invoice.invoice_number,
            actor=actor if getattr(actor, 'is_authenticated', False) else None,
            metadata={'paper_status': manuscript.status},
        )
    paid = PublishingFeeInvoice.objects.filter(
        manuscript=manuscript, fee_type=FeeType.PUBLICATION_APC, status=Status.PAID
    )
    for invoice in paid:
        record_issue(
            flow='publishing', kind=Kind.REFUND_DUE, record=invoice.invoice_number,
            reference=invoice.external_reference, amount=invoice.amount, currency=invoice.currency,
            detail=(
                'The paper was rejected after payment. There is no publication fee for a rejected paper: refund it.'
                if rejected
                else 'The author withdrew the paper after payment. Decide whether to refund it.'
            ),
        )


def record_outside_payment(invoice: PublishingFeeInvoice, *, reference: str, actor, request=None) -> PublishingFeeInvoice:
    """Finance saw the money arrive outside Paystack, for example as a bank transfer of the full amount."""
    from publishing.permissions import is_manuscript_author
    from publishing.services.payments import send_invoice_receipt

    reference = (reference or '').strip()
    if len(reference) < 4:
        raise ValidationError('Write the reference of the payment, for example from the bank statement.')
    if is_manuscript_author(actor, invoice.manuscript):
        raise PermissionDenied('Nobody confirms their own payment.')
    if PublishingFeeInvoice.objects.filter(external_reference=reference[:120]).exclude(pk=invoice.pk).exists():
        raise ValidationError('This payment reference is already used for another invoice.')
    with transaction.atomic():
        invoice = PublishingFeeInvoice.objects.select_for_update().select_related('manuscript').get(pk=invoice.pk)
        if not invoice.is_payable:
            raise ValidationError(f'Invoice {invoice.invoice_number} is not open, so it cannot be paid.')
        invoice.status = Status.PAID
        invoice.paid_at = timezone.now()
        invoice.external_reference = reference[:120]
        invoice.paid_amount, invoice.paid_currency, invoice.exchange_rate = invoice.amount, invoice.currency, Decimal('1')
        invoice.save(update_fields=[
            'status', 'paid_at', 'external_reference', 'paid_amount', 'paid_currency', 'exchange_rate', 'updated_at',
        ])
        log_audit_event(
            action='publishing.fee.outside_payment_recorded',
            resource_type='fee_invoice',
            resource_id=invoice.invoice_number,
            actor=actor,
            request=request,
            metadata={'amount': str(invoice.amount), 'currency': invoice.currency, 'reference': invoice.external_reference},
        )
        after_settlement(invoice, request=request)
        transaction.on_commit(functools.partial(send_invoice_receipt, invoice, method='Bank or other transfer'), robust=True)
    return invoice


def refund(invoice: PublishingFeeInvoice, *, reason: str, actor, request=None) -> RefundOutcome:
    """Give a payment back. The invoice stays locked meanwhile, so two clicks refund once."""
    from publishing.services.notifications import notify_user

    reason = (reason or '').strip()
    with transaction.atomic():
        invoice = (
            PublishingFeeInvoice.objects.select_for_update(of=('self',))
            .select_related('manuscript__submitting_author')
            .get(pk=invoice.pk)
        )
        if invoice.status != Status.PAID:
            raise ValidationError(f'Invoice {invoice.invoice_number} is not paid, so it cannot be refunded.')
        # The payment that settled the invoice may belong to an earlier checkout than the last one started.
        paid_via_paystack = bool(invoice.external_reference) and (
            invoice.external_reference == invoice.paystack_reference
            or invoice.external_reference.startswith(paystack.KIND_PREFIX['publishing'])
        )
        outcome = refund_payment(
            reference=invoice.external_reference, paid_via_paystack=paid_via_paystack, reason=reason
        )
        if not outcome.ok:
            raise ValidationError(f'Refund not recorded for {invoice.invoice_number}: {outcome.error}')
        invoice.status = Status.REFUNDED
        invoice.refund_reason = f'{reason} (refund ref {outcome.refund_reference})'[:500]
        invoice.save(update_fields=['status', 'refund_reason', 'updated_at'])
        close_refund_due(
            flow='publishing', record=invoice.invoice_number, reference=invoice.external_reference, person=actor,
            resolution=f'Refunded: {reason[:200]}',
        )
        log_audit_event(
            action='publishing.fee.refunded',
            resource_type='fee_invoice',
            resource_id=invoice.invoice_number,
            actor=actor,
            request=request,
            metadata={'refund_reference': outcome.refund_reference, 'mode': outcome.mode, 'reason': reason[:200]},
        )
    notify_user(
        invoice.manuscript.submitting_author,
        subject=f'Refund issued for invoice {invoice.invoice_number}',
        body=(
            f'Your {invoice.currency} {invoice.amount} payment for invoice {invoice.invoice_number} has been refunded. '
            f'Refund reference: {outcome.refund_reference}. '
            'Card and mobile-money refunds usually take a few business days to appear.'
        ),
        event_type='fee_refund_issued',
        manuscript=invoice.manuscript,
    )
    return outcome


def waive(invoice: PublishingFeeInvoice, *, reason: str, actor, request=None) -> PublishingFeeInvoice:
    """Finance forgives an open fee. The caller has checked MANAGE_FEES, which nobody has on their own paper."""
    from publishing.permissions import is_manuscript_author

    reason = (reason or '').strip()
    if len(reason) < MIN_REASON:
        raise ValidationError(f'Write down why the fee is waived, in at least {MIN_REASON} characters.')
    if is_manuscript_author(actor, invoice.manuscript):
        raise PermissionDenied('Nobody waives their own fee.')
    with transaction.atomic():
        invoice = PublishingFeeInvoice.objects.select_for_update().select_related('manuscript').get(pk=invoice.pk)
        if invoice.status != Status.UNPAID:
            raise ValidationError(f'Invoice {invoice.invoice_number} is not open, so it cannot be waived.')
        before = invoice.amount
        invoice.status = Status.WAIVED
        invoice.amount = Decimal('0.00')
        invoice.waiver_reason = reason
        invoice.save(update_fields=['status', 'amount', 'waiver_reason', 'updated_at'])
        log_audit_event(
            action='publishing.fee.waived',
            resource_type='fee_invoice',
            resource_id=invoice.invoice_number,
            actor=actor,
            request=request,
            metadata={'amount': str(before), 'currency': invoice.currency, 'reason': reason[:300]},
        )
        after_settlement(invoice, request=request)
    return invoice
