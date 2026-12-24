"""Finance staff view of all revenue: unified ledger, per-currency totals, action queue and CSV export."""

from __future__ import annotations

import csv
from datetime import date
from decimal import Decimal

from django.core.paginator import Paginator
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone

from accounts.audit import log_audit_event
from accounts.permissions import require_workspace_permission
from payments import paystack as paystack_core
from payments.issues import issues_for
from publishing.access_rules import never_learns_who_paid
from payments.ledger import (
    FLOW_LABELS,
    NEEDS_REVIEW,
    OUTSTANDING,
    PAID,
    REFUNDED,
    STATUS_LABELS,
    WAIVED,
    LedgerFilters,
    build_ledger,
    summarize,
)


def _parse_date(raw: str) -> date | None:
    try:
        return date.fromisoformat((raw or '').strip())
    except ValueError:
        return None


def _filters_from(request) -> LedgerFilters:
    return LedgerFilters(
        flow=(request.GET.get('flow') or '').strip(),
        status=(request.GET.get('status') or '').strip(),
        date_from=_parse_date(request.GET.get('from', '')),
        date_to=_parse_date(request.GET.get('to', '')),
        q=(request.GET.get('q') or '').strip()[:120],
    )


@require_workspace_permission('can_access_finance', resource_type='finance')
def finance_overview_view(request):
    filters = _filters_from(request)
    entries = build_ledger(filters, request.user)
    totals = summarize(entries)

    # Action queue is independent of the filters: things a person must do now.
    action_queue = build_ledger(LedgerFilters(status=NEEDS_REVIEW), request.user)[:25]

    bucket_order = [PAID, OUTSTANDING, NEEDS_REVIEW, REFUNDED, WAIVED]
    totals_rows = [
        (currency, [buckets.get(bucket, Decimal('0.00')) for bucket in bucket_order])
        for currency, buckets in totals.by_currency.items()
    ]

    page = Paginator(entries, 50).get_page(request.GET.get('page'))
    query = request.GET.copy()
    query.pop('page', None)
    return render(
        request,
        'payments/finance_overview.html',
        {
            'filters': filters,
            'page_obj': page,
            'entries': page.object_list,
            'totals_rows': totals_rows,
            'totals_headers': [STATUS_LABELS[b] for b in bucket_order],
            'status_labels': STATUS_LABELS,
            'flow_labels': FLOW_LABELS,
            'action_queue': action_queue,
            'issue_count': issues_for(request.user).filter(resolved_at__isnull=True).count(),
            'payment_mode': paystack_core.payment_mode(),
            'querystring': query.urlencode(),
            'result_count': len(entries),
            'leaves_papers_out': never_learns_who_paid(request.user),
        },
    )


@require_workspace_permission('can_access_finance', resource_type='finance')
def finance_ledger_csv_view(request):
    filters = _filters_from(request)
    entries = build_ledger(filters, request.user)
    log_audit_event(
        action='payments.ledger.exported',
        resource_type='finance_ledger',
        resource_id='csv',
        actor=request.user,
        request=request,
        metadata={'rows': len(entries), 'flow': filters.flow, 'status': filters.status},
    )
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="multition-revenue-ledger-{timezone.localdate():%Y%m%d}.csv"'
    response.write('﻿')  # Excel-friendly UTF-8 BOM
    writer = csv.writer(response)
    writer.writerow(['Date', 'Flow', 'Reference', 'Payer / Client', 'Description', 'Currency', 'Amount', 'Status', 'Status detail'])
    for e in entries:
        writer.writerow(
            [
                timezone.localtime(e.occurred_at).strftime('%Y-%m-%d %H:%M'),
                e.flow_label,
                e.reference,
                _csv_safe(e.party),
                _csv_safe(e.description),
                e.currency,
                f'{e.amount:.2f}',
                e.status_label,
                e.status_detail,
            ]
        )
    return response


def _csv_safe(value: str) -> str:
    """Neutralize spreadsheet formula injection from user-supplied text."""
    value = value or ''
    return f"'{value}" if value[:1] in {'=', '+', '-', '@'} else value
