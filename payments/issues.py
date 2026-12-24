"""Payments that need a person: record them once, list them for finance, and close them with a note."""

from __future__ import annotations

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.audit import log_audit_event
from payments.models import PaymentIssue

Kind = PaymentIssue.Kind


def record_issue(
    *, flow: str, kind: str, record: str, reference: str = '', amount: Decimal | None = None, currency: str = '',
    detail: str = '', request=None,
) -> PaymentIssue:
    """Write the problem down. The same problem that arrives again returns the first record."""
    issue, created = PaymentIssue.objects.get_or_create(
        flow=flow, kind=kind, record=record[:48], reference=(reference or '')[:140],
        defaults={'amount': amount, 'currency': (currency or '')[:8], 'detail': detail},
    )
    if created:
        log_audit_event(
            action='payments.issue.recorded',
            resource_type='payment_issue',
            resource_id=str(issue.pk),
            request=request,
            metadata={'flow': flow, 'kind': kind, 'record': record, 'reference': reference, 'detail': detail},
        )
    return issue


def record_event_issue(event, *, flow: str, kind: str, record: str, detail: str, request=None) -> PaymentIssue:
    """The same, for something Paystack told us. The amount is what was really paid."""
    amount = None if event.amount_minor is None else Decimal(event.amount_minor) / 100
    return record_issue(
        flow=flow, kind=kind, record=record, reference=event.reference, amount=amount, currency=event.currency,
        detail=detail, request=request,
    )


def was_refunded_first(*, flow: str, reference: str) -> bool:
    """Whether a refund for this payment arrived before the payment itself."""
    return PaymentIssue.objects.filter(flow=flow, kind=Kind.REFUND_FIRST, reference=reference).exists()


def close_refund_due(*, flow: str, record: str, person=None, resolution: str) -> None:
    """The money went back, so nobody needs to think about it again."""
    PaymentIssue.objects.filter(
        flow=flow, kind=Kind.REFUND_DUE, record=record, resolved_at__isnull=True
    ).update(resolved_at=timezone.now(), resolved_by=person, resolution=resolution)


def issues_for(person):
    """What the person may see. Undecided papers they handle or review and conflicted service clients are left out."""
    from publishing.access_rules import invoices_hidden_from
    from research.desk_rules import fees_hidden_from as research_fees_hidden_from
    from research.models import ManuscriptSubmission
    from services.access_rules import conflict as service_conflict
    from services.models import ServiceInvoice

    hidden_publishing = invoices_hidden_from(person).values('invoice_number')
    hidden_research = ManuscriptSubmission.objects.filter(research_fees_hidden_from(person)).values('submission_code')
    hidden_services = ServiceInvoice.objects.filter(service_conflict(person, 'engagement__request__')).values('number')
    return (
        PaymentIssue.objects.exclude(Q(flow='publishing') & Q(record__in=hidden_publishing))
        .exclude(Q(flow='research') & Q(record__in=hidden_research))
        .exclude(Q(flow='services') & Q(record__in=hidden_services))
    )


def resolve(issue: PaymentIssue, person, *, resolution: str, request=None) -> PaymentIssue:
    resolution = resolution.strip()
    if not resolution:
        raise ValidationError('Write down what was done.')
    with transaction.atomic():
        issue = PaymentIssue.objects.select_for_update().get(pk=issue.pk)
        if issue.resolved_at:
            raise ValidationError('This was already closed.')
        issue.resolved_at = timezone.now()
        issue.resolved_by = person
        issue.resolution = resolution
        issue.save(update_fields=['resolved_at', 'resolved_by', 'resolution'])
        log_audit_event(
            action='payments.issue.resolved',
            resource_type='payment_issue',
            resource_id=str(issue.pk),
            actor=person,
            request=request,
            metadata={'flow': issue.flow, 'kind': issue.kind, 'record': issue.record, 'resolution': resolution},
        )
    return issue
