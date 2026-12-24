"""
Unified revenue ledger across every paid flow.

Normalizes research fee transactions, publishing invoices, internship application fees and deployment
invoices into one list of LedgerEntry rows so finance staff can see, filter and export everything the
platform has billed or collected in one place. Totals are always kept per currency (never summed across
USD and KES).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from django.db.models import Exists, OuterRef
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

FLOW_LABELS = {
    'research': 'Research fees',
    'publishing': 'Publishing invoices',
    'internships': 'Internship fees',
    'deployments': 'Hospital & partner invoices',
    'services': 'Invoices for services',
}

# Normalized status buckets used for filtering and totals.
PAID = 'paid'
OUTSTANDING = 'outstanding'
NEEDS_REVIEW = 'needs_review'
REFUNDED = 'refunded'
WAIVED = 'waived'
CLOSED = 'closed'  # failed, expired, void

STATUS_LABELS = {
    PAID: 'Paid',
    OUTSTANDING: 'Outstanding',
    NEEDS_REVIEW: 'Needs staff verification',
    REFUNDED: 'Refunded',
    WAIVED: 'Waived',
    CLOSED: 'Closed (failed / expired / void)',
}


@dataclass
class LedgerEntry:
    flow: str
    reference: str
    party: str
    description: str
    amount: Decimal
    currency: str
    status: str  # one of the normalized buckets
    status_detail: str
    occurred_at: datetime
    url: str = ''

    @property
    def flow_label(self) -> str:
        return FLOW_LABELS.get(self.flow, self.flow)

    @property
    def status_label(self) -> str:
        return STATUS_LABELS.get(self.status, self.status)


@dataclass
class LedgerFilters:
    flow: str = ''
    status: str = ''
    date_from: date | None = None
    date_to: date | None = None
    q: str = ''


@dataclass
class LedgerTotals:
    by_currency: dict = field(default_factory=dict)  # currency -> {bucket: Decimal}
    counts: dict = field(default_factory=dict)  # bucket -> int


def _safe_reverse(name: str, **kwargs) -> str:
    try:
        return reverse(name, kwargs=kwargs)
    except NoReverseMatch:
        return ''


def _research_entries(viewer) -> list[LedgerEntry]:
    from research.desk_rules import fees_hidden_from
    from research.models import ManuscriptSubmission, PaymentTransaction

    left_out = ManuscriptSubmission.objects.filter(fees_hidden_from(viewer))

    status_map = {
        PaymentTransaction.Status.PAID: PAID,
        PaymentTransaction.Status.PENDING: OUTSTANDING,
        PaymentTransaction.Status.WAIVED: WAIVED,
        PaymentTransaction.Status.REFUNDED: REFUNDED,
        PaymentTransaction.Status.FAILED: CLOSED,
        PaymentTransaction.Status.EXPIRED: CLOSED,
    }
    rows = []
    for tx in PaymentTransaction.objects.select_related('submission').exclude(submission__in=left_out):
        rows.append(
            LedgerEntry(
                flow='research',
                reference=tx.reference,
                party=tx.payer_email,
                description=f'{tx.get_fee_type_display()} for {tx.submission.submission_code}',
                amount=tx.amount_usd,
                currency=tx.currency,
                status=status_map.get(tx.status, CLOSED),
                status_detail=tx.get_status_display(),
                occurred_at=tx.refunded_at or tx.paid_at or tx.created_at,
                url=_safe_reverse('research_public:submission_checkout', code=tx.submission.submission_code),
            )
        )
    return rows


def _publishing_entries(viewer) -> list[LedgerEntry]:
    from publishing.access_rules import fees_hidden_from
    from publishing.models import Manuscript, PublishingFeeInvoice

    left_out = Manuscript.objects.filter(fees_hidden_from(viewer))

    status_map = {
        PublishingFeeInvoice.Status.PAID: PAID,
        PublishingFeeInvoice.Status.UNPAID: OUTSTANDING,
        PublishingFeeInvoice.Status.WAIVED: WAIVED,
        PublishingFeeInvoice.Status.REFUNDED: REFUNDED,
    }
    rows = []
    for inv in PublishingFeeInvoice.objects.exclude(manuscript__in=left_out).select_related(
        'manuscript__submitting_author', 'manuscript__journal'
    ):
        author = inv.manuscript.submitting_author
        rows.append(
            LedgerEntry(
                flow='publishing',
                reference=inv.invoice_number,
                party=(author.email if author else ''),
                description=f'{inv.get_fee_type_display()} for {inv.manuscript.manuscript_number}, {inv.manuscript.journal.title}',
                amount=inv.amount,
                currency=inv.currency,
                status=status_map.get(inv.status, CLOSED),
                status_detail=inv.get_status_display(),
                occurred_at=inv.paid_at or inv.updated_at or inv.created_at,
                url=_safe_reverse('publishing:admin_dashboard'),
            )
        )
    return rows


# The tab of the finance page for internship fees that lists an application with this fee status.
_APPLICATION_TAB = {'paid': 'paid', 'waived': 'waived', 'refunded': 'refunded'}


def _internship_entries(viewer) -> list[LedgerEntry]:
    from internships.models import InternshipApplication

    status_map = {
        InternshipApplication.FeeStatus.PAID: PAID,
        InternshipApplication.FeeStatus.UNPAID: OUTSTANDING,
        InternshipApplication.FeeStatus.PENDING_VERIFICATION: NEEDS_REVIEW,
        InternshipApplication.FeeStatus.WAIVED: WAIVED,
        InternshipApplication.FeeStatus.REFUNDED: REFUNDED,
    }
    rows = []
    qs = (
        InternshipApplication.objects.select_related('opportunity')
        .exclude(status=InternshipApplication.Status.DRAFT)
        .filter(fee_amount__gt=0)
    )
    for app in qs:
        rows.append(
            LedgerEntry(
                flow='internships',
                reference=app.payment_reference or app.application_number,
                party=app.email,
                description=f'Application fee {app.application_number} ({app.opportunity.title})',
                amount=app.fee_amount,
                currency=app.fee_currency,
                # Nobody owes the fee of an application that was closed before it was paid.
                status=CLOSED if app.is_open_but_not_owed else status_map.get(app.fee_status, CLOSED),
                status_detail=app.get_fee_status_display(),
                occurred_at=app.paid_at or app.submitted_at or app.created_at,
                url='' if app.is_open_but_not_owed else (
                    f"{_safe_reverse('payments:application_fees')}"
                    f"?show={_APPLICATION_TAB.get(app.fee_status, 'waiting')}&q={app.application_number}"
                ),
            )
        )
    return rows


def _deployment_entries(viewer) -> list[LedgerEntry]:
    from deployments.models import DeploymentInvoice

    status_map = {
        DeploymentInvoice.Status.PAID: PAID,
        DeploymentInvoice.Status.ISSUED: OUTSTANDING,
        DeploymentInvoice.Status.OVERDUE: OUTSTANDING,
        DeploymentInvoice.Status.REFUNDED: REFUNDED,
        DeploymentInvoice.Status.VOID: CLOSED,
        DeploymentInvoice.Status.DRAFT: CLOSED,
    }
    rows = []
    for inv in DeploymentInvoice.objects.select_related('deployment'):
        rows.append(
            LedgerEntry(
                flow='deployments',
                reference=inv.invoice_number,
                party=inv.deployment.organization_name,
                description=f'{inv.billing_period_start:%b %Y} invoice ({inv.deployment.client_code})',
                amount=inv.total_currency_amount,
                currency=inv.currency,
                status=status_map.get(inv.status, CLOSED),
                status_detail=inv.get_status_display(),
                occurred_at=inv.paid_at or inv.issued_at,
                url=_safe_reverse('deployments:invoice_detail', pk=inv.pk),
            )
        )
    return rows


def _service_entries(viewer) -> list[LedgerEntry]:
    from services.access_rules import conflict
    from services.models import ServiceCheckout, ServiceInvoice

    status_map = {
        ServiceInvoice.Status.PAID: PAID,
        ServiceInvoice.Status.ISSUED: OUTSTANDING,
        ServiceInvoice.Status.WAIVED: WAIVED,
        ServiceInvoice.Status.REFUNDED: REFUNDED,
        ServiceInvoice.Status.VOID: CLOSED,
    }
    return [
        LedgerEntry(
            flow='services',
            reference=inv.number,
            party=inv.billed_to,
            description=f'{inv.milestone.title} ({inv.engagement.request.reference})',
            amount=inv.total,
            currency=inv.currency,
            status=NEEDS_REVIEW if inv.unmatched and inv.is_payable else status_map.get(inv.status, CLOSED),
            status_detail='Payment does not match' if inv.unmatched and inv.is_payable else inv.get_status_display(),
            occurred_at=inv.paid_at or inv.issued_at,
            url=_safe_reverse('services:invoice', pk=inv.pk),
        )
        # Somebody who acts for a client, or asked for the work, does not see it from this side.
        for inv in ServiceInvoice.objects.exclude(conflict(viewer, 'engagement__request__'))
        .select_related('milestone', 'engagement__request')
        .annotate(unmatched=Exists(
            ServiceCheckout.objects.filter(invoice=OuterRef('pk'), unmatched_minor__isnull=False)
        ))
    ]


SOURCES = {
    'research': _research_entries,
    'publishing': _publishing_entries,
    'internships': _internship_entries,
    'deployments': _deployment_entries,
    'services': _service_entries,
}


def build_ledger(filters: LedgerFilters, viewer) -> list[LedgerEntry]:
    """``viewer`` is the person who reads it: invoices of papers they still handle or review are left out."""
    flows = [filters.flow] if filters.flow in SOURCES else list(SOURCES)
    entries: list[LedgerEntry] = []
    for flow in flows:
        entries.extend(SOURCES[flow](viewer))

    q = filters.q.strip().lower()
    result = []
    for e in entries:
        if filters.status and e.status != filters.status:
            continue
        local_day = timezone.localtime(e.occurred_at).date() if timezone.is_aware(e.occurred_at) else e.occurred_at.date()
        if filters.date_from and local_day < filters.date_from:
            continue
        if filters.date_to and local_day > filters.date_to:
            continue
        if q and q not in f'{e.reference} {e.party} {e.description}'.lower():
            continue
        result.append(e)
    result.sort(key=lambda e: e.occurred_at, reverse=True)
    return result


def summarize(entries: list[LedgerEntry]) -> LedgerTotals:
    by_currency: dict = defaultdict(lambda: defaultdict(lambda: Decimal('0.00')))
    counts: dict = defaultdict(int)
    for e in entries:
        by_currency[e.currency][e.status] += Decimal(e.amount or 0)
        counts[e.status] += 1
    return LedgerTotals(
        by_currency={cur: dict(buckets) for cur, buckets in sorted(by_currency.items())},
        counts=dict(counts),
    )
